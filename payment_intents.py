"""Atomic payment-intent creation with per-intent NCH receiving addresses.

The xPub is a watch-only deployment secret-in-the-privacy-sense (not a spending
secret): it is never persisted, logged, returned to clients, or embedded in an
archive. When xPub mode is enabled, any configuration/derivation failure blocks
intent creation. There is deliberately no static-address fallback.
"""
from __future__ import annotations

import sqlite3
from typing import Any

import config
from nch_xpub import allocate_receiving_address, XPubError


class PaymentIntentError(RuntimeError):
    """A payment intent could not be created safely."""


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
    try:
        amount = int(amount_nch)
    except (TypeError, ValueError, OverflowError) as exc:
        raise PaymentIntentError("Payment amount must be a positive integer") from exc
    if not intent_id or len(intent_id) > 160 or not product or len(product) > 32:
        raise PaymentIntentError("Invalid payment intent identity")
    if not plan or len(plan) > 120 or not created_at or not expires_at or amount <= 0:
        raise PaymentIntentError("Invalid payment intent parameters")
    if db.in_transaction:
        raise PaymentIntentError("Payment intent creation requires transaction ownership")

    try:
        db.execute("BEGIN IMMEDIATE")
        cols = {row[1] for row in db.execute("PRAGMA table_info(payment_intents)").fetchall()}
        if not cols:
            raise PaymentIntentError("Core payment_intents schema is unavailable")
        migrations = (
            ("wallet_id", "TEXT"),
            ("derivation_branch", "INTEGER"),
            ("derivation_index", "INTEGER"),
            ("address_source", "TEXT NOT NULL DEFAULT 'legacy'"),
        )
        for name, declaration in migrations:
            if name not in cols:
                db.execute(f"ALTER TABLE payment_intents ADD COLUMN {name} {declaration}")
        db.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_payment_intents_xpub_path "
            "ON payment_intents(wallet_id, derivation_branch, derivation_index) "
            "WHERE wallet_id IS NOT NULL AND derivation_branch IS NOT NULL AND derivation_index IS NOT NULL"
        )

        wallet_id = None
        branch = None
        derivation_index = None
        if config.NCH_XPUB_ENABLED:
            if not config.NCH_ACCOUNT_XPUB:
                raise PaymentIntentError("xPub mode is enabled but NCH_ACCOUNT_XPUB is not configured")
            if not config.NCH_XPUB_WALLET_ID:
                raise PaymentIntentError("xPub wallet identifier is not configured")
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
            wallet_id = config.NCH_XPUB_WALLET_ID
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
                product, wallet_id, derivation_branch, derivation_index, address_source)
               VALUES (?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?, ?)""",
            (intent_id, plan, amount, address, created_at, expires_at, product,
             wallet_id, branch, derivation_index, address_source),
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
        raise PaymentIntentError("Could not atomically create payment intent and reserve its address") from exc
