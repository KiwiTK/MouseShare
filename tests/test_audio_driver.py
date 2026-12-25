"""One-click virtual audio cable setup: manifests, checksums, installers."""
import dataclasses
import hashlib
import io
import json
import re
import zipfile
from types import SimpleNamespace

import pytest

import mouseshare.audio_driver as audio_driver
from mouseshare.audio_driver import DriverInstallError


class FakeResponse:
    def __init__(self, body, headers):
        self._body = io.BytesIO(body)
        self.headers = headers

    def read(self, size=-1):
        return self._body.read(size)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeOpener:
    def __init__(self, body, headers=None, error=None):
        self.body, self.headers, self.error = body, headers or {}, error
        self.requests = []

    def urlopen(self, request, timeout=None):
        self.requests.append((request, timeout))
        if self.error is not None:
            raise self.error
        return FakeResponse(self.body, self.headers)


def zip_bytes(files):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as bundle:
        for name, data in files.items():
            bundle.writestr(name, data)
    return buffer.getvalue()


def cached_package(monkeypatch, tmp_path, package, payload):
    """Pin the manifest to `payload` and pre-seed it as a cached download."""
    pinned = dataclasses.replace(
        package, sha256=hashlib.sha256(payload).hexdigest(), size=len(payload))
    monkeypatch.setattr(audio_driver, package_attr(package), pinned)
    (tmp_path / pinned.filename).write_bytes(payload)
    return pinned


def package_attr(package):
    return 'WINDOWS_PACKAGE' if package is audio_driver.WINDOWS_PACKAGE else 'MACOS_PACKAGE'


def win_payload():
    return zip_bytes({'VBCABLE_Setup_x64.exe': b'MZ-exe', 'vbMmeCable64_win10.inf': b'inf'})


def win_setup_bytes():
    return b'MZ-exe'


def pin_fake_setup(monkeypatch):
    monkeypatch.setattr(audio_driver, 'WINDOWS_SETUP_SHA256',
                        hashlib.sha256(win_setup_bytes()).hexdigest())


def ps(returncode=0, payload=None, stderr=''):
    stdout = json.dumps(payload, separators=(',', ':')) if payload is not None else ''
    return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


def query_json(present=False, instance='', version='', problem=0, restart=False):
    return dict(present=present, instance=instance, version=version, inf='oem42.inf',
                problem=problem, restart=restart)


def install_json(code=0, restart=False, device=True, restored=0, instance='VBAUDIOVACWDM\\DEV',
                 version='2.0', problem=0, cancelled=False, error=''):
    return dict(code=code, restart=restart, device=device, restored=restored, problem=problem,
                cancelled=cancelled, error=error, instance=instance, version=version)


def uninstall_json(code=0, present=False, restart=False, cancelled=False, error=''):
    return dict(code=code, present=present, restart=restart, cancelled=cancelled, error=error)


def script_kind(argv):
    script = argv[-1]
    if 'Start-Process' in script:
        return 'install' if "'-i','-h'" in script else 'uninstall'
    if 'Get-PnpDevice' in script:
        return 'query'
    return 'other'


def make_runner(responses, calls=None):
    """Return a runner returning queued responses keyed by script kind."""
    queue = {kind: list(items) for kind, items in responses.items()}

    def runner(argv):
        kind = script_kind(argv)
        if calls is not None:
            calls.append((kind, argv))
        items = queue.get(kind) or []
        if not items:
            raise AssertionError(f'unexpected runner call: {kind}')
        return items.pop(0)

    return runner


def test_manifest_pins_official_https_packages_and_device_names():
    assert audio_driver.package_for('win32') is audio_driver.WINDOWS_PACKAGE
    assert audio_driver.package_for('darwin') is audio_driver.MACOS_PACKAGE
    assert audio_driver.package_for('linux') is None
    for package in (audio_driver.WINDOWS_PACKAGE, audio_driver.MACOS_PACKAGE):
        assert package.url.startswith('https://')
        assert re.fullmatch(r'[0-9a-f]{64}', package.sha256)
        assert package.filename and package.name and package.meeting_device
    assert 'vb-audio.com' in audio_driver.WINDOWS_PACKAGE.url
    assert 'CABLE Output' in audio_driver.WINDOWS_PACKAGE.meeting_device
    assert 'BlackHole 2ch' == audio_driver.MACOS_PACKAGE.meeting_device
    assert re.fullmatch(r'[0-9a-f]{64}', audio_driver.WINDOWS_SETUP_SHA256)
    assert re.fullmatch(r'[0-9A-F]{40}', audio_driver.WINDOWS_SIGNER_THUMBPRINT)


