"""Explanations are reveal-on-demand: a '?' button opens one plain-text dialog."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QPushButton

from mouseshare.ui import apply_theme, card, help_button

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def app():
    instance = QApplication.instance() or QApplication([])
    apply_theme(instance)
    yield instance


@pytest.fixture
def window(app, tmp_path):
    from mouseshare.app import MainWindow
    from mouseshare.config import Settings
    from mouseshare.security import Identity
    settings = Settings(tmp_path)
    window = MainWindow(settings, Identity(tmp_path), demo=True)
    yield window
    window.shutdown()
    window.close()


def test_help_button_opens_one_dialog(monkeypatch, app):
    opened = []
    monkeypatch.setattr(QDialog, "exec", lambda self: opened.append(self) or 0)
    button = help_button("第一段", "第二段")
    assert button.objectName() == "help" and button.text() == "?"
    button.click()
    assert len(opened) == 1
    dialog = opened[0]
    assert dialog.windowTitle() == "说明"
    body = [w for w in dialog.findChildren(QLabel) if w.objectName() == "helpText"]
    assert len(body) == 1 and body[0].text() == "第一段\n\n第二段"
    assert any(w.objectName() == "primary" for w in dialog.findChildren(QPushButton))


def test_card_puts_notes_behind_button(app):
    box, _ = card("剪贴板", help=["说明一", "说明二"])
    helps = [w for w in box.findChildren(QPushButton) if w.objectName() == "help"]
    assert len(helps) == 1
    assert "说明一\n\n说明二" == helps[0].accessibleDescription()
    assert not any(w.objectName() == "hint" for w in box.findChildren(QLabel))


def test_share_panel_has_no_permanent_grey_notes(window, app, monkeypatch):
    panel = window.share_panel
    helps = [w for w in panel.findChildren(QPushButton) if w.objectName() == "help"]
    assert len(helps) == 2  # clipboard + file transfer cards
    notes = " ".join(h.accessibleDescription() for h in helps)
    assert "专用快捷键" in notes and "跨屏拖放" in notes
    assert "文件直接存入所选文件夹" in notes
    labels = " ".join(w.text() for w in panel.findChildren(QLabel))
    for phrase in ("专用快捷键", "右键粘贴需先收到完整文件", "跨屏拖放", "文件直接存入所选文件夹"):
        assert phrase not in labels


def test_clicking_share_help_opens_dialog(window, app, monkeypatch):
    opened = []
    monkeypatch.setattr(QDialog, "exec", lambda self: opened.append(self) or 0)
    help_buttons = [w for w in window.share_panel.findChildren(QPushButton)
                    if w.objectName() == "help"]
    help_buttons[0].click()
    assert len(opened) == 1
    body = [w for w in opened[0].findChildren(QLabel) if w.objectName() == "helpText"]
    assert "专用快捷键" in body[0].text()


def test_layout_editor_has_no_permanent_grey_notes(window, app):
    editor = window.layout_editor
    helps = [w for w in editor.findChildren(QPushButton) if w.objectName() == "help"]
    assert len(helps) == 2  # canvas toolbar + numeric card
    notes = " ".join(h.accessibleDescription() for h in helps)
    assert "每块显示器都独立可拖动" in notes
    assert "显示大小用于匹配" in notes
    labels = " ".join(w.text() for w in editor.findChildren(QLabel))
    assert "每块显示器都独立可拖动" not in labels
    assert "显示大小用于匹配" not in labels
    # Dynamic save feedback must stay visible (it reports applied/overlap states).
    assert isinstance(editor.feedback, QLabel) and editor.feedback.text()


def test_install_notes_have_no_release_link():
    for rel in ("docs/INSTALL-Windows.txt", "docs/INSTALL-macOS.txt"):
        text = (ROOT / rel).read_text(encoding="utf-8-sig")
        assert "/releases" not in text
