from dataclasses import replace
from datetime import datetime, timedelta
from html import escape

from PySide6.QtCore import QSignalBlocker, QTimer, Qt
from PySide6.QtGui import QColor, QFont, QKeySequence, QPainter, QPen, QPixmap, QShortcut
from PySide6.QtWidgets import (QBoxLayout, QButtonGroup, QCheckBox, QDialog, QDialogButtonBox,
                               QFormLayout, QFrame, QGridLayout, QHBoxLayout, QLineEdit,
                               QPlainTextEdit, QMainWindow, QScrollArea, QSplitter, QStackedWidget,
                               QVBoxLayout, QWidget)

from loglens.investigation import PAGE_SIZE, Investigation
from loglens.model import Context, Mode, Reason, Severity
from loglens.sample import Sample, checkout

from loglens.query import Ledger
from .handoff import Evidence, Sources, Verify
from .jobs import Jobs
from .inspector import Inspector
from .theme import ACCENT, GAP, GROUP, INSET, LARGE, REGION, SMALL, Theme, name
from .timeline import Timeline


class Window(QMainWindow):
    def __init__(self, theme: Theme):
        super().__init__()
        self.theme = theme
        self.session: Investigation | Ledger | None = None
        self.sample: Sample | None = None
        self.unplaced = False
        self.page = 0
        self.route = "Investigation"
        self.compact = None
        self.details_open = False
        self._scope_message = ""
        self.setWindowTitle("LogLens")
        self.setAccessibleName("LogLens")
        self.setMinimumSize(700, 560)
        root = QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.shell = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.shell.setContentsMargins(0, 0, 0, 0)
        self.shell.setSpacing(0)
        layout.addLayout(self.shell, 1)
        self.sidebar = self._navigation()
        self.shell.addWidget(self.sidebar)
        self.pages = QStackedWidget()
        self.shell.addWidget(self.pages, 1)
        self.investigation_page = self._investigation_page()
        self.jobs = Jobs(self)
        self.sources, self.evidence, self.verifier = Sources(self), Evidence(self), Verify(self)
        self.sources_page, self.source_list = self.sources.page, self.sources.list
        self.evidence_page, self.evidence_list = self.evidence.page, self.evidence.list
        self.remove_selected = self.evidence.remove
        self.verify_page = self.verifier.page
        self._back_page = False
        self.route_pages = {"Investigation": self.investigation_page, "Sources": self.sources_page,
                            "Evidence": self.evidence_page, "Verify": self.verify_page}
        self.route_pages = {route: page if route == "Investigation" else self._scrollable(page, route)
                            for route, page in self.route_pages.items()}
        for page in self.route_pages.values():
            self.pages.addWidget(page)
        status = self.statusBar()
        status.setAccessibleName("Investigation status")
        status.setSizeGripEnabled(False)
        status.showMessage("No capture open")
        self.mode_label = theme.label("Local workspace", 12, role="support")
        self.cancel = theme.button("Cancel", "small")
        self.cancel.clicked.connect(self.jobs.cancel)
        status.addPermanentWidget(self.cancel)
        self.cancel.hide()
        status.addPermanentWidget(self.mode_label)
        find_key = QShortcut(QKeySequence.StandardKey.Find, self)
        find_key.activated.connect(self._focus_find)
        escape = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        escape.activated.connect(self._escape_details)
        self.resize(1280, 800)

    def _navigation(self) -> QWidget:
        sidebar = QWidget()
        sidebar.setObjectName("sidebar")
        sidebar.setAccessibleName("Workspace navigation")
        scaled = self.theme.scale > 1.4
        nav = QGridLayout(sidebar) if scaled else QVBoxLayout(sidebar)
        margins = (SMALL,) * 4 if scaled else (INSET, REGION, INSET, INSET)
        nav.setContentsMargins(*margins)
        nav.setSpacing(SMALL)
        brand = QWidget()
        brand_layout = QHBoxLayout(brand)
        brand_layout.setContentsMargins(0, 0, 0, 0)
        brand_layout.setSpacing(SMALL)
        mark = self.theme.label()
        image = QPixmap(26, 24)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor(ACCENT))
        pen.setWidth(7)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.drawLine(4, 17, 11, 5)
        painter.drawLine(15, 19, 22, 7)
        painter.end()
        mark.setPixmap(image)
        brand_layout.addWidget(mark)
        self.wordmark = self.theme.label("LogLens", 22, weight=QFont.Weight.DemiBold)
        brand_layout.addWidget(self.wordmark)
        brand_layout.addStretch()
        if scaled:
            nav.addWidget(brand, 0, 0, 1, 4)
        else:
            nav.addWidget(brand)
            nav.addSpacing(INSET)
        self.nav_buttons = {}
        self.nav_group = QButtonGroup(sidebar)
        for index, route in enumerate(("Investigation", "Sources", "Evidence", "Verify")):
            button = self.theme.button(route, "nav")
            button.setFont(self.theme.font(15, weight=QFont.Weight.Medium))
            button.setCheckable(True)
            self.nav_group.addButton(button)
            self.nav_buttons[route] = button
            if scaled:
                nav.addWidget(button, 1, index)
            else:
                nav.addWidget(button)
            button.clicked.connect(lambda checked=False, target=route: self.navigate(target))
        self.nav_buttons["Investigation"].setChecked(True)
        if not scaled:
            nav.addStretch()
        return sidebar

    def _page_layout(self, widget):
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(REGION, INSET, REGION, SMALL)
        layout.setSpacing(SMALL)
        return layout

    def _heading(self, title, trail):
        heading = QVBoxLayout()
        heading.setSpacing(GAP)
        heading.addWidget(self.theme.label(trail, 13, role="muted"))
        heading.addWidget(self.theme.label(title, 32, weight=QFont.Weight.DemiBold))
        return heading

    def _investigation_page(self):
        page = QWidget()
        page.setObjectName("workspace")
        stack = self.stage = QStackedWidget(page)
        wrapper = QVBoxLayout(page)
        wrapper.setContentsMargins(0, 0, 0, 0)
        wrapper.addWidget(stack)

        empty = QWidget()
        welcome = self._page_layout(empty)
        welcome.addLayout(self._heading("Investigation", "Workspace  ›  Current session"))
        box = QFrame()
        box.setProperty("panel", True)
        intro = QVBoxLayout(box)
        intro.setContentsMargins(REGION, REGION, REGION, REGION)
        intro.setSpacing(GROUP)
        intro.addWidget(self.theme.label("No capture open", 19, weight=QFont.Weight.DemiBold, wrap=True))
        intro.addWidget(self.theme.label("Open two to five captured logs to investigate them locally, or explore a synthetic checkout incident.", role="support", wrap=True))
        self.open_files = self.theme.button("Open files…", "primary")
        self.open_files.clicked.connect(lambda: self.navigate("Sources"))
        intro.addWidget(self.open_files, 0, Qt.AlignmentFlag.AlignLeft)
        self.open_sample = self.theme.button("Load sample incident")
        self.open_sample.clicked.connect(self.load_sample)
        intro.addWidget(self.open_sample, 0, Qt.AlignmentFlag.AlignLeft)
        welcome.addWidget(box)
        welcome.addStretch()
        stack.addWidget(self._scrollable(empty, "First launch") if self.theme.scale > 1.4 else empty)

        active = QWidget()
        active_layout = self._page_layout(active)
        self.splitter = name(QSplitter(Qt.Orientation.Horizontal), "Investigation and event details")
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setHandleWidth(INSET)
        central = self._timeline_region()
        self.central = self._scrollable(central, "Investigation workspace") if self.theme.scale > 1.4 else central
        self.inspector = Inspector(self.theme)
        self.inspector.closed.connect(self.close_details)
        self.inspector.pivot.connect(self._pivot)
        self.inspector.set_context.connect(self._context)
        self.inspector.clear_context.connect(self._clear_context)
        self.inspector.toggle_evidence.connect(self._toggle_current)
        self.inspector.feedback.connect(self._status)
        self.inspector.read_original.connect(lambda: self.jobs.start("original", (self.session.view, self.session.current)))
        self.splitter.addWidget(self.central)
        self.splitter.addWidget(self.inspector)
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 0)
        active_layout.addWidget(self.splitter)
        stack.addWidget(active)
        return page

    @staticmethod
    def _scrollable(content, label):
        scroll = name(QScrollArea(), label)
        scroll.setWidgetResizable(True)
        scroll.setWidget(content)
        return scroll

    def _timeline_region(self):
        central = QWidget()
        layout = QVBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(GAP)
        scaled = self.theme.scale > 1.4
        title = QVBoxLayout() if scaled else QHBoxLayout()
        title.addLayout(self._heading("Investigation", "Workspace  ›  Current session"), 1)
        self.review = self.theme.button("Review evidence", "primary")
        self.review.clicked.connect(lambda: self.navigate("Evidence"))
        title.addWidget(self.review, 0, Qt.AlignmentFlag.AlignLeft if scaled else Qt.AlignmentFlag.AlignBottom)
        layout.addLayout(title)
        summary = QFrame()
        summary.setProperty("panel", True)
        group = QGridLayout(summary)
        group.setContentsMargins(INSET, SMALL, INSET, SMALL)
        group.setVerticalSpacing(GAP)
        group.setHorizontalSpacing(GROUP)
        self.summary = []
        for col, label in enumerate(("Current investigation", "Sources open", "Evidence selected")):
            group.addWidget(self.theme.label(label, 12, role="support", wrap=True), 0, col)
            value = self.theme.label("", 26 if col == 0 else 22, weight=QFont.Weight.DemiBold, wrap=True)
            group.addWidget(value, 1, col)
            self.summary.append(value)
        group.setColumnStretch(0, 2)
        group.setColumnStretch(1, 1)
        group.setColumnStretch(2, 1)
        layout.addWidget(summary)

        tools = QGridLayout()
        tools.setSpacing(SMALL)
        self.range = self.theme.button("All times")
        self.range.clicked.connect(lambda: self._options(True))
        self.find = name(QLineEdit(), "Find in messages")
        self.find.setPlaceholderText("Find in messages  (Ctrl+F)")
        self.find.setMaxLength(8192)
        self.find.setFont(self.theme.font(13))
        self.find.returnPressed.connect(self._find)
        self.filters = self.theme.button("Filters")
        self.filters.clicked.connect(lambda: self._options(False))
        submit = self.theme.button("Find")
        submit.clicked.connect(self._find)
        if scaled:
            tools.addWidget(self.find, 0, 0, 1, 2)
            tools.addWidget(submit, 0, 2)
            tools.addWidget(self.range, 1, 0)
            tools.addWidget(self.filters, 1, 1)
        else:
            tools.addWidget(self.range, 0, 0)
            tools.addWidget(self.find, 0, 1)
            tools.addWidget(self.filters, 0, 2)
            tools.addWidget(submit, 0, 3)
        tools.setColumnStretch(1, 1)
        layout.addLayout(tools)
        applied = QHBoxLayout()
        self.scope = self.theme.label("", 13, role="support", wrap=True)
        self.scope.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        applied.addWidget(self.scope, 1)
        self.clear_pivot = self.theme.button("Clear pivot", "quiet")
        self.clear_pivot.clicked.connect(self._clear_pivot)
        applied.addWidget(self.clear_pivot)
        layout.addLayout(applied)
        self.scope_notice = self.theme.label("", 12, role="warning", wrap=True)
        layout.addWidget(self.scope_notice)
        headings = QHBoxLayout()
        timeline_title = self.theme.label("Event timeline", 19, weight=QFont.Weight.DemiBold)
        if scaled:
            layout.addWidget(timeline_title)
        else:
            headings.addWidget(timeline_title, 1)
        self.timed = self.theme.button("Timed", "tab")
        self.untimed = self.theme.button("Unplaced", "tab")
        section = QButtonGroup(self)
        for button, unplaced in ((self.timed, False), (self.untimed, True)):
            button.setCheckable(True)
            section.addButton(button)
            button.clicked.connect(lambda checked=False, value=unplaced: self._section(value))
            headings.addWidget(button)
        self.open_details_button = self.theme.button("Event details")
        self.open_details_button.clicked.connect(self.open_details)
        headings.addWidget(self.open_details_button)
        if scaled:
            headings.addStretch()
        layout.addLayout(headings)
        self.table = Timeline(self.theme)
        if scaled:
            self.table.setMinimumHeight(self.table.horizontalHeader().height()
                                        + 3 * self.table.verticalHeader().defaultSectionSize()
                                        + self.table.horizontalScrollBar().sizeHint().height() + GAP)
        self.table.selectionModel().currentRowChanged.connect(self._inspect_row)
        self.table.event_model.evidence_changed.connect(self._selection_changed)
        self.table.open_details.connect(self.open_details)
        self.table.event_model.limit_reached.connect(
            lambda: self._status("200 records selected. Remove a record before adding another."))
        self.no_results = self.theme.label("No events match. Try a different literal, UTC range or source filter.", role="support", wrap=True)
        layout.addWidget(self.no_results)
        layout.addWidget(self.table, 1)
        footer = QHBoxLayout()
        self.page_summary = self.theme.label("", 12, role="support")
        footer.addWidget(self.page_summary, 1)
        self.previous = self.theme.button("Previous", "small")
        self.next = self.theme.button("Next", "small")
        self.previous.clicked.connect(lambda: self._page(-1))
        self.next.clicked.connect(lambda: self._page(1))
        footer.addWidget(self.previous)
        footer.addWidget(self.next)
        layout.addLayout(footer)
        return central

    def closeEvent(self, event):
        if self.jobs.worker.isRunning():
            event.ignore()
            self.jobs.shutdown()
        else:
            super().closeEvent(event)

    def _status(self, text):
        self.statusBar().showMessage(text)

    def navigate(self, route):
        self.route = route
        self.nav_buttons[route].setChecked(True)
        self.pages.setCurrentWidget(self.route_pages[route])
        self._update_secondary()
        if route == "Investigation":
            if self.session:
                self.close_details()
            else:
                self.open_files.setFocus()
        elif route == "Sources":
            self.sources.choose.setFocus()
        elif route == 'Verify':
            self.verifier.load.setFocus()
        elif route == "Evidence":
            (self.evidence_list if self.evidence_list.count() else self.evidence.back).setFocus()

    def load_sample(self):
        self.sample = checkout()
        self.session = Investigation(self.sample.incident)
        self.unplaced = False
        self.page = 0
        self.stage.setCurrentIndex(1)
        self.mode_label.setText("Sample data · Local workspace")
        self._status("Synthetic checkout incident loaded. No real files were opened.")
        self._layout_mode()
        self._refresh()
        self._focus(self.table)

    def _focus(self, widget):
        widget.setFocus()
        if isinstance(self.central, QScrollArea) and self.central.isAncestorOf(widget):
            self._reveal(widget)
            # Qt updates scroll-area layout and caret visibility after a focus transition.
            QTimer.singleShot(0, self, lambda: self._reveal(widget) if widget.hasFocus() else None)

    def _reveal(self, widget):
        center = widget.mapTo(self.central.widget(), widget.rect().center())
        viewport = self.central.viewport()
        x_margin = min(widget.width() // 2 + SMALL, viewport.width() // 2)
        y_margin = min(widget.height() // 2 + SMALL, viewport.height() // 2)
        self.central.ensureVisible(center.x(), center.y(), x_margin, y_margin)

    def _focus_find(self):
        if self.session:
            self.navigate("Investigation")
            self.find.selectAll()
            self._focus(self.find)

    def _update_secondary(self):
        if self.route == "Sources":
            self.sources.refresh(self.session)
        if self.route == "Evidence":
            self.evidence.refresh(self.session)

    def _remove_from_list(self):
        index = self.evidence_list.currentRow()
        if self.session and 0 <= index < len(self.session.selection):
            key = self.session.selection[index].event.key
            self.session.select(key, False)
            self.table.event_model.repaint_state(key)
            self._selection_changed()
            if self.evidence_list.count():
                self.evidence_list.setCurrentRow(min(index, self.evidence_list.count() - 1))
                self.evidence_list.setFocus()
            else:
                self.evidence.back.setFocus()

    def _selection_changed(self):
        if not self.session:
            return
        count = len(self.session.selection)
        self.summary[2].setText(str(count))
        self.review.setEnabled(count > 0)
        self.inspector.update_evidence(self.session)
        self._scope_message = ""
        self.scope_notice.hide()
        self._update_secondary()
        self._status(f"{count} {'record' if count == 1 else 'records'} selected for evidence.")

    def _toggle_current(self):
        if self.session and self.session.current is not None:
            model = self.table.event_model
            model.toggle(model.locate(self.session.current))

    def _find(self):
        view = self.session.view
        self._apply(replace(view, mode=Mode.FIND, literal=self.find.text(), identifier="", namespace=None, context=None))

    def _clear_pivot(self):
        self._apply(replace(self.session.view, mode=Mode.FIND, identifier="", namespace=None, context=None))

    def _pivot(self, mode: Mode):
        result = self.inspector._result
        if result:
            try:
                view = self.session.pivot(mode, result.event)
            except ValueError as error:
                self._status(str(error))
                return
            self.close_details()
            self._apply(view)
            if mode is Mode.REQUEST:
                self._focus(self.range)

    def _context(self, seconds, lines):
        result = self.session.result(self.session.current)
        if not result or (seconds is None and lines is None):
            self._status("Choose a direct result and at least one context range.")
            return
        if not any(reason in result.reasons for reason in (Reason.FIND, Reason.TRACE, Reason.REQUEST)):
            self._status("Choose a direct result before setting context.")
            return
        self._apply(replace(self.session.view, context=Context(result.event.key, seconds, lines)), reset_section=False)

    def _clear_context(self):
        self._apply(replace(self.session.view, context=None), reset_section=False)

    def _apply(self, view, *, reset_section=True):
        if isinstance(self.session, Ledger):
            if view.start and view.end and view.start > view.end:
                raise ValueError("End UTC must be at or after Start UTC.")
            self._query(view, False if reset_section else self.unplaced)
            return
        removed, cleared = self.session.apply(view)
        if reset_section:
            self.unplaced = False
        self.page = 0
        self._applied(removed, cleared)

    def _query(self, view, unplaced, edge=None, previous=False):
        keys = tuple(r.event.key for r in self.session.selection)
        self.jobs.start("query", (view, keys, unplaced, edge, previous))

    def _applied(self, removed, cleared):
        notes = ["Context cleared because its anchor left the view."] if cleared else []
        if removed:
            notes.append(f"Removed from evidence: {removed}. Still selected: {len(self.session.selection)}.")
        self._scope_message = " ".join(notes)
        if self._scope_message:
            self._status(self._scope_message)
        self._refresh()

    def _section(self, unplaced):
        if isinstance(self.session, Ledger):
            self._query(self.session.view, unplaced)
            return
        self.unplaced, self.page = unplaced, 0
        self._refresh()

    def _page(self, step):
        if isinstance(self.session, Ledger):
            self._query(self.session.view, self.unplaced, self.session.cursor(step < 0), step < 0)
            return
        self.page += step
        self._refresh()
        self._focus(self.table)

    def _refresh(self):
        session = self.session
        real = isinstance(session, Ledger)
        rows = session.batch.rows if real else session.page(self.unplaced, self.page)
        qt_model, selection = self.table.event_model, self.table.selectionModel()
        with QSignalBlocker(selection):
            qt_model.replace(session, rows)
            row = qt_model.locate(session.current)
            if row < 0 and rows:
                row = min(range(len(rows)), key=lambda r: rows[r].event.severity is not Severity.ERROR)
            if row >= 0:
                self.table.setCurrentIndex(qt_model.index(row, 1))
            self._inspect_row(self.table.currentIndex())
        self.summary[0].setText(session.incident.title)
        self.summary[1].setText(str(len(session.incident.sources)))
        self.summary[2].setText(str(len(session.selection)))
        self.review.setEnabled(bool(session.selection))
        self.timed.setChecked(not self.unplaced)
        self.untimed.setChecked(self.unplaced)
        self.timed.setText("Timed" if real else f"Timed ({session.count(False)})")
        self.untimed.setText("Unplaced" if real else f"Unplaced ({session.count(True)})")
        self.no_results.setVisible(not rows)
        self.table.setVisible(bool(rows))
        self.open_details_button.setEnabled(bool(rows))
        self.scope_notice.setText(self._scope_message)
        self.scope_notice.setVisible(bool(self._scope_message))
        shown = self.page * PAGE_SIZE + len(rows)
        count = None if real else session.count(self.unplaced)
        suffix = " events" if real else f" of {count} events"
        self.page_summary.setText(f"{self.page * PAGE_SIZE + 1}–{shown}{suffix}" if rows else "0 events")
        self.previous.setEnabled(self.page > 0)
        self.next.setEnabled((session.batch.more or self._back_page) if real else shown < count)
        self._scope_labels()

    def _scope_labels(self):
        view = self.session.view
        self.find.setText(view.literal)
        if view.mode is Mode.FIND:
            details = f'Literal “{view.literal}”' if view.literal else (
                "Within filters" if view.sources or view.severities or view.component or view.start or view.end else "All messages")
        else:
            details = f"{view.mode.value.title()} {view.identifier}"
            if view.namespace:
                details += f" in {view.namespace} · Reused IDs can match multiple events."
        if view.sources:
            details += " · " + ", ".join(sorted(view.sources))
        if view.severities:
            details += " · " + ", ".join(sorted(v.value.title() for v in view.severities))
        if view.component:
            details += f" · Component {view.component}"
        if view.start or view.end:
            details += f" · UTC {self._short(view.start) or 'any start'} to {self._short(view.end) or 'any end'}"
        if view.components:
            details += " · Components " + ", ".join(sorted(view.components))
        if view.context:
            details += " · Context included"
        self.scope.setAccessibleDescription(details)
        limit = 36 if self.theme.scale > 1.4 else 64
        self.scope.setText(details if len(details) <= limit else details[:limit-1] + "…")
        self.scope.setToolTip("<p>" + escape(details) + "</p>" if len(details) > limit else "")
        self.clear_pivot.setVisible(view.mode is not Mode.FIND)
        self.range.setText("UTC range set" if view.start or view.end else "All times")
        total = len(view.sources) + len(view.severities) + bool(view.component) + len(view.components)
        self.filters.setText(f"Filters ({total})" if total else "Filters")

    @staticmethod
    def _short(stamp):
        return stamp.isoformat(sep=" ", timespec="microseconds").replace("+00:00", "Z") if stamp else ""

    def _inspect_row(self, current, _previous=None):
        if self.session is None:
            return
        model = self.table.event_model
        result = model.value(current.row()) if current.isValid() else None
        old = self.session.current
        self.session.current = result.event.key if result else None
        model.repaint_state(old)
        model.repaint_state(self.session.current)
        self.inspector.show_result(self.session, self.sample, result)
        if result and isinstance(self.session, Ledger):
            self.jobs.start("inspect", (self.session.view, result.event.key))

    def _options(self, dates):
        view = self.session.view
        popup = QDialog(self)
        popup.setWindowTitle("UTC range" if dates else "Filters")
        layout = QVBoxLayout(popup)
        if self.theme.scale > 1.4:
            form_body = QWidget()
            form = QFormLayout(form_body)
            scroll = self._scrollable(form_body, "UTC fields" if dates else "Filter fields")
            layout.addWidget(scroll, 1)
            popup.resize(min(self.width() - REGION, 650), min(self.height() - LARGE, 620))
        else:
            form = QFormLayout()
            layout.addLayout(form)
        error = self.theme.label("", 13, role="error", wrap=True)
        popup.setMinimumWidth(440)
        if dates:
            formlabel = self.theme.label("Enter an ISO timestamp ending in Z. Bounds are inclusive.", 13, role="support", wrap=True)
            form.addRow(formlabel)
            start, end = name(QLineEdit(self._short(view.start)), "Start UTC"), name(QLineEdit(self._short(view.end)), "End UTC")
            form.addRow("Start UTC", start)
            form.addRow("End UTC", end)
            def updated():
                return replace(view, start=self._parse_utc(start.text()), end=self._parse_utc(end.text()))
        else:
            sources, severities = {}, {}
            for source in self.session.incident.sources:
                box = QCheckBox(source.alias)
                box.setChecked(source.alias in view.sources)
                sources[source.alias] = box
                form.addRow("Sources" if len(sources) == 1 else "", box)
            component = name(QLineEdit(view.component), "Component")
            alternatives = name(QPlainTextEdit(), "Components, one per line")
            alternatives.setPlaceholderText("One component per line")
            alternatives.setTabChangesFocus(True)
            alternatives.setFixedHeight(self.theme.px(78))
            alternatives.setPlainText("\n".join(sorted(view.components)) or view.component)
            if view.mode == Mode.FIND:
                for severity in Severity:
                    box = QCheckBox(severity.value.title())
                    box.setChecked(severity in view.severities)
                    severities[severity] = box
                    form.addRow("Severity" if len(severities) == 1 else "", box)
                if isinstance(self.session, Ledger):
                    form.addRow("Components", alternatives)
                else:
                    form.addRow("Component", component)
            def updated():
                real = isinstance(self.session, Ledger)
                values = alternatives.toPlainText().splitlines() if real and view.mode == Mode.FIND else []
                return replace(view, components=frozenset(values), sources=frozenset(k for k, box in sources.items() if box.isChecked()),
                               severities=frozenset(k for k, box in severities.items() if box.isChecked()),
                               component=component.text() if not real and view.mode == Mode.FIND else "")
        layout.addWidget(error)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        layout.addWidget(buttons)
        accept = buttons.button(QDialogButtonBox.StandardButton.Ok)
        accept.setText("Apply range" if dates else "Apply filters")
        def apply():
            try:
                self._apply(updated())
            except ValueError as problem:
                error.setText(str(problem))
                return
            popup.accept()
        buttons.accepted.connect(apply)
        buttons.rejected.connect(popup.reject)
        popup.finished.connect(lambda code: self._focus(self.range if dates else self.filters))
        popup.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        popup.open()

    @staticmethod
    def _parse_utc(text):
        import re
        text = text.strip()
        if not text:
            return None
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z", text):
            raise ValueError("Use YYYY-MM-DDTHH:MM:SSZ with up to six fractional digits.")
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError as error:
            raise ValueError("Enter a valid UTC date and time.") from error
        if parsed.utcoffset() != timedelta(0):
            raise ValueError("Enter a UTC timestamp ending in Z.")
        return parsed

    def open_details(self):
        if self.session and self.session.current:
            self.details_open = True
            self._show_regions()
            self.inspector.scroll.setFocus()

    def close_details(self):
        self.details_open = False
        self._show_regions()
        if self.session:
            self._focus(self.table)

    def _escape_details(self):
        focus = self.focusWidget()
        if self.route == "Investigation" and focus and self.inspector.isAncestorOf(focus):
            self.close_details()

    def _layout_mode(self):
        if not hasattr(self, "inspector"):
            return
        top_nav = self.theme.scale > 1.4
        compact = top_nav or self.width() < 1100
        if top_nav:
            self.shell.setDirection(QBoxLayout.Direction.TopToBottom)
        else:
            self.sidebar.setFixedWidth(136 if compact else min(242, int(self.width() * .142)))
        if self.compact != compact:
            self.wordmark.setFont(self.theme.font(17 if compact and not top_nav else 22, weight=QFont.Weight.DemiBold))
            focus = self.focusWidget()
            self.compact = compact
            self.details_open = compact and focus is not None and self.inspector.isAncestorOf(focus)
            self._show_regions()
            if not compact:
                self.splitter.setSizes((self.width() * 2 // 3, min(396, self.width() // 4)))

    def _show_regions(self):
        if not hasattr(self, "open_details_button"):
            return
        self.open_details_button.setVisible(bool(self.compact))
        self.inspector.close_button.setVisible(bool(self.compact))
        self.inspector.setVisible(not self.compact or self.details_open)
        self.central.setVisible(not self.compact or not self.details_open)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._layout_mode()
