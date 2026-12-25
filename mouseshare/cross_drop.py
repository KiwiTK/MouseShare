"""Receiver half of cross-screen drag & drop.

The sender arms a native file drag and, once the pointer actually crosses into
this computer, sends a small ``drag_drop`` control frame. Reusing the on-demand
file clipboard means the bytes only travel after the drop, land in the hidden
staging directory and are pasted into the window under the pointer by the
normal paste path — no edge hint, no duplicate copy in the receive folder.
"""
from PySide6.QtCore import QObject, QTimer

from .i18n import tr


class CrossScreenDrop(QObject):
    def __init__(self, window):
        super().__init__(window)
        self.window = window

    def handle_event(self, event):
        if event.get('type') != 'control_message':
            return
        message = event.get('message') or {}
        if message.get('type') != 'drag_drop':
            return
        control = getattr(self.window, 'file_clipboard', None)
        if control is None or not control.allowed():
            return
        status = getattr(getattr(self.window, 'share_panel', None), 'status', None)
        if status is not None:
            status.setText(tr('收到跨屏拖放，正在取回文件'))
        # The matching file_offer travels on the same control channel just
        # before this frame; a short hop lets it reach the GUI thread first.
        QTimer.singleShot(60, lambda: control.action('paste'))
