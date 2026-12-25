"""One-click guided install of the free virtual audio cable driver.

Neither VB-CABLE nor BlackHole may be bundled into MouseShare's own installer:
VB-Audio only allows a combined product under a paid distributor licence, and
BlackHole is GPL-3.0. So on request the app downloads the unmodified official
package straight from the vendor, checks its pinned SHA-256, and hands it to
the vendor's own installer behind the normal OS administrator prompt.
"""
from __future__ import annotations

import hashlib
import os
import shlex
import shutil
import ssl
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

from . import __version__
from .config import data_dir
from .i18n import tr

CHUNK = 64 * 1024
UA = f'MouseShare/{__version__} driver-setup'
WINDOWS_SETUP = 'VBCABLE_Setup_x64.exe'


class DriverInstallError(RuntimeError):
    """A failure the user can act on (network, checksum, UAC, installer)."""


@dataclass(frozen=True)
class DriverPackage:
    """One vendor's unmodified official installer, pinned by SHA-256."""

    name: str
    filename: str
    url: str
    sha256: str
    size: int
    meeting_device: str


WINDOWS_PACKAGE = DriverPackage(
    name='VB-CABLE',
    filename='VBCABLE_Driver_Pack45.zip',
    url='https://download.vb-audio.com/Download_CABLE/VBCABLE_Driver_Pack45.zip',
    sha256='b950e39f01af1d04ea623c8f6d8eb9b6ea5c477c637295fabf20631c85116bfb',
    size=1318877,
    meeting_device='CABLE Output (VB-Audio Virtual Cable)',
)

MACOS_PACKAGE = DriverPackage(
    name='BlackHole 2ch',
    filename='BlackHole2ch-0.7.1.pkg',
    url='https://existential.audio/downloads/BlackHole2ch-0.7.1.pkg',
    sha256='57b540f27a3e29c37e310e01bee0fdfab76733087e47f997ef9dccf851400dcf',
    size=0,
    meeting_device='BlackHole 2ch',
)


def package_for(platform=None):
    """The virtual cable package this OS needs, or None when unsupported."""
    name = platform or sys.platform
    if name.startswith('win'):
        return WINDOWS_PACKAGE
    if name == 'darwin':
        return MACOS_PACKAGE
    return None


def guide_text():
    """Inline explanation of which software each OS installs, for the panel."""
    return tr('Windows 接收端需安装 VB-CABLE，macOS 接收端需安装 BlackHole 2ch；装好后在会议软件里把麦克风选为 CABLE Output / BlackHole 2ch。下方按钮只会下载当前电脑需要的那个。')


def button_text(platform=None):
    package = package_for(platform)
    if package is None:
        return tr('当前系统暂不支持一键安装虚拟声卡')
    return tr('一键下载并安装 {p0}（官方来源）', p0=package.name)


def fallback_text(platform=None):
    package = package_for(platform)
    if package is None:
        return ''
    if (platform or sys.platform).startswith('win'):
        return tr('也可以手动下载官方安装包：{p0}', p0=package.url)
    return tr('也可以手动安装：在终端执行 brew install blackhole-2ch，或访问 {p0}', p0=package.url)


def _default_opener():
    """Give HTTPS a real CA bundle inside frozen builds (same as updates)."""
    try:
        import certifi
        cafile = certifi.where()
    except ImportError:
        cafile = None
    if not cafile or not os.path.isfile(cafile):
        return urllib.request
    context = ssl.create_default_context()
    context.load_verify_locations(cafile=cafile)
    return urllib.request.build_opener(urllib.request.HTTPSHandler(context=context))


OPENER = _default_opener()


