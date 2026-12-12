"""Windows-only scratch with protected ACLs and exclusive live leases."""

import os
import re
import stat
from contextlib import ExitStack, contextmanager
from pathlib import Path
from time import monotonic, sleep
from uuid import uuid4

from .source import CaptureError

SESSION = re.compile(r"session-[0-9a-f]{32}\Z")
ENTRY = re.compile(r"(?:lease|store\.db(?:-journal)?|capture-[0-4]\.bin)\Z")


def _open_local_windows():
    if os.name != "nt":
        raise CaptureError("windows_required")
    from . import _windows
    return _windows


class Scratch:
    def __init__(self, parent=None):
        self.win = _open_local_windows()
        self.handles = ExitStack()
        self.residual = False
        try:
            configured = parent if parent is not None else os.environ.get("LOCALAPPDATA")
            if not configured or not Path(configured).is_absolute():
                raise ValueError("scratch_path")
            parent = self.win.local_path(configured)
            self.sid = self.win.current_sid()
            self.descriptor = f"O:{self.sid}D:P(A;OICI;FA;;;{self.sid})"
            self.path = parent / "LogLens-scratch-v1"
            self.handles.enter_context(self.win.guarded(parent, directory=True))
            self.win.create_private_directory(self.path, self.descriptor)
            self.handles.enter_context(self._private(self.path))
            self._recover()
        except (OSError, ValueError) as error:
            self.handles.close()
            raise CaptureError("private_scratch_unavailable") from error

    def close(self):
        self.handles.close()

    @contextmanager
    def _private(self, path):
        with self.win.guarded(path, directory=True, security=True) as handle:
            if self.win.security_string(handle) != self.descriptor:
                raise ValueError("scratch_permissions")
            yield

    def stage(self):
        if self.residual:
            raise CaptureError("scratch_cleanup_pending")
        path = self.path / f"session-{uuid4().hex}"
        if not self.win.create_private_directory(path, self.descriptor):
            raise CaptureError("scratch_collision")
        with self._private(path):
            handle = self.win.open_handle(path / "lease", self.win.READ | 0x40000000, share=0, disposition=1)
        return Stage(self, path, handle)

    @contextmanager
    def _cleanup_lock(self, wait=0):
        deadline = monotonic() + wait
        while True:
            try:
                handle = self.win.open_handle(self.path / "cleanup.lock", self.win.READ, share=0, disposition=4)
                break
            except OSError as error:
                if error.winerror != 32:
                    raise
                if monotonic() >= deadline:
                    yield False
                    return
                sleep(0.02)
        try:
            self._check_lease(handle)
            yield True
        finally:
            self.win.close_handle(handle)

    def _recover(self):
        with self._cleanup_lock() as locked:
            if not locked:
                return
            with os.scandir(self.path) as children:
                for entry in children:
                    if SESSION.fullmatch(entry.name):
                        self._recover_one(Path(entry.path))

    def _recover_one(self, path):
        lease_obtained = False
        try:
            with self._private(path):
                lease = self.win.open_handle(path / "lease", self.win.READ, share=0)
                try:
                    lease_obtained = True
                    self._check_lease(lease)
                    from .publication import recover
                    recover(lease, self.sid)
                    self._clear_members(path)
                finally:
                    self.win.close_handle(lease)
                (path / "lease").unlink()
            path.rmdir()
        except OSError as error:
            # An existing unshared lease is live. An empty directory without a lease may
            # belong to a concurrent stage that has not started reading any capture yet.
            if lease_obtained or error.winerror not in (2, 3, 32):
                self.residual = True
        except (ValueError, TypeError, CaptureError):
            self.residual = True

    def _check_lease(self, handle):
        attrs = self.win.get_info(handle, 0, self.win.Basic).attributes
        if attrs & (self.win.DIRECTORY | self.win.REPARSE_OR_RECALL):
            raise ValueError("invalid_scratch_lease")

    def _clear_members(self, path):
        remove = []
        with os.scandir(path) as children:
            for entry in children:
                info = entry.stat(follow_symlinks=False)
                if (not ENTRY.fullmatch(entry.name) or not stat.S_ISREG(info.st_mode)
                        or info.st_file_attributes & self.win.REPARSE_OR_RECALL):
                    raise ValueError("unexpected_scratch_entry")
                if entry.name != "lease":
                    remove.append(Path(entry.path))
        for member in remove:
            member.unlink()


class Stage:
    def __init__(self, root, path, lease):
        self.root, self.path, self.lease = root, path, lease
        self.export_pending = False

    def clear(self):
        # Keep the lease live while switching a failed SQLite stage to private captures.
        with self.root._private(self.path):
            self.root._clear_members(self.path)

    def close(self):
        if self.lease is None:
            return
        try:
            self.clear()
            if self.export_pending:
                from .publication import recover
                recover(self.lease, self.root.sid)
            with self.root._cleanup_lock(wait=0.5) as locked:
                if not locked:
                    raise CaptureError("scratch_cleanup_pending")
                self.root.win.close_handle(self.lease)
                self.lease = None
                (self.path / "lease").unlink()
                self.path.rmdir()
        except (OSError, ValueError, CaptureError) as error:
            self.root.residual = True
            raise CaptureError("scratch_cleanup_pending") from error
        finally:
            if self.lease is not None:
                self.root.win.close_handle(self.lease)
                self.lease = None
