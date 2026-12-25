"""UI reorganizations must preserve saved pairing and all sharing controls."""
import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

from mouseshare.app import MainWindow
from mouseshare.config import Settings
from mouseshare.security import Identity
from mouseshare.ui import apply_theme


@pytest.fixture(scope="module")
def app():
    instance = QApplication.instance() or QApplication([])
    apply_theme(instance)
    yield instance


@pytest.fixture
def window(app, tmp_path):
    settings = Settings(tmp_path)
    settings.set(peers={"a" * 64: {"name": "Paired PC", "host": "192.168.1.20", "port": 24872}})
    window = MainWindow(settings, Identity(tmp_path), demo=True)
    yield window
    window.shutdown()
    window.close()


def test_settings_save_keeps_pairing_and_all_options(window, app):
    paired = window.settings.get("peers").copy()
    window.stack.setCurrentIndex(1)
    window.device_name.setText("My desktop")
    window.side.setCurrentIndex(window.side.findData("top"))
    window.speed.setValue(1.5)
    window.swap.setChecked(True)
    window.save_settings()
    saved = Settings(window.settings.directory)
    assert saved.get("name") == "My desktop"
    assert saved.get("side") == "top" and not hasattr(window, 'dwell')
    assert saved.get("sensitivity") == 1.5 and saved.get("swap_ctrl_meta")
    assert saved.get("peers") == paired
    # Validation feedback stays visible on the settings page.
    window.device_name.setText("")
    window.save_settings()
    assert all("有效" in label.text() for label in window.saved_labels)


def test_recovery_controls_keep_engine_commands(window, app):
    state = dict(state="local", ready=True, connected=True, peer_name="Paired PC", peer_available=True,
                 paused=False, error="")
    window.show_status(state)
    window.pause_button.clicked.emit()
    assert [event["action"] for event in window.engine.events] == ["pause"]
    window.show_status({**state, "paused": True})
    assert window.pause_button.text() == "恢复共享"
    window.resize(940, 720)
    window.stack.setCurrentIndex(1)
    window.show()
    app.processEvents()
    footer = window.saved_labels[0].parentWidget()
    assert footer.isVisible() and footer.geometry().bottom() < window.stack.height()


def test_discovery_updates_preserve_selected_accessible_device(window, app):
    peer_id = "a" * 64
    window.refresh_peers()
    button = window.peer_buttons[peer_id]
    window.found_peer(dict(id=peer_id, name="Renamed PC", host="192.168.1.30", port=24872,
                           os="Windows", seen=time.monotonic()))
    for _ in range(3):
        window.refresh_peers()
        app.processEvents()
        assert window.peer_buttons[peer_id] is button
        assert window.selected_id() == peer_id
    assert "Renamed PC" in button.text() and "192.168.1.30" in button.text()
    assert "Renamed PC" in button.accessibleName()
    other = "b" * 64
    window.found_peer(dict(id=other, name="Temporary PC", host="192.168.1.40", port=24872,
                           os="Windows", seen=time.monotonic()))
    window.peers[other]["seen"] -= 10
    window.refresh_peers()
    assert len(window.peer_buttons) == 1 and window.selected_id() == peer_id
    assert window.peer_buttons[peer_id] is button


def test_unsaved_changes_return_after_successful_save_and_survive_network_notice(window, app):
    assert not any(button.isEnabled() for button in window.save_buttons)
    window.device_name.setText("Saved name")
    assert all(button.isEnabled() for button in window.save_buttons)
    window.save_settings()
    assert all(label.text() == "所有更改已保存" for label in window.saved_labels)
    assert not any(button.isEnabled() for button in window.save_buttons)
    window.device_name.setText("Unsaved name")
    window.notice("对方已断开连接")
    assert window.settings.get("name") == "Saved name"
    assert all(label.text() == "有未保存的更改" for label in window.saved_labels)
    assert all(button.isEnabled() for button in window.save_buttons)
    # Returning the form to its saved values clears the pending state.
    window.device_name.setText("Saved name")
    assert not any(button.isEnabled() for button in window.save_buttons)
    window.speed.setValue(2.5)
    assert all(label.text() == "有未保存的更改" for label in window.saved_labels)


