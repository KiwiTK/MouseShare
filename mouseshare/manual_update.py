"""Manual-only update downloader.

The user decides when to check, which version to take, and when to install. This
module never checks on startup, never polls, never shows a popup, and never
runs an installer. It only queries the release list on request, downloads the
package the user picked, verifies its SHA-256, and reveals the folder.

All network and file work stays off the GUI thread. The Qt-facing controller
emits signals so the tray menu can update its text without any dialog.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import ssl
import subprocess
import sys
import threading
import urllib.request
from dataclasses import dataclass

from . import __version__
from .i18n import tr

REPO = 'KiwiTK/MouseShare'
API = f'https://api.github.com/repos/{REPO}/releases'
CHUNK = 64 * 1024
UA = f'MouseShare/{__version__} manual-update'
VERSION_RE = re.compile(r'^v?(\d+)\.(\d+)\.(\d+)$')
HASH_RE = re.compile(r'^[0-9a-f]{64}$')


def _default_opener():
    """Give HTTPS a real CA bundle inside frozen builds.

    Python's ssl does not read the macOS keychain, so a PyInstaller app has no
    trusted roots and every GitHub request fails with CERTIFICATE_VERIFY_FAILED.
    certifi ships Mozilla's CA set; load it on top of whatever the OS provides.
    Callers go through _open() so a swapped-in fake opener still works in tests.
    """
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
    """urllib.request exposes urlopen, an OpenerDirector exposes open."""
    target = opener or OPENER
    method = getattr(target, 'urlopen', None) or target.open
    return method(request, timeout=timeout)


def parse_version(value):
    """Return a comparable tuple, or None for anything that is not vX.Y.Z."""
    if not isinstance(value, str):
        return None
    match = VERSION_RE.fullmatch(value.strip())
    return tuple(int(part) for part in match.groups()) if match else None


def is_newer(remote, current=__version__):
    left, right = parse_version(remote), parse_version(current)
    return bool(left and right and left > right)


def normalize_arch(value=None):
    """Map platform.machine() to the names used in release asset names."""
    machine = (value or platform.machine()).lower()
    if machine in ('arm64', 'aarch64'):
        return 'arm64'
    if machine in ('x86_64', 'amd64', 'x64'):
        return 'x64'
    return machine


def system_name(value=None):
    name = value or sys.platform
    if name.startswith('win'):
        return 'Windows'
    if name == 'darwin':
        return 'macOS'
    return 'Linux'


def asset_names(version, os_name=None, arch=None):
    """Asset filenames in preference order: installer/archive first, portable second."""
    clean = str(version).lstrip('v')
    os_name = os_name or system_name()
    arch = arch or normalize_arch()
    if os_name == 'Windows':
        if arch != 'x64':
            return ()
        return (f'MouseShare-{clean}-Windows-x64-Setup.exe',
                f'MouseShare-{clean}-Windows-x64-portable.zip')
    if os_name == 'macOS':
        # Release assets use x86_64 for Intel, while normalize_arch() yields x64.
        mac_arch = 'x86_64' if arch == 'x64' else arch
        if mac_arch not in ('arm64', 'x86_64'):
            return ()
        return (f'MouseShare-{clean}-macOS-{mac_arch}.dmg',)
    if arch not in ('x64', 'arm64'):
        return ()
    return (f'MouseShare-{clean}-Linux-{arch}.deb',
            f'MouseShare-{clean}-Linux-{arch}.tar.gz')


@dataclass(frozen=True)
class Release:
    version: str
    published: str
    assets: tuple  # (name, url, size) triples


@dataclass(frozen=True)
class Package:
    version: str
    name: str
    url: str
    size: int


def parse_releases(payload):
    """Keep only stable releases with a parseable version and usable assets."""
    if not isinstance(payload, list):
        return ()
    result = []
    for item in payload:
        if not isinstance(item, dict) or item.get('draft') or item.get('prerelease'):
            continue
        tag = item.get('tag_name', '')
        if not parse_version(tag):
            continue
        assets = []
        for asset in item.get('assets') or ():
            name = asset.get('name', '')
            url = asset.get('browser_download_url', '')
            if name and url.startswith('https://'):
                assets.append((name, url, int(asset.get('size') or 0)))
        result.append(Release(tag.lstrip('v'), item.get('published_at', ''), tuple(assets)))
    return tuple(result)


def pick_package(release, os_name=None, arch=None):
    """Pick the first available asset for this platform, or None."""
    available = dict((name, (url, size)) for name, url, size in release.assets)
    for name in asset_names(release.version, os_name, arch):
        if name in available:
            url, size = available[name]
            return Package(release.version, name, url, size)
    return None


def parse_sums(text):
    """Parse a SHA256SUMS.txt body into a name -> hex digest map."""
    result = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        digest, name = parts[0].lower(), os.path.basename(parts[-1])
        if HASH_RE.fullmatch(digest) and name:
            result[name] = digest
    return result


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        for chunk in iter(lambda: handle.read(CHUNK), b''):
            digest.update(chunk)
    return digest.hexdigest()


def verify(path, expected):
    """Raise ValueError on a digest mismatch; never leave a bad file behind."""
    if sha256_file(path) != str(expected).lower():
        raise ValueError(tr('校验失败，文件已删除。请重新下载后核对 SHA256SUMS.txt。'))


def download_dir(base=None):
    """A dedicated subfolder under Downloads, created on demand."""
    root = base or os.path.join(os.path.expanduser('~'), 'Downloads')
    target = os.path.join(root, 'MouseShare Updates')
    os.makedirs(target, exist_ok=True)
    return target


def fetch(opener=None):
    """Query GitHub Releases. No cache, no background trigger."""
    request = urllib.request.Request(
        API, headers={'User-Agent': UA, 'Accept': 'application/vnd.github+json'})
    with _open(opener, request, 20) as response:
        return parse_releases(json.loads(response.read().decode('utf-8')))


def fetch_bytes(url, opener=None):
    request = urllib.request.Request(url, headers={'User-Agent': UA})
    with _open(opener, request, 20) as response:
        return response.read()


def download(package, directory=None, opener=None, progress=None):
    """Download and verify one package. Return the final path only on success."""
    # URL shape: https://github.com/o/r/releases/download/<tag>/<asset>
    base = package.url.rsplit('/', 1)[0]
    tag = base.rsplit('/', 1)[1]
    sums_url = f'{base}/{tag}/SHA256SUMS.txt'
    expected = parse_sums(fetch_bytes(sums_url, opener).decode('utf-8')).get(package.name)
    if not expected:
        raise ValueError(tr('发布文件缺少此安装包的校验值：{name}', name=package.name))

    target_dir = download_dir(directory)
    final = os.path.join(target_dir, package.name)
    partial = final + '.part'
    request = urllib.request.Request(package.url, headers={'User-Agent': UA})
    try:
        with _open(opener, request, 60) as response, open(partial, 'wb') as handle:
            total = int(response.headers.get('Content-Length') or package.size or 0)
            done = 0
            while True:
                chunk = response.read(CHUNK)
                if not chunk:
                    break
                handle.write(chunk)
                done += len(chunk)
                if progress:
                    progress(done, total)
        verify(partial, expected)
        os.replace(partial, final)
    except BaseException:
        if os.path.exists(partial):
            os.unlink(partial)
        raise
    return final


def reveal(path):
    """Open the file manager on the download. Never launch the package."""
    folder = os.path.dirname(path)
    if sys.platform == 'darwin':
        subprocess.Popen(['open', '-R', path])
    elif sys.platform.startswith('win'):
        subprocess.Popen(['explorer', '/select,', path])
    else:
        subprocess.Popen(['xdg-open', folder])


class UpdateController:
    """Runs one request at a time off the GUI thread and reports via callback.

    The callback receives (phase, payload):
      checked  -> tuple of Release
      progress -> (done, total)
      ready    -> final path
      failed   -> message
    """

    def __init__(self, report):
        self.report = report
        self._thread = None
        self._stop = threading.Event()

    @property
    def busy(self):
        return bool(self._thread and self._thread.is_alive())

    def check(self):
        if self.busy:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._check, daemon=True)
        self._thread.start()

    def choose(self, release, os_name=None, arch=None):
        if self.busy:
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._download, args=(release, os_name, arch), daemon=True)
        self._thread.start()

    def cancel(self):
        self._stop.set()

    def _emit(self, phase, payload=None):
        if not self._stop.is_set():
            self.report(phase, payload)

    def _check(self):
        try:
            self._emit('checked', fetch())
        except Exception:
            # The tray menu is one narrow line. A raw exception (SSL/timeout/HTTP)
            # turns it into an unreadable wall of text, so report only the outcome;
            # clicking the same item checks again.
            self._emit('failed', tr('检查更新失败'))

    def _download(self, release, os_name, arch):
        try:
            package = pick_package(release, os_name, arch)
            if not package:
                self._emit('failed', tr('下载失败'))
                return
            path = download(package, progress=self._progress)
            self._emit('ready', path)
        except Exception:
            self._emit('failed', tr('下载失败'))

    def _progress(self, done, total):
        self._emit('progress', (done, total))