def test_guide_explains_both_windows_and_macos_and_button_is_per_os():
    guide = audio_driver.guide_text()
    assert 'VB-CABLE' in guide and 'BlackHole 2ch' in guide
    assert 'CABLE Output' in guide
    assert 'VB-CABLE' in audio_driver.button_text('win32')
    assert 'BlackHole 2ch' in audio_driver.button_text('darwin')
    assert '暂不支持' in audio_driver.button_text('linux')
    assert audio_driver.WINDOWS_PACKAGE.url in audio_driver.fallback_text('win32')
    assert 'brew install blackhole-2ch' in audio_driver.fallback_text('darwin')
    assert audio_driver.fallback_text('linux') == ''
    assert audio_driver.uninstall_supported('win32')
    assert not audio_driver.uninstall_supported('darwin')


def test_fetch_package_downloads_verifies_and_reuses_cache(tmp_path):
    payload = b'P' * 5000
    package = dataclasses.replace(
        audio_driver.WINDOWS_PACKAGE, filename='fake.zip',
        sha256=hashlib.sha256(payload).hexdigest(), size=len(payload))
    opener = FakeOpener(payload, {'Content-Length': str(len(payload))})
    progress = []
    path = audio_driver.fetch_package(package, tmp_path, progress=lambda d, t: progress.append((d, t)),
                                      opener=opener)
    assert path == tmp_path / 'fake.zip' and path.read_bytes() == payload
    assert progress[-1] == (len(payload), len(payload))
    assert not list(tmp_path.glob('*.part'))
    assert opener.requests and opener.requests[0][0].full_url == package.url

    second = audio_driver.fetch_package(package, tmp_path, progress=lambda d, t: progress.append((d, t)),
                                        opener=FakeOpener(b'', error=AssertionError('cache miss')))
    assert second == path and progress[-1] == (1, 1)


def test_fetch_package_rejects_checksum_mismatch_and_removes_partial(tmp_path):
    payload = b'tampered'
    package = dataclasses.replace(
        audio_driver.WINDOWS_PACKAGE, filename='bad.zip', sha256='0' * 64, size=len(payload))
    with pytest.raises(DriverInstallError, match='SHA-256 校验失败'):
        audio_driver.fetch_package(package, tmp_path, opener=FakeOpener(payload))
    assert list(tmp_path.iterdir()) == []


def test_fetch_package_reports_network_failure_without_leftovers(tmp_path):
    package = dataclasses.replace(audio_driver.WINDOWS_PACKAGE, filename='net.zip')
    with pytest.raises(DriverInstallError, match='下载 VB-CABLE 失败'):
        audio_driver.fetch_package(package, tmp_path,
                                   opener=FakeOpener(b'', error=OSError('offline')))
    assert list(tmp_path.iterdir()) == []


def test_extract_windows_setup_returns_x64_setup_from_flat_archive(tmp_path):
    archive = tmp_path / 'pack.zip'
    archive.write_bytes(zip_bytes({
        'vbMmeCable64_win10.inf': b'inf',
        'VBCABLE_Setup_x64.exe': b'MZ-exe',
        'VBCABLE_Setup.exe': b'MZ-32',
    }))
    out = tmp_path / 'out'
    setup = audio_driver.extract_windows_setup(archive, out)
    assert setup == out / 'VBCABLE_Setup_x64.exe'
    assert setup.read_bytes() == b'MZ-exe'


