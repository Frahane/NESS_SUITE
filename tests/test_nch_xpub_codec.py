import hashlib
import sqlite3
import pytest

from nch_xpub import XPubError, _b58decode, _decode_extended_key, ensure_schema, skycoin_address, allocate_receiving_address
from nch_xpub_vectors import WALLET_RECEIVING_ADDRESSES


def test_wallet_reference_addresses_have_skycoin_v0_base58_checksum():
    for address in WALLET_RECEIVING_ADDRESSES:
        raw = _b58decode(address)
        assert len(raw) == 25
        assert raw[20] == 0
        assert hashlib.sha256(raw[:21]).digest()[:4] == raw[21:]


def test_address_codec_rejects_uncompressed_or_wrong_length_pubkey():
    with pytest.raises(XPubError):
        skycoin_address(b"\x04" + b"\x00" * 64)


def test_allocator_requires_caller_owned_transaction():
    conn = sqlite3.connect(":memory:")
    with pytest.raises(RuntimeError, match="active SQLite transaction"):
        allocate_receiving_address(conn, wallet_id="w", account_xpub="x", intent_id="i", created_at="now")


def test_allocator_schema_enforces_unique_address_and_intent():
    conn = sqlite3.connect(":memory:")
    conn.execute("BEGIN IMMEDIATE")
    ensure_schema(conn)
    conn.execute("INSERT INTO nch_address_allocator VALUES ('w',0,0,?,?,?)", (WALLET_RECEIVING_ADDRESSES[0], "i0", "now"))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO nch_address_allocator VALUES ('w',0,1,?,?,?)", (WALLET_RECEIVING_ADDRESSES[0], "i1", "now"))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO nch_address_allocator VALUES ('w',0,2,?,?,?)", (WALLET_RECEIVING_ADDRESSES[1], "i0", "now"))
    conn.rollback()


def test_allocator_rejects_empty_binding_fields():
    conn = sqlite3.connect(":memory:")
    conn.execute("BEGIN IMMEDIATE")
    with pytest.raises(XPubError, match="mandatory"):
        allocate_receiving_address(conn, wallet_id="", account_xpub="x", intent_id="i", created_at="now")
    conn.rollback()


def test_allocator_binds_wallet_id_to_one_account_xpub_fingerprint(monkeypatch):
    import hashlib
    import nch_xpub

    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA foreign_keys=ON")
    monkeypatch.setattr(nch_xpub, "_parse_extended_key", lambda _x: {
        "depth": 3, "child_index": 0x80000000,
    })
    monkeypatch.setattr(nch_xpub, "derive_receiving_address", lambda _x, index: f"addr-{index}")

    conn.execute("BEGIN IMMEDIATE")
    assert allocate_receiving_address(
        conn, wallet_id="treasury-a", account_xpub="account-xpub-A",
        intent_id="intent-0", created_at="now",
    ) == (0, "addr-0")
    conn.commit()

    # The same wallet namespace may not silently switch to another xPub.
    conn.execute("BEGIN IMMEDIATE")
    with pytest.raises(XPubError, match="already bound"):
        allocate_receiving_address(
            conn, wallet_id="treasury-a", account_xpub="account-xpub-B",
            intent_id="intent-1", created_at="now",
        )
    conn.rollback()

    # The same xPub may not be registered a second time under another wallet ID.
    conn.execute("BEGIN IMMEDIATE")
    with pytest.raises(XPubError, match="another wallet ID"):
        allocate_receiving_address(
            conn, wallet_id="treasury-b", account_xpub="account-xpub-A",
            intent_id="intent-2", created_at="now",
        )
    conn.rollback()

    row = conn.execute(
        "SELECT account_xpub_fingerprint FROM nch_wallet_registry WHERE wallet_id='treasury-a'"
    ).fetchone()
    assert row[0] == hashlib.sha256(b"account-xpub-A").hexdigest()
    assert "account-xpub-A" not in row[0]
    assert conn.execute("SELECT COUNT(*) FROM nch_address_allocator").fetchone()[0] == 1


