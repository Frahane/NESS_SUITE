"""Monthly NESS Voice IP-privacy subscription and settlement.

The 1:1 call itself remains free by default. This module sells a 30-day privacy
entitlement, paid once in NCH using a fresh direct XBTS bid-book quote. The
entitlement is append-only and call creation snapshots its exact subscription.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from payment_intents import create_payment_intent as persist_payment_intent, PaymentIntentError, payment_intent_failure_response
from xbts_economic_oracle import get_oracle_status, get_settlement_quote, XBTSOracleError, InsufficientLiquidity
from payment_verification_errors import public_payment_verification_error

_CHECKOUT_RE = re.compile(r"^[A-Za-z0-9_-]{32,128}$")


def init_schema(conn: sqlite3.Connection) -> None:
    """Add the monthly privacy ledger and immutable call entitlement snapshots."""
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS voip_ipmask_subscription_payments (
        intent_id TEXT PRIMARY KEY,
        owner_wallet_id TEXT NOT NULL REFERENCES voip_identities(wallet_id),
        plan TEXT NOT NULL CHECK(plan='monthly'),
        amount_nch INTEGER NOT NULL CHECK(amount_nch > 0),
        state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','paid')),
        tx_hash TEXT UNIQUE,
        subscription_id TEXT,
        created_at TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        paid_at TEXT,
        catalog_price_usdt TEXT,
        target_usdt_with_buffer TEXT,
        execution_buffer_bps INTEGER,
        market_asset_id TEXT,
        market_value_usdt TEXT,
        market_rate_usdt_per_nch TEXT,
        market_route TEXT,
        market_block_number INTEGER,
        market_block_time TEXT,
        market_checked_at TEXT,
        market_quote_expires_at TEXT,
        market_book_sha256 TEXT,
        market_source TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_voip_ipmask_payment_owner
        ON voip_ipmask_subscription_payments(owner_wallet_id,state,created_at DESC);
    CREATE TRIGGER IF NOT EXISTS voip_ipmask_payment_snapshot_immutable
        BEFORE UPDATE ON voip_ipmask_subscription_payments
        WHEN NEW.intent_id IS NOT OLD.intent_id
          OR NEW.owner_wallet_id IS NOT OLD.owner_wallet_id
          OR NEW.plan IS NOT OLD.plan
          OR NEW.amount_nch IS NOT OLD.amount_nch
          OR NEW.created_at IS NOT OLD.created_at
          OR NEW.expires_at IS NOT OLD.expires_at
          OR NEW.catalog_price_usdt IS NOT OLD.catalog_price_usdt
          OR NEW.target_usdt_with_buffer IS NOT OLD.target_usdt_with_buffer
          OR NEW.execution_buffer_bps IS NOT OLD.execution_buffer_bps
          OR NEW.market_asset_id IS NOT OLD.market_asset_id
          OR NEW.market_value_usdt IS NOT OLD.market_value_usdt
          OR NEW.market_rate_usdt_per_nch IS NOT OLD.market_rate_usdt_per_nch
          OR NEW.market_route IS NOT OLD.market_route
          OR NEW.market_block_number IS NOT OLD.market_block_number
          OR NEW.market_block_time IS NOT OLD.market_block_time
          OR NEW.market_checked_at IS NOT OLD.market_checked_at
          OR NEW.market_quote_expires_at IS NOT OLD.market_quote_expires_at
          OR NEW.market_book_sha256 IS NOT OLD.market_book_sha256
          OR NEW.market_source IS NOT OLD.market_source
          OR (OLD.state='paid' AND (
                NEW.state IS NOT OLD.state OR NEW.tx_hash IS NOT OLD.tx_hash
                OR NEW.subscription_id IS NOT OLD.subscription_id OR NEW.paid_at IS NOT OLD.paid_at))
        BEGIN SELECT RAISE(ABORT,'voip_ipmask_subscription_payments snapshot is immutable'); END;
    CREATE TRIGGER IF NOT EXISTS voip_ipmask_payments_no_delete
        BEFORE DELETE ON voip_ipmask_subscription_payments
        BEGIN SELECT RAISE(ABORT,'voip_ipmask_subscription_payments is append-only'); END;

    CREATE TABLE IF NOT EXISTS voip_ipmask_subscriptions (
        subscription_id TEXT PRIMARY KEY,
        owner_wallet_id TEXT NOT NULL REFERENCES voip_identities(wallet_id),
        intent_id TEXT NOT NULL UNIQUE REFERENCES voip_ipmask_subscription_payments(intent_id),
        tx_hash TEXT NOT NULL UNIQUE,
        amount_nch INTEGER NOT NULL CHECK(amount_nch > 0),
        starts_at REAL NOT NULL,
        expires_at REAL NOT NULL CHECK(expires_at > starts_at),
        created_at REAL NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_voip_ipmask_sub_owner_expiry
        ON voip_ipmask_subscriptions(owner_wallet_id,expires_at DESC);

    CREATE TABLE IF NOT EXISTS voip_ipmask_subscription_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        subscription_id TEXT NOT NULL REFERENCES voip_ipmask_subscriptions(subscription_id),
        owner_wallet_id TEXT NOT NULL REFERENCES voip_identities(wallet_id),
        action TEXT NOT NULL CHECK(action IN ('purchased','renewed','revoked')),
        previous_expiry REAL,
        resulting_expiry REAL NOT NULL,
        intent_id TEXT NOT NULL,
        tx_hash TEXT NOT NULL,
        details_json TEXT NOT NULL DEFAULT '{}',
        created_at REAL NOT NULL,
        UNIQUE(intent_id,action)
    );
    CREATE TRIGGER IF NOT EXISTS voip_ipmask_subscription_events_no_update
        BEFORE UPDATE ON voip_ipmask_subscription_events
        BEGIN SELECT RAISE(ABORT,'voip_ipmask_subscription_events is append-only'); END;
    CREATE TRIGGER IF NOT EXISTS voip_ipmask_subscription_events_no_delete
        BEFORE DELETE ON voip_ipmask_subscription_events
        BEGIN SELECT RAISE(ABORT,'voip_ipmask_subscription_events is append-only'); END;
    CREATE TRIGGER IF NOT EXISTS voip_ipmask_subscriptions_no_update
        BEFORE UPDATE ON voip_ipmask_subscriptions
        BEGIN SELECT RAISE(ABORT,'voip_ipmask_subscriptions is append-only'); END;
    CREATE TRIGGER IF NOT EXISTS voip_ipmask_subscriptions_no_delete
        BEFORE DELETE ON voip_ipmask_subscriptions
        BEGIN SELECT RAISE(ABORT,'voip_ipmask_subscriptions is append-only'); END;
    """)

    payment_cols = {row[1] for row in conn.execute(
        "PRAGMA table_info(voip_ipmask_subscription_payments)").fetchall()}
    for column, definition in (
        ("catalog_price_usdt", "TEXT"),
        ("target_usdt_with_buffer", "TEXT"),
        ("execution_buffer_bps", "INTEGER"),
        ("market_asset_id", "TEXT"),
        ("market_value_usdt", "TEXT"),
        ("market_rate_usdt_per_nch", "TEXT"),
        ("market_route", "TEXT"),
        ("market_block_number", "INTEGER"),
        ("market_block_time", "TEXT"),
        ("market_checked_at", "TEXT"),
        ("market_quote_expires_at", "TEXT"),
        ("market_book_sha256", "TEXT"),
        ("market_source", "TEXT"),
    ):
        if column not in payment_cols:
            conn.execute(f"ALTER TABLE voip_ipmask_subscription_payments ADD COLUMN {column} {definition}")

    call_cols = {row[1] for row in conn.execute("PRAGMA table_info(voip_calls)").fetchall()}
    for column, definition in (
        ("privacy_subscription_id", "TEXT"),
        ("privacy_subscription_expires_at", "REAL"),
    ):
        if column not in call_cols:
            conn.execute(f"ALTER TABLE voip_calls ADD COLUMN {column} {definition}")

    # Replace the earlier per-minute-only insert guard with a database-enforced
    # monthly entitlement snapshot. Existing active calls are not rewritten.
    conn.executescript("""
    DROP TRIGGER IF EXISTS voip_call_relay_billing_guard_insert;
    DROP TRIGGER IF EXISTS voip_call_relay_billing_guard_update;
    CREATE TRIGGER voip_call_relay_billing_guard_insert
    BEFORE INSERT ON voip_calls WHEN NEW.privacy_mode='relay'
      AND NOT (
        (
          COALESCE(NEW.billing_enabled,0)=0
          AND COALESCE(NEW.billing_credit_seconds_per_minute,0)=0
          AND NEW.privacy_subscription_id IS NOT NULL
          AND NEW.privacy_subscription_expires_at > CAST(strftime('%s','now') AS REAL)
          AND EXISTS (
            SELECT 1 FROM voip_ipmask_subscriptions s
            WHERE s.subscription_id=NEW.privacy_subscription_id
              AND s.owner_wallet_id=NEW.caller_id
              AND s.starts_at <= CAST(strftime('%s','now') AS REAL)
              AND s.expires_at=NEW.privacy_subscription_expires_at
              AND s.expires_at > CAST(strftime('%s','now') AS REAL)
              AND NOT EXISTS (
                SELECT 1 FROM voip_ipmask_subscription_events e
                WHERE e.subscription_id=s.subscription_id AND e.action='revoked'
              )
          )
        )
        OR
        (COALESCE(NEW.billing_enabled,0)=1 AND NEW.billing_credit_seconds_per_minute BETWEEN 1 AND 3600)
      )
    BEGIN SELECT RAISE(ABORT, 'relay calls require a valid monthly privacy subscription snapshot or positive caller-funded legacy billing'); END;

    CREATE TRIGGER voip_call_relay_billing_guard_update
    BEFORE UPDATE OF privacy_mode,billing_enabled,billing_credit_seconds_per_minute,
                     privacy_subscription_id,privacy_subscription_expires_at ON voip_calls
    WHEN NEW.privacy_mode IS NOT OLD.privacy_mode
      OR NEW.billing_enabled IS NOT OLD.billing_enabled
      OR NEW.billing_credit_seconds_per_minute IS NOT OLD.billing_credit_seconds_per_minute
      OR NEW.privacy_subscription_id IS NOT OLD.privacy_subscription_id
      OR NEW.privacy_subscription_expires_at IS NOT OLD.privacy_subscription_expires_at
    BEGIN SELECT RAISE(ABORT, 'call privacy and subscription terms are immutable'); END;
    """)


