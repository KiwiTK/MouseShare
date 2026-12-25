"""Build a self-contained app on the current OS. CI runs this on each target architecture."""
import importlib.metadata
import importlib.util
import json
import os
import platform
import shutil
import struct
import subprocess
import sys
import time
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
ASSETS = ROOT / "build/icons"
VERSION = "0.8.57"


def run(*args, timeout=None):
    subprocess.run([str(arg) for arg in args], cwd=ROOT, check=True, timeout=timeout)


def log(message):
    print(f"[build] {message}", flush=True)


def make_icons():
    ASSETS.mkdir(parents=True, exist_ok=True)
    # One source of artwork for the running app and all installer formats.
    sys.path.insert(0, str(ROOT))
    from mouseshare.branding import APP_ICON_FILE, icon_image
    if not APP_ICON_FILE.is_file():
        raise RuntimeError(f"missing icon master: {APP_ICON_FILE}")
    # Every platform icon (.icns/.ico/PNG) is rendered from the shipped master.
    images = {}
    for size in [16, 24, 32, 48, 64, 128, 256, 512, 1024]:
        images[size] = ASSETS / f"icon-{size}.png"
        icon_image(size).save(str(images[size]))
    shutil.copyfile(images[256], ASSETS / "icon.png")
    # Windows Vista+ supports PNG-compressed ICO images; include each shell size.
    # Windows shell icons must fill the canvas: the macOS master carries 100 px
    # of grid padding, which otherwise makes every Windows icon look too small.
    windows = {}
    for size in [16, 24, 32, 48, 64, 128, 256]:
        windows[size] = ASSETS / f"icon-win-{size}.png"
        icon_image(size, platform='win32').save(str(windows[size]))
    entries = [(size, windows[size].read_bytes()) for size in [16, 24, 32, 48, 64, 128, 256]]
    header = struct.pack("<HHH", 0, 1, len(entries))
    offset = 6 + 16 * len(entries)
    directory = b""
    for size, data in entries:
        directory += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    (ASSETS / "MouseShare.ico").write_bytes(header + directory + b"".join(data for _, data in entries))
    if sys.platform == "darwin":
        iconset = ASSETS / "MouseShare.iconset"
        iconset.mkdir(exist_ok=True)
        for size in [16, 32, 128, 256, 512]:
            shutil.copyfile(images[size], iconset / f"icon_{size}x{size}.png")
            shutil.copyfile(images[size * 2], iconset / f"icon_{size}x{size}@2x.png")
        run("iconutil", "-c", "icns", iconset, "-o", ASSETS / "MouseShare.icns")


# Qt plug-ins this app never loads: no touch input, no QNetworkInformation, no
# QSslSocket backends (TLS runs on stdlib ssl), and image formats nobody copies.
# Names are normalised through plugin_stem() so macOS "libqsvg.dylib", Windows
# "qsvg.dll" and Linux "libQt6Svg.so" all match.
DROP_QT = frozenset({'qtuiotouchplugin', 'qapplenetworkinformation', 'qcertonlybackend',
                     'qopensslbackend', 'qsecuretransportbackend', 'qschannelbackend',
                     'qtga', 'qwbmp', 'qsvg', 'qsvgicon', 'qtsvg'})
if sys.platform == "win32":
    # Windows loads window and file icons through the ico plug-in; keep it.
    DROP_QT -= {'qico'}
else:
    DROP_QT |= {'qico'}


def plugin_stem(name):
    stem = name.split('.')[0].lower()
    if stem.startswith('lib'):
        stem = stem[3:]
    if stem.startswith('qt6'):
        stem = 'qt' + stem[3:]
    return stem


