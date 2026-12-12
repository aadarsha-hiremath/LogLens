"""GUI-thread publication, recovery and shutdown."""
from PySide6.QtCore import QObject, QTimer, Slot

from loglens.source import Cancelled
from .worker import Worker


HINTS = {
    "private_folder_required":"Choose a private folder owned by your Windows account.",
    "protected_source":"Choose a destination separate from all sources and scratch files.",
    "invalid_range":"Set End UTC at or after Start UTC.",
    "no_parseable_events":"Check the chosen formats and JSON message keys.",
    "duplicate_source_identity":"Bind a different file to each alias.",
    "excerpt_limit":"Uncheck excerpts to stay within 8 MiB.",
    "source_changed":"Restore the unchanged capture or import a fresh copy.",
    "fingerprint_mismatch":"Choose the unchanged original for this alias.",
    "export_write_failed":"Check free space, permissions and file locks, then retry.",
    "original_unavailable":"Restore the original at its imported location.",
    "selection_limit":"Select between one and 200 eligible records.",
    "private_scratch_unavailable":"Check permissions on local private storage.",
}


class Jobs(QObject):
    def __init__(self, window):
        super().__init__(window)
        self.w = window
        self.worker = Worker(self)
        self.worker.delivered.connect(self.finish)
        self.worker.finished.connect(self.closed)
        self.worker.cleanup_failed.connect(self.cleanup_error)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.kind = None
        self.closing = False
        self.serial = 0
        self.failed_cleanup = False

    def start(self, kind, args):
        if self.closing or self.kind not in (None,"inspect","original"):
            return
        self.kind, self.args = kind, args
        if not self.worker.isRunning():
            self.worker.start()
        self.serial = self.worker.submit(kind,args)
        if kind not in ("inspect","original"):
            self.focus = self.w.focusWidget()
            self.w.pages.setEnabled(False)
            self.w.sidebar.setEnabled(False)
            self.w.cancel.show()
            self.w.cancel.setFocus()
            self.w._status(kind.capitalize() + " in progress…")
            self.timer.start(75)

    def tick(self):
        info = self.worker.progress
        if info and info[0] == self.serial:
            p = info[1]
            self.w._status(p.stage.replace("_"," ").capitalize() + (f" · {p.alias}" if p.alias else "")
                           + (f" · {p.processed:,} / {p.total:,} bytes" if p.total is not None else "…"))

    def cancel(self):
        self.worker.cancel()
        self.timer.stop()
        self.w._status("Cancelling… Waiting for the current operation to finish.")

    def shutdown(self):
        self.closing = True
        self.timer.stop()
        self.w._status("Closing… Waiting for local files to be released.")
        self.worker.stop()

    @Slot()
    def cleanup_error(self):
        self.failed_cleanup = True

    @Slot()
    def closed(self):
        if self.failed_cleanup:
            self.w._status("Private storage cleanup pending. Close and restart to retry.")
        elif self.closing:
            self.w.close()

    @Slot(int,str,object,object)
    def finish(self, serial, kind, value, error):
        if serial != self.serial or self.closing:
            return
        w, args = self.w, self.args
        self.kind = self.args = None
        self.timer.stop()
        if kind not in ("inspect","original"):
            w.pages.setEnabled(True)
            w.sidebar.setEnabled(True)
            w.cancel.hide()
            if self.focus and self.focus.isVisible():
                self.focus.setFocus()
        if error:
            if isinstance(error,Cancelled):
                text = f"{kind.capitalize()} cancelled. Current investigation retained."
            else:
                alias = f" · {error.alias}" if error.alias else ""
                hint = HINTS.get(error.code, "Check the file and retry." if kind != "query" else "Check the scope and retry.")
                text = f"{error.code.replace('_',' ').capitalize()}{alias}. {hint}"
            if kind == "import":
                w.sources.note.setText(text)
            if kind == "original":
                w.inspector.original.setPlainText("Unverified · " + text)
            if kind in ("verify","package"):
                w.verifier.status.setText("Unverified · " + text)
                if kind == "verify":
                    w.verifier.step.setText("Check the original files and retry")
                    for alias, path in w.verifier.bindings.items():
                        reason = error.code.replace("_"," ").capitalize() if getattr(error,"alias",None) == alias else "Unverified"
                        w.verifier.labels[alias][1].setText(reason + " · " + path.name)
            if kind == "query":
                w.timed.setChecked(not w.unplaced)
                w.untimed.setChecked(w.unplaced)
                w._scope_labels()
            if kind in ("export","preview"):
                w.evidence.note.setText(text)
            w._status(text)
            return
        if kind == "import":
            w._back_page = False
            w.session, w.sample = value, None
            w.page, w.unplaced, w._scope_message = 0, False, ""
            w.stage.setCurrentIndex(1)
            w.mode_label.setText("Local capture")
            w.sources.note.setText("Import complete. Review parsed counts and any rejected lines below.")
            w.inspector.raw_panel.button.setChecked(False)
            w.inspector.original.clear()
            w._update_secondary()
            w.navigate("Investigation")
            w._layout_mode()
            w._refresh()
            w._focus(w.table if value.batch.rows else w.untimed)
            w._status("Import complete. Review capture diagnostics in Sources.")
        elif kind == "query":
            view, selected, unplaced, edge, previous = args
            value.current = w.session.current
            w.session, w.unplaced = value, unplaced
            w.page = (w.page + (-1 if previous else 1)) if edge else 0
            w._back_page = previous
            w._applied(len(selected)-len(value.selection), view.context and not value.view.context)
            w._status(w._scope_message or "View updated.")
            if edge:
                w._focus(w.table)
        elif kind == "inspect":
            if w.session.current == value.event.key:
                w.inspector.show_result(w.session,None,value)
        elif kind == "original":
            if w.session.current == args[1]:
                result, raw, failure = value
                w.inspector.show_result(w.session, None, result)
                if failure:
                    text = "Unverified · " + HINTS.get(failure, "Check the original capture and retry.")
                    w.inspector.original.setPlainText(text)
                    w._status(text)
                elif w.inspector.raw_panel.button.isChecked():
                    w.inspector.original.setPlainText("Verified span · UTF-8\n" + raw.decode("utf-8") +
                                                       "\nExact bytes\n" + repr(raw))
        elif kind == "package":
            w.verifier.loaded(value)
            w._status("Package loaded. Choose the local originals.")
        elif kind == "verify":
            w.verifier.step.setText("Evidence verified")
            for alias, path in w.verifier.bindings.items():
                w.verifier.labels[alias][1].setText("Verified · " + path.name)
            text = f"Verified · All source hashes agree. Selected records checked · {len(value)}."
            w.verifier.status.setText(text)
            w._status(text)
        elif kind == "preview":
            w._status("Review the complete package before export.")
            w.evidence.show_preview(value)
        elif kind == "export":
            w.evidence.refresh(w.session)
            w._status("Export complete. Keep the package and original files together.")
