"""Atomic payment-intent creation with per-intent NCH receiving addresses.

The xPub is a watch-only deployment secret-in-the-privacy-sense (not a spending
secret): it is never persisted, logged, returned to clients, or embedded in an
archive. When xPub mode is enabled, any configuration/derivation failure blocks
intent creation. There is deliberately no static-address fallback.
"""
from __future__ import annotations

import logging
import json
import hashlib
import re
import secrets
import sqlite3
from decimal import Decimal, InvalidOperation
from datetime import datetime, timedelta, timezone
from typing import Any

import config
from nch_xpub import allocate_receiving_address, XPubError

_PAYMENT_LOG = logging.getLogger("ness.payments")
_PAYMENT_USER_MESSAGE = "We couldn't prepare your payment right now. Please try again shortly."
_CHECKOUT_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{32,128}$")
_CHECKOUT_OWNER_RE = re.compile(r"^[A-Za-z0-9:_-]{8,192}$")


def payment_intent_failure_response(surface: str, exc: BaseException) -> tuple[dict[str, str | bool], int]:
    """Log operator-only diagnostics and return a deliberately non-technical response.

    Never include exception text, internal codes, wallet data, endpoint details or
    database paths in a customer-facing response. A short reference stays in the
    server log only so an operator can correlate a report without exposing
    infrastructure details to the user.
    """
    reference = secrets.token_hex(6)
    label = re.sub(r"[^a-z0-9_.-]", "_", str(surface or "payment")[:40].lower()) or "payment"
    code = exc.code if isinstance(exc, PaymentIntentError) else "unexpected_payment_failure"
    if code == "checkout_binding_conflict":
        return ({"success": False, "error": "checkout_key_conflict", "message": "The saved payment session does not match this plan. Do not pay again; contact support."}, 409)
    if code == "checkout_identity_invalid":
        return ({"success": False, "error": "checkout_identity_invalid"}, 400)
    cause = type(exc.__cause__).__name__ if getattr(exc, "__cause__", None) is not None else "none"
    _PAYMENT_LOG.error(
        "payment_intent_failed reference=%s surface=%s code=%s exception=%s cause=%s",
        reference, label, code, type(exc).__name__, cause,
    )
    return ({
        "success": False,
        "error": "payment_unavailable",
        "message": _PAYMENT_USER_MESSAGE,
    }, 503)


class PaymentIntentError(RuntimeError):
    """A payment intent could not be created safely, with a stable diagnostic code."""



    def __init__(self, message: str, code: str | None = None):
        super().__init__(message)
        self.code = code or self._classify(message)
        # Kept for compatibility with existing callers. This is intentionally
        # generic: detailed causes belong only in server-side diagnostics.
        self.public_message = _PAYMENT_USER_MESSAGE

    @staticmethod
    def _classify(message: str) -> str:
        value = str(message or "").lower()
        if "no payment address is configured" in value:
            return "treasury_address_missing"
        if "nch_account_xpub" in value and "not configured" in value:
            return "treasury_xpub_missing"
        if "wallet identifier is not configured" in value:
            return "treasury_xpub_wallet_id_missing"
        if "xpub address allocation failed" in value:
            return "treasury_xpub_invalid"
        if "could not verify privateness" in value or "no configured privateness chain source" in value:
            return "chain_source_unavailable"
        if "genesis" in value or "chain identity" in value:
            return "chain_identity_conflict"
        if "schema is unavailable" in value or "schema migration" in value:
            return "payment_schema_missing"
        if "database is locked" in value or "database table is locked" in value:
            return "payment_database_busy"
        if "could not atomically create" in value or "could not persist" in value:
            return "payment_storage_error"
        if "invalid" in value or "must be" in value:
            return "payment_configuration_invalid"
        return "payment_intent_failed"


def resolve_chain_genesis_hash(db: sqlite3.Connection) -> str:
    """Return the optional strict genesis pin for an intent.

    The default source-bound policy deliberately does not inspect the chain or
    demand a genesis hash while creating a payment intent. This keeps checkout
    creation independent of explorer metadata and allows the same Fiber payment
    engine to follow the operator-selected remote node/explorer. Settlement
    remains bound to the transaction's selected source for TX, block and head
    proof. Legacy genesis columns remain in the schema for historical records,
    but the production payment-intent path never discovers or requires a pin.
    """
    if str(getattr(config, "NCH_PAYMENT_CHAIN_IDENTITY_MODE", "source-bound")) != "strict-genesis":
        return ""
    if db.in_transaction:
        raise PaymentIntentError("Chain identity must be resolved before opening a payment transaction")

    configured = str(config.NCH_CHAIN_GENESIS_HASH or "").strip().lower()
    if configured and not re.fullmatch(r"[0-9a-f]{64}", configured):
        raise PaymentIntentError("NCH_CHAIN_GENESIS_HASH must be empty or an exact 64-character genesis hash")

    try:
        table_exists = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='nch_chain_identity'"
        ).fetchone()
        if not table_exists:
            # Serialize the one-time schema migration. Two first requests must
            # not race to create the same table outside a writer transaction.
            db.execute("BEGIN IMMEDIATE")
            try:
                table_exists = db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='nch_chain_identity'"
                ).fetchone()
                if not table_exists:
                    db.execute("""CREATE TABLE nch_chain_identity (
                        singleton_id INTEGER PRIMARY KEY CHECK(singleton_id = 1),
                        genesis_hash TEXT NOT NULL CHECK(length(genesis_hash) = 64),
                        coin_name TEXT NOT NULL DEFAULT '',
                        ticker TEXT NOT NULL DEFAULT '',
                        hours_ticker TEXT NOT NULL DEFAULT '',
                        source_mode TEXT NOT NULL DEFAULT '',
                        source_url TEXT NOT NULL DEFAULT '',
                        verified_at TEXT NOT NULL
                    )""")
                db.commit()
            except Exception:
                db.rollback()
                raise
        row = db.execute(
            "SELECT genesis_hash,coin_name,ticker,hours_ticker,source_mode,source_url "
            "FROM nch_chain_identity WHERE singleton_id=1"
        ).fetchone()
        if row:
            pinned = str(row[0] or "").strip().lower()
            if not re.fullmatch(r"[0-9a-f]{64}", pinned):
                raise PaymentIntentError("Stored PrivateNess chain identity is malformed; operator repair is required")
            if configured and configured != pinned:
                raise PaymentIntentError("NCH_CHAIN_GENESIS_HASH conflicts with the immutable database chain pin")
            return pinned

        # With no database pin, a configured .env genesis is accepted as the
        # operator's explicit pin. Otherwise discover it from the public API.
        if configured:
            discovered = {
                "genesis_hash": configured,
                "coin_name": str(config.NCH_CHAIN_EXPECTED_COIN_NAME or ""),
                "ticker": str(config.NCH_CHAIN_EXPECTED_TICKER or ""),
                "coin_hours_ticker": str(config.NCH_CHAIN_EXPECTED_HOURS_TICKER or ""),
                "source_mode": "dotenv-pinned",
                "source_url": "",
            }
        else:
            from scripts.inspect_nch_chain import inspect_configured_chain
            try:
                discovered = inspect_configured_chain()
            except Exception as exc:
                raise PaymentIntentError(
                    "Could not verify PrivateNess through the configured public Explorer; "
                    "payment intent was not created. Check NESS_EXPLORER_URLS and network access."
                ) from exc

        genesis = str(discovered.get("genesis_hash") or "").strip().lower()
        if not re.fullmatch(r"[0-9a-f]{64}", genesis):
            raise PaymentIntentError("Configured chain source did not provide a valid sequence-0 genesis hash")
        if configured and genesis != configured:
            raise PaymentIntentError("Discovered PrivateNess genesis differs from NCH_CHAIN_GENESIS_HASH")

        # Persist via a tiny independent transaction. Concurrent first requests
        # may inspect simultaneously, but only one immutable pin can win.
        db.execute("BEGIN IMMEDIATE")
        try:
            current = db.execute(
                "SELECT genesis_hash FROM nch_chain_identity WHERE singleton_id=1"
            ).fetchone()
            if current:
                pinned = str(current[0] or "").strip().lower()
                if pinned != genesis:
                    raise PaymentIntentError("Concurrent chain discovery returned conflicting genesis identities")
            else:
                db.execute(
                    "INSERT INTO nch_chain_identity "
                    "(singleton_id,genesis_hash,coin_name,ticker,hours_ticker,source_mode,source_url,verified_at) "
                    "VALUES (1,?,?,?,?,?,?,?)",
                    (genesis, str(discovered.get("coin_name") or ""),
                     str(discovered.get("ticker") or ""),
                     str(discovered.get("coin_hours_ticker") or ""),
                     str(discovered.get("source_mode") or ""),
                     str(discovered.get("source_url") or ""),
                     datetime.now(timezone.utc).isoformat()),
                )
            db.commit()
        except Exception:
            db.rollback()
            raise
        return genesis
    except PaymentIntentError:
        if db.in_transaction:
            db.rollback()
        raise
    except sqlite3.Error as exc:
        if db.in_transaction:
            db.rollback()
        locked = isinstance(exc, sqlite3.OperationalError) and "locked" in str(exc).lower()
        raise PaymentIntentError(
            "Payment database is temporarily busy while pinning chain identity" if locked
            else "Could not persist the verified PrivateNess chain identity",
            code="payment_database_busy" if locked else "payment_storage_error",
        ) from exc