@pytest.mark.parametrize('files, message', [
    ({'../evil.txt': b'x', 'VBCABLE_Setup_x64.exe': b'MZ'}, '路径越界'),
    ({'nested/VBCABLE_Setup_x64.exe': b'MZ'}, '路径越界'),
    ({'readme.txt': b'no setup here'}, '未找到'),
])
def test_extract_windows_setup_rejects_unsafe_or_incomplete_archives(tmp_path, files, message):
    archive = tmp_path / 'pack.zip'
    archive.write_bytes(zip_bytes(files))
    out = tmp_path / 'out'
    with pytest.raises(DriverInstallError, match=message):
        audio_driver.extract_windows_setup(archive, out)
    assert not (tmp_path / 'evil.txt').exists()


def test_extract_windows_setup_rejects_corrupt_zip(tmp_path):
    archive = tmp_path / 'pack.zip'
    archive.write_bytes(b'not a zip')
    with pytest.raises(DriverInstallError, match='损坏'):
        audio_driver.extract_windows_setup(archive, tmp_path / 'out')


def test_verify_windows_setup_pins_extracted_exe_hash(tmp_path, monkeypatch):
    setup = tmp_path / 'VBCABLE_Setup_x64.exe'
    setup.write_bytes(b'MZ-exe')
    pin_fake_setup(monkeypatch)
    assert audio_driver.verify_windows_setup(setup) == setup
    setup.write_bytes(b'tampered')
    with pytest.raises(DriverInstallError, match='SHA-256 校验失败'):
        audio_driver.verify_windows_setup(setup)


def test_windows_install_script_hardening_markers():
    setup = "C:\\Temp\\O'Brien\\VBCABLE_Setup_x64.exe"
    script = audio_driver.windows_install_script(setup, "C:\\Temp\\stage")
    assert "-Verb RunAs" in script and "'-i','-h'" in script
    assert "O''Brien" in script and 'Start-Process' in script
    assert "Get-FileHash -LiteralPath $setup -Algorithm SHA256" in script
    assert audio_driver.WINDOWS_SETUP_SHA256 in script
    assert 'Get-AuthenticodeSignature' in script and audio_driver.WINDOWS_SIGNER_THUMBPRINT in script
    assert 'MouseShareAudioDefaults' in script and 'Snapshot()' in script and 'Restore($before)' in script
    assert 'DEVPKEY_Device_ProblemCode' in script and 'VBAUDIOVACWDM*' in script
    assert "-notin @(0, 3010)" in script
    assert 'ConvertTo-Json -Compress' in script
    assert script.index('Get-FileHash') < script.index('Start-Process')
    assert script.index('Snapshot()') < script.index('Start-Process') < script.index('Restore($before)')


def test_windows_uninstall_script_hardening_markers():
    script = audio_driver.windows_uninstall_script("C:\\Temp\\VBCABLE_Setup_x64.exe", 'C:\\Temp\\st')
    assert "-Verb RunAs" in script and "'-u','-h'" in script
    assert audio_driver.WINDOWS_SETUP_SHA256 in script
    assert audio_driver.WINDOWS_SIGNER_THUMBPRINT in script
    assert "-notin @(0, 1, 3010)" in script
    assert 'present' in script and 'restart' in script
    assert script.index('Get-FileHash') < script.index('Start-Process')


def test_windows_query_script_is_read_only_and_reports_devnode_state():
    script = audio_driver.windows_query_script()
    assert 'Get-PnpDevice' in script and 'VBAUDIOVACWDM*' in script
    assert 'DEVPKEY_Device_ProblemCode' in script and 'DEVPKEY_Device_DriverVersion' in script
    assert 'Start-Process' not in script
    assert 'ConvertTo-Json -Compress' in script


def test_audio_defaults_helper_uses_windows_policy_config_interfaces():
    source = audio_driver.AUDIO_DEFAULTS_CSHARP
    assert 'IMMDeviceEnumerator' in source and 'IPolicyConfig' in source
    assert 'SetDefaultEndpoint' in source and 'GetDefaultAudioEndpoint' in source
    assert 'public static string[] Snapshot()' in source
    assert 'public static int Restore(string[] snapshot)' in source
    assert "Guid(\"f8679f50-850a-41cf-9c72-430f290290c8\")" in source


