"""Local paste authorization and focus/clipboard/activity protection, with no OS injection."""
import os
import time
from pathlib import Path
from types import SimpleNamespace
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import pytest
from PySide6.QtCore import QMimeData
from PySide6.QtWidgets import QApplication, QWidget
from mouseshare.clipboard import ClipboardSync
from mouseshare.config import Settings
from mouseshare.engine import Engine
from mouseshare.file_clipboard import STAGING_TTL, FileClipboard, staging_dir
from mouseshare.input.base import NullBackend


@pytest.fixture
def hub(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    window = QWidget()
    settings = window.settings = Settings(tmp_path)
    window.engine = Engine(settings)
    backend = window.backend = window.engine.backend = NullBackend(lambda event: True)
    backend.running = True
    focus = [123]
    backend.focus_token = lambda: focus[0]
    calls, messages = [], []
    backend.clipboard_shortcut = calls.append
    peer = SimpleNamespace(peer_id='b'*64, connected=True, peer_features=['sharing-v1', 'file-offer-v1'],
                           peer_name='Remote', send=lambda m: messages.append(m) or True)
    window.network = SimpleNamespace(session=peer, sessions={peer.peer_id: peer},
                                      peer_session=lambda key: peer if key == peer.peer_id else None)
    window.engine.session = peer
    window.engine.sessions = window.network.sessions
    window.sharing = SimpleNamespace(network=window.network, enabled=lambda kind: True,
                                     send_files=lambda *a, **kw: calls.append((a, kw)))
    mime = QMimeData()
    mime.setText('local clipboard')
    sequence = [1]
    clipboard = SimpleNamespace(mimeData=lambda: clipboard.mime, mime=mime)
    def set_mime(value):
        clipboard.mime = value
        sequence[0] += 1
    clipboard.setMimeData = set_mime
    window.clipboard_sync = ClipboardSync(window.sharing, settings, clipboard=clipboard)
    window.clipboard_sync.sequence = lambda: sequence[0]
    window.clipboard_sync.timer.stop()
    monkeypatch.setattr(QApplication, 'activeWindow', staticmethod(lambda: None))
    # Never touch the real desktop/folders from a unit test.
    monkeypatch.setattr('mouseshare.file_clipboard.paste_files_at_cursor', lambda paths: None)
    control = FileClipboard(window)
    control.timer.stop()
    yield control, peer, calls, messages, sequence, focus, app
    control.stop()
    window.clipboard_sync.stop()
    window.close()


def offer(hub):
    control, peer, *_ = hub
    control.receive(peer, dict(type='file_offer', offer='a'*32, names=['demo.txt'], count=1))


def test_offer_only_sends_metadata_and_native_paste_is_opt_in(hub, tmp_path):
    control, peer, calls, messages, sequence, _, _ = hub
    control.offer_files([tmp_path / 'demo.txt'])
    assert not calls
    assert messages[0] == dict(type='file_offer', offer=control.local['id'], count=1, names=['demo.txt'])
    assert sequence == [1]
    offer(hub)
    assert control.backend.native_file_paste_ready
    control.window.settings.set(native_file_paste=False)
    control.tick()
    assert not control.backend.native_file_paste_ready
    control.action('paste')
    assert any(m['type'] == 'file_request' for m in messages)


@pytest.mark.parametrize('change', ['none', 'focus', 'activity', 'clipboard', 'flow'])
def test_matching_request_pastes_only_into_unchanged_original_context(hub, change, tmp_path):
    control, peer, calls, messages, sequence, focus, app = hub
    offer(hub)
    control.action('paste')
    request = next(m for m in messages if m['type'] == 'file_request')
    assert not control.claim('c'*64, request['offer'], request['request'])
    assert control.claim(peer.peer_id, request['offer'], request['request'])
    assert not control.claim(peer.peer_id, request['offer'], request['request'])
    if change == 'focus':
        focus[0] = 456
    elif change == 'activity':
        control.engine.activity_counter += 1
    elif change == 'clipboard':
        sequence[0] += 1
    elif change == 'flow':
        control.engine.flow = 'c'*32
    control.transfer(dict(type='transfer', status='complete', direction='receive', request=request['request'],
                          offer=request['offer'], peer=peer.peer_id, paths=[str(tmp_path / 'demo.txt')]))
    from PySide6.QtTest import QTest
    QTest.qWait(140)
    app.processEvents()
    assert calls == (['paste'] if change == 'none' else [])
    assert sequence[0] == (2 if change in {'none', 'clipboard'} else 1)


def test_local_copy_revokes_native_offer_and_changed_source_rejects_request(hub, tmp_path):
    control, peer, calls, messages, sequence, *_ = hub
    offer(hub)
    sequence[0] += 1
    control.tick()
    assert not control.backend.native_file_paste_ready
    control.offer_files([tmp_path / 'demo.txt'])
    token = control.local['id']
    sequence[0] += 1
    control.receive(peer, dict(type='file_request', offer=token, request='d'*32))
    assert not calls and any(m['type'] == 'file_error' for m in messages)


def test_shared_hotkey_does_not_drop_capture_and_paste_shortcut_uses_platform_modifier():
    backend = NullBackend(lambda event: events.append(event) or True)
    events = []
    backend.capture(True)
    backend.sharing_shortcuts_enabled = True
    for key in [224, 226, 225, 25]:
        backend.physical(dict(type='key', key=key, down=True))
    assert events[-1] == dict(type='command', action='share_paste') and backend.captured
    backend.copy_modifier = {227, 231}
    backend.clipboard_shortcut('paste')
    assert not backend.injected_keys and backend.captured


def test_three_computer_paste_uses_latest_offer_even_when_controller_is_an_older_source(hub):
    control, peer, calls, messages, sequence, *_ = hub
    offer(hub)
    newer = SimpleNamespace(peer_id='c'*64, connected=True, peer_name='Third computer',
                            peer_features=peer.peer_features, send=lambda m: messages.append(m) or True)
    control.window.network.sessions[newer.peer_id] = newer
    control.window.network.peer_session = control.window.network.sessions.get
    control.receive(newer, dict(type='file_offer', offer='c'*32, names=['newer.txt'], count=1))
    assert control.engine.session is peer
    control.action('paste')
    request = next(m for m in reversed(messages) if m['type'] == 'file_request')
    assert request['offer'] == 'c'*32


def test_legacy_prefetch_setting_never_starts_an_automatic_transfer(hub, tmp_path):
    """预先接收已移除：旧配置残留时收到 offer 也只同步元数据，文件仍按需取回。"""
    control, peer, calls, messages, *_ = hub
    control.window.settings.set(file_clipboard_prefetch=True)
    offer(hub)
    assert not any(m['type'] == 'file_request' for m in messages)
    assert not calls and not control.pending
    control.action('paste')
    request = next(m for m in messages if m['type'] == 'file_request')
    authorization = control.claim(peer.peer_id, request['offer'], request['request'])
    assert authorization == dict(destination=str(staging_dir(tmp_path)), max_bytes=100*1024**3)


def test_explicit_folder_is_local_and_bound_to_one_transfer(hub, tmp_path):
    control, peer, calls, messages, *_ = hub
    offer(hub)
    control.action('paste', destination=tmp_path)
    request = next(m for m in messages if m['type'] == 'file_request')
    assert not control.claim('c'*64, request['offer'], request['request'])
    assert control.claim(peer.peer_id, request['offer'], request['request'])['destination'] == str(tmp_path.resolve())
    assert not control.claim(peer.peer_id, request['offer'], request['request'])
    control.transfer(dict(request=request['request'], peer=peer.peer_id, offer=request['offer'],
                          direction='receive', status='complete', paths=[str(tmp_path/'file')]))
    assert not calls and not control.sync.clipboard.mime.hasUrls()


def test_three_key_alias_and_altgr_character_are_distinct():
    events = []
    backend = NullBackend(events.append)
    backend.sharing_shortcuts_enabled = True
    for key in (224, 226, 25):
        backend.physical(dict(type='key', key=key, down=True))
    assert events[-1] == dict(type='command', action='share_paste')
    backend = NullBackend(events.append)
    backend.sharing_shortcuts_enabled = True
    for key in (224, 230, 25):
        backend.physical(dict(type='key', key=key, down=True))
    assert events[-1] == dict(type='key', key=25, down=True)


def test_paste_stages_into_hidden_dir_and_cleans_up(hub, tmp_path):
    control, peer, calls, messages, sequence, _, _ = hub
    offer(hub)
    control.action('paste')
    request = next(m for m in messages if m['type'] == 'file_request')
    auth = control.claim(peer.peer_id, request['offer'], request['request'])
    assert auth['max_bytes'] == 100 * 1024**3
    assert Path(auth['destination']).resolve() == staging_dir(tmp_path).resolve()
    assert auth['destination'] != str(tmp_path.resolve())
    staged = staging_dir(tmp_path) / 'demo.txt'
    staged.write_text('staged paste payload')
    control.transfer(dict(request=request['request'], peer=peer.peer_id, offer=request['offer'],
                          direction='receive', status='complete', paths=[str(staged)]))
    assert str(staged.resolve()) in control.staged
    assert staged.exists()
    control._cleanup_staged(now=time.monotonic() + STAGING_TTL + 1)
    assert not staged.exists()
    assert not control.staged


def test_cleanup_only_removes_paths_inside_staging_root(hub, tmp_path):
    control, peer, *_ = hub
    outside = tmp_path / 'keep.txt'
    outside.write_text('do not delete')
    control._stage_paths([str(outside), str(staging_dir(tmp_path) / 'demo.txt')])
    assert str(outside.resolve()) not in control.staged
    control._cleanup_staged(force=True)
    assert outside.exists()


def test_stop_forces_staging_cleanup(hub, tmp_path):
    control, peer, *_ = hub
    staged = staging_dir(tmp_path) / 'demo.txt'
    staged.write_text('forced cleanup')
    control._stage_paths([str(staged)])
    control.stop()
    assert not staged.exists()
    assert not control.staged


def test_clipboard_change_cleans_staged_files_on_tick(hub, tmp_path):
    control, peer, calls, messages, sequence, _, _ = hub
    offer(hub)
    control.action('paste')
    request = next(m for m in messages if m['type'] == 'file_request')
    control.claim(peer.peer_id, request['offer'], request['request'])
    staged = staging_dir(tmp_path) / 'demo.txt'
    staged.write_text('payload')
    control.transfer(dict(request=request['request'], peer=peer.peer_id, offer=request['offer'],
                          direction='receive', status='complete', paths=[str(staged)]))
    assert str(staged.resolve()) in control.staged
    sequence[0] += 1  # 用户随后复制了别的内容
    control.tick()
    assert not staged.exists()
    assert not control.staged


def test_second_paste_never_keeps_stale_files_that_force_numbered_names(hub, tmp_path, monkeypatch):
    monkeypatch.setattr('mouseshare.file_clipboard.activate_window_at_cursor', lambda: False)
    control, peer, calls, messages, *_ = hub
    offer(hub)
    control.action('paste')
    request = next(m for m in messages if m['type'] == 'file_request')
    control.claim(peer.peer_id, request['offer'], request['request'])
    staged = staging_dir(tmp_path) / 'demo.txt'
    staged.write_text('first attempt that never pasted')
    control.transfer(dict(request=request['request'], peer=peer.peer_id, offer=request['offer'],
                          direction='receive', status='complete', paths=[str(staged)]))
    assert staged.exists()
    control.action('paste')  # 用户再按一次 Ctrl+V
    second = next(m for m in reversed(messages) if m['type'] == 'file_request')
    control.claim(peer.peer_id, second['offer'], second['request'])
    assert not staged.exists(), '旧中转文件必须清掉，否则接收端会改名成 demo（1）'
    assert not control.staged


def test_paste_cleans_staging_shortly_after_injection(hub, tmp_path, monkeypatch):
    from PySide6.QtTest import QTest
    monkeypatch.setattr('mouseshare.file_clipboard.activate_window_at_cursor', lambda: False)
    monkeypatch.setattr('mouseshare.file_clipboard.PASTE_CLEANUP_MS', 20)
    control, peer, calls, messages, _, _, app = hub
    offer(hub)
    control.action('paste')
    request = next(m for m in messages if m['type'] == 'file_request')
    control.claim(peer.peer_id, request['offer'], request['request'])
    staged = staging_dir(tmp_path) / 'demo.txt'
    staged.write_text('payload')
    control.transfer(dict(request=request['request'], peer=peer.peer_id, offer=request['offer'],
                          direction='receive', status='complete', paths=[str(staged)]))
    QTest.qWait(250)
    app.processEvents()
    assert calls == ['paste']
    assert not staged.exists() and not control.staged


def test_activating_window_under_cursor_refreshes_focus_snapshot(hub, tmp_path, monkeypatch):
    from PySide6.QtTest import QTest
    control, peer, calls, messages, _, focus, app = hub
    def activate():
        focus[0] = 999  # 激活落点窗口后系统焦点必然变化
        return True
    monkeypatch.setattr('mouseshare.file_clipboard.activate_window_at_cursor', activate)
    offer(hub)
    control.action('paste')
    request = next(m for m in messages if m['type'] == 'file_request')
    control.claim(peer.peer_id, request['offer'], request['request'])
    staged = staging_dir(tmp_path) / 'demo.txt'
    staged.write_text('payload')
    control.transfer(dict(request=request['request'], peer=peer.peer_id, offer=request['offer'],
                          direction='receive', status='complete', paths=[str(staged)]))
    QTest.qWait(140)
    app.processEvents()
    assert calls == ['paste'], '焦点快照必须跟随落点窗口刷新，否则粘贴会被 unchanged() 拦掉'


def test_paste_lands_in_folder_under_cursor_without_native_shortcut(hub, tmp_path, monkeypatch):
    """The reported bug: files landed in paste-staging then disappeared."""
    from PySide6.QtTest import QTest
    destination = tmp_path / 'Desktop'
    destination.mkdir()
    from mouseshare.paste_target import copy_into
    monkeypatch.setattr('mouseshare.file_clipboard.paste_files_at_cursor',
                        lambda paths: (destination, copy_into(paths, destination)))
    control, peer, calls, messages, sequence, _, app = hub
    offer(hub)
    control.action('paste')
    request = next(m for m in messages if m['type'] == 'file_request')
    control.claim(peer.peer_id, request['offer'], request['request'])
    staged = staging_dir(tmp_path) / 'demo.txt'
    staged.write_text('payload')
    control.transfer(dict(request=request['request'], peer=peer.peer_id, offer=request['offer'],
                          direction='receive', status='complete', paths=[str(staged)]))
    assert calls == [], '直接投递时不应再注入 Ctrl+V'
    assert sequence[0] == 1, '直接投递时不应改写系统剪贴板'
    assert (destination / 'demo.txt').read_text() == 'payload'
    assert str(staged.resolve()) in control.staged
    QTest.qWait(30)
    app.processEvents()
    assert staged.exists(), '清理定时器未到时不应提前删除'
    monkeypatch.setattr('mouseshare.file_clipboard.PASTE_CLEANUP_MS', 0)
    control._cleanup_staged(force=True, ignore_clipboard=True)
    assert not staged.exists() and not control.staged


def test_direct_delivery_falls_back_to_native_paste_when_no_folder(hub, tmp_path, monkeypatch):
    from PySide6.QtTest import QTest
    monkeypatch.setattr('mouseshare.file_clipboard.paste_files_at_cursor', lambda paths: None)
    control, peer, calls, messages, _, _, app = hub
    offer(hub)
    control.action('paste')
    request = next(m for m in messages if m['type'] == 'file_request')
    control.claim(peer.peer_id, request['offer'], request['request'])
    staged = staging_dir(tmp_path) / 'demo.txt'
    staged.write_text('payload')
    control.transfer(dict(request=request['request'], peer=peer.peer_id, offer=request['offer'],
                          direction='receive', status='complete', paths=[str(staged)]))
    QTest.qWait(140)
    app.processEvents()
    assert calls == ['paste']


def test_copy_into_avoids_overwriting_and_numbers_conflicts(tmp_path):
    from mouseshare.paste_target import copy_into
    destination = tmp_path / 'Desktop'
    destination.mkdir()
    (destination / 'demo.txt').write_text('existing')
    source = tmp_path / 'demo.txt'
    source.write_text('incoming')
    folder = tmp_path / 'folder'
    folder.mkdir()
    (folder / 'inner.txt').write_text('inner')
    copied = copy_into([str(source), str(folder)], destination)
    assert (destination / 'demo.txt').read_text() == 'existing'
    assert (destination / 'demo (1).txt').read_text() == 'incoming'
    assert (destination / 'folder' / 'inner.txt').read_text() == 'inner'
    assert len(copied) == 2


def _second_peer(hub):
    control, peer, calls, messages, sequence, _, _ = hub
    other_messages = []
    other = SimpleNamespace(peer_id='c'*64, connected=True,
                             peer_features=['sharing-v1', 'file-offer-v1'],
                             peer_name='Other',
                             send=lambda m: other_messages.append(m) or True)
    control.window.network.sessions[other.peer_id] = other
    control.window.network.peer_session = lambda key: {peer.peer_id: peer,
                                                       other.peer_id: other}.get(key)
    return other, other_messages


def test_exact_offer_claim_ignores_a_newer_offer_from_another_peer(hub):
    """A hub receiving a drag must request bytes from the dragging machine."""
    control, peer, calls, messages, sequence, _, _ = hub
    other, _ = _second_peer(hub)
    control.receive(peer, dict(type='file_offer', offer='a'*32, names=['a.txt'], count=1))
    control.receive(other, dict(type='file_offer', offer='b'*32, names=['b.txt'], count=1))
    assert control.choose_offer()['id'] == 'b'*32
    control.action('paste', offer='a'*32, session=peer)
    request = next(m for m in messages if m['type'] == 'file_request')
    assert request['offer'] == 'a'*32
    assert control.claim(peer.peer_id, 'a'*32, request['request'])
    assert not control.claim(other.peer_id, 'a'*32, request['request'])


def test_session_bound_paste_stays_on_the_announcing_peer(hub):
    control, peer, calls, messages, sequence, _, _ = hub
    other, other_messages = _second_peer(hub)
    control.receive(peer, dict(type='file_offer', offer='a'*32, names=['a.txt'], count=1))
    control.receive(other, dict(type='file_offer', offer='b'*32, names=['b.txt'], count=1))
    control.action('paste', session=peer)
    request = next(m for m in messages if m['type'] == 'file_request')
    assert request['offer'] == 'a'*32
    assert not [m for m in other_messages if m['type'] == 'file_request']


def test_targeted_offer_notifies_only_the_drag_destination(hub, tmp_path):
    control, peer, calls, messages, sequence, _, _ = hub
    other, other_messages = _second_peer(hub)
    offer_id = control.offer_files([tmp_path/'demo.txt'], sessions=[peer])
    assert offer_id == control.local['id']
    assert [m['type'] for m in messages if m['type'] == 'file_offer'] == ['file_offer']
    assert not [m for m in other_messages if m['type'] == 'file_offer']


def _complete(hub, drop, tmp_path):
    """Drive a paste through the file_request/transfer path with a release snapshot."""
    control, peer, calls, messages, sequence, focus, app = hub
    offer(hub)
    source = tmp_path / 'demo.txt'
    source.write_text('hello', encoding='utf-8')
    control.action('paste', drop=drop)
    request = next(m for m in messages if m['type'] == 'file_request')
    assert control.pending[request['request']]['drop'] == drop
    assert control.claim(peer.peer_id, request['offer'], request['request'])
    focus[0] = 999  # a remote pointer always changes the focus/activity snapshot
    event = dict(type='transfer', direction='receive', status='complete',
                 request=request['request'], peer=peer.peer_id, offer=request['offer'],
                 paths=[str(source)], detail='')
    control.transfer(event)
    return source


def test_drag_snapshot_delivers_into_the_release_folder_despite_changed_context(hub, tmp_path):
    control, peer, calls, messages, sequence, focus, app = hub
    folder = tmp_path / 'Projects'
    folder.mkdir()
    _complete(hub, dict(platform='darwin', kind='finder_window', folder=str(folder)), tmp_path)
    assert (folder / 'demo.txt').read_text(encoding='utf-8') == 'hello'
    assert 'paste' not in calls, 'a captured folder bypasses the native paste chord'


def test_drag_snapshot_forces_finder_paste_when_ax_document_is_hidden(hub, tmp_path, monkeypatch):
    control, peer, calls, messages, sequence, focus, app = hub
    drop = dict(platform='darwin', kind='finder_window', folder=None,
                window_number=42, pid=379, bounds=(100, 100, 800, 600))
    raised = []
    monkeypatch.setattr('mouseshare.file_clipboard.raise_finder_window',
                        lambda target: raised.append(target) or True)
    timers = []
    monkeypatch.setattr('mouseshare.file_clipboard.QTimer.singleShot',
                       lambda ms, fn: timers.append(fn))
    _complete(hub, drop, tmp_path)
    assert raised == [drop]
    assert timers, 'the native paste hop must still be armed'
    timers[0]()
    assert 'paste' in calls, 'unchanged() must not veto a cross-screen drop'


def test_drag_offer_survives_the_source_clipboard_changing(hub, tmp_path):
    """OLE ends the local drag by publishing CF_HDROP; that must not retract the offer."""
    control, peer, calls, messages, sequence, focus, app = hub
    source = tmp_path / 'demo.txt'
    source.write_text('hello', encoding='utf-8')
    offer_id = control.offer_files([source], sessions=[peer], drag=True)
    assert offer_id and control.local['drag']
    sequence[0] += 1
    control.content_changed([], sequence[0])
    control.tick()
    assert control.local and control.local['id'] == offer_id
    control.receive(peer, dict(type='file_request', offer=offer_id, request='r'*32))
    assert any(kw.get('request') == 'r'*32 for a, kw in calls if isinstance(kw, dict) and 'request' in kw)
    assert not any(m.get('type') == 'file_error' for m in messages)


def test_plain_offer_is_still_invalidated_by_a_local_copy(hub, tmp_path):
    control, peer, calls, messages, sequence, focus, app = hub
    source = tmp_path / 'demo.txt'
    source.write_text('hello', encoding='utf-8')
    control.offer_files([source])
    sequence[0] += 1
    control.tick()
    assert control.local is None
