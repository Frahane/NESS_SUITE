from datetime import datetime, timedelta, timezone
import sqlite3

from payment_intents import ensure_payment_intent_ledger, cleanup_payment_intent_records


def _db():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE payment_intents (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        intent_id TEXT UNIQUE NOT NULL,
        plan TEXT NOT NULL,
        amount_nch REAL NOT NULL,
        pay_address TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending',
        tx_hash TEXT,
        mailbox_id INTEGER,
        created_at TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        verified_at TEXT,
        product TEXT NOT NULL DEFAULT 'mail',
        wallet_id TEXT,
        derivation_branch INTEGER,
        derivation_index INTEGER,
        address_source TEXT NOT NULL DEFAULT 'legacy',
        chain_genesis_hash TEXT
    )""")
    db.execute("""CREATE TABLE nch_address_allocator (
        wallet_id TEXT NOT NULL,
        branch INTEGER NOT NULL,
        derivation_index INTEGER NOT NULL,
        address TEXT NOT NULL UNIQUE,
        intent_id TEXT NOT NULL UNIQUE,
        created_at TEXT NOT NULL,
        PRIMARY KEY(wallet_id,branch,derivation_index)
    )""")
    return db


def test_ledger_backfills_complete_intent_and_marks_old_allocator_only_rows_incomplete():
    db = _db()
    created = "2026-12-05T14:11:33+00:00"
    expires = "2026-12-05T14:26:33+00:00"
    db.execute("""INSERT INTO payment_intents
        (intent_id,product,plan,amount_nch,pay_address,status,created_at,expires_at,
         wallet_id,derivation_branch,derivation_index,address_source)
        VALUES('complete-1','mail','day',900,'address-complete','pending',?,?,'wallet',0,8,'xpub')""",
        (created, expires))
    db.execute("INSERT INTO nch_address_allocator VALUES('wallet',0,7,'address-legacy','legacy-1',?)", (created,))
    db.commit()

    ensure_payment_intent_ledger(db)
    rows = {row["intent_id"]: row for row in db.execute("SELECT * FROM payment_intent_ledger")}

    assert rows["complete-1"]["ledger_state"] == "complete"
    assert rows["complete-1"]["amount_nch"] == 900
    assert rows["complete-1"]["plan"] == "day"
    assert rows["legacy-1"]["ledger_state"] == "legacy_incomplete"
    assert rows["legacy-1"]["pay_address"] == "address-legacy"
    assert rows["legacy-1"]["amount_nch"] is None
    assert rows["legacy-1"]["plan"] == "unknown"
    db.close()


def test_expired_pending_intents_are_retained_then_archived_after_90_days():
    db = _db()
    created = datetime(2026, 12, 1, tzinfo=timezone.utc)
    expires = created + timedelta(minutes=15)
    db.execute("""INSERT INTO payment_intents
        (intent_id,product,plan,amount_nch,pay_address,status,created_at,expires_at,
         wallet_id,derivation_branch,derivation_index,address_source)
        VALUES('intent-expired','mail','flash',80,'address-1','pending',?,?,'wallet',0,2,'xpub')""",
        (created.isoformat(), expires.isoformat()))
    db.commit()
    ensure_payment_intent_ledger(db)

    expired, purged = cleanup_payment_intent_records(
        db, now=created + timedelta(hours=2), retention_days=90
    )
    db.commit()
    assert (expired, purged) == (1, 0)
    operational = db.execute("SELECT status FROM payment_intents WHERE intent_id='intent-expired'").fetchone()
    ledger = db.execute("SELECT status,ledger_state FROM payment_intent_ledger WHERE intent_id='intent-expired'").fetchone()
    assert operational["status"] == "expired"
    assert ledger["status"] == "expired"
    assert ledger["ledger_state"] == "complete"

    expired_again, purged = cleanup_payment_intent_records(
        db, now=created + timedelta(days=91), retention_days=90
    )
    db.commit()
    assert expired_again == 0
    assert purged == 1
    assert db.execute("SELECT 1 FROM payment_intents WHERE intent_id='intent-expired'").fetchone() is None
    archived = db.execute(
        "SELECT status,plan,amount_nch,pay_address,operational_purged_at "
        "FROM payment_intent_ledger WHERE intent_id='intent-expired'"
    ).fetchone()
    assert archived["status"] == "expired"
    assert archived["plan"] == "flash"
    assert archived["amount_nch"] == 80
    assert archived["pay_address"] == "address-1"
    assert archived["operational_purged_at"]
    db.close()


def test_update_trigger_keeps_settlement_state_synchronized_in_ledger():
    db = _db()
    created = "2026-12-05T14:11:33+00:00"
    expires = "2026-12-05T14:26:33+00:00"
    db.execute("""INSERT INTO payment_intents
        (intent_id,product,plan,amount_nch,pay_address,status,created_at,expires_at,
         wallet_id,derivation_branch,derivation_index,address_source)
        VALUES('intent-paid','mail','day',900,'address-paid','pending',?,?,'wallet',0,9,'xpub')""",
        (created, expires))
    db.commit()
    ensure_payment_intent_ledger(db)
    db.execute("UPDATE payment_intents SET status='paid',tx_hash=?,verified_at=? WHERE intent_id='intent-paid'", ('a'*64, created))
    ledger = db.execute("SELECT status,tx_hash FROM payment_intent_ledger WHERE intent_id='intent-paid'").fetchone()
    assert ledger["status"] == "paid"
    assert ledger["tx_hash"] == "a" * 64
    db.close()


def test_historical_intent_state_requires_manual_review_and_never_fabricates_details():
    from payment_intents import payment_intent_history_failure
    db = _db()
    created = "2026-12-05T14:11:33+00:00"
    db.execute("INSERT INTO nch_address_allocator VALUES('wallet',0,7,'old-address','old-intent',?)", (created,))
    db.commit()
    ensure_payment_intent_ledger(db)

    failure = payment_intent_history_failure(db, "old-intent", "mail")
    assert failure is not None
    body, status = failure
    assert status == 410
    assert body["error"] == "legacy_payment_intent_metadata_missing"
    assert body["recovery_required"] is True
    assert "Do not send another payment" in body["message"]
    # The lookup response must not disclose a guessed plan, amount or address.
    assert "amount_nch" not in body
    assert "pay_address" not in body
    db.close()



def test_ledger_fast_path_repairs_allocator_rows_added_after_initialization():
    db = _db()
    ensure_payment_intent_ledger(db)
    db.execute(
        "INSERT INTO nch_address_allocator VALUES('wallet',0,12,'address-late','late-allocator-only',?)",
        ("2026-12-06T00:00:00+00:00",),
    )
    db.commit()

    # Existing table and triggers must not cause the startup fast path to skip
    # a newly discovered allocator-only row after a partial/manual restore.
    ensure_payment_intent_ledger(db)
    row = db.execute(
        "SELECT ledger_state, pay_address, amount_nch FROM payment_intent_ledger WHERE intent_id='late-allocator-only'"
    ).fetchone()
    assert row is not None
    assert row["ledger_state"] == "legacy_incomplete"
    assert row["pay_address"] == "address-late"
    assert row["amount_nch"] is None
    db.close()


def test_ledger_migration_blocks_allocator_address_conflicts():
    from payment_intents import PaymentIntentError
    db = _db()
    created = "2026-12-05T14:11:33+00:00"
    expires = "2026-12-05T14:26:33+00:00"
    db.execute("""INSERT INTO payment_intents
        (intent_id,product,plan,amount_nch,pay_address,status,created_at,expires_at,
         wallet_id,derivation_branch,derivation_index,address_source)
        VALUES('conflict-intent','mail','flash',80,'address-original','pending',?,?,'wallet',0,7,'xpub')""",
        (created, expires))
    db.execute("INSERT INTO nch_address_allocator VALUES('wallet',0,7,'address-original','conflict-intent',?)", (created,))
    db.commit()
    ensure_payment_intent_ledger(db)

    db.execute("UPDATE nch_address_allocator SET address='address-tampered' WHERE intent_id='conflict-intent'")
    db.commit()
    try:
        ensure_payment_intent_ledger(db)
    except PaymentIntentError as exc:
        assert exc.code == "payment_ledger_allocator_conflict"
    else:
        raise AssertionError("conflicting xPub allocator/ledger binding must block")
    db.close()


def test_legacy_incomplete_ledger_can_be_completed_only_from_matching_operational_row():
    db = _db()
    created = "2026-12-05T14:11:33+00:00"
    expires = "2026-12-05T14:26:33+00:00"
    db.execute("INSERT INTO nch_address_allocator VALUES('wallet',0,7,'restored-address','restored-intent',?)", (created,))
    db.commit()
    ensure_payment_intent_ledger(db)
    before = db.execute(
        "SELECT ledger_state, amount_nch FROM payment_intent_ledger WHERE intent_id='restored-intent'"
    ).fetchone()
    assert before["ledger_state"] == "legacy_incomplete"
    assert before["amount_nch"] is None

    # A verified historical snapshot can restore the exact row; the INSERT
    # trigger upgrades the incomplete marker without inferring any fields.
    db.execute("""INSERT INTO payment_intents
        (intent_id,product,plan,amount_nch,pay_address,status,created_at,expires_at,
         wallet_id,derivation_branch,derivation_index,address_source)
        VALUES('restored-intent','mail','day',900,'restored-address','expired',?,?,'wallet',0,7,'xpub')""",
        (created, expires))
    after = db.execute(
        "SELECT ledger_state, product, plan, amount_nch, status FROM payment_intent_ledger WHERE intent_id='restored-intent'"
    ).fetchone()
    assert after["ledger_state"] == "complete"
    assert after["product"] == "mail"
    assert after["plan"] == "day"
    assert after["amount_nch"] == 900
    assert after["status"] == "expired"
    db.close()
