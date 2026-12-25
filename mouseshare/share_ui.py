"""Clipboard preferences and in-flight transfer cards; no manual send surfaces.

Files now move in exactly two ways: copy on one computer and paste on the
other, or drag straight across the screen edge. Both go through the on-demand
file clipboard, so there is no recipient picker, drop target, receive folder
or explicit "send" button any more.
"""
from PySide6.QtWidgets import QHBoxLayout, QLayout, QProgressBar, QSizePolicy, QVBoxLayout

from .clipboard import wayland_session
from .i18n import status_message, tr
from .i18n_widgets import QCheckBox, QPushButton, QWidget
from .ui import card, option_grid, text_label


def size_text(value):
    for unit in ('B', 'KiB', 'MiB', 'GiB'):
        if value < 1024 or unit == 'GiB':
            return f'{value:.1f} {unit}' if unit != 'B' else f'{value} B'
        value /= 1024


class SharePanel(QWidget):
    def __init__(self, window):
        super().__init__()
        self.window, self.service = window, window.sharing
        self.rows, self.events, self.clip_generations = {}, {}, {}
        layout = QVBoxLayout(self)
        layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        self.status = text_label(tr('连接后同步新复制的内容；旧剪贴板保留在本机。'), 'hint', True)
        layout.addWidget(self.status)
        # 传输卡片只在「待接收／进行中」时出现，结束即消失；不再保留历史记录，
        # 也不再需要手动清空。
        self.records = QVBoxLayout()
        self.records.setSpacing(8)
        layout.addLayout(self.records)
        # Explanations are collected up front so the card can put them behind
        # a single '?' button instead of printing grey paragraphs in the panel.
        clipboard_notes = [
            tr('在一台电脑复制，在另一台电脑粘贴；文件直接落到鼠标所在的窗口或文件夹。'),
            tr('专用快捷键：Ctrl+Alt+C 复制，Ctrl+Alt+V 粘贴；原四键快捷键也可用。Mac 使用 Control+Option+C／V。Ctrl+Alt+空格切换到所选电脑，再按一次收回。'),
            tr('文件按需传输：粘贴时才从对方取回，粘贴完成后立即清理中转副本，不留多余文件。'),
        ]
        wayland = wayland_session()
        if wayland:
            clipboard_notes.append(tr('Wayland 会话使用前台手动同步；X11 会话可自动同步。'))
        box, body = card(tr('剪贴板'), help=clipboard_notes)
        self.clipboard_enabled = QCheckBox(tr('开启剪贴板共享（文字与富文本）'))
        self.clipboard_images = QCheckBox(tr('同步截图和图片'))
        self.clipboard_files = QCheckBox(tr('共享文件剪贴板：粘贴时传输文件'))
        self.native_paste = QCheckBox(tr('支持系统粘贴键 Ctrl+V / ⌘V'))
        self.native_paste.setToolTip(tr('Windows／Linux 为 Ctrl+V，Mac 为 ⌘V；原四键快捷键也可用。'))
        switches = []
        for checkbox, key in [(self.clipboard_enabled, 'clipboard_sync'), (self.clipboard_images, 'clipboard_images'),
                              (self.clipboard_files, 'clipboard_files'), (self.native_paste, 'native_file_paste')]:
            checkbox.setChecked(window.settings.get(key, True))
            checkbox.toggled.connect(lambda value, k=key: self.preference(k, value))
            switches.append(checkbox)
        body.addLayout(option_grid(switches))
        self.clipboard_images.setEnabled(self.clipboard_enabled.isChecked())
        self.clipboard_files.setEnabled(self.clipboard_enabled.isChecked())
        if wayland:
            actions = QHBoxLayout()
            apply = QPushButton(tr('应用收到的剪贴板'))
            apply.clicked.connect(lambda: window.clipboard_sync.apply_pending() if window.clipboard_sync else None)
            actions.addWidget(apply)
            actions.addStretch(1)
            body.addLayout(actions)
        layout.addWidget(box)
        box, body = card(tr('文件共享'), help=[
            tr('跨屏拖放：直接把文件拖到另一台电脑的屏幕上，进入对方桌面即投递到鼠标位置，不必在边缘松手，也不显示提示。'),
            tr('复制粘贴：在 A 电脑复制文件，在 B 电脑按 Ctrl+V／⌘V，文件按需传过去并粘贴到当前窗口。'),
            tr('两种方式都不需要手动选择发送目标或接收文件夹；单次最多 100 GiB／4096 项。'),
        ])
        self.files_enabled = QCheckBox(tr('开启文件共享'))
        self.files_enabled.setChecked(window.settings.get('file_sharing', True))
        self.files_enabled.toggled.connect(lambda value: self.preference('file_sharing', value))
        self.auto_receive = QCheckBox(tr('自动接收旧版电脑发来的文件'))
        self.auto_receive.setChecked(window.settings.get('auto_receive_files', False))
        self.auto_receive.toggled.connect(lambda value: self.preference('auto_receive_files', value))
        self.portal_enabled = QCheckBox(tr('跨屏直接拖放（拖到另一台电脑即投递）'))
        self.portal_enabled.setToolTip(tr('关闭后退回旧版「拖到边缘显示投递提示」；默认开启，直接拖进对方屏幕。'))
        self.portal_enabled.setChecked(window.settings.get('cross_screen_drag', True))
        self.portal_enabled.toggled.connect(lambda value: self.preference('cross_screen_drag', value))
        body.addLayout(option_grid([self.files_enabled, self.auto_receive, self.portal_enabled]))
        layout.addWidget(box)
        # 旧的 transfers.json 历史文件不再读取；启动时清掉残留，避免占空间。
        try:
            (window.settings.directory / 'transfers.json').unlink(missing_ok=True)
        except OSError:
            pass
        # 右键扩展已不再需要：如果旧版本装过，启动时静默卸载并清掉偏好。
        if window.settings.get('file_context_menu', False):
            try:
                from .context_menu import set_enabled
                set_enabled(False)
            except OSError:
                pass
            window.settings.set(file_context_menu=False)
        # 预先接收已移除：清掉旧偏好，避免残留配置看起来仍然生效。
        if window.settings.get('file_clipboard_prefetch', False):
            window.settings.set(file_clipboard_prefetch=False)

    def preference(self, key, value):
        self.window.settings.set(**{key: value})
        if key == 'file_sharing' and not value:
            self.service.cancel_files()
        if key == 'clipboard_sync' and not value:
            self.service.cancel_clipboard()
        if key == 'clipboard_sync':
            self.clipboard_images.setEnabled(value)
            self.clipboard_files.setEnabled(value)
        self.status.setText(tr('共享偏好已保存'))

    TERMINAL = {'complete', 'error', 'cancelled', 'rejected'}

    def transfer(self, event, persist=True):
        key, status = event['job'], event['status']
        previous = self.events.get(key)
        self.events[key] = event
        if status == 'offered' and getattr(self.window, 'clipboard_sync', None):
            self.clip_generations.setdefault(key, self.window.clipboard_sync.sequence())
        if status not in self.TERMINAL:
            self._progress_card(key, event, previous)
        # 老式直传仍要把文件放进剪贴板，方便在目标窗口粘贴。
        if (status == 'complete' and event['direction'] == 'receive' and event.get('paths')
                and persist and not wayland_session() and previous and previous['status'] != 'complete'
                and event.get('clipboard') and not event.get('request')
                and event.get('peer', '') == getattr(self.window.network.session, 'peer_id', '')
                and self.window.sharing.enabled('clipboard')
                and self.window.settings.get('clipboard_files', True)
                and self.clip_generations.get(key) == self.window.clipboard_sync.sequence()):
            self.window.clipboard_sync.copy_files(event['paths'])
        pending = sum(e['status'] == 'offered' for e in self.events.values())
        # 导航序号：2 = 剪贴板，3 = 屏幕布局。只改剪贴板页的角标文字。
        self.window.nav_group.button(2).setText(tr('剪贴板 ({p0})', p0=pending) if pending else tr('剪贴板'))
        if persist and status == 'offered' and (not previous or previous['status'] != 'offered'):
            self.window.tray.showMessage(tr('收到文件请求'), event['title'] + tr(' · 打开“文件与剪贴板”接收'))
        if persist and status == 'complete' and (not previous or previous['status'] != 'complete'):
            self.window.tray.showMessage(tr('文件传输完成'), event['title'])
        if status in self.TERMINAL:
            self._remove_card(key)
            self.events.pop(key, None)
            self.clip_generations.pop(key, None)

    def _remove_card(self, key):
        row = self.rows.pop(key, None)
        if row:
            row[0].deleteLater()

    def _progress_card(self, key, event, previous):
        if key not in self.rows:
            box, body = card()
            title = text_label('', 'section', True)
            detail = text_label('', 'hint', True)
            title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            detail.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            progress = QProgressBar()
            progress.setRange(0, 1000)
            buttons = QHBoxLayout()
            body.addWidget(title)
            body.addWidget(detail)
            body.addWidget(progress)
            body.addLayout(buttons)
            self.records.insertWidget(0, box)
            self.rows[key] = (box, title, detail, progress, buttons)
        box, title, detail, progress, buttons = self.rows[key]
        title.setText((tr('发送 · ') if event['direction'] == 'send' else tr('接收 · ')) + event['title'])
        description = status_message(event['detail']) + f"  {size_text(event['done'])} / {size_text(event['total'])}"
        if event['status'] == 'transferring' and event.get('speed'):
            speed = event['speed']
            eta = max(0, int((event['total'] - event['done']) / speed))
            description += tr(' · {p0}/s · 剩余约 {p1} 秒', p0=size_text(speed), p1=eta)
        detail.setText(description)
        progress.setValue(int(event['done'] / max(1, event['total']) * 1000))
        progress.setVisible(event['status'] in {'preparing', 'waiting', 'offered', 'transferring'})
        if previous and previous['status'] == event['status']:
            return  # Keep native action buttons stable while progress updates arrive.
        while buttons.count():
            widget = buttons.takeAt(0).widget()
            if widget:
                widget.deleteLater()

        def button(text, callback):
            item = QPushButton(text)
            item.clicked.connect(callback)
            buttons.addWidget(item)
        status = event['status']
        if status == 'offered':
            button(tr('接收'), lambda: self.service.decide(key, True))
            button(tr('拒绝'), lambda: self.service.decide(key, False))
        elif status in {'preparing', 'waiting', 'transferring'}:
            button(tr('取消'), lambda: self.service.cancel(key))
