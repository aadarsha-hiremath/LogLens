"""Manifest admission, guarded capture and bounded raw-byte framing."""

import hashlib
import os
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from .parsing import FIELD_NAMES, Profile, strict_json, valid_label

BLOCK = 256 * 1024
RECORD_LIMIT = 1024 * 1024
INPUT_LIMIT = 2 * 1024**3
MANIFEST_LIMIT = 16 * 1024**2
DIAGNOSTIC_LIMIT = 100


class CaptureError(Exception):
    def __init__(self, code, alias=None, *, invalid=False):
        super().__init__(code)
        self.code, self.alias, self.invalid = code, alias, invalid


class Cancelled(Exception):
    pass


def noop(*_args):
    pass


@dataclass(frozen=True, slots=True)
class Binding:
    alias: str
    path: Path
    profile: Profile


@dataclass(frozen=True, slots=True)
class Metadata:
    identity: tuple[int, bytes]
    size: int
    written: int
    changed: int


@dataclass(frozen=True, slots=True)
class Span:
    start: int
    length: int
    line: int
    raw: bytes | None


@dataclass(frozen=True, slots=True)
class Diagnostic:
    line: int
    byte_start: int
    byte_length: int
    code: str


@dataclass(frozen=True, slots=True)
class CapturedSource:
    binding: Binding
    metadata: Metadata
    digest: bytes
    block_digests: bytes
    parsed: int
    rejected: int
    diagnostics: tuple[Diagnostic, ...]


class Guard:
    def __init__(self, file, path):
        self.file: BinaryIO = file
        self.path = path
        self.initial = self.metadata()

    def metadata(self):
        import msvcrt
        from ._windows import Basic, Identity, get_info

        handle = msvcrt.get_osfhandle(self.file.fileno())
        basic = get_info(handle, 0, Basic)
        identity = get_info(handle, 18, Identity)  # FileIdInfo
        return Metadata((identity.volume, bytes(identity.value)), os.fstat(self.file.fileno()).st_size,
                        basic.written, basic.changed)

    def verify(self, size):
        if size != self.initial.size or self.metadata() != self.initial:
            raise CaptureError("source_changed")
        with open_source(self.path) as binding:
            if binding.initial != self.initial:
                raise CaptureError("source_changed")


@contextmanager
def open_source(path, *, export_parent=None):
    if os.name != "nt":
        raise CaptureError("windows_required")
    import msvcrt
    from ._windows import close_handle, guarded, local_path

    stage = guarded(local_path(path), transfer=True, export_parent=export_parent)
    with stage as handle:
        try:
            descriptor = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
        except BaseException:
            close_handle(handle)
            raise
        try:
            file = os.fdopen(descriptor, "rb", buffering=BLOCK)
        except BaseException:
            os.close(descriptor)
            raise
        with file:
            yield Guard(file, local_path(path))


def _profile(value):
    if not isinstance(value, dict) or value.keys() != {"adapter", "version", "fields", "fixed_offset", "request_namespace"}:
        raise ValueError("invalid_format")
    if type(value["version"]) is not int or value["version"] != 1:
        raise ValueError("unsupported_format_version")
    fields = value["fields"]
    if fields is not None:
        if not isinstance(fields, dict) or fields.keys() != set(FIELD_NAMES):
            raise ValueError("invalid_field_map")
        fields = tuple(fields[key] for key in FIELD_NAMES)
    return Profile(value["adapter"], fields, value["fixed_offset"], value["request_namespace"])


def read_manifest(path):
    if os.name != "nt":
        raise CaptureError("windows_required")
    from ._windows import local_path

    try:
        if os.fspath(path).endswith(("/", "\\")):
            raise ValueError("expected_file_path")
        manifest = local_path(path)
        with open_source(manifest) as guard:
            raw = guard.file.read(MANIFEST_LIMIT + 1)
            if len(raw) > MANIFEST_LIMIT:
                raise CaptureError("manifest_too_large", invalid=True)
            guard.verify(len(raw))
    except (OSError, ValueError) as error:
        raise CaptureError("manifest_unavailable") from error
    try:
        items = strict_json(raw.decode("utf-8"), preserve_numbers=True)
    except (ValueError, RecursionError) as error:
        raise CaptureError("invalid_manifest", invalid=True) from error
    if not isinstance(items, list) or not 2 <= len(items) <= 5:
        raise CaptureError("source_count", invalid=True)
    bindings = []
    for item in items:
        if not isinstance(item, dict) or item.keys() != {"alias", "path", "format"} or not valid_label(item["alias"]):
            raise CaptureError("invalid_binding", invalid=True)
        alias = item["alias"]
        try:
            if not isinstance(item["path"], str):
                raise ValueError("invalid_path")
            if item["path"].endswith(("/", "\\")):
                raise ValueError("expected_file_path")
            bindings.append(Binding(alias, local_path(item["path"], manifest.parent), _profile(item["format"])))
        except ValueError as error:
            raise CaptureError(str(error), alias, invalid=True) from error
    return admit_bindings(bindings)


def admit_bindings(bindings):
    bindings = tuple(bindings)
    if not 2 <= len(bindings) <= 5:
        raise CaptureError("source_count", invalid=True)
    aliases = set()
    for item in bindings:
        if not valid_label(item.alias):
            raise CaptureError("invalid_alias", invalid=True)
        if item.alias in aliases:
            raise CaptureError("duplicate_alias", item.alias, invalid=True)
        aliases.add(item.alias)
    return tuple(sorted(bindings, key=lambda item: item.alias))


class Framer:
    def __init__(self, file, *, chunk_size=BLOCK, checkpoint=noop, on_block=noop, copy=None):
        if not 1 <= chunk_size <= BLOCK:
            raise ValueError("invalid_chunk_size")
        self.file, self.chunk_size, self.checkpoint = file, chunk_size, checkpoint
        self.on_block, self.copy = on_block, copy
        self.size = 0
        self.digest = hashlib.sha256()
        self.block_digests = bytearray()

    def __iter__(self):
        pending, block_prefix = bytearray(), bytearray()
        start, length, line = 0, 0, 1
        while True:
            self.checkpoint()
            data = self.file.read(self.chunk_size)
            if not data:
                break
            self.size += len(data)
            self.on_block(self.size)
            self.digest.update(data)
            if self.copy is not None:
                self.copy.write(data)
            if len(data) == BLOCK and not block_prefix:
                self.block_digests.extend(hashlib.sha256(data).digest())
            else:
                needed = BLOCK - len(block_prefix)
                block_prefix.extend(data[:needed])
                if len(block_prefix) == BLOCK:
                    self.block_digests.extend(hashlib.sha256(block_prefix).digest())
                    block_prefix = bytearray(data[needed:])
            pos = 0
            while pos < len(data):
                newline = data.find(b"\n", pos)
                end = len(data) if newline == -1 else newline + 1
                next_length = length + end - pos
                if newline != -1 and not length:
                    yield Span(start, next_length, line, data[pos:end])
                elif next_length > RECORD_LIMIT:
                    pending.clear()
                    if newline != -1:
                        yield Span(start, next_length, line, None)
                else:
                    pending.extend(data[pos:end])
                    if newline != -1:
                        yield Span(start, next_length, line, bytes(pending))
                        pending.clear()
                length, pos = next_length, end
                if newline != -1:
                    start, length, line = start + length, 0, line + 1
                    if line % 256 == 0:
                        self.checkpoint()
        if block_prefix:
            self.block_digests.extend(hashlib.sha256(block_prefix).digest())
        if length:
            yield Span(start, length, line, bytes(pending) if length <= RECORD_LIMIT else None)
