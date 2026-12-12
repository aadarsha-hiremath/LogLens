from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, Signal
from PySide6.QtGui import QColor, QFont, QKeyEvent
from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QTableView

from loglens.investigation import Investigation
from loglens.model import EventKey, Result

from .theme import ACCENT, SEVERITY, TEXT, Theme

HEADERS = ("Evidence", "Time (UTC) ↑", "Level", "Source", "Request ID", "Message", "Inclusion")


def timestamp(result: Result, *, full: bool = False) -> str:
    event = result.event
    if event.utc is None:
        return "Unplaced"
    if full:
        return event.utc.isoformat(sep=" ", timespec="microseconds").replace("+00:00", "Z")
    return event.utc.strftime("%H:%M:%S.%f").rstrip("0").rstrip(".") + (" *" if event.time_note else "")


class EventModel(QAbstractTableModel):
    evidence_changed = Signal()
    limit_reached = Signal()

    def __init__(self, theme: Theme, parent=None):
        super().__init__(parent)
        self.session: Investigation | None = None
        self.rows: tuple[Result, ...] = ()
        self._mono = theme.font(13, mono=True)
        self._text = theme.font(13)
        self._message = theme.font(14)
        self._active = theme.font(13, mono=True, weight=QFont.Weight.Medium)

    def replace(self, session: Investigation, rows: tuple[Result, ...]):
        self.beginResetModel()
        self.session, self.rows = session, rows
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(HEADERS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.AccessibleTextRole):
            return HEADERS[section] if 0 <= section < len(HEADERS) else None
        return super().headerData(section, orientation, role)

    def value(self, row: int) -> Result | None:
        return self.rows[row] if 0 <= row < len(self.rows) else None

    def locate(self, key: EventKey | None) -> int:
        return next((i for i, v in enumerate(self.rows) if v.event.key == key), -1)

    def repaint_state(self, key: EventKey | None):
        row = self.locate(key)
        if row != -1:
            index = self.index(row, 0)
            self.dataChanged.emit(index, index, [Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.CheckStateRole,
                                                Qt.ItemDataRole.AccessibleTextRole])

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or self.session is None:
            return None
        result = self.value(index.row())
        if result is None:
            return None
        event, col = result.event, index.column()
        included = self.session.includes(event.key)
        current = self.session.current == event.key
        if role == Qt.ItemDataRole.CheckStateRole and col == 0:
            return Qt.CheckState.Checked if included else Qt.CheckState.Unchecked
        if role == Qt.ItemDataRole.FontRole:
            if col in (1, 4):
                return self._active if current else self._mono
            return self._message if col == 5 else self._text
        if role == Qt.ItemDataRole.ForegroundRole:
            return QColor(SEVERITY.get(event.severity, TEXT) if col == 2 else ACCENT if col == 0 else TEXT)
        if role not in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole, Qt.ItemDataRole.AccessibleTextRole):
            return None
        if col == 0:
            if role == Qt.ItemDataRole.DisplayRole:
                return "›" if current else ""
            selection = "included in evidence" if included else "available for evidence"
            return f"{event.key.alias} line {event.line}: {selection}" + (", inspected" if current else "")
        if col == 1 and role != Qt.ItemDataRole.DisplayRole:
            return " · ".join(x for x in (timestamp(result, full=True), event.time_note) if x)
        return (None, timestamp(result), event.severity.value.title(), event.key.alias,
                event.request or "Unavailable", event.message, self.session.reason_text(result))[col]

    def flags(self, index):
        flags = super().flags(index)
        return flags | Qt.ItemFlag.ItemIsUserCheckable if index.isValid() and index.column() == 0 else flags

    def setData(self, index, value, role=Qt.ItemDataRole.EditRole):
        if not index.isValid() or index.column() != 0 or role != Qt.ItemDataRole.CheckStateRole or self.session is None:
            return False
        checked = value in (Qt.CheckState.Checked, Qt.CheckState.Checked.value)
        key = self.rows[index.row()].event.key
        if not self.session.select(key, checked):
            self.limit_reached.emit()
            return False
        self.repaint_state(key)
        self.evidence_changed.emit()
        return True

    def toggle(self, row):
        check = self.index(row, 0)
        state = self.data(check, Qt.ItemDataRole.CheckStateRole)
        value = Qt.CheckState.Unchecked if state == Qt.CheckState.Checked else Qt.CheckState.Checked
        self.setData(check, value, Qt.ItemDataRole.CheckStateRole)


class Timeline(QTableView):
    open_details = Signal()

    def __init__(self, theme: Theme, parent=None):
        super().__init__(parent)
        self.setAccessibleName("Event timeline")
        self.setAccessibleDescription("Arrow keys inspect a row. Enter focuses event details. Space toggles evidence.")
        self.event_model = EventModel(theme, self)
        self.setModel(self.event_model)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setTabKeyNavigation(False)
        self.setWordWrap(False)
        self.setShowGrid(False)
        self.setMouseTracking(True)
        self.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(max(34, theme.px(27)))
        header = self.horizontalHeader()
        header.setFont(theme.font(13, weight=QFont.Weight.Medium))
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        header.setFixedHeight(max(35, theme.px(22)))
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        for col, width in enumerate((72, 126, 68, 84, 108, 245, 108)):
            header.resizeSection(col, max(width, theme.px(width - 6)))
        header.setStretchLastSection(False)
        self.setColumnWidth(5, 230)

    def fit_columns(self):
        header = self.horizontalHeader()
        if (needed := header.sectionSizeHint(0)) > self.columnWidth(0):
            self.setColumnWidth(0, needed)
        fixed = sum(self.columnWidth(col) for col in (0, 1, 2, 3, 4, 6))
        self.setColumnWidth(5, max(self.fontMetrics().horizontalAdvance("Sample message preview"),
                                   self.viewport().width() - fixed))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit_columns()

    def keyPressEvent(self, event: QKeyEvent):
        index = self.currentIndex()
        if index.isValid() and event.key() == Qt.Key.Key_Space:
            self.event_model.toggle(index.row())
            return
        if index.isValid() and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.open_details.emit()
            return
        super().keyPressEvent(event)
