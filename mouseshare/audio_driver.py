"""One-click guided install of the free virtual audio cable driver.

Neither VB-CABLE nor BlackHole may be bundled into MouseShare's own installer:
VB-Audio only allows a combined product under a paid distributor licence, and
BlackHole is GPL-3.0. So on request the app downloads the unmodified official
package straight from the vendor, checks its pinned SHA-256, and hands it to
the vendor's own installer behind the normal OS administrator prompt.

Windows hardening mirrors what a careful vendor installer does:
  * the extracted setup executable must match its pinned SHA-256 and carry a
    valid Authenticode signature from VB-Audio before elevation;
  * system default render/capture endpoints are snapshotted first and restored
    afterwards, because the vendor setup can silently move them to CABLE Input;
  * the devnode is polled after installation and Windows' own ProblemCode
    decides whether a reboot is really required;
  * an ownership receipt records what MouseShare installed: an existing
    VB-CABLE that MouseShare did not install is used but never taken over,
    and only an owned driver can be uninstalled from the app.
"""
from __future__ import annotations

import hashlib
import json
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
WINDOWS_SETUP_SHA256 = '734c35dfa6d98f48782a451633ceb471166ec70d60482fd89a1123d0ee3c4f41'
WINDOWS_SIGNER_THUMBPRINT = 'A77952D93229D0EC36E2543081EEA7D125732B9C'
WINDOWS_DEVICE_FILTER = 'VBAUDIOVACWDM*'
RECEIPT_FILENAME = 'mic_driver_receipt.json'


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


@dataclass(frozen=True)
class DriverInstallResult:
    """Outcome of one install/ensure-vmic operation for the UI."""

    name: str
    meeting_device: str
    restart_required: bool = False
    restored_defaults: int = 0
    already_installed: bool = False
    owned: bool = True


@dataclass(frozen=True)
class DriverUninstallResult:
    removed: bool
    restart_required: bool = False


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


# ---- ownership receipt ------------------------------------------------------

def receipt_path(directory=None):
    """Path of the Windows ownership receipt (inside data_dir()/drivers)."""
    base = Path(directory) if directory else data_dir() / 'drivers'
    return base / RECEIPT_FILENAME


def read_receipt(directory=None):
    try:
        value = json.loads(receipt_path(directory).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def write_receipt(directory=None, **fields):
    path = receipt_path(directory)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(fields, ensure_ascii=False, sort_keys=True), encoding='utf-8')


def clear_receipt(directory=None):
    try:
        receipt_path(directory).unlink()
    except OSError:
        pass


def has_receipt(directory=None):
    return read_receipt(directory) is not None


def uninstall_supported(platform=None):
    """Only Windows can remove a VB-CABLE that MouseShare installed."""
    return (platform or sys.platform).startswith('win')


# ---- download helpers -------------------------------------------------------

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


# ---- archive extraction and verification -----------------------------------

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


def verify_windows_setup(setup):
    """Pin the extracted setup executable before anything elevates it."""
    actual = sha256_file(setup).lower()
    if actual != WINDOWS_SETUP_SHA256.lower():
        raise DriverInstallError(tr('VB-CABLE 安装程序 SHA-256 校验失败，已停止安装。'))
    return setup


# ---- macOS install ----------------------------------------------------------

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


# ---- Windows helper scripts -------------------------------------------------

