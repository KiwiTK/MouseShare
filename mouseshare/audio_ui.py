"""Shared-audio tab: assign an input / output / local role to each computer."""
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout

from .audio import ROLES, ROLE_LABELS, capability
from .i18n import tr
from .i18n_widgets import QCheckBox, QComboBox, QFrame, QWidget
from .ui import card, text_label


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
            tr('为网络中的每台电脑指定角色：输入端采集麦克风／系统声音，输出端播放其他电脑的声音，本机则保持声音不外发。'),
            tr('角色会同步给对应电脑，任意一台电脑上修改都会生效。'),
            tr('实时音频流需要系统级环回采集与虚拟声卡（Oink 亦依赖虚拟麦克风）；当前版本先完成选项卡与角色同步，接入后端后即可启用。'),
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
        body.addWidget(text_label(tr('网络中的电脑'), 'section'))
        self.peers = QVBoxLayout()
        self.peers.setSpacing(6)
        body.addLayout(self.peers)
        self.refresh()
        body.addWidget(text_label(capability(), 'hint', True))
        layout.addWidget(box)
        layout.addStretch()
        self.update_status()

    def toggle(self, value):
        self.window.settings.set(audio_sharing=value)
        self.window.audio_share.announce()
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

    def refresh(self):
        peers = dict(self.window.settings.get('peers') or {})
        sessions = getattr(self.window.network, 'sessions', {})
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
            saved = (self.window.settings.get('audio_peer_roles', {}) or {}).get(key, 'off')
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
        self.status.setText(self.window.audio_share.status())
        self.local.setEnabled(self.enabled.isChecked())