def active_subscription(db: sqlite3.Connection, wallet_id: str, now: float | None = None):
    current = time.time() if now is None else float(now)
    return db.execute(
        "SELECT s.* FROM voip_ipmask_subscriptions s "
        "WHERE s.owner_wallet_id=? AND s.starts_at<=? AND s.expires_at>? "
        "AND NOT EXISTS (SELECT 1 FROM voip_ipmask_subscription_events e "
        "WHERE e.subscription_id=s.subscription_id AND e.action='revoked') "
        "ORDER BY s.expires_at DESC,s.created_at DESC LIMIT 1",
        (wallet_id, current, current),
    ).fetchone()


def _price() -> Decimal | None:
    raw = str(os.environ.get("NESS_VOIP_IP_MASKING_SUBSCRIPTION_PRICE_USDT", "1.50")).strip()
    if not raw or len(raw) > 32:
        return None
    try:
        value = Decimal(raw)
    except (InvalidOperation, ValueError):
        return None
    if not value.is_finite() or value <= 0 or value > Decimal("1000"):
        return None
    return value.quantize(Decimal("0.000001"))


def _days() -> int:
    try:
        return 30 if int(os.environ.get("NESS_VOIP_IP_MASKING_SUBSCRIPTION_DAYS", "30")) == 30 else 30
    except (TypeError, ValueError):
        return 30


