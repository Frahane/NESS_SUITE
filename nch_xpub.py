"""Watch-only BIP32 address derivation for Skycoin/Fiber (PrivateNess).

No seed, xprv, signing, or transaction construction belongs in this module.
The caller must keep allocation and intent binding in one SQLite transaction.
"""
from __future__ import annotations

import hashlib
import sqlite3
from typing import Iterable

XPUB_VERSION = bytes.fromhex("0488b21e")
MAX_INDEX = 0x7FFFFFFF
_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


class XPubError(ValueError):
    pass


def _b58decode(value: str) -> bytes:
    n = 0
    for ch in value:
        try:
            n = n * 58 + _B58.index(ch)
        except ValueError as exc:
            raise XPubError("Invalid Base58 character") from exc
    raw = n.to_bytes((n.bit_length() + 7) // 8, "big") if n else b""
    return b"\x00" * (len(value) - len(value.lstrip("1"))) + raw


def _b58encode(raw: bytes) -> str:
    n = int.from_bytes(raw, "big")
    out = ""
    while n:
        n, rem = divmod(n, 58)
        out = _B58[rem] + out
    pad = len(raw) - len(raw.lstrip(b"\x00"))
    return "1" * pad + (out or ("" if pad else "1"))


def _double_sha(data: bytes) -> bytes:
    return hashlib.sha256(hashlib.sha256(data).digest()).digest()


def _parse_extended_key(xpub: str) -> dict:
    """Decode and strictly validate the 78-byte BIP32 extended-key payload."""
    if not isinstance(xpub, str) or not xpub or xpub != xpub.strip() or any(ch.isspace() for ch in xpub):
        raise XPubError("Extended public key must be a non-empty, whitespace-free Base58 string")
    raw = _b58decode(xpub)
    if len(raw) != 82:
        raise XPubError("Extended public key must decode to 82 bytes")
    payload, checksum = raw[:-4], raw[-4:]
    if _double_sha(payload)[:4] != checksum:
        raise XPubError("Extended public key checksum mismatch")
    if payload[:4] != XPUB_VERSION:
        raise XPubError("Only standard public xpub version 0x0488B21E is accepted")
    depth = payload[4]
    parent_fingerprint = payload[5:9]
    child_index = int.from_bytes(payload[9:13], "big")
    chain_code = payload[13:45]
    key_data = payload[45:78]
    if len(chain_code) != 32 or len(key_data) != 33 or key_data[0] not in (2, 3):
        raise XPubError("Invalid BIP32 chain code or compressed secp256k1 public key")
    if depth == 0 and (parent_fingerprint != b"\x00" * 4 or child_index != 0):
        raise XPubError("Invalid root extended-key metadata")
    return {
        "raw": raw,
        "payload": payload,
        "depth": depth,
        "parent_fingerprint": parent_fingerprint,
        "child_index": child_index,
        "chain_code": chain_code,
        "public_key": key_data,
    }


def _decode_extended_key(xpub: str) -> tuple[bytes, bytes, int, int]:
    """Compatibility tuple: chain code, compressed key, depth and child index."""
    parsed = _parse_extended_key(xpub)
    return parsed["chain_code"], parsed["public_key"], parsed["depth"], parsed["child_index"]


def _hash160(data: bytes) -> bytes:
    try:
        return hashlib.new("ripemd160", hashlib.sha256(data).digest()).digest()
    except ValueError as exc:
        raise XPubError("Runtime lacks RIPEMD160 support") from exc


def _serialize_public_node(depth: int, parent_fingerprint: bytes, child_index: int,
                           chain_code: bytes, public_key: bytes) -> str:
    if len(parent_fingerprint) != 4 or len(chain_code) != 32 or len(public_key) != 33:
        raise XPubError("Invalid derived BIP32 node metadata")
    payload = (
        XPUB_VERSION + bytes([depth]) + parent_fingerprint
        + int(child_index).to_bytes(4, "big") + chain_code + public_key
    )
    return _b58encode(payload + _double_sha(payload)[:4])


def skycoin_address(compressed_pubkey: bytes, version: int = 0) -> str:
    """Skycoin address: Base58(hash160d(pubkey) || version || SHA256(first 21)[:4])."""
    if len(compressed_pubkey) != 33 or compressed_pubkey[0] not in (2, 3):
        raise XPubError("Expected a compressed secp256k1 public key")
    if version != 0:
        raise XPubError("PrivateNess secp256k1 address version must be 0")
    h = hashlib.sha256(hashlib.sha256(compressed_pubkey).digest()).digest()
    try:
        key_hash = hashlib.new("ripemd160", h).digest()
    except ValueError as exc:
        raise XPubError("Runtime lacks RIPEMD160 support") from exc
    body = key_hash + bytes([version])
    return _b58encode(body + hashlib.sha256(body).digest()[:4])


def derive_receiving_address(account_xpub: str, index: int) -> str:
    """Derive m/.../account/0/index from a depth-3 account xpub."""
    if not isinstance(index, int) or index < 0 or index > MAX_INDEX:
        raise XPubError("Address index must be a non-hardened uint31")
    _, _, depth, child_index = _decode_extended_key(account_xpub)
    if depth != 3:
        raise XPubError("Expected an account-level xpub at depth 3")
    # In BIP44 m/44'/coin_type'/account', account 0 is the default account.
    # A depth-3 xpub cannot prove its ancestors, but its own child number must
    # still identify account 0' for this configured wallet profile.
    if child_index != 0x80000000:
        raise XPubError("Expected BIP44 account index 0' (hardened child number 0x80000000)")
    try:
        from bip_utils import Bip32Secp256k1
    except ImportError as exc:
        raise RuntimeError("Install the pinned bip_utils dependency to enable xpub derivation") from exc
    node = Bip32Secp256k1.FromExtendedKey(account_xpub.strip())
    child = node.ChildKey(0).ChildKey(index)
    pub = child.PublicKey().RawCompressed().ToBytes()
    return skycoin_address(pub)


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS nch_wallet_registry (
        wallet_id TEXT PRIMARY KEY,
        account_xpub_fingerprint TEXT NOT NULL UNIQUE,
        derivation_profile TEXT NOT NULL,
        next_index INTEGER NOT NULL DEFAULT 0 CHECK(next_index >= 0),
        created_at TEXT NOT NULL
    )""")
    registry_cols = {row[1] for row in conn.execute("PRAGMA table_info(nch_wallet_registry)").fetchall()}
    if "next_index" not in registry_cols:
        conn.execute("ALTER TABLE nch_wallet_registry ADD COLUMN next_index INTEGER NOT NULL DEFAULT 0 CHECK(next_index >= 0)")
    conn.execute("""CREATE TABLE IF NOT EXISTS nch_address_allocator (
        wallet_id TEXT NOT NULL,
        branch INTEGER NOT NULL CHECK(branch IN (0,1)),
        derivation_index INTEGER NOT NULL CHECK(derivation_index >= 0),
        address TEXT NOT NULL UNIQUE,
        intent_id TEXT NOT NULL UNIQUE,
        created_at TEXT NOT NULL,
        PRIMARY KEY(wallet_id, branch, derivation_index),
        FOREIGN KEY(wallet_id) REFERENCES nch_wallet_registry(wallet_id)
    )""")
    conn.execute("""CREATE TRIGGER IF NOT EXISTS trg_nch_allocator_immutable_update
        BEFORE UPDATE ON nch_address_allocator
        BEGIN SELECT RAISE(ABORT, 'NCH address allocation records are immutable'); END""")
    conn.execute("""CREATE TRIGGER IF NOT EXISTS trg_nch_allocator_immutable_delete
        BEFORE DELETE ON nch_address_allocator
        BEGIN SELECT RAISE(ABORT, 'NCH address allocation records are never deleted'); END""")
    conn.execute("""CREATE TRIGGER IF NOT EXISTS trg_nch_wallet_registry_immutable_delete
        BEFORE DELETE ON nch_wallet_registry
        BEGIN SELECT RAISE(ABORT, 'NCH wallet registry records are immutable'); END""")
    conn.execute("""CREATE TRIGGER IF NOT EXISTS trg_nch_wallet_registry_identity_immutable
        BEFORE UPDATE OF wallet_id, account_xpub_fingerprint, derivation_profile ON nch_wallet_registry
        BEGIN SELECT RAISE(ABORT, 'NCH wallet identity binding is immutable'); END""")
    conn.execute("""CREATE TRIGGER IF NOT EXISTS trg_nch_wallet_registry_counter_monotonic
        BEFORE UPDATE OF next_index ON nch_wallet_registry
        WHEN NEW.next_index < OLD.next_index
        BEGIN SELECT RAISE(ABORT, 'NCH derivation high-water mark cannot decrease'); END""")


def allocate_receiving_address(conn: sqlite3.Connection, *, wallet_id: str,
                               account_xpub: str, intent_id: str,
                               created_at: str) -> tuple[int, str]:
    """Allocate monotonically under caller-owned BEGIN IMMEDIATE transaction."""
    if not conn.in_transaction:
        raise RuntimeError("Address allocation requires an active SQLite transaction")
    wallet_id = str(wallet_id or "").strip()
    intent_id = str(intent_id or "").strip()
    created_at = str(created_at or "").strip()
    if not wallet_id or not intent_id or not created_at:
        raise XPubError("wallet_id, intent_id and created_at are mandatory")
    ensure_schema(conn)

    # Bind a logical wallet namespace permanently to one account xPub and one
    # derivation profile. Store only a SHA-256 fingerprint, never the xPub.
    account_xpub = str(account_xpub or "")
    parsed_account = _parse_extended_key(account_xpub)
    if parsed_account["depth"] != 3 or parsed_account["child_index"] != 0x80000000:
        raise XPubError("Expected BIP44 account 0' xPub at depth 3")
    key_fingerprint = hashlib.sha256(account_xpub.encode("ascii")).hexdigest()
    profile = "bip44-skycoin-coin8000-account0-external"
    wallet_row = conn.execute(
        "SELECT account_xpub_fingerprint,derivation_profile FROM nch_wallet_registry WHERE wallet_id=?",
        (wallet_id,),
    ).fetchone()
    if wallet_row:
        if str(wallet_row[0]) != key_fingerprint or str(wallet_row[1]) != profile:
            raise XPubError("Wallet ID is already bound to different xPub material or derivation profile")
    else:
        legacy_allocations = conn.execute(
            "SELECT COUNT(*) FROM nch_address_allocator WHERE wallet_id=?",
            (wallet_id,),
        ).fetchone()[0]
        if int(legacy_allocations):
            raise XPubError(
                "Existing allocator rows have no wallet-key registry binding; "
                "an operator must verify and migrate this wallet namespace before new allocations"
            )
        other_wallet = conn.execute(
            "SELECT wallet_id FROM nch_wallet_registry WHERE account_xpub_fingerprint=?",
            (key_fingerprint,),
        ).fetchone()
        if other_wallet:
            raise XPubError("Account xPub is already registered under another wallet ID")
        conn.execute(
            "INSERT INTO nch_wallet_registry(wallet_id,account_xpub_fingerprint,derivation_profile,created_at) VALUES (?,?,?,?)",
            (wallet_id, key_fingerprint, profile, created_at),
        )

    prior = conn.execute(
        "SELECT wallet_id,branch,derivation_index,address FROM nch_address_allocator WHERE intent_id=?",
        (intent_id,),
    ).fetchone()
    if prior:
        if str(prior[0]) != wallet_id or int(prior[1]) != 0:
            raise XPubError("Intent ID is already bound to a different wallet or branch")
        return int(prior[2]), str(prior[3])
    # The high-water mark lives in the wallet registry, not in the allocation
    # rows. Deleting/archiving an allocator row can therefore never recycle an
    # address index. Reconcile upward with any older retained rows as defence.
    row = conn.execute(
        "SELECT next_index FROM nch_wallet_registry WHERE wallet_id=?",
        (wallet_id,),
    ).fetchone()
    max_used = conn.execute(
        "SELECT COALESCE(MAX(derivation_index),-1)+1 FROM nch_address_allocator WHERE wallet_id=? AND branch=0",
        (wallet_id,),
    ).fetchone()[0]
    index = max(int(row[0]), int(max_used))
    if index > MAX_INDEX:
        raise RuntimeError("Receiving address derivation space exhausted")
    changed = conn.execute(
        "UPDATE nch_wallet_registry SET next_index=? WHERE wallet_id=?",
        (index + 1, wallet_id),
    )
    if changed.rowcount != 1:
        raise XPubError("Wallet registry entry disappeared during address allocation")
    address = derive_receiving_address(account_xpub, index)
    conn.execute(
        "INSERT INTO nch_address_allocator(wallet_id,branch,derivation_index,address,intent_id,created_at) VALUES (?,0,?,?,?,?)",
        (wallet_id, index, address, intent_id, created_at),
    )
    return index, address


def validate_wallet_vectors(account_xpub: str, expected_addresses: Iterable[str]) -> list[str]:
    expected = [str(x).strip() for x in expected_addresses]
    if len(expected) != 3 or any(not x for x in expected):
        raise XPubError("Exactly three non-empty wallet reference addresses are required")
    actual = [derive_receiving_address(account_xpub, i) for i in range(3)]
    if actual != expected:
        mismatches = [str(i) for i, (a, b) in enumerate(zip(actual, expected)) if a != b]
        raise XPubError("Wallet vector mismatch at receiving index: " + ", ".join(mismatches))
    return actual


def validate_wallet_hierarchy(account_xpub: str, receiving_xpub: str,
                              change_xpub: str,
                              expected_addresses: Iterable[str]) -> list[str]:
    """Verify Account xPub -> /0 and /1 branch xPubs, then /0/0..2 addresses.

    Branch xPubs are validation inputs only; the production allocator needs only
    the account xPub. All three keys are compared as complete BIP32 public-node
    serializations, including parent fingerprint, child number and chain code.
    """
    account = _parse_extended_key(account_xpub)
    receiving = _parse_extended_key(receiving_xpub)
    change = _parse_extended_key(change_xpub)
    if account["depth"] != 3 or account["child_index"] != 0x80000000:
        raise XPubError("Account xPub must be BIP44 account 0' at depth 3")
    if receiving["depth"] != 4 or receiving["child_index"] != 0:
        raise XPubError("Receiving branch xPub must be external branch /0 at depth 4")
    if change["depth"] != 4 or change["child_index"] != 1:
        raise XPubError("Change branch xPub must be internal branch /1 at depth 4")

    try:
        from bip_utils import Bip32Secp256k1
    except ImportError as exc:
        raise RuntimeError("Install the pinned bip_utils dependency to validate BIP32 hierarchy") from exc

    account_node = Bip32Secp256k1.FromExtendedKey(account_xpub)
    account_pub = account_node.PublicKey().RawCompressed().ToBytes()
    parent_fingerprint = _hash160(account_pub)[:4]
    for branch, supplied in ((0, receiving), (1, change)):
        child = account_node.ChildKey(branch)
        derived = _serialize_public_node(
            depth=4,
            parent_fingerprint=parent_fingerprint,
            child_index=branch,
            chain_code=child.ChainCode().ToBytes(),
            public_key=child.PublicKey().RawCompressed().ToBytes(),
        )
        if derived != (receiving_xpub if branch == 0 else change_xpub):
            raise XPubError(f"Branch xPub /{branch} does not descend from the supplied Account xPub")
        # Guard against any future serializer/parser disagreement.
        if _parse_extended_key(derived)["payload"] != supplied["payload"]:
            raise XPubError(f"Branch xPub /{branch} metadata or public node mismatch")

    return validate_wallet_vectors(account_xpub, expected_addresses)
