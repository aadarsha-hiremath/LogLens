"""Private Windows export staging, crash recovery and one publication point."""
import json
import os
import re
from ctypes import byref, create_string_buffer, sizeof
from ctypes.wintypes import BOOL, DWORD, HANDLE, LPVOID
from pathlib import Path
from uuid import uuid4

from . import _windows as win
from .investigation import Progress
from .source import BLOCK, CaptureError, open_source

_move = win._api(win.KERNEL, "SetFilePointerEx", BOOL, HANDLE, win.c_int64, LPVOID, DWORD)
_truncate = win._api(win.KERNEL, "SetEndOfFile", BOOL, HANDLE)
_flush = win._api(win.KERNEL, "FlushFileBuffers", BOOL, HANDLE)
_read = win._api(win.KERNEL, "ReadFile", BOOL, HANDLE, LPVOID, DWORD, LPVOID, LPVOID)
_write = win._api(win.KERNEL, "WriteFile", BOOL, HANDLE, LPVOID, DWORD, LPVOID, LPVOID)
SIBLING = re.compile(r"\.loglens-[a-f0-9]{32}\.tmp\Z")


def _identity(handle):
    info = win.get_info(handle, 18, win.Identity)
    return [info.volume, bytes(info.value).hex()]


def _trusted(handle, sid):
    # Conservative allowlist. Reject unknown ACEs and rights holders, including shared folders.
    security = win.security_string(handle)
    owner, _, dacl = security.partition("D:")
    if owner != "O:" + sid or not re.fullmatch(r"[A-Z]*(?:\(A;[^()]*\))+", dacl):
        raise CaptureError("private_folder_required")
    for entry in re.findall(r"\(([^()]+)\)", dacl):
        if entry.split(";")[-1] not in (sid, "BA", "SY", "OW", "CO"):
            raise CaptureError("private_folder_required")


def _record(lease, data):
    win.check(_move(lease, 0, None, 0))
    win.check(_truncate(lease))
    if data:
        written = DWORD()
        win.check(_write(lease, data, len(data), byref(written), None))
        if written.value != len(data):
            raise OSError("short lease write")
    win.check(_flush(lease))


def recover(lease, sid):
    win.check(_move(lease, 0, None, 0))
    buf, length = create_string_buffer(256 * 1024), DWORD()
    win.check(_read(lease, buf, len(buf), byref(length), None))
    if not length.value:
        return
    entry = json.loads(buf.raw[:length.value])
    if not isinstance(entry, list) or len(entry) != 2 or not isinstance(entry[0], str):
        raise ValueError("invalid_export_lease")
    name, identity = entry
    path = win.local_path(name)
    if not SIBLING.fullmatch(path.name):
        raise ValueError("invalid_export_lease")
    try:
        with win.guarded(path.parent, directory=True, security=True) as parent:
            _trusted(parent, sid)
            with win.guarded(path, security=True) as handle:
                if _identity(handle) != identity or win.security_string(handle) != _descriptor(sid):
                    raise ValueError("export_identity_changed")
            path.unlink()
    except FileNotFoundError:
        return  # A completed replace has consumed the sibling.


def _descriptor(sid):
    return f"O:{sid}D:P(A;;FA;;;{sid})"


def _create(path, sid):
    import msvcrt
    descriptor = LPVOID()
    win.check(win._from_sddl(_descriptor(sid), 1, byref(descriptor), None))
    try:
        attrs = win.SecurityAttributes(sizeof(win.SecurityAttributes), descriptor, False)
        handle = win._open(str(path), 0x40000000 | 0x80 | win.READ_CONTROL, 0, byref(attrs), 1, win.NO_FOLLOW, None)
        win.check(handle != win.INVALID)
    finally:
        win._free(descriptor)
    try:
        identity = _identity(handle)
        if win.security_string(handle) != _descriptor(sid):
            raise CaptureError("private_folder_required")
        fd = msvcrt.open_osfhandle(handle, os.O_WRONLY | os.O_BINARY)
    except BaseException:
        win.close_handle(handle)
        path.unlink()
        raise
    return os.fdopen(fd, "wb"), identity


def _target(path, identities):
    try:
        with open_source(path) as guard:
            meta = guard.initial
            if meta.identity in identities:
                raise CaptureError("protected_source")
            return meta
    except FileNotFoundError:
        return None


def publish(snapshot, destination, data, guards, cancel, progress, *, overwrite):
    stage = snapshot.stage
    if stage.export_pending:
        raise CaptureError("scratch_cleanup_pending")
    try:
        if os.fspath(destination).endswith(("/", "\\")):
            raise ValueError("expected_file_path")
        target = win.local_path(destination)
        if target.is_relative_to(stage.root.path) or any(target == win.local_path(s.binding.path) for s in snapshot.sources):
            raise CaptureError("protected_source")
        identities = {s.metadata.identity for s in snapshot.sources} | {g.initial.identity for g in guards.values()}
        with win.guarded(target.parent, directory=True, security=True, export_parent=target.parent) as parent:
            _trusted(parent, stage.root.sid)
            original = _target(target, identities)
            if original and not overwrite:
                raise CaptureError("confirm_replacement")
            path = target.with_name(f".loglens-{uuid4().hex}.tmp")
            file, identity = _create(path, stage.root.sid)
            committed = False
            try:
                with file:
                    _record(stage.lease, json.dumps([str(path), identity]).encode())
                    stage.export_pending = True
                    for pos in range(0, len(data), BLOCK):
                        cancel.check()
                        file.write(data[pos:pos + BLOCK])
                        progress(Progress("write", processed=min(len(data), pos + BLOCK), total=len(data)))
                    file.flush()
                    os.fsync(file.fileno())
                with win.guarded(target.parent, directory=True, security=True, export_parent=target.parent) as current:
                    _trusted(current, stage.root.sid)
                    if _identity(parent) != _identity(current) or _target(target, identities) != original:
                        raise CaptureError("destination_changed")
                    for alias, guard in guards.items():
                        guard.verify(guard.initial.size)
                    cancel.check()
                    os.replace(path, target)
                    committed = True
            finally:
                if not committed:
                    try:
                        path.unlink(missing_ok=True)
                    except OSError as error:
                        raise CaptureError("scratch_cleanup_pending") from error
                stage.export_pending = False
                try:
                    _record(stage.lease, b"")
                except OSError:
                    progress(Progress("cleanup_pending"))
    except (ValueError, OSError) as error:
        raise CaptureError("export_write_failed") from error
