"""User-driven native permission requests with a visible, recoverable guide."""
import shlex
import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import QCoreApplication, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QHBoxLayout, QScrollArea, QVBoxLayout

from .audio_capture import request_screen_capture, screen_capture_allowed
from .i18n import tr
from .i18n_widgets import QDialog, QPushButton, QWidget
from .ui import StatusBadge, card, text_label

MAC_PERMISSIONS = {
    "accessibility": (tr('辅助功能'), tr('允许 MouseShare 控制鼠标与键盘，让另一台电脑的输入作用于本机。'),
                      "Privacy_Accessibility"),
    "input_monitoring": (tr('输入监控'), tr('允许读取本机键鼠操作，在跨屏时传给已配对的电脑。'),
                         "Privacy_ListenEvent"),
    "screen_capture": (tr('屏幕录制'), tr('允许采集本机系统声音，供「共享扬声器」使用；不采集麦克风。'),
                       "Privacy_ScreenCapture"),
}
# Only these two gate the input tap; screen recording needs a restart instead.
INPUT_PERMISSIONS = ('accessibility', 'input_monitoring')


def permission_status(backend):
    """All three TCC permissions in one place (the permission guide's model)."""
    status = dict(backend.permission_status())
    if sys.platform == 'darwin':
        try:
            status['screen_capture'] = bool(screen_capture_allowed())
        except Exception:  # noqa: BLE001 - a probe failure must not block the guide
            status['screen_capture'] = False
    return status


