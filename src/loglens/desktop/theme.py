from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QPainter, QPalette, QPen
from PySide6.QtWidgets import QApplication, QLabel, QProxyStyle, QPushButton, QStyle, QWidget

from loglens.model import Severity

GAP, SMALL, GROUP, INSET, REGION, LARGE, WIDE = (4, 8, 12, 16, 24, 32, 40)
BG, SIDE, PANEL, RAISED = "#090909", "#0D0D0D", "#111111", "#191919"
TEXT, ACCENT, SECONDARY, MUTED = "#F0EFEC", "#D1D0CB", "#A3A3A3", "#909090"
BORDER, CONTROL, SELECTED = "#292929", "#929292", "#333332"
ERROR, WARNING, INFO = "#E79595", "#D9B57C", "#9AB9D6"
SAN = "IBM Plex Sans"
MONO = "IBM Plex Mono"
SEVERITY = {Severity.ERROR: ERROR, Severity.CRITICAL: ERROR, Severity.WARNING: WARNING,
            Severity.INFO: INFO}


class ContrastStyle(QProxyStyle):
    def drawPrimitive(self, element, option, painter, widget=None):
        primitive = QStyle.PrimitiveElement
        if element not in (primitive.PE_IndicatorCheckBox, primitive.PE_IndicatorItemViewItemCheck):
            super().drawPrimitive(element, option, painter, widget)
            return
        state = QStyle.StateFlag
        checked = bool(option.state & state.State_On)
        enabled = bool(option.state & state.State_Enabled)
        rect = QRectF(option.rect).adjusted(1, 1, -1, -1)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(ACCENT if checked else CONTROL if enabled else MUTED), 2))
        painter.setBrush(QColor(ACCENT if checked else PANEL))
        painter.drawRoundedRect(rect, 2, 2)
        if checked:
            a = QPointF(rect.left() + rect.width() * .22, rect.top() + rect.height() * .53)
            b = QPointF(rect.left() + rect.width() * .44, rect.top() + rect.height() * .74)
            c = QPointF(rect.left() + rect.width() * .79, rect.top() + rect.height() * .28)
            pen = QPen(QColor(BG), 1.7)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.drawLine(a, b)
            painter.drawLine(b, c)
        painter.restore()


