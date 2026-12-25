"""Shared-audio tab: speaker sharing and microphone sharing between computers."""
import sys
import threading

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QApplication, QHBoxLayout, QMessageBox, QVBoxLayout

from .audio import ROLES, ROLE_LABELS, capability
from .audio_driver import (DriverInstallError, button_text, fallback_text,
                           guide_text, has_receipt, install_virtual_mic,
                           package_for, uninstall_supported, uninstall_virtual_mic)
from .i18n import tr
from .i18n_widgets import QCheckBox, QComboBox, QFrame, QPushButton, QWidget
from .mic_playback import virtual_mic_devices, virtual_mic_hint
from .mic_share import MIC_ROLE_LABELS, microphone_capability
from .ui import card, text_label


class _DiagnosticsBridge(QObject):
    """Marshals the worker-thread probe result back to the GUI thread."""

    done = Signal(object)


class _DriverBridge(QObject):
    """Marshals download/install progress from the worker thread."""

    progress = Signal(int, int)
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

        self.mic_driver_hint = text_label(guide_text(), 'hint', True)
        mic_body.addWidget(self.mic_driver_hint)
        self.mic_driver_status = text_label('', 'hint', True)
        mic_body.addWidget(self.mic_driver_status)
        package = package_for()
        self._driver_package = package.name if package else ''
        self._driver_running = False
        self.mic_driver_button = QPushButton(button_text())
        self.mic_driver_button.setEnabled(package is not None)
        self.mic_driver_button.clicked.connect(self.install_mic_driver)
        mic_body.addWidget(self.mic_driver_button)
        self.mic_driver_uninstall = QPushButton(tr('卸载由 MouseShare 安装的虚拟声卡'))
        self.mic_driver_uninstall.setVisible(False)
        self.mic_driver_uninstall.clicked.connect(self.uninstall_mic_driver)
        mic_body.addWidget(self.mic_driver_uninstall)
        self._driver_bridge = _DriverBridge(self)
        self._driver_bridge.progress.connect(self._driver_progress)
        self._driver_bridge.done.connect(self._driver_done)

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

    # ---- one-click virtual audio cable install ------------------------------

    def _reload_mic_devices(self):
        current = self.mic_device.currentData()
        self.mic_device.blockSignals(True)
        self.mic_device.clear()
        self.mic_device.addItem(tr('自动（虚拟声卡优先）'), '')
        self.mic_device.addItem(tr('本机扬声器（仅监听）'), '__speaker__')
        for name in virtual_mic_devices():
            self.mic_device.addItem(name, name)
        index = self.mic_device.findData(current)
        self.mic_device.setCurrentIndex(index if index >= 0 else 0)
        self.mic_device.blockSignals(False)

    def update_driver_status(self):
        if self._driver_running:
            return
        devices = virtual_mic_devices()
        if devices:
            suffix = (tr('（由 MouseShare 安装，可在下方卸载）')
                      if uninstall_supported() and has_receipt() else '')
            self.mic_driver_status.setText(tr('已检测到虚拟声卡：{p0}{p1}', p0=devices[0], p1=suffix))
        elif package_for() is None:
            self.mic_driver_status.setText(tr('未检测到虚拟声卡；当前系统需手动配置虚拟音频设备。'))
        else:
            self.mic_driver_status.setText(
                tr('未检测到虚拟声卡，点击下方按钮即可从官方地址下载并安装 {p0}。', p0=self._driver_package))
        if hasattr(self, 'mic_driver_uninstall'):
            owned = uninstall_supported() and has_receipt()
            self.mic_driver_uninstall.setVisible(owned)
            self.mic_driver_uninstall.setEnabled(owned)

    def install_mic_driver(self):
        if self._driver_running or package_for() is None:
            return
        self._driver_running = True
        self.mic_driver_button.setEnabled(False)
        self.mic_driver_status.setText(
            tr('正在下载 {p0} 官方安装包…', p0=self._driver_package))

        def work():
            try:
                package = install_virtual_mic(
                    progress=lambda done, total: self._driver_bridge.progress.emit(
                        int(done), int(total)))
                self._driver_bridge.done.emit(dict(
                    ok=True, name=package.name, meeting_device=package.meeting_device,
                    restart_required=bool(getattr(package, 'restart_required', False)),
                    restored_defaults=int(getattr(package, 'restored_defaults', 0) or 0),
                    already_installed=bool(getattr(package, 'already_installed', False)),
                    owned=bool(getattr(package, 'owned', True))))
            except DriverInstallError as exc:
                self._driver_bridge.done.emit(dict(ok=False, message=str(exc)))
            except Exception as exc:  # noqa: BLE001 - never crash the GUI thread
                self._driver_bridge.done.emit(dict(
                    ok=False, message=str(exc) or tr('安装虚拟声卡失败')))

        threading.Thread(target=work, daemon=True, name='virtual-mic-install').start()

    def uninstall_mic_driver(self):
        if self._driver_running or not uninstall_supported() or not has_receipt():
            return
        self._driver_running = True
        self.mic_driver_button.setEnabled(False)
        self.mic_driver_uninstall.setEnabled(False)
        self.mic_driver_status.setText(tr('正在卸载由 MouseShare 安装的虚拟声卡…'))

        def work():
            try:
                result = uninstall_virtual_mic()
                self._driver_bridge.done.emit(dict(
                    ok=True, uninstalled=True, removed=result.removed,
                    restart_required=result.restart_required))
            except DriverInstallError as exc:
                self._driver_bridge.done.emit(dict(
                    ok=False, message=str(exc), uninstalled=True))
            except Exception as exc:  # noqa: BLE001 - never crash the GUI thread
                self._driver_bridge.done.emit(dict(
                    ok=False, message=str(exc) or tr('卸载虚拟声卡失败'), uninstalled=True))

        threading.Thread(target=work, daemon=True, name='virtual-mic-uninstall').start()

    def _driver_progress(self, done, total):
        if not self._driver_running:
            return
        if total > 0:
            percent = min(99, int(done * 100 / total))
            self.mic_driver_status.setText(
                tr('正在下载 {p0}… {p1}%', p0=self._driver_package, p1=percent))
        elif done > 0:
            self.mic_driver_status.setText(
                tr('正在下载 {p0}… {p1} KB', p0=self._driver_package, p1=done // 1024))

    def _driver_done(self, result):
        self._driver_running = False
        self.mic_driver_button.setEnabled(package_for() is not None)
        owned = uninstall_supported() and has_receipt()
        self.mic_driver_uninstall.setVisible(owned)
        self.mic_driver_uninstall.setEnabled(owned)
        if result.get('uninstalled'):
            self._reload_mic_devices()
            self.update_driver_status()
            self.update_status()
            if result.get('ok'):
                if result.get('removed'):
                    lines = [tr('VB-CABLE 已卸载完成。')]
                    if result.get('restart_required'):
                        lines.append(tr('请重启电脑完成卸载；重启前会议软件可能仍能看到 CABLE Output。'))
                    else:
                        lines.append(tr('重启会议或录音软件后即不再显示 CABLE Output。'))
                else:
                    lines = [tr('系统中未检测到由 MouseShare 安装的 VB-CABLE，已清理安装记录。')]
                QMessageBox.information(self, tr('虚拟声卡卸载完成'), '\n'.join(lines))
            else:
                QMessageBox.warning(self, tr('虚拟声卡卸载未完成'), str(result.get('message', '')))
            return
        if result.get('ok'):
            self._reload_mic_devices()
            self.update_driver_status()
            self.update_status()
            name = result.get('name', self._driver_package)
            meeting = result.get('meeting_device', '')
            if result.get('already_installed'):
                if result.get('owned'):
                    lines = [tr('系统已安装 {p0}（由 MouseShare 安装）。请在会议软件里把麦克风选为「{p1}」。',
                                p0=name, p1=meeting)]
                else:
                    lines = [tr('系统已检测到 {p0}（不是由 MouseShare 安装的），已直接使用，不会接管或卸载它。请在会议软件里把麦克风选为「{p1}」。',
                                p0=name, p1=meeting)]
                if result.get('restart_required'):
                    lines.append(tr('该驱动当前状态异常，请重启电脑后再试。'))
                QMessageBox.information(self, tr('虚拟声卡已就绪'), '\n'.join(lines))
                return
            lines = [tr('{p0} 已安装完成。请在会议软件里把麦克风选为「{p1}」。',
                        p0=name, p1=meeting)]
            if sys.platform.startswith('win'):
                if result.get('restart_required'):
                    lines.append(tr('请重启电脑后生效；安装过程中若弹出 Windows 驱动信任提示，请选择「安装」。'))
                else:
                    lines.append(tr('驱动已生效，无需重启；安装过程中若弹出 Windows 驱动信任提示，请选择「安装」。'))
                if result.get('restored_defaults'):
                    lines.append(tr('安装程序改动的系统默认播放/录音设备已恢复为安装前的设置（{p0} 项）。',
                                    p0=result.get('restored_defaults')))
            else:
                lines.append(tr('重启会议或录音软件即可生效；若仍看不到设备，请重启电脑。'))
            lines.append(tr('如果正在监听对端麦克风，请重新开关一次「开启共享麦克风」让声音改走虚拟声卡。'))
            QMessageBox.information(self, tr('虚拟声卡安装完成'), '\n'.join(lines))
        else:
            self.update_driver_status()
            QMessageBox.warning(self, tr('虚拟声卡安装未完成'),
                                str(result.get('message', '')) + '\n\n' + fallback_text())

    def update_status(self):
        share = getattr(self.window, 'audio_share', None)
        if share is not None:
            self.status.setText(share.status())
        mic = getattr(self.window, 'mic_share', None)
        if mic is not None:
            self.mic_status.setText(mic.status())
        self.update_driver_status()
