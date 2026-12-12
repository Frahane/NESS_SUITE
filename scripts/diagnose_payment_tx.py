#!/usr/bin/env python3
"""Read-only diagnosis of one NCH transaction against the configured Fiber source.

Prompts for the TXID when omitted so it is not placed in shell history. Never
prints the full TXID or payment address and never mutates payment intents or the
used-transaction ledger.
"""
from __future__ import annotations

import argparse
import getpass
import json
import re
import sqlite3
import sys
from urllib.parse import urlsplit
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
import app as payment_app  # noqa: E402


def _source_label(value: str) -> str:
    parsed = urlsplit(str(value or ""))
    return parsed.hostname or "configured-source"


def _print(label: str, value) -> None:
    print(f"{label}: {value}")


def _report_allocation_matches(outputs) -> bool:
    """Match chain outputs to the permanent xPub intent ledger, read-only."""
    database = Path(config.DB_PATH).expanduser().resolve()
    if not database.is_file():
        _print("Local allocation ledger", "UNAVAILABLE — database file not found")
        return False
    found = False
    try:
        conn = sqlite3.connect(f"file:{database.as_posix()}?mode=ro", uri=True, timeout=5)
        conn.row_factory = sqlite3.Row
        tables = {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
        if "payment_intent_ledger" not in tables:
            _print("Local allocation ledger", "NOT MIGRATED — upgrade the application first")
            return False
        for output in outputs:
            rows = conn.execute(
                "SELECT intent_id,product,plan,amount_nch,status,ledger_state,wallet_id,"
                "derivation_branch,derivation_index,created_at,expires_at "
                "FROM payment_intent_ledger WHERE pay_address=? ORDER BY first_recorded_at",
                (output["dst"],),
            ).fetchall()
            if not rows:
                continue
            found = True
            _print("Allocated destination match", "FOUND")
            _print("Matched output amount (NCH)", output["amount_atomic"])
            for row in rows:
                _print("Intent reference", row["intent_id"])
                _print("Product / plan", f"{row['product']} / {row['plan']}")
                _print("Expected NCH", row["amount_nch"] if row["amount_nch"] is not None else "UNKNOWN — legacy metadata was already purged")
                _print("Intent status", row["status"])
                _print("Ledger completeness", row["ledger_state"])
                _print("Wallet / derivation", f"{row['wallet_id']} / {row['derivation_branch']}/{row['derivation_index']}")
                _print("Intent created", row["created_at"])
                _print("Intent expiry", row["expires_at"] or "UNKNOWN")
                if row["ledger_state"] == "legacy_incomplete":
                    _print("Recovery classification", "LEGACY ALLOCATION — original product, plan and amount cannot be inferred from the xPub allocator")
        conn.close()
    except Exception as exc:
        _print("Local allocation ledger", f"UNAVAILABLE — {type(exc).__name__}")
    if not found:
        _print("Allocated destination match", "NO MATCH IN LOCAL PAYMENT INTENT LEDGER")
    return found


def _load_intent_ledger_record(intent_id: str):
    """Load one permanent intent snapshot through a read-only connection."""
    database = Path(config.DB_PATH).expanduser().resolve()
    if not database.is_file():
        _print("Target intent ledger", "UNAVAILABLE — database file not found")
        return None
    conn = None
    try:
        conn = sqlite3.connect(
            f"file:{database.as_posix()}?mode=ro", uri=True, timeout=5
        )
        conn.row_factory = sqlite3.Row
        tables = {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
        if "payment_intent_ledger" not in tables:
            _print("Target intent ledger", "NOT MIGRATED")
            return None
        row = conn.execute(
            "SELECT intent_id,product,plan,amount_nch,status,ledger_state,"
            "wallet_id,derivation_branch,derivation_index,created_at,expires_at,"
            "pay_address,address_source,chain_genesis_hash,tx_hash "
            "FROM payment_intent_ledger WHERE intent_id=?",
            (intent_id,),
        ).fetchone()
        if not row:
            _print("Target intent ledger", "NOT FOUND")
            return None
        return dict(row)
    except sqlite3.Error as exc:
        _print("Target intent ledger", f"UNAVAILABLE — {type(exc).__name__}")
        return None
    finally:
        if conn is not None:
            conn.close()


def _load_operational_intent_record(intent_id: str, product: str):
    """Load the mutable operational state through a read-only connection."""
    database = Path(config.DB_PATH).expanduser().resolve()
    if not database.is_file():
        _print("Operational intent", "UNAVAILABLE — database file not found")
        return None
    conn = None
    try:
        conn = sqlite3.connect(
            f"file:{database.as_posix()}?mode=ro", uri=True, timeout=5
        )
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT * FROM payment_intents WHERE intent_id=? AND product=?",
            (intent_id, str(product or "").strip().lower()),
        ).fetchone()
        return dict(row) if row else None
    except sqlite3.Error as exc:
        _print("Operational intent", f"UNAVAILABLE — {type(exc).__name__}")
        return None
    finally:
        if conn is not None:
            conn.close()


def _report_exact_intent_match(
    outputs, intent_id, block_timestamp, comparison_address=None, txid=None
):
    """Compare chain outputs to one exact intent and distinguish unpaid from paid.

    The late-recovery predicate is meaningful only before settlement. Once an
    intent is paid, the diagnostic validates the terminal TXID binding instead
    of incorrectly asking whether that paid intent is still eligible for
    recovery.
    """
    row = _load_intent_ledger_record(intent_id)
    if not row:
        return {"record_found": False, "valid": False}

    _print("Target intent", row["intent_id"])
    _print("Target product / plan", f"{row['product']} / {row['plan']}")
    _print("Target intent status", row["status"])
    _print("Target ledger completeness", row["ledger_state"])
    _print("Target wallet derivation", f"{row['wallet_id']} / {row['derivation_branch']}/{row['derivation_index']}")
    _print("Target address source", row["address_source"])
    _print("Target expected NCH", row["amount_nch"] if row["amount_nch"] is not None else "UNKNOWN")

    expected_address = str(row.get("pay_address") or "").strip()
    matched = [item for item in outputs if item["dst"] == expected_address] if expected_address else []
    received = sum(item["amount_atomic"] for item in matched)
    _print("Exact target-intent destination", "MATCH" if matched else "NO MATCH")
    _print("NCH received at target-intent destination", received)

    expected_amount = None
    try:
        raw_amount = row.get("amount_nch")
        if raw_amount is not None:
            expected_amount = int(raw_amount)
            if float(raw_amount) != float(expected_amount) or expected_amount <= 0:
                expected_amount = None
    except (TypeError, ValueError, OverflowError):
        expected_amount = None
    amount_ok = expected_amount is not None and received >= expected_amount
    _print("Target-intent amount check", "PASS" if amount_ok else "FAIL / UNKNOWN")

    if comparison_address:
        manual_match = expected_address == comparison_address.strip()
        _print("Supplied comparison address equals target-intent address", "MATCH" if manual_match else "NO MATCH")
    else:
        manual_match = True

    try:
        created_epoch = payment_app._iso8601_unix_timestamp(row["created_at"], "payment intent creation time")
        time_ok = int(block_timestamp) >= created_epoch
    except Exception:
        time_ok = False
    _print("Transaction block is not before intent creation", "PASS" if time_ok else "FAIL")

    status = str(row.get("status") or "").strip().lower()
    product = str(row.get("product") or "").strip().lower()
    operational = _load_operational_intent_record(intent_id, product)
    eligible = False
    late_xpub = False
    settled = False
    state_binding_ok = False

    if status == "paid":
        # Paid is a terminal state, not a candidate for late-recovery policy.
        # Require the operational row and permanent snapshot to agree, and
        # require both to name the exact TXID supplied to this diagnostic.
        supplied_txid = str(txid or "").strip().lower()
        ledger_txid = str(row.get("tx_hash") or "").strip().lower()
        operational_txid = str((operational or {}).get("tx_hash") or "").strip().lower()
        try:
            snapshot_ok = bool(
                operational
                and payment_app._payment_intent_snapshot_unchanged(operational, row)
            )
        except Exception:
            snapshot_ok = False
        state_binding_ok = bool(
            operational
            and str(operational.get("status") or "").strip().lower() == "paid"
            and supplied_txid
            and ledger_txid == supplied_txid
            and operational_txid == supplied_txid
            and snapshot_ok
        )
        settled = state_binding_ok
        _print(
            "Strict database-backed intent verification policy",
            "NOT APPLICABLE — intent is already in terminal paid state",
        )
        _print("Paid-state operational/ledger agreement", "PASS" if snapshot_ok and operational and str(operational.get("status") or "").lower() == "paid" else "FAIL")
        _print("Settled TXID exact binding", "PASS" if state_binding_ok else "FAIL")
    elif status in {"pending", "expired"}:
        database = Path(config.DB_PATH).expanduser().resolve()
        if database.is_file():
            policy_conn = None
            try:
                policy_conn = sqlite3.connect(
                    f"file:{database.as_posix()}?mode=ro", uri=True, timeout=5
                )
                policy_conn.row_factory = sqlite3.Row
                operational_row = policy_conn.execute(
                    "SELECT * FROM payment_intents WHERE intent_id=? AND product=?",
                    (intent_id, product),
                ).fetchone()
                if operational_row:
                    eligible, late_xpub = payment_app._payment_intent_verification_policy(
                        policy_conn, operational_row, product=product
                    )
            except Exception as exc:
                _print("Strict recovery policy", f"UNAVAILABLE — {type(exc).__name__}")
            finally:
                if policy_conn is not None:
                    policy_conn.close()
        _print("Strict database-backed intent verification policy", "ALLOWED" if eligible else "BLOCKED")
        if status == "expired":
            _print("Expired xPub late-recovery rule", "ELIGIBLE" if late_xpub else "NOT ELIGIBLE")
        state_binding_ok = bool(eligible)
    else:
        _print(
            "Strict database-backed intent verification policy",
            f"NOT APPLICABLE — unsupported terminal status '{status or 'missing'}'",
        )

    valid = bool(matched and amount_ok and manual_match and time_ok and state_binding_ok)
    return {
        "record_found": True,
        "valid": valid,
        "destination_match": bool(matched),
        "amount_ok": amount_ok,
        "manual_address_match": manual_match,
        "intent_time_ok": time_ok,
        "intent_eligible": eligible if status in {"pending", "expired"} else None,
        "settled": settled,
        "intent_status": status,
        "expected_amount": expected_amount,
        "received_amount": received,
        "intent_record": row,
    }



def _report_address_credit_receipt(
    txid: str, intent_id: str, *, intent_record=None, outputs=None, canonical=None
) -> bool:
    """Validate the durable receipt against intent, outputs and canonical block."""
    database = Path(config.DB_PATH).expanduser().resolve()
    if not database.is_file():
        _print("Address-credit receipt", "UNAVAILABLE — database file not found")
        return False
    conn = None
    try:
        conn = sqlite3.connect(f"file:{database.as_posix()}?mode=ro", uri=True, timeout=5)
        conn.row_factory = sqlite3.Row
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='payment_address_credits'"
        ).fetchone()
        if not exists:
            _print("Address-credit receipt", "NOT MIGRATED / NOT RECORDED")
            return False
        rows = conn.execute(
            "SELECT tx_hash,intent_id,product,plan,pay_address,address_source,wallet_id,"
            "derivation_branch,derivation_index,expected_amount_nch,received_amount_nch,"
            "asset_code,chain_genesis_hash,block_seq,block_hash,confirmations,"
            "block_timestamp,outputs_json,credited_at "
            "FROM payment_address_credits WHERE tx_hash=? OR intent_id=?",
            (txid, intent_id),
        ).fetchall()
        if not rows:
            _print("Address-credit receipt", "NOT FOUND — no durable receipt committed")
            return False
        if len(rows) != 1:
            _print("Address-credit receipt", "CONFLICT — more than one binding returned")
            return False
        receipt = dict(rows[0])
        key_binding = receipt["tx_hash"] == txid and receipt["intent_id"] == intent_id
        _print(
            "Address-credit receipt",
            "FOUND — exact TXID/intent key" if key_binding else "CONFLICT — TXID/intent key mismatch",
        )
        _print("Receipt product / plan", f"{receipt['product']} / {receipt['plan']}")
        _print("Receipt address source", receipt["address_source"])
        _print("Receipt wallet / derivation", f"{receipt['wallet_id']} / {receipt['derivation_branch']}/{receipt['derivation_index']}")
        _print("Receipt amount", f"{receipt['received_amount_nch']} NCH (minimum {receipt['expected_amount_nch']} NCH)")
        _print("Receipt asset", receipt["asset_code"])
        _print("Receipt block / confirmations", f"{receipt['block_seq']} / {receipt['confirmations']}")
        _print("Receipt committed at", receipt["credited_at"])

        if not (key_binding and intent_record and isinstance(outputs, list) and isinstance(canonical, dict)):
            _print("Receipt-to-intent/block binding", "NOT VERIFIED — required comparison context unavailable")
            return False

        expected_address = str(intent_record.get("pay_address") or "").strip()
        matched_outputs = [item for item in outputs if str(item.get("dst") or "").strip() == expected_address]
        normalized_outputs = [
            {"dst": expected_address, "amount_atomic": int(item["amount_atomic"])}
            for item in matched_outputs
            if isinstance(item.get("amount_atomic"), int) and not isinstance(item.get("amount_atomic"), bool)
        ]
        normalized_outputs.sort(key=lambda item: (item["dst"], item["amount_atomic"]))
        try:
            stored_outputs = json.loads(receipt.get("outputs_json") or "[]")
            if not isinstance(stored_outputs, list):
                stored_outputs = []
            stored_outputs = sorted(
                [
                    {"dst": str(item["dst"]), "amount_atomic": int(item["amount_atomic"])}
                    for item in stored_outputs
                    if isinstance(item, dict)
                ],
                key=lambda item: (item["dst"], item["amount_atomic"]),
            )
        except (TypeError, ValueError, KeyError, json.JSONDecodeError):
            stored_outputs = []

        received_from_chain = sum(item["amount_atomic"] for item in normalized_outputs)
        expected_amount = int(intent_record.get("amount_nch") or 0)
        current_confirmations = int(canonical.get("confirmations") or 0)
        try:
            receipt_confirmations = int(receipt.get("confirmations") or 0)
        except (TypeError, ValueError):
            receipt_confirmations = 0
        checks = {
            "product": str(receipt["product"] or "").lower() == str(intent_record.get("product") or "").lower(),
            "plan": str(receipt["plan"] or "") == str(intent_record.get("plan") or ""),
            "address": str(receipt["pay_address"] or "") == expected_address and bool(expected_address),
            "address_source": str(receipt["address_source"] or "").lower() == str(intent_record.get("address_source") or "").lower(),
            "wallet_id": str(receipt["wallet_id"] or "") == str(intent_record.get("wallet_id") or ""),
            "derivation": receipt["derivation_branch"] == intent_record.get("derivation_branch") and receipt["derivation_index"] == intent_record.get("derivation_index"),
            "expected_amount": receipt["expected_amount_nch"] == expected_amount and expected_amount > 0,
            "received_amount": receipt["received_amount_nch"] == received_from_chain and received_from_chain >= expected_amount,
            "asset": receipt["asset_code"] == "FIBER_COIN_HOURS",
            "output_records": bool(normalized_outputs) and stored_outputs == normalized_outputs,
            "genesis_snapshot": str(receipt.get("chain_genesis_hash") or "").lower() == str(intent_record.get("chain_genesis_hash") or "").lower(),
            "block_sequence": receipt["block_seq"] == canonical.get("block_seq"),
            "block_hash": str(receipt["block_hash"] or "").lower() == str(canonical.get("block_hash") or "").lower(),
            "block_timestamp": receipt["block_timestamp"] == canonical.get("block_timestamp"),
            "confirmation_observation": 1 <= receipt_confirmations <= current_confirmations,
            "receipt_timestamp": bool(str(receipt.get("credited_at") or "").strip()),
        }
        all_checks = all(checks.values())
        failed = [name for name, passed in checks.items() if not passed]
        _print("Receipt-to-intent/block binding", "PASS" if all_checks else "CONFLICT")
        if failed:
            _print("Receipt binding failures", ",".join(failed))
        return all_checks
    except sqlite3.Error as exc:
        _print("Address-credit receipt", f"UNAVAILABLE — {type(exc).__name__}")
        return False
    finally:
        if conn is not None:
            conn.close()