def _enabled(name: str) -> bool:
    return str(os.environ.get(name, "0")).strip().lower() in {"1", "true", "yes", "on"}


def register_routes(app, deps: dict[str, Any], core: dict[str, Any]) -> None:
    request = deps["request"]
    jsonify = deps["jsonify"]
    auth = core["auth"]

    def body() -> dict:
        value = request.get_json(silent=True) if getattr(request, "is_json", False) else None
        return value if isinstance(value, dict) else {}

    def policy() -> dict:
        operational = core["ip_masking_policy"]()
        price = _price()
        status = get_oracle_status()
        return {
            **operational,
            "subscription_required": True,
            "subscription_days": _days(),
            "billing_model": "monthly_subscription",
            "sales_enabled": _enabled("NESS_VOIP_IP_MASKING_SUBSCRIPTION_SALES_ENABLED"),
            "payment_binding_confirmed": _enabled("NESS_VOIP_IP_MASKING_SUBSCRIPTION_PAYMENT_BINDING_CONFIRMED"),
            "pricing_activation_confirmed": bool(status.get("pricing_activation_confirmed")),
            "oracle_enabled": bool(status.get("enabled")),
        }

    def valuation(*, force: bool = False) -> dict:
        price = _price()
        oracle_status = get_oracle_status()
        result: dict[str, Any] = {
            "available": False, "asset": "NCH",
            "catalog_price_usdt": format(price.normalize(), "f") if price is not None else None,
            "usdt_asset": "XBTSX.USDT", "oracle_enabled": bool(oracle_status.get("enabled")),
            "pricing_activation_confirmed": bool(oracle_status.get("pricing_activation_confirmed")),
            "status": "catalog_price_not_configured" if price is None else "oracle_disabled",
        }
        if price is None or not oracle_status.get("enabled"):
            return result
        try:
            quote = get_settlement_quote(
                "NCH", price,
                buffer_bps=core["execution_buffer_bps"](),
                force=force,
            )
        except InsufficientLiquidity as exc:
            result.update({"status": "insufficient_bid_liquidity", "error_code": exc.code})
            return result
        except XBTSOracleError as exc:
            result.update({"status": exc.code, "error_code": exc.code})
            return result
        except Exception:
            result.update({"status": "xbts_quote_internal_error", "error_code": "xbts_quote_internal_error"})
            return result
        result.update(quote)
        result["available"] = True
        result["pricing_activation_confirmed"] = bool(oracle_status.get("pricing_activation_confirmed"))
        # NCH checkout is a direct PrivateNess settlement. A qualified positive
        # on-chain price reference is sufficient to calculate the payer amount;
        # XBTS execution depth and maker concentration remain separate diagnostics.
        result["sales_eligible"] = (quote.get("pricing_available") is True
                                    and result["pricing_activation_confirmed"])
        result["status"] = "qualified" if result["sales_eligible"] else (
            "operator_qualification_required" if not result["pricing_activation_confirmed"]
            else "price_reference_unavailable"
        )
        return result

    def payment_dependencies_ready() -> bool:
        required = (
            "_claim_tx", "_tx_already_used", "verify_nch_payment_on_chain",
            "_payment_intent_verification_policy", "_payment_intent_snapshot_unchanged",
            "_persist_verified_payment_address_credit", "_record_payment_address_credit",
            "_normalize_txid", "_is_plausible_txid", "ExplorerUnavailable", "PaymentVerificationError",
        )
        return all(callable(deps.get(name)) for name in required[:-2]) and all(deps.get(name) for name in required[-2:])

    def sales_ready(market: dict | None = None) -> bool:
        current = policy()
        value = market if isinstance(market, dict) else {}
        return bool(
            current.get("enabled")
            and current.get("available")
            and current.get("turn_configured")
            and current.get("relay_guardrails_confirmed")
            and current.get("sales_enabled")
            and current.get("payment_binding_confirmed")
            and current.get("pricing_activation_confirmed")
            and value.get("available")
            and value.get("sales_eligible")
            and value.get("route") == "direct"
            and value.get("usdt_asset_id") == "1.3.5589"
            and int(value.get("amount_due_atomic_units") or 0) > 0
            and payment_dependencies_ready()
        )

    def reply(payload: dict, status: int = 200):
        return jsonify(payload), status

    @app.route("/api/voip/ip-masking/subscription/status", methods=["POST"])
    def ipmask_subscription_status():
        data = body(); db = deps["get_db"](); wallet_id = auth(db, data)
        if not wallet_id:
            return reply({"success": False, "error": "Authentication failed"}, 401)
        current = time.time()
        sub = active_subscription(db, wallet_id, current)
        latest = db.execute(
            "SELECT expires_at FROM voip_ipmask_subscriptions s WHERE owner_wallet_id=? "
            "AND NOT EXISTS (SELECT 1 FROM voip_ipmask_subscription_events e "
            "WHERE e.subscription_id=s.subscription_id AND e.action='revoked') "
            "ORDER BY expires_at DESC LIMIT 1", (wallet_id,),
        ).fetchone()
        market = valuation(force=False)
        current_policy = policy()
        current_policy["sales_available"] = sales_ready(market)
        return reply({"success": True,
            "subscription": {"active": bool(sub),
                "subscription_id": str(sub["subscription_id"]) if sub else None,
                "expires_at": float(sub["expires_at"]) if sub else (float(latest["expires_at"]) if latest else None),
                "price_nch": market.get("token_amount_due") if market.get("available") else None,
                "duration_days": _days(),
                "sales_available": current_policy["sales_available"]},
            "ip_masking": current_policy,
            "privacy_notice": "Other participants are not shown your public IP address during a protected call. Network and infrastructure providers may still process connection metadata."})

    @app.route("/api/voip/ip-masking/subscription/intent", methods=["POST"])
    def ipmask_subscription_intent():
        data = body(); db = deps["get_db"](); wallet_id = auth(db, data)
        if not wallet_id:
            return reply({"success": False, "error": "Authentication failed"}, 401)
        checkout_key = str(data.get("checkout_key") or "").strip()
        if not _CHECKOUT_RE.fullmatch(checkout_key):
            return reply({"success": False, "error_code": "CHECKOUT_KEY_REQUIRED"}, 400)
        rate_ok = deps.get("_rate_ok"); rate_key = deps.get("_rate_key")
        if callable(rate_ok) and callable(rate_key) and not rate_ok(rate_key(f"voip_ipmask_intent:{wallet_id}"), limit=5, window=300):
            return reply({"success": False, "error": "Too many privacy-plan checkout attempts."}, 429)

        now = datetime.now(timezone.utc)
        owner = f"voip_ipmask:{wallet_id}"
        key_hash = hashlib.sha256(checkout_key.encode("ascii")).hexdigest()
        mapped = None
        try:
            mapped = db.execute(
                "SELECT intent_id,plan,amount_nch FROM payment_checkout_keys "
                "WHERE product='voip_ipmask' AND checkout_owner=? AND checkout_key_hash=?",
                (owner, key_hash),
            ).fetchone()
        except sqlite3.OperationalError as exc:
            if "no such table" not in str(exc).lower():
                return reply({"success": False, "error_code": "PAYMENT_CHECKOUT_LOOKUP_FAILED"}, 503)

        market: dict[str, Any] = {}
        if mapped:
            price_nch = int(mapped["amount_nch"] or 0)
            if mapped["plan"] != "monthly" or price_nch <= 0:
                return reply({"success": False, "error_code": "CHECKOUT_BINDING_CONFLICT"}, 409)
            expires = now + timedelta(minutes=10)
        else:
            market = valuation(force=True)
            if not sales_ready(market):
                return reply({"success": False, "error_code": "IP_MASKING_SALES_NOT_READY",
                    "error": "The monthly privacy plan is not available yet.",
                    "readiness": {"turn_configured": policy().get("turn_configured"),
                                  "guardrails_confirmed": policy().get("relay_guardrails_confirmed"),
                                  "pricing_activation_confirmed": policy().get("pricing_activation_confirmed"),
                                  "market_status": market.get("status")}}, 503)
            try:
                price_nch = int(market["amount_due_atomic_units"])
                quote_expiry = datetime.fromisoformat(str(market["quote_expires_at"]).replace("Z", "+00:00"))
                expires = min(now + timedelta(minutes=10), quote_expiry)
                if price_nch <= 0 or price_nch > 2_000_000_000 or expires <= now:
                    raise ValueError("invalid market quote")
            except (KeyError, TypeError, ValueError):
                return reply({"success": False, "error_code": "XBTS_SETTLEMENT_QUOTE_INVALID"}, 503)

        intent_id = secrets.token_urlsafe(24)
        try:
            created = persist_payment_intent(
                db, intent_id=intent_id, product="voip_ipmask", plan="monthly",
                amount_nch=price_nch, created_at=now.isoformat(), expires_at=expires.isoformat(),
                commit=False, checkout_key=checkout_key, checkout_owner=owner,
            )
            intent_id = str(created["intent_id"])
            prior = db.execute("SELECT * FROM voip_ipmask_subscription_payments WHERE intent_id=?", (intent_id,)).fetchone()
            if created.get("resumed"):
                if (not prior or prior["owner_wallet_id"] != wallet_id or prior["plan"] != "monthly"
                        or int(prior["amount_nch"]) != int(created["amount_nch"])):
                    db.rollback()
                    return reply({"success": False, "error_code": "CHECKOUT_BINDING_CONFLICT"}, 409)
            else:
                if not sales_ready(market):
                    db.rollback()
                    return reply({"success": False, "error_code": "IP_MASKING_MARKET_REQUALIFICATION_REQUIRED"}, 503)
                db.execute("""INSERT INTO voip_ipmask_subscription_payments(
                    intent_id,owner_wallet_id,plan,amount_nch,state,created_at,expires_at,
                    catalog_price_usdt,target_usdt_with_buffer,execution_buffer_bps,market_asset_id,
                    market_value_usdt,market_rate_usdt_per_nch,market_route,market_block_number,
                    market_block_time,market_checked_at,market_quote_expires_at,market_book_sha256,market_source)
                    VALUES(?,?, 'monthly',?,'pending',?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (intent_id, wallet_id, price_nch, now.isoformat(), expires.isoformat(),
                     market.get("catalog_price_usdt"), market.get("target_usdt_with_buffer"),
                     market.get("execution_buffer_bps"), market.get("usdt_asset_id"),
                     market.get("market_value_usdt"), market.get("effective_usdt_per_asset"),
                     market.get("route"), market.get("head_block_number"), market.get("head_block_time"),
                     market.get("checked_at_utc"), market.get("quote_expires_at"),
                     market.get("book_sha256"), market.get("source")))
            db.commit()
        except Exception as exc:
            db.rollback()
            payload, status = payment_intent_failure_response("voip_ipmask_subscription_checkout", exc)
            return reply(payload, status)

        persisted = db.execute("SELECT * FROM voip_ipmask_subscription_payments WHERE intent_id=?", (intent_id,)).fetchone()
        return reply({"success": True, "intent_id": intent_id, "product": "voip_ipmask", "plan": "monthly",
            "amount_nch": int(created["amount_nch"]), "pay_address": created["pay_address"],
            "expires_at": created["expires_at"], "address_source": created.get("address_source", "unknown"),
            "recoverable_after_expiry": created.get("address_source") == "xpub",
            "status": created.get("status", "pending"), "resumed": bool(created.get("resumed")),
            "amount_asset": "NCH"})

    @app.route("/api/voip/ip-masking/subscription/verify", methods=["POST"])
    def ipmask_subscription_verify():
        data = body(); db = deps["get_db"](); wallet_id = auth(db, data)
        if not wallet_id:
            return reply({"success": False, "error": "Authentication failed"}, 401)
        intent_id = str(data.get("intent_id") or "").strip()
        try:
            tx_hash = deps["_normalize_txid"](str(data.get("tx_hash") or ""))
        except Exception:
            tx_hash = ""
        if not intent_id or len(intent_id) > 160 or not deps["_is_plausible_txid"](tx_hash):
            return reply({"success": False, "error": "Invalid payment verification request."}, 400)

        payment = db.execute("""SELECT s.*,p.status AS core_status,p.expires_at AS core_expires,
            p.plan AS core_plan,p.amount_nch AS core_amount,p.pay_address AS core_address,
            p.tx_hash AS core_tx_hash,p.created_at AS core_created,p.wallet_id AS core_wallet_id,
            p.derivation_branch AS core_branch,p.derivation_index AS core_index,
            p.address_source AS core_source,p.chain_genesis_hash AS core_genesis
            FROM voip_ipmask_subscription_payments s JOIN payment_intents p ON p.intent_id=s.intent_id
            WHERE s.intent_id=? AND s.owner_wallet_id=? AND p.product='voip_ipmask'""",
            (intent_id, wallet_id)).fetchone()
        if not payment:
            return reply({"success": False, "error": "Privacy subscription payment intent not found."}, 404)
        if payment["state"] == "paid":
            if str(payment["tx_hash"] or "").lower() != tx_hash.lower():
                return reply({"success": False, "error_code": "PAYMENT_TXID_CONFLICT"}, 409)
            sub = db.execute("SELECT * FROM voip_ipmask_subscriptions WHERE subscription_id=? AND intent_id=? AND tx_hash=?",
                             (payment["subscription_id"], intent_id, tx_hash)).fetchone()
            if not sub:
                return reply({"success": False, "error_code": "SUBSCRIPTION_FULFILLMENT_RECOVERY_REQUIRED",
                    "recovery_required": True, "error": "The payment is recorded; subscription recovery is required. Do not pay again."}, 503)
            return reply({"success": True, "already_paid": True,
                "subscription": {"subscription_id": sub["subscription_id"], "starts_at": sub["starts_at"],
                    "expires_at": sub["expires_at"], "active": float(sub["expires_at"]) > time.time()}})

        suite_intent = {"intent_id": intent_id, "product": "voip_ipmask", "plan": payment["core_plan"],
            "amount_nch": payment["core_amount"], "pay_address": payment["core_address"],
            "status": payment["core_status"], "tx_hash": payment["core_tx_hash"],
            "created_at": payment["core_created"], "expires_at": payment["core_expires"],
            "wallet_id": payment["core_wallet_id"], "derivation_branch": payment["core_branch"],
            "derivation_index": payment["core_index"], "address_source": payment["core_source"],
            "chain_genesis_hash": payment["core_genesis"]}
        if suite_intent["plan"] != "monthly" or int(suite_intent["amount_nch"] or 0) != int(payment["amount_nch"]):
            return reply({"success": False, "error_code": "PAYMENT_INTENT_SNAPSHOT_MISMATCH"}, 409)
        allowed, late_xpub = deps["_payment_intent_verification_policy"](db, suite_intent, product="voip_ipmask")
        if payment["core_status"] not in ("pending", "expired") or not allowed:
            return reply({"success": False, "error_code": "PAYMENT_INTENT_NOT_RECOVERABLE"}, 410)
        if deps["_tx_already_used"](db, tx_hash, product="voip_ipmask", intent_id=intent_id):
            return reply({"success": False, "error_code": "PAYMENT_TXID_ALREADY_USED"}, 409)
        try:
            chain = deps["verify_nch_payment_on_chain"](
                tx_hash, expected_address=payment["core_address"],
                min_hours=int(payment["amount_nch"]), exact_amount=True,
                not_before=payment["core_created"],
                expected_chain_genesis_hash=payment["core_genesis"],
                allow_late_xpub_recovery=late_xpub)
        except deps["ExplorerUnavailable"] as exc:
            payload = deps.get("_explorer_unavailable_payload")
            return (jsonify(payload(exc)), 503) if callable(payload) else reply({"success": False, "error": "Payment explorer unavailable."}, 503)
        except deps["PaymentVerificationError"] as exc:
            return reply(public_payment_verification_error(exc), getattr(exc, "http_status", 400) or 400)
        except Exception:
            return reply({"success": False, "error": "Payment verification failed."}, 500)
        try:
            deps["_persist_verified_payment_address_credit"](
                db, intent=suite_intent, tx_hash=tx_hash, chain=chain,
                product="voip_ipmask", plan="monthly", fulfillment_reference=wallet_id)
        except Exception:
            db.rollback()
            return reply({"success": False, "error_code": "PAYMENT_RECEIPT_RECOVERY_REQUIRED",
                "recovery_required": True, "txid": tx_hash,
                "error": "Payment proof was obtained but its receipt could not be committed. Retry with the same TXID; do not pay again."}, 503)

        try:
            db.execute("BEGIN IMMEDIATE")
            current_payment = db.execute("SELECT * FROM voip_ipmask_subscription_payments WHERE intent_id=?", (intent_id,)).fetchone()
            current_intent = db.execute("SELECT * FROM payment_intents WHERE intent_id=? AND product='voip_ipmask'", (intent_id,)).fetchone()
            if (not current_payment or current_payment["state"] != "pending" or current_payment["owner_wallet_id"] != wallet_id
                    or not current_intent or current_intent["status"] not in ("pending", "expired")):
                db.rollback()
                replay = db.execute("SELECT * FROM voip_ipmask_subscription_payments WHERE intent_id=? AND owner_wallet_id=? AND state='paid'",
                                    (intent_id, wallet_id)).fetchone()
                if replay and str(replay["tx_hash"] or "").lower() == tx_hash.lower():
                    sub = db.execute("SELECT * FROM voip_ipmask_subscriptions WHERE subscription_id=? AND intent_id=? AND tx_hash=?",
                                     (replay["subscription_id"], intent_id, tx_hash)).fetchone()
                    if sub:
                        return reply({"success": True, "already_paid": True,
                            "subscription": {"subscription_id": sub["subscription_id"], "starts_at": sub["starts_at"],
                                "expires_at": sub["expires_at"], "active": float(sub["expires_at"]) > time.time()}})
                return reply({"success": False, "error_code": "SUBSCRIPTION_FULFILLMENT_CONFLICT"}, 409)
            if not deps["_payment_intent_snapshot_unchanged"](dict(current_intent), suite_intent):
                raise RuntimeError("privacy subscription payment snapshot changed")
            allowed_now, late_now = deps["_payment_intent_verification_policy"](db, dict(current_intent), product="voip_ipmask")
            if not allowed_now or (bool(chain.get("late_xpub_recovery")) and not late_now):
                raise PermissionError("privacy subscription payment is no longer recoverable")
            if not deps["_claim_tx"](db, tx_hash, "voip_ipmask", amount_nch=int(chain["hours_received"]),
                                      ref_id=None, intent_id=intent_id, block_seq=chain.get("block_seq"),
                                      block_hash=chain.get("block_hash"), confirmations=chain.get("confirmations")):
                raise FileExistsError("payment transaction already used")
            deps["_record_payment_address_credit"](db, intent=dict(current_intent), tx_hash=tx_hash,
                chain=chain, product="voip_ipmask", plan="monthly", fulfillment_reference=wallet_id)
            now_epoch = time.time()
            previous = active_subscription(db, wallet_id, now_epoch)
            starts_at = max(now_epoch, float(previous["expires_at"])) if previous else now_epoch
            expires_at = starts_at + _days() * 86400
            subscription_id = secrets.token_urlsafe(18)
            db.execute("INSERT INTO voip_ipmask_subscriptions(subscription_id,owner_wallet_id,intent_id,tx_hash,amount_nch,starts_at,expires_at,created_at) VALUES(?,?,?,?,?,?,?,?)",
                (subscription_id, wallet_id, intent_id, tx_hash, int(payment["amount_nch"]), starts_at, expires_at, now_epoch))
            action = "renewed" if previous else "purchased"
            db.execute("INSERT INTO voip_ipmask_subscription_events(subscription_id,owner_wallet_id,action,previous_expiry,resulting_expiry,intent_id,tx_hash,details_json,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (subscription_id, wallet_id, action, float(previous["expires_at"]) if previous else None,
                 expires_at, intent_id, tx_hash, json.dumps({"plan": "monthly", "days": _days()}, sort_keys=True), now_epoch))
            db.execute("UPDATE voip_ipmask_subscription_payments SET state='paid',tx_hash=?,subscription_id=?,paid_at=? WHERE intent_id=? AND state='pending'",
                       (tx_hash, subscription_id, datetime.now(timezone.utc).isoformat(), intent_id))
            db.execute("UPDATE payment_intents SET status='paid',tx_hash=?,verified_at=? WHERE intent_id=? AND product='voip_ipmask' AND status IN ('pending','expired')",
                       (tx_hash, datetime.now(timezone.utc).isoformat(), intent_id))
            if db.execute("SELECT changes()").fetchone()[0] != 1:
                raise RuntimeError("privacy subscription payment intent state changed")
            db.commit()
            return reply({"success": True, "already_paid": False,
                "subscription": {"subscription_id": subscription_id, "starts_at": starts_at,
                    "expires_at": expires_at, "active": True, "plan": "monthly"}})
        except (PermissionError, FileExistsError, sqlite3.Error, RuntimeError, KeyError, ValueError):
            db.rollback()
            return reply({"success": False, "error_code": "SUBSCRIPTION_FULFILLMENT_CONFLICT",
                "recovery_required": True, "txid": tx_hash,
                "error": "The payment receipt is preserved, but activation requires the exact same-intent/same-TXID retry. Do not pay again."}, 503)
