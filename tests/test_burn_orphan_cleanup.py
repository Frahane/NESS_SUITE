import os
import sqlite3
import time

import burn


def _old(path, seconds=3 * 86400):
    stamp = time.time() - seconds
    os.utime(path, (stamp, stamp), follow_symlinks=False)


def test_burn_orphan_cleanup_removes_only_stale_unregistered_directories(tmp_path, monkeypatch):
    root = tmp_path / 'burn'
    root.mkdir()
    monkeypatch.setattr(burn, 'BURN_STORAGE_DIR', str(root))
    stale = root / 'staleOrphanToken_123456'
    fresh = root / 'freshOrphanToken_123456'
    registered = root / 'registeredToken_123456'
    for path in (stale, fresh, registered):
        path.mkdir()
        (path / 'payload.bin').write_bytes(b'x')
    _old(stale)

    staging = root / '.api-staging'
    staging.mkdir()
    stale_stage = staging / 'stageToken_123456789'
    fresh_stage = staging / 'freshStage_123456789'
    stale_stage.mkdir(); fresh_stage.mkdir()
    _old(stale_stage)

    outside = tmp_path / 'outside'
    outside.mkdir()
    symlink = root / 'linkedToken_123456789'
    try:
        symlink.symlink_to(outside, target_is_directory=True)
    except OSError:
        symlink = None

    db = sqlite3.connect(':memory:')
    db.execute('CREATE TABLE burn_drops (public_token TEXT)')
    db.execute('INSERT INTO burn_drops VALUES (?)', ('registeredToken_123456',))

    result = burn._cleanup_orphan_burn_payloads(db, grace_seconds=86400)

    assert result['removed'] == 2
    assert not stale.exists()
    assert not stale_stage.exists()
    assert fresh.exists() and registered.exists() and fresh_stage.exists()
    assert outside.exists()
    if symlink is not None:
        assert symlink.is_symlink()
