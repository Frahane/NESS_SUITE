#!/usr/bin/env python3
"""Read-only inspection of payment intent metadata in a restored SQLite snapshot.

Restore an encrypted NESS backup to a NEW path first, then run this command
against that restored copy. It never changes the snapshot or live database.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path
from urllib.parse import quote

INTENT_FIELDS = (
    "intent_id", "product", "plan", "amount_nch", "pay_address", "status",
    "tx_hash", "created_at", "expires_at", "verified_at", "wallet_id",
    "derivation_branch", "derivation_index", "address_source", "chain_genesis_hash",
)
LEDGER_FIELDS = INTENT_FIELDS + (
    "ledger_state", "first_recorded_at", "last_synced_at", "operational_purged_at",
)
ALLOCATOR_FIELDS = (
    "intent_id", "address", "wallet_id", "branch", "derivation_index", "created_at",
)


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(row[1]) for row in conn.execute(f'PRAGMA table_info("{table}")')}


def inspect_snapshot(database: Path, intent_ids: list[str], addresses: list[str] | None = None) -> dict:
    candidate = database.expanduser().absolute()
    if candidate.is_symlink() or not candidate.is_file():
        raise ValueError("snapshot must be an existing regular non-symlink SQLite file")
    path = candidate.resolve(strict=True)
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current = current / part
        if current.is_symlink():
            raise ValueError("snapshot path must not contain symbolic links")

    uri = f"file:{quote(str(path))}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA query_only=ON")
        tables = {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        result: dict = {"database": str(path), "read_only": True, "intents": [], "addresses": []}

        for intent_id in intent_ids:
            entry: dict = {"intent_id": intent_id}
            for table, fields in (
                ("payment_intents", INTENT_FIELDS),
                ("payment_intent_ledger", LEDGER_FIELDS),
                ("nch_address_allocator", ALLOCATOR_FIELDS),
            ):
                if table not in tables:
                    entry[table] = {"available": False}
                    continue
                present = _columns(conn, table)
                key = "intent_id"
                selected = [field for field in fields if field in present]
                row = conn.execute(
                    f'SELECT {", ".join(chr(34)+f+chr(34) for f in selected)} '
                    f'FROM "{table}" WHERE "{key}"=? LIMIT 1', (intent_id,)
                ).fetchone() if key in present else None
                entry[table] = {"available": True, "record": dict(row) if row else None}
            result["intents"].append(entry)

        for address in addresses or []:
            entry = {"address": address}
            for table, key, fields in (
                ("payment_intents", "pay_address", INTENT_FIELDS),
                ("payment_intent_ledger", "pay_address", LEDGER_FIELDS),
                ("nch_address_allocator", "address", ALLOCATOR_FIELDS),
            ):
                if table not in tables:
                    entry[table] = {"available": False}
                    continue
                present = _columns(conn, table)
                selected = [field for field in fields if field in present]
                row = conn.execute(
                    f'SELECT {", ".join(chr(34)+f+chr(34) for f in selected)} '
                    f'FROM "{table}" WHERE "{key}"=? LIMIT 1', (address,)
                ).fetchone() if key in present else None
                entry[table] = {"available": True, "record": dict(row) if row else None}
            result["addresses"].append(entry)
        return result
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True, type=Path,
                        help="path to a restored SQLite snapshot (never the live DB unless explicitly intended)")
    parser.add_argument("--intent-id", action="append", default=[],
                        help="intent ID to inspect; may be supplied more than once")
    parser.add_argument("--address", action="append", default=[],
                        help="receiving address to inspect; may be supplied more than once")
    args = parser.parse_args()
    if not args.intent_id and not args.address:
        parser.error("supply at least one --intent-id or --address")
    try:
        print(json.dumps(inspect_snapshot(args.database, args.intent_id, args.address),
                         indent=2, sort_keys=True, default=str))
        return 0
    except (OSError, sqlite3.Error, ValueError) as exc:
        print(f"[payment snapshot inspection] FAILED: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
