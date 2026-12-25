"""Shared-audio roles: per-computer input/output/local assignment."""
import os
from types import SimpleNamespace

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import pytest
from PySide6.QtWidgets import QApplication, QWidget

from mouseshare.audio import ROLES, AudioShare, capability, valid_role
from mouseshare.audio_ui import AudioPanel
from mouseshare.config import Settings
from mouseshare.protocol import valid_input

A, B = 'a' * 64, 'b' * 64


@pytest.fixture
def rig(tmp_path):
    app = QApplication.instance() or QApplication([])
    window = QWidget()
    window.settings = Settings(tmp_path)
    window.identity = SimpleNamespace(id=A)
    messages = []
    peer = SimpleNamespace(peer_id=B, peer_name='Windows 台式机', connected=True,
                           send=lambda m: messages.append(m) or True)
    window.network = SimpleNamespace(sessions={B: peer}, peer_session=lambda key: peer if key == B else None)
    share = AudioShare(window)
    window.audio_share = share
    panel = AudioPanel(window)
    window.audio_panel = panel
    yield SimpleNamespace(window=window, share=share, panel=panel, peer=peer,
                          messages=messages, app=app)
    window.close()


def test_protocol_accepts_only_well_formed_roles():
    assert valid_input(dict(type='audio_role', role='input', target=A))
    assert valid_input(dict(type='audio_role', role='local', target=B))
    for bad in [dict(type='audio_role', role='speaker', target=A),
                dict(type='audio_role', role='input', target='short'),
                dict(type='audio_role', target=A)]:
        assert not valid_input(bad)


def test_roles_are_limited_to_the_documented_set():
    assert ROLES == ('off', 'input', 'output', 'local')
    assert valid_role('output') and not valid_role('speaker')
    assert '未接入' in capability() or '待接入' in capability()


def test_local_role_persists_and_is_announced(rig):
    rig.panel.local.setCurrentIndex(rig.panel.local.findData('input'))
    assert rig.share.local_role == 'input'
    assert rig.window.settings.get('audio_role') == 'input'
    assert any(m.get('type') == 'audio_role' and m['role'] == 'input' and m['target'] == A
               for m in rig.messages)


def test_assigning_a_peer_role_sends_it_to_that_computer(rig):
    rig.panel.refresh()
    assert B in rig.panel.rows
    combo = rig.panel.rows[B][1]
    combo.setCurrentIndex(combo.findData('output'))
    assert rig.share.peer_role(B) == 'output'
    assert rig.window.settings.get('audio_peer_roles')[B] == 'output'
    assert any(m.get('type') == 'audio_role' and m['role'] == 'output' and m['target'] == B
               for m in rig.messages)


def test_remote_role_change_updates_this_computer(rig):
    rig.share.handle_event(dict(type='control_message', session=rig.peer,
                                message=dict(type='audio_role', role='output', target=A)))
    assert rig.share.local_role == 'output'
    assert rig.panel.local.currentData() == 'output'
    assert rig.window.settings.get('audio_role') == 'output'


def test_status_reports_missing_transport_honestly(rig):
    rig.panel.enabled.setChecked(True)
    assert '共享音频' in rig.panel.status.text() or '后端' in rig.panel.status.text()
    assert not rig.share.transport.available()
