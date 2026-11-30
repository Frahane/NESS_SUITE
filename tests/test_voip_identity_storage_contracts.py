from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_identity_storage_module_uses_compare_and_swap_for_legacy_migration():
    source = (ROOT / "static/js/voice-identity-storage.js").read_text(encoding="utf-8")
    assert 'db.transaction([IDENTITY_STORE], "readwrite")' in source
    assert 'store.get("primary")' in source
    assert 'status: "conflict"' in source
    assert 'status: "already-migrated"' in source
    assert 'store.put(replacement)' in source


def test_restore_snapshots_target_contacts_inside_the_write_transaction():
    source = (ROOT / "static/js/voice-identity-storage.js").read_text(encoding="utf-8")
    assert 'db.transaction([IDENTITY_STORE, CONTACT_STORE], "readwrite")' in source
    assert 'index(OWNER_INDEX)' in source
    assert '.getAll(IDBKeyRange.only(targetWalletId))' in source
    assert 'targetContacts: targetContacts || []' in source
    assert 'replacement.pendingRestoreId' in source


def test_rollback_is_bound_to_the_exact_pending_restore_operation():
    source = (ROOT / "static/js/voice-identity-storage.js").read_text(encoding="utf-8")
    assert 'current.pendingRestoreId !== operationId' in source
    assert 'snapshot.previousPrimary' in source
    assert 'snapshot.targetContacts' in source
    assert 'current.pendingRestoreId' in source


def test_restore_marker_is_finalized_only_for_matching_primary_identity():
    source = (ROOT / "static/js/voice-identity-storage.js").read_text(encoding="utf-8")
    assert 'current.walletId !== walletId || current.pendingRestoreId !== operationId' in source
    assert 'delete completed.pendingRestoreId' in source


def test_recovery_registration_precedes_finalize_and_secondary_refreshes_do_not_rollback():
    source = (ROOT / "static/js/voip.js").read_text(encoding="utf-8")
    commit = source[source.index("async function commitRestoredIdentity()"):source.index("async function bootstrap()")]
    assert commit.index("await registerIdentity()") < commit.index("await finalizePendingIdentityRestore()")
    assert "rollbackRestore" in commit
    assert "secondary refresh failures must not" in commit
    assert "roll back a valid local identity" in commit


def test_storage_module_is_loaded_before_voice_runtime():
    html = (ROOT / "templates/voip.html").read_text(encoding="utf-8")
    storage = html.index("voice-identity-storage.js?v=1")
    runtime = html.index("voip.js?v=44")
    assert storage < runtime