@pytest.mark.parametrize("changes,expected", [
    ({"ready": False}, "权限设置"),
    ({"paused": True}, "共享已暂停"),
    ({"connected": False}, "连接另一台电脑"),
    ({"peer_available": False}, "对方暂不可用"),
    ({"system_blocked": True}, "恢复桌面"),
])
def test_blocked_home_prompts_next_action_instead_of_crossing_edge(window, changes, expected):
    state = dict(state="local", ready=True, connected=True, peer_name="Paired PC", peer_available=True,
                 paused=False, error="")
    window.show_status({**state, **changes})
    assert expected in window.edge_hint.text()
    assert "180 ms" not in window.edge_hint.text()
    assert window.permission_cta.isHidden() == changes.get("ready", True)


def test_permission_entry_opens_reusable_guide_without_native_prompt(window, app):
    window.check_permissions()
    guide = window.permission_guide
    assert guide.isVisible()
    window.check_permissions()
    assert window.permission_guide is guide
    guide.close()
    assert not guide.timer.isActive()


def test_sharing_preferences_apply_without_touching_pairing_and_form(window, app):
    panel = window.share_panel
    saved = window.settings.get('peers')
    panel.clipboard_enabled.setChecked(False)
    panel.auto_receive.setChecked(True)
    assert window.settings.get('clipboard_sync') is False
    assert window.settings.get('auto_receive_files') is True
    assert window.settings.get('peers') == saved
    assert window.form_values() == window.saved_form
    window.stack.setCurrentIndex(2)
    window.resize(940, 720)
    window.show()
    app.processEvents()
    assert panel.isVisible() and not hasattr(panel, 'directory')


def test_removed_manual_send_surfaces_are_gone(window, app):
    """文件传输、右键扩展、同步当前剪贴板、预先接收均已移除，界面不再出现入口。"""
    panel = window.share_panel
    labels = " ".join(w.text() for w in panel.findChildren(QLabel))
    buttons = " ".join(w.text() for w in panel.findChildren(QPushButton))
    for phrase in ('文件传输', '发送到另一台电脑', '选择文件', '选择文件夹', '发送已复制的文件',
                   '文件发送目标', '接收目录', '更改目录', '同步当前剪贴板', '预先接收',
                   '接收文件到此处', '文件管理器右键菜单', '预览投递效果'):
        assert phrase not in labels and phrase not in buttons
    for attribute in ('drop', 'recipient', 'directory', 'prefetch', 'context_menu'):
        assert not hasattr(panel, attribute)


def test_completed_transfer_leaves_no_history_and_no_manual_clear(window, app, tmp_path):
    path = tmp_path / 'received.txt'
    path.write_text('keep me')
    panel = window.share_panel
    event = dict(type='transfer', job='example', direction='receive', title=path.name,
                 status='complete', detail='校验通过', total=7, done=7, paths=[str(path)], clipboard=False)
    panel.transfer(event)
    # 传输记录已移除：完成的卡片自动消失，不写 transfers.json，也不需要手动清空。
    assert not panel.rows
    assert not (window.settings.directory / 'transfers.json').exists()
    assert path.read_text() == 'keep me'
    pending = dict(event, job='waiting', status='transferring', done=1)
    panel.transfer(pending)
    assert 'waiting' in panel.rows
    panel.transfer({**pending, 'status': 'complete'})
    assert not panel.rows


def test_progress_updates_keep_cancel_target_and_fit_minimum_window(window, app):
    panel = window.share_panel
    window.stack.setCurrentIndex(2)
    window.resize(940, 720)
    event = dict(type='transfer', job='busy', direction='send', title='long-name-' * 20,
                 status='transferring', detail='传输中', total=1000, done=1, paths=[], clipboard=False)
    panel.transfer(event)
    window.show()
    app.processEvents()
    row = panel.rows['busy']
    cancel = row[4].itemAt(0).widget()
    for amount in range(100, 900, 100):
        panel.transfer({**event, 'done': amount})
        app.processEvents()
        assert row[4].itemAt(0).widget() is cancel
    assert panel.width() <= window.stack.width()
    assert panel.files_enabled.height() >= panel.files_enabled.minimumSizeHint().height()


