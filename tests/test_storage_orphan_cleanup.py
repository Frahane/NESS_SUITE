import os
import sqlite3
import time

import storage


def _old(path, seconds=3 * 86400):
    stamp = time.time() - seconds
    os.utime(path, (stamp, stamp), follow_symlinks=False)


def test_local_storage_orphan_cleanup_respects_registered_and_recent_dirs(tmp_path, monkeypatch):
    root = tmp_path / 'storage'
    root.mkdir()
    monkeypatch.setattr(storage, 'STORAGE_DIR', str(root))
    monkeypatch.setattr(storage, 'STORAGE_BACKEND', 'local')
    stale = root / 'staleStorageToken_123456'
    fresh = root / 'freshStorageToken_123456'
    registered = root / 'registeredStorageToken_123456'
    for path in (stale, fresh, registered):
        path.mkdir()
        (path / 'payload.bin').write_bytes(b'x')
    _old(stale)
    db = sqlite3.connect(':memory:')
    db.execute('CREATE TABLE storage_objects (public_token TEXT)')
    db.execute('INSERT INTO storage_objects VALUES (?)', ('registeredStorageToken_123456',))

    result = storage._cleanup_orphan_local_storage_dirs(db, grace_seconds=86400)

    assert result['removed'] == 1
    assert not stale.exists()
    assert fresh.exists() and registered.exists()


def test_ipfs_backend_never_unpins_or_deletes_local_paths(tmp_path, monkeypatch):
    root = tmp_path / 'storage'
    root.mkdir()
    item = root / 'staleIPFSObjectToken_123456'
    item.mkdir()
    _old(item)
    monkeypatch.setattr(storage, 'STORAGE_DIR', str(root))
    monkeypatch.setattr(storage, 'STORAGE_BACKEND', 'ipfs')
    db = sqlite3.connect(':memory:')
    db.execute('CREATE TABLE storage_objects (public_token TEXT)')
    db.execute('INSERT INTO storage_objects VALUES (?)', (item.name,))

    result = storage._cleanup_orphan_local_storage_dirs(db)

    assert result['backend'] == 'local'
    assert result['removed'] == 0
    assert item.exists()


def test_backend_selection_is_bound_to_object_not_global_toggle(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, 'STORAGE_IPFS_API', '')
    monkeypatch.setattr(storage, 'STORAGE_BACKEND', 'local')
    assert storage._backend_for_object('local').name == 'local'
    try:
        storage._backend_for_object('ipfs')
    except RuntimeError as exc:
        assert 'STORAGE_IPFS_API' in str(exc)
    else:
        raise AssertionError('IPFS object silently fell back to local backend')


def test_ipfs_delete_is_explicitly_unsupported_without_cid_ownership():
    backend = storage.IpfsBackend.__new__(storage.IpfsBackend)
    assert backend.delete_all('any-token') is False


def test_expired_local_directories_are_reclaimed_but_active_are_preserved(tmp_path, monkeypatch):
    root = tmp_path / 'storage'
    root.mkdir()
    monkeypatch.setattr(storage, 'STORAGE_DIR', str(root))
    stale_expired = root / 'expiredLocalObjectToken_12345'
    active = root / 'activeLocalObjectToken_12345'
    for path in (stale_expired, active):
        path.mkdir()
    _old(stale_expired)
    db = sqlite3.connect(':memory:')
    db.execute('CREATE TABLE storage_objects (public_token TEXT, status TEXT)')
    db.execute("INSERT INTO storage_objects VALUES (?, 'expired')", (stale_expired.name,))
    db.execute("INSERT INTO storage_objects VALUES (?, 'active')", (active.name,))

    result = storage._cleanup_orphan_local_storage_dirs(db)

    assert result['removed'] == 1
    assert not stale_expired.exists()
    assert active.exists()


def test_storage_object_reads_require_active_unexpired_lease():
    from datetime import datetime, timezone, timedelta
    now = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
    row = {'status': 'active', 'expires_at': (now + timedelta(minutes=1)).isoformat()}
    assert storage._storage_object_live(row, now=now) is True
    row['expires_at'] = (now - timedelta(seconds=1)).isoformat()
    assert storage._storage_object_live(row, now=now) is False
    row['status'] = 'deleted'
    row['expires_at'] = (now + timedelta(days=1)).isoformat()
    assert storage._storage_object_live(row, now=now) is False
    assert storage._storage_object_live({'status': 'active', 'expires_at': 'not-a-date'}, now=now) is False
