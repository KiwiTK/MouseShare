"""Manual update: parsing, asset selection, verification and UI-free control."""
import os

import pytest

from mouseshare.manual_update import (
    UpdateController, asset_names, download, download_dir, is_newer,
    normalize_arch, parse_releases, parse_sums, pick_package, parse_version,
    sha256_file, system_name, verify,
)

RELEASES = [{
    'tag_name': 'v0.8.37', 'draft': False, 'prerelease': False, 'published_at': '2026-12-22T00:00:00Z',
    'assets': [
        {'name': f, 'browser_download_url': f'https://github.com/x/y/releases/download/v0.8.37/{f}', 'size': 1024}
        for f in asset_names('0.8.37', 'Windows', 'x64') + ('SHA256SUMS.txt',)
    ],
}]


@pytest.mark.parametrize('value, expected', [
    ('0.8.36', (0, 8, 36)), ('v0.8.37', (0, 8, 37)), (' 1.2.3 ', (1, 2, 3)),
    ('0.8', None), ('abc', None), ('0.8.36-rc1', None), (None, None),
])
def test_parse_version(value, expected):
    assert parse_version(value) == expected


def test_is_newer():
    assert is_newer('0.8.37', '0.8.36')
    assert is_newer('v1.0.0', '0.9.9')
    assert not is_newer('0.8.36', '0.8.36')
    assert not is_newer('0.8.35', '0.8.36')
    assert not is_newer('garbage', '0.8.36')


@pytest.mark.parametrize('raw, expected', [
    ('arm64', 'arm64'), ('aarch64', 'arm64'), ('x86_64', 'x64'), ('AMD64', 'x64'), ('mips', 'mips'),
])
def test_normalize_arch(raw, expected):
    assert normalize_arch(raw) == expected


@pytest.mark.parametrize('raw, expected', [
    ('win32', 'Windows'), ('darwin', 'macOS'), ('linux', 'Linux'),
])
def test_system_name(raw, expected):
    assert system_name(raw) == expected


def test_asset_names_by_platform():
    assert asset_names('0.8.37', 'Windows', 'x64')[0] == 'MouseShare-0.8.37-Windows-x64-Setup.exe'
    assert asset_names('0.8.37', 'Windows', 'arm64') == ()
    assert asset_names('0.8.37', 'macOS', 'x64') == ('MouseShare-0.8.37-macOS-x86_64.dmg',)
    assert asset_names('0.8.37', 'macOS', 'arm64') == ('MouseShare-0.8.37-macOS-arm64.dmg',)
    assert asset_names('0.8.37', 'Linux', 'x64')[0] == 'MouseShare-0.8.37-Linux-x64.deb'
    assert asset_names('0.8.37', 'Linux', 'riscv') == ()


def test_parse_releases_skips_unstable_and_bad_tags():
    payload = RELEASES + [
        {'tag_name': 'v0.9.0', 'draft': True, 'assets': []},
        {'tag_name': 'v0.9.1', 'prerelease': True, 'assets': []},
        {'tag_name': 'nightly', 'assets': []},
        {'tag_name': 'v0.8.38', 'assets': [
            {'name': 'good', 'browser_download_url': 'https://ok', 'size': 5},
            {'name': 'bad', 'browser_download_url': 'ftp://no', 'size': 5},
        ]},
    ]
    releases = parse_releases(payload)
    assert [item.version for item in releases] == ['0.8.37', '0.8.38']
    assert tuple(name for name, _, _ in releases[1].assets) == ('good',)


def test_pick_package_prefers_installer():
    release = parse_releases(RELEASES)[0]
    package = pick_package(release, 'Windows', 'x64')
    assert package.name == 'MouseShare-0.8.37-Windows-x64-Setup.exe'
    assert pick_package(release, 'macOS', 'arm64') is None


def test_pick_package_falls_back_to_portable():
    payload = [dict(RELEASES[0])]
    payload[0]['assets'] = [a for a in RELEASES[0]['assets'] if 'portable' in a['name']]
    package = pick_package(parse_releases(payload)[0], 'Windows', 'x64')
    assert package.name.endswith('portable.zip')


def test_parse_sums_ignores_malformed_lines():
    text = ('a' * 64) + '  MouseShare-0.8.37-Windows-x64-Setup.exe\n'
    text += 'nonsense\n' + 'bad  file.exe\n'
    result = parse_sums(text)
    assert result == {'MouseShare-0.8.37-Windows-x64-Setup.exe': 'a' * 64}


def test_verify_roundtrip_and_mismatch(tmp_path):
    path = tmp_path / 'package.exe'
    path.write_bytes(b'installer bytes')
    digest = sha256_file(path)
    verify(path, digest)
    with pytest.raises(ValueError):
        verify(path, '0' * 64)


class FakeResponse:
    def __init__(self, body=b'', headers=None):
        self.body, self.headers = body, headers or {}

    def read(self, size=-1):
        if not getattr(self, '_sent', False):
            self._sent = True
            return self.body
        return b''

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakeOpener:
    def __init__(self, files):
        self.files, self.calls = files, []

    def urlopen(self, request, timeout=None):
        url = request.full_url
        self.calls.append(url)
        return FakeResponse(self.files[url], {'Content-Length': str(len(self.files[url]))})


