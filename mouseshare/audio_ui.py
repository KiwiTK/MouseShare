"""Shared-audio tab: speaker sharing between computers (microphone later)."""
from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication, QHBoxLayout, QMessageBox, QVBoxLayout

from .audio import ROLES, ROLE_LABELS, capability
from .i18n import tr
from .i18n_widgets import QCheckBox, QComboBox, QFrame, QPushButton, QWidget
from .ui import card, text_label


class _DiagnosticsBridge(QObject):
    """Marshals the worker-thread probe result back to the GUI thread."""
    done = Signal(object)


class AudioPanel(QWidget):
    def __init__(self, window):
        super().__init__()
        self.window = window
        self.rows = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        self.status = text_label('', 'hint', True)
        layout.addWidget(self.status)
        box, body = card(tr('共享音频'), help=[
            tr('共享扬声器：在一台电脑选择「扬声器源」，在另一台选择「扬声器端」，并在两台电脑都打开「开启共享音频」，源电脑正在播放的声音会实时送到扬声器端播放。'),
            tr('角色会同步给对应电脑，任意一台电脑上修改都会生效；同一时间连接一个扬声器端。'),
            tr('共享麦克风暂未提供，将在后续版本加入；当前只传输系统声音，不会采集麦克风。'),
        ])
        self.enabled = QCheckBox(tr('开启共享音频'))
        self.enabled.setChecked(window.settings.get('audio_sharing', False))
        self.enabled.toggled.connect(self.toggle)
        body.addWidget(self.enabled)
        row = QHBoxLayout()
        row.addWidget(text_label(tr('本机角色'), 'section'))
        self.local = QComboBox()
        self.local.setAccessibleName(tr('本机音频角色'))
        for role in ROLES:
            self.local.addItem(ROLE_LABELS[role], role)
        self.local.setCurrentIndex(max(0, self.local.findData(window.audio_share.local_role)))
        self.local.currentIndexChanged.connect(self.change_local)
        row.addWidget(self.local, 1)
        body.addLayout(row)
        self.permission = QPushButton(tr('打开「屏幕录制」权限设置'))
        self.permission.setToolTip(tr('在「隐私与安全性 → 屏幕录制」勾选 MouseShare 后重新打开共享音频'))
        self.permission.clicked.connect(self.open_permission)
        self.permission.setVisible(False)
        body.addWidget(self.permission)
        self.diagnose_button = QPushButton(tr('音频自检（约 3 秒，结果可复制给我）'))
        self.diagnose_button.clicked.connect(self.run_diagnostics)
        body.addWidget(self.diagnose_button)
        self._diagnostics_running = False
        self._diagnostics_bridge = _DiagnosticsBridge(self)
        self._diagnostics_bridge.done.connect(self.show_diagnostics)
        body.addWidget(text_label(tr('网络中的电脑'), 'section'))
        self.peers = QVBoxLayout()
        self.peers.setSpacing(6)
        body.addLayout(self.peers)
        self.refresh()
        body.addWidget(text_label(capability(), 'hint', True))
        layout.addWidget(box)
        layout.addStretch()
        self.update_status()
        changed = getattr(window.audio_share, 'changed', None)
        if changed is not None:
            changed.connect(self.update_status)
        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self.update_status)
        self.timer.start()

    def toggle(self, value):
        self.window.audio_share.set_enabled(value)
        self.update_status()

    def change_local(self):
        self.window.audio_share.set_local_role(self.local.currentData())
        self.update_status()

    def refresh_local(self):
        role = self.window.audio_share.local_role
        index = self.local.findData(role)
        if index >= 0 and index != self.local.currentIndex():
            self.local.blockSignals(True)
            self.local.setCurrentIndex(index)
            self.local.blockSignals(False)
        self.update_status()

    def open_permission(self):
        QDesktopServices.openUrl(QUrl('x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture'))

    def run_diagnostics(self):
        """Check capture and playback locally, then show the report."""
        if self._diagnostics_running:
            return
        import threading
        from .audio_diag import diagnose
        self._diagnostics_running = True
        self.diagnose_button.setEnabled(False)
        self.status.setText(tr('正在自检本机音频采集与播放，约 3 秒…'))

        def work():
            try:
                result = diagnose(2.0)
            except Exception as exc:  # noqa: BLE001 - diagnostics must never crash
                result = dict(report=tr('自检失败：{p0}', p0=str(exc)))
            self._diagnostics_bridge.done.emit(result)

        threading.Thread(target=work, daemon=True, name='audio-diagnostics').start()

    def show_diagnostics(self, result):
        self._diagnostics_running = False
        self.diagnose_button.setEnabled(True)
        report = result.get('report', '')
        try:
            from .config import data_dir
            (data_dir() / 'audio-diagnostics.txt').write_text(report, encoding='utf-8')
        except OSError:
            pass
        QApplication.clipboard().setText(report)
        QMessageBox.information(self, tr('音频自检结果'),
                                report + '\n\n' + tr('结果已复制到剪贴板，并保存到配置目录 audio-diagnostics.txt'))
        self.update_status()

    def refresh(self):
        peers = dict(self.window.settings.get('peers') or {})
        sessions = getattr(self.window.network, 'sessions', {}) if hasattr(self.window, 'network') else {}
        keys = list(dict.fromkeys([*peers, *sessions]))
        for key in list(self.rows):
            if key not in keys:
                widget = self.rows.pop(key)
                widget[0].deleteLater()
        for key in keys:
            if key in self.rows:
                continue
            session = sessions.get(key)
            name = (peers.get(key) or {}).get('name') or getattr(session, 'peer_name', key[:8])
            row_widget = QFrame()
            row = QHBoxLayout(row_widget)
            row.setContentsMargins(0, 0, 0, 0)
            row.addWidget(text_label(name, 'section'), 1)
            combo = QComboBox()
            combo.setAccessibleName(tr('{p0} 的音频角色', p0=name))
            for role in ROLES:
                combo.addItem(ROLE_LABELS[role], role)
            saved = self.window.audio_share.peer_role(key)
            combo.setCurrentIndex(max(0, combo.findData(saved)))
            combo.currentIndexChanged.connect(
                lambda _i, k=key, c=combo: self.change_peer(k, c.currentData()))
            row.addWidget(combo, 1)
            self.peers.addWidget(row_widget)
            self.rows[key] = (row_widget, combo)
        self.update_status()

    def change_peer(self, key, role):
        self.window.audio_share.set_peer_role(key, role)
        self.update_status()

    def update_status(self):
        share = getattr(self.window, 'audio_share', None)
        if share is None:
            return
        self.status.setText(share.status())
        self.permission.setVisible(bool(share.needs_screen_permission()))