AUDIO_DEFAULTS_CSHARP = r'''
using System;
using System.Runtime.InteropServices;

public static class MouseShareAudioDefaults {
    [ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")]
    private class MMDeviceEnumeratorComObject { }

    [Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface IMMDeviceEnumerator {
        [PreserveSig] int EnumAudioEndpoints(int dataFlow, int stateMask, out IntPtr devices);
        [PreserveSig] int GetDefaultAudioEndpoint(int dataFlow, int role, out IMMDevice device);
        [PreserveSig] int GetDevice([MarshalAs(UnmanagedType.LPWStr)] string id, out IMMDevice device);
        [PreserveSig] int RegisterEndpointNotificationCallback(IntPtr client);
        [PreserveSig] int UnregisterEndpointNotificationCallback(IntPtr client);
    }

    [Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface IMMDevice {
        [PreserveSig] int Activate(ref Guid iid, int clsCtx, IntPtr activationParams,
                                   [MarshalAs(UnmanagedType.IUnknown)] out object iface);
        [PreserveSig] int OpenPropertyStore(int access, out IntPtr store);
        [PreserveSig] int GetId([MarshalAs(UnmanagedType.LPWStr)] out string id);
        [PreserveSig] int GetState(out int state);
    }

    [ComImport, Guid("870af99c-171d-4f9e-af0d-e63df40c2bc9")]
    private class PolicyConfigClient { }

    [Guid("f8679f50-850a-41cf-9c72-430f290290c8"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface IPolicyConfig {
        [PreserveSig] int GetMixFormat([MarshalAs(UnmanagedType.LPWStr)] string name, IntPtr format);
        [PreserveSig] int GetDeviceFormat([MarshalAs(UnmanagedType.LPWStr)] string name, bool bDefault, IntPtr format);
        [PreserveSig] int ResetDeviceFormat([MarshalAs(UnmanagedType.LPWStr)] string name);
        [PreserveSig] int SetDeviceFormat([MarshalAs(UnmanagedType.LPWStr)] string name, IntPtr endpointFormat, IntPtr mixFormat);
        [PreserveSig] int GetProcessingPeriod([MarshalAs(UnmanagedType.LPWStr)] string name, bool bDefault, IntPtr defaultPeriod, IntPtr minPeriod);
        [PreserveSig] int SetProcessingPeriod([MarshalAs(UnmanagedType.LPWStr)] string name, IntPtr period);
        [PreserveSig] int GetShareMode([MarshalAs(UnmanagedType.LPWStr)] string name, IntPtr mode);
        [PreserveSig] int SetShareMode([MarshalAs(UnmanagedType.LPWStr)] string name, IntPtr mode);
        [PreserveSig] int GetPropertyValue([MarshalAs(UnmanagedType.LPWStr)] string name, bool bFxStore, IntPtr key, IntPtr value);
        [PreserveSig] int SetPropertyValue([MarshalAs(UnmanagedType.LPWStr)] string name, bool bFxStore, IntPtr key, IntPtr value);
        [PreserveSig] int SetDefaultEndpoint([MarshalAs(UnmanagedType.LPWStr)] string name, int role);
        [PreserveSig] int SetEndpointVisibility([MarshalAs(UnmanagedType.LPWStr)] string name, bool visible);
    }

    public static string[] Snapshot() {
        var result = new string[6];
        IMMDeviceEnumerator enumerator = (IMMDeviceEnumerator)(new MMDeviceEnumeratorComObject());
        try {
            for (int flow = 0; flow < 2; flow++) {
                for (int role = 0; role < 3; role++) {
                    IMMDevice device = null;
                    try {
                        if (enumerator.GetDefaultAudioEndpoint(flow, role, out device) == 0 && device != null) {
                            string id;
                            if (device.GetId(out id) == 0) result[flow * 3 + role] = id;
                        }
                    } catch { } finally { if (device != null) Marshal.ReleaseComObject(device); }
                }
            }
        } finally { Marshal.ReleaseComObject(enumerator); }
        return result;
    }

    public static int Restore(string[] snapshot) {
        if (snapshot == null || snapshot.Length != 6) return 0;
        int changed = 0;
        string[] current = Snapshot();
        IPolicyConfig policy = (IPolicyConfig)(new PolicyConfigClient());
        try {
            for (int flow = 0; flow < 2; flow++) {
                for (int role = 0; role < 3; role++) {
                    int index = flow * 3 + role;
                    string wanted = snapshot[index];
                    if (String.IsNullOrEmpty(wanted) || wanted == current[index]) continue;
                    try {
                        if (policy.SetDefaultEndpoint(wanted, role) == 0) changed++;
                    } catch { }
                }
            }
        } finally { Marshal.ReleaseComObject(policy); }
        return changed;
    }
}
'''.strip('\n')


def _ps_quote(text):
    """PowerShell single-quoted literal (quotes are doubled)."""
    return "'" + str(text).replace("'", "''") + "'"


def windows_powershell_argv(script):
    return ['powershell', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
            '-Command', script]


def _parse_json_output(stdout):
    """Last JSON line printed by our PowerShell scripts, or None."""
    for line in reversed((stdout or '').strip().splitlines()):
        line = line.strip()
        if not line.startswith('{'):
            continue
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    return None


