"""Watch-only BIP32 address derivation for Skycoin/Fiber (PrivateNess).

No seed, xprv, signing, or transaction construction belongs in this module.
The caller must keep allocation and intent binding in one SQLite transaction.
"""
from __future__ import annotations

import hashlib
import hmac
import sqlite3
from typing import Iterable

XPUB_VERSION = bytes.fromhex("0488b21e")
MAX_INDEX = 0x7FFFFFFF
_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


class XPubError(ValueError):
    pass


# BIP32 public child derivation uses only public curve points.  The pure-Python
# implementation below avoids native secp256k1 extensions and the unrelated
# optional dependencies pulled in by the broad bip_utils distribution.  Since
# this module never handles private keys or signing, variable-time point math
# does not expose private-key material.
_SECP256K1_P = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEFFFFFC2F
_SECP256K1_N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
_SECP256K1_G = (
    0x79BE667EF9DCBBAC55A06295CE870B07029BFCDB2DCE28D959F2815B16F81798,
    0x483ADA7726A3C4655DA4FBFC0E1108A8FD17B448A68554199C47D08FFB10D4B8,
)


def xpub_backend_status() -> dict[str, object]:
    """The watch-only BIP32 engine has no optional native backend."""
    return {
        "ready": True,
        "backend": "python-stdlib-secp256k1",
        "reason": None,
        "configured": True,
    }


