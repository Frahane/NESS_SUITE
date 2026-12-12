#!/usr/bin/env python3
"""Encrypted, authenticated SQLite backup utility for NESS SUITE.

Backups use SQLite's online backup API, then AES-256-GCM encryption. The
output is atomically published without overwriting an existing backup.
Verification and restore always authenticate the full ciphertext and run
SQLite integrity_check before exposing restored plaintext.

The encryption key is loaded only from the named environment variable; it is
never accepted as a command-line argument or printed.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import secrets
import sqlite3
import stat
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

try:  # package import for tests; direct script import for deployment CLI
    from .backup_lock import exclusive_backup_lock
except ImportError:  # pragma: no cover - exercised by direct CLI execution
    from backup_lock import exclusive_backup_lock

ROOT = Path(__file__).resolve().parents[1]

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

MAGIC = b"NESSBK01"
MAX_HEADER = 4096
CHUNK_SIZE = 1024 * 1024
BACKUP_SUFFIX = ".nessbak"


class BackupError(RuntimeError):
    pass


def _load_key(env_name: str) -> bytes:
    value = os.environ.get(env_name, "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", value):
        raise BackupError(f"{env_name} must be a canonical base64url-encoded 32-byte key")
    try:
        raw = base64.urlsafe_b64decode(value + "=")
    except Exception as exc:
        raise BackupError(f"{env_name} is not valid base64url") from exc
    if len(raw) != 32 or base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=") != value:
        raise BackupError(f"{env_name} must encode exactly 32 bytes")
    return raw


def _has_symlink_component(path: Path) -> bool:
    try:
        current = Path(path.absolute().anchor)
        for part in path.absolute().parts[1:]:
            current = current / part
            if current.is_symlink():
                return True
        return False
    except OSError:
        return True


def _private_directory(path: Path, *, create: bool = False) -> None:
    if not path.is_absolute():
        raise BackupError("backup directory must be an absolute path")
    if _has_symlink_component(path):
        raise BackupError("backup directory must not be a symlink")
    if create:
        path.mkdir(parents=True, mode=0o700, exist_ok=True)
        try:
            os.chmod(path, 0o700)
        except OSError as exc:
            raise BackupError("cannot secure backup directory permissions") from exc
    if not path.is_dir() or path.is_symlink():
        raise BackupError("backup directory does not exist as a real directory")
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode != 0o700:
        raise BackupError("backup directory must have exact mode 0700")
    if not os.access(path, os.W_OK | os.X_OK):
        raise BackupError("backup directory is not writable")


def _database_integrity(path: Path) -> None:
    """Validate SQLite pages, foreign keys and NESS BURN payment invariants.

    This runs against both the online snapshot and every decrypted restore
    candidate. A cryptographically authentic but transactionally inconsistent
    database must never be advertised as a verified backup.
    """
    if not path.is_file() or path.is_symlink():
        raise BackupError("database candidate is not a regular non-symlink file")
    conn = None
    try:
        conn = sqlite3.connect(f"file:{quote(str(path))}?mode=ro", uri=True, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=10000")
        row = conn.execute("PRAGMA integrity_check").fetchone()
        if not row or row[0] != "ok":
            raise BackupError("SQLite integrity_check failed")
        fk_issues = conn.execute("PRAGMA foreign_key_check").fetchmany(10)
        if fk_issues:
            raise BackupError("SQLite foreign_key_check failed")
        _payment_chain_identity_integrity(conn)
        _payment_intent_ledger_integrity(conn)
        _payment_address_credit_integrity(conn)
        _payment_fulfillment_integrity(conn)
        _burn_api_integrity(conn)
    except BackupError:
        raise
    except sqlite3.Error as exc:
        raise BackupError("SQLite candidate cannot be opened or verified") from exc
    finally:
        if conn is not None:
            conn.close()


def _payment_chain_identity_integrity(conn: sqlite3.Connection) -> None:
    """Validate historical genesis snapshots; source-bound mode has no global pin."""
    try:
        import config
        strict_mode = getattr(config, "NCH_PAYMENT_CHAIN_IDENTITY_MODE", "source-bound") == "strict-genesis"
    except Exception:
        strict_mode = False
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    has_pin_table = "nch_chain_identity" in tables
    pinned = None
    if has_pin_table:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(nch_chain_identity)")}
        required = {
            "singleton_id", "genesis_hash", "coin_name", "ticker", "hours_ticker",
            "source_mode", "source_url", "verified_at",
        }
        if not required.issubset(columns):
            raise BackupError("PrivateNess chain identity schema is incomplete")
        rows = conn.execute(
            "SELECT singleton_id,genesis_hash FROM nch_chain_identity ORDER BY singleton_id"
        ).fetchall()
        if len(rows) > 1 or any(int(row[0]) != 1 for row in rows):
            raise BackupError("PrivateNess chain identity singleton constraint is inconsistent")
        if rows:
            pinned = str(rows[0][1] or "").strip().lower()
            if not re.fullmatch(r"[0-9a-f]{64}", pinned):
                raise BackupError("PrivateNess chain identity genesis pin is malformed")

    for table in ("payment_intents", "invoices"):
        if table not in tables:
            continue
        columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        if "chain_genesis_hash" not in columns:
            continue
        malformed = conn.execute(
            f"SELECT COUNT(*) FROM {table} WHERE chain_genesis_hash IS NOT NULL "
            "AND chain_genesis_hash<>'' AND (length(chain_genesis_hash)<>64 "
            "OR lower(chain_genesis_hash) GLOB '*[^0-9a-f]*')"
        ).fetchone()[0]
        if malformed:
            raise BackupError(f"{table} contains a malformed chain genesis snapshot")
        if pinned and strict_mode:
            conflicts = conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE chain_genesis_hash IS NOT NULL "
                "AND chain_genesis_hash<>'' AND lower(chain_genesis_hash)<>?",
                (pinned,),
            ).fetchone()[0]
            if conflicts:
                raise BackupError(f"{table} contains intents bound to a different PrivateNess genesis")


def _payment_intent_ledger_integrity(conn: sqlite3.Connection) -> None:
    """Validate the permanent intent ledger when present in a DB snapshot."""
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "payment_intent_ledger" not in tables:
        return  # Legacy snapshot; application startup performs the migration.
    required = {
        "intent_id", "product", "plan", "amount_nch", "pay_address", "status",
        "ledger_state", "wallet_id", "derivation_branch", "derivation_index",
    }
    columns = {row[1] for row in conn.execute("PRAGMA table_info(payment_intent_ledger)")}
    if not required.issubset(columns):
        raise BackupError("Permanent payment-intent ledger schema is incomplete")
    incomplete = conn.execute(
        "SELECT COUNT(*) FROM payment_intent_ledger WHERE "
        "(ledger_state='complete' AND (product='unknown' OR plan='unknown' "
        "OR amount_nch IS NULL OR CAST(amount_nch AS REAL)<=0)) "
        "OR (ledger_state='legacy_incomplete' AND amount_nch IS NOT NULL) "
        "OR ledger_state NOT IN ('complete','legacy_incomplete')"
    ).fetchone()[0]
    if incomplete:
        raise BackupError("Permanent payment-intent ledger contains inconsistent completeness metadata")
    if "payment_intents" in tables:
        drift = conn.execute(
            """SELECT COUNT(*) FROM payment_intents p
                 LEFT JOIN payment_intent_ledger l ON l.intent_id=p.intent_id
                WHERE l.intent_id IS NULL OR l.pay_address<>p.pay_address
                   OR l.product<>p.product OR l.plan<>p.plan
                   OR CAST(l.amount_nch AS REAL)<>CAST(p.amount_nch AS REAL)
                   OR l.status<>p.status"""
        ).fetchone()[0]
        if drift:
            raise BackupError("Operational payment intents diverge from the permanent intent ledger")
    if "nch_address_allocator" in tables:
        missing = conn.execute(
            """SELECT COUNT(*) FROM nch_address_allocator a
                 LEFT JOIN payment_intent_ledger l ON l.intent_id=a.intent_id
                WHERE l.intent_id IS NULL OR l.pay_address<>a.address
                   OR l.wallet_id<>a.wallet_id
                   OR l.derivation_branch<>a.branch
                   OR l.derivation_index<>a.derivation_index"""
        ).fetchone()[0]
        if missing:
            raise BackupError("An xPub address allocation is missing from the permanent intent ledger")


def _payment_address_credit_integrity(conn: sqlite3.Connection) -> None:
    """Validate permanent inbound-credit receipts and their immutable parents."""
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "payment_address_credits" not in tables:
        return  # Pre-ledger legacy snapshot; startup migrations handle it.
    required = {
        "tx_hash", "intent_id", "product", "plan", "pay_address", "address_source",
        "wallet_id", "derivation_branch", "derivation_index", "expected_amount_nch",
        "received_amount_nch", "asset_code", "chain_genesis_hash", "block_seq",
        "block_hash", "confirmations", "block_timestamp", "outputs_json", "credited_at",
    }
    columns = {row[1] for row in conn.execute("PRAGMA table_info(payment_address_credits)")}
    if not required.issubset(columns):
        raise BackupError("Permanent payment-address credit schema is incomplete")

    has_intents = "payment_intents" in tables
    has_intent_ledger = "payment_intent_ledger" in tables
    has_allocator = "nch_address_allocator" in tables
    has_wallet_registry = "nch_wallet_registry" in tables
    has_used = "used_transactions" in tables
    for receipt in conn.execute("SELECT * FROM payment_address_credits").fetchall():
        txid = str(receipt["tx_hash"] or "").lower()
        intent_id = str(receipt["intent_id"] or "")
        product = str(receipt["product"] or "").lower()
        plan = str(receipt["plan"] or "")
        address = str(receipt["pay_address"] or "")
        source = str(receipt["address_source"] or "").lower()
        try:
            expected = int(receipt["expected_amount_nch"])
            received = int(receipt["received_amount_nch"])
            block_seq = int(receipt["block_seq"])
            confirmations = int(receipt["confirmations"])
            block_timestamp = int(receipt["block_timestamp"])
        except (TypeError, ValueError, OverflowError) as exc:
            raise BackupError("Permanent payment-address receipt contains non-integer financial fields") from exc
        if (not re.fullmatch(r"[0-9a-f]{64}", txid) or not intent_id or not product or not plan
                or not address or expected <= 0 or received < expected
                or str(receipt["asset_code"] or "") != "FIBER_COIN_HOURS"
                or block_seq <= 0 or confirmations < 1 or block_timestamp <= 0
                or not re.fullmatch(r"[0-9a-f]{64}", str(receipt["block_hash"] or "").lower())):
            raise BackupError("Permanent payment-address receipt has invalid identity, amount, asset or block proof")
        try:
            outputs = json.loads(receipt["outputs_json"] or "[]")
        except (TypeError, ValueError) as exc:
            raise BackupError("Permanent payment-address receipt output proof is malformed") from exc
        if (not isinstance(outputs, list) or not outputs
                or any(not isinstance(item, dict) or item.get("dst") != address
                       or isinstance(item.get("amount_atomic"), bool)
                       or not isinstance(item.get("amount_atomic"), int)
                       or item["amount_atomic"] <= 0 for item in outputs)
                or sum(item["amount_atomic"] for item in outputs) != received):
            raise BackupError("Permanent payment-address receipt outputs do not equal the recorded address credit")

        if source == "xpub":
            if (not receipt["wallet_id"] or receipt["derivation_branch"] is None
                    or receipt["derivation_index"] is None or int(receipt["derivation_branch"]) != 0
                    or int(receipt["derivation_index"]) < 0 or not has_allocator or not has_wallet_registry):
                raise BackupError("xPub address-credit receipt has no complete derivation binding")
            allocator_columns = {row[1] for row in conn.execute("PRAGMA table_info(nch_address_allocator)")}
            wallet_columns = {row[1] for row in conn.execute("PRAGMA table_info(nch_wallet_registry)")}
            if not {"intent_id", "wallet_id", "branch", "derivation_index", "address"}.issubset(allocator_columns):
                raise BackupError("xPub address allocator schema is incomplete")
            if not {"wallet_id", "derivation_profile"}.issubset(wallet_columns):
                raise BackupError("xPub wallet registry schema is incomplete")
            allocation = conn.execute(
                """SELECT wallet_id,branch,derivation_index,address FROM nch_address_allocator
                     WHERE intent_id=?""", (intent_id,)
            ).fetchone()
            registry = conn.execute(
                "SELECT derivation_profile FROM nch_wallet_registry WHERE wallet_id=?",
                (receipt["wallet_id"],),
            ).fetchone()
            if (not allocation or str(allocation["wallet_id"] or "") != str(receipt["wallet_id"])
                    or int(allocation["branch"]) != int(receipt["derivation_branch"])
                    or int(allocation["derivation_index"]) != int(receipt["derivation_index"])
                    or str(allocation["address"] or "") != address
                    or not registry
                    or str(registry["derivation_profile"] or "") != "bip44-skycoin-coin8000-account0-external"):
                raise BackupError("xPub address-credit receipt conflicts with its permanent allocation or wallet profile")

        if product == "invoice":
            if not intent_id.startswith("invoice:") or "invoices" not in tables:
                raise BackupError("Merchant invoice receipt has no recoverable invoice parent")
            invoice_columns = {row[1] for row in conn.execute("PRAGMA table_info(invoices)")}
            if not {"id", "status", "tx_hash", "amount_nch", "amount_received", "pay_to_address", "purpose", "chain_genesis_hash"}.issubset(invoice_columns):
                raise BackupError("Merchant invoice parent schema is incomplete")
            try:
                invoice_id = int(intent_id.split(":", 1)[1])
            except (ValueError, IndexError) as exc:
                raise BackupError("Merchant invoice receipt has an invalid invoice reference") from exc
            invoice = conn.execute("SELECT * FROM invoices WHERE id=?", (invoice_id,)).fetchone()
            if (not invoice or str(invoice["status"] or "") != "paid"
                    or str(invoice["tx_hash"] or "").lower() != txid
                    or int(invoice["amount_nch"]) != expected
                    or int(invoice["amount_received"] or 0) != received
                    or str(invoice["pay_to_address"] or "") != address
                    or str(invoice["purpose"] or "invoice") != plan
                    or str(invoice["chain_genesis_hash"] or "") != str(receipt["chain_genesis_hash"] or "")
                    or source != "merchant"):
                raise BackupError("Merchant invoice and permanent address-credit receipt diverge")
        else:
            if not has_intent_ledger:
                raise BackupError("Service address-credit receipt has no permanent intent ledger")
            ledger_columns = {row[1] for row in conn.execute("PRAGMA table_info(payment_intent_ledger)")}
            ledger_required = {
                "intent_id", "ledger_state", "product", "plan", "pay_address", "amount_nch",
                "address_source", "wallet_id", "derivation_branch", "derivation_index", "status", "tx_hash",
            }
            if not ledger_required.issubset(ledger_columns):
                raise BackupError("Permanent intent ledger schema is incomplete for address-credit validation")
            ledger = conn.execute(
                "SELECT * FROM payment_intent_ledger WHERE intent_id=?", (intent_id,)
            ).fetchone()
            if (not ledger or str(ledger["ledger_state"] or "") != "complete"
                    or str(ledger["product"] or "").lower() != product
                    or str(ledger["plan"] or "") != plan
                    or str(ledger["pay_address"] or "") != address
                    or int(ledger["amount_nch"]) != expected
                    or str(ledger["address_source"] or "legacy").lower() != source
                    or str(ledger["wallet_id"] or "") != str(receipt["wallet_id"] or "")
                    or ledger["derivation_branch"] != receipt["derivation_branch"]
                    or ledger["derivation_index"] != receipt["derivation_index"]):
                raise BackupError("Address-credit receipt conflicts with the permanent intent ledger")
            if has_intents:
                operational_columns = {row[1] for row in conn.execute("PRAGMA table_info(payment_intents)")}
                operational_required = {
                    "intent_id", "product", "plan", "pay_address", "address_source", "wallet_id",
                    "derivation_branch", "derivation_index", "status", "tx_hash",
                }
                if not operational_required.issubset(operational_columns):
                    raise BackupError("Operational payment-intent schema is incomplete for address-credit validation")
                operational = conn.execute(
                    "SELECT * FROM payment_intents WHERE intent_id=?", (intent_id,)
                ).fetchone()
                if operational:
                    for key, expected_value in (
                        ("product", product), ("plan", plan), ("pay_address", address),
                        ("address_source", source), ("wallet_id", receipt["wallet_id"]),
                        ("derivation_branch", receipt["derivation_branch"]),
                        ("derivation_index", receipt["derivation_index"]),
                    ):
                        if str(operational[key] if operational[key] is not None else "") != str(expected_value if expected_value is not None else ""):
                            raise BackupError("Operational payment intent conflicts with its permanent address-credit receipt")
                    if str(operational["status"] or "") in ("paid", "consumed") and str(operational["tx_hash"] or "").lower() != txid:
                        raise BackupError("Settled payment intent TXID conflicts with its permanent address-credit receipt")
            if str(ledger["status"] or "") in ("paid", "consumed") and str(ledger["tx_hash"] or "").lower() != txid:
                raise BackupError("Settled permanent intent TXID conflicts with its address-credit receipt")

        if has_used:
            used_columns = {row[1] for row in conn.execute("PRAGMA table_info(used_transactions)")}
            if not {"tx_hash", "product"}.issubset(used_columns):
                raise BackupError("Global anti-replay ledger schema is incomplete")
            used = conn.execute("SELECT * FROM used_transactions WHERE tx_hash=?", (txid,)).fetchone()
            parent_status = None
            if product == "invoice":
                parent_status = "paid"
            elif has_intents:
                parent = conn.execute("SELECT status FROM payment_intents WHERE intent_id=?", (intent_id,)).fetchone()
                parent_status = str(parent[0]) if parent else None
            if parent_status in ("paid", "consumed"):
                if (not used or str(used["product"] or "").lower() != product
                        or ("intent_id" in used_columns and str(used["intent_id"] or "") != intent_id)
                        or ("state" in used_columns and str(used["state"] or "") != "consumed")):
                    raise BackupError("Settled address-credit receipt is missing its exact anti-replay claim")
            elif used and (str(used["product"] or "").lower() != product
                           or ("intent_id" in used_columns and used["intent_id"] not in (None, "", intent_id))):
                raise BackupError("Address-credit receipt conflicts with the global anti-replay ledger")


def _payment_fulfillment_integrity(conn: sqlite3.Connection) -> None:
    """Validate immutable fulfillment replay receipts without rewriting legacy history."""
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "payment_intent_fulfillments" not in tables:
        return
    required = {"intent_id", "product", "owner_key", "fulfillment_kind", "resource_id", "tx_hash", "result_json", "fulfilled_at"}
    columns = {row[1] for row in conn.execute("PRAGMA table_info(payment_intent_fulfillments)")}
    if not required.issubset(columns):
        raise BackupError("Payment fulfillment receipt schema is incomplete")
    for item in conn.execute("SELECT * FROM payment_intent_fulfillments").fetchall():
        if (not item["intent_id"] or not item["product"] or not item["owner_key"]
                or not item["fulfillment_kind"] or not item["resource_id"]
                or not re.fullmatch(r"[0-9a-f]{64}", str(item["tx_hash"] or "").lower())):
            raise BackupError("Payment fulfillment receipt has an incomplete immutable binding")
        try:
            result = json.loads(item["result_json"])
        except (TypeError, ValueError) as exc:
            raise BackupError("Payment fulfillment receipt result is not valid JSON") from exc
        if not isinstance(result, dict):
            raise BackupError("Payment fulfillment receipt result must be a JSON object")
        if "payment_intents" in tables:
            parent = conn.execute(
                "SELECT product,status,tx_hash FROM payment_intents WHERE intent_id=?",
                (item["intent_id"],),
            ).fetchone()
            if (not parent or str(parent["product"] or "").lower() != str(item["product"]).lower()
                    or str(parent["status"] or "") not in ("paid", "consumed")
                    or str(parent["tx_hash"] or "").lower() != str(item["tx_hash"]).lower()):
                raise BackupError("Payment fulfillment receipt has no exact settled intent parent")


def _burn_api_integrity(conn: sqlite3.Connection) -> None:
    """Fail backup/restore qualification on broken paid-API ledger invariants."""
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    burn_tables = {
        "burn_api_licenses", "burn_api_payments", "burn_api_keys",
        "burn_api_webhooks", "burn_api_webhook_outbox",
    }
    present = burn_tables & tables
    if not present:
        return  # Legacy installation predating the paid API.
    if present != burn_tables or not {"payment_intents", "used_transactions"}.issubset(tables):
        raise BackupError("NESS BURN database schema is incomplete")

    required_columns = {
        "payment_intents": {"intent_id", "product", "plan", "amount_nch", "status", "tx_hash"},
        "used_transactions": {"tx_hash", "product", "intent_id"},
        "burn_api_licenses": {"license_id", "status"},
        "burn_api_payments": {"intent_id", "license_id", "amount_nch", "status", "tx_hash"},
        "burn_api_keys": {"license_id", "revoked_at"},
        "burn_api_webhooks": {"endpoint_id", "license_id", "enabled"},
        "burn_api_webhook_outbox": {"delivery_id", "endpoint_id", "license_id", "status", "lease_token", "lease_until", "delivered_at"},
    }
    for table, expected in required_columns.items():
        actual = {item[1] for item in conn.execute(f"PRAGMA table_info({table})")}
        if not expected.issubset(actual):
            raise BackupError(f"NESS BURN schema columns are incomplete: {table}")

    # Each Burn API payment must have exactly one matching core payment intent
    # and agree on product, plan and charged NCH amount. The amount is compared
    # as a numeric value because the suite's legacy payment table stores REAL.
    drift = conn.execute(
        """SELECT COUNT(*) FROM burn_api_payments p
             LEFT JOIN payment_intents i ON i.intent_id=p.intent_id
            WHERE i.intent_id IS NULL OR i.product<>'burn_api' OR i.plan<>'month'
               OR CAST(p.amount_nch AS REAL)<>CAST(i.amount_nch AS REAL)
               OR CAST(p.amount_nch AS REAL)<=0
               OR typeof(p.amount_nch) NOT IN ('integer','real')
               OR typeof(i.amount_nch) NOT IN ('integer','real')
               OR CAST(p.amount_nch AS INTEGER)<>CAST(p.amount_nch AS REAL)
               OR CAST(i.amount_nch AS INTEGER)<>CAST(i.amount_nch AS REAL)"""
    ).fetchone()[0]
    if drift:
        raise BackupError("NESS BURN payment intent/amount consistency check failed")

    paid_mismatch = conn.execute(
        """SELECT COUNT(*) FROM burn_api_payments p
             JOIN payment_intents i ON i.intent_id=p.intent_id
            WHERE (p.status='paid' AND (i.status<>'paid' OR p.tx_hash IS NULL
                                      OR i.tx_hash IS NULL OR p.tx_hash<>i.tx_hash))
               OR (p.status<>'paid' AND i.status='paid')"""
    ).fetchone()[0]
    reverse_paid_mismatch = conn.execute(
        """SELECT COUNT(*) FROM payment_intents i
             LEFT JOIN burn_api_payments p ON p.intent_id=i.intent_id
            WHERE i.product='burn_api' AND i.status='paid'
              AND (p.intent_id IS NULL OR p.status<>'paid' OR p.tx_hash IS NULL OR p.tx_hash<>i.tx_hash)"""
    ).fetchone()[0]
    if paid_mismatch or reverse_paid_mismatch:
        raise BackupError("NESS BURN paid ledger state is inconsistent")

    unclaimed = conn.execute(
        """SELECT COUNT(*) FROM burn_api_payments p
             LEFT JOIN used_transactions u
               ON u.tx_hash=p.tx_hash AND u.product='burn_api' AND u.intent_id=p.intent_id
            WHERE p.status='paid' AND (u.tx_hash IS NULL OR p.tx_hash IS NULL)"""
    ).fetchone()[0]
    if unclaimed:
        raise BackupError("NESS BURN paid transaction is missing from the global replay ledger")

    revoked_keys = conn.execute(
        """SELECT COUNT(*) FROM burn_api_keys k
             JOIN burn_api_licenses l ON l.license_id=k.license_id
            WHERE l.status='revoked' AND k.revoked_at IS NULL"""
    ).fetchone()[0]
    if revoked_keys:
        raise BackupError("NESS BURN revoked license still has active API keys")

    outbox_mismatch = conn.execute(
        """SELECT COUNT(*) FROM burn_api_webhook_outbox o
             LEFT JOIN burn_api_webhooks w ON w.endpoint_id=o.endpoint_id
            WHERE w.endpoint_id IS NULL OR o.license_id<>w.license_id
               OR (o.status='sending' AND (o.lease_token IS NULL OR o.lease_until IS NULL))
               OR (o.status<>'sending' AND (o.lease_token IS NOT NULL OR o.lease_until IS NOT NULL))
               OR (o.status='delivered' AND o.delivered_at IS NULL)
               OR (w.enabled=0 AND o.status IN ('pending','sending'))"""
    ).fetchone()[0]
    if outbox_mismatch:
        raise BackupError("NESS BURN webhook outbox lease/state consistency check failed")


def _on_separate_storage_device(database_parent: Path, backup_dir: Path) -> bool:
    """Require a distinct mounted device; a second folder on root disk is not a backup."""
    try:
        return database_parent.stat().st_dev != backup_dir.stat().st_dev
    except OSError:
        return False


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _fsync_directory(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _publish_no_replace(temp_path: Path, destination: Path) -> None:
    # A hard-link publish is atomic and fails rather than replacing an older backup.
    try:
        os.link(temp_path, destination, follow_symlinks=False)
    except FileExistsError as exc:
        raise BackupError("refusing to overwrite an existing backup or restore target") from exc
    except OSError as exc:
        raise BackupError("cannot atomically publish output in the destination directory") from exc
    os.unlink(temp_path)
    _fsync_directory(destination.parent)


def _encrypt_snapshot(snapshot: Path, destination_dir: Path, key: bytes) -> Path:
    db_hash = _sha256_file(snapshot)
    db_size = snapshot.stat().st_size
    created = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    header = json.dumps({
        "version": 1,
        "algorithm": "AES-256-GCM",
        "created_at": created,
        "database_size": db_size,
        "database_sha256": db_hash,
        "sqlite_integrity": "ok",
    }, sort_keys=True, separators=(",", ":")).encode("utf-8")
    if len(header) > MAX_HEADER:
        raise BackupError("backup metadata header is unexpectedly large")
    nonce = secrets.token_bytes(12)
    aad = MAGIC + len(header).to_bytes(4, "big") + header
    encryptor = Cipher(algorithms.AES(key), modes.GCM(nonce)).encryptor()
    encryptor.authenticate_additional_data(aad)

    fd, temp_name = tempfile.mkstemp(prefix=".ness-backup-", suffix=".tmp", dir=destination_dir)
    temp_path = Path(temp_name)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as output, snapshot.open("rb") as source:
            output.write(aad)
            output.write(nonce)
            for chunk in iter(lambda: source.read(CHUNK_SIZE), b""):
                output.write(encryptor.update(chunk))
            output.write(encryptor.finalize())
            output.write(encryptor.tag)
            output.flush()
            os.fsync(output.fileno())
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        destination = destination_dir / f"ness-suite-{stamp}-{secrets.token_hex(4)}{BACKUP_SUFFIX}"
        _publish_no_replace(temp_path, destination)
        os.chmod(destination, 0o600)
        return destination
    except Exception:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _write_latest_marker(backup_dir: Path, backup_file: Path, database: Path) -> None:
    payload = {
        "schema_version": 1,
        "created_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "backup_file": backup_file.name,
        "sha256": _sha256_file(backup_file),
        "backup_device": backup_dir.stat().st_dev,
        "database_device": database.parent.stat().st_dev,
        "verified": True,
        # Local authentication is necessary but not sufficient for production
        # readiness. The offsite verifier flips this only after remote bytes
        # have been compared against this exact ciphertext.
        "offsite_verified": False,
        "offsite_target": None,
        "offsite_sha256": None,
        "offsite_verified_at": None,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    with exclusive_backup_lock(backup_dir):
        fd, temp_name = tempfile.mkstemp(prefix=".ness-backup-marker-", suffix=".tmp", dir=backup_dir)
        temp_path = Path(temp_name)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb") as stream:
                stream.write(encoded)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp_path, backup_dir / "latest.json")
            _fsync_directory(backup_dir)
        except Exception:
            temp_path.unlink(missing_ok=True)
            raise


def create_backup(database: Path, backup_dir: Path, key: bytes) -> Path:
    if not database.is_absolute() or database.is_symlink() or not database.is_file():
        raise BackupError("DB_PATH must point to an existing absolute regular database file")
    if _has_symlink_component(database.parent) or stat.S_IMODE(database.stat().st_mode) != 0o600:
        raise BackupError("live SQLite database path must be non-symlink and have exact mode 0600")
    _private_directory(backup_dir, create=True)
    if not _on_separate_storage_device(database.parent, backup_dir):
        raise BackupError("backup directory must be mounted on a device separate from the live database")
    fd, snapshot_name = tempfile.mkstemp(prefix=".ness-sqlite-snapshot-", suffix=".tmp", dir=backup_dir)
    os.close(fd)
    snapshot = Path(snapshot_name)
    try:
        os.chmod(snapshot, 0o600)
        source = sqlite3.connect(f"file:{quote(str(database))}?mode=ro", uri=True, timeout=30)
        target = sqlite3.connect(snapshot, timeout=30)
        try:
            source.execute("PRAGMA busy_timeout=30000")
            source.backup(target, pages=256, sleep=0.05)
            target.commit()
        finally:
            target.close()
            source.close()
        _database_integrity(snapshot)
        published = _encrypt_snapshot(snapshot, backup_dir, key)
        try:
            metadata = verify_backup(published, key)
            if metadata.get("database_sha256") != _sha256_file(snapshot):
                raise BackupError("post-write backup verification did not match the live snapshot")
            _write_latest_marker(backup_dir, published, database)
        except Exception:
            published.unlink(missing_ok=True)
            raise
        return published
    except sqlite3.Error as exc:
        raise BackupError("SQLite online backup failed") from exc
    finally:
        snapshot.unlink(missing_ok=True)


def _decrypt_to_temp(backup_file: Path, temp_dir: Path, key: bytes) -> tuple[Path, dict]:
    if backup_file.is_symlink() or not backup_file.is_file():
        raise BackupError("backup must be a regular non-symlink file")
    if stat.S_IMODE(backup_file.stat().st_mode) != 0o600 or _has_symlink_component(backup_file.parent):
        raise BackupError("backup file and its parent path must be private and non-symlink (mode 0600/0700)")
    size = backup_file.stat().st_size
    with backup_file.open("rb") as source:
        magic = source.read(len(MAGIC))
        raw_len = source.read(4)
        if magic != MAGIC or len(raw_len) != 4:
            raise BackupError("invalid NESS encrypted backup header")
        header_len = int.from_bytes(raw_len, "big")
        if not 1 <= header_len <= MAX_HEADER:
            raise BackupError("invalid backup metadata length")
        header_raw = source.read(header_len)
        nonce = source.read(12)
        if len(header_raw) != header_len or len(nonce) != 12 or size < len(MAGIC) + 4 + header_len + 12 + 16:
            raise BackupError("truncated encrypted backup")
        try:
            header = json.loads(header_raw.decode("utf-8"))
        except Exception as exc:
            raise BackupError("invalid backup metadata") from exc
        if (not isinstance(header, dict) or header.get("version") != 1
                or header.get("algorithm") != "AES-256-GCM"
                or not re.fullmatch(r"[0-9a-f]{64}", str(header.get("database_sha256", "")))
                or not isinstance(header.get("database_size"), int) or header["database_size"] < 0):
            raise BackupError("unsupported or invalid backup metadata")
        aad = MAGIC + raw_len + header_raw
        ciphertext_start = source.tell()
        ciphertext_length = size - ciphertext_start - 16
        source.seek(size - 16)
        tag = source.read(16)
        source.seek(ciphertext_start)
        decryptor = Cipher(algorithms.AES(key), modes.GCM(nonce, tag)).decryptor()
        decryptor.authenticate_additional_data(aad)
        fd, temp_name = tempfile.mkstemp(prefix=".ness-restore-", suffix=".sqlite3", dir=temp_dir)
        temp_path = Path(temp_name)
        try:
            os.fchmod(fd, 0o600)
            remaining = ciphertext_length
            with os.fdopen(fd, "wb") as output:
                while remaining:
                    chunk = source.read(min(CHUNK_SIZE, remaining))
                    if not chunk:
                        raise BackupError("truncated encrypted backup payload")
                    remaining -= len(chunk)
                    output.write(decryptor.update(chunk))
                try:
                    output.write(decryptor.finalize())  # authenticates the full backup
                except InvalidTag as exc:
                    raise BackupError("encrypted backup authentication failed (wrong key or tampering)") from exc
                output.flush()
                os.fsync(output.fileno())
            if temp_path.stat().st_size != header["database_size"]:
                raise BackupError("decrypted database size does not match authenticated metadata")
            if _sha256_file(temp_path) != header["database_sha256"]:
                raise BackupError("decrypted database checksum mismatch")
            _database_integrity(temp_path)
            return temp_path, header
        except Exception:
            temp_path.unlink(missing_ok=True)
            raise


def verify_backup(backup_file: Path, key: bytes) -> dict:
    parent = backup_file.parent.resolve(strict=True)
    _private_directory(parent)
    temp, header = _decrypt_to_temp(backup_file, parent, key)
    temp.unlink(missing_ok=True)
    return header


def restore_backup(backup_file: Path, output: Path, key: bytes) -> tuple[Path, dict]:
    if not output.is_absolute() or output.exists() or output.is_symlink():
        raise BackupError("restore output must be an absolute new path; existing files are never replaced")
    if not output.parent.exists() or not output.parent.is_dir() or output.parent.is_symlink():
        raise BackupError("restore output parent must already exist and must not be a symlink")
    if stat.S_IMODE(output.parent.stat().st_mode) != 0o700 or _has_symlink_component(output.parent):
        raise BackupError("restore output parent must be a non-symlink directory with mode 0700")
    temp, header = _decrypt_to_temp(backup_file, output.parent, key)
    try:
        _publish_no_replace(temp, output)
        os.chmod(output, 0o600)
    finally:
        temp.unlink(missing_ok=True)
    return output, header


def prune_backups(directory: Path, retain_days: int) -> int:
    if retain_days < 7 or retain_days > 3650:
        raise BackupError("backup retention must be between 7 and 3650 days")
    _private_directory(directory)
    cutoff = datetime.now(timezone.utc).timestamp() - retain_days * 86400
    candidates = []
    pattern = re.compile(r"^ness-suite-\d{8}T\d{6}Z-[0-9a-f]{8}\.nessbak$")
    for item in directory.iterdir():
        if not pattern.fullmatch(item.name) or item.is_symlink() or not item.is_file():
            continue
        candidates.append(item)
    # Never delete the newest known backup, even when it is older than policy.
    newest = max(candidates, key=lambda item: item.stat().st_mtime, default=None)
    removed = 0
    for item in candidates:
        if item == newest:
            continue
        if item.stat().st_mtime < cutoff:
            item.unlink()
            removed += 1
    if removed:
        _fsync_directory(directory)
    return removed


def main() -> int:
    # Parse protected .env with python-dotenv; never execute it as shell code.
    try:
        from dotenv import load_dotenv
        load_dotenv(ROOT / ".env", override=False)
    except ImportError:
        pass
    parser = argparse.ArgumentParser(description="Encrypted NESS SUITE SQLite backup and verification")
    parser.add_argument("--key-env", default="NESS_BACKUP_ENCRYPTION_KEY", help="environment variable containing a 32-byte base64url key")
    sub = parser.add_subparsers(dest="command", required=True)
    backup = sub.add_parser("backup", help="create an encrypted consistent SQLite snapshot")
    backup.add_argument("--database", type=Path, default=Path(os.environ["DB_PATH"]) if os.environ.get("DB_PATH") else None)
    backup.add_argument("--directory", type=Path, default=Path(os.environ["NESS_BACKUP_DIR"]) if os.environ.get("NESS_BACKUP_DIR") else None)
    verify = sub.add_parser("verify", help="authenticate and integrity-check an encrypted backup")
    verify.add_argument("backup_file", type=Path)
    restore = sub.add_parser("restore", help="decrypt a verified backup to a new path (never overwrites)")
    restore.add_argument("backup_file", type=Path)
    restore.add_argument("--output", required=True, type=Path)
    prune = sub.add_parser("prune", help="remove only old NESS backup files, retaining newest")
    prune.add_argument("--directory", type=Path, default=Path(os.environ.get("NESS_BACKUP_DIR", "")))
    prune.add_argument("--retain-days", type=int, default=30)
    args = parser.parse_args()
    try:
        key = _load_key(args.key_env)
        if args.command == "backup":
            if args.database is None or args.directory is None:
                raise BackupError("DB_PATH and NESS_BACKUP_DIR must be configured")
            result = create_backup(args.database.expanduser(), args.directory.expanduser(), key)
            print(json.dumps({"status": "created", "backup": str(result), "sha256": _sha256_file(result)}))
        elif args.command == "verify":
            header = verify_backup(args.backup_file.expanduser(), key)
            print(json.dumps({"status": "verified", "metadata": header}, sort_keys=True))
        elif args.command == "restore":
            output, header = restore_backup(args.backup_file.expanduser(), args.output.expanduser(), key)
            print(json.dumps({"status": "restored_to_new_file", "output": str(output), "metadata": header}, sort_keys=True))
        else:
            if args.directory is None:
                raise BackupError("NESS_BACKUP_DIR must be configured")
            removed = prune_backups(args.directory.expanduser(), args.retain_days)
            print(json.dumps({"status": "pruned", "removed": removed, "retain_days": args.retain_days}))
        return 0
    except (BackupError, OSError, ValueError) as exc:
        print(f"[NESS backup] BLOCKED: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
