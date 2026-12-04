"""Atomic payment-intent creation with per-intent NCH receiving addresses.

The xPub is a watch-only deployment secret-in-the-privacy-sense (not a spending
secret): it is never persisted, logged, returned to clients, or embedded in an
archive. When xPub mode is enabled, any configuration/derivation failure blocks
intent creation. There is deliberately no static-address fallback.
"""
from __future__ import annotations

import logging
import re
import secrets
import sqlite3
from datetime import datetime, timezone
from typing import Any

import config
from nch_xpub import allocate_receiving_address, XPubError

_PAYMENT_LOG = logging.getLogger("ness.payments")
_PAYMENT_USER_MESSAGE = "We couldn't prepare your payment right now. Please try again shortly."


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
    if db.in_transaction:
        raise PaymentIntentError("Payment intent creation requires transaction ownership")

    # Fail fast on a missing treasury address/xPub. Do this before any public
    # Explorer request so a local configuration error cannot masquerade as a
    # chain-source outage or return a generic 503 after avoidable network delay.
    treasury = validate_treasury_configuration()

    # Discover/persist chain identity before acquiring the write lock for address
    # allocation. The public HTTP call must never hold SQLite's writer lock.
    chain_genesis_hash = resolve_chain_genesis_hash(db)
    try:
        _ensure_payment_intent_schema(db)
    except PaymentIntentError:
        raise
    except sqlite3.Error as exc:
        locked = isinstance(exc, sqlite3.OperationalError) and "locked" in str(exc).lower()
        raise PaymentIntentError(
            "Payment database is temporarily busy during schema validation" if locked
            else "Payment intent schema migration failed",
            code="payment_database_busy" if locked else "payment_schema_missing",
        ) from exc

    try:
        db.execute("BEGIN IMMEDIATE")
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
        }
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
