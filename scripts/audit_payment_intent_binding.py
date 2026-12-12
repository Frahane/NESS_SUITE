#!/usr/bin/env python3
"""Read-only forensic audit of one NESS SUITE payment intent's xPub bindings.

This utility intentionally does not import app.py, initialize schemas, write to
SQLite, call an explorer, credit a service, or expose full receiving addresses.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import sqlite3
import sys
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

EXPECTED_PROFILE = "bip44-skycoin-coin8000-account0-external"


def parse_time(raw: object) -> datetime:
    value = str(raw or "").strip()
    if not value:
        raise ValueError("missing timestamp")
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        result = result.replace(tzinfo=timezone.utc)
    return result.astimezone(timezone.utc)


def fingerprint(value: object) -> str:
    text = str(value or "").encode("utf-8")
    return hashlib.sha256(text).hexdigest()[:16] if text else "<empty>"


def table_exists(db: sqlite3.Connection, name: str) -> bool:
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def get(row, key, default=None):
    if row is None:
        return default
    try:
        return row[key]
    except (KeyError, IndexError, TypeError):
        return default


def check(name: str, ok: bool, detail: str = "") -> bool:
    print(f"{'PASS' if ok else 'FAIL'} | {name}" + (f" | {detail}" if detail else ""))
    return bool(ok)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--intent-id", required=True)
    parser.add_argument("--txid", default="", help="Optional TXID to inspect receipt binding")
    parser.add_argument("--database", default="", help="Optional explicit SQLite path; otherwise uses config.DB_PATH")
    args = parser.parse_args()

    if not re.fullmatch(r"[A-Za-z0-9_-]{8,160}", args.intent_id):
        print("FATAL | invalid intent ID format")
        return 2
    txid = args.txid.strip().lower().removeprefix("0x")
    if txid and not re.fullmatch(r"[0-9a-f]{64}", txid):
        print("FATAL | TXID must be 64 hexadecimal characters")
        return 2

    root = Path(__file__).resolve().parents[1]
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    try:
        import config  # configuration only; deliberately do not import app.py
        from payment_intents import payment_intent_late_xpub_recovery_allowed
    except Exception as exc:
        print(f"FATAL | could not load payment identity policy: {type(exc).__name__}")
        return 2

    database = args.database.strip() or str(config.DB_PATH)
    chain_mode = str(getattr(config, "NCH_PAYMENT_CHAIN_IDENTITY_MODE", "") or "").strip().lower()

    path = Path(database).expanduser().resolve()
    print("MODE | READ ONLY — no migration, no mutation, no chain calls")
    print(f"DATABASE | {path}")
    if not path.is_file():
        print("FATAL | database file not found")
        return 2

    uri = f"file:{path.as_posix()}?mode=ro"
    db = sqlite3.connect(uri, uri=True, timeout=5)
    db.row_factory = sqlite3.Row
    failures = 0

    def add(name, ok, detail=""):
        nonlocal failures
        failures += 0 if check(name, ok, detail) else 1

    try:
        required = ("payment_intents", "payment_intent_ledger", "nch_address_allocator", "nch_wallet_registry")
        for table in required:
            add(f"table:{table}", table_exists(db, table))
        if not all(table_exists(db, t) for t in required):
            print(f"SUMMARY | BLOCKED | missing required table(s); failures={failures}")
            return 1

        op = db.execute(
            "SELECT * FROM payment_intents WHERE intent_id=? AND product='mail'",
            (args.intent_id,),
        ).fetchone()
        led = db.execute(
            "SELECT * FROM payment_intent_ledger WHERE intent_id=?",
            (args.intent_id,),
        ).fetchone()
        alloc = db.execute(
            "SELECT * FROM nch_address_allocator WHERE intent_id=?",
            (args.intent_id,),
        ).fetchone()
        add("operational_intent:exists", op is not None)
        add("permanent_ledger:exists", led is not None)
        add("xpub_allocator:exists", alloc is not None)
        if op is None or led is None or alloc is None:
            print(f"SUMMARY | BLOCKED | missing intent binding row(s); failures={failures}")
            return 1

        reg = db.execute(
            "SELECT * FROM nch_wallet_registry WHERE wallet_id=?",
            (str(get(op, "wallet_id", "") or ""),),
        ).fetchone()
        add("wallet_registry:exists", reg is not None)

        intent_id = str(get(op, "intent_id", "") or "")
        product = str(get(op, "product", "") or "").lower()
        status = str(get(op, "status", "") or "").lower()
        source = str(get(op, "address_source", "") or "").lower()
        wallet_id = str(get(op, "wallet_id", "") or "")
        address = str(get(op, "pay_address", "") or "")
        plan = str(get(op, "plan", "") or "")
        created_raw = str(get(op, "created_at", "") or "")
        expires_raw = str(get(op, "expires_at", "") or "")
        genesis = str(get(op, "chain_genesis_hash", "") or "").lower()
        tx_hash = str(get(op, "tx_hash", "") or "").strip()
        try:
            branch = int(get(op, "derivation_branch"))
        except (TypeError, ValueError):
            branch = -1
        try:
            index = int(get(op, "derivation_index"))
        except (TypeError, ValueError):
            index = -1
        try:
            amount = Decimal(str(get(op, "amount_nch")))
            amount_ok = amount.is_finite() and amount > 0 and amount == amount.to_integral_value()
        except (InvalidOperation, TypeError, ValueError):
            amount = Decimal(0)
            amount_ok = False

        add("intent:product_is_mail", product == "mail", product or "<empty>")
        add("intent:status_pending_or_expired", status in {"pending", "expired"}, status or "<empty>")
        add("intent:address_source_xpub", source == "xpub", source or "<empty>")
        add("intent:wallet_id_present", bool(wallet_id), wallet_id or "<empty>")
        add("intent:plan_present", bool(plan), plan or "<empty>")
        add("intent:address_present", bool(address), f"sha256:{fingerprint(address)}")
        add("intent:amount_positive_integer", amount_ok, str(amount))
        add("intent:branch_zero", branch == 0, str(branch))
        add("intent:index_nonnegative", index >= 0, str(index))
        add("intent:unclaimed_txid", not tx_hash, "set" if tx_hash else "empty")
        ledger_genesis_value = str(get(led, "chain_genesis_hash", "") or "").strip().lower()
        genesis_shape_ok = bool(re.fullmatch(r"[0-9a-f]{64}", genesis)) if genesis else False
        if genesis:
            identity_binding_ok = genesis_shape_ok and ledger_genesis_value == genesis
            identity_binding_detail = "matching-genesis-pin" if identity_binding_ok else "genesis-pin-invalid-or-conflicting"
        else:
            identity_binding_ok = chain_mode == "source-bound" and not ledger_genesis_value
            identity_binding_detail = (
                "source-bound: no static genesis pin by design"
                if identity_binding_ok else "empty-genesis-not-permitted-by-active-policy-or-ledger-conflict"
            )
        add(
            "intent:chain_identity_policy_binding", identity_binding_ok,
            f"mode={chain_mode or '<unknown>'} state={identity_binding_detail}",
        )

        try:
            created = parse_time(created_raw)
            expires = parse_time(expires_raw)
            now = datetime.now(timezone.utc)
            add("intent:timestamps_parse", True)
            add("intent:expires_after_created", expires > created)
            add("intent:expired_at_runtime", expires <= now, f"now={now.isoformat()} expiry={expires.isoformat()}")
        except Exception as exc:
            add("intent:timestamps_parse", False, type(exc).__name__)

        add("ledger:state_complete", str(get(led, "ledger_state", "") or "") == "complete", str(get(led, "ledger_state", "") or "<empty>"))
        comparisons = {
            "product": (str(get(led, "product", "") or "").lower(), product),
            "plan": (str(get(led, "plan", "") or ""), plan),
            "pay_address": (str(get(led, "pay_address", "") or ""), address),
            "status": (str(get(led, "status", "") or "").lower(), status),
            "created_at": (str(get(led, "created_at", "") or ""), created_raw),
            "expires_at": (str(get(led, "expires_at", "") or ""), expires_raw),
            "wallet_id": (str(get(led, "wallet_id", "") or ""), wallet_id),
            "address_source": (str(get(led, "address_source", "") or "").lower(), source),
            "chain_genesis_hash": (str(get(led, "chain_genesis_hash", "") or "").lower(), genesis),
        }
        for field, (left, right) in comparisons.items():
            detail = f"ledger={fingerprint(left)} operational={fingerprint(right)}" if field in {"pay_address", "chain_genesis_hash"} else f"ledger={left!r} operational={right!r}"
            add(f"ledger_matches_operational:{field}", left == right, detail)
        try:
            ledger_amount = Decimal(str(get(led, "amount_nch")))
            same_amount = ledger_amount.is_finite() and ledger_amount == amount
        except (InvalidOperation, TypeError, ValueError):
            same_amount = False
        add("ledger_matches_operational:amount_nch", same_amount)
        add("ledger_matches_operational:derivation_branch", get(led, "derivation_branch") == branch)
        add("ledger_matches_operational:derivation_index", get(led, "derivation_index") == index)
        add("ledger:unclaimed_txid", not str(get(led, "tx_hash", "") or "").strip())

        add("allocator:wallet_id", str(get(alloc, "wallet_id", "") or "") == wallet_id)
        add("allocator:branch", get(alloc, "branch") == branch)
        add("allocator:index", get(alloc, "derivation_index") == index)
        alloc_address = str(get(alloc, "address", "") or "")
        add("allocator:address", alloc_address == address, f"allocator={fingerprint(alloc_address)} intent={fingerprint(address)}")
        alloc_created = str(get(alloc, "created_at", "") or "")
        add("allocator:created_at_exact", alloc_created == created_raw,
            f"allocator={alloc_created!r} intent={created_raw!r}")

        profile = str(get(reg, "derivation_profile", "") or "") if reg else ""
        add("wallet_registry:derivation_profile", profile == EXPECTED_PROFILE, profile or "<empty>")

        # Execute the exact production eligibility predicate on this same
        # read-only connection. The detailed checks above explain individual
        # bindings; this prevents the diagnostic from drifting away from the
        # API's authoritative policy.
        strict_policy_allowed = payment_intent_late_xpub_recovery_allowed(
            db, op, product=product,
        )
        add(
            "strict_policy:late_xpub_recovery_allowed",
            strict_policy_allowed,
            "same production predicate used by payment verification",
        )

        if txid:
            if table_exists(db, "payment_address_credits"):
                rows = db.execute(
                    "SELECT tx_hash,intent_id,product,received_amount_nch,pay_address,address_source "
                    "FROM payment_address_credits WHERE tx_hash=? OR intent_id=?",
                    (txid, args.intent_id),
                ).fetchall()
                exact = len(rows) == 1 and rows[0]["tx_hash"] == txid and rows[0]["intent_id"] == args.intent_id
                print(f"RECEIPT | {'FOUND_EXACT' if exact else 'NOT_FOUND_OR_CONFLICT'} | rows={len(rows)}")
                if len(rows) == 1:
                    print(f"RECEIPT_BINDING | product={rows[0]['product']} | amount={rows[0]['received_amount_nch']} | address_sha256={fingerprint(rows[0]['pay_address'])} | source={rows[0]['address_source']}")
            else:
                print("RECEIPT | TABLE_NOT_FOUND")

        print(f"SUMMARY | {'ELIGIBLE' if failures == 0 else 'BLOCKED'} | failed_checks={failures}")
        return 0 if failures == 0 else 1
    except sqlite3.Error as exc:
        print(f"FATAL | SQLite read error: {type(exc).__name__}")
        return 2
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
