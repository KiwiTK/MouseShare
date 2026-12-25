"""Receiver half of cross-screen drag & drop.

Mirrors oink's DndPreview / DndSourceButton / PrepareDrop sequence: the source
announces the drag on entry (so this display keeps showing a drag), then sends
an explicit button-release frame. Only then do we request the bytes through
the on-demand file clipboard and paste them at the current pointer position.

The drop also carries the exact offer id (oink's DragKey). A hub with several
peers keeps several live file offers; choosing "the newest" used to claim an
offer made by a *different* machine, so the drop never requested any bytes
from the machine being dragged from.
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
        self.source = None
        self.offer = ''
        self.token = ''

    def handle_event(self, event):
        if event.get('type') != 'control_message':
            return
        message = event.get('message') or {}
        kind = message.get('type')
        session = event.get('session')
        if kind == 'drag_enter':
            self.delivered = False
            self.source = session
            self.offer = ''
            self.token = message.get('drop') or ''
            self.preview.show_files(message.get('names') or [], message.get('count') or 0)
            self._status(tr('文件正拖入本机，松手即放到鼠标位置'))
            return
        if kind == 'drag_cancel':
            self._finish_preview()
            self.source, self.offer = None, ''
            return
        if kind == 'drag_drop':
            # Same control channel, right after the release frame. Record the
            # exact offer before the short paste hop fires.
            self.offer = message.get('offer') or ''
            if self.source is None:
                self.source = session
            self.token = message.get('drop') or self.token
        elif kind == 'drag_release':
            if self.source is None:
                self.source = session
            self.token = message.get('drop') or self.token
        else:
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
        # Read the offer/source at fire time: drag_release can arrive one frame
        # before drag_drop, and the 60 ms hop covers that ordering.
        QTimer.singleShot(60, self._paste)

    def _paste(self):
        control = getattr(self.window, 'file_clipboard', None)
        if control is None:
            return
        control.action('paste', offer=self.offer or None, session=self.source)

    def _finish_preview(self):
        self.preview.hide_preview()

    def _status(self, text):
        status = getattr(getattr(self.window, 'share_panel', None), 'status', None)
        if status is not None:
            status.setText(text)