def windows_query_script():
    """Read-only VB-CABLE device state (no elevation, no changes)."""
    return '\n'.join([
        "$ErrorActionPreference = 'SilentlyContinue'",
        "[Console]::OutputEncoding = New-Object Text.UTF8Encoding($false)",
        f"$devices = @(Get-PnpDevice -PresentOnly | Where-Object {{ $_.InstanceId -like '{WINDOWS_DEVICE_FILTER}' }})",
        "$result = @{ present = ($devices.Count -gt 0); instance = ''; version = ''; inf = ''; problem = 0; restart = $false }",
        "if ($devices.Count -gt 0) {",
        "  $device = $devices[0]",
        "  $result.instance = [string]$device.InstanceId",
        "  try { $result.version = [string](Get-PnpDeviceProperty -InstanceId $device.InstanceId -KeyName 'DEVPKEY_Device_DriverVersion' -ErrorAction Stop).Data } catch { }",
        "  try { $result.inf = [string](Get-PnpDeviceProperty -InstanceId $device.InstanceId -KeyName 'DEVPKEY_Device_DriverInfPath' -ErrorAction Stop).Data } catch { }",
        "  try { $result.problem = [int](Get-PnpDeviceProperty -InstanceId $device.InstanceId -KeyName 'DEVPKEY_Device_ProblemCode' -ErrorAction Stop).Data } catch { }",
        "  $result.restart = [bool](($device.Status -ne 'OK') -or ($result.problem -in @(10, 14)))",
        "}",
        "$result | ConvertTo-Json -Compress",
        "",
    ])


def windows_install_script(setup, stage):
    """Verify, snapshot/restore defaults, run vendor setup elevated, check reboot."""
    lines = [
        "$ErrorActionPreference = 'Stop'",
        "[Console]::OutputEncoding = New-Object Text.UTF8Encoding($false)",
        f"$setup = {_ps_quote(setup)}",
        f"$stage = {_ps_quote(stage)}",
        "$result = @{ code = -1; restart = $false; device = $false; restored = 0; problem = 0; "
        "cancelled = $false; error = ''; instance = ''; version = '' }",
        "try {",
        f"  if ((Get-FileHash -LiteralPath $setup -Algorithm SHA256).Hash -ne '{WINDOWS_SETUP_SHA256}') {{ throw '安装程序 SHA-256 校验失败' }}",
        "  $signature = Get-AuthenticodeSignature -LiteralPath $setup",
        f"  if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Thumbprint -ne '{WINDOWS_SIGNER_THUMBPRINT}') {{ throw '安装程序数字签名校验失败' }}",
        "  Add-Type -TypeDefinition @'",
        AUDIO_DEFAULTS_CSHARP,
        "'@",
        "  $before = [MouseShareAudioDefaults]::Snapshot()",
        "  try {",
        "    $process = Start-Process -FilePath $setup -WorkingDirectory $stage -Verb RunAs -ArgumentList @('-i','-h') -WindowStyle Hidden -PassThru -Wait",
        "    $result.code = $process.ExitCode",
        "  } finally {",
        "    try { $result.restored = [MouseShareAudioDefaults]::Restore($before) } catch { }",
        "  }",
        "  if ($result.code -notin @(0, 3010)) { throw ('安装程序退出码 ' + $result.code) }",
        "  $deadline = (Get-Date).AddSeconds(15)",
        "  $device = $null",
        "  do {",
        f"    $device = Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue | Where-Object {{ $_.InstanceId -like '{WINDOWS_DEVICE_FILTER}' }} | Select-Object -First 1",
        "    if ($device) { break }",
        "    Start-Sleep -Milliseconds 500",
        "  } while ((Get-Date) -lt $deadline)",
        "  if ($device) {",
        "    $result.device = $true",
        "    $result.instance = [string]$device.InstanceId",
        "    try { $result.version = [string](Get-PnpDeviceProperty -InstanceId $device.InstanceId -KeyName 'DEVPKEY_Device_DriverVersion' -ErrorAction Stop).Data } catch { }",
        "    if ($device.Status -ne 'OK') {",
        "      try { $result.problem = [int](Get-PnpDeviceProperty -InstanceId $device.InstanceId -KeyName 'DEVPKEY_Device_ProblemCode' -ErrorAction Stop).Data } catch { }",
        "      if ($result.problem -eq 0 -or $result.problem -in @(10, 14)) { $result.restart = $true }",
        "    }",
        "  } else {",
        "    $result.restart = $true",
        "  }",
        "} catch {",
        "  $result.error = $_.Exception.Message",
        "  if ($result.error -match 'canceled|cancelled|取消') { $result.cancelled = $true; $result.error = '已取消管理员授权' }",
        "  $result | ConvertTo-Json -Compress",
        "  exit 1",
        "}",
        "$result | ConvertTo-Json -Compress",
        "exit 0",
        "",
    ]
    return '\n'.join(lines)


