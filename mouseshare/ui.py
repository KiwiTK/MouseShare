"""Presentation-only desktop widgets. No input capture or network behavior lives here."""
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPalette, QPen
from PySide6.QtWidgets import (QDialog, QGridLayout, QHBoxLayout, QProxyStyle,
                               QStyle, QVBoxLayout)

from .branding import line_icon, pointer
from .i18n import render, tr
from .i18n_widgets import QFrame, QLabel, QPushButton, QWidget

# Compact, flat palette shared by the style sheet and custom painting.
# Deep teal keeps the brand but drops the soft gradient look of earlier builds.
BG = "#f7f8f9"
SURFACE = "#ffffff"
LINE = "#e3e7ea"
LINE_STRONG = "#cbd3d7"
INK = "#1c272b"
INK_2 = "#5a686e"
INK_3 = "#8c999f"
ACCENT = "#1c6e63"
ACCENT_HOVER = "#175c53"
ACCENT_PRESS = "#124a43"
ACCENT_SOFT = "#e8f1ef"
ACCENT_LINE = "#b6d6d1"
ACCENT_INK = "#155c53"
WARN = "#b57618"
WARN_INK = "#8a550b"
WARN_SOFT = "#fbf2e2"
WARN_LINE = "#e8cf9e"

# (text, background) per status tone; status is always spelled out, never color alone.
TONES = {
    "active": (ACCENT_INK, ACCENT_SOFT, ACCENT),
    "warning": (WARN_INK, WARN_SOFT, WARN),
    "idle": ("#55666c", "#e9eef0", "#9aa7ac"),
    "paired": (ACCENT_INK, "#eef7f5", "#5fb3a5"),
}