def _open(opener, request, timeout):
    target = opener or OPENER
    method = getattr(target, 'urlopen', None) or target.open
    return method(request, timeout=timeout)


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        for chunk in iter(lambda: handle.read(CHUNK), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _unlink(path):
    try:
        os.unlink(path)
    except OSError:
        pass


def fetch_package(package, directory=None, progress=None, opener=None):
    """Download the official package, verify SHA-256, and cache it on disk."""
    target_dir = Path(directory) if directory else data_dir() / 'drivers'
    target_dir.mkdir(parents=True, exist_ok=True)
    final = target_dir / package.filename
    expected = package.sha256.lower()
    if final.is_file() and sha256_file(final) == expected:
        if progress:
            progress(1, 1)
        return final
    partial = final.with_name(final.name + '.part')
    request = urllib.request.Request(package.url, headers={'User-Agent': UA})
    try:
        with _open(opener, request, 60) as response, open(partial, 'wb') as handle:
            headers = getattr(response, 'headers', None) or {}
            total = int(headers.get('Content-Length') or package.size or 0)
            done = 0
            while True:
                chunk = response.read(CHUNK)
                if not chunk:
                    break
                handle.write(chunk)
                done += len(chunk)
                if progress:
                    progress(done, total)
        if sha256_file(partial) != expected:
            raise DriverInstallError(
                tr('{p0} 安装包 SHA-256 校验失败，已删除下载文件，请重试。', p0=package.name))
        os.replace(partial, final)
    except DriverInstallError:
        _unlink(partial)
        raise
    except Exception as exc:  # noqa: BLE001 - network and disk errors alike
        _unlink(partial)
        raise DriverInstallError(
            tr('下载 {p0} 失败：{p1}', p0=package.name, p1=str(exc)[:160])) from exc
    return final


def extract_windows_setup(archive, directory):
    """Extract VB-CABLE's flat official zip safely; return the x64 setup exe."""
    target_dir = Path(directory)
    target_dir.mkdir(parents=True, exist_ok=True)
    setup = None
    try:
        with zipfile.ZipFile(archive) as bundle:
            for info in bundle.infolist():
                name = info.filename
                if not name or name.endswith('/'):
                    continue
                # The official pack is flat; refuse nested or parent paths so a
                # tampered archive can never write outside the temp directory.
                if Path(name).name != name or name in {'.', '..'}:
                    raise DriverInstallError(tr('安装包内容异常（路径越界），已停止安装。'))
                bundle.extract(info, target_dir)
                if name.lower() == WINDOWS_SETUP.lower():
                    setup = target_dir / name
    except zipfile.BadZipFile as exc:
        raise DriverInstallError(tr('安装包已损坏，请重试下载。')) from exc
    if setup is None or not setup.is_file():
        raise DriverInstallError(tr('安装包中未找到 VB-CABLE 安装程序。'))
    return setup


def windows_elevation_command(setup):
    """PowerShell argv that runs VB-CABLE's own silent setup as administrator."""
    quoted = str(setup).replace("'", "''")
    script = (
        f"$p = Start-Process -FilePath '{quoted}' -ArgumentList '-i','-h' "
        "-Verb RunAs -PassThru -Wait; exit $p.ExitCode"
    )
    return ['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', script]


def macos_install_script(pkg):
    """Shell command: install the pkg system-wide, then reload CoreAudio."""
    return (
        f'/usr/sbin/installer -pkg {shlex.quote(str(pkg))} -target /; '
        'status=$?; /usr/bin/killall -9 coreaudiod >/dev/null 2>&1 || true; exit $status'
    )


def _applescript_quote(text):
    return '"' + text.replace('\\', '\\\\').replace('"', '\\"') + '"'


def macos_admin_command(shell_command):
    """osascript argv that runs the installer after the admin password dialog."""
    script = f'do shell script {_applescript_quote(shell_command)} with administrator privileges'
    return ['/usr/bin/osascript', '-e', script]


def run_installer(argv, *, timeout=900, runner=None):
    """Run the vendor installer command; tests inject `runner`."""
    if runner is not None:
        return runner(argv)
    kwargs = {}
    if sys.platform.startswith('win'):
        kwargs['creationflags'] = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    try:
        return subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, timeout=timeout, **kwargs)
    except subprocess.TimeoutExpired as exc:
        raise DriverInstallError(tr('安装程序超时未结束，请检查是否已安装完成。')) from exc
    except OSError as exc:
        raise DriverInstallError(tr('无法启动安装程序：{p0}', p0=str(exc)[:160])) from exc


def _run_package(package, archive, platform, runner):
    if platform.startswith('win'):
        extract_dir = Path(tempfile.mkdtemp(prefix='vbcable-', dir=str(archive.parent)))
        try:
            setup = extract_windows_setup(archive, extract_dir)
            argv = windows_elevation_command(setup)
            result = run_installer(argv, runner=runner)
        finally:
            shutil.rmtree(extract_dir, ignore_errors=True)
    else:
        argv = macos_admin_command(macos_install_script(archive))
        result = run_installer(argv, runner=runner)
    if result.returncode != 0:
        detail = (getattr(result, 'stderr', '') or '').strip().splitlines()
        suffix = f'：{detail[-1][:160]}' if detail else ''
        raise DriverInstallError(
            tr('{p0} 安装未完成（退出码 {p1}）{p2}。如刚取消了管理员授权，请重试并在系统弹窗中允许。',
               p0=package.name, p1=result.returncode, p2=suffix))
    return package


def install_virtual_mic(directory=None, platform=None, progress=None, opener=None, runner=None):
    """Download and run the official virtual-cable installer; return the package."""
    platform = platform or sys.platform
    package = package_for(platform)
    if package is None:
        raise DriverInstallError(tr('当前系统暂不支持一键安装虚拟声卡，请参考界面说明手动配置。'))
    archive = fetch_package(package, directory, progress=progress, opener=opener)
    return _run_package(package, archive, platform, runner)