def _point_decode(compressed: bytes) -> tuple[int, int]:
    if len(compressed) != 33 or compressed[0] not in (2, 3):
        raise XPubError("Invalid compressed secp256k1 public key")
    x = int.from_bytes(compressed[1:], "big")
    if x >= _SECP256K1_P:
        raise XPubError("secp256k1 public-key coordinate is out of range")
    alpha = (pow(x, 3, _SECP256K1_P) + 7) % _SECP256K1_P
    beta = pow(alpha, (_SECP256K1_P + 1) // 4, _SECP256K1_P)
    if pow(beta, 2, _SECP256K1_P) != alpha:
        raise XPubError("Compressed public key is not on secp256k1")
    y = beta if (beta & 1) == (compressed[0] & 1) else _SECP256K1_P - beta
    return x, y


def _point_add(left: tuple[int, int] | None, right: tuple[int, int] | None) -> tuple[int, int] | None:
    if left is None:
        return right
    if right is None:
        return left
    x1, y1 = left
    x2, y2 = right
    p = _SECP256K1_P
    if x1 == x2 and (y1 + y2) % p == 0:
        return None
    if left == right:
        if y1 == 0:
            return None
        slope = (3 * x1 * x1) * pow((2 * y1) % p, -1, p) % p
    else:
        slope = (y2 - y1) * pow((x2 - x1) % p, -1, p) % p
    x3 = (slope * slope - x1 - x2) % p
    y3 = (slope * (x1 - x3) - y1) % p
    return x3, y3


def _point_mul(scalar: int, point: tuple[int, int] = _SECP256K1_G) -> tuple[int, int] | None:
    if scalar < 0 or scalar >= _SECP256K1_N:
        raise XPubError("Invalid secp256k1 scalar")
    result: tuple[int, int] | None = None
    addend: tuple[int, int] | None = point
    value = scalar
    while value:
        if value & 1:
            result = _point_add(result, addend)
        addend = _point_add(addend, addend)
        value >>= 1
    return result


def _point_encode(point: tuple[int, int] | None) -> bytes:
    if point is None:
        raise XPubError("BIP32 derivation produced the point at infinity")
    x, y = point
    return bytes((2 | (y & 1),)) + x.to_bytes(32, "big")


def _derive_public_node(parent: dict, index: int) -> dict:
    """Derive one non-hardened BIP32 child from an extended public node."""
    if isinstance(index, bool) or not isinstance(index, int) or index < 0 or index > MAX_INDEX:
        raise XPubError("Public BIP32 child index must be a non-hardened uint31")
    if int(parent["depth"]) >= 255:
        raise XPubError("BIP32 maximum depth reached")
    parent_pub = bytes(parent["public_key"])
    parent_point = _point_decode(parent_pub)
    digest = hmac.new(
        bytes(parent["chain_code"]),
        parent_pub + index.to_bytes(4, "big"),
        hashlib.sha512,
    ).digest()
    tweak = int.from_bytes(digest[:32], "big")
    if tweak >= _SECP256K1_N:
        raise XPubError("BIP32 invalid child: tweak exceeds curve order")
    child_point = _point_add(parent_point, _point_mul(tweak))
    child_pub = _point_encode(child_point)
    return {
        "depth": int(parent["depth"]) + 1,
        "parent_fingerprint": _hash160(parent_pub)[:4],
        "child_index": index,
        "chain_code": digest[32:],
        "public_key": child_pub,
    }


def _serialize_node(node: dict) -> str:
    return _serialize_public_node(
        depth=int(node["depth"]),
        parent_fingerprint=bytes(node["parent_fingerprint"]),
        child_index=int(node["child_index"]),
        chain_code=bytes(node["chain_code"]),
        public_key=bytes(node["public_key"]),
    )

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
    _point_decode(key_data)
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
    parsed = _parse_extended_key(account_xpub.strip())
    if parsed["depth"] != 3:
        raise XPubError("Expected an account-level xpub at depth 3")
    # A depth-3 xpub cannot prove its ancestors; its child number must still
    # identify BIP44 account 0' for the configured wallet profile.
    if parsed["child_index"] != 0x80000000:
        raise XPubError("Expected BIP44 account index 0' (hardened child number 0x80000000)")
    receiving_branch = _derive_public_node(parsed, 0)
    receiving_child = _derive_public_node(receiving_branch, index)
    return skycoin_address(receiving_child["public_key"])


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Create allocator objects only when missing; hot intent paths stay read-mostly."""
    tables = {row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('nch_wallet_registry','nch_address_allocator')"
    ).fetchall()}
    if "nch_wallet_registry" not in tables:
        conn.execute("""CREATE TABLE nch_wallet_registry (
            wallet_id TEXT PRIMARY KEY,
            account_xpub_fingerprint TEXT NOT NULL UNIQUE,
            derivation_profile TEXT NOT NULL,
            next_index INTEGER NOT NULL DEFAULT 0 CHECK(next_index >= 0),
            created_at TEXT NOT NULL
        )""")
    registry_cols = {row[1] for row in conn.execute("PRAGMA table_info(nch_wallet_registry)").fetchall()}
    if "next_index" not in registry_cols:
        conn.execute("ALTER TABLE nch_wallet_registry ADD COLUMN next_index INTEGER NOT NULL DEFAULT 0 CHECK(next_index >= 0)")
    if "nch_address_allocator" not in tables:
        conn.execute("""CREATE TABLE nch_address_allocator (
            wallet_id TEXT NOT NULL,
            branch INTEGER NOT NULL CHECK(branch IN (0,1)),
            derivation_index INTEGER NOT NULL CHECK(derivation_index >= 0),
            address TEXT NOT NULL UNIQUE,
            intent_id TEXT NOT NULL UNIQUE,
            created_at TEXT NOT NULL,
            PRIMARY KEY(wallet_id, branch, derivation_index),
            FOREIGN KEY(wallet_id) REFERENCES nch_wallet_registry(wallet_id)
        )""")
    triggers = {row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='trigger' AND name LIKE 'trg_nch_%'"
    ).fetchall()}
    trigger_sql = {
        "trg_nch_allocator_immutable_update": """CREATE TRIGGER trg_nch_allocator_immutable_update
            BEFORE UPDATE ON nch_address_allocator
            BEGIN SELECT RAISE(ABORT, 'NCH address allocation records are immutable'); END""",
        "trg_nch_allocator_immutable_delete": """CREATE TRIGGER trg_nch_allocator_immutable_delete
            BEFORE DELETE ON nch_address_allocator
            BEGIN SELECT RAISE(ABORT, 'NCH address allocation records are never deleted'); END""",
        "trg_nch_wallet_registry_immutable_delete": """CREATE TRIGGER trg_nch_wallet_registry_immutable_delete
            BEFORE DELETE ON nch_wallet_registry
            BEGIN SELECT RAISE(ABORT, 'NCH wallet registry records are immutable'); END""",
        "trg_nch_wallet_registry_identity_immutable": """CREATE TRIGGER trg_nch_wallet_registry_identity_immutable
            BEFORE UPDATE OF wallet_id, account_xpub_fingerprint, derivation_profile ON nch_wallet_registry
            BEGIN SELECT RAISE(ABORT, 'NCH wallet identity binding is immutable'); END""",
        "trg_nch_wallet_registry_counter_monotonic": """CREATE TRIGGER trg_nch_wallet_registry_counter_monotonic
            BEFORE UPDATE OF next_index ON nch_wallet_registry
            WHEN NEW.next_index < OLD.next_index
            BEGIN SELECT RAISE(ABORT, 'NCH derivation high-water mark cannot decrease'); END""",
    }
    for name, sql in trigger_sql.items():
        if name not in triggers:
            conn.execute(sql)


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

    for branch, supplied, supplied_text in ((0, receiving, receiving_xpub), (1, change, change_xpub)):
        child = _derive_public_node(account, branch)
        derived = _serialize_node(child)
        if derived != supplied_text:
            raise XPubError(f"Branch xPub /{branch} does not descend from the supplied Account xPub")
        # Guard against any serializer/parser disagreement.
        if _parse_extended_key(derived)["payload"] != supplied["payload"]:
            raise XPubError(f"Branch xPub /{branch} metadata or public node mismatch")

    return validate_wallet_vectors(account_xpub, expected_addresses)
