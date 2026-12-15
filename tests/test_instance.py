import os
import subprocess
import sys

import mouseshare.instance as instance
from mouseshare.instance import alive, claim, discard, lock_file, owner, release


def test_the_lock_lives_in_the_app_data_directory(tmp_path, monkeypatch):
    monkeypatch.setattr(instance, "data_dir", lambda: tmp_path)
    assert lock_file("MouseShare-kiwi") == tmp_path / "instance-MouseShare-kiwi.lock"


def test_only_one_copy_claims_the_lock(tmp_path):
    path = tmp_path / "instance.lock"
    assert claim(path)
    assert not claim(path)


def test_absent_and_stale_locks_report_no_owner(tmp_path):
    path = tmp_path / "instance.lock"
    assert owner(path) is None
    path.write_text("not-a-pid")
    assert owner(path) is None
    path.write_text("999999")
    assert owner(path) is None


def test_a_live_copy_is_reported_as_the_owner(tmp_path):
    path = tmp_path / "instance.lock"
    path.write_text(str(os.getppid()))
    assert owner(path) == os.getppid()


def test_release_drops_only_its_own_lock(tmp_path):
    path = tmp_path / "instance.lock"
    path.write_text(str(os.getpid()))
    release(path)
    assert not path.exists()
    path.write_text(str(os.getppid()))
    release(path)
    assert path.exists()
    discard(path)
    assert not path.exists()


def test_a_second_copy_recovers_a_lock_left_by_a_crash(tmp_path):
    path = tmp_path / "instance.lock"
    path.write_text("999999")
    assert not claim(path)
    discard(path)
    assert claim(path)


def test_a_finished_process_is_not_alive():
    finished = subprocess.Popen([sys.executable, "-c", "pass"])
    finished.wait()
    assert not alive(finished.pid)


def test_the_probe_never_signals_the_console(monkeypatch):
    """os.kill(pid, 0) means CTRL_C_EVENT on Windows: it would interrupt every
    process sharing the console instead of testing the pid."""
    used = []
    monkeypatch.setattr(os, "kill", lambda pid, sig: used.append((pid, sig)))
    assert alive(os.getpid())
    if sys.platform == "win32":
        assert not used


def test_pid_exists_reports_false_for_a_dead_pid():
    """The authoritative lookup backing EPERM confirmation must reject a dead pid."""
    if sys.platform == "win32":
        return
    assert instance._pid_exists(999999) is False


def test_pid_exists_reports_true_for_a_live_pid():
    if sys.platform == "win32":
        return
    assert instance._pid_exists(os.getpid()) is True


def test_owner_ignores_a_recycled_pid(tmp_path, monkeypatch):
    """The real bug: a stale lock points at an unrelated process reusing the pid.

    In the wild a dead MouseShare lock (pid 467) was recycled by ctkahp.b.
    kill(pid,0) says alive, but the image path no longer matches MouseShare,
    so owner() must treat the lock as stale instead of deadlocking startup.
    """
    path = tmp_path / "instance.lock"
    path.write_text("424242|/Applications/MouseShare.app/Contents/MacOS/MouseShare")
    monkeypatch.setattr(instance, "alive", lambda pid: True)  # pid is "alive"...
    monkeypatch.setattr(
        instance, "_proc_path", lambda pid: "/System/Library/Frameworks/ctkahp.b"
    )  # ...but it is a different process now
    assert owner(path) is None, "a recycled pid must not count as our owner"


def test_owner_accepts_a_live_matching_lock(tmp_path, monkeypatch):
    """A genuine live owner with a matching image path is still recognised."""
    path = tmp_path / "instance.lock"
    image = "/Applications/MouseShare.app/Contents/MacOS/MouseShare"
    path.write_text(f"424242|{image}")
    monkeypatch.setattr(instance, "alive", lambda pid: True)
    monkeypatch.setattr(instance, "_proc_path", lambda pid: image)
    assert owner(path) == 424242


def test_claim_writes_pid_and_identity(tmp_path):
    """New locks carry the image path so pid reuse can be detected later."""
    path = tmp_path / "instance.lock"
    assert claim(path)
    pid, image = instance._parse_lock(path)
    assert pid == os.getpid()
    assert image  # identity recorded
    release(path)
    assert not path.exists()


def test_release_handles_both_lock_formats(tmp_path):
    """release() must still work with the legacy pid-only format."""
    path = tmp_path / "instance.lock"
    path.write_text(str(os.getpid()))
    release(path)
    assert not path.exists()