def prune(bundle):
    """Drop Qt plug-ins and libraries before the bundle is signed and smoke tested."""
    for pyside in (bundle / 'Contents' / 'Frameworks' / 'PySide6',
                   bundle / 'PySide6', bundle / '_internal' / 'PySide6'):
        if not pyside.is_dir():
            continue
        for path in sorted(pyside.rglob('*')):
            if plugin_stem(path.name) not in DROP_QT:
                continue
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path, ignore_errors=True)
            else:
                path.unlink(missing_ok=True)
    # Dropping a framework leaves the bundle's top-level aliases dangling, and
    # codesign --deep fails on a symlink whose target no longer exists.
    for path in sorted(bundle.rglob('*')):
        if path.is_symlink() and not path.exists():
            path.unlink(missing_ok=True)


# Big-endian and little-endian 32/64-bit Mach-O magic numbers.
MACHO = {b'\xcf\xfa\xed\xfe', b'\xfe\xed\xfa\xcf', b'\xce\xfa\xed\xfe', b'\xfe\xed\xfa\xce'}


def strip_libraries(bundle):
    """Strip local symbols from every bundled Mach-O image.

    PyInstaller's --strip only touches the binaries it copied into its own
    cache, so the PySide6 bindings and cryptography arrive untouched. Runs
    before codesign because stripping invalidates an existing signature.
    """
    for path in sorted(bundle.rglob('*')):
        if path.is_symlink() or not path.is_file():
            continue
        # The launcher carries the embedded archive in its own Mach-O image;
        # stripping it leaves an app that cannot open its payload.
        if 'Contents/MacOS' in path.as_posix() or path.parent.name == 'MacOS':
            continue
        try:
            with path.open('rb') as stream:
                magic = stream.read(4)
        except OSError:
            continue
        if magic in MACHO:
            subprocess.run(["strip", "-x", str(path)], capture_output=True)


