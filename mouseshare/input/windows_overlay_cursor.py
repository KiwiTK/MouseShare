"""GUI-thread virtual cursor overlay for Windows receivers with no physical mouse.

Windows 10/11 suppresses drawing the hardware pointer when it detects no HID
mouse at all. SendInput from a peer still moves the logical cursor and clicks
work, but nothing is painted. This overlay draws a standard arrow at the
injected position so the controlled side is usable on a mouse-less desktop.
Click-through is essential: injected clicks must reach the window beneath.
"""
import ctypes as C
import sys

from PySide6.QtCore import QObject, QPointF, Qt, QThread, Signal, Slot
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QWidget

PADDING = 2
# Classic arrow with its hotspot (tip) at (0, 0); offset by PADDING when painted.
ARROW = [(0, 0), (0, 18), (4, 14), (7, 21), (10, 19), (7, 12), (12, 12)]
WIDTH, HEIGHT = 16, 25
SWP_NOSIZE = 0x0001
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040


class CursorSurface(QWidget):
    def __init__(self):
        super().__init__(None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint |
                         Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        # Injected clicks must pass straight through to the real target window.
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setCursor(Qt.CursorShape.BlankCursor)
        self.setFixedSize(WIDTH, HEIGHT)

    def place(self, x, y):
        """Position the native window in physical virtual-desktop pixels.

        The injected coordinates come from GetSystemMetrics(SM_XVIRTUALSCREEN..)
        in physical pixels, while QWidget.move() works in Qt logical pixels.
        SetWindowPos on the HWND keeps the overlay aligned with the real cursor
        at any DPI scaling or mixed-DPI monitor layout.
        """
        if sys.platform != 'win32':
            return
        from ctypes import wintypes as W
        user = C.windll.user32
        user.SetWindowPos.argtypes = [W.HWND, W.HWND, C.c_int, C.c_int, C.c_int, C.c_int, W.UINT]
        user.SetWindowPos.restype = W.BOOL
        user.SetWindowPos(int(self.winId()), 0, round(x) - PADDING, round(y) - PADDING,
                          0, 0, SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_SHOWWINDOW)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        polygon = QPolygonF([QPointF(x + PADDING, y + PADDING) for x, y in ARROW])
        # Black outline + white fill stays readable on both light and dark backgrounds.
        painter.setPen(QPen(QColor(0, 0, 0), 1.2, Qt.PenStyle.SolidLine,
                            Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.setBrush(QColor(255, 255, 255))
        painter.drawPolygon(polygon)


class VirtualCursorOverlay(QObject):
    show_requested = Signal(object)
    move_requested = Signal(object)
    hide_requested = Signal()

    def __init__(self):
        super().__init__()
        self.surface = None
        self.detail = ''
        self.show_requested.connect(self.show, Qt.ConnectionType.QueuedConnection)
        self.move_requested.connect(self.move, Qt.ConnectionType.QueuedConnection)
        self.hide_requested.connect(self.hide, Qt.ConnectionType.QueuedConnection)

    def show_at(self, x, y):
        request = (float(x), float(y))
        if QThread.currentThread() == self.thread():
            self.show(request)
        else:
            self.show_requested.emit(request)

    def move_to(self, x, y):
        request = (float(x), float(y))
        if QThread.currentThread() == self.thread():
            self.move(request)
        else:
            self.move_requested.emit(request)

    def hide_overlay(self):
        if QThread.currentThread() == self.thread():
            self.hide()
        else:
            self.hide_requested.emit()

    @Slot(object)
    def show(self, request):
        try:
            if self.surface is None:
                self.surface = CursorSurface()
            # Show first so Qt applies its initial geometry, then place at the
            # real physical coordinate via SetWindowPos (not overridden after).
            self.surface.show()
            self.surface.place(*request)
        except Exception as exc:
            self.detail = type(exc).__name__
            self.hide()

    @Slot(object)
    def move(self, request):
        if self.surface is not None and self.surface.isVisible():
            self.surface.place(*request)

    @Slot()
    def hide(self):
        if self.surface is not None:
            self.surface.hide()