def test_hierarchy_validator_rejects_wrong_external_branch_before_crypto_dependency():
    from nch_xpub import validate_wallet_hierarchy, _b58encode, _double_sha, XPUB_VERSION

    def make_xpub(depth: int, child_index: int) -> str:
        payload = (
            XPUB_VERSION + bytes([depth]) + b"\x00\x00\x00\x00"
            + child_index.to_bytes(4, "big") + b"\x11" * 32
            + b"\x02" + b"\x22" * 32
        )
        return _b58encode(payload + _double_sha(payload)[:4])

    account = make_xpub(3, 0x80000000)
    wrong_receive = make_xpub(4, 2)
    change = make_xpub(4, 1)
    with pytest.raises(XPubError, match="external branch /0"):
        validate_wallet_hierarchy(
            account, wrong_receive, change, WALLET_RECEIVING_ADDRESSES
        )


def test_allocator_refuses_unregistered_legacy_wallet_namespace(monkeypatch):
    import nch_xpub

    conn = sqlite3.connect(":memory:")
    monkeypatch.setattr(nch_xpub, "_parse_extended_key", lambda _x: {
        "depth": 3, "child_index": 0x80000000,
    })
    conn.execute("BEGIN IMMEDIATE")
    ensure_schema(conn)
    conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    conn.execute(
        "INSERT INTO nch_address_allocator VALUES ('treasury-old',0,0,'legacy-derived-address','legacy-intent','now')"
    )
    with pytest.raises(XPubError, match="no wallet-key registry binding"):
        allocate_receiving_address(
            conn, wallet_id="treasury-old", account_xpub="account-xpub-A",
            intent_id="new-intent", created_at="now",
        )
    conn.rollback()
    assert conn.execute("SELECT COUNT(*) FROM nch_wallet_registry").fetchone()[0] == 0


def test_allocator_high_water_mark_prevents_index_reuse_after_row_deletion(monkeypatch):
    import nch_xpub

    conn = sqlite3.connect(":memory:")
    monkeypatch.setattr(nch_xpub, "_parse_extended_key", lambda _x: {
        "depth": 3, "child_index": 0x80000000,
    })
    monkeypatch.setattr(nch_xpub, "derive_receiving_address", lambda _x, index: f"addr-{index}")

    conn.execute("BEGIN IMMEDIATE")
    first = allocate_receiving_address(
        conn, wallet_id="treasury-a", account_xpub="account-xpub-A",
        intent_id="intent-0", created_at="now",
    )
    conn.commit()
    assert first == (0, "addr-0")

    # Simulate accidental row removal or archival. The registry counter must
    # retain the high-water mark and prevent the deposit address being reused.
    conn.execute("DROP TRIGGER trg_nch_allocator_immutable_delete")
    conn.execute("DELETE FROM nch_address_allocator WHERE intent_id='intent-0'")
    conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    second = allocate_receiving_address(
        conn, wallet_id="treasury-a", account_xpub="account-xpub-A",
        intent_id="intent-1", created_at="now",
    )
    conn.commit()
    assert second == (1, "addr-1")
    assert conn.execute("SELECT next_index FROM nch_wallet_registry WHERE wallet_id='treasury-a'").fetchone()[0] == 2


def test_allocator_and_wallet_registry_are_append_only_and_counter_cannot_decrease(monkeypatch):
    import nch_xpub

    conn = sqlite3.connect(":memory:")
    monkeypatch.setattr(nch_xpub, "_parse_extended_key", lambda _x: {
        "depth": 3, "child_index": 0x80000000,
    })
    monkeypatch.setattr(nch_xpub, "derive_receiving_address", lambda _x, index: f"addr-{index}")
    conn.execute("BEGIN IMMEDIATE")
    allocate_receiving_address(
        conn, wallet_id="treasury-a", account_xpub="account-xpub-A",
        intent_id="intent-0", created_at="now",
    )
    conn.commit()
    with pytest.raises(sqlite3.IntegrityError, match="never deleted"):
        conn.execute("DELETE FROM nch_address_allocator WHERE intent_id='intent-0'")
    with pytest.raises(sqlite3.IntegrityError, match="cannot decrease"):
        conn.execute("UPDATE nch_wallet_registry SET next_index=0 WHERE wallet_id='treasury-a'")
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        conn.execute("DELETE FROM nch_wallet_registry WHERE wallet_id='treasury-a'")
    with pytest.raises(sqlite3.IntegrityError, match="identity binding is immutable"):
        conn.execute("UPDATE nch_wallet_registry SET derivation_profile='other' WHERE wallet_id='treasury-a'")