STYLE = """
QWidget { color: @INK@; font-size: 13px; }
QMainWindow, QDialog { background: @BG@; }
QWidget#shell, QWidget#page { background: @BG@; }
QFrame#tabbar { background: @SURFACE@; border-bottom: 1px solid @LINE@; }
QFrame#card { background: @SURFACE@; border: 1px solid @LINE@; border-radius: 6px; }
QFrame#canvas { border: 1px solid @LINE@; border-radius: 6px; background: @SURFACE@; }
QFrame#footer { background: @SURFACE@; border-top: 1px solid @LINE@; }
QLabel { background: transparent; }
QLabel#brand { font-size: 12px; font-weight: 600; }
QLabel#title { font-size: 15px; font-weight: 600; }
QLabel#section { font-size: 12px; font-weight: 600; }
QLabel#eyebrow { color: @INK_3@; font-size: 10px; font-weight: 500; }
QLabel#hint, QLabel#subtitle { color: @INK_2@; font-size: 11px; }
QLabel#hint[tone="warning"] { color: @WARN_INK@; }
QLabel#subtitle { font-size: 11px; }
QLabel#state { font-size: 14px; font-weight: 600; }
QLabel#chip { color: @INK_2@; background: @BG@; border: 1px solid @LINE@;
    border-radius: 6px; padding: 3px 9px; font-size: 12px; }
QLabel#statusBadge { border-radius: 6px; padding: 4px 10px 4px 22px; font-size: 11px; font-weight: 500; }
QLabel#kbd { color: @INK@; background: @BG@; border: 1px solid @LINE_STRONG@; border-bottom-width: 2px;
    border-radius: 5px; padding: 2px 7px; font-size: 12px; font-weight: 500; }
QLabel#digit { color: @ACCENT_INK@; background: @ACCENT_SOFT@; border: 1px solid @ACCENT_LINE@; border-radius: 8px;
    font-size: 30px; font-weight: 600; min-width: 42px; min-height: 54px; }
QPushButton { background: @SURFACE@; border: 1px solid @LINE_STRONG@; border-radius: 5px;
    padding: 5px 10px; min-height: 14px; font-weight: 500; }
QPushButton:hover { background: #f5f7f8; border-color: #b9c4c9; }
QPushButton:pressed { background: #eaeff1; }
QPushButton:focus { border-color: @ACCENT@; }
QPushButton:disabled { color: #a2adb1; background: #f6f8f9; border-color: #e6eaec; }
QPushButton#primary { background: @ACCENT@; color: #ffffff; border-color: @ACCENT@; font-weight: 600; }
QPushButton#primary:hover { background: @ACCENT_HOVER@; border-color: @ACCENT_HOVER@; }
QPushButton#primary:pressed { background: @ACCENT_PRESS@; border-color: @ACCENT_PRESS@; }
QPushButton#primary:focus { border-color: @ACCENT_PRESS@; }
QPushButton#primary:disabled { background: #e3e9eb; color: #97a4a9; border-color: #e3e9eb; }
QPushButton#tab { background: transparent; border: 0; border-bottom: 2px solid transparent;
    border-radius: 0; padding: 7px 10px 8px; color: @INK_2@; font-size: 12px; }
QPushButton#tab:hover { background: #f0f3f4; color: @INK@; }
QPushButton#tab:checked { color: @ACCENT_INK@; font-weight: 600; border-bottom: 2px solid @ACCENT@; }
QPushButton#tab:focus { background: #eef4f3; }
QPushButton#tab:checked:focus { background: transparent; }
QPushButton#quiet { background: transparent; border: 0; color: @INK_2@; padding: 4px 6px; text-align: left; }
QPushButton#quiet:hover { color: @ACCENT@; }
QPushButton#quiet[tone="warning"] { color: @WARN_INK@; font-weight: 600; }
QPushButton#link { background: transparent; border: 0; color: @ACCENT@; padding: 5px 2px; font-weight: 500; }
QPushButton#link:hover { color: @ACCENT_PRESS@; }
QPushButton#link:checked { color: @INK_2@; }
/* Explanations live behind this small button: click opens a plain-text dialog. */
QPushButton#help { background: transparent; border: 1px solid @LINE_STRONG@; border-radius: 11px;
    color: @INK_2@; font-size: 12px; font-weight: 600; padding: 0;
    min-width: 22px; max-width: 22px; min-height: 22px; max-height: 22px; }
QPushButton#help:hover { background: @ACCENT_SOFT@; border-color: @ACCENT_LINE@; color: @ACCENT_INK@; }
QPushButton#help:pressed { background: @ACCENT_LINE@; }
QPushButton#help:focus { border-color: @ACCENT@; border-width: 2px; }
QDialog { background: @SURFACE@; }
QLabel#helpText { color: @INK@; font-size: 13px; }
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox { background: #fbfcfc; color: @INK@;
    border: 1px solid @LINE_STRONG@; border-radius: 5px; padding: 4px 7px; min-height: 14px;
    selection-background-color: #cfe6e1; selection-color: @INK@; }
QLineEdit:hover, QComboBox:hover, QSpinBox:hover, QDoubleSpinBox:hover { border-color: #b4c0c5; }
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus { border-color: @ACCENT@; background: #ffffff; }
QLineEdit:disabled { color: #9aa6ab; background: #f3f5f6; border-color: #e6eaec; }
QComboBox QAbstractItemView { background: #ffffff; color: @INK@; border: 1px solid @LINE@;
    selection-background-color: @ACCENT_SOFT@; selection-color: @ACCENT_INK@; outline: 0; padding: 3px; }
QComboBox::drop-down { border: 0; width: 24px; }
QComboBox::down-arrow { image: url("@assets@/chevron-down.png"); width: 12px; height: 12px; }
QSpinBox::up-button, QDoubleSpinBox::up-button { border: 0; width: 20px; subcontrol-origin: border; subcontrol-position: top right; }
QSpinBox::down-button, QDoubleSpinBox::down-button { border: 0; width: 20px; subcontrol-origin: border; subcontrol-position: bottom right; }
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow { image: url("@assets@/chevron-up.png"); width: 10px; height: 10px; }
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow { image: url("@assets@/chevron-down.png"); width: 10px; height: 10px; }
QScrollArea { background: transparent; border: 0; }
QScrollBar:vertical { background: transparent; width: 7px; margin: 2px 1px; }
QScrollBar::handle:vertical { background: #c9d2d6; border-radius: 3px; min-height: 24px; }
QScrollBar::handle:vertical:hover { background: #aebbc0; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QCheckBox { spacing: 6px; padding: 1px 0; }
QCheckBox::indicator { width: 28px; height: 16px; }
QProgressBar { border: 1px solid @LINE@; border-radius: 4px; background: @BG@;
    min-height: 10px; max-height: 10px; text-align: center; font-size: 10px; }
QProgressBar::chunk { background: @ACCENT_LINE@; border-radius: 3px; }
QMenu { background: #ffffff; border: 1px solid @LINE@; border-radius: 6px; padding: 4px; }
QMenu::item { padding: 6px 16px; border-radius: 4px; }
QMenu::item:selected { background: @ACCENT_SOFT@; color: @ACCENT_INK@; }
QMenu::separator { height: 1px; background: @LINE@; margin: 3px 6px; }
QToolTip { color: #ffffff; background: #23383c; border: 0; padding: 5px 7px; }
"""