def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--txid", help="64-character transaction hash (omit to enter it privately)")
    parser.add_argument("--address", help="payment address to compare (optional; never used as a substitute for intent binding)")
    parser.add_argument("--intent-id", help="exact permanent payment intent ID to compare against the chain outputs")
    parser.add_argument("--minimum-nch", type=int, default=80, help="minimum NCH expected for a manual --address comparison (default: 80)")
    args = parser.parse_args(argv)

    txid = (args.txid or getpass.getpass("Transaction hash: ")).strip().lower()
    if txid.startswith("0x"):
        txid = txid[2:]
    if not re.fullmatch(r"[0-9a-f]{64}", txid):
        _print("Result", "FAIL — transaction hash must be exactly 64 hexadecimal characters")
        return 2
    if args.address and args.minimum_nch <= 0:
        _print("Result", "FAIL — minimum NCH must be greater than zero")
        return 2

    try:
        payload, source = payment_app.fetch_transaction(txid)
        payment_app._verify_tx_identity(payload, txid)
        reported_depth, block_seq = payment_app._tx_status(payload)
        canonical = payment_app._verify_canonical_inclusion(txid, block_seq, source)
        payment_app.verify_nch_chain_identity(source)
        outputs = payment_app._extract_asset_outputs(payload, "FIBER_COIN_HOURS")

        _print("Transaction hash", "valid format; exact explorer match")
        _print("Selected chain source", _source_label(source))
        _print("Explorer status", "confirmed")
        _print("Reported confirmation depth", reported_depth)
        _print("Canonical block sequence", canonical["block_seq"])
        _print("Computed confirmation depth", canonical["confirmations"])
        _print("Canonical block proof", "PASS")
        _print("Output records", len(outputs))
        _report_allocation_matches(outputs)

        intent_result = None
        address_receipt_found = False
        if args.intent_id:
            intent_result = _report_exact_intent_match(
                outputs, args.intent_id, canonical["block_timestamp"], args.address, txid=txid
            )
            address_receipt_found = _report_address_credit_receipt(
                txid, args.intent_id,
                intent_record=(intent_result or {}).get("intent_record"),
                outputs=outputs, canonical=canonical,
            )
        elif args.address:
            matches = [row for row in outputs if row["dst"] == args.address.strip()]
            received = sum(row["amount_atomic"] for row in matches)
            _print("User-supplied comparison address", "MATCH" if matches else "NO MATCH")
            _print("NCH received at supplied comparison address", received)
            _print("Minimum requested NCH", args.minimum_nch)
            _print("Amount check", "PASS" if received >= args.minimum_nch else "INSUFFICIENT")
        else:
            _print("Destination check", "NOT RUN — provide --intent-id for an exact intent comparison")

        required = max(1, int(payment_app.PAYMENT_MIN_CONFIRMATIONS))
        _print("Required confirmation depth", required)
        _print("Current canonical confirmation depth", canonical["confirmations"])
        if canonical["confirmations"] < required:
            _print("Result", "PENDING — transaction is canonical but lacks the configured confirmation depth")
            return 1
        if intent_result is not None and not intent_result.get("valid"):
            _print("Result", "FAIL — chain proof does not satisfy the exact target intent or terminal settlement binding")
            return 1
        if intent_result is not None and intent_result.get("settled") and not address_receipt_found:
            _print("Result", "FAIL — intent is marked paid but its exact durable address-credit receipt is missing or inconsistent")
            return 1
        if args.address and not args.intent_id:
            matches = [row for row in outputs if row["dst"] == args.address.strip()]
            received = sum(row["amount_atomic"] for row in matches)
            if not matches or received < args.minimum_nch:
                _print("Result", "FAIL — supplied address/amount comparison did not pass")
                return 1
        if args.intent_id and address_receipt_found and intent_result and intent_result.get("settled"):
            _print("Result", "PASS — canonical proof, paid intent and exact permanent address-credit receipt agree; service entitlement is separate")
        elif args.intent_id and address_receipt_found:
            _print("Result", "PASS — canonical proof and permanent address-credit receipt exist; intent settlement state is separate")
        elif args.intent_id:
            _print("Result", "PASS — chain proof and exact intent destination checks passed; no durable address-credit receipt was found")
        else:
            _print("Result", "PASS — chain proof and requested destination checks passed; no address-credit receipt was checked")
        return 0
    except payment_app.PaymentVerificationError as exc:
        _print("Result", f"FAIL — {type(exc).__name__}: {exc}")
        return 1
    except payment_app.ExplorerUnavailable as exc:
        _print("Result", f"UNAVAILABLE — {getattr(exc, 'kind', 'explorer_down')}")
        return 3
    except Exception as exc:  # diagnostic tool must never dump payloads or secrets
        _print("Result", f"FAIL — unexpected {type(exc).__name__}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
