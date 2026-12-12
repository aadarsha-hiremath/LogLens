"""Original-byte inspection, frozen preview and independent replay."""
import base64
import hashlib
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass

from .investigation import Cancellation, Progress, Session
from .package import RAW_LIMIT, decode, encode, format_value, row_key, view_value
from .query import Query, check
from .source import BLOCK, Binding, CaptureError, noop, open_source


@dataclass(frozen=True, slots=True)
class Preview:
    generation: str
    payload: bytes


@contextmanager
def _originals(snapshot, aliases, export_parent=None):
    with ExitStack() as stack:
        guards = {}
        for source in snapshot.sources:
            binding = source.binding
            required = binding.alias in aliases
            if not required and export_parent is None:
                continue
            try:
                guard = stack.enter_context(open_source(binding.path, export_parent=export_parent))
            except (ValueError, OSError) as error:
                if not required:
                    continue
                raise CaptureError("original_unavailable", binding.alias) from error
            if required and (guard.initial.identity != source.metadata.identity or guard.initial.size != source.metadata.size):
                raise CaptureError("source_changed", binding.alias)
            guards[binding.alias] = guard
        yield guards


def _read(guard, event, cancel):
    try:
        guard.file.seek(event.key.byte_start)
        raw = bytearray()
        while len(raw) < event.byte_length:
            cancel.check()
            chunk = guard.file.read(min(BLOCK, event.byte_length - len(raw)))
            if not chunk:
                raise CaptureError("source_changed", event.key.alias)
            raw.extend(chunk)
        if hashlib.sha256(raw).digest() != event.digest:
            raise CaptureError("source_changed", event.key.alias)
        guard.verify(guard.initial.size)
        return bytes(raw)
    except (ValueError, OSError) as error:
        raise CaptureError("original_unavailable", event.key.alias) from error


def original(snapshot, event, cancel=None):
    with _originals(snapshot, {event.key.alias}) as guards:
        return _read(guards[event.key.alias], event, cancel or Cancellation())


def _document(snapshot, query, rows, excerpts, guards, progress):
    sources = [dict(alias=s.binding.alias, size_bytes=s.metadata.size, sha256=s.digest.hex(),
                    format=format_value(s.binding.profile)) for s in snapshot.sources]
    selection = []
    total = 0
    for row in rows:
        e = row.event
        progress(Progress("span", e.key.alias))
        raw = _read(guards[e.key.alias], e, query.cancel)
        item = dict(alias=e.key.alias, byte_start=e.key.byte_start, byte_length=e.byte_length,
                    line_number=e.line, sha256=e.digest.hex(), reasons=list(row.reasons))
        if e.key in excerpts:
            total += len(raw)
            check(total <= RAW_LIMIT, "excerpt_limit")
            item["raw_b64"] = base64.b64encode(raw).decode("ascii")
        selection.append(item)
    return dict(schema_version=1, sources=sources, view=view_value(query.view, query.index), selection=selection)


def prepare(snapshot, view, keys, excerpts=(), *, cancel=None, progress=noop):
    keys, excerpts = tuple(keys), set(excerpts)
    check(1 <= len(keys) <= 200 and len(set(keys)) == len(keys), "selection_limit")
    check(excerpts <= set(keys), "unselected_excerpt")
    query = Query(snapshot, view, cancel)
    rows = query.matches(keys)
    check(len(rows) == len(keys), "outside_view")
    with _originals(snapshot, {key.alias for key in keys}) as guards:
        payload = encode(_document(snapshot, query, rows, excerpts, guards, progress))
    decode(payload)
    query.cancel.check()
    return Preview(snapshot.generation, payload)


def commit(snapshot, view, keys, preview, destination, *, overwrite=False, cancel=None, progress=noop):
    from .publication import publish
    from ._windows import local_path

    check(snapshot.generation == preview.generation, "expired_preview")
    doc, _, _ = decode(preview.payload)
    query = Query(snapshot, view, cancel)
    rows = query.matches(keys)
    check(len(rows) == len(keys), "expired_preview")
    excerpts = {row_key(i) for i in doc["selection"] if "raw_b64" in i}
    try:
        parent = local_path(destination).parent
    except ValueError as error:
        raise CaptureError("invalid_destination") from error
    with _originals(snapshot, {r.event.key.alias for r in rows}, parent) as guards:
        current = _document(snapshot, query, rows, excerpts, guards, progress)
        check(encode(current) == preview.payload, "expired_preview")
        publish(snapshot, destination, preview.payload, guards, query.cancel, progress, overwrite=overwrite)


def verify(raw, paths, *, cancel=None, progress=noop, scratch_parent=None, soft_pages=None):
    cancel = cancel or Cancellation()
    cancel.check()
    progress(Progress("package"))
    doc, profiles, view = decode(raw)
    for alias in profiles:
        if not paths.get(alias):
            raise CaptureError("missing_binding", alias)
    check(paths.keys() == profiles.keys(), "unknown_binding")
    bindings = [Binding(alias, paths[alias], profile) for alias, profile in profiles.items()]
    with Session(scratch_parent=scratch_parent, soft_pages=soft_pages) as isolated:
        try:
            isolated.open(bindings, cancellation=cancel, progress=progress)
        except CaptureError as error:
            if error.code != "no_parseable_events":
                raise
            raise CaptureError("no_replayable_events") from error
        snapshot = isolated.current
        for source, expected in zip(snapshot.sources, doc["sources"], strict=True):
            if source.digest.hex() != expected["sha256"] or source.metadata.size != expected["size_bytes"]:
                raise CaptureError("fingerprint_mismatch", source.binding.alias)
        progress(Progress("replay"))
        try:
            query = Query(snapshot, view, cancel)
        except CaptureError as error:
            raise CaptureError("replay_anchor_mismatch") from error
        keys = [row_key(i) for i in doc["selection"]]
        excerpts = {row_key(i) for i in doc["selection"] if "raw_b64" in i}
        results = query.matches(keys)
        with _originals(snapshot, query.index.keys()) as guards:
            replay = _document(snapshot, query, results, excerpts, guards, progress)
        if replay != doc:
            raise CaptureError("replay_mismatch")
    cancel.check()
    return tuple(keys)