def _ensure_payment_intent_schema(db: sqlite3.Connection) -> None:
    """Apply compatibility migrations only when columns/indexes are missing."""
    cols = {row[1] for row in db.execute("PRAGMA table_info(payment_intents)").fetchall()}
    if not cols:
        raise PaymentIntentError("Core payment_intents schema is unavailable")
    migrations = (
        ("product", "TEXT NOT NULL DEFAULT 'mail'"),
        ("wallet_id", "TEXT"),
        ("derivation_branch", "INTEGER"),
        ("derivation_index", "INTEGER"),
        ("address_source", "TEXT NOT NULL DEFAULT 'legacy'"),
        ("chain_genesis_hash", "TEXT"),
    )
    missing = [(name, decl) for name, decl in migrations if name not in cols]
    index_exists = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='index' AND name='idx_payment_intents_xpub_path'"
    ).fetchone()
    if not missing and index_exists:
        return
    if db.in_transaction:
        raise PaymentIntentError("Payment intent schema migration cannot run inside another transaction")
    db.execute("BEGIN IMMEDIATE")
    try:
        cols = {row[1] for row in db.execute("PRAGMA table_info(payment_intents)").fetchall()}
        for name, declaration in migrations:
            if name not in cols:
                db.execute(f"ALTER TABLE payment_intents ADD COLUMN {name} {declaration}")
        db.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_payment_intents_xpub_path "
            "ON payment_intents(wallet_id, derivation_branch, derivation_index) "
            "WHERE wallet_id IS NOT NULL AND derivation_branch IS NOT NULL AND derivation_index IS NOT NULL"
        )
        db.commit()
    except Exception:
        db.rollback()
        raise



def _ensure_payment_checkout_schema(db: sqlite3.Connection) -> None:
    """Create the permanent idempotency map for first-party payment checkouts.

    The map intentionally outlives operational payment-intent retention. A lost
    HTTP response or a browser restart must never allocate a second address for
    the same checkout operation. The opaque checkout key is additionally bound
    to an application/device or authenticated wallet owner.
    """
    if db.in_transaction:
        raise PaymentIntentError("Payment checkout schema migration requires transaction ownership")
    try:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS payment_checkout_keys (
            product TEXT NOT NULL,
            checkout_owner TEXT NOT NULL,
            checkout_key_hash TEXT NOT NULL,
            intent_id TEXT NOT NULL UNIQUE,
            plan TEXT NOT NULL,
            amount_nch INTEGER NOT NULL CHECK(amount_nch > 0),
            created_at TEXT NOT NULL,
            PRIMARY KEY(product, checkout_owner, checkout_key_hash)
        )""")
        db.execute("CREATE INDEX IF NOT EXISTS idx_payment_checkout_intent ON payment_checkout_keys(intent_id)")
        db.commit()
    except Exception as exc:
        db.rollback()
        locked = isinstance(exc, sqlite3.OperationalError) and "locked" in str(exc).lower()
        raise PaymentIntentError(
            "Payment database is temporarily busy while preparing checkout recovery" if locked
            else "Could not initialize permanent payment checkout recovery",
            code="payment_database_busy" if locked else "payment_checkout_schema_failed",
        ) from exc


def _payment_intent_public_record(row, *, resumed: bool = False) -> dict[str, Any]:
    """Return the stable server record required to resume an existing checkout."""
    keys = set(row.keys()) if hasattr(row, "keys") else set(row)
    result = {
        "intent_id": row["intent_id"],
        "product": row["product"],
        "plan": row["plan"],
        "amount_nch": row["amount_nch"],
        "pay_address": row["pay_address"],
        "created_at": row["created_at"],
        "expires_at": row["expires_at"],
        "status": row["status"],
        "address_source": row["address_source"] if "address_source" in keys else "unknown",
        "chain_genesis_hash": row["chain_genesis_hash"] if "chain_genesis_hash" in keys else "",
        "wallet_id": row["wallet_id"] if "wallet_id" in keys else None,
        "derivation_branch": row["derivation_branch"] if "derivation_branch" in keys else None,
        "derivation_index": row["derivation_index"] if "derivation_index" in keys else None,
        "resumed": bool(resumed),
    }
    if "ledger_state" in keys:
        result["ledger_state"] = row["ledger_state"]
    if "tx_hash" in keys:
        result["tx_hash"] = row["tx_hash"]
    return result



def _ensure_payment_pricing_schema(db: sqlite3.Connection) -> None:
    """Create immutable USDT→NCH pricing snapshots bound to payment intents.

    Snapshots outlive the operational intent retention window and are never
    rewritten when the XBTS market moves.
    """
    if db.in_transaction:
        raise PaymentIntentError("Payment pricing schema migration requires transaction ownership")
    try:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS payment_intent_pricing (
            intent_id TEXT PRIMARY KEY,
            product TEXT NOT NULL,
            plan TEXT NOT NULL,
            catalog_price_usdt TEXT NOT NULL,
            settlement_asset TEXT NOT NULL,
            settlement_amount INTEGER NOT NULL CHECK(settlement_amount > 0),
            pricing_json TEXT NOT NULL,
            recorded_at TEXT NOT NULL
        )""")
        db.execute("""CREATE TRIGGER IF NOT EXISTS trg_payment_pricing_immutable_update
            BEFORE UPDATE ON payment_intent_pricing BEGIN
            SELECT RAISE(ABORT, 'payment pricing snapshots are immutable'); END""")
        db.execute("""CREATE TRIGGER IF NOT EXISTS trg_payment_pricing_immutable_delete
            BEFORE DELETE ON payment_intent_pricing BEGIN
            SELECT RAISE(ABORT, 'payment pricing snapshots are immutable'); END""")
        db.commit()
    except Exception as exc:
        db.rollback()
        raise PaymentIntentError(
            "Could not initialize immutable payment pricing snapshots",
            code="payment_pricing_schema_failed",
        ) from exc


def _attach_payment_pricing_snapshot(db: sqlite3.Connection, result: dict[str, Any]) -> dict[str, Any]:
    intent_id = str(result.get("intent_id") or "")
    if not intent_id:
        return result
    try:
        row = db.execute(
            "SELECT catalog_price_usdt,settlement_asset,settlement_amount,pricing_json "
            "FROM payment_intent_pricing WHERE intent_id=?", (intent_id,)
        ).fetchone()
        if not row:
            return result
        snapshot = json.loads(row["pricing_json"] or "{}")
        if not isinstance(snapshot, dict):
            return result
        result["catalog_price_usdt"] = str(row["catalog_price_usdt"])
        result["settlement_asset"] = str(row["settlement_asset"])
        result["amount_nch"] = int(row["settlement_amount"])
        result["pricing_snapshot"] = snapshot
    except (sqlite3.Error, TypeError, ValueError, KeyError, json.JSONDecodeError):
        # A missing/corrupt pricing record is not reconstructed from the live market.
        result["pricing_snapshot_missing"] = True
    return result

