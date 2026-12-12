from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtGui import QFont, QTextOption
from PySide6.QtWidgets import (QApplication, QCheckBox, QFormLayout, QFrame, QHBoxLayout,
                               QPlainTextEdit, QScrollArea, QSpinBox, QToolButton, QVBoxLayout, QWidget)

from loglens.investigation import Investigation
from loglens.query import Ledger
from loglens.model import Mode, Reason, Result
from loglens.sample import Sample

from .theme import GAP, GROUP, INSET, SEVERITY, SMALL, TEXT, Theme, name
from .timeline import timestamp


class Disclosure(QWidget):
    def __init__(self, title: str, content: QWidget, parent=None):
        super().__init__(parent)
        self.button = name(QToolButton(), title)
        self.button.setText(title)
        self.button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.button.setArrowType(Qt.ArrowType.RightArrow)
        self.button.setCheckable(True)
        self.button.toggled.connect(content.setVisible)
        self.button.toggled.connect(self._arrow)
        self.content = content
        content.hide()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SMALL)
        layout.addWidget(self.button, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(content)

    def _arrow(self, opened: bool):
        self.button.setArrowType(Qt.ArrowType.DownArrow if opened else Qt.ArrowType.RightArrow)


class PagedText(QWidget):
    # The Qt document only lays out one part. Keep the original string for exact copying.
    PART_SIZE = 2048

    def __init__(self, editor, theme, label, feedback):
        super().__init__()
        self.editor = editor
        self._text, self._part = "", -1
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(SMALL)
        outer.addWidget(editor)
        self.controls = QWidget()
        controls = QVBoxLayout(self.controls)
        controls.setContentsMargins(0, 0, 0, 0)
        controls.setSpacing(SMALL)
        navigation = QHBoxLayout()
        navigation.setSpacing(SMALL)
        self.previous = theme.button("Previous", "small")
        self.previous.setAccessibleName(f"Previous {label} part")
        self.next = theme.button("Next", "small")
        self.next.setAccessibleName(f"Next {label} part")
        self.position = theme.label("", 12, role="support")
        navigation.addWidget(self.previous)
        navigation.addWidget(self.position)
        navigation.addWidget(self.next)
        navigation.addStretch()
        controls.addLayout(navigation)
        self.copy = theme.button("Copy all", "small")
        self.copy.setAccessibleName(f"Copy complete {label}")
        self.copy.clicked.connect(lambda: self._copy(feedback, label))
        controls.addWidget(self.copy, 0, Qt.AlignmentFlag.AlignLeft)
        outer.addWidget(self.controls)
        self.previous.clicked.connect(lambda: self._show_part(self._part - 1))
        self.next.clicked.connect(lambda: self._show_part(self._part + 1))
        self.setPlainText("")

    def _copy(self, feedback, label):
        QApplication.clipboard().setText(self._text)
        feedback.emit(f"{label.capitalize()} copied.")

    def setPlainText(self, text):
        if text == self._text and self._part >= 0:
            return
        self._text = text
        self._parts = max(1, (len(text) + self.PART_SIZE - 1) // self.PART_SIZE)
        self._show_part(0)
        self.controls.setVisible(self._parts > 1)

    def _show_part(self, part):
        self._part = part
        start = part * self.PART_SIZE
        self.editor.setPlainText(self._text[start:start+self.PART_SIZE])
        self.position.setText(f"Part {part+1} of {self._parts}")
        self.editor.setAccessibleDescription(self.position.text() if self._parts > 1 else "")
        self.previous.setEnabled(part > 0)
        self.next.setEnabled(part + 1 < self._parts)

    def toPlainText(self):
        return self._text

    def clear(self):
        self.setPlainText("")


class Inspector(QWidget):
    closed = Signal()
    read_original = Signal()
    pivot = Signal(object)
    toggle_evidence = Signal()
    set_context = Signal(object, object)
    clear_context = Signal()
    feedback = Signal(str)

    def __init__(self, theme: Theme, parent=None):
        super().__init__(parent)
        self.theme = theme
        self.setObjectName("inspector")
        self.setAccessibleName("Event details")
        self._result: Result | None = None
        self._sample: Sample | None = None
        outer = QVBoxLayout(self)
        outer.setContentsMargins(1, 1, 1, 1)
        outer.setSpacing(0)
        header = QWidget()
        head = QHBoxLayout(header)
        head.setContentsMargins(INSET, GROUP, INSET, GROUP)
        self.heading = theme.label("Event details", 19, weight=QFont.Weight.DemiBold)
        head.addWidget(self.heading, 1)
        self.close_button = theme.button("Close details", "quiet")
        self.close_button.clicked.connect(self.closed.emit)
        head.addWidget(self.close_button)
        outer.addWidget(header)
        outer.addWidget(self._divider())

        self.scroll = name(QScrollArea(), "Event contents")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        body = QWidget()
        body.setObjectName("inspectorBody")
        self.scroll.setWidget(body)
        content = QVBoxLayout(body)
        content.setContentsMargins(INSET, GROUP, INSET, INSET)
        content.setSpacing(SMALL)
        self.source = theme.label("", 13, weight=QFont.Weight.Medium)
        self.severity = theme.label("", 12, weight=QFont.Weight.DemiBold)
        summary = QHBoxLayout()
        summary.addWidget(self.severity)
        summary.addWidget(self.source)
        summary.addStretch()
        content.addLayout(summary)
        content.addWidget(self._sub("Message"))
        self.message = PagedText(self._editable_text("Full event message", 14, 3), theme,
                                 "event message", self.feedback)
        content.addWidget(self.message)
        metadata = QFormLayout()
        metadata.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        metadata.setVerticalSpacing(GAP)
        metadata.setHorizontalSpacing(SMALL)
        self.utc = theme.label("", 13, mono=True, wrap=True)
        metadata.addRow(theme.label("Time (UTC)", 13, role="support"), self.utc)
        self.request = self._field(metadata, "Request ID", 1)
        self.trace = self._field(metadata, "Trace ID", 2)
        content.addSpacing(GAP)
        content.addLayout(metadata)
        self.time_note = theme.label("", 13, role="warning", wrap=True)
        content.addWidget(self.time_note)
        content.addWidget(self._divider())
        content.addWidget(self._sub("Why this event appears"))
        self.reason = theme.label("", 13, role="support", wrap=True)
        content.addWidget(self.reason)
        pivots = QHBoxLayout()
        self.follow_trace = theme.button("Follow trace")
        self.follow_request = theme.button("Follow request")
        self.follow_trace.clicked.connect(lambda: self.pivot.emit(Mode.TRACE))
        self.follow_request.clicked.connect(lambda: self.pivot.emit(Mode.REQUEST))
        pivots.addWidget(self.follow_trace)
        pivots.addWidget(self.follow_request)
        pivots.addStretch()
        content.addLayout(pivots)
        self.pivot_note = theme.label("", 12, role="support", wrap=True)
        content.addWidget(self.pivot_note)
        content.addWidget(self._divider())
        content.addWidget(self._sub("Original evidence"))
        self.locator = theme.label("", 13, mono=True, wrap=True)
        self.original_time = theme.label("", 13, mono=True, wrap=True)
        content.addWidget(self.locator)
        content.addWidget(self.original_time)
        self.metadata = PagedText(self._editable_text("Original timestamp, component, level and warnings", 13, 4),
                                  theme, "original metadata", self.feedback)
        self.metadata.hide()
        content.addWidget(self.metadata)
        self.original = PagedText(self._editable_text("Original record", 13, 6), theme,
                                  "original record", self.feedback)
        self.raw_panel = Disclosure("Show original record", self.original)
        self.raw_panel.button.toggled.connect(self._show_original)
        content.addWidget(self.raw_panel)
        content.addWidget(self._divider())
        self.context_details = self._context_section()
        content.addWidget(self.context_details)
        content.addStretch()
        outer.addWidget(self.scroll, 1)
        outer.addWidget(self._divider())

        footer = QWidget()
        actions = QHBoxLayout(footer)
        actions.setSpacing(SMALL)
        actions.setContentsMargins(INSET, GROUP, INSET, GROUP)
        self.membership = theme.label("", 12, role="support", wrap=True)
        self.evidence = theme.button("Add to evidence")
        self.evidence.clicked.connect(self.toggle_evidence.emit)
        actions.addWidget(self.membership, 1)
        actions.addWidget(self.evidence)
        outer.addWidget(footer)
        for field in (self.message, self.metadata, self.original):
            field.editor.installEventFilter(self)

    def _sub(self, text):
        return self.theme.label(text, 16, weight=QFont.Weight.DemiBold)

    @staticmethod
    def _divider():
        divider = QFrame()
        divider.setProperty("role", "divider")
        return divider

    def _editable_text(self, label, size, lines):
        box = name(QPlainTextEdit(), label)
        box.setReadOnly(True)
        box.setTabChangesFocus(True)
        box.setFont(self.theme.font(size, mono=True))
        box.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        box.setFixedHeight(box.fontMetrics().lineSpacing() * lines + SMALL)
        box.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        return box

    def _field(self, form, title, lines):
        value = self._editable_text(title, 13, lines)
        row = QHBoxLayout()
        row.setSpacing(GAP)
        row.addWidget(value, 1)
        copy = self.theme.button("Copy", "small")
        copy.setAccessibleName(f"Copy {title}")
        copy.clicked.connect(lambda: self._copy(value, title))
        row.addWidget(copy, 0, Qt.AlignmentFlag.AlignTop)
        form.addRow(self.theme.label(title, 13, role="support"), row)
        return value, copy

    def _copy(self, field, title):
        QApplication.clipboard().setText(field.toPlainText())
        self.feedback.emit(f"{title} copied.")

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.FocusIn and isinstance(watched, (QSpinBox, QPlainTextEdit)):
            # Keep the whole focused field visible within the inspector scroll area.
            center = watched.mapTo(self.scroll.widget(), watched.rect().center())
            self.scroll.ensureVisible(center.x(), center.y(), 0, watched.height() // 2 + SMALL)
        return super().eventFilter(watched, event)

    def _context_section(self):
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SMALL)
        self.context_summary = self.theme.label("", 13, role="support", wrap=True)
        layout.addWidget(self.context_summary)
        settings = QFormLayout()
        self.use_seconds = name(QCheckBox("Nearby time"), "Include nearby time")
        self.use_lines = name(QCheckBox("Source lines"), "Include neighboring source lines")
        self.use_seconds.setChecked(True)
        self.use_lines.setChecked(True)
        self.seconds = name(QSpinBox(), "Nearby seconds")
        self.seconds.setRange(0, 60)
        self.seconds.setValue(1)
        self.lines = name(QSpinBox(), "Neighboring lines")
        self.seconds.installEventFilter(self)
        self.lines.installEventFilter(self)
        self.lines.setRange(1, 20)
        self.lines.setValue(2)
        settings.addRow(self.use_seconds, self.seconds)
        settings.addRow(self.use_lines, self.lines)
        layout.addLayout(settings)
        buttons = QHBoxLayout()
        self.show_context = self.theme.button("Show context")
        self.show_context.clicked.connect(lambda: self.set_context.emit(
            self.seconds.value() if self.use_seconds.isChecked() and self.use_seconds.isEnabled() else None,
            self.lines.value() if self.use_lines.isChecked() else None))
        self.clear = self.theme.button("Clear context", "quiet")
        self.clear.clicked.connect(self.clear_context.emit)
        buttons.addWidget(self.show_context)
        buttons.addWidget(self.clear)
        buttons.addStretch()
        layout.addLayout(buttons)
        return Disclosure("Surrounding context", panel)

    def show_result(self, session: Investigation, sample: Sample, result: Result | None):
        old_key = self._result.event.key if self._result else None
        self._result, self._sample = result, sample
        self.scroll.setEnabled(result is not None)
        self.evidence.setEnabled(result is not None)
        event = result.event if result else None
        if event is None or event.key != old_key:
            self.raw_panel.button.setChecked(False)
            self.context_details.button.setChecked(False)
            self.scroll.verticalScrollBar().setValue(0)
            self.original.clear()
        self.message.setPlainText(event.message if event else "Select a row to inspect its details.")
        self.source.setText(event.key.alias if event else "")
        self.severity.setText(event.severity.value.title() if event else "")
        tone = SEVERITY.get(event.severity, TEXT) if event else TEXT
        self.severity.setStyleSheet(f"color: {tone}")
        self.utc.setText(timestamp(result, full=True) if result else "—")
        self.time_note.setText(event.time_note if event else "")
        self.time_note.setVisible(bool(event and event.time_note))
        for field, text in ((self.request, event.request if event else None), (self.trace, event.trace if event else None)):
            field[0].setPlainText(text or "Unavailable")
            field[1].setEnabled(bool(text))
        self.reason.setText(session.reason_text(result) if result else "")
        namespace = next((s.namespace for s in session.incident.sources if event and s.alias == event.key.alias), None)
        self.follow_trace.setEnabled(bool(event and event.trace))
        self.follow_request.setEnabled(bool(event and event.utc and event.request and namespace))
        self.pivot_note.setText("Declare a source namespace to follow request IDs." if event and event.request and not namespace else "")
        self.pivot_note.setVisible(bool(self.pivot_note.text()))
        self.locator.setText(f"Line {event.line}  ·  Byte {event.key.byte_start} + {event.byte_length}" if event else "")
        real = isinstance(session, Ledger)
        self.original_time.setVisible(not real)
        self.metadata.setVisible(real and bool(event))
        if event and real:
            self.metadata.setPlainText(f"Original time\n{event.original_time or 'Unavailable'}\n"
                                       f"Component · {event.component or 'Absent'}\n"
                                       f"Original level · {event.severity_text or 'Absent'}\n"
                                       + " · ".join(event.warnings))
        else:
            self.original_time.setText(f"Original time\n{event.original_time or 'Unavailable'}" if event else "")
        self.use_seconds.setEnabled(bool(event and event.utc))
        self.seconds.setEnabled(bool(event and event.utc))
        view_context = session.view.context
        self.clear.setEnabled(view_context is not None)
        self.show_context.setEnabled(bool(result and any(reason in result.reasons for reason in (Reason.FIND, Reason.TRACE, Reason.REQUEST))))
        anchor = session.result(view_context.anchor) if view_context else None
        label = "Select a direct result and choose its surrounding time or source lines."
        if isinstance(session, Ledger) and session.anchor:
            a = session.anchor
            label = "\n".join([f"Around {a.key.alias} · line {a.line}. See both timeline sections.",
                               *session.diagnostics])
        elif anchor and view_context:
            event = anchor.event
            labels = [f"Around {event.key.alias} · line {event.line}"]
            for unplaced in (False, True):
                labels.extend(f"Line {r.event.line} · {r.event.message}" for r in session.page(unplaced, 0)
                              if Reason.ADJACENT in r.reasons)
            if view_context.lines is not None:
                source = next(s for s in session.incident.sources if s.alias == event.key.alias)
                labels.extend(f"Rejected record · line {d.line}, byte {d.byte_start} · {d.message}"
                              for d in source.diagnostics if abs(d.line - event.line) <= view_context.lines)
            label = "\n".join(labels)
        self.context_summary.setText(label)
        self.update_evidence(session)

    def _show_original(self, opened: bool):
        if opened and self._result and not self._sample:
            self.original.setPlainText("Checking the original span…")
            self.read_original.emit()
        elif opened and self._sample and self._result:
            self.original.setPlainText(self._sample.original(self._result.event))

    def update_evidence(self, session):
        included = session.current is not None and session.includes(session.current)
        self.membership.setText("Included in evidence" if included else "Available for evidence")
        caption = "Remove from evidence" if included else "Add to evidence"
        self.evidence.setText(caption)
        self.evidence.setAccessibleName(caption)