def test_download_verifies_and_moves_to_final(tmp_path):
    package = pick_package(parse_releases(RELEASES)[0], 'Windows', 'x64')
    body = b'verified installer'
    source = tmp_path / 'source'
    source.write_bytes(body)
    sums = sha256_file(source)
    sums_text = f'{sums}  {package.name}\n'
    base = package.url.rsplit('/', 1)[0]
    tag = base.rsplit('/', 1)[1]
    sums_url = f'{base}/{tag}/SHA256SUMS.txt'
    opener = FakeOpener({package.url: body, sums_url: sums_text.encode()})
    target = tmp_path / 'downloads'
    progress = []
    path = download(package, directory=target, opener=opener, progress=lambda d, t: progress.append((d, t)))
    assert os.path.basename(path) == package.name
    assert open(path, 'rb').read() == body
    assert not os.path.exists(path + '.part')
    assert progress[-1][0] == len(body)


def test_download_rejects_bad_hash_and_removes_partial(tmp_path):
    package = pick_package(parse_releases(RELEASES)[0], 'Windows', 'x64')
    base = package.url.rsplit('/', 1)[0]
    tag = base.rsplit('/', 1)[1]
    sums_url = f'{base}/{tag}/SHA256SUMS.txt'
    opener = FakeOpener({package.url: b'tampered', sums_url: ('0' * 64 + f'  {package.name}\n').encode()})
    with pytest.raises(ValueError):
        download(package, directory=tmp_path / 'downloads', opener=opener)
    target = os.path.join(download_dir(str(tmp_path / 'downloads')), package.name)
    assert not os.path.exists(target)
    assert not os.path.exists(target + '.part')


def test_download_refuses_missing_digest(tmp_path):
    package = pick_package(parse_releases(RELEASES)[0], 'Windows', 'x64')
    base = package.url.rsplit('/', 1)[0]
    tag = base.rsplit('/', 1)[1]
    sums_url = f'{base}/{tag}/SHA256SUMS.txt'
    opener = FakeOpener({package.url: b'x', sums_url: b'empty\n'})
    with pytest.raises(ValueError, match='校验值'):
        download(package, directory=tmp_path / 'downloads', opener=opener)


def test_controller_reports_and_never_installs(tmp_path, monkeypatch):
    """The controller only reports phases; it has no installer code path."""
    events = []
    controller = UpdateController(lambda phase, data: events.append((phase, data)))
    monkeypatch.setattr('mouseshare.manual_update.fetch', lambda: parse_releases(RELEASES))
    controller.check()
    controller._thread.join(timeout=2)
    assert events[0][0] == 'checked'
    assert events[0][1][0].version == '0.8.37'
    assert not getattr(controller, 'installer', None)


SSL_NOISE = ('<urlopen error [SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: '
             'unable to get local issuer certificate (_ssl.c:1032)>')


def test_check_failure_reports_one_short_line_and_can_retry(monkeypatch):
    """A raw exception must never reach the tray menu; clicking again just checks."""
    events = []
    controller = UpdateController(lambda phase, data: events.append((phase, data)))

    def boom():
        raise OSError(SSL_NOISE)

    monkeypatch.setattr('mouseshare.manual_update.fetch', boom)
    controller.check()
    controller._thread.join(timeout=2)
    assert events == [('failed', '检查更新失败')]
    assert SSL_NOISE not in events[0][1]
    assert not controller.busy
    monkeypatch.setattr('mouseshare.manual_update.fetch', lambda: parse_releases(RELEASES))
    controller.check()
    controller._thread.join(timeout=2)
    assert events[-1][0] == 'checked'


def test_download_failure_reports_one_short_line(monkeypatch):
    events = []
    controller = UpdateController(lambda phase, data: events.append((phase, data)))
    release = parse_releases(RELEASES)[0]

    def boom(*args, **kwargs):
        raise OSError(SSL_NOISE)

    monkeypatch.setattr('mouseshare.manual_update.download', boom)
    controller.choose(release, 'Windows', 'x64')
    controller._thread.join(timeout=2)
    assert events == [('failed', '下载失败')]
    assert SSL_NOISE not in events[0][1]


def test_default_opener_loads_certifi_ca():
    """Frozen macOS builds need an explicit CA bundle to verify GitHub."""
    import ssl
    import urllib.request

    from mouseshare import manual_update
    assert manual_update.OPENER is not urllib.request
    handlers = [h for h in manual_update.OPENER.handlers
                if isinstance(h, urllib.request.HTTPSHandler)]
    assert handlers
    context = getattr(handlers[0], '_context', None)
    assert isinstance(context, ssl.SSLContext)
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.get_ca_certs()


def test_open_calls_director_open_by_default(monkeypatch):
    """OpenerDirector has open(), not urlopen(); the real path must use it."""
    import urllib.request

    from mouseshare import manual_update
    calls = []

    class Director:
        def open(self, request, timeout=None):
            calls.append((request.full_url, timeout))
            return FakeResponse(b'')

    monkeypatch.setattr(manual_update, 'OPENER', Director())
    with manual_update._open(None, urllib.request.Request('https://example.com/x'), 7):
        pass
    assert calls == [('https://example.com/x', 7)]
