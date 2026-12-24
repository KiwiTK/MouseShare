"""Guard the Windows release packaging against a stray service asset.

Regression (0.8.34): PyInstaller's --onefile output sat at dist/ root and the
CI artifact glob `dist/*.exe` swept it up, so the Release page listed a
standalone MouseShareService.exe next to the installer even though the service
is already bundled inside the Setup exe. Two defences:
  * build.py removes the dist/ root leftover after copying it into the bundle
  * build.yml matches only the Setup installer, not every *.exe
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _read(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


def test_workflow_does_not_glob_all_root_exes():
    build_yml = _read(".github/workflows/build.yml")
    # The old overly-broad pattern must be gone...
    assert "dist/*.exe" not in build_yml
    # ...replaced by an installer-specific pattern.
    assert "dist/MouseShare-*-Windows-x64-Setup.exe" in build_yml


def test_build_script_removes_service_leftover():
    build_py = _read("scripts/build.py")
    assert 'shutil.copyfile(DIST / "MouseShareService.exe"' in build_py
    assert '(DIST / "MouseShareService.exe").unlink()' in build_py


def test_service_is_bundled_into_installer():
    """The installer still ships the service from inside the bundle."""
    iss = _read("packaging/windows.iss")
    assert 'Source: "{#SourceDir}\\*"' in iss
    assert 'Filename: "{app}\\MouseShareService.exe"; Parameters: "--install"' in iss


def _section(text, name):
    """Return the body of one .iss section, ignoring commented-out brackets."""
    body, inside = [], False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            inside = stripped == name
            continue
        if inside:
            body.append(line)
    return "\n".join(body)


def test_installer_is_simplified_chinese_only():
    """The wizard must never fall back to an English language pack."""
    iss = _read("packaging/windows.iss")
    assert "ShowLanguageDialog=no" in iss
    assert 'Name: "chinesesimplified"; MessagesFile: "compiler:Default.isl,ChineseSimplified.isl"' in iss
    assert 'Name: "english"' not in iss
    isl = (ROOT / "packaging/ChineseSimplified.isl").read_bytes()
    # Unicode Inno Setup needs the BOM or it decodes the text as the ANSI codepage.
    assert isl.startswith(b"\xef\xbb\xbf")
    messages = isl.decode("utf-8-sig")
    assert "WizardSelectTasks=选择附加任务" in messages
    assert "LicenseAccepted=我同意此协议" in messages
    assert "创建桌面快捷方式" in iss
    assert "卸载 MouseShare" in iss
    assert "启动 MouseShare" in iss
    assert 'Description: "Launch MouseShare"' not in iss
    assert 'Name: "{group}\\Uninstall MouseShare"' not in iss


def test_installer_license_page_is_simplified_chinese():
    """The isl pack translates wizard chrome only, never the LicenseFile body."""
    iss = _read("packaging/windows.iss")
    assert "LicenseFile=..\\LICENSE" not in iss
    assert "LicenseFile=LICENSE-zh.txt" in iss
    # The English original still ships: the Chinese page is a reading aid only.
    assert 'Source: "..\\LICENSE"; DestDir: "{app}"; DestName: "LICENSE.txt"' in iss
    raw = (ROOT / "packaging/LICENSE-zh.txt").read_bytes()
    # Unicode Inno Setup needs the BOM or the Chinese text decodes as ANSI mojibake.
    assert raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8-sig")
    assert "Permission is hereby granted" not in text
    assert "THE SOFTWARE IS PROVIDED" not in text
    assert "简体中文译本" in text
    assert "特此授予" in text
    assert "免费" not in text
    assert "版权所有 (c) 2026 Kiwi" in text


def test_installer_tasks_two_and_three_are_unconditional():
    """Only the desktop shortcut stays optional; firewall + service always run."""
    iss = _read("packaging/windows.iss")
    tasks = _section(iss, "[Tasks]")
    assert 'Name: "desktopicon"' in tasks
    assert 'Name: "firewall"' not in tasks
    assert 'Name: "lockservice"' not in tasks
    for line in _section(iss, "[Run]").splitlines():
        if "MouseShareService.exe" in line or "netsh.exe" in line:
            assert "Tasks:" not in line, line
    assert '"--uninstall"' in _section(iss, "[UninstallRun]")