class Theme:
    def __init__(self, app: QApplication, scale: float):
        self.scale = scale
        directory = Path(__file__).with_name("fonts")
        self.fonts_loaded = all(QFontDatabase.addApplicationFont(str(directory / name)) >= 0 for name in (
            "IBMPlexSans.ttf", "IBMPlexMono-Regular.ttf", "IBMPlexMono-Medium.ttf",
        ))
        app.setStyle(ContrastStyle("Fusion"))
        app.setFont(self.font(15))
        palette = QPalette()
        for role, color in {
            QPalette.ColorRole.Window: BG, QPalette.ColorRole.Base: PANEL,
            QPalette.ColorRole.AlternateBase: RAISED, QPalette.ColorRole.WindowText: TEXT,
            QPalette.ColorRole.Text: TEXT, QPalette.ColorRole.Button: RAISED,
            QPalette.ColorRole.ButtonText: TEXT, QPalette.ColorRole.PlaceholderText: MUTED,
            QPalette.ColorRole.Highlight: SELECTED, QPalette.ColorRole.HighlightedText: TEXT,
            QPalette.ColorRole.Link: ACCENT,
        }.items():
            palette.setColor(role, QColor(color))
        app.setPalette(palette)
        app.setStyleSheet(self._styles())

    def px(self, value: int) -> int:
        return round(value * self.scale)

    def font(self, size: int, *, mono: bool = False, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
        family = MONO if mono else SAN
        if not self.fonts_loaded:
            family = "Consolas" if mono else "Segoe UI"
        font = QFont(family)
        font.setPixelSize(self.px(size))
        font.setWeight(weight)
        return font

    def label(self, text: str = "", size: int = 15, *, weight: QFont.Weight = QFont.Weight.Normal,
              mono: bool = False, role: str = "", wrap: bool = False) -> QLabel:
        label = QLabel(text)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setFont(self.font(size, mono=mono, weight=weight))
        label.setProperty("role", role)
        label.setWordWrap(wrap)
        return label

    def button(self, text: str, role: str = "") -> QPushButton:
        button = QPushButton(text)
        button.setProperty("role", role)
        button.setFont(self.font(13, weight=QFont.Weight.Medium))
        return button

    def _styles(self) -> str:
        return f"""
            QMainWindow, QWidget#root, QWidget#workspace {{ background: {BG}; color: {TEXT}; }}
            QWidget#sidebar {{ background: {SIDE}; border-right: 1px solid {BORDER}; }}
            QFrame[panel="true"], QWidget#inspector {{ background: {PANEL}; border: 1px solid {BORDER}; border-radius: 9px; }}
            QWidget#inspectorBody {{ background: {PANEL}; border: none; }}
            QScrollArea, QCheckBox {{ background: transparent; border: 2px solid transparent; }}
            QFrame[role="divider"] {{ background: {BORDER}; max-height: 1px; min-height: 1px; border: none; }}
            QLabel {{ color: {TEXT}; background: transparent; border: none; }}
            QLabel[role="support"] {{ color: {SECONDARY}; }} QLabel[role="muted"] {{ color: {MUTED}; }}
            QLabel[role="warning"] {{ color: {WARNING}; }} QLabel[role="error"] {{ color: {ERROR}; }}
            QPushButton, QToolButton, QLineEdit, QComboBox, QSpinBox {{
                color: {TEXT}; background: {RAISED}; border: 1px solid {CONTROL}; border-radius: 5px;
                padding: {self.px(5)}px {self.px(9)}px; min-height: {self.px(24)}px;
            }}
            QPushButton:hover, QToolButton:hover {{ background: {SELECTED}; }}
            QPushButton:pressed, QToolButton:pressed {{ background: {PANEL}; }}
            QPushButton[role="primary"] {{ background: {ACCENT}; color: {BG}; border-color: {ACCENT}; }}
            QPushButton[role="primary"]:hover {{ background: {TEXT}; }}
            QPushButton[role="remove"]:hover {{ border-color: {ERROR}; color: {ERROR}; }}
            QPushButton[role="nav"] {{ border: 2px solid transparent; text-align: left; background: transparent; color: {ACCENT}; padding: 8px; }}
            QPushButton[role="nav"]:checked {{ border-left-color: {ACCENT}; color: {TEXT}; background: {SELECTED}; }}
            QPushButton[role="nav"]:hover {{ background: {RAISED}; }}
            QPushButton[role="tab"] {{ background: transparent; color: {SECONDARY}; border-color: transparent; }}
            QPushButton[role="tab"]:checked {{ background: {RAISED}; color: {TEXT}; border-color: {CONTROL}; }}
            QPushButton[role="quiet"] {{ background: transparent; border-color: {CONTROL}; }}
            QPushButton[role="small"] {{ min-height: {self.px(18)}px; padding: 2px {SMALL}px; }}
            QPushButton:disabled, QPushButton[role="primary"]:disabled {{ color: {MUTED}; background: {PANEL}; border-color: {BORDER}; }}
            QPushButton:focus, QPushButton[role="nav"]:focus, QPushButton[role="tab"]:focus,
            QLineEdit:focus, QComboBox:focus, QScrollArea:focus, QPlainTextEdit:focus {{ border: 2px solid {ACCENT}; }}
            QPushButton[role="primary"]:enabled:focus {{
                background: {BG}; color: {TEXT}; border: 2px solid {ACCENT};
            }}
            QPushButton[role="primary"]:enabled:focus:hover {{ background: {SELECTED}; }}
            QLineEdit {{ background: {BG}; }}
            QPlainTextEdit {{ background: {BG}; color: {TEXT}; border: 1px solid {BORDER}; border-radius: 5px; }}
            QListWidget {{ background: {PANEL}; color: {TEXT}; border: 1px solid {BORDER}; }}
            QListWidget::item {{ padding: {GROUP}px; border-bottom: 1px solid {BORDER}; }}
            QListWidget::item:selected {{ background: {SELECTED}; }}
            QListWidget:focus, QSpinBox:focus, QCheckBox:focus, QToolButton:focus {{ border: 2px solid {ACCENT}; }}
            QTableView {{ background: {PANEL}; gridline-color: {BORDER}; border: 1px solid {BORDER}; outline: 0; }}
            QTableView:focus {{ border: 2px solid {ACCENT}; }}
            QTableView::item {{ border-bottom: 1px solid {BORDER}; padding: 0 4px; }}
            QTableView::item:hover:!selected, QListWidget::item:hover:!selected {{ background: #232323; }}
            QHeaderView::section {{ background: {RAISED}; color: {SECONDARY}; border: 0; border-bottom: 1px solid {BORDER}; padding-left: {SMALL}px; }}
            QTableView::item:selected {{ background: {SELECTED}; color: {TEXT}; }}
            QScrollBar:vertical {{ width: {GROUP}px; background: {PANEL}; }}
            QScrollBar:horizontal {{ height: {GROUP}px; background: {PANEL}; }}
            QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
            QScrollBar::handle:hover {{ background: {ACCENT}; }}
            QScrollBar::handle {{ background: {CONTROL}; min-height: 22px; min-width: 22px; border-radius: 3px; }}
            QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
            QStatusBar {{ color: {SECONDARY}; background: {SIDE}; }}
            QSplitter::handle {{ background: {BG}; }} QSplitter::handle:hover {{ background: {BORDER}; }}
            QToolTip {{ border: 1px solid {CONTROL}; color: {TEXT}; background: {RAISED}; }}
        """


def name(widget: QWidget, label: str):
    widget.setAccessibleName(label)
    return widget
