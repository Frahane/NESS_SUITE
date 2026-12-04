#!/usr/bin/env python3
"""Read-only NESS Suite payment configuration and intent-store diagnostics.

Does not print payment addresses, extended public keys, secrets, or transaction IDs.
Use --live to inspect the configured public Explorer / optional direct node.
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402


def _report() -> dict:
    result = {"mode": "xpub" if config.NCH_XPUB_ENABLED else "legacy-address", "checks": []}
    fatal = False

    if config.NCH_XPUB_ENABLED:
        ok = bool(config.NCH_ACCOUNT_XPUB)
        detail = "Account xPub is configured" if ok else "NCH_ACCOUNT_XPUB is empty"
        if ok:
            try:
                from nch_xpub import _parse_extended_key
                parsed = _parse_extended_key(config.NCH_ACCOUNT_XPUB)
                ok = parsed["depth"] == 3 and parsed["child_index"] == 0x80000000
                detail = "Account xPub has the expected depth-3 account-0 structure" if ok else "Account xPub is not at BIP44 account 0' depth 3"
            except Exception as exc:
                ok = False
                detail = f"Account xPub validation failed: {type(exc).__name__}"
        result["checks"].append({"name": "treasury_xpub", "status": "PASS" if ok else "FAIL", "detail": detail})
        fatal = fatal or not ok
    else:
        ok = bool(str(config.NCH_PAYMENT_ADDRESS or "").strip())
        detail = "Legacy treasury receiving address is configured" if ok else "NCH_XPUB_ENABLED=0 but NCH_PAYMENT_ADDRESS is empty"
        result["checks"].append({"name": "legacy_treasury_address", "status": "PASS" if ok else "FAIL", "detail": detail})
        fatal = fatal or not ok

    explorer_urls = list(config.NESS_EXPLORER_URLS or [])
    explorer_ok = bool(explorer_urls) or bool(config.NCH_NODE_URL)
    result["checks"].append({
        "name": "chain_source",
        "status": "PASS" if explorer_ok else "FAIL",
        "detail": (
            f"Preferred PrivateNess node configured; {len(explorer_urls)} public Explorer fallback endpoint(s)"
            if config.NCH_NODE_URL and explorer_ok else
            (f"Public Explorer configured ({len(explorer_urls)} endpoint(s)); no local daemon required"
             if explorer_ok else "No Explorer or direct node configured")
        ),
    })
    fatal = fatal or not explorer_ok

    identity_mode = str(getattr(config, "NCH_PAYMENT_CHAIN_IDENTITY_MODE", "source-bound") or "source-bound").strip().lower()
    result["checks"].append({
        "name": "chain_identity_policy",
        "status": "PASS" if identity_mode in {"source-bound", "strict-genesis"} else "FAIL",
        "detail": identity_mode if identity_mode in {"source-bound", "strict-genesis"} else "Unsupported payment chain identity policy",
    })
    fatal = fatal or identity_mode not in {"source-bound", "strict-genesis"}
    if identity_mode == "source-bound":
        result["checks"].append({
            "name": "chain_genesis",
            "status": "PASS",
            "detail": "No static genesis pin required; settlement verifies transaction, block inclusion, head and confirmations against the selected source.",
        })
    else:
        env_hash = str(config.NCH_CHAIN_GENESIS_HASH or "").strip().lower()
        if env_hash and not re.fullmatch(r"[0-9a-f]{64}", env_hash):
            result["checks"].append({"name": "chain_genesis", "status": "FAIL", "detail": "NCH_CHAIN_GENESIS_HASH has invalid format"})
            fatal = True
        else:
            db_info = {"status": "WARN", "detail": "Genesis strict pin is not yet initialized"}
            try:
                conn = sqlite3.connect(config.DB_PATH, timeout=15)
                conn.execute("PRAGMA busy_timeout=15000")
                exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='nch_chain_identity'").fetchone()
                row = conn.execute("SELECT genesis_hash FROM nch_chain_identity WHERE singleton_id=1").fetchone() if exists else None
                if env_hash and row and str(row[0]).lower() != env_hash:
                    db_info = {"status": "FAIL", "detail": "dotenv genesis conflicts with immutable database pin"}
                    fatal = True
                elif env_hash or row:
                    db_info = {"status": "PASS", "detail": "Genesis identity is pinned (hash withheld)"}
                conn.close()
            except sqlite3.Error as exc:
                db_info = {"status": "WARN", "detail": f"Payment database is not initialized or readable: {type(exc).__name__}"}
            result["checks"].append({"name": "chain_genesis", **db_info})

    try:
        conn = sqlite3.connect(config.DB_PATH, timeout=15)
        conn.execute("PRAGMA busy_timeout=15000")
        cols = {r[1] for r in conn.execute("PRAGMA table_info(payment_intents)").fetchall()}
        if cols:
            now = datetime.now(timezone.utc).isoformat()
            row = conn.execute(
                "SELECT COUNT(*), SUM(CASE WHEN status='pending' AND expires_at < ? THEN 1 ELSE 0 END) FROM payment_intents",
                (now,),
            ).fetchone()
            result["intent_store"] = {"schema": "present", "total_intents": int(row[0] or 0), "expired_pending": int(row[1] or 0)}
            result["checks"].append({"name": "payment_intent_schema", "status": "PASS", "detail": "Core payment intent table is present"})
        else:
            result["intent_store"] = {"schema": "missing"}
            result["checks"].append({"name": "payment_intent_schema", "status": "FAIL", "detail": "payment_intents table is missing; start the application to run migrations"})
            fatal = True
        conn.close()
    except sqlite3.Error as exc:
        result["checks"].append({"name": "payment_database", "status": "FAIL", "detail": f"Database check failed: {type(exc).__name__}"})
        fatal = True

    result["overall"] = "FAIL" if fatal else "READY_OR_AUTO_DISCOVER"
    result["secrets_printed"] = False
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="also test the configured chain source and genesis endpoint")
    args = parser.parse_args(argv)
    report = _report()
    identity_mode = str(getattr(config, "NCH_PAYMENT_CHAIN_IDENTITY_MODE", "source-bound") or "source-bound").strip().lower()
    if args.live:
        try:
            import app as payment_app
            ok, detail = payment_app.probe_explorer()
            if not ok:
                raise RuntimeError(str(detail.get("connectivity") or "chain source unavailable"))
            report["live_chain"] = {
                "status": "PASS",
                "mode": detail.get("mode", "configured-source"),
                "coin_name": detail.get("coin"),
                "ticker": detail.get("ticker"),
                "coin_hours_ticker": detail.get("hours_ticker"),
                "head_sequence": detail.get("head_seq"),
                "genesis_pin_required": identity_mode == "strict-genesis",
                "source_url": detail.get("url"),
            }
        except Exception as exc:
            report["live_chain"] = {"status": "FAIL", "detail": f"{type(exc).__name__}: {exc}"}
            report["overall"] = "FAIL"
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["overall"] != "FAIL" else 2


if __name__ == "__main__":
    raise SystemExit(main())