def licenses(destination):
    destination.mkdir(parents=True, exist_ok=True)
    report = []
    for dist in importlib.metadata.distributions():
        name = dist.metadata.get("Name", "unknown")
        if name.lower() in {"mouseshare", "pytest", "ruff", "pyinstaller", "setuptools", "pip"}:
            continue
        report.append({"name": name, "version": dist.version,
                       "license": dist.metadata.get("License-Expression") or dist.metadata.get("License", ""),
                       "home": dist.metadata.get("Home-page", "")})
        for file in dist.files or []:
            if (file.name.lower().startswith(("license", "copying", "copyright"))
                    and file.suffix.lower() not in {".so", ".dll", ".py", ".yml", ".plist"}):
                source = dist.locate_file(file)
                if source.is_file():
                    target = destination / name / file
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(source, target)
    (destination / "dependencies.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    for name in ["LICENSE", "THIRD_PARTY.md"]:
        shutil.copyfile(ROOT / name, destination / name)
    shutil.copytree(ROOT / "licenses", destination / "upstream", dirs_exist_ok=True)


def create_dmg(stage, target):
    """Create the DMG, retrying transient hdiutil 'Resource busy' failures.

    CI runners occasionally report Resource busy while Spotlight or a leftover
    mount still holds the temporary volume; detach stale volumes and retry.
    """
    error = ""
    for attempt in range(1, 5):
        target.unlink(missing_ok=True)
        result = subprocess.run(
            ["hdiutil", "create", "-volname", "MouseShare", "-srcfolder", str(stage),
             "-ov", "-format", "UDZO", str(target)],
            cwd=ROOT, capture_output=True, text=True)
        if result.returncode == 0:
            return
        error = (result.stderr or result.stdout).strip()
        log(f"hdiutil create failed (attempt {attempt}/4): {error}")
        if "Resource busy" in error:
            subprocess.run(["hdiutil", "detach", "/Volumes/MouseShare", "-force"],
                           capture_output=True)
        time.sleep(2 * attempt)
    raise RuntimeError(f"hdiutil create failed: {error}")


def make_helper_executable(bundle):
    """PyInstaller data extraction drops the exec bit on the macOS audio helper."""
    for path in bundle.rglob('audiocap'):
        if path.is_file():
            path.chmod(0o755)


def main():
    os.chdir(ROOT)
    log("rendering icons")
    make_icons()
    command = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onedir", "--windowed",
               "--name", "MouseShare", "--noupx", "--exclude-module", "tkinter",
               "--exclude-module", "unittest", "--icon", str(ASSETS / (
                   "MouseShare.icns" if sys.platform == "darwin" else "MouseShare.ico")),
               "--collect-submodules", "mouseshare", "--collect-data", "mouseshare",
               # Frozen macOS builds have no OS trust store for Python's ssl;
               # certifi's cacert.pem lets the manual updater verify GitHub.
               "--collect-data", "certifi",
               "--collect-submodules", "soundcard", "--collect-data", "soundcard",
               "--hidden-import", "soundcard", "--hidden-import", "numpy"]
    if importlib.util.find_spec("av") is not None:
        # PyAV ships libopus for the microphone stream; collect its bundled
        # ffmpeg shared libraries alongside the Python extension.
        command += ["--collect-binaries", "av", "--collect-submodules", "av",
                    "--collect-data", "av", "--hidden-import", "av"]
    if sys.platform == "darwin":
        # --strip is POSIX only: on Windows PyInstaller hands MSVC runtime DLLs
        # to MinGW's strip, which rewrites them into images the loader rejects,
        # and a windowed exe then waits forever behind an error dialog in CI.
        command += ["--strip", "--osx-bundle-identifier", "io.github.makesail.mouseshare",
                    "--hidden-import", "ApplicationServices", "--hidden-import", "CoreFoundation",
                    "--hidden-import", "AppKit"]
    command += [str(ROOT / "launcher.py")]
    log("running PyInstaller")
    run(*command, timeout=1200)
    log("pruning unused Qt plugins")
    prune(DIST / ("MouseShare.app" if sys.platform == "darwin" else "MouseShare"))
    if sys.platform == "darwin":
        bundle = DIST / "MouseShare.app"
        make_helper_executable(bundle)
        strip_libraries(bundle)
        import plistlib
        info = bundle / "Contents/Info.plist"
        content = plistlib.loads(info.read_bytes())
        content.update({"CFBundleShortVersionString": VERSION, "CFBundleVersion": "63",
                        "LSMinimumSystemVersion": "13.0",
                        "CFBundleDevelopmentRegion": "en",
                        "CFBundleLocalizations": ["en", "zh-Hans"],
                        # Menu bar only: no Dock tile, no Command-Tab entry unless the user asks for one.
                        "LSUIElement": True,
                        "NSLocalNetworkUsageDescription": "Discover computers on your local network to share input and files.",
                        "NSInputMonitoringUsageDescription": "Read keyboard and mouse input to switch control between your paired computers.",
                        "NSMicrophoneUsageDescription": "Access the microphone to share it with another paired computer.",
                        "NSHighResolutionCapable": True})
        info.write_bytes(plistlib.dumps(content))
        descriptions = {
            'en': ('Discover computers on your local network to share input and files.',
                   'Read keyboard and mouse input to switch control between your paired computers.',
                   'Access the microphone to share it with another paired computer.'),
            'zh-Hans': ('自动发现局域网中的电脑，共享键鼠与文件。', '读取键鼠输入，在已配对的电脑之间切换控制。',
                        '访问麦克风，将本机麦克风共享给已配对的电脑。'),
        }
        for locale, (network, monitoring, microphone) in descriptions.items():
            localized = bundle / 'Contents/Resources' / (locale+'.lproj')
            localized.mkdir(parents=True, exist_ok=True)
            values = {'NSLocalNetworkUsageDescription': network,
                      'NSInputMonitoringUsageDescription': monitoring,
                      'NSMicrophoneUsageDescription': microphone}
            strings = '\n'.join(f'{json.dumps(k)} = {json.dumps(v, ensure_ascii=False)};' for k, v in values.items())
            (localized / 'InfoPlist.strings').write_text(strings+'\n', encoding='utf-16')
        licenses(bundle / "Contents/Resources/licenses")
        log("codesigning and smoke testing")
        run("codesign", "--force", "--deep", "--sign", "-", bundle)
        run("codesign", "--verify", "--deep", "--strict", bundle)
        run(bundle / "Contents/MacOS/MouseShare", "--smoke-test", timeout=300)
        run(bundle / "Contents/MacOS/MouseShare", "--drop-smoke-test", timeout=300)
        stage = ROOT / "build/dmg"
        shutil.rmtree(stage, ignore_errors=True)
        stage.mkdir(parents=True)
        shutil.copytree(bundle, stage / bundle.name, symlinks=True)
        (stage / "Applications").symlink_to("/Applications")
        shutil.copyfile(ROOT / "docs/INSTALL-macOS.txt", stage / "INSTALL.txt")
        target = DIST / f"MouseShare-{VERSION}-macOS-{platform.machine()}.dmg"
        create_dmg(stage, target)
    elif sys.platform == "win32":
        licenses(DIST / "MouseShare/licenses")
        # Ship the generated .ico so shortcuts can point at a freshly written
        # icon file (busts the Windows shell icon cache on upgrades).
        shutil.copyfile(ASSETS / "MouseShare.ico", DIST / "MouseShare/MouseShare.ico")
        # Windows caches a shortcut's icon by (exe path, icon path, index).
        # Reusing MouseShare.ico forever means upgrades keep rendering the
        # cached old artwork. A versioned icon path makes every upgrade miss
        # that cache; [Icons] points at it in packaging/windows.iss.
        versioned = DIST / f"MouseShare/MouseShare-{VERSION}.ico"
        shutil.copyfile(ASSETS / "MouseShare.ico", versioned)
        log("building the lock-screen service helper")
        run(sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile", "--console",
            "--name", "MouseShareService", "--noupx", "--exclude-module", "tkinter",
            "--exclude-module", "unittest", "--exclude-module", "PySide6",
            "--icon", str(ASSETS / "MouseShare.ico"), str(ROOT / "service_launcher.py"), timeout=900)
        shutil.copyfile(DIST / "MouseShareService.exe", DIST / "MouseShare/MouseShareService.exe")
        # PyInstaller --onefile leaves the original at dist/ root. It is a
        # build leftover only - the installer ships the copy inside
        # dist/MouseShare/. Removing it keeps dist/*.exe to just the Setup
        # installer, so CI never uploads a stray standalone service asset.
        (DIST / "MouseShareService.exe").unlink()
        log("smoke testing the bundled exe")
        run(DIST / "MouseShare/MouseShare.exe", "--smoke-test", timeout=300)
        run(DIST / "MouseShare/MouseShare.exe", "--drop-smoke-test", timeout=300)
        log("compiling the Inno Setup installer")
        compiler = Path(r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe")
        run(compiler, ROOT / "packaging/windows.iss", timeout=600)
        shutil.copyfile(ROOT / "docs/INSTALL-Windows.txt", DIST / "MouseShare/INSTALL.txt")
        shutil.make_archive(str(DIST / f"MouseShare-{VERSION}-Windows-x64-portable"), "zip",
                            DIST, "MouseShare")
    elif sys.platform.startswith("linux"):
        licenses(DIST / "MouseShare/licenses")
        log("smoke testing the bundled binary")
        run(DIST / "MouseShare/MouseShare", "--smoke-test", timeout=300)
        run(DIST / "MouseShare/MouseShare", "--drop-smoke-test", timeout=300)
        sys.path.insert(0, str(ROOT / "packaging"))
        from linux import build_linux
        build_linux(ROOT, DIST, VERSION)
    else:
        raise RuntimeError("Unsupported build platform")


if __name__ == "__main__":
    main()