def ensure_payment_intent_ledger(db: sqlite3.Connection) -> None:
    """Create a durable financial-intent ledger and backfill recoverable history.

    The operational ``payment_intents`` table may be pruned after its 90-day
    retention window. The ledger is independent of that table and preserves
    the immutable address/price/product binding for reconciliation. Legacy
    allocator rows whose operational intent was already deleted are retained
    as explicitly incomplete records; missing commercial metadata is never
    guessed.
    """
    if db.in_transaction:
        raise PaymentIntentError("Payment intent ledger migration requires transaction ownership")
    expected_triggers = {
        "trg_payment_intents_ledger_insert",
        "trg_payment_intents_ledger_update",
        "trg_payment_intents_ledger_delete",
    }
    present_triggers = {row[0] for row in db.execute(
        "SELECT name FROM sqlite_master WHERE type='trigger' AND name IN (?,?,?)",
        tuple(sorted(expected_triggers)),
    ).fetchall()}
    ledger_exists = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='payment_intent_ledger'"
    ).fetchone()
    if ledger_exists and present_triggers == expected_triggers:
        # Avoid a write transaction when all operational intents and xPub
        # allocations are already mirrored. If an interrupted legacy repair or
        # operator restore introduced drift, fall through to idempotent backfill.
        drift = db.execute("""
            SELECT 1
              FROM payment_intents p
              LEFT JOIN payment_intent_ledger l ON l.intent_id=p.intent_id
             WHERE l.intent_id IS NULL
                OR l.ledger_state<>'complete'
                OR l.pay_address<>p.pay_address
                OR l.product<>p.product
                OR l.plan<>p.plan
                OR CAST(l.amount_nch AS REAL)<>CAST(p.amount_nch AS REAL)
                OR l.status<>p.status
             LIMIT 1
        """).fetchone()
        if not drift:
            allocator_exists = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='nch_address_allocator'"
            ).fetchone()
            if allocator_exists:
                drift = db.execute("""
                    SELECT 1
                      FROM nch_address_allocator a
                      LEFT JOIN payment_intent_ledger l ON l.intent_id=a.intent_id
                     WHERE l.intent_id IS NULL
                        OR l.pay_address<>a.address
                        OR l.wallet_id<>a.wallet_id
                        OR l.derivation_branch<>a.branch
                        OR l.derivation_index<>a.derivation_index
                     LIMIT 1
                """).fetchone()
        if not drift:
            return
    now_sql = "strftime('%Y-%m-%dT%H:%M:%fZ','now')"
    try:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS payment_intent_ledger (
            intent_id TEXT PRIMARY KEY,
            product TEXT NOT NULL,
            plan TEXT NOT NULL,
            amount_nch REAL,
            pay_address TEXT NOT NULL,
            status TEXT NOT NULL,
            tx_hash TEXT,
            created_at TEXT NOT NULL,
            expires_at TEXT,
            verified_at TEXT,
            wallet_id TEXT,
            derivation_branch INTEGER,
            derivation_index INTEGER,
            address_source TEXT NOT NULL DEFAULT 'unknown',
            chain_genesis_hash TEXT,
            ledger_state TEXT NOT NULL DEFAULT 'complete',
            first_recorded_at TEXT NOT NULL,
            last_synced_at TEXT NOT NULL,
            operational_purged_at TEXT
        )""")
        db.execute("CREATE INDEX IF NOT EXISTS idx_payment_intent_ledger_address ON payment_intent_ledger(pay_address)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_payment_intent_ledger_wallet_path ON payment_intent_ledger(wallet_id, derivation_branch, derivation_index)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_payment_intent_ledger_tx_hash ON payment_intent_ledger(tx_hash) WHERE tx_hash IS NOT NULL")

        # Backfill complete intent snapshots before installing the triggers.
        db.execute(f"""INSERT INTO payment_intent_ledger
            (intent_id,product,plan,amount_nch,pay_address,status,tx_hash,created_at,expires_at,
             verified_at,wallet_id,derivation_branch,derivation_index,address_source,
             chain_genesis_hash,ledger_state,first_recorded_at,last_synced_at)
            SELECT intent_id,product,plan,amount_nch,pay_address,status,tx_hash,created_at,expires_at,
                   verified_at,wallet_id,derivation_branch,derivation_index,address_source,
                   chain_genesis_hash,'complete',{now_sql},{now_sql}
            FROM payment_intents
            WHERE 1
            ON CONFLICT(intent_id) DO UPDATE SET
                product=excluded.product, plan=excluded.plan, amount_nch=excluded.amount_nch,
                pay_address=excluded.pay_address, status=excluded.status, tx_hash=excluded.tx_hash,
                created_at=excluded.created_at, expires_at=excluded.expires_at,
                verified_at=excluded.verified_at, wallet_id=excluded.wallet_id,
                derivation_branch=excluded.derivation_branch, derivation_index=excluded.derivation_index,
                address_source=excluded.address_source, chain_genesis_hash=excluded.chain_genesis_hash,
                ledger_state='complete', last_synced_at=excluded.last_synced_at,
                operational_purged_at=NULL""")

        # Allocator addresses survive the old cleanup routine. Preserve their
        # existence, but never fabricate their deleted product/plan/amount.
        allocator_exists = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='nch_address_allocator'"
        ).fetchone()
        if allocator_exists:
            db.execute(f"""INSERT OR IGNORE INTO payment_intent_ledger
                (intent_id,product,plan,amount_nch,pay_address,status,created_at,
                 wallet_id,derivation_branch,derivation_index,address_source,ledger_state,
                 first_recorded_at,last_synced_at)
                SELECT a.intent_id,'unknown','unknown',NULL,a.address,'legacy_metadata_missing',a.created_at,
                       a.wallet_id,a.branch,a.derivation_index,'xpub','legacy_incomplete',{now_sql},{now_sql}
                FROM nch_address_allocator a
                LEFT JOIN payment_intents p ON p.intent_id=a.intent_id
                LEFT JOIN payment_intent_ledger l ON l.intent_id=a.intent_id
                WHERE p.intent_id IS NULL AND l.intent_id IS NULL""")

        # An existing ledger binding that disagrees with the immutable xPub
        # allocator is a financial-integrity incident. Never rewrite either
        # side automatically: stop startup/migration and require reconciliation.
        allocator_conflict = db.execute("""
            SELECT a.intent_id
              FROM nch_address_allocator a
              JOIN payment_intent_ledger l ON l.intent_id=a.intent_id
             WHERE l.pay_address<>a.address
                OR l.wallet_id<>a.wallet_id
                OR l.derivation_branch<>a.branch
                OR l.derivation_index<>a.derivation_index
             LIMIT 1
        """).fetchone() if allocator_exists else None
        if allocator_conflict:
            raise PaymentIntentError(
                "Permanent payment history conflicts with an xPub address allocation",
                code="payment_ledger_allocator_conflict",
            )

        snapshot = """INSERT INTO payment_intent_ledger
            (intent_id,product,plan,amount_nch,pay_address,status,tx_hash,created_at,expires_at,
             verified_at,wallet_id,derivation_branch,derivation_index,address_source,
             chain_genesis_hash,ledger_state,first_recorded_at,last_synced_at,operational_purged_at)
            VALUES (NEW.intent_id,NEW.product,NEW.plan,NEW.amount_nch,NEW.pay_address,NEW.status,
                    NEW.tx_hash,NEW.created_at,NEW.expires_at,NEW.verified_at,NEW.wallet_id,
                    NEW.derivation_branch,NEW.derivation_index,NEW.address_source,NEW.chain_genesis_hash,
                    'complete',strftime('%Y-%m-%dT%H:%M:%fZ','now'),strftime('%Y-%m-%dT%H:%M:%fZ','now'),NULL)
            ON CONFLICT(intent_id) DO UPDATE SET
                product=excluded.product, plan=excluded.plan, amount_nch=excluded.amount_nch,
                pay_address=excluded.pay_address, status=excluded.status, tx_hash=excluded.tx_hash,
                created_at=excluded.created_at, expires_at=excluded.expires_at,
                verified_at=excluded.verified_at, wallet_id=excluded.wallet_id,
                derivation_branch=excluded.derivation_branch, derivation_index=excluded.derivation_index,
                address_source=excluded.address_source, chain_genesis_hash=excluded.chain_genesis_hash,
                ledger_state='complete', last_synced_at=excluded.last_synced_at,
                operational_purged_at=NULL;"""
        db.execute("DROP TRIGGER IF EXISTS trg_payment_intents_ledger_insert")
        db.execute("DROP TRIGGER IF EXISTS trg_payment_intents_ledger_update")
        db.execute("DROP TRIGGER IF EXISTS trg_payment_intents_ledger_delete")
        db.execute("CREATE TRIGGER trg_payment_intents_ledger_insert AFTER INSERT ON payment_intents BEGIN " + snapshot + " END")
        db.execute("CREATE TRIGGER trg_payment_intents_ledger_update AFTER UPDATE ON payment_intents BEGIN " + snapshot + " END")
        db.execute(f"""CREATE TRIGGER trg_payment_intents_ledger_delete AFTER DELETE ON payment_intents
            BEGIN UPDATE payment_intent_ledger
              SET operational_purged_at=COALESCE(operational_purged_at,{now_sql}),
                  last_synced_at={now_sql}
              WHERE intent_id=OLD.intent_id; END""")
        db.commit()
    except Exception as exc:
        db.rollback()
        if isinstance(exc, PaymentIntentError):
            raise
        raise PaymentIntentError("Could not initialize durable payment-intent ledger", code="payment_ledger_migration_failed") from exc



def ensure_payment_fulfillment_schema(db: sqlite3.Connection) -> None:
    """Create the durable, exact-intent fulfillment receipt table.

    A paid intent is not sufficient proof that the business entitlement was
    committed. This table binds one intent to one product resource and exact
    TXID so a retry after a lost HTTP response can return the original result
    without applying the entitlement twice.
    """
    db.execute(
        """CREATE TABLE IF NOT EXISTS payment_intent_fulfillments (
            intent_id TEXT PRIMARY KEY,
            product TEXT NOT NULL,
            owner_key TEXT NOT NULL,
            fulfillment_kind TEXT NOT NULL,
            resource_id TEXT NOT NULL,
            tx_hash TEXT NOT NULL,
            result_json TEXT NOT NULL,
            fulfilled_at TEXT NOT NULL
        )"""
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_payment_fulfillments_owner_product "
        "ON payment_intent_fulfillments(product, owner_key, fulfilled_at)"
    )
    db.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_payment_fulfillments_tx "
        "ON payment_intent_fulfillments(product, tx_hash)"
    )


def record_payment_fulfillment(
    db: sqlite3.Connection, *, intent_id: str, product: str, owner_key: str,
    fulfillment_kind: str, resource_id: str, tx_hash: str, result: dict[str, Any],
    fulfilled_at: str | None = None,
) -> None:
    """Persist an immutable fulfillment result inside the caller's transaction.

    A duplicate insert is idempotent only when every binding and the complete
    canonical result are identical. A matching intent/TXID with a different
    resource or response is a financial conflict, not a successful replay.
    """
    if not db.in_transaction:
        raise PaymentIntentError(
            "Payment fulfillment must share the entitlement transaction",
            code="fulfillment_transaction_required",
        )
    ensure_payment_fulfillment_schema(db)
    # A commercial fulfillment may only be committed after its independent
    # permanent financial receipt has been written. The receipt is committed
    # before provisioning, then re-read here under the entitlement transaction.
    try:
        receipt_rows = db.execute(
            "SELECT * FROM payment_address_credits WHERE tx_hash=? OR intent_id=?",
            (str(tx_hash).strip().lower(), str(intent_id)),
        ).fetchall()
    except sqlite3.Error as exc:
        raise PaymentIntentError(
            "Permanent payment-address receipt is unavailable before fulfillment",
            code="fulfillment_address_credit_missing",
        ) from exc
    if len(receipt_rows) != 1:
        raise PaymentIntentError(
            "A unique permanent payment-address receipt is required before fulfillment",
            code="fulfillment_address_credit_missing",
        )
    credit = receipt_rows[0]
    try:
        credit_tx = str(credit["tx_hash"] or "").lower()
        credit_intent = str(credit["intent_id"] or "")
        credit_product = str(credit["product"] or "").lower()
        credit_address = str(credit["pay_address"] or "")
        expected_amount = int(credit["expected_amount_nch"])
        received_amount = int(credit["received_amount_nch"])
        credit_outputs = json.loads(credit["outputs_json"] or "[]")
        receipt_valid = (
            credit_tx == str(tx_hash).strip().lower()
            and credit_intent == str(intent_id)
            and credit_product == str(product).strip().lower()
            and credit_address
            and str(credit["asset_code"] or "") == "FIBER_COIN_HOURS"
            and expected_amount > 0 and received_amount >= expected_amount
            and int(credit["block_seq"]) > 0
            and bool(re.fullmatch(r"[0-9a-f]{64}", str(credit["block_hash"] or "").lower()))
            and int(credit["confirmations"]) >= 1
            and int(credit["block_timestamp"]) > 0
            and isinstance(credit_outputs, list) and bool(credit_outputs)
            and all(isinstance(item, dict) and item.get("dst") == credit_address
                    and not isinstance(item.get("amount_atomic"), bool)
                    and isinstance(item.get("amount_atomic"), int)
                    and item["amount_atomic"] > 0 for item in credit_outputs)
            and sum(item["amount_atomic"] for item in credit_outputs) == received_amount
        )
        if not receipt_valid:
            raise ValueError("receipt binding or proof mismatch")
        ledger_row = db.execute(
            "SELECT product,plan,amount_nch,pay_address,address_source,wallet_id,derivation_branch,"
            "derivation_index,ledger_state,status,tx_hash,chain_genesis_hash "
            "FROM payment_intent_ledger WHERE intent_id=?", (str(intent_id),)
        ).fetchone()
        if (not ledger_row or not (
            str(ledger_row["product"] or "").lower() == credit_product
            and str(ledger_row["plan"] or "") == str(credit["plan"] or "")
            and int(ledger_row["amount_nch"]) == expected_amount
            and str(ledger_row["pay_address"] or "") == credit_address
            and str(ledger_row["address_source"] or "legacy").lower() == str(credit["address_source"] or "").lower()
            and str(ledger_row["wallet_id"] or "") == str(credit["wallet_id"] or "")
            and ledger_row["derivation_branch"] == credit["derivation_branch"]
            and ledger_row["derivation_index"] == credit["derivation_index"]
            and str(ledger_row["ledger_state"] or "") == "complete"
            and str(ledger_row["status"] or "") in {"paid", "consumed"}
            and str(ledger_row["tx_hash"] or "").lower() == str(tx_hash).strip().lower()
            and str(ledger_row["chain_genesis_hash"] or "") == str(credit["chain_genesis_hash"] or "")
        )):
            raise ValueError("receipt differs from settled permanent intent ledger")
    except (sqlite3.Error, KeyError, IndexError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise PaymentIntentError(
            "Permanent payment-address receipt does not match this fulfillment",
            code="fulfillment_address_credit_conflict",
        ) from exc
    now = fulfilled_at or datetime.now(timezone.utc).isoformat()
    normalized_intent = str(intent_id)
    normalized_product = str(product).strip().lower()
    normalized_owner = str(owner_key)
    normalized_kind = str(fulfillment_kind)
    normalized_resource = str(resource_id)
    normalized_tx = str(tx_hash).strip().lower()
    payload = json.dumps(result, separators=(",", ":"), sort_keys=True)
    try:
        db.execute(
            """INSERT INTO payment_intent_fulfillments
               (intent_id, product, owner_key, fulfillment_kind, resource_id,
                tx_hash, result_json, fulfilled_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (normalized_intent, normalized_product, normalized_owner, normalized_kind,
             normalized_resource, normalized_tx, payload, now),
        )
    except sqlite3.IntegrityError as exc:
        existing = db.execute(
            """SELECT product,owner_key,fulfillment_kind,resource_id,tx_hash,result_json
                 FROM payment_intent_fulfillments WHERE intent_id=?""",
            (normalized_intent,),
        ).fetchone()
        if existing is None:
            raise PaymentIntentError(
                "Payment fulfillment binding conflict", code="fulfillment_binding_conflict"
            ) from exc
        try:
            old_result = json.loads(existing["result_json"] if isinstance(existing, sqlite3.Row) else existing[5])
            new_result = json.loads(payload)
            exact = (
                str(existing["product"] if isinstance(existing, sqlite3.Row) else existing[0]) == normalized_product
                and str(existing["owner_key"] if isinstance(existing, sqlite3.Row) else existing[1]) == normalized_owner
                and str(existing["fulfillment_kind"] if isinstance(existing, sqlite3.Row) else existing[2]) == normalized_kind
                and str(existing["resource_id"] if isinstance(existing, sqlite3.Row) else existing[3]) == normalized_resource
                and str(existing["tx_hash"] if isinstance(existing, sqlite3.Row) else existing[4]).lower() == normalized_tx
                and old_result == new_result
            )
        except (TypeError, ValueError, KeyError, IndexError):
            exact = False
        if not exact:
            raise PaymentIntentError(
                "Payment fulfillment replay differs from the immutable committed outcome",
                code="fulfillment_binding_conflict",
            ) from exc