def windows_uninstall_script(setup, stage):
    """Verify and run the vendor uninstaller elevated; report reboot need."""
    lines = [
        "$ErrorActionPreference = 'Stop'",
        "[Console]::OutputEncoding = New-Object Text.UTF8Encoding($false)",
        f"$setup = {_ps_quote(setup)}",
        f"$stage = {_ps_quote(stage)}",
        "$result = @{ code = -1; present = $false; restart = $false; cancelled = $false; error = '' }",
        "try {",
        f"  if ((Get-FileHash -LiteralPath $setup -Algorithm SHA256).Hash -ne '{WINDOWS_SETUP_SHA256}') {{ throw '安装程序 SHA-256 校验失败' }}",
        "  $signature = Get-AuthenticodeSignature -LiteralPath $setup",
        f"  if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Thumbprint -ne '{WINDOWS_SIGNER_THUMBPRINT}') {{ throw '安装程序数字签名校验失败' }}",
        "  $process = Start-Process -FilePath $setup -WorkingDirectory $stage -Verb RunAs -ArgumentList @('-u','-h') -WindowStyle Hidden -PassThru -Wait",
        "  $result.code = $process.ExitCode",
        "  if ($result.code -notin @(0, 1, 3010)) { throw ('卸载程序退出码 ' + $result.code) }",
        "  $deadline = (Get-Date).AddSeconds(15)",
        "  $device = $null",
        "  do {",
        f"    $device = Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue | Where-Object {{ $_.InstanceId -like '{WINDOWS_DEVICE_FILTER}' }} | Select-Object -First 1",
        "    if (-not $device) { break }",
        "    Start-Sleep -Milliseconds 500",
        "  } while ((Get-Date) -lt $deadline)",
        "  if ($device) { $result.present = $true }",
        "  $result.restart = [bool]($result.present -or $result.code -eq 1)",
        "} catch {",
        "  $result.error = $_.Exception.Message",
        "  if ($result.error -match 'canceled|cancelled|取消') { $result.cancelled = $true; $result.error = '已取消管理员授权' }",
        "  $result | ConvertTo-Json -Compress",
        "  exit 1",
        "}",
        "$result | ConvertTo-Json -Compress",
        "exit 0",
        "",
    ]
    return '\n'.join(lines)


def _failure_detail(result, data):
    if data:
        if data.get('cancelled'):
            return tr('已取消管理员授权')
        if data.get('error'):
            return str(data['error'])[:160]
    lines = (getattr(result, 'stderr', '') or '').strip().splitlines()
    if lines:
        text = lines[-1][:160]
        if 'cancel' in text.lower():
            return tr('已取消管理员授权')
        return text
    return ''


def windows_driver_state(directory=None, runner=None):
    """Query VB-CABLE presence, health and whether MouseShare owns it."""
    result = run_installer(windows_powershell_argv(windows_query_script()),
                           timeout=60, runner=runner)
    data = _parse_json_output(getattr(result, 'stdout', ''))
    if getattr(result, 'returncode', 1) != 0 or data is None:
        detail = (getattr(result, 'stderr', '') or '').strip().splitlines()
        raise DriverInstallError(
            tr('无法查询虚拟声卡状态：{p0}', p0=(detail[-1] if detail else 'PowerShell 无返回')[:160]))
    present = bool(data.get('present'))
    instance = str(data.get('instance') or '')
    version = str(data.get('version') or '')
    receipt = read_receipt(directory)
    managed = False
    if present and receipt and receipt.get('owned'):
        receipt_instance = str(receipt.get('device') or '')
        receipt_version = str(receipt.get('version') or '')
        managed = (not receipt_instance or receipt_instance == instance
                   or (not receipt_version or receipt_version == version))
    return dict(present=present, instance=instance, version=version,
                inf=str(data.get('inf') or ''), problem=int(data.get('problem') or 0),
                restart_required=bool(data.get('restart')), managed=managed, receipt=receipt)


