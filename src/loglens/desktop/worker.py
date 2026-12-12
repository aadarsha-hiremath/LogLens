"""One owner for Windows handles and SQLite, one supersedable pending request."""
import base64
import json
import sqlite3
from dataclasses import replace
from threading import Condition

from PySide6.QtCore import QThread, Signal

from loglens.evidence import commit, original, prepare, verify
from loglens.investigation import Cancellation, Progress, Session
from loglens.model import Mode
from loglens.package import decode, read_package
from loglens.query import Query, browse, first_ledger
from loglens.source import Cancelled, CaptureError


class Worker(QThread):
    delivered = Signal(int, str, object, object)
    cleanup_failed = Signal()

    def __init__(self, parent):
        super().__init__(parent)
        self.condition = Condition()
        self.pending = self.active = self.progress = None
        self.closing = False
        self.serial = 0

    def submit(self, kind, args):
        with self.condition:
            self.cancel()
            self.serial += 1
            self.pending = self.serial, kind, args, Cancellation()
            self.progress = None
            self.condition.notify()
            return self.serial

    def cancel(self):
        with self.condition:
            if self.pending:
                self.pending[-1].request()
            if self.active:
                self.active.request()

    def stop(self):
        with self.condition:
            self.closing = True
            self.cancel()
            self.pending = None
            self.condition.notify()

    def run(self):
        session = None
        try:
            while True:
                with self.condition:
                    self.condition.wait_for(lambda: self.pending or self.closing)
                    if self.closing:
                        return
                    serial, kind, args, token = self.pending
                    self.active, self.pending = token, None
                value = error = None
                def update(info):
                    self.progress = serial, info
                try:
                    token.check()
                    update(Progress(kind))
                    if not session and kind not in ("package","verify"):
                        session = Session()
                    value = execute(session, kind, args, token, update)
                except CaptureError as problem:
                    error = CaptureError(problem.code, problem.alias, invalid=problem.invalid)
                except Cancelled:
                    error = Cancelled()
                except (OSError, sqlite3.Error, ValueError, OverflowError):
                    error = CaptureError("operation_failed")
                finally:
                    with self.condition:
                        self.active = None
                self.delivered.emit(serial, kind, value, error)
        finally:
            if session:
                try:
                    session.close()
                except (CaptureError, OSError, sqlite3.Error):
                    self.cleanup_failed.emit()


def execute(session, kind, args, token, update):
    if kind == "import":
        page = session.open(args, cancellation=token, progress=update)
        return first_ledger(session.current, page)
    if kind == "package":
        raw = read_package(args)
        doc, _, _ = decode(raw)
        token.check()
        return raw, doc["sources"]
    if kind == "verify":
        return verify(*args, cancel=token, progress=update)
    snap = session.current
    if kind == "query":
        view, selected, unplaced, edge, previous = args
        if view.mode == Mode.REQUEST and not (view.start and view.end):
            first, last = Query(snap, cancel=token).request_bounds()
            view = replace(view, start=view.start or first, end=view.end or last)
        return browse(snap, view, selected, unplaced=unplaced, edge=edge, previous=previous, cancel=token, prune=True)
    if kind in ("inspect", "original"):
        view, key = args
        result = Query(snap, view, token).inspect(key)
        if kind == "original":
            try:
                return result, original(snap, result.event, token), None
            except CaptureError as error:
                return result, None, error.code
        return result
    if kind == "preview":
        preview = prepare(snap, *args, cancel=token, progress=update)
        doc = json.loads(preview.payload)
        rows = doc["selection"]
        summary, excerpts = [], []
        for r in rows:
            token.check()
            label = f"{r['alias']} · line {r['line_number']} · byte {r['byte_start']} + {r['byte_length']}"
            reasons = " + ".join(v.replace("_"," ") for v in r["reasons"])
            summary.append(label + " · " + reasons + (" · raw included" if "raw_b64" in r else " · metadata only"))
            if "raw_b64" in r:
                excerpts.append(label + "\n" + repr(base64.b64decode(r["raw_b64"])))
        text = "\n".join([*summary,*excerpts,"","Complete JSON",json.dumps(doc,indent=2,sort_keys=True)])
        token.check()
        return preview, text, len(rows), len(excerpts)
    if kind == "export":
        return commit(snap, *args, overwrite=True, cancel=token, progress=update)
    raise ValueError("unknown_operation")