def load_payment_fulfillment(
    db: sqlite3.Connection, *, intent_id: str, product: str, owner_key: str,
    tx_hash: str,
) -> dict[str, Any] | None:
    """Return a previously committed result only when financial and commercial proofs agree."""
    def row_value(row, key, index=None, default=None):
        try:
            return row[key]
        except (KeyError, IndexError, TypeError):
            if index is not None:
                try:
                    return row[index]
                except (IndexError, TypeError):
                    pass
            return default

    normalized_intent = str(intent_id)
    normalized_product = str(product).strip().lower()
    normalized_tx = str(tx_hash).strip().lower()
    if (not normalized_intent or not normalized_product
            or not re.fullmatch(r"[0-9a-f]{64}", normalized_tx)):
        return None
    try:
        ensure_payment_fulfillment_schema(db)
        row = db.execute(
            """SELECT fulfillment_kind, resource_id, tx_hash, result_json, fulfilled_at
                 FROM payment_intent_fulfillments
                WHERE intent_id=? AND product=? AND owner_key=? AND tx_hash=?""",
            (normalized_intent, normalized_product, str(owner_key), normalized_tx),
        ).fetchone()
        if not row:
            return None
        result = json.loads(row_value(row, "result_json", 3))
        if not isinstance(result, dict):
            return None

        # A stored service outcome is not, by itself, proof that the money was
        # durably received. Re-read the independent append-only receipt and the
        # global TXID claim on every replay. Any ambiguity becomes recovery_required
        # at the route layer rather than a successful duplicate fulfillment.
        receipt_rows = db.execute(
            "SELECT * FROM payment_address_credits WHERE tx_hash=? OR intent_id=?",
            (normalized_tx, normalized_intent),
        ).fetchall()
        if len(receipt_rows) != 1:
            return None
        credit = receipt_rows[0]
        credit_tx = str(row_value(credit, "tx_hash", 0, "") or "").lower()
        credit_intent = str(row_value(credit, "intent_id", 1, "") or "")
        credit_product = str(row_value(credit, "product", 2, "") or "").lower()
        credit_plan = str(row_value(credit, "plan", 3, "") or "")
        credit_address = str(row_value(credit, "pay_address", 4, "") or "")
        credit_source = str(row_value(credit, "address_source", 5, "") or "").lower()
        expected_amount = int(row_value(credit, "expected_amount_nch", default=0))
        received_amount = int(row_value(credit, "received_amount_nch", default=0))
        outputs = json.loads(row_value(credit, "outputs_json", default="[]") or "[]")
        if (credit_tx != normalized_tx or credit_intent != normalized_intent
                or credit_product != normalized_product or not credit_plan or not credit_address
                or credit_source not in {"xpub", "static", "legacy", "merchant"}
                or expected_amount <= 0 or received_amount < expected_amount
                or str(row_value(credit, "asset_code", default="") or "") != "FIBER_COIN_HOURS"
                or int(row_value(credit, "block_seq", default=0)) <= 0
                or not re.fullmatch(r"[0-9a-f]{64}", str(row_value(credit, "block_hash", default="") or "").lower())
                or int(row_value(credit, "confirmations", default=0)) < 1
                or int(row_value(credit, "block_timestamp", default=0)) <= 0
                or not isinstance(outputs, list) or not outputs
                or any(not isinstance(item, dict) or item.get("dst") != credit_address
                       or isinstance(item.get("amount_atomic"), bool)
                       or not isinstance(item.get("amount_atomic"), int)
                       or item["amount_atomic"] <= 0 for item in outputs)
                or sum(item["amount_atomic"] for item in outputs) != received_amount):
            return None

        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "payment_intent_ledger" not in tables or "payment_intents" not in tables or "used_transactions" not in tables:
            return None
        ledger = db.execute(
            "SELECT * FROM payment_intent_ledger WHERE intent_id=?", (normalized_intent,)
        ).fetchone()
        if (not ledger
                or str(row_value(ledger, "ledger_state", default="") or "") != "complete"
                or str(row_value(ledger, "product", default="") or "").lower() != normalized_product
                or str(row_value(ledger, "plan", default="") or "") != credit_plan
                or str(row_value(ledger, "pay_address", default="") or "") != credit_address
                or int(row_value(ledger, "amount_nch", default=0)) != expected_amount
                or str(row_value(ledger, "address_source", default="") or "").lower() != credit_source
                or str(row_value(ledger, "wallet_id", default="") or "") != str(row_value(credit, "wallet_id", default="") or "")
                or row_value(ledger, "derivation_branch") != row_value(credit, "derivation_branch")
                or row_value(ledger, "derivation_index") != row_value(credit, "derivation_index")
                or str(row_value(ledger, "status", default="") or "") not in {"paid", "consumed"}
                or str(row_value(ledger, "tx_hash", default="") or "").lower() != normalized_tx):
            return None
        parent = db.execute(
            "SELECT product,status,tx_hash FROM payment_intents WHERE intent_id=?",
            (normalized_intent,),
        ).fetchone()
        if (not parent or str(row_value(parent, "product", 0, "") or "").lower() != normalized_product
                or str(row_value(parent, "status", 1, "") or "") not in {"paid", "consumed"}
                or str(row_value(parent, "tx_hash", 2, "") or "").lower() != normalized_tx):
            return None
        claims = db.execute(
            "SELECT * FROM used_transactions WHERE tx_hash=?", (normalized_tx,)
        ).fetchall()
        if len(claims) != 1:
            return None
        claim = claims[0]
        claim_columns = {c[1] for c in db.execute("PRAGMA table_info(used_transactions)")}
        if (str(row_value(claim, "product", default="") or "").lower() != normalized_product
                or ("intent_id" in claim_columns and str(row_value(claim, "intent_id", default="") or "") != normalized_intent)
                or ("state" in claim_columns and str(row_value(claim, "state", default="") or "") != "consumed")):
            return None

        if credit_source == "xpub":
            wallet_id = str(row_value(credit, "wallet_id", default="") or "")
            branch = row_value(credit, "derivation_branch")
            derivation_index = row_value(credit, "derivation_index")
            if not wallet_id or branch is None or derivation_index is None or int(branch) != 0 or int(derivation_index) < 0:
                return None
            allocation = db.execute(
                "SELECT wallet_id,branch,derivation_index,address FROM nch_address_allocator WHERE intent_id=?",
                (normalized_intent,),
            ).fetchone() if "nch_address_allocator" in tables else None
            registry = db.execute(
                "SELECT derivation_profile FROM nch_wallet_registry WHERE wallet_id=?", (wallet_id,)
            ).fetchone() if "nch_wallet_registry" in tables else None
            if (not allocation or str(row_value(allocation, "wallet_id", 0, "") or "") != wallet_id
                    or int(row_value(allocation, "branch", 1, -1)) != int(branch)
                    or int(row_value(allocation, "derivation_index", 2, -1)) != int(derivation_index)
                    or str(row_value(allocation, "address", 3, "") or "") != credit_address
                    or not registry
                    or str(row_value(registry, "derivation_profile", 0, "") or "") != "bip44-skycoin-coin8000-account0-external"):
                return None

        result = dict(result)
        result["already_fulfilled"] = True
        result["resource_id"] = row_value(row, "resource_id", 1)
        result["fulfillment_kind"] = row_value(row, "fulfillment_kind", 0)
        result["fulfilled_at"] = row_value(row, "fulfilled_at", 4)
        result["address_credit_verified"] = True
        result["anti_replay_verified"] = True
        return result
    except (sqlite3.Error, KeyError, IndexError, TypeError, ValueError,
            OverflowError, json.JSONDecodeError):
        return None


