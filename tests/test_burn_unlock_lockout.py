import os
from pathlib import Path

import burn


def test_unlock_state_is_private_and_survives_atomic_replace(tmp_path, monkeypatch):
    target = tmp_path / "data" / "burn_unlock_locks.json"
    target.parent.mkdir(mode=0o700)
    os.chmod(target.parent, 0o700)
    monkeypatch.setattr(burn, "_UNLOCK_LOCK_PATH", target)

    assert burn._unlock_register_failure("drop:127.0.0.1") == 0
    assert burn._unlock_register_failure("drop:127.0.0.1") == 0
    assert burn._unlock_register_failure("drop:127.0.0.1") == burn._UNLOCK_BASE_LOCK_SEC
    assert target.exists()
    assert target.stat().st_mode & 0o777 == 0o600
    assert burn._unlock_lockout_remaining("drop:127.0.0.1") > 0


def test_corrupt_or_permissive_lockout_state_fails_closed(tmp_path, monkeypatch):
    target = tmp_path / "burn_unlock_locks.json"
    target.write_text("not-json", encoding="utf-8")
    os.chmod(target, 0o600)
    monkeypatch.setattr(burn, "_UNLOCK_LOCK_PATH", target)
    assert burn._unlock_lockout_remaining("drop:127.0.0.1") == -1
    assert burn._unlock_register_failure("drop:127.0.0.1") == -1

    target.write_text("{}", encoding="utf-8")
    os.chmod(target, 0o644)
    assert burn._unlock_lockout_remaining("drop:127.0.0.1") == -1


def test_lockout_state_does_not_follow_symlinks(tmp_path, monkeypatch):
    target = tmp_path / "burn_unlock_locks.json"
    secret = tmp_path / "outside.json"
    secret.write_text("{}", encoding="utf-8")
    target.symlink_to(secret)
    monkeypatch.setattr(burn, "_UNLOCK_LOCK_PATH", target)
    assert burn._unlock_lockout_remaining("drop:127.0.0.1") == -1
    assert burn._unlock_register_failure("drop:127.0.0.1") == -1


def test_failed_lockout_write_blocks_password_attempt(tmp_path, monkeypatch):
    target = tmp_path / "burn_unlock_locks.json"
    monkeypatch.setattr(burn, "_UNLOCK_LOCK_PATH", target)
    monkeypatch.setattr(burn, "_unlock_save_state", lambda _state: False)
    assert burn._unlock_register_failure("drop:127.0.0.1") == -1
