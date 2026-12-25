"""Receiver-side ghost of a cross-screen file drag (oink's DndPreview).

The source announces the drag as the pointer crosses; the peer keeps a small
translucent card under the injected cursor until the button is released. It is
input-transparent so the real drop still lands on the folder beneath it.
"""
import os
import sys

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QCursor, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import QApplication, QWidget

from .i18n import tr

OFFSET_X, OFFSET_Y = 18, 18


class DragPreview(QWidget):
    def __init__(self):
        super().__init__(None, Qt.WindowType.Tool
                        | Qt.WindowType.FramelessWindowHint
                        | Qt.WindowType.WindowStaysOnTopHint
                        | Qt.WindowType.WindowDoesNotAcceptFocus
                        | Qt.WindowType.WindowTransparentForInput)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setWindowTitle(tr('MouseShare 跨屏拖拽'))
        self.names, self.count = [], 0
        self.timer = QTimer(self)
        self.timer.setInterval(30)
        self.timer.timeout.connect(self.follow)
        self.resize(240, 58)

    def show_files(self, names, count):
        # Showing any Qt window may briefly make MouseShare the frontmost app
        # on macOS, which pushes the open Finder folder window behind the
        # desktop and turns every drop into a desktop drop. Remember who owned
        # the screen before the ghost appeared and hand it straight back.
        front = self._frontmost_app()
        self.names = list(names)[:3]
        self.count = max(count, len(self.names))
        metrics = QFontMetrics(self.font())
        width = max(190, min(360, max(metrics.horizontalAdvance(n) for n in self.names) + 72)) if self.names else 190
        self.resize(width, 58)
        self.follow()
        self.show()
        self.raise_()
        if front is not None:
            self._restore_frontmost(front)
        if not self.timer.isActive():
            self.timer.start()

    def _frontmost_app(self):
        if sys.platform != 'darwin':
            return None
        try:
            from AppKit import NSWorkspace
            app = NSWorkspace.sharedWorkspace().frontmostApplication()
            if app and int(app.processIdentifier()) != os.getpid():
                return app
        except (AttributeError, ValueError, TypeError, ImportError):
            pass
        return None

    def _restore_frontmost(self, app):
        try:
            from AppKit import NSWorkspace
            current = NSWorkspace.sharedWorkspace().frontmostApplication()
            if current and int(current.processIdentifier()) == os.getpid():
                app.activateWithOptions_(0)
        except (AttributeError, ValueError, TypeError, ImportError):
            pass

    def follow(self):
        point = QCursor.pos()
        screen = QApplication.screenAt(point) or QApplication.primaryScreen()
        x, y = point.x() + OFFSET_X, point.y() + OFFSET_Y
        if screen:
            area = screen.availableGeometry()
            x = min(x, area.right() - self.width())
            y = min(y, area.bottom() - self.height())
        self.move(x, y)

    def hide_preview(self):
        self.timer.stop()
        self.hide()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.rect().adjusted(1, 1, -1, -1)
        painter.setPen(QPen(QColor(255, 255, 255, 90), 1))
        painter.setBrush(QColor(28, 32, 40, 225))
        painter.drawRoundedRect(rect, 10, 10)
        painter.setPen(QColor(255, 255, 255, 235))
        if self.names:
            metrics = QFontMetrics(self.font())
            painter.drawText(16, 24, metrics.elidedText(
                self.names[0], Qt.TextElideMode.ElideMiddle, self.width() - 32))
            painter.setPen(QColor(160, 205, 255, 235))
            extra = tr('等 {p0} 项', p0=self.count) if self.count > 1 else tr('拖到此处松手')
            painter.drawText(16, 44, metrics.elidedText(
                extra, Qt.TextElideMode.ElideRight, self.width() - 32))
        else:
            painter.drawText(16, 34, tr('拖到此处松手'))
