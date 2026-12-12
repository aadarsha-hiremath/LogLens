"""Local binding, signed-off disclosure and replay surfaces."""
import re
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog,
                               QFormLayout, QFrame, QGridLayout, QHBoxLayout, QLineEdit,
                               QAbstractItemView, QHeaderView, QListWidget, QPlainTextEdit,
                               QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from loglens.parsing import DEFAULT_FIELDS, FIELD_NAMES, Profile, valid_label
from loglens.query import Ledger
from loglens.source import Binding

from .theme import GROUP, INSET, SMALL, name


def action(theme, layout, text, callback, role=""):
    button = theme.button(text, role)
    button.clicked.connect(callback)
    layout.addWidget(button)
    return button


def panel(parent, title, trail, subtitle):
    page = QWidget()
    layout = parent._page_layout(page)
    heading = QVBoxLayout() if parent.theme.scale > 1.4 else QHBoxLayout()
    heading.addLayout(parent._heading(title, "Workspace  ›  " + trail), 1)
    actions = QHBoxLayout()
    actions.addStretch()
    heading.addLayout(actions)
    layout.addLayout(heading)
    layout.addSpacing(SMALL)
    description = parent.theme.label(subtitle, 19, weight=QFont.Weight.DemiBold, wrap=True)
    layout.addWidget(description)
    return page, layout, actions, description


def box(layout):
    container = QFrame()
    container.setProperty("panel", True)
    grid = QGridLayout(container)
    grid.setContentsMargins(INSET, GROUP, INSET, GROUP)
    grid.setSpacing(SMALL)
    layout.addWidget(container)
    return grid


def reset(grid):
    while grid.count():
        item = grid.takeAt(0)
        if widget := item.widget():
            widget.hide()
            widget.deleteLater()