class DesktopStyle(QProxyStyle):
    """Paint essential indicators without an optional SVG image plugin."""
    def __init__(self):
        super().__init__("Fusion")

    def drawPrimitive(self, element, option, painter, widget=None):
        pe = QStyle.PrimitiveElement
        arrows = {pe.PE_IndicatorArrowDown, pe.PE_IndicatorArrowUp,
                  pe.PE_IndicatorSpinDown, pe.PE_IndicatorSpinUp}
        if element != pe.PE_IndicatorCheckBox and element not in arrows:
            return super().drawPrimitive(element, option, painter, widget)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        enabled = bool(option.state & QStyle.StateFlag.State_Enabled)
        rect = QRectF(option.rect)
        if element == pe.PE_IndicatorCheckBox:
            # Settings checkboxes render as switches; the widget stays a native QCheckBox.
            checked = bool(option.state & QStyle.StateFlag.State_On)
            track = QRectF(0, 0, min(rect.width(), 28), min(rect.height(), 16))
            track.moveCenter(rect.center())
            track.adjust(.5, .5, -.5, -.5)
            on = QColor(ACCENT if enabled else ACCENT_LINE)
            painter.setPen(QPen(on if checked else QColor("#c2ccd0" if enabled else "#dde3e6"), 1))
            painter.setBrush(on if checked else QColor("#dfe5e8" if enabled else "#eef1f3"))
            painter.drawRoundedRect(track, track.height() / 2, track.height() / 2)
            if option.state & QStyle.StateFlag.State_HasFocus:
                painter.setPen(QPen(QColor(ACCENT_LINE), 2))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRoundedRect(track.adjusted(-2, -2, 2, 2), track.height() / 2 + 2, track.height() / 2 + 2)
            knob = track.height() - 4
            x = track.right() - 2 - knob if checked else track.left() + 2
            painter.setPen(QPen(QColor(0, 0, 0, 30), 1))
            painter.setBrush(QColor("#ffffff"))
            painter.drawEllipse(QRectF(x, track.top() + 2, knob, knob))
        else:
            x, y = rect.center().x(), rect.center().y()
            direction = -1 if element in {pe.PE_IndicatorArrowUp, pe.PE_IndicatorSpinUp} else 1
            painter.setPen(QPen(QColor(INK_2 if enabled else "#b8c2c6"), 1.4,
                                Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            path = QPainterPath(QPointF(x - 3, y - direction * 1.5))
            path.lineTo(x, y + direction * 1.5)
            path.lineTo(x + 3, y - direction * 1.5)
            painter.drawPath(path)
        painter.restore()


def apply_theme(app):
    # Use a complete light palette so native controls also remain readable when
    # the operating system is in dark mode.
    app.setStyle(DesktopStyle())
    palette = QPalette()
    for role, color in {
        "Window": BG, "WindowText": INK, "Base": SURFACE,
        "AlternateBase": "#f4f7f8", "Text": INK, "Button": SURFACE,
        "ButtonText": INK, "Highlight": "#cdeee6", "HighlightedText": INK,
        "ToolTipBase": "#1d3236", "ToolTipText": "#ffffff", "PlaceholderText": "#929fa4",
        "Link": ACCENT, "Mid": LINE_STRONG, "Light": "#ffffff", "Dark": "#7f8d92",
    }.items():
        palette.setColor(getattr(QPalette.ColorRole, role), QColor(color))
    for role in (QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText, QPalette.ColorRole.WindowText):
        palette.setColor(QPalette.ColorGroup.Disabled, role, QColor("#9ca8ad"))
    app.setPalette(palette)
    style = STYLE.replace("@assets@", (Path(__file__).parent / "assets").as_posix())
    # Longest names first so @INK@ does not clobber @INK_2@ and friends.
    for name, value in sorted(globals().items(), key=lambda item: -len(item[0])):
        if name.isupper() and isinstance(value, str) and value.startswith("#"):
            style = style.replace(f"@{name}@", value)
    app.setStyleSheet(style)


def text_label(text, role="", wrap=False):
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setObjectName(role)
    label.setWordWrap(wrap)
    return label


def _show_help(anchor, text):
    """Explanations are reveal-on-demand: never a permanent grey paragraph.

    A small custom dialog keeps the title and button in Chinese and matches the
    app palette; QMessageBox in Qt 6 ignores an explicitly set window title.
    """
    dialog = QDialog(anchor)
    dialog.setWindowTitle(render(tr('说明')))
    dialog.setMinimumWidth(380)
    body = QVBoxLayout(dialog)
    body.setContentsMargins(16, 14, 16, 14)
    body.setSpacing(14)
    label = QLabel(text)
    label.setObjectName("helpText")
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    body.addWidget(label)
    actions = QHBoxLayout()
    actions.addStretch(1)
    close = QPushButton(tr('知道了'))
    close.setObjectName("primary")
    close.clicked.connect(dialog.accept)
    actions.addWidget(close)
    body.addLayout(actions)
    dialog.exec()


def help_button(*notes, parent=None):
    """Compact '?' affordance that opens one dialog with all collected notes."""
    text = "\n\n".join(render(note) for note in notes if note)
    button = QPushButton("?", parent)
    button.setObjectName("help")
    button.setFixedSize(22, 22)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    button.setAccessibleName(tr('查看说明'))
    button.setAccessibleDescription(text)
    button.setToolTip(tr('点击查看说明'))
    button.clicked.connect(lambda: _show_help(button, text))
    return button


def card(title=None, detail=None, help=None):
    """A card whose explanations sit behind a '?' button in the heading."""
    box = QFrame()
    box.setObjectName("card")
    body = QVBoxLayout(box)
    body.setContentsMargins(10, 8, 10, 8)
    body.setSpacing(5)
    notes = ([detail] if detail else []) + (
        list(help) if isinstance(help, (list, tuple)) else [help] if help else [])
    if title:
        heading = QHBoxLayout()
        heading.setContentsMargins(0, 0, 0, 0)
        heading.setSpacing(6)
        heading.addWidget(text_label(title, "section"), 1)
        if notes:
            heading.addWidget(help_button(*notes))
        body.addLayout(heading)
    elif detail:
        body.addWidget(text_label(detail, "hint", True))
    return box, body


def field_row(control, description=None):
    """Control first, its explanation right behind it: no separate label column."""
    row = QHBoxLayout()
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(8)
    row.addWidget(control)
    if description:
        row.addWidget(text_label(description, "hint", True), 1)
    else:
        row.addStretch(1)
    return row


def option_grid(widgets, columns=2):
    """Dense two-column switch grid, matching system preference panels."""
    grid = QGridLayout()
    grid.setContentsMargins(0, 0, 0, 0)
    grid.setHorizontalSpacing(14)
    grid.setVerticalSpacing(2)
    for index, widget in enumerate(widgets):
        grid.addWidget(widget, index // columns, index % columns)
    return grid


def keycaps(keys, description):
    """A shortcut row: each key as a cap, followed by what it does."""
    row = QWidget()
    layout = QHBoxLayout(row)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(5)
    for key in keys:
        layout.addWidget(text_label(key, "kbd"))
    layout.addSpacing(10)
    layout.addWidget(text_label(description, "hint"), 1)
    row.setAccessibleName(tr('{keys}: {description}', keys=' + '.join(keys), description=description))
    return row


class StatusBadge(QLabel):
    """Pill with a leading status dot; the text always names the state."""
    def __init__(self, text=""):
        super().__init__(text)
        self.setObjectName("statusBadge")
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.tone = "idle"
        self.set_status(text, "idle")

    def set_status(self, text, tone):
        self.tone = tone if tone in TONES else "idle"
        ink, soft, _ = TONES[self.tone]
        self.setText(text)
        self.setStyleSheet(f"color: {ink}; background: {soft};")

    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        dot = QColor(TONES[self.tone][2])
        halo = QColor(dot)
        halo.setAlpha(55)
        center = QPointF(15, self.height() / 2)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(halo)
        p.drawEllipse(center, 6, 6)
        p.setBrush(dot)
        p.drawEllipse(center, 3.5, 3.5)
        p.end()


class PeerCard(QPushButton):
    """Native checkable button (keeps Cocoa accessibility) painted as a device row."""
    def __init__(self):
        super().__init__()
        self.setObjectName("peer")
        self.setCheckable(True)
        self.setMinimumHeight(52)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.name, self.os_name, self.host, self.status, self.tone = "", "", "", "", "idle"

    def show_peer(self, name, os_name, host, status, tone):
        self.name, self.os_name, self.host, self.status, self.tone = name, os_name, host, status, tone
        self.setText(f"{name}  ·  {os_name}\n{host}  ·  {status}")
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        checked, hover = self.isChecked(), self.underMouse()
        rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        p.setPen(QPen(QColor(ACCENT if checked or self.hasFocus() else LINE_STRONG if hover else LINE),
                      1.6 if checked else 1))
        p.setBrush(QColor(ACCENT_SOFT if checked else "#fafbfc" if hover else SURFACE))
        p.drawRoundedRect(rect, 6, 6)
        avatar = QRectF(rect.left() + 10, rect.center().y() - 16, 32, 32)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#d9eae6" if checked else "#eef2f4"))
        p.drawRoundedRect(avatar, 6, 6)
        glyph = "laptop" if self.os_name == "macOS" else "monitor"
        line_icon(glyph, ACCENT_INK if checked else INK_2, 18).paint(p, avatar.adjusted(7, 7, -7, -7).toRect())
        ink, soft, dot = TONES.get(self.tone, TONES["idle"])
        font = QFont(self.font())
        font.setPixelSize(12)
        font.setWeight(QFont.Weight.DemiBold)
        p.setFont(font)
        pill_w = p.fontMetrics().horizontalAdvance(self.status) + 30
        pill = QRectF(rect.right() - 14 - pill_w, rect.center().y() - 12, pill_w, 24)
        p.setBrush(QColor(soft))
        p.drawRoundedRect(pill, 12, 12)
        p.setBrush(QColor(dot))
        p.drawEllipse(QPointF(pill.left() + 12, pill.center().y()), 3.2, 3.2)
        p.setPen(QColor(ink))
        p.drawText(pill.adjusted(20, 0, -9, 0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.status)
        text = QRectF(avatar.right() + 13, rect.top(), pill.left() - avatar.right() - 26, rect.height())
        font.setPixelSize(14)
        p.setFont(font)
        p.setPen(QColor(INK))
        name = p.fontMetrics().elidedText(self.name, Qt.TextElideMode.ElideRight, int(text.width()))
        p.drawText(text.adjusted(0, 0, 0, -rect.height() / 2 + 2),
                   Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignLeft, name)
        font.setPixelSize(12)
        font.setWeight(QFont.Weight.Normal)
        p.setFont(font)
        p.setPen(QColor(INK_2))
        detail = "  ·  ".join(part for part in (self.os_name, self.host) if part)
        p.drawText(text.adjusted(0, rect.height() / 2 + 3, 0, 0), Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft,
                   p.fontMetrics().elidedText(detail, Qt.TextElideMode.ElideRight, int(text.width())))
        p.end()


class ScreenMap(QWidget):
    """A readable, live topology illustration; saved direction drives its layout."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.side = "right"
        self.local_name = tr('本机')
        self.peer_name = tr('等待另一台电脑')
        self.local_os = "macOS"
        self.peer_os = ""
        self.connected = False
        self.blocked = False
        self.owner = "local"
        self.setMinimumHeight(150)
        self.setAccessibleName(tr('屏幕位置示意'))

    def configure(self, **values):
        for key, value in values.items():
            setattr(self, key, value)
        direction = {"left": tr('左侧'), "right": tr('右侧'), "top": tr('上方'), "bottom": tr('下方')}[self.side]
        self.setAccessibleDescription(tr('本机 {p0}；对方 {p1} 位于{p2}', p0=self.local_name, p1=self.peer_name, p2=direction))
        self.update()

    def _screen(self, p, rect, active, online, stand):
        """Monitor bezel; the screen that owns the pointer lights up in the accent gradient."""
        if stand:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#d3dbdf" if online else "#e3e8ea"))
            neck = QPainterPath(QPointF(rect.center().x() - 9, rect.bottom()))
            neck.lineTo(rect.center().x() + 9, rect.bottom())
            neck.lineTo(rect.center().x() + 12, rect.bottom() + 15)
            neck.lineTo(rect.center().x() - 12, rect.bottom() + 15)
            neck.closeSubpath()
            p.drawPath(neck)
            p.drawRoundedRect(QRectF(rect.center().x() - 30, rect.bottom() + 13, 60, 5), 2.5, 2.5)
        if online:
            p.setPen(QPen(QColor(ACCENT if active else LINE_STRONG), 1.4 if active else 1))
            p.setBrush(QColor(SURFACE))
        else:
            dash = QPen(QColor("#b9c5ca"), 1.3, Qt.PenStyle.CustomDashLine)
            dash.setDashPattern([4, 3])
            p.setPen(dash)
            p.setBrush(QColor(255, 255, 255, 120))
        p.drawRoundedRect(rect, 6, 6)
        inner = rect.adjusted(5, 5, -5, -5)
        p.setPen(Qt.PenStyle.NoPen)
        if online:
            p.setBrush(QColor(ACCENT_SOFT if active else "#f1f4f5"))
            p.drawRoundedRect(inner, 4, 4)
            if active:
                p.setBrush(QColor(ACCENT))
                p.drawRoundedRect(QRectF(inner.left(), inner.top(), 4, inner.height()), 2, 2)

    def _label(self, p, rect, align, name, sub, strong):
        font = QFont(self.font())
        font.setPixelSize(13)
        font.setWeight(QFont.Weight.DemiBold)
        p.setFont(font)
        p.setPen(QColor(INK if strong else INK_2))
        flags = align | Qt.AlignmentFlag.AlignTop
        p.drawText(rect, flags, p.fontMetrics().elidedText(name, Qt.TextElideMode.ElideRight, int(rect.width())))
        font.setPixelSize(11)
        font.setWeight(QFont.Weight.Normal)
        p.setFont(font)
        p.setPen(QColor(INK_3 if not strong else INK_2))
        p.drawText(rect.adjusted(0, 19, 0, 0), flags,
                   p.fontMetrics().elidedText(sub, Qt.TextElideMode.ElideRight, int(rect.width())))

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        w, h = self.width(), self.height()
        vertical = self.side in {"top", "bottom"}
        live = self.connected and not self.blocked
        if vertical:
            sw, sh, gap = 120, 46, 30
            top = (h - sh * 2 - gap) / 2
            first = QRectF(w / 2 - sw / 2 - 60, top, sw, sh)
            second = QRectF(first.left(), top + sh + gap, sw, sh)
        else:
            sw, sh, gap = 140, 76, 72
            top = (h - sh - 16 - 34) / 2
            first = QRectF(w / 2 - sw - gap / 2, top, sw, sh)
            second = QRectF(w / 2 + gap / 2, top, sw, sh)
        local, peer = (second, first) if self.side in {"left", "top"} else (first, second)
        remote_active = self.owner == "sending" and live
        local_active = not remote_active and not self.blocked
        self._screen(p, local, local_active, True, not vertical)
        self._screen(p, peer, remote_active, self.connected, not vertical)
        # Handoff edge on the local screen, facing the peer.
        edge = {"right": QRectF(local.right() - 2, local.top() + 18, 4, local.height() - 36),
                "left": QRectF(local.left() - 2, local.top() + 18, 4, local.height() - 36),
                "bottom": QRectF(local.left() + 22, local.bottom() - 2, local.width() - 44, 4),
                "top": QRectF(local.left() + 22, local.top() - 2, local.width() - 44, 4)}[self.side]
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(ACCENT if live else WARN if self.blocked and self.connected else "#c3cdd1"))
        p.drawRoundedRect(edge, 2, 2)
        # Connector between the two screens, with a state node in the middle.
        if vertical:
            a, b = QPointF(first.center().x(), first.bottom() + 6), QPointF(first.center().x(), second.top() - 6)
        else:
            a, b = QPointF(first.right() + 8, first.center().y()), QPointF(second.left() - 8, first.center().y())
        line = QPen(QColor(ACCENT_LINE if live else WARN_LINE if self.connected else "#c6d0d4"), 2,
                    Qt.PenStyle.SolidLine if self.connected else Qt.PenStyle.CustomDashLine, Qt.PenCapStyle.RoundCap)
        if not self.connected:
            line.setDashPattern([2, 3])
        p.setPen(line)
        p.drawLine(a, b)
        node = QPointF((a.x() + b.x()) / 2, (a.y() + b.y()) / 2)
        if self.connected:
            ring = ACCENT if live else WARN
            p.setPen(QPen(QColor(ring), 1.5))
            p.setBrush(QColor(SURFACE))
            p.drawEllipse(node, 15, 15)
            glyph = "link" if live else "pause"
            line_icon(glyph, ring, 16).paint(p, QRectF(node.x() - 8, node.y() - 8, 16, 16).toRect())
        # Names: under each monitor, or beside each screen when stacked.
        local_sub = tr('{p0} · 本机', p0=self.local_os)
        peer_sub = self.peer_os or (tr('已连接') if self.connected else tr('自动发现中'))
        for rect, name, sub, strong in [(local, self.local_name, local_sub, True),
                                        (peer, self.peer_name, peer_sub, self.connected)]:
            if vertical:
                self._label(p, QRectF(rect.right() + 22, rect.center().y() - 18, 200, 40),
                            Qt.AlignmentFlag.AlignLeft, name, sub, strong)
            else:
                self._label(p, QRectF(rect.left() - 10, rect.bottom() + 26, rect.width() + 20, 40),
                            Qt.AlignmentFlag.AlignHCenter, name, sub, strong)
        screen = peer if remote_active else local
        cursor = pointer(screen.center().x() + 8, screen.center().y() - (8 if vertical else 14), .8 if vertical else 1.0)
        lit = remote_active or local_active
        p.setPen(QPen(QColor(INK if lit else "#ffffff"), 1.4,
                      Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(QColor("#ffffff" if lit else INK_3))
        p.drawPath(cursor)
        p.end()