def test_macos_install_command_quotes_pkg_and_reloads_coreaudio():
    shell = audio_driver.macos_install_script('/tmp/My Drivers/BlackHole2ch.pkg')
    assert "/usr/sbin/installer -pkg '/tmp/My Drivers/BlackHole2ch.pkg' -target /" in shell
    assert '/usr/bin/killall -9 coreaudiod' in shell
    assert 'exit $status' in shell and '|| true' in shell
    argv = audio_driver.macos_admin_command(shell)
    assert argv[:2] == ['/usr/bin/osascript', '-e']
    assert argv[2].startswith('do shell script "')
    assert argv[2].endswith('with administrator privileges')
    assert "BlackHole2ch.pkg" in argv[2]


def test_install_virtual_mic_windows_verifies_installs_records_receipt_and_cleans(tmp_path, monkeypatch):
    pin_fake_setup(monkeypatch)
    package = cached_package(monkeypatch, tmp_path, audio_driver.WINDOWS_PACKAGE, win_payload())
    calls = []
    receipt_dir = tmp_path / 'receipts'
    runner = make_runner({
        'query': [ps(payload=query_json(present=False))],
        'install': [ps(payload=install_json(restored=2))],
    }, calls)
    result = audio_driver.install_virtual_mic(
        directory=tmp_path, platform='win32', runner=runner, receipt_dir=receipt_dir)
    assert result.name == 'VB-CABLE' and result.meeting_device == package.meeting_device
    assert result.owned and not result.already_installed and not result.restart_required
    assert result.restored_defaults == 2
    assert [kind for kind, _ in calls] == ['query', 'install']
    script = calls[1][1][-1]
    assert audio_driver.WINDOWS_SETUP_SHA256 in script and '-Verb RunAs' in script
    receipt = audio_driver.read_receipt(receipt_dir)
    assert receipt['owned'] is True and receipt['device'] == 'VBAUDIOVACWDM\\DEV'
    assert receipt['version'] == '2.0' and receipt['archive'] == package.sha256
    assert audio_driver.has_receipt(receipt_dir)
    assert not list(tmp_path.glob('vbcable-*'))


def test_install_virtual_mic_windows_reports_restart_when_devnode_not_ready(tmp_path, monkeypatch):
    pin_fake_setup(monkeypatch)
    cached_package(monkeypatch, tmp_path, audio_driver.WINDOWS_PACKAGE, win_payload())
    runner = make_runner({
        'query': [ps(payload=query_json(present=False))],
        'install': [ps(payload=install_json(restart=True, device=False, instance='', version=''))],
    })
    result = audio_driver.install_virtual_mic(
        directory=tmp_path, platform='win32', runner=runner, receipt_dir=tmp_path / 'r')
    assert result.restart_required
    assert result.owned and not result.already_installed
    # Receipt is written even before reboot so the driver is still recognised as ours.
    assert audio_driver.read_receipt(tmp_path / 'r')['owned'] is True


def test_install_virtual_mic_windows_uses_but_never_takes_over_unmanaged_driver(tmp_path, monkeypatch):
    pin_fake_setup(monkeypatch)
    cached_package(monkeypatch, tmp_path, audio_driver.WINDOWS_PACKAGE, win_payload())
    calls = []
    runner = make_runner({
        'query': [ps(payload=query_json(present=True, instance='VBAUDIOVACWDM\\OTHER',
                                        version='9.9'))],
    }, calls)
    result = audio_driver.install_virtual_mic(
        directory=tmp_path, platform='win32', runner=runner, receipt_dir=tmp_path / 'receipts')
    assert result.already_installed and not result.owned
    assert [kind for kind, _ in calls] == ['query']
    assert audio_driver.read_receipt(tmp_path / 'receipts') is None


def test_install_virtual_mic_windows_recognises_own_existing_driver(tmp_path, monkeypatch):
    pin_fake_setup(monkeypatch)
    cached_package(monkeypatch, tmp_path, audio_driver.WINDOWS_PACKAGE, win_payload())
    receipt_dir = tmp_path / 'receipts'
    audio_driver.write_receipt(receipt_dir, owned=True, device='VBAUDIOVACWDM\\DEV', version='2.0')
    runner = make_runner({
        'query': [ps(payload=query_json(present=True, instance='VBAUDIOVACWDM\\DEV',
                                        version='2.0'))],
    })
    result = audio_driver.install_virtual_mic(
        directory=tmp_path, platform='win32', runner=runner, receipt_dir=receipt_dir)
    assert result.already_installed and result.owned