def _install_windows(package, archive, runner, receipt_dir):
    state = windows_driver_state(receipt_dir, runner=runner)
    if state['present']:
        return DriverInstallResult(
            name=package.name, meeting_device=package.meeting_device,
            restart_required=state['restart_required'], restored_defaults=0,
            already_installed=True, owned=state['managed'])
    extract_dir = Path(tempfile.mkdtemp(prefix='vbcable-', dir=str(archive.parent)))
    try:
        setup = extract_windows_setup(archive, extract_dir)
        verify_windows_setup(setup)
        script = windows_install_script(setup, extract_dir)
        result = run_installer(windows_powershell_argv(script), runner=runner)
    finally:
        shutil.rmtree(extract_dir, ignore_errors=True)
    data = _parse_json_output(getattr(result, 'stdout', '')) or {}
    if result.returncode != 0 or data.get('error'):
        detail = _failure_detail(result, data)
        raise DriverInstallError(
            tr('{p0} 安装未完成（退出码 {p1}）：{p2}。如刚取消了管理员授权，请重试并在系统弹窗中允许。',
               p0=package.name, p1=getattr(result, 'returncode', 1), p2=detail))
    exit_code = int(data.get('code', -1))
    if exit_code not in (0, 3010):
        raise DriverInstallError(
            tr('{p0} 安装未完成（退出码 {p1}）。如刚取消了管理员授权，请重试并在系统弹窗中允许。',
               p0=package.name, p1=exit_code))
    write_receipt(receipt_dir, owned=True, archive=package.sha256,
                  setup=WINDOWS_SETUP_SHA256, device=str(data.get('instance') or ''),
                  version=str(data.get('version') or ''))
    return DriverInstallResult(
        name=package.name, meeting_device=package.meeting_device,
        restart_required=bool(data.get('restart')),
        restored_defaults=int(data.get('restored') or 0),
        already_installed=False, owned=True)


def _install_macos(package, archive, runner):
    argv = macos_admin_command(macos_install_script(archive))
    result = run_installer(argv, runner=runner)
    if result.returncode != 0:
        detail = _failure_detail(result, None)
        raise DriverInstallError(
            tr('{p0} 安装未完成（退出码 {p1}）{p2}。如刚取消了管理员授权，请重试并在系统弹窗中允许。',
               p0=package.name, p1=result.returncode,
               p2=f'：{detail}' if detail else ''))
    return DriverInstallResult(name=package.name, meeting_device=package.meeting_device)


def install_virtual_mic(directory=None, platform=None, progress=None, opener=None,
                        runner=None, receipt_dir=None):
    """Ensure the virtual microphone exists; return what happened."""
    platform = platform or sys.platform
    package = package_for(platform)
    if package is None:
        raise DriverInstallError(tr('当前系统暂不支持一键安装虚拟声卡，请参考界面说明手动配置。'))
    archive = fetch_package(package, directory, progress=progress, opener=opener)
    if platform.startswith('win'):
        return _install_windows(package, archive, runner, receipt_dir)
    return _install_macos(package, archive, runner)


def uninstall_virtual_mic(directory=None, platform=None, runner=None, receipt_dir=None,
                          progress=None, opener=None):
    """Remove only a VB-CABLE that MouseShare itself installed."""
    platform = platform or sys.platform
    if not platform.startswith('win'):
        raise DriverInstallError(tr('当前系统不支持在 MouseShare 内卸载虚拟声卡，请按系统常规方式卸载。'))
    package = WINDOWS_PACKAGE
    state = windows_driver_state(receipt_dir, runner=runner)
    if not state['present']:
        clear_receipt(receipt_dir)
        return DriverUninstallResult(removed=False, restart_required=False)
    if not state['managed']:
        raise DriverInstallError(
            tr('系统里的 VB-CABLE 不是由 MouseShare 安装的，不会自动卸载；请在系统「设置 → 应用」或设备管理器中手动移除。'))
    archive = fetch_package(package, directory, progress=progress, opener=opener)
    extract_dir = Path(tempfile.mkdtemp(prefix='vbcable-', dir=str(archive.parent)))
    try:
        setup = extract_windows_setup(archive, extract_dir)
        verify_windows_setup(setup)
        script = windows_uninstall_script(setup, extract_dir)
        result = run_installer(windows_powershell_argv(script), runner=runner)
    finally:
        shutil.rmtree(extract_dir, ignore_errors=True)
    data = _parse_json_output(getattr(result, 'stdout', '')) or {}
    if result.returncode != 0 or data.get('error'):
        detail = _failure_detail(result, data)
        raise DriverInstallError(
            tr('{p0} 卸载未完成（退出码 {p1}）：{p2}。如刚取消了管理员授权，请重试并在系统弹窗中允许。',
               p0=package.name, p1=getattr(result, 'returncode', 1), p2=detail))
    exit_code = int(data.get('code', -1))
    if exit_code not in (0, 1, 3010):
        raise DriverInstallError(
            tr('{p0} 卸载未完成（退出码 {p1}）。', p0=package.name, p1=exit_code))
    clear_receipt(receipt_dir)
    return DriverUninstallResult(
        removed=True, restart_required=bool(data.get('restart') or exit_code == 1))
