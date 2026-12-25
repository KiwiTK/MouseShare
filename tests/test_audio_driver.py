"""One-click virtual audio cable setup: manifests, checksums, installers."""
import dataclasses
import hashlib
import io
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


def test_windows_elevation_command_runs_official_silent_setup():
    argv = audio_driver.windows_elevation_command("C:\\Temp\\O'Brien\\VBCABLE_Setup_x64.exe")
    assert argv[:2] == ['powershell', '-NoProfile']
    script = argv[-1]
    assert '-Verb RunAs' in script and "'-i','-h'" in script
    assert "O''Brien" in script and 'Start-Process' in script
    assert "exit $p.ExitCode" in script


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


def test_install_virtual_mic_windows_uses_cached_zip_and_cleans_extract_dir(tmp_path, monkeypatch):
    payload = zip_bytes({'VBCABLE_Setup_x64.exe': b'MZ-exe', 'vbMmeCable64_win10.inf': b'inf'})
    package = cached_package(monkeypatch, tmp_path, audio_driver.WINDOWS_PACKAGE, payload)
    calls = []
    result = audio_driver.install_virtual_mic(
        directory=tmp_path, platform='win32',
        opener=FakeOpener(b'', error=AssertionError('should use cache')),
        runner=lambda argv: calls.append(argv) or SimpleNamespace(returncode=0, stdout='', stderr=''))
    assert result is package
    assert len(calls) == 1
    script = calls[0][-1]
    assert '-Verb RunAs' in script and 'VBCABLE_Setup_x64.exe' in script
    assert not list(tmp_path.glob('vbcable-*'))


def test_install_virtual_mic_macos_runs_osascript_installer(tmp_path, monkeypatch):
    payload = b'fake pkg payload'
    package = cached_package(monkeypatch, tmp_path, audio_driver.MACOS_PACKAGE, payload)
    calls = []
    result = audio_driver.install_virtual_mic(
        directory=tmp_path, platform='darwin',
        opener=FakeOpener(b'', error=AssertionError('should use cache')),
        runner=lambda argv: calls.append(argv) or SimpleNamespace(returncode=0, stdout='', stderr=''))
    assert result is package
    assert len(calls) == 1
    argv = calls[0]
    assert argv[:2] == ['/usr/bin/osascript', '-e']
    assert 'with administrator privileges' in argv[2]
    assert package.filename in argv[2] and '/usr/sbin/installer -pkg' in argv[2]


def test_install_virtual_mic_reports_cancelled_admin_prompt(tmp_path, monkeypatch):
    payload = zip_bytes({'VBCABLE_Setup_x64.exe': b'MZ-exe'})
    cached_package(monkeypatch, tmp_path, audio_driver.WINDOWS_PACKAGE, payload)
    with pytest.raises(DriverInstallError, match=r'退出码 1.*取消'):
        audio_driver.install_virtual_mic(
            directory=tmp_path, platform='win32', opener=FakeOpener(b''),
            runner=lambda argv: SimpleNamespace(returncode=1, stdout='',
                                                stderr='The operation was canceled by the user\n'))
    assert not list(tmp_path.glob('vbcable-*'))


def test_install_virtual_mic_rejects_unsupported_platform(tmp_path):
    with pytest.raises(DriverInstallError, match='暂不支持'):
        audio_driver.install_virtual_mic(directory=tmp_path, platform='linux')