def test_install_virtual_mic_windows_rejects_bad_setup_hash_before_elevation(tmp_path, monkeypatch):
    pin_fake_setup(monkeypatch)
    payload = zip_bytes({'VBCABLE_Setup_x64.exe': b'tampered-exe'})
    cached_package(monkeypatch, tmp_path, audio_driver.WINDOWS_PACKAGE, payload)
    calls = []
    runner = make_runner({'query': [ps(payload=query_json(present=False))]}, calls)
    with pytest.raises(DriverInstallError, match='SHA-256 校验失败'):
        audio_driver.install_virtual_mic(
            directory=tmp_path, platform='win32', runner=runner, receipt_dir=tmp_path / 'r')
    assert [kind for kind, _ in calls] == ['query']
    assert not list(tmp_path.glob('vbcable-*'))


def test_install_virtual_mic_windows_reports_cancelled_admin_prompt(tmp_path, monkeypatch):
    pin_fake_setup(monkeypatch)
    cached_package(monkeypatch, tmp_path, audio_driver.WINDOWS_PACKAGE, win_payload())
    runner = make_runner({
        'query': [ps(payload=query_json(present=False))],
        'install': [ps(returncode=1, payload=install_json(
            code=-1, device=False, cancelled=True, error='已取消管理员授权'))],
    })
    with pytest.raises(DriverInstallError, match=r'退出码 1.*取消'):
        audio_driver.install_virtual_mic(
            directory=tmp_path, platform='win32', runner=runner, receipt_dir=tmp_path / 'r')
    assert not audio_driver.has_receipt(tmp_path / 'r')
    assert not list(tmp_path.glob('vbcable-*'))


def test_install_virtual_mic_windows_reports_script_failure(tmp_path, monkeypatch):
    pin_fake_setup(monkeypatch)
    cached_package(monkeypatch, tmp_path, audio_driver.WINDOWS_PACKAGE, win_payload())
    runner = make_runner({
        'query': [ps(payload=query_json(present=False))],
        'install': [ps(payload=install_json(code=5, error='安装程序退出码 5'))],
    })
    with pytest.raises(DriverInstallError, match='安装程序退出码 5'):
        audio_driver.install_virtual_mic(
            directory=tmp_path, platform='win32', runner=runner, receipt_dir=tmp_path / 'r')
    assert not audio_driver.has_receipt(tmp_path / 'r')


def test_windows_driver_state_parses_query_and_matches_receipt(tmp_path):
    receipt_dir = tmp_path / 'receipts'
    runner = make_runner({'query': [ps(payload=query_json(
        present=True, instance='VBAUDIOVACWDM\\DEV', version='2.0', problem=14, restart=True))]})
    state = audio_driver.windows_driver_state(receipt_dir, runner=runner)
    assert state['present'] and state['problem'] == 14 and state['restart_required']
    assert not state['managed']
    audio_driver.write_receipt(receipt_dir, owned=True, device='VBAUDIOVACWDM\\DEV', version='1.0')
    runner = make_runner({'query': [ps(payload=query_json(
        present=True, instance='VBAUDIOVACWDM\\DEV', version='2.0'))]})
    assert audio_driver.windows_driver_state(receipt_dir, runner=runner)['managed']
    audio_driver.write_receipt(receipt_dir, owned=True)
    runner = make_runner({'query': [ps(payload=query_json(
        present=True, instance='VBAUDIOVACWDM\\DEV', version='2.0'))]})
    assert audio_driver.windows_driver_state(receipt_dir, runner=runner)['managed']


def test_windows_driver_state_query_failure_is_reported(tmp_path):
    runner = lambda argv: SimpleNamespace(returncode=1, stdout='', stderr='PowerShell failed\n')  # noqa: E731
    with pytest.raises(DriverInstallError, match='无法查询虚拟声卡状态'):
        audio_driver.windows_driver_state(tmp_path, runner=runner)