def restart_app():
    """Relaunch after permission changes; TCC grants only apply to new processes."""
    if sys.platform == 'darwin' and getattr(sys, 'frozen', False):
        bundle = Path(sys.executable).parents[2]
        command = ['open', '-n', str(bundle)]
    else:
        command = [sys.executable, '-m', 'mouseshare']
    try:
        subprocess.Popen(['/bin/sh', '-c', f'sleep 1; exec {" ".join(shlex.quote(p) for p in command)}'],
                         start_new_session=True, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
    except OSError:
        return False
    QCoreApplication.quit()
    return True


class PermissionGuide(QDialog):
    def __init__(self, backend, retry, parent=None, *, platform=None, status_provider=None, demo=False):
        super().__init__(parent)
        self.backend, self.retry = backend, retry
        self.platform = platform or sys.platform
        self.status_provider = status_provider or (lambda: permission_status(backend))
        self.demo = demo
        self._retried = False
        self.rows = {}
        self.setWindowTitle(tr('MouseShare · 系统权限设置'))
        self.resize(620, 800 if self.platform == "darwin" else 500 if self.platform.startswith('linux') else 380)
        self.setMinimumSize(540, 360)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(26, 24, 26, 20)
        layout.setSpacing(12)
        layout.addWidget(text_label(tr('开启系统权限') if self.platform == "darwin" else tr('检查输入服务'), "title"))
        layout.addWidget(text_label(tr('按下面三步开启权限，然后重启 MouseShare 即可使用全部功能。') if self.platform == "darwin"
                                    else tr('Linux 键鼠共享使用当前用户的 X11 图形会话。') if self.platform.startswith('linux')
                                    else tr('Windows 的键鼠共享通过本机输入服务运行。'), "subtitle", True))
        self.summary = text_label("", "section", True)
        layout.addWidget(self.summary)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        body = QVBoxLayout(content)
        body.setContentsMargins(0, 0, 6, 0)
        body.setSpacing(12)
        scroll.setWidget(content)
        layout.addWidget(scroll, 1)
        if self.platform == "darwin":
            for index, (kind, (title, purpose, _)) in enumerate(MAC_PERMISSIONS.items(), 1):
                box, section = card()
                section.setSpacing(10)
                heading = QHBoxLayout()
                heading.addWidget(text_label(tr('{index}. {title}', index=index, title=title), "section"), 1)
                badge = StatusBadge()
                heading.addWidget(badge)
                section.addLayout(heading)
                section.addWidget(text_label(purpose, "hint", True))
                instructions = (tr('系统设置 → 隐私与安全性 → {p0}\n找到 MouseShare，打开右侧开关。若系统要求验证，请使用登录密码或 Touch ID。', p0=title))
                section.addWidget(text_label(instructions, "hint", True))
                button = QPushButton(tr('开启{p0}', p0=title))
                button.setObjectName("primary")
                button.clicked.connect(lambda checked=False, k=kind: self.open_permission(k))
                section.addWidget(button, 0, Qt.AlignmentFlag.AlignLeft)
                self.rows[kind] = (badge, button)
                body.addWidget(box)
            body.addWidget(text_label(tr('列表里没有 MouseShare？点击「＋」，从「应用程序」选择 MouseShare.app。\n三项都开启后点击「重启 MouseShare」，屏幕录制权限才会生效。'),
                                      "hint", True))
        elif self.platform.startswith('linux'):
            box, section = card(tr('Linux 桌面会话'))
            section.addWidget(text_label(tr('X11／Xorg：以登录桌面的普通用户启动 MouseShare，点击「重新检查」。安装 .deb 后系统库会自动安装；便携包请按安装说明补齐依赖。'), 'hint', True))
            section.addWidget(text_label(tr('Wayland：请注销，在登录界面的会话菜单选择「Ubuntu on Xorg」或 「Plasma (X11)」，登录后重新打开。当前版本的 Wayland 可使用文件共享；剪贴板提供前台手动同步。'), 'hint', True))
            section.addWidget(text_label(tr('无需 root、input 组或放宽 X11 访问控制。远程 SSH 和无图形桌面环境可先完成安装，在实际桌面登录后使用键鼠共享。'), 'hint', True))
            body.addWidget(box)
        else:
            box, section = card(tr('Windows 输入服务'))
            section.addWidget(text_label(tr('如果输入服务未就绪，先点击「重新检查」。仍无法恢复时，请退出并重新打开 MouseShare，并确认它运行在当前登录的桌面中。'), "hint", True))
            section.addWidget(text_label(tr('电脑发现或连接失败时，请检查两台电脑是否在同一局域网，以及 Windows 专用网络的 MouseShare 防火墙规则。'), "hint", True))
            body.addWidget(box)
        body.addStretch()
        self.feedback = text_label("", "hint", True)
        layout.addWidget(self.feedback)
        actions = QHBoxLayout()
        check = QPushButton(tr('重新检查'))
        check.clicked.connect(self.recheck)
        actions.addWidget(check)
        actions.addStretch()
        self.restart_button = QPushButton(tr('重启 MouseShare'))
        self.restart_button.setObjectName("primary")
        self.restart_button.clicked.connect(self.restart)
        self.restart_button.setVisible(self.platform == "darwin")
        actions.addWidget(self.restart_button)
        self.done_button = QPushButton(tr('稍后设置'))
        self.done_button.clicked.connect(self.accept)
        actions.addWidget(self.done_button)
        layout.addLayout(actions)
        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self.refresh)
        self.refresh()

    def open_permission(self, kind):
        title, _, anchor = MAC_PERMISSIONS[kind]
        try:
            if not self.demo and not self.status_provider().get(kind, False):
                if kind == 'screen_capture':
                    request_screen_capture()
                else:
                    self.backend.request_permission(kind)
        except Exception:
            self.feedback.setText(tr('系统授权请求未完成，请在下面的系统设置页面手动开启。'))
        if self.demo:
            self.feedback.setText(tr('演示：将请求{p0}并打开对应的系统设置页面。', p0=title))
            return
        url = QUrl(f"x-apple.systempreferences:com.apple.preference.security?{anchor}")
        if QDesktopServices.openUrl(url):
            self.feedback.setText(tr('已打开「{p0}」。开启 MouseShare 的开关后返回此处。', p0=title))
        else:
            self.feedback.setText(tr('请手动打开：系统设置 → 隐私与安全性 → {p0}，然后开启 MouseShare。', p0=title))
        self.refresh()

    def recheck(self):
        self._retried = False
        if self.platform != "darwin":
            self.retry()
        self.refresh()
        status = self.status_provider()
        if self.platform == "darwin" and not all(status.get(k, False) for k in MAC_PERMISSIONS):
            self.feedback.setText(tr('若开关已开启但状态仍未更新，请点击「重启 MouseShare」（或退出并重新打开 MouseShare）后重试。'))

    def restart(self):
        if not restart_app():
            self.feedback.setText(tr('无法自动重启，请退出并重新打开 MouseShare 使权限生效。'))

    def refresh(self):
        if self.platform == "darwin":
            status = self.status_provider()
            for kind, (badge, button) in self.rows.items():
                granted = status.get(kind, False)
                badge.set_status(tr('已开启') if granted else tr('待开启'), "active" if granted else "warning")
                title = MAC_PERMISSIONS[kind][0]
                button.setText(tr('打开{p0}设置', p0=title) if granted else tr('开启{p0}', p0=title))
            input_ready = all(status.get(kind, False) for kind in INPUT_PERMISSIONS)
            granted = all(status.get(kind, False) for kind in MAC_PERMISSIONS)
            count = sum(bool(status.get(kind)) for kind in MAC_PERMISSIONS)
            if input_ready and not self.backend.ready() and not self._retried:
                self._retried = True
                self.retry()
            elif not input_ready:
                self._retried = False
            ready = granted and self.backend.ready()
            self.summary.setText(tr('三项权限已开启，键鼠共享与共享音频已就绪。') if ready else
                                 tr('权限已开启，请点击「重启 MouseShare」使全部权限生效。') if granted
                                 else tr('已完成 {p0} / 3 项，继续开启下方权限。', p0=count))
        else:
            ready = self.backend.ready()
            self.summary.setText(tr('输入服务已就绪。') if ready else getattr(self.backend, 'error', '') or tr('输入服务暂未就绪，请重新检查。'))
        self.done_button.setText(tr('完成') if ready else tr('稍后设置'))
        role = "primary" if ready else ""
        if self.done_button.objectName() != role:
            self.done_button.setObjectName(role)
            self.done_button.style().unpolish(self.done_button)
            self.done_button.style().polish(self.done_button)

    def showEvent(self, event):
        self.refresh()
        self.timer.start()
        super().showEvent(event)

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)
