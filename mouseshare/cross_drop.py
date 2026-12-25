"""Receiver half of cross-screen drag & drop.

Mirrors oink's DndPreview / DndSourceButton / PrepareDrop sequence: the source
announces the drag on entry (so this display keeps showing a drag), then sends
an explicit button-release frame. Only then do we request the bytes through
the on-demand file clipboard and paste them at the current pointer position.
"""
from PySide6.QtCore import QObject, QTimer

from .drag_preview import DragPreview
from .i18n import tr


class CrossScreenDrop(QObject):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.preview = DragPreview()
        self.delivered = False

    def handle_event(self, event):
        if event.get('type') != 'control_message':
            return
        message = event.get('message') or {}
        kind = message.get('type')
        if kind == 'drag_enter':
            self.delivered = False
            self.preview.show_files(message.get('names') or [], message.get('count') or 0)
            self._status(tr('文件正拖入本机，松手即放到鼠标位置'))
            return
        if kind == 'drag_cancel':
            self._finish_preview()
            return
        if kind not in {'drag_release', 'drag_drop'}:
            return
        control = getattr(self.window, 'file_clipboard', None)
        if control is None or not control.allowed():
            self._finish_preview()
            return
        if self.delivered:
            return
        self.delivered = True
        self._finish_preview()
        self._status(tr('收到跨屏拖放，正在取回文件'))
        # The matching file_offer travels on the same control channel just
        # before these frames; a short hop lets it reach the GUI thread first.
        QTimer.singleShot(60, lambda: control.action('paste'))

    def _finish_preview(self):
        self.preview.hide_preview()

    def _status(self, text):
        status = getattr(getattr(self.window, 'share_panel', None), 'status', None)
        if status is not None:
            status.setText(text)