def payment_intent_late_xpub_recovery_allowed(
    db: sqlite3.Connection, intent, *, product: str | None = None,
    now: datetime | None = None,
) -> bool:
    """Authorize *only* a late payment to its exact, immutable xPub intent.

    This is stronger than the UI/lifecycle eligibility helper: it verifies that
    the operational intent, permanent intent ledger, allocator row and wallet
    registry still describe exactly the same receiving address and derivation
    path. Static/shared addresses and incomplete or conflicting history fail
    closed. No address is selected from the current .env configuration.

    Chain identity follows the enforced source-bound Fiber policy: an empty
    genesis snapshot is valid only when both operational and permanent rows are
    empty. The subsequent verifier must use one configured, allow-listed source
    for TX, block inclusion and repeated chain-head proof. A non-empty genesis
    value must be a valid 64-hex pin identical in both records.
    """
    if intent is None:
        return False

    def value(row, key, default=None):
        try:
            return row[key]
        except (KeyError, IndexError, TypeError):
            return default

    try:
        intent_id = str(value(intent, "intent_id", "") or "").strip()
        intent_product = str(value(intent, "product", "") or "").strip().lower()
        requested_product = str(product or intent_product).strip().lower()
        status = str(value(intent, "status", "") or "").strip().lower()
        address_source = str(value(intent, "address_source", "") or "").strip().lower()
        wallet_id = str(value(intent, "wallet_id", "") or "").strip()
        pay_address = str(value(intent, "pay_address", "") or "").strip()
        plan = str(value(intent, "plan", "") or "").strip()
        created_raw = str(value(intent, "created_at", "") or "").strip()
        expires_raw = str(value(intent, "expires_at", "") or "").strip()
        chain_identity = str(value(intent, "chain_genesis_hash", "") or "").strip().lower()
        branch = int(value(intent, "derivation_branch"))
        index = int(value(intent, "derivation_index"))
        amount_raw = value(intent, "amount_nch")
        amount_decimal = Decimal(str(amount_raw))
        if (not amount_decimal.is_finite() or amount_decimal <= 0
                or amount_decimal != amount_decimal.to_integral_value()):
            return False
        amount = int(amount_decimal)
        created = datetime.fromisoformat(created_raw.replace("Z", "+00:00"))
        expires = datetime.fromisoformat(expires_raw.replace("Z", "+00:00"))
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        current = current.astimezone(timezone.utc)
        if (not intent_id or not intent_product or intent_product != requested_product
                or status not in {"pending", "expired"}
                or address_source != "xpub" or not wallet_id or not pay_address or not plan
                or branch != 0 or index < 0 or expires <= created or expires > current
                or str(value(intent, "tx_hash", "") or "").strip()):
            return False
        # Chain identity must match the policy under which this intent was
        # created. Current production policy is source-bound: the exact
        # configured endpoint selected for the TX is also used for canonical
        # block inclusion and all chain-head reads. In that mode, an empty
        # genesis snapshot is intentional, not missing data. Accept it only
        # when BOTH operational and permanent rows are empty. A one-sided,
        # malformed or conflicting pin remains a hard integrity failure.
        genesis_mode = str(getattr(config, "NCH_PAYMENT_CHAIN_IDENTITY_MODE", "") or "").strip().lower()
        if chain_identity and (
            len(chain_identity) != 64
            or any(c not in "0123456789abcdef" for c in chain_identity)
        ):
            return False
        if not chain_identity and genesis_mode != "source-bound":
            return False

        ledger = db.execute(
            "SELECT * FROM payment_intent_ledger WHERE intent_id=?", (intent_id,)
        ).fetchone()
        if not ledger or str(value(ledger, "ledger_state", "") or "") != "complete":
            return False
        ledger_genesis = str(value(ledger, "chain_genesis_hash", "") or "").strip().lower()
        if ledger_genesis != chain_identity:
            return False
        if ledger_genesis and (
            len(ledger_genesis) != 64
            or any(c not in "0123456789abcdef" for c in ledger_genesis)
        ):
            return False
        ledger_amount = Decimal(str(value(ledger, "amount_nch", "")))
        if (not ledger_amount.is_finite() or ledger_amount != amount_decimal
                or str(value(ledger, "product", "") or "").lower() != intent_product
                or str(value(ledger, "plan", "") or "") != plan
                or str(value(ledger, "pay_address", "") or "") != pay_address
                or str(value(ledger, "status", "") or "").lower() != status
                or str(value(ledger, "created_at", "") or "") != created_raw
                or str(value(ledger, "expires_at", "") or "") != expires_raw
                or str(value(ledger, "wallet_id", "") or "") != wallet_id
                or int(value(ledger, "derivation_branch", -1)) != branch
                or int(value(ledger, "derivation_index", -1)) != index
                or str(value(ledger, "address_source", "") or "").lower() != "xpub"
                or str(value(ledger, "chain_genesis_hash", "") or "").lower() != chain_identity
                or str(value(ledger, "tx_hash", "") or "").strip()):
            return False

        allocator = db.execute(
            "SELECT wallet_id,branch,derivation_index,address,created_at "
            "FROM nch_address_allocator WHERE intent_id=?", (intent_id,)
        ).fetchone()
        if (not allocator
                or str(value(allocator, "wallet_id", "") or "") != wallet_id
                or int(value(allocator, "branch", -1)) != branch
                or int(value(allocator, "derivation_index", -1)) != index
                or str(value(allocator, "address", "") or "") != pay_address
                or str(value(allocator, "created_at", "") or "") != created_raw):
            return False

        registry = db.execute(
            "SELECT derivation_profile FROM nch_wallet_registry WHERE wallet_id=?",
            (wallet_id,),
        ).fetchone()
        if (not registry or str(value(registry, "derivation_profile", "") or "")
                != "bip44-skycoin-coin8000-account0-external"):
            return False
        return True
    except (sqlite3.Error, KeyError, TypeError, ValueError, InvalidOperation,
            OverflowError, AttributeError):
        return False


def ensure_payment_address_credit_schema(db: sqlite3.Connection) -> None:
    """Create/migrate the append-only ledger of verified NCH address credits."""
    db.execute(
        """CREATE TABLE IF NOT EXISTS payment_address_credits (
            tx_hash TEXT PRIMARY KEY CHECK(length(tx_hash)=64),
            intent_id TEXT NOT NULL UNIQUE,
            product TEXT NOT NULL,
            plan TEXT NOT NULL,
            pay_address TEXT NOT NULL,
            address_source TEXT NOT NULL,
            wallet_id TEXT,
            derivation_branch INTEGER,
            derivation_index INTEGER,
            expected_amount_nch INTEGER NOT NULL CHECK(expected_amount_nch > 0),
            received_amount_nch INTEGER NOT NULL CHECK(received_amount_nch >= expected_amount_nch),
            asset_code TEXT NOT NULL CHECK(asset_code='FIBER_COIN_HOURS'),
            chain_genesis_hash TEXT NOT NULL DEFAULT '',
            block_seq INTEGER NOT NULL CHECK(block_seq > 0),
            block_hash TEXT NOT NULL CHECK(length(block_hash)=64),
            head_seq INTEGER,
            head_hash TEXT,
            confirmations INTEGER NOT NULL CHECK(confirmations >= 1),
            block_timestamp INTEGER NOT NULL CHECK(block_timestamp > 0),
            outputs_json TEXT NOT NULL DEFAULT '[]',
            chain_source TEXT NOT NULL DEFAULT '',
            credited_at TEXT NOT NULL,
            fulfillment_reference TEXT
        )"""
    )
    cols = {str(row[1]) for row in db.execute("PRAGMA table_info(payment_address_credits)").fetchall()}
    for name, declaration in (
        ("chain_genesis_hash", "TEXT NOT NULL DEFAULT ''"),
        ("head_seq", "INTEGER"),
        ("head_hash", "TEXT"),
        ("outputs_json", "TEXT NOT NULL DEFAULT '[]'"),
    ):
        if name not in cols:
            db.execute(f"ALTER TABLE payment_address_credits ADD COLUMN {name} {declaration}")
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_payment_address_credits_address "
        "ON payment_address_credits(pay_address,credited_at)"
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_payment_address_credits_product "
        "ON payment_address_credits(product,credited_at)"
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_payment_address_credits_wallet "
        "ON payment_address_credits(wallet_id,credited_at)"
    )
    db.execute(
        """CREATE TRIGGER IF NOT EXISTS trg_payment_address_credits_no_update
           BEFORE UPDATE ON payment_address_credits
           BEGIN SELECT RAISE(ABORT, 'payment address credit ledger is append-only'); END"""
    )
    db.execute(
        """CREATE TRIGGER IF NOT EXISTS trg_payment_address_credits_no_delete
           BEFORE DELETE ON payment_address_credits
           BEGIN SELECT RAISE(ABORT, 'payment address credit ledger is append-only'); END"""
    )
    db.execute(
        """CREATE VIEW IF NOT EXISTS payment_address_credit_totals AS
           SELECT pay_address,address_source,wallet_id,asset_code,
                  SUM(received_amount_nch) AS total_received_nch,
                  COUNT(*) AS verified_transfer_count,
                  MIN(credited_at) AS first_credited_at,
                  MAX(credited_at) AS last_credited_at
             FROM payment_address_credits
            GROUP BY pay_address,address_source,wallet_id,asset_code"""
    )


