"""Shared-audio tab: speaker sharing and microphone sharing between computers."""
from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QApplication, QHBoxLayout, QMessageBox, QVBoxLayout

from .audio import ROLES, ROLE_LABELS, capability
from .i18n import tr
from .i18n_widgets import QCheckBox, QComboBox, QFrame, QPushButton, QWidget
from .mic_playback import virtual_mic_devices, virtual_mic_hint
from .mic_share import MIC_ROLE_LABELS, microphone_capability
from .ui import card, text_label


class _DiagnosticsBridge(QObject):
    """Marshals the worker-thread probe result back to the GUI thread."""

    done = Signal(object)


class AudioPanel(QWidget):
    def __init__(self, window):
        super().__init__()
        self.window = window
        self.rows = {}
        self.mic_rows = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        self.status = text_label('', 'hint', True)
        layout.addWidget(self.status)
        box, body = card(tr('共享扬声器'), help=[
            tr('在一台电脑选择「扬声器源」，在另一台选择「扬声器端」，并在两台电脑都打开「开启共享音频」，源电脑正在播放的声音会实时送到扬声器端播放。'),
            tr('角色会同步给对应电脑，任意一台电脑上修改都会生效；同一时间连接一个扬声器端。'),
            tr('只传输系统声音，不会采集麦克风；麦克风共享在下方独立开关。'),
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
        body.addWidget(text_label(capability(), 'hint', True))
        layout.addWidget(box)

        mic = getattr(window, 'mic_share', None)
        self.mic_status = text_label('', 'hint', True)
        layout.addWidget(self.mic_status)
        mic_box, mic_body = card(tr('共享麦克风'), help=[
            virtual_mic_hint(),
            tr('麦克风共享与扬声器共享各自独立，可只开启其中一项；角色同样会同步给对应电脑。'),
        ])
        self.mic_enabled = QCheckBox(tr('开启共享麦克风'))
        self.mic_enabled.setChecked(bool(mic.enabled) if mic else
                                    bool(window.settings.get('mic_sharing', False)))
        self.mic_enabled.toggled.connect(self.toggle_mic)
        mic_body.addWidget(self.mic_enabled)
        mic_row = QHBoxLayout()
        mic_row.addWidget(text_label(tr('本机角色'), 'section'))
        self.mic_local = QComboBox()
        self.mic_local.setAccessibleName(tr('本机麦克风角色'))
        for role, label in MIC_ROLE_LABELS.items():
            self.mic_local.addItem(label, role)
        self.mic_local.setCurrentIndex(max(0, self.mic_local.findData(
            mic.local_role if mic else window.settings.get('mic_role', 'off'))))
        self.mic_local.currentIndexChanged.connect(self.change_mic_local)
        mic_row.addWidget(self.mic_local, 1)
        mic_body.addLayout(mic_row)

        dev_row = QHBoxLayout()
        dev_row.addWidget(text_label(tr('麦克风输出设备'), 'section'))
        self.mic_device = QComboBox()
        self.mic_device.setAccessibleName(tr('麦克风输出设备'))
        self.mic_device.addItem(tr('自动（虚拟声卡优先）'), '')
        self.mic_device.addItem(tr('本机扬声器（仅监听）'), '__speaker__')
        for name in virtual_mic_devices():
            self.mic_device.addItem(name, name)
        current_device = mic.output_device() if mic else str(window.settings.get('mic_device', '') or '')
        index = self.mic_device.findData(current_device)
        self.mic_device.setCurrentIndex(index if index >= 0 else 0)
        self.mic_device.currentIndexChanged.connect(self.change_mic_device)
        dev_row.addWidget(self.mic_device, 1)
        mic_body.addLayout(dev_row)

        mic_body.addWidget(text_label(tr('网络中的电脑（麦克风角色）'), 'section'))
        self.mic_peers = QVBoxLayout()
        self.mic_peers.setSpacing(6)
        mic_body.addLayout(self.mic_peers)
        mic_body.addWidget(text_label(microphone_capability(), 'hint', True))
        layout.addWidget(mic_box)
        layout.addStretch()
        self.refresh()
        changed = getattr(window.audio_share, 'changed', None)
        if changed is not None:
            changed.connect(self.update_status)
        mic_changed = getattr(mic, 'changed', None)
        if mic_changed is not None:
            mic_changed.connect(self.update_status)
        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self.update_status)
        self.timer.start()

    def toggle(self, value):
        self.window.audio_share.set_enabled(value)
        self.update_status()

    def toggle_mic(self, value):
        mic = getattr(self.window, 'mic_share', None)
        if mic is not None:
            mic.set_enabled(value)
        self.update_status()

    def change_local(self):
        self.window.audio_share.set_local_role(self.local.currentData())
        self.update_status()

    def change_mic_local(self):
        mic = getattr(self.window, 'mic_share', None)
        if mic is not None:
            mic.set_local_role(self.mic_local.currentData())
        self.update_status()

    def change_mic_device(self):
        mic = getattr(self.window, 'mic_share', None)
        if mic is not None:
            mic.set_output_device(self.mic_device.currentData() or '')
        self.update_status()

    def refresh_local(self):
        share = self.window.audio_share
        index = self.local.findData(share.local_role)
        if index >= 0 and index != self.local.currentIndex():
            self.local.blockSignals(True)
            self.local.setCurrentIndex(index)
            self.local.blockSignals(False)
        mic = getattr(self.window, 'mic_share', None)
        if mic is not None:
            index = self.mic_local.findData(mic.local_role)
            if index >= 0 and index != self.mic_local.currentIndex():
                self.mic_local.blockSignals(True)
                self.mic_local.setCurrentIndex(index)
                self.mic_local.blockSignals(False)
        self.update_status()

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

    def _refresh_rows(self, container, rows, labels, role_of, on_change):
        peers = dict(self.window.settings.get('peers') or {})
        sessions = getattr(self.window.network, 'sessions', {}) if hasattr(self.window, 'network') else {}
        keys = list(dict.fromkeys([*peers, *sessions]))
        for key in list(rows):
            if key not in keys:
                widget = rows.pop(key)
                widget[0].deleteLater()
        for key in keys:
            if key in rows:
                continue
            session = sessions.get(key)
            name = (peers.get(key) or {}).get('name') or getattr(session, 'peer_name', key[:8])
            row_widget = QFrame()
            row = QHBoxLayout(row_widget)
            row.setContentsMargins(0, 0, 0, 0)
            row.addWidget(text_label(name, 'section'), 1)
            combo = QComboBox()
            combo.setAccessibleName(tr('{p0} 的音频角色', p0=name))
            for role, label in labels.items():
                combo.addItem(label, role)
            combo.setCurrentIndex(max(0, combo.findData(role_of(key))))
            combo.currentIndexChanged.connect(
                lambda _i, k=key, c=combo: on_change(k, c.currentData()))
            row.addWidget(combo, 1)
            container.addWidget(row_widget)
            rows[key] = (row_widget, combo)

    def refresh(self):
        share = self.window.audio_share
        mic = getattr(self.window, 'mic_share', None)
        self._refresh_rows(self.peers, self.rows, ROLE_LABELS,
                           share.peer_role, self.change_peer)
        self._refresh_rows(self.mic_peers, self.mic_rows, MIC_ROLE_LABELS,
                           mic.peer_role if mic else lambda _k: 'off', self.change_mic_peer)
        self.update_status()

    def change_peer(self, key, role):
        self.window.audio_share.set_peer_role(key, role)
        self.update_status()

    def change_mic_peer(self, key, role):
        mic = getattr(self.window, 'mic_share', None)
        if mic is not None:
            mic.set_peer_role(key, role)
        self.update_status()

    def update_status(self):
        share = getattr(self.window, 'audio_share', None)
        if share is not None:
            self.status.setText(share.status())
        mic = getattr(self.window, 'mic_share', None)
        if mic is not None:
            self.mic_status.setText(mic.status())