def test_drag_layout_snaps_keeps_overlaps_and_unsaved_remote_draft(window, app):
    from PySide6.QtCore import QPointF
    from mouseshare.topology import Rect
    editor = window.layout_editor
    local, remote = window.identity.id, 'a'*64
    editor.nodes = {local: Rect(0, 0, 320, 180).data(), remote: Rect(320, 0, 320, 180).data()}
    editor.monitors = {}
    editor.rebuild()
    item = editor.items[remote]
    # Drag the remote display down; its x snaps back onto the local edge.
    drag = editor.hit_monitor(item, QPointF(0, 0), QPointF(0, 0))
    assert drag and drag['index'] == 0
    item.drag = drag
    editor.drag_monitor(item, QPointF(7, 65))
    editor.finish_monitor_drag(item, drag)
    assert editor.nodes[remote]['x'] == 320 and editor.nodes[remote]['y'] == 65
    editor.save_layout()
    queued = window.engine.events[-1]
    assert queued['action'] == 'layout' and queued['layout']['nodes'][remote]['y'] == 65
    editor.applied(dict(queued['layout'], author=remote, revision=8))
    assert editor.dirty and '草稿保留' in editor.feedback.text()
    editor.applied(queued['layout'])
    assert not editor.dirty


def test_dropped_screen_stays_where_overlapping_it_landed(window, app):
    """Free placement: nothing may pull a screen back to where it came from."""
    from PySide6.QtCore import QPointF
    from mouseshare.topology import Rect
    editor = window.layout_editor
    local, remote = window.identity.id, 'a'*64
    editor.nodes = {local: Rect(0, 0, 320, 180).data(), remote: Rect(320, 0, 320, 180).data()}
    editor.monitors = {}
    editor.rebuild()
    item = editor.items[remote]
    drag = editor.hit_monitor(item, QPointF(0, 0), QPointF(0, 0))
    item.drag = drag
    editor.drag_monitor(item, QPointF(-170, -30))
    editor.finish_monitor_drag(item, drag)
    assert (editor.nodes[remote]['x'], editor.nodes[remote]['y']) == (150, -30)
    assert editor.display_rects(remote)[0]['x'] == 150
    assert '重叠' in editor.feedback.text()
    assert window.nav_group.button(3).text() == '屏幕布局'


def test_split_multi_monitor_screens_drag_independently(window, app):
    from PySide6.QtCore import QPointF
    from mouseshare.topology import Rect
    editor = window.layout_editor
    local, remote = window.identity.id, 'a'*64
    editor.nodes = {local: Rect(0, 0, 640, 180).data(), remote: Rect(640, 0, 320, 180).data()}
    editor.metadata = {local: dict(name='Local', connected=True, screen=dict(
        x=0, y=0, w=3840, h=1080, monitors=[
            dict(id='left', x=0, y=0, w=1920, h=1080), dict(id='right', x=1920, y=0, w=1920, h=1080)])),
        remote: dict(name='Remote', screen=dict(w=1920, h=1080))}
    editor.monitors = {}
    editor.rebuild()
    item = editor.items[local]
    # Screen 2 of the local computer is glued to screen 1 until dragged apart.
    assert editor.monitor_rects(local) == [
        dict(x=0, y=0, w=320, h=180), dict(x=320, y=0, w=320, h=180)]
    drag = editor.hit_monitor(item, QPointF(330, 90), QPointF(330, 90))
    assert drag and drag['index'] == 1
    item.drag = drag
    # Carry it past the remote computer; it snaps onto the remote's right edge.
    # Scene positions include the press point, so the delta is 645, not 975.
    editor.drag_monitor(item, QPointF(975, 90))
    editor.finish_monitor_drag(item, drag)
    assert editor.monitors[local][1] == dict(x=960, y=0, w=320, h=180)
    assert editor.nodes[local] == Rect(0, 0, 640, 180).data()
    editor.save_layout()
    saved = window.engine.events[-1]['layout']
    assert saved['monitors'][local][1]['x'] == 960
    # A saved placement survives a reload; a stale one (display count changed) does not.
    editor.load(saved)
    assert editor.monitors[local][1]['x'] == 960
    editor.load(dict(saved, monitors={local: [dict(x=0, y=0, w=320, h=180)]}))
    assert local not in editor.monitors