class Sources:
    def __init__(self, window):
        self.w, self.theme = window, window.theme
        self.page, layout, actions, _ = panel(window, "Sources", "Replace captured files", "Captured files")
        self.clear = action(self.theme, actions, "Clear", lambda:self.populate([]), "remove")
        self.choose = action(self.theme, actions, "Add files…", self.pick)
        self.load = action(self.theme, actions, "Import selected files", self.start, "primary")
        layout.addWidget(self.theme.label("Choose two to five local files. Set the same namespace only for sources that share request IDs.",
                                          role="support", wrap=True))
        self.grid = box(layout)
        self.rows = []
        self.note = self.theme.label("", role="warning", wrap=True)
        layout.addWidget(self.note)
        layout.addSpacing(GROUP)
        layout.addWidget(self.theme.label("Current investigation", 19, weight=QFont.Weight.DemiBold))
        self.empty = self.theme.label("No sources open. Add local captures above.", role="support")
        layout.addWidget(self.empty)
        table = self.list = name(QTableWidget(0, 6), "Current sources and rejected lines")
        table.setHorizontalHeaderLabels(["File name", "Format", "Alias", "Request namespace", "Parsed", "Rejected"])
        table.verticalHeader().hide()
        table.setShowGrid(False)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.setTabKeyNavigation(False)
        table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        table.horizontalHeader().setStretchLastSection(True)
        table.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        table.setFont(self.theme.font(14))
        table.currentCellChanged.connect(self.show_diagnostics)
        layout.addWidget(table)
        self.details = name(QPlainTextEdit(), "Import diagnostics for selected source")
        self.details.setReadOnly(True)
        self.details.setTabChangesFocus(True)
        self.details.setFont(self.theme.font(13, mono=True))
        self.details.setFixedHeight(self.theme.px(88))
        layout.addWidget(self.details)
        layout.addStretch()
        self.populate([])

    def refresh(self, session):
        self.current = session.incident.sources if session else ()
        table = self.list
        table.setVisible(bool(self.current))
        self.empty.setVisible(not self.current)
        self.details.hide()
        table.setRowCount(0)
        table.setRowCount(len(self.current))
        for row, source in enumerate(self.current):
            values = (source.label, source.format, source.alias, source.namespace or "None",
                      f"{source.parsed:,}", f"{source.rejected or len(source.diagnostics):,}")
            for col, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                if col >= 2:
                    item.setFont(self.theme.font(13, mono=True))
                table.setItem(row, col, item)
        if self.current:
            height = self.theme.px(40)
            table.verticalHeader().setDefaultSectionSize(height)
            table.setFixedHeight(height * len(self.current) + table.horizontalHeader().sizeHint().height()
                                 + table.horizontalScrollBar().sizeHint().height() + 8)
            first = next((i for i, s in enumerate(self.current) if s.diagnostics), 0)
            table.setCurrentCell(first, 0)

    def show_diagnostics(self, row, *_):
        if row < 0:
            return
        source = self.current[row]
        self.details.setPlainText("\n".join(
            f"{source.alias} · Rejected line {d.line}, byte {d.byte_start} · {d.message}"
            for d in source.diagnostics))
        self.details.setVisible(bool(source.diagnostics))

    def pick(self):
        paths, _ = QFileDialog.getOpenFileNames(self.w, "Choose local captures")
        if paths:
            prior = [(p, active.isChecked(), alias.text(), adapter.currentIndex(), namespace.text(), opts)
                     for p,active,alias,adapter,namespace,opts in self.rows]
            if len(paths) + len(prior) > 5:
                self.note.setText("Choose at most five files. Clear the staged list to start again.")
                return
            self.populate([row[0] for row in prior] + paths)
            for old, new in zip(prior, self.rows):
                new[1].setChecked(old[1])
                new[2].setText(old[2])
                new[3].setCurrentIndex(old[3])
                new[4].setText(old[4])
                new[5].update(old[5])

    def populate(self, paths):
        if len(paths) > 5:
            self.note.setText("Choose at most five files at a time.")
            return
        reset(self.grid)
        self.rows.clear()
        large = self.theme.scale > 1.4
        if not paths:
            self.grid.addWidget(self.theme.label("No files chosen. The current investigation stays open until import succeeds.",
                                                 role="support", wrap=True), 0, 0)
        if paths and not large:
            for i, title in enumerate(("File", "Source alias", "Format", "Request namespace", "Parsing")):
                self.grid.addWidget(self.theme.label(title, 13, role="support"), 0, i)
        for n, value in enumerate(paths, 1):
            path = Path(value)
            default = re.sub("[^A-Za-z0-9_-]", "-", path.stem).lstrip("_-")[:32] or f"source{n}"
            active = name(QCheckBox(), f"Include file {n}")
            active.setChecked(True)
            file = name(QLineEdit(path.name), f"File {n}")
            file.setReadOnly(True)
            alias = name(QLineEdit(default), f"Source alias {n}")
            alias.setPlaceholderText("Alias")
            adapter = name(QComboBox(), f"Format {n}")
            adapter.addItems(["Choose format", "JSON Lines", "Delimited text"])
            namespace = name(QLineEdit(), f"Request namespace {n}")
            namespace.setPlaceholderText("Optional namespace")
            settings = self.theme.button("Settings…")
            settings.setAccessibleName(f"Parser settings {n}")
            options = dict(fields=DEFAULT_FIELDS, offset=None)
            settings.clicked.connect(lambda checked=False, a=adapter, opts=options: self.settings(a, opts))
            group = QWidget()
            line = QHBoxLayout(group)
            line.setContentsMargins(0,0,0,0)
            line.addWidget(active)
            line.addWidget(file,1)
            for col, widget in enumerate((group, alias, adapter, namespace, settings)):
                if large:
                    self.grid.addWidget(widget, (n-1)*3+col//2, col%2)
                else:
                    self.grid.addWidget(widget, n, col)
            self.rows.append((path,active,alias,adapter,namespace,options))
        self.clear.setEnabled(bool(paths))
        self.load.setEnabled(len(paths) >= 2)
        self.note.setText("Settings lets you map JSON keys and declare a fixed offset." if paths else "")

    def settings(self, adapter, options):
        popup = QDialog(self.w)
        popup.setWindowTitle("Parsing rules")
        layout = QVBoxLayout(popup)
        content = QWidget()
        form = QFormLayout(content)
        offset = name(QLineEdit(options["offset"] or ""), "Fixed offset")
        offset.setPlaceholderText("Optional ±HH:MM")
        form.addRow("Fixed offset", offset)
        edits = []
        if adapter.currentIndex() == 1:
            for field, value in zip(FIELD_NAMES, options["fields"]):
                edit = name(QLineEdit(value), field)
                form.addRow(field.replace("_"," ").title(), edit)
                edits.append(edit)
        form.addRow(self.theme.label("An offset applies only when a timestamp has no zone.", role="support", wrap=True))
        layout.addWidget(self.w._scrollable(content, "Parser fields"))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        layout.addWidget(buttons)
        buttons.accepted.connect(popup.accept)
        buttons.rejected.connect(popup.reject)
        popup.resize(min(600,self.w.width()-48), min(520,self.w.height()-64))
        if popup.exec():
            options["offset"] = offset.text() or None
            if edits:
                options["fields"] = tuple(e.text() for e in edits)
        popup.deleteLater()

    def start(self):
        bindings = []
        for n, (path,active,alias,adapter,namespace,opts) in enumerate(self.rows,1):
            if not active.isChecked():
                continue
            if not valid_label(alias.text()) or any(b.alias==alias.text() for b in bindings):
                self.note.setText(f"File {n} needs a unique alias. Use 1–32 ASCII letters, digits, _ or - and start with a letter or digit.")
                alias.setFocus()
                return
            index = adapter.currentIndex()
            if index == 0:
                self.note.setText(f"Choose a format for file {n}.")
                adapter.setFocus()
                return
            try:
                profile = Profile("jsonl" if index==1 else "delimited-text", opts["fields"] if index==1 else None,
                                  opts["offset"], namespace.text() or None)
            except ValueError as error:
                self.note.setText(f"File {n} · {str(error).replace('_',' ')}. Check namespace, offset and distinct JSON keys.")
                return
            bindings.append(Binding(alias.text(), path, profile))
        if len(bindings)<2:
            self.note.setText("Select at least two files.")
            return
        self.note.setText("The current investigation stays open until import succeeds.")
        self.w.jobs.start("import", tuple(bindings))


class Verify:
    def __init__(self, window):
        self.w, self.theme = window, window.theme
        self.page, layout, actions, self.step = panel(window, "Verify evidence", "Evidence handoff", "Open an evidence package")
        self.load = action(self.theme, actions, "Open package…", self.pick, "primary")
        self.run = action(self.theme, actions, "Run verification", self.verify, "primary")
        self.run.hide()
        self.run.setEnabled(False)
        self.guide = self.theme.label("Choose the JSON file shared by the investigator. You’ll need the original logs to verify it.", role="support", wrap=True)
        layout.addWidget(self.guide)
        self.grid = box(layout)
        self.grid.parentWidget().hide()
        self.status = self.theme.label("",16,wrap=True)
        layout.addWidget(self.status)
        layout.addWidget(self.theme.label("Verification checks complete file hashes, selected spans and inclusion reasons. It cannot establish authorship, completeness or cause.", role="support",wrap=True))
        layout.addStretch()
        self.raw = None
        self.bindings = {}

    def pick(self):
        path, _ = QFileDialog.getOpenFileName(self.w,"Open evidence package","","JSON (*.json);;All files (*)")
        if path:
            self.open(path)

    def open(self, path):
        self.raw = None
        self.run.setEnabled(False)
        self.run.hide()
        self.load.setProperty("role", "primary")
        self.load.style().polish(self.load)
        self.grid.parentWidget().hide()
        self.step.setText("Open an evidence package")
        self.guide.setText("Choose a LogLens JSON package to see which originals it requires.")
        self.bindings.clear()
        reset(self.grid)
        self.status.setText("Reading package…")
        self.w.jobs.start("package",path)

    def loaded(self, result):
        self.raw, sources = result
        self.step.setText("Bind original files")
        self.guide.setText("Choose a local copy for every alias, then run verification. Files may have been renamed.")
        self.grid.parentWidget().show()
        self.run.show()
        self.load.setProperty("role", "")
        self.load.style().polish(self.load)
        self.labels = {}
        for col, title in enumerate(("Required alias","Local capture","Status")):
            self.grid.addWidget(self.theme.label(title,13,role="support"),0,col)
        for n, source in enumerate(sources,1):
            alias = source["alias"]
            label = self.theme.label(f"{alias}\n{source['format']['adapter']} · {source['size_bytes']:,} bytes",14,mono=True,wrap=True)
            button = self.theme.button("Choose file…")
            button.setAccessibleName("Choose file for "+alias)
            button.clicked.connect(lambda checked=False, a=alias:self.pick_binding(a))
            status = self.theme.label("Missing",14,role="support",wrap=True)
            self.labels[alias] = button, status
            for col, widget in enumerate((label,button,status)):
                self.grid.addWidget(widget,n,col)
        self.status.setText(f"0 of {len(sources)} bound")
        next(iter(self.labels.values()))[0].setFocus()

    def pick_binding(self, alias):
        path, _ = QFileDialog.getOpenFileName(self.w,"Choose original for " + alias)
        if path:
            self.bind(alias, path)

    def bind(self, alias, path):
        # A new binding invalidates the previous whole-package result.
        for key, previous in self.bindings.items():
            self.labels[key][1].setText("Bound · " + previous.name)
        self.step.setText("Bind original files")
        self.w._status("Bindings changed. Run verification to check the package.")
        self.bindings[alias] = Path(path)
        button, label = self.labels[alias]
        button.setText("Change file…")
        label.setText("Bound · " + Path(path).name)
        self.status.setText(f"{len(self.bindings)} of {len(self.labels)} bound · Not yet verified")
        self.run.setEnabled(len(self.bindings)==len(self.labels))
        if self.run.isEnabled():
            self.step.setText("Ready to verify")

    def verify(self):
        for alias, path in self.bindings.items():
            self.labels[alias][1].setText("Checking · " + path.name)
        self.step.setText("Verifying evidence")
        self.status.setText("Checking originals and replaying the recorded view…")
        self.w.jobs.start("verify",(self.raw,dict(self.bindings)))


class Evidence:
    def __init__(self, window):
        self.w, self.theme = window, window.theme
        self.page, layout, actions, self.title = panel(window,"Evidence","Current selection","Selected records")
        self.review = action(self.theme,actions,"Review export…",self.preview,"primary")
        self.note = self.theme.label("",role="support",wrap=True)
        layout.addWidget(self.note)
        self.back = self.theme.button("Go to Investigation", "primary")
        self.back.clicked.connect(lambda: window.navigate("Investigation"))
        layout.addWidget(self.back, 0, Qt.AlignmentFlag.AlignLeft)
        self.list = name(QListWidget(),"Selected evidence")
        self.list.setMinimumHeight(self.theme.px(150))
        self.list.setFont(self.theme.font(15))
        self.list.setSpacing(4)
        self.list.setWordWrap(True)
        layout.addWidget(self.list)
        self.remove = self.theme.button("Remove selected record", "remove")
        self.remove.setEnabled(False)
        self.remove.clicked.connect(window._remove_from_list)
        self.list.currentRowChanged.connect(lambda row:self.remove.setEnabled(row>=0))
        layout.addWidget(self.remove,0,Qt.AlignmentFlag.AlignLeft)
        layout.addStretch()

    def refresh(self, session):
        self.list.clear()
        rows = session.selection if session else ()
        self.title.setText(f"Selected records  ·  {len(rows)} of 200" if rows else "No evidence selected")
        self.back.setVisible(not rows)
        for control in (self.review, self.list, self.remove):
            control.setVisible(bool(rows))
        self.list.setMaximumHeight(self.theme.px(min(480, max(150, 96 * len(rows)))))
        production = isinstance(session,Ledger)
        self.review.setEnabled(production and bool(rows))
        text = "Select records in the investigation timeline with Space or use Add to evidence in Event details."
        if rows:
            text = ("Ready for review. Check only records whose raw bytes you want to share (8 MiB total). Unchecked records share metadata only."
                    if production else "Synthetic sample · Open real captures in Sources to export verified spans.")
        self.note.setText(" ".join(filter(None,(self.w._scope_message,text))))
        for i,r in enumerate(rows):
            e = r.event
            self.list.addItem(f"{e.message}{'…' if e.truncated else ''}\n{e.severity.title()} · {e.key.alias} · Line {e.line} · Byte {e.key.byte_start} + {e.byte_length} · {session.reason_text(r)}")
            if production:
                item = self.list.item(i)
                item.setCheckState(Qt.CheckState.Unchecked)
                item.setData(Qt.ItemDataRole.AccessibleTextRole,"Include raw excerpt for " + item.text())

    def preview(self):
        session = self.w.session
        keys = tuple(r.event.key for r in session.selection)
        opted = tuple(key for i,key in enumerate(keys) if self.list.item(i).checkState()==Qt.CheckState.Checked)
        for i in range(self.list.count()):
            self.list.item(i).setCheckState(Qt.CheckState.Unchecked)
        self.w.jobs.start("preview",(session.view,keys,opted))

    def show_preview(self, prepared):
        preview, text, count, opted = prepared
        dialog = QDialog(self.w)
        dialog.setWindowTitle("Review evidence export")
        layout = QVBoxLayout(dialog)
        layout.setSpacing(GROUP)
        layout.addWidget(self.theme.label(f"Selected records · {count}    Raw excerpts · {opted}",19,weight=QFont.Weight.DemiBold,wrap=True))
        layout.addWidget(self.theme.label("Review aliases, rules, identifiers and search text for sensitive information before sharing.",role="support",wrap=True))
        body = name(QPlainTextEdit(),"Complete evidence JSON and exact excerpts")
        body.setReadOnly(True)
        body.setTabChangesFocus(True)
        body.setFont(self.theme.font(13,mono=True))
        # Keep Qt layout bounded even for a multi-megabyte string without line breaks.
        parts = (len(text)+8191)//8192
        layout.addWidget(body,1)
        nav = QHBoxLayout()
        position = self.theme.label("")
        def show(index):
            self.index = index
            body.setPlainText(text[index*8192:(index+1)*8192])
            position.setText(f"Part {index+1} of {parts}")
            prev.setEnabled(index>0)
            nxt.setEnabled(index+1<parts)
        prev = action(self.theme,nav,"Previous",lambda:show(self.index-1))
        nav.addWidget(position)
        nxt = action(self.theme,nav,"Next",lambda:show(self.index+1))
        layout.addLayout(nav)
        for widget in (prev, nxt, position):
            widget.setVisible(parts > 1)
        show(0)
        actions = QHBoxLayout()
        actions.addStretch()
        cancel = action(self.theme,actions,"Cancel",dialog.reject)
        confirm = action(self.theme,actions,"Confirm export…",dialog.accept,"primary")
        confirm.setAutoDefault(False)
        cancel.setDefault(True)
        layout.addLayout(actions)
        dialog.resize(min(780,self.w.width()-48),min(660,self.w.height()-64))
        if dialog.exec():
            path, _ = QFileDialog.getSaveFileName(self.w,"Save evidence","evidence.json","JSON (*.json)")
            if path:
                session = self.w.session
                self.w.jobs.start("export",(session.view,tuple(r.event.key for r in session.selection),preview,path))
            else:
                self.w._status("Export cancelled. No file written.")
        else:
            self.w._status("Export cancelled. No file written.")
        dialog.deleteLater()