def record_payment_address_credit(
    db: sqlite3.Connection, *, intent, tx_hash: str, chain: dict,
    product: str, plan: str | None = None, fulfillment_reference: str | None = None,
    address_source: str | None = None,
) -> None:
    """Record exact NCH outputs against their immutable intent in caller txn.

    This is a financial receipt, not the service entitlement itself. The suite
    commits it in a dedicated short transaction immediately after canonical
    chain proof and immutable intent revalidation, before service provisioning.
    That ordering ensures funds remain auditable if fulfillment subsequently
    fails. The unique TXID+intent binding allows only an exact retry to continue;
    it records actual received NCH (including overpay), matched outputs, address
    mode/path and canonical chain evidence.
    """
    if not db.in_transaction:
        raise PaymentIntentError("Payment address credit requires caller-owned transaction")

    def value(row, key, default=None):
        try:
            return row[key]
        except (KeyError, IndexError, TypeError):
            return default

    txid = str(tx_hash or "").strip().lower()
    if len(txid) != 64 or any(c not in "0123456789abcdef" for c in txid):
        raise PaymentIntentError("Invalid payment TXID for address credit", code="payment_credit_invalid_txid")
    product_value = str(product or "").strip().lower()
    intent_id = str(value(intent, "intent_id", "") or "").strip()
    intent_product = str(value(intent, "product", product_value) or product_value).strip().lower()
    plan_value = str(plan or value(intent, "plan", "") or "").strip()
    pay_address = str(value(intent, "pay_address", value(intent, "pay_to_address", "")) or "").strip()
    source = str(address_source or value(intent, "address_source", "merchant") or "merchant").strip().lower()
    wallet_id = str(value(intent, "wallet_id", "") or "").strip() or None
    branch_raw = value(intent, "derivation_branch")
    index_raw = value(intent, "derivation_index")
    branch = int(branch_raw) if branch_raw is not None else None
    derivation_index = int(index_raw) if index_raw is not None else None
    amount = Decimal(str(value(intent, "amount_nch", "")))
    if (not intent_id or not product_value or intent_product != product_value or not plan_value
            or not pay_address or not amount.is_finite() or amount <= 0
            or amount != amount.to_integral_value()):
        raise PaymentIntentError("Payment intent receipt binding is incomplete", code="payment_credit_binding_invalid")
    expected_nch = int(amount)
    actual_decimal = Decimal(str(chain.get("hours_received")))
    if (not actual_decimal.is_finite() or actual_decimal <= 0
            or actual_decimal != actual_decimal.to_integral_value()):
        raise PaymentIntentError("Verified NCH amount is invalid", code="payment_credit_amount_invalid")
    received_nch = int(actual_decimal)
    if received_nch < expected_nch:
        raise PaymentIntentError("Verified NCH amount is below the intent minimum", code="payment_credit_amount_insufficient")
    if str(chain.get("asset_code") or "FIBER_COIN_HOURS").upper() != "FIBER_COIN_HOURS":
        raise PaymentIntentError("Payment address credit uses the wrong Fiber asset", code="payment_credit_asset_invalid")
    matched_outputs = chain.get("outputs_matched")
    if not isinstance(matched_outputs, list) or not matched_outputs:
        raise PaymentIntentError("Verified transaction has no address-bound output proof", code="payment_credit_output_proof_missing")
    matched_sum = 0
    normalized_outputs = []
    for output in matched_outputs:
        if not isinstance(output, dict) or str(output.get("dst") or "").strip() != pay_address:
            raise PaymentIntentError("Verified output does not match the intent payment address", code="payment_credit_address_mismatch")
        value_atomic = output.get("amount_atomic")
        if isinstance(value_atomic, bool) or not isinstance(value_atomic, int) or value_atomic <= 0:
            raise PaymentIntentError("Verified output amount is malformed", code="payment_credit_output_invalid")
        matched_sum += value_atomic
        normalized_outputs.append({"dst": pay_address, "amount_atomic": value_atomic})
    if matched_sum != received_nch:
        raise PaymentIntentError("Verified output total differs from the chain credit amount", code="payment_credit_amount_conflict")

    block_seq = int(chain.get("block_seq") or 0)
    block_hash = str(chain.get("block_hash") or "").strip().lower()
    head_seq_raw = chain.get("head_seq")
    head_seq = int(head_seq_raw) if head_seq_raw is not None else None
    head_hash = str(chain.get("head_hash") or "").strip().lower() or None
    confirmations = int(chain.get("confirmations") or 0)
    block_timestamp = int(chain.get("block_timestamp") or chain.get("timestamp") or 0)
    genesis = str(chain.get("chain_genesis_hash") or value(intent, "chain_genesis_hash", "") or "").strip().lower()
    if (block_seq < 1 or confirmations < 1 or block_timestamp <= 0
            or len(block_hash) != 64 or any(c not in "0123456789abcdef" for c in block_hash)
            or (head_seq is not None and head_seq < block_seq)
            or (head_hash is not None and (len(head_hash) != 64 or any(c not in "0123456789abcdef" for c in head_hash)))
            or (genesis and (len(genesis) != 64 or any(c not in "0123456789abcdef" for c in genesis)))):
        raise PaymentIntentError("Canonical block proof is incomplete for payment credit", code="payment_credit_block_proof_invalid")
    if source == "xpub" and (not wallet_id or branch != 0 or derivation_index is None or derivation_index < 0):
        raise PaymentIntentError("xPub payment credit has no immutable derivation path", code="payment_credit_xpub_binding_invalid")
    created_raw = str(value(intent, "created_at", "") or "").strip()
    created = datetime.fromisoformat(created_raw.replace("Z", "+00:00"))
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    if block_timestamp < int(created.astimezone(timezone.utc).timestamp()):
        raise PaymentIntentError("Payment block predates its intent", code="payment_credit_before_intent")

    outputs_json = json.dumps(normalized_outputs, sort_keys=True, separators=(",", ":"))
    chain_source = str(chain.get("explorer") or "").strip()
    ensure_payment_address_credit_schema(db)
    existing = db.execute(
        "SELECT * FROM payment_address_credits WHERE tx_hash=? OR intent_id=?",
        (txid, intent_id),
    ).fetchall()
    if existing:
        if len(existing) != 1:
            raise PaymentIntentError("Payment credit ledger has conflicting bindings", code="payment_credit_binding_conflict")
        prior = existing[0]
        stable_fields = {
            "tx_hash": txid, "intent_id": intent_id, "product": product_value,
            "plan": plan_value, "pay_address": pay_address, "address_source": source,
            "wallet_id": wallet_id, "derivation_branch": branch,
            "derivation_index": derivation_index, "expected_amount_nch": expected_nch,
            "received_amount_nch": received_nch, "asset_code": "FIBER_COIN_HOURS",
            "chain_genesis_hash": genesis, "block_seq": block_seq,
            "block_hash": block_hash, "block_timestamp": block_timestamp,
            "outputs_json": outputs_json,
        }
        if any(prior[key] != expected for key, expected in stable_fields.items()):
            raise PaymentIntentError("Payment credit replay conflicts with its immutable receipt", code="payment_credit_replay_conflict")
        # Confirmation depth and explorer URL are mutable observations. Keep the
        # first receipt without rewriting it on exact retry/failover.
        return

    reference = str(fulfillment_reference or "").strip()
    reference_hash = hashlib.sha256(reference.encode("utf-8")).hexdigest() if reference else None
    db.execute(
        """INSERT INTO payment_address_credits
           (tx_hash,intent_id,product,plan,pay_address,address_source,wallet_id,
            derivation_branch,derivation_index,expected_amount_nch,received_amount_nch,
            asset_code,chain_genesis_hash,block_seq,block_hash,head_seq,head_hash,
            confirmations,block_timestamp,outputs_json,chain_source,credited_at,fulfillment_reference)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (txid, intent_id, product_value, plan_value, pay_address, source, wallet_id,
         branch, derivation_index, expected_nch, received_nch, "FIBER_COIN_HOURS",
         genesis, block_seq, block_hash, head_seq, head_hash, confirmations,
         block_timestamp, outputs_json, chain_source,
         datetime.now(timezone.utc).isoformat(), reference_hash),
    )

def validate_payment_checkout_owner(
    db: sqlite3.Connection, *, intent_id: str, product: str, owner_key: str,
) -> bool | None:
    """Validate the stable checkout owner, returning None for pre-migration intents.

    New intents are always bound to a server-side owner key. Legacy intents
    without this mapping remain subject to their product's historical owner
    checks; they are never silently rebound by this helper.
    """
    try:
        exists = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='payment_checkout_keys'"
        ).fetchone()
        if not exists:
            return None
        row = db.execute(
            "SELECT checkout_owner FROM payment_checkout_keys WHERE intent_id=? AND product=?",
            (str(intent_id), str(product).lower()),
        ).fetchone()
    except sqlite3.Error:
        return None
    if not row:
        return None
    actual = row["checkout_owner"] if isinstance(row, sqlite3.Row) else row[0]
    return str(actual) == str(owner_key)


def payment_intent_history_failure(db: sqlite3.Connection, intent_id: str,
                                    product: str | None = None) -> tuple[dict[str, Any], int] | None:
    """Return a safe lifecycle response for an expired/purged intent, if known.

    This helper is used by product verifiers after an operational lookup fails.
    It never authorizes settlement and never exposes a receiving address,
    wallet ID, derivation path, internal ledger row or missing commercial data.
    """
    try:
        row = db.execute(
            "SELECT product,status,ledger_state FROM payment_intent_ledger WHERE intent_id=?",
            (str(intent_id or "").strip(),),
        ).fetchone()
    except sqlite3.Error:
        return None
    if not row:
        return None
    ledger_product = str(row["product"] or "unknown").lower()
    requested_product = str(product or "").strip().lower()
    if requested_product and ledger_product not in ("unknown", requested_product):
        return None
    if row["ledger_state"] == "legacy_incomplete":
        return ({
            "success": False,
            "error": "legacy_payment_intent_metadata_missing",
            "message": (
                "We found an older NESS receiving address, but its original purchase details "
                "are no longer available. No service has been activated. Do not send another "
                "payment; contact support with your transaction hash."
            ),
            "recovery_required": True,
        }, 410)
    status = str(row["status"] or "").lower()
    if status == "expired":
        return ({
            "success": False,
            "error": "payment_intent_expired",
            "message": (
                "This payment request has expired. No service has been activated. If you "
                "already transferred funds, keep the same transaction hash and contact support. "
                "Do not pay again."
            ),
            "recovery_required": True,
        }, 410)
    if status in ("paid", "consumed", "settled"):
        return ({"success": False, "error": "payment_intent_already_settled"}, 409)
    return None


def load_payment_intent_for_verification(
    db: sqlite3.Connection, *, intent_id: str, product: str
):
    """Load an operational intent or safely rehydrate a purged expired xPub intent.

    The 90-day operational cleanup is not allowed to erase a payment recipient's
    ability to prove a late-arriving transfer. Rehydration is permitted only from
    a complete permanent ledger snapshot with an immutable xPub path and a pinned
    chain identity. Legacy/shared-address rows and incomplete allocator-only
    history remain non-recoverable and are never fabricated.
    """
    clean_id = str(intent_id or "").strip()
    clean_product = str(product or "").strip().lower()
    if not clean_id or not clean_product:
        return None
    row = db.execute(
        "SELECT * FROM payment_intents WHERE intent_id=? AND product=?",
        (clean_id, clean_product),
    ).fetchone()
    if row:
        return row
    try:
        historical = db.execute(
            "SELECT * FROM payment_intent_ledger WHERE intent_id=? AND product=?",
            (clean_id, clean_product),
        ).fetchone()
    except sqlite3.Error:
        return None
    if not historical:
        return None
    try:
        amount_value = historical["amount_nch"]
        amount = int(amount_value)
        created = datetime.fromisoformat(str(historical["created_at"]).replace("Z", "+00:00"))
        expires = datetime.fromisoformat(str(historical["expires_at"]).replace("Z", "+00:00"))
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        branch = int(historical["derivation_branch"])
        index = int(historical["derivation_index"])
        eligible = (
            str(historical["ledger_state"] or "") == "complete"
            and str(historical["status"] or "").lower() == "expired"
            and str(historical["address_source"] or "").lower() == "xpub"
            and bool(str(historical["wallet_id"] or "").strip())
            and branch == 0 and index >= 0
            and amount > 0 and float(amount_value) == float(amount)
            and bool(str(historical["pay_address"] or "").strip())
            and bool(str(historical["plan"] or "").strip())
            and bool(str(historical["chain_genesis_hash"] or "").strip())
            and expires > created
            and not str(historical["tx_hash"] or "").strip()
        )
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    if not eligible:
        return None
    if db.in_transaction:
        # The caller owns the transaction; keep the rehydration atomic within it.
        db.execute(
            """INSERT OR IGNORE INTO payment_intents
               (intent_id,plan,amount_nch,pay_address,status,tx_hash,created_at,expires_at,
                verified_at,product,wallet_id,derivation_branch,derivation_index,address_source,chain_genesis_hash)
               VALUES (?,?,?,?, 'expired',NULL,?,?,NULL,?,?,?,?,?,?)""",
            (clean_id, historical["plan"], amount, historical["pay_address"],
             historical["created_at"], historical["expires_at"], clean_product,
             historical["wallet_id"], branch, index, "xpub", historical["chain_genesis_hash"]),
        )
    else:
        db.execute("BEGIN IMMEDIATE")
        try:
            db.execute(
                """INSERT OR IGNORE INTO payment_intents
                   (intent_id,plan,amount_nch,pay_address,status,tx_hash,created_at,expires_at,
                    verified_at,product,wallet_id,derivation_branch,derivation_index,address_source,chain_genesis_hash)
                   VALUES (?,?,?,?, 'expired',NULL,?,?,NULL,?,?,?,?,?,?)""",
                (clean_id, historical["plan"], amount, historical["pay_address"],
                 historical["created_at"], historical["expires_at"], clean_product,
                 historical["wallet_id"], branch, index, "xpub", historical["chain_genesis_hash"]),
            )
            db.commit()
        except Exception:
            db.rollback()
            raise
    return db.execute(
        "SELECT * FROM payment_intents WHERE intent_id=? AND product=?",
        (clean_id, clean_product),
    ).fetchone()


def cleanup_payment_intent_records(db: sqlite3.Connection, *, now: datetime | None = None,
                                   retention_days: int = 90) -> tuple[int, int]:
    """Expire operational intents without destroying their financial history.

    Expired pending intents are marked ``expired`` immediately and retained for
    the documented 90-day operational window. Older terminal rows may be
    deleted from the operational table because the permanent ledger trigger
    preserves their complete settlement metadata. The caller owns the
    surrounding SQLite transaction.
    """
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    current = current.astimezone(timezone.utc)
    now_iso = current.isoformat()
    cutoff = (current - timedelta(days=max(1, int(retention_days)))).isoformat()
    expired = db.execute(
        "UPDATE payment_intents SET status='expired' "
        "WHERE status='pending' AND expires_at < ?",
        (now_iso,),
    ).rowcount
    purged = db.execute(
        "DELETE FROM payment_intents WHERE created_at < ? "
        "AND status IN ('expired','paid','cancelled','consumed','failed')",
        (cutoff,),
    ).rowcount
    return max(0, expired), max(0, purged)

def validate_treasury_configuration() -> dict[str, str]:
    """Validate the active receiving mode before network discovery or DB writes."""
    if config.NCH_XPUB_ENABLED:
        if not str(config.NCH_ACCOUNT_XPUB or "").strip():
            raise PaymentIntentError(
                "xPub mode is enabled but NCH_ACCOUNT_XPUB is not configured",
                code="treasury_xpub_missing",
            )
        if not str(config.NCH_XPUB_WALLET_ID or "").strip():
            raise PaymentIntentError(
                "xPub wallet identifier is not configured",
                code="treasury_xpub_wallet_id_missing",
            )
        return {"mode": "xpub", "wallet_id": str(config.NCH_XPUB_WALLET_ID).strip()}

    address = str(config.NCH_PAYMENT_ADDRESS or "").strip()
    if not address:
        raise PaymentIntentError(
            "No payment address is configured while NCH_XPUB_ENABLED=0",
            code="treasury_address_missing",
        )
    return {"mode": "legacy", "wallet_id": ""}


def find_payment_checkout(
    db: sqlite3.Connection, *, product: str, plan: str, checkout_key: str, checkout_owner: str
) -> dict[str, Any] | None:
    """Return an existing immutable checkout before consulting today's XBTS book.

    This makes a lost-response retry recoverable even when the oracle is down or
    the market has moved. The key remains bound to the same product, owner and plan.
    """
    product = str(product or "").strip().lower()
    plan = str(plan or "").strip()
    key = str(checkout_key or "").strip()
    owner = str(checkout_owner or "").strip()
    if not _CHECKOUT_KEY_RE.fullmatch(key) or not _CHECKOUT_OWNER_RE.fullmatch(owner):
        raise PaymentIntentError("Invalid payment checkout identity", code="checkout_identity_invalid")
    if db.in_transaction:
        raise PaymentIntentError("Checkout recovery requires transaction ownership")
    _ensure_payment_intent_schema(db)
    ensure_payment_intent_ledger(db)
    _ensure_payment_pricing_schema(db)
    _ensure_payment_checkout_schema(db)
    digest = hashlib.sha256(key.encode("ascii")).hexdigest()
    mapped = db.execute(
        "SELECT intent_id,plan FROM payment_checkout_keys WHERE product=? AND checkout_owner=? AND checkout_key_hash=?",
        (product, owner, digest),
    ).fetchone()
    if not mapped:
        return None
    if str(mapped["plan"] or "") != plan:
        raise PaymentIntentError("Checkout key is already bound to a different plan", code="checkout_binding_conflict")
    row = db.execute(
        "SELECT * FROM payment_intents WHERE intent_id=? AND product=?",
        (str(mapped["intent_id"]), product),
    ).fetchone()
    if row:
        result = _payment_intent_public_record(row, resumed=True)
        _attach_payment_pricing_snapshot(db, result)
        return result
    historical = db.execute(
        "SELECT * FROM payment_intent_ledger WHERE intent_id=? AND product=?",
        (str(mapped["intent_id"]), product),
    ).fetchone()
    if historical:
        if (str(historical["plan"] or "") != plan
                or not str(historical["pay_address"] or "").strip()
                or not str(historical["created_at"] or "").strip()
                or not str(historical["expires_at"] or "").strip()
                or str(historical["ledger_state"] or "") in ("legacy_incomplete", "conflict")):
            raise PaymentIntentError("Permanent checkout history is incomplete", code="payment_checkout_record_missing")
        result = _payment_intent_public_record(historical, resumed=True)
        _attach_payment_pricing_snapshot(db, result)
        return result
    raise PaymentIntentError(
        "A checkout key exists without its permanent payment record; operator reconciliation is required",
        code="payment_checkout_record_missing",
    )


def create_payment_intent(
    db: sqlite3.Connection,
    *,
    intent_id: str,
    product: str,
    plan: str,
    amount_nch: int,
    created_at: str,
    expires_at: str,
    commit: bool = True,
    checkout_key: str | None = None,
    checkout_owner: str | None = None,
    pricing_snapshot: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create one intent and reserve its receiving address in one IMMEDIATE txn.

    If ``commit=False``, the caller must commit/rollback the open transaction;
    this is used by NESS Voice to atomically create both the suite intent and
    its Voice-specific purchase binding.
    """
    intent_id = str(intent_id or "").strip()
    product = str(product or "").strip().lower()
    plan = str(plan or "").strip()
    created_at = str(created_at or "").strip()
    expires_at = str(expires_at or "").strip()
    # Do not allow int(80.9) -> 80 or bool -> 1. Payment amounts are exact
    # integer NCH; any conversion must be explicit and lossless.
    if isinstance(amount_nch, bool):
        raise PaymentIntentError("Payment amount must be a positive integer")
    if isinstance(amount_nch, int):
        amount = amount_nch
    elif isinstance(amount_nch, str) and re.fullmatch(r"[0-9]+", amount_nch.strip()):
        amount = int(amount_nch.strip())
    else:
        raise PaymentIntentError("Payment amount must be a positive integer")
    if not intent_id or len(intent_id) > 160 or not product or len(product) > 32:
        raise PaymentIntentError("Invalid payment intent identity")
    if not plan or len(plan) > 120 or not created_at or not expires_at or amount <= 0:
        raise PaymentIntentError("Invalid payment intent parameters")
    if (checkout_key is None) != (checkout_owner is None):
        raise PaymentIntentError("Checkout idempotency key and owner must be supplied together", code="checkout_identity_invalid")
    if checkout_key is not None:
        checkout_key = str(checkout_key).strip()
        checkout_owner = str(checkout_owner or "").strip()
        if not _CHECKOUT_KEY_RE.fullmatch(checkout_key) or not _CHECKOUT_OWNER_RE.fullmatch(checkout_owner):
            raise PaymentIntentError("Invalid payment checkout identity", code="checkout_identity_invalid")
        # A high-entropy idempotency key is a browser-held capability. The DB
        # needs only its deterministic digest; never persist the bearer value.
        checkout_key_hash = hashlib.sha256(checkout_key.encode("ascii")).hexdigest()
    else:
        checkout_key_hash = None
    if db.in_transaction:
        raise PaymentIntentError("Payment intent creation requires transaction ownership")

    # Initialize durable records before deciding whether this is a new checkout.
    # A replay of an already-mapped checkout must not depend on current treasury
    # configuration or explorer availability: it is reading an immutable prior
    # decision, not allocating a new address.
    try:
        _ensure_payment_intent_schema(db)
        ensure_payment_intent_ledger(db)
        _ensure_payment_pricing_schema(db)
        if checkout_key is not None:
            _ensure_payment_checkout_schema(db)
    except PaymentIntentError:
        raise
    except sqlite3.Error as exc:
        locked = isinstance(exc, sqlite3.OperationalError) and "locked" in str(exc).lower()
        raise PaymentIntentError(
            "Payment database is temporarily busy during schema validation" if locked
            else "Payment intent schema migration failed",
            code="payment_database_busy" if locked else "payment_schema_missing",
        ) from exc

    checkout_already_mapped = False
    if checkout_key is not None:
        checkout_already_mapped = db.execute(
            "SELECT 1 FROM payment_checkout_keys WHERE product=? AND checkout_owner=? AND checkout_key_hash=?",
            (product, checkout_owner, checkout_key_hash),
        ).fetchone() is not None

    treasury = None
    chain_genesis_hash = None
    if not checkout_already_mapped:
        try:
            # Fail fast on invalid receiving configuration before any public
            # Explorer request. Never permit a static-address fallback in xPub mode.
            treasury = validate_treasury_configuration()
            # Resolve chain identity outside SQLite's writer lock.
            chain_genesis_hash = resolve_chain_genesis_hash(db)
        except Exception:
            # A concurrent request may have committed this exact key while the
            # external validation was running. In that case recovery is still
            # safe because no new address or chain binding is being created.
            if checkout_key is None or db.execute(
                "SELECT 1 FROM payment_checkout_keys WHERE product=? AND checkout_owner=? AND checkout_key_hash=?",
                (product, checkout_owner, checkout_key_hash),
            ).fetchone() is None:
                raise

    try:
        db.execute("BEGIN IMMEDIATE")
        if checkout_key is not None:
            mapped = db.execute(
                "SELECT intent_id,plan,amount_nch FROM payment_checkout_keys "
                "WHERE product=? AND checkout_owner=? AND checkout_key_hash=?",
                (product, checkout_owner, checkout_key_hash),
            ).fetchone()
            if mapped:
                if str(mapped["plan"]) != plan:
                    raise PaymentIntentError(
                        "A checkout key cannot be reused for a different plan",
                        code="checkout_binding_conflict",
                    )
                existing = db.execute(
                    "SELECT * FROM payment_intents WHERE intent_id=? AND product=?",
                    (mapped["intent_id"], product),
                ).fetchone()
                if existing:
                    state = str(existing["status"] or "unknown")
                    if state == "pending":
                        try:
                            exp_dt = datetime.fromisoformat(str(existing["expires_at"]).replace("Z", "+00:00"))
                            if exp_dt.tzinfo is None:
                                exp_dt = exp_dt.replace(tzinfo=timezone.utc)
                            if exp_dt <= datetime.now(timezone.utc):
                                db.execute(
                                    "UPDATE payment_intents SET status='expired' WHERE intent_id=? AND status='pending'",
                                    (mapped["intent_id"],),
                                )
                                existing = db.execute(
                                    "SELECT * FROM payment_intents WHERE intent_id=?", (mapped["intent_id"],)
                                ).fetchone()
                        except (TypeError, ValueError):
                            raise PaymentIntentError("Stored payment intent expiry is malformed", code="payment_intent_corrupt")
                    if str(existing["plan"] or "") != plan:
                        raise PaymentIntentError("Stored checkout intent binding conflicts with its key", code="checkout_binding_conflict")
                    result = _payment_intent_public_record(existing, resumed=True)
                    _attach_payment_pricing_snapshot(db, result)
                    if commit:
                        db.commit()
                    return result
                historical = db.execute(
                    "SELECT * FROM payment_intent_ledger WHERE intent_id=? AND product=?",
                    (mapped["intent_id"], product),
                ).fetchone()
                if historical:
                    # A checkout key must never cause the application to guess
                    # or reconstruct commercial facts from an incomplete ledger row.
                    try:
                        historical_amount = int(historical["amount_nch"])
                    except (TypeError, ValueError):
                        historical_amount = 0
                    if (str(historical["plan"] or "") != plan
                            or not str(historical["pay_address"] or "").strip()
                            or not str(historical["created_at"] or "").strip()
                            or not str(historical["expires_at"] or "").strip()
                            or str(historical["ledger_state"] or "") in ("legacy_incomplete", "conflict")):
                        raise PaymentIntentError(
                            "Permanent checkout history is incomplete or conflicts with its key",
                            code="payment_checkout_record_missing",
                        )
                    result = _payment_intent_public_record(historical, resumed=True)
                    _attach_payment_pricing_snapshot(db, result)
                    if commit:
                        db.commit()
                    return result
                raise PaymentIntentError(
                    "A checkout key exists without its permanent payment record; operator reconciliation is required",
                    code="payment_checkout_record_missing",
                )

        # If the prior mapping disappeared between preflight and the locked
        # re-check, fail closed rather than allocate without validated inputs.
        if treasury is None or chain_genesis_hash is None:
            raise PaymentIntentError(
                "Payment checkout mapping changed during recovery; operator reconciliation is required",
                code="payment_checkout_race_conflict",
            )

        wallet_id = None
        branch = None
        derivation_index = None
        if treasury["mode"] == "xpub":
            try:
                derivation_index, address = allocate_receiving_address(
                    db,
                    wallet_id=config.NCH_XPUB_WALLET_ID,
                    account_xpub=config.NCH_ACCOUNT_XPUB,
                    intent_id=intent_id,
                    created_at=created_at,
                )
            except (XPubError, RuntimeError, ValueError) as exc:
                raise PaymentIntentError("xPub address allocation failed; no shared-address fallback is permitted") from exc
            wallet_id = treasury["wallet_id"]
            branch = 0
            address_source = "xpub"
        else:
            address = str(config.NCH_PAYMENT_ADDRESS or "").strip()
            if not address:
                raise PaymentIntentError("No payment address is configured")
            address_source = "legacy"

        db.execute(
            """INSERT INTO payment_intents
               (intent_id, plan, amount_nch, pay_address, status, created_at, expires_at,
                product, wallet_id, derivation_branch, derivation_index, address_source, chain_genesis_hash)
               VALUES (?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?, ?, ?)""",
            (intent_id, plan, amount, address, created_at, expires_at, product,
             wallet_id, branch, derivation_index, address_source, chain_genesis_hash),
        )
        if pricing_snapshot is not None:
            if not isinstance(pricing_snapshot, dict):
                raise PaymentIntentError("Payment pricing snapshot must be an object", code="payment_pricing_invalid")
            snapshot_amount = pricing_snapshot.get("settlement_amount")
            snapshot_price = str(pricing_snapshot.get("catalog_price_usdt") or "").strip()
            snapshot_asset = str(pricing_snapshot.get("settlement_asset") or "").strip().upper()
            if (isinstance(snapshot_amount, bool) or not isinstance(snapshot_amount, int)
                    or snapshot_amount != amount or not snapshot_price or snapshot_asset != "NCH"):
                raise PaymentIntentError("Payment pricing snapshot does not match the intent amount", code="payment_pricing_binding_conflict")
            db.execute(
                """INSERT INTO payment_intent_pricing
                   (intent_id,product,plan,catalog_price_usdt,settlement_asset,settlement_amount,pricing_json,recorded_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (intent_id, product, plan, snapshot_price, snapshot_asset, amount,
                 json.dumps(pricing_snapshot, sort_keys=True, separators=(",", ":")), created_at),
            )
        if checkout_key is not None:
            db.execute(
                """INSERT INTO payment_checkout_keys
                   (product,checkout_owner,checkout_key_hash,intent_id,plan,amount_nch,created_at)
                   VALUES (?,?,?,?,?,?,?)""",
                (product, checkout_owner, checkout_key_hash, intent_id, plan, amount, created_at),
            )
        result = {
            "intent_id": intent_id,
            "product": product,
            "plan": plan,
            "amount_nch": amount,
            "pay_address": address,
            "created_at": created_at,
            "expires_at": expires_at,
            "address_source": address_source,
            "chain_genesis_hash": chain_genesis_hash,
            "wallet_id": wallet_id,
            "derivation_branch": branch,
            "derivation_index": derivation_index,
            "status": "pending",
            "resumed": False,
        }
        _attach_payment_pricing_snapshot(db, result)
        if commit:
            db.commit()
        return result
    except PaymentIntentError:
        db.rollback()
        raise
    except Exception as exc:
        db.rollback()
        locked = isinstance(exc, sqlite3.OperationalError) and "locked" in str(exc).lower()
        raise PaymentIntentError(
            "Payment database is temporarily busy while reserving the receiving address" if locked
            else "Could not atomically create payment intent and reserve its address",
            code="payment_database_busy" if locked else "payment_storage_error",
        ) from exc