def test_drag_preview_travels_with_the_cursor_and_labels_name_each_display(window, app):
    """Dragging must show the screen moving, and say which physical screen it is."""
    from PySide6.QtCore import QPointF
    from mouseshare.layout_ui import shared_edge
    from mouseshare.topology import Rect
    editor = window.layout_editor
    local, remote = window.identity.id, 'a'*64
    editor.nodes = {local: Rect(0, 0, 640, 180).data(), remote: Rect(0, 260, 320, 180).data()}
    editor.metadata = {local: dict(name='本机', screen=dict(x=0, y=0, w=3840, h=1080, monitors=[
        dict(id='left', x=0, y=0, w=1920, h=1080, primary=True),
        dict(id='right', x=1920, y=0, w=1920, h=1080)])),
        remote: dict(name='Remote', screen=dict(w=1920, h=1080))}
    editor.rebuild()
    item = editor.items[local]
    placed = editor.display_rects(local)
    drag = editor.hit_monitor(item, QPointF(330, 90), QPointF(330, 90))
    item.drag = drag
    # The picture follows the cursor while the button is still down.
    editor.drag_monitor(item, QPointF(430, 200))
    drag['current']['x'] = editor.display_rects(local)[1]['x']
    assert editor.display_rects(local)[1] == drag['current']
    assert editor.display_rects(local)[0] == placed[0]
    assert '1920×1080 @(0,0)' in editor.monitor_label(local, 0)
    assert '主屏' in editor.monitor_label(local, 0)
    assert '1@' not in editor.monitor_label(local, 1) and '@(1920,0)' in editor.monitor_label(local, 1)
    # Touching blocks light up; separated ones do not.
    assert shared_edge(dict(x=0, y=0, w=100, h=100), dict(x=100, y=20, w=100, h=50))['vertical']
    assert shared_edge(dict(x=0, y=0, w=100, h=100), dict(x=103, y=20, w=100, h=50)) is None
    assert shared_edge(dict(x=0, y=0, w=100, h=100), dict(x=0, y=100, w=100, h=50))['vertical'] is False
    editor.drag = None


def test_canvas_arrangement_maps_back_to_native_pixels(window, app):
    """Only the spacing between blocks means anything; the scale must cancel."""
    from mouseshare.topology import Rect
    editor = window.layout_editor
    local = window.identity.id
    editor.metadata = {local: dict(name='本機', screen=dict(x=0, y=0, w=3840, h=1080, monitors=[
        dict(id='a', x=0, y=0, w=1920, h=1080, primary=True),
        dict(id='b', x=1920, y=0, w=1920, h=1080)]))}
    editor.nodes = {local: Rect(0, 0, 640, 180).data()}
    # Side by side at half the block size: 320 canvas units per 1920 pixels.
    editor.monitors = {local: [Rect(0, 0, 320, 180).data(), Rect(320, 0, 320, 180).data()]}
    side_by_side = editor.system_positions()
    assert side_by_side == [(0.0, 0.0), (1920.0, 0.0)]
    # Stacked vertically instead.
    editor.monitors = {local: [Rect(0, 0, 320, 180).data(), Rect(0, 180, 320, 180).data()]}
    assert editor.system_positions() == [(0.0, 0.0), (0.0, 1080.0)]
    # Single-display computers have nothing for the system to arrange.
    editor.metadata[local]['screen'] = dict(x=0, y=0, w=1920, h=1080, monitors=[
        dict(id='a', x=0, y=0, w=1920, h=1080, primary=True)])
    editor.monitors = {}
    assert editor.system_positions() is None


def test_applying_the_arrangement_reports_platform_result(window, app):
    """The pushed positions come from the drawing, and failures surface."""
    from mouseshare.layout_ui import LayoutEditor
    from mouseshare.topology import Rect
    local = window.identity.id
    two_screens = dict(screen=dict(x=0, y=0, w=3840, h=1080, monitors=[
        dict(id='a', x=0, y=0, w=1920, h=1080, primary=True),
        dict(id='b', x=1920, y=0, w=1920, h=1080)]))

    def build(apply_system):
        editor = LayoutEditor(window.settings, local, lambda value: None, apply_system)
        editor.metadata = {local: two_screens}
        editor.nodes = {local: Rect(0, 0, 640, 180).data()}
        editor.monitors = {local: [Rect(0, 0, 320, 180).data(), Rect(0, 180, 320, 180).data()]}
        return editor

    captured = []
    working = build(lambda positions: captured.append(positions) and None)
    working.apply_system_arrangement()
    assert captured == [[(0.0, 0.0), (0.0, 1080.0)]]
    assert '\u6392\u5217' in working.feedback.text()

    # A platform that cannot rearrange, or a refusal, must reach the user.
    assert build(None).system_arrange()[0] is False
    ok, message = build(lambda positions: 'Windows said no').system_arrange()
    assert ok is False and message == 'Windows said no'