def test_uninstall_virtual_mic_removes_only_owned_driver(tmp_path, monkeypatch):
    pin_fake_setup(monkeypatch)
    cached_package(monkeypatch, tmp_path, audio_driver.WINDOWS_PACKAGE, win_payload())
    receipt_dir = tmp_path / 'receipts'
    audio_driver.write_receipt(receipt_dir, owned=True, device='VBAUDIOVACWDM\\DEV', version='2.0')
    calls = []
    runner = make_runner({
        'query': [ps(payload=query_json(present=True, instance='VBAUDIOVACWDM\\DEV', version='2.0'))],
        'uninstall': [ps(payload=uninstall_json(code=0, present=False, restart=False))],
    }, calls)
    result = audio_driver.uninstall_virtual_mic(
        directory=tmp_path, platform='win32', runner=runner, receipt_dir=receipt_dir)
    assert result.removed and not result.restart_required
    assert [kind for kind, _ in calls] == ['query', 'uninstall']
    assert "'-u','-h'" in calls[1][1][-1]
    assert not audio_driver.has_receipt(receipt_dir)
    assert not list(tmp_path.glob('vbcable-*'))


def test_uninstall_virtual_mic_refuses_unmanaged_driver(tmp_path):
    receipt_dir = tmp_path / 'receipts'
    calls = []
    runner = make_runner({
        'query': [ps(payload=query_json(present=True, instance='VBAUDIOVACWDM\\OTHER',
                                        version='9.9'))],
    }, calls)
    with pytest.raises(DriverInstallError, match='不是由 MouseShare 安装'):
        audio_driver.uninstall_virtual_mic(
            directory=tmp_path, platform='win32', runner=runner, receipt_dir=receipt_dir)
    assert [kind for kind, _ in calls] == ['query']


def test_uninstall_virtual_mic_clears_stale_receipt_when_absent(tmp_path):
    receipt_dir = tmp_path / 'receipts'
    audio_driver.write_receipt(receipt_dir, owned=True, device='X', version='1')
    runner = make_runner({'query': [ps(payload=query_json(present=False))]})
    result = audio_driver.uninstall_virtual_mic(
        directory=tmp_path, platform='win32', runner=runner, receipt_dir=receipt_dir)
    assert result.removed is False and not audio_driver.has_receipt(receipt_dir)


def test_install_virtual_mic_macos_runs_osascript_installer(tmp_path, monkeypatch):
    payload = b'fake pkg payload'
    package = cached_package(monkeypatch, tmp_path, audio_driver.MACOS_PACKAGE, payload)
    calls = []
    result = audio_driver.install_virtual_mic(
        directory=tmp_path, platform='darwin',
        opener=FakeOpener(b'', error=AssertionError('should use cache')),
        runner=lambda argv: calls.append(argv) or SimpleNamespace(returncode=0, stdout='', stderr=''))
    assert result.name == package.name and result.meeting_device == package.meeting_device
    assert result.owned and not result.already_installed and not result.restart_required
    assert len(calls) == 1
    argv = calls[0]
    assert argv[:2] == ['/usr/bin/osascript', '-e']
    assert 'with administrator privileges' in argv[2]
    assert package.filename in argv[2] and '/usr/sbin/installer -pkg' in argv[2]


def test_install_virtual_mic_macos_reports_failure(tmp_path, monkeypatch):
    payload = b'fake pkg payload'
    cached_package(monkeypatch, tmp_path, audio_driver.MACOS_PACKAGE, payload)
    with pytest.raises(DriverInstallError, match='退出码 1.*取消'):
        audio_driver.install_virtual_mic(
            directory=tmp_path, platform='darwin', opener=FakeOpener(b''),
            runner=lambda argv: SimpleNamespace(returncode=1, stdout='',
                                                stderr='The operation was canceled by the user\n'))


def test_install_virtual_mic_rejects_unsupported_platform(tmp_path):
    with pytest.raises(DriverInstallError, match='暂不支持'):
        audio_driver.install_virtual_mic(directory=tmp_path, platform='linux')
