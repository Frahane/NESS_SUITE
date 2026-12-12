"""
NESS Wormhole — paid access licenses for client-side tools (DPO / Offline).

No payload storage. Payment follows suite contracts:
  intent → verify_nch → _tx_already_used → _claim_tx → grant license.
"""
from __future__ import annotations

from payment_verification_errors import public_payment_verification_error

import secrets
import string
from datetime import datetime, timedelta, timezone

from config import WORMHOLE_TOOLS
from payment_security import payment_intent_is_live, payment_intent_can_be_verified
from payment_intents import (create_payment_intent as persist_payment_intent, PaymentIntentError,
                              payment_intent_failure_response, payment_intent_history_failure, load_payment_intent_for_verification,
                              record_payment_fulfillment, load_payment_fulfillment,
                              validate_payment_checkout_owner, find_payment_checkout)

_ALPH = string.ascii_letters + string.digits + "-_"


def _now():
    return datetime.now(timezone.utc)


def _new_id(n=24):
    return "".join(secrets.choice(_ALPH) for _ in range(n))


def _device_key(deps):
    fn = deps.get("_client_device_id")
    if not fn:
        return ""
    try:
        d = (fn() or "").strip()
    except Exception:
        d = ""
    if not d or d == "anon":
        return ""
    return d


def _init_schema(get_db):
    db = get_db()
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS wormhole_licenses (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            tool          TEXT NOT NULL,
            device_id     TEXT NOT NULL,
            tx_hash       TEXT,
            amount_nch    INTEGER NOT NULL DEFAULT 0,
            created_at    TEXT NOT NULL,
            expires_at    TEXT NOT NULL,
            status        TEXT NOT NULL DEFAULT 'active'
        )
        """
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_wh_lic_device_tool "
        "ON wormhole_licenses(device_id, tool, status, expires_at)"
    )
    db.commit()


def _active_license(db, tool: str, device_id: str):
    now = _now().isoformat()
    return db.execute(
        """
        SELECT * FROM wormhole_licenses
         WHERE tool = ? AND device_id = ? AND status = 'active'
           AND expires_at > ?
         ORDER BY expires_at DESC LIMIT 1
        """,
        (tool, device_id, now),
    ).fetchone()


def register(app, deps: dict):
    get_db = deps["get_db"]
    jsonify = deps["jsonify"]
    request = deps["request"]
    HAS_FLASK = deps["HAS_FLASK"]
    render_template = deps.get("render_template")
    rate_ok = deps["_rate_ok"]
    rate_key = deps["_rate_key"]
    rate_global = deps.get("_rate_global")
    claim_tx = deps["_claim_tx"]
    tx_already = deps["_tx_already_used"]
    verify_nch = deps["verify_nch_payment_on_chain"]
    intent_policy = deps.get("_payment_intent_verification_policy")
    snapshot_unchanged = deps.get("_payment_intent_snapshot_unchanged")
    record_address_credit = deps.get("_record_payment_address_credit")
    persist_address_credit = deps.get("_persist_verified_payment_address_credit")
    ExplorerUnavailable = deps["ExplorerUnavailable"]
    PaymentVerificationError = deps["PaymentVerificationError"]
    normalize_txid = deps["_normalize_txid"]
    is_plausible_txid = deps["_is_plausible_txid"]
    explorer_payload = deps.get("_explorer_unavailable_payload")
    enqueue_notification = deps.get("_enqueue_notification")

    _schema_ready = {"ok": False}

    def _ensure_schema():
        if _schema_ready["ok"]:
            return
        try:
            db = get_db()
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS wormhole_licenses (
                    id            INTEGER PRIMARY KEY AUTOINCREMENT,
                    tool          TEXT NOT NULL,
                    device_id     TEXT NOT NULL,
                    tx_hash       TEXT,
                    amount_nch    INTEGER NOT NULL DEFAULT 0,
                    created_at    TEXT NOT NULL,
                    expires_at    TEXT NOT NULL,
                    status        TEXT NOT NULL DEFAULT 'active'
                )
                """
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_wh_lic_device_tool "
                "ON wormhole_licenses(device_id, tool, status, expires_at)"
            )
            # payment_intents.product may be missing on older DBs
            try:
                cols = [r[1] for r in db.execute("PRAGMA table_info(payment_intents)").fetchall()]
                if cols and "product" not in cols:
                    db.execute(
                        "ALTER TABLE payment_intents "
                        "ADD COLUMN product TEXT NOT NULL DEFAULT 'mail'"
                    )
            except Exception:
                pass
            db.commit()
            _schema_ready["ok"] = True
        except Exception as exc:
            print(f"[WORMHOLE] schema init: {exc}")

    try:
        if HAS_FLASK:
            with app.app_context():
                _ensure_schema()
        else:
            _ensure_schema()
    except Exception as exc:
        print(f"[WORMHOLE] schema boot: {exc}")

    def _tool_or_400(tool: str):
        tool = (tool or "").strip().lower()
        if tool not in WORMHOLE_TOOLS:
            return None, (jsonify({"success": False, "error": "Unknown wormhole tool"}), 400)
        return tool, None

    @app.route("/api/wormhole/catalog", methods=["GET"])
    def api_wormhole_catalog():
        _ensure_schema()
        items = []
        for k, v in WORMHOLE_TOOLS.items():
            items.append({
                "id": v["id"],
                "label": v["label"],
                "is_paid": float(v.get("price_usdt", "0") or 0) > 0,
                "price_nch": None,
                "ttl_minutes": int(v["ttl_minutes"]),
                "tagline": v.get("tagline") or "",
                "free": float(v.get("price_usdt", "0") or 0) <= 0,
            })
        return jsonify({
            "success": True,
            "tools": items,
            "payment_flow": "create_intent_for_unique_address",
        })

    @app.route("/api/wormhole/access", methods=["GET"])
    def api_wormhole_access():
        _ensure_schema()
        tool = (request.args.get("tool") or "").strip().lower()
        tool, err = _tool_or_400(tool)
        if err:
            return err
        meta = WORMHOLE_TOOLS[tool]
        price_usdt = str(meta.get("price_usdt", "0"))
        if float(price_usdt or 0) <= 0:
            return jsonify({
                "success": True,
                "allowed": True,
                "free": True,
                "tool": tool,
                "is_paid": False,
                "price_nch": "0",
                "expires_at": None,
            })
        device = _device_key(deps)
        if not device:
            return jsonify({
                "success": True,
                "allowed": False,
                "free": False,
                "tool": tool,
                "is_paid": True,
                "error": "Device identity required",
                "need_device": True,
            })
        db = get_db()
        row = _active_license(db, tool, device)
        if row:
            return jsonify({
                "success": True,
                "allowed": True,
                "free": False,
                "tool": tool,
                "is_paid": True,
                "expires_at": row["expires_at"],
                "ttl_minutes": int(meta["ttl_minutes"]),
            })
        return jsonify({
            "success": True,
            "allowed": False,
            "free": False,
            "tool": tool,
            "is_paid": True,
            "ttl_minutes": int(meta["ttl_minutes"]),
            "payment_flow": "create_intent_for_unique_address",
        })

    @app.route("/api/wormhole/intent", methods=["POST"])
    def api_wormhole_intent():
        _ensure_schema()
        if rate_global and not rate_global("wh_intent", limit=40, window=60):
            return jsonify({"success": False, "error": "Global request rate limit reached. Please retry shortly."}), 429
        if not rate_ok(rate_key("wh_intent"), limit=12, window=60):
            return jsonify({"success": False, "error": "Too many attempts"}), 429
        checkout_body = {}
        try:
            if HAS_FLASK and getattr(request, "is_json", False):
                checkout_body = request.get_json(silent=True) or {}
        except Exception:
            checkout_body = {}
        tool = (request.form.get("tool") or checkout_body.get("tool") or "").strip().lower()
        checkout_key = (request.form.get("checkout_key") or checkout_body.get("checkout_key") or "").strip() or None
        tool, err = _tool_or_400(tool)
        if err:
            return err
        meta = WORMHOLE_TOOLS[tool]
        price_usdt = str(meta.get("price_usdt", "0"))
        if float(price_usdt or 0) <= 0:
            return jsonify({"success": False, "error": "This tool is free — no payment required"}), 400
        device = _device_key(deps)
        if not device:
            return jsonify({"success": False, "error": "Device identity required"}), 400
        if not checkout_key or len(checkout_key) < 32 or len(checkout_key) > 128:
            return jsonify({"success": False, "error": "checkout_key_required"}), 400
        db = get_db()
        plan_binding = f"wormhole:{tool}"
        checkout_owner = f"wormhole:{device}"
        try:
            # Resume the immutable checkout before reading a newer XBTS book.
            created_intent = find_payment_checkout(
                db, product="wormhole", plan=plan_binding,
                checkout_key=checkout_key, checkout_owner=checkout_owner,
            )
            if created_intent is None:
                from catalog_pricing import quote_catalog_item
                pricing_snapshot = quote_catalog_item("wormhole", tool)
                now = _now()
                expires = now + timedelta(minutes=30)
                created_intent = persist_payment_intent(
                    db, intent_id=_new_id(32), product="wormhole", plan=plan_binding,
                    amount_nch=int(pricing_snapshot["settlement_amount"]),
                    created_at=now.isoformat(), expires_at=expires.isoformat(),
                    checkout_key=checkout_key, checkout_owner=checkout_owner,
                    pricing_snapshot=pricing_snapshot,
                )
        except Exception as exc:
            if isinstance(exc, PaymentIntentError):
                payload, status = payment_intent_failure_response("wormhole_checkout", exc)
                return jsonify(payload), status
            from catalog_pricing import CatalogPricingError
            if isinstance(exc, CatalogPricingError):
                return jsonify({"success": False, "error": exc.code, "message": str(exc)}), 503
            return jsonify({"success": False, "error": "payment_unavailable", "message": "Payment pricing is temporarily unavailable."}), 503
        return jsonify({
            "success": True,
            "intent_id": created_intent["intent_id"],
            "tool": tool,
            "amount_nch": created_intent["amount_nch"],
            "pay_address": created_intent["pay_address"],
            "expires_at": created_intent["expires_at"],
            "address_source": created_intent.get("address_source", "unknown"),
            "recoverable_after_expiry": created_intent.get("address_source") == "xpub",
            "ttl_minutes": int(meta["ttl_minutes"]),
            "status": created_intent.get("status", "pending"),
            "resumed": bool(created_intent.get("resumed", False)),
        })

    @app.route("/api/wormhole/verify", methods=["POST"])
    def api_wormhole_verify():
        if not callable(record_address_credit):
            return jsonify({"success": False, "error": "Payment address credit ledger unavailable. Keep the same TXID; do not pay again."}), 503
        _ensure_schema()
        if rate_global and not rate_global("wh_verify", limit=30, window=60):
            return jsonify({"success": False, "error": "Global request rate limit reached. Please retry shortly."}), 429
        if not rate_ok(rate_key("wh_verify"), limit=10, window=60):
            return jsonify({"success": False, "error": "Too many attempts"}), 429
        tool = (request.form.get("tool") or "").strip().lower()
        tool, err = _tool_or_400(tool)
        if err:
            return err
        meta = WORMHOLE_TOOLS[tool]
        price_usdt = str(meta.get("price_usdt", "0"))
        if float(price_usdt or 0) <= 0:
            return jsonify({"success": True, "allowed": True, "free": True, "is_paid": False, "tool": tool})
        device = _device_key(deps)
        if not device:
            return jsonify({"success": False, "error": "Device identity required"}), 400
        tx_hash = normalize_txid(request.form.get("tx_hash") or "")
        if not is_plausible_txid(tx_hash):
            return jsonify({"success": False, "error": "Invalid transaction hash"}), 400
        intent_id = (request.form.get("intent_id") or "").strip()
        if not intent_id:
            return jsonify({"success": False, "error": "Missing payment intent"}), 400

        db = get_db()
        if validate_payment_checkout_owner(
            db, intent_id=intent_id, product="wormhole", owner_key=f"wormhole:{device}"
        ) is False:
            return jsonify({"success": False, "error": "payment_intent_owner_mismatch"}), 403
        intent = load_payment_intent_for_verification(db, intent_id=intent_id, product="wormhole")
        if not intent:
            historical_failure = payment_intent_history_failure(db, intent_id, "wormhole")
            if historical_failure:
                body, status = historical_failure
                return jsonify(body), status
            return jsonify({"success": False, "error": "Payment intent not found or already used"}), 404
        if (intent["plan"] or "") != f"wormhole:{tool}":
            return jsonify({"success": False, "error": "Tool mismatch"}), 400
        if intent["status"] == "consumed":
            if (intent["tx_hash"] or "").lower() != tx_hash.lower():
                return jsonify({"success": False, "error": "Payment intent was settled by a different transaction"}), 409
            replay = load_payment_fulfillment(
                db, intent_id=intent_id, product="wormhole",
                owner_key=f"wormhole:{device}", tx_hash=tx_hash,
            )
            if replay:
                return jsonify(replay)
            existing_exact = db.execute(
                "SELECT * FROM wormhole_licenses WHERE tool=? AND device_id=? AND tx_hash=? ORDER BY created_at DESC LIMIT 1",
                (tool, device, tx_hash),
            ).fetchone()
            if existing_exact:
                return jsonify({
                    "success": True, "allowed": True, "tool": tool,
                    "expires_at": existing_exact["expires_at"],
                    "amount_nch": int(existing_exact["amount_nch"]),
                    "txid": tx_hash, "already_fulfilled": True,
                })
            return jsonify({
                "success": False, "error": "payment_fulfillment_recovery_required",
                "message": "Payment was verified but the Wormhole license record requires recovery. Do not pay again.",
                "recovery_required": True, "txid": tx_hash,
            }), 503
        if intent["status"] not in ("pending", "expired"):
            return jsonify({"success": False, "error": "Payment intent is not verifiable"}), 409
        existing = _active_license(db, tool, device)
        if existing:
            return jsonify({
                "success": False, "error": "license_already_active",
                "message": "This device already has an active license. The submitted TXID was not consumed.",
                "expires_at": existing["expires_at"],
            }), 409
        if tx_already(db, tx_hash, product="wormhole", intent_id=intent_id):
            return jsonify({"success": False, "error": "Transaction already used"}), 409
        required_nch = int(intent["amount_nch"])
        allowed, late_xpub = intent_policy(db, intent, product="wormhole") if intent_policy else (payment_intent_can_be_verified(intent, now=_now()), False)
        if not allowed:
            return jsonify({"success": False, "error": "Payment intent expired or is not safely recoverable"}), 410

        try:
            chain = verify_nch(
                tx_hash,
                expected_address=intent["pay_address"],
                min_hours=required_nch,
                exact_amount=False,
                not_before=intent["created_at"],
                expected_chain_genesis_hash=intent["chain_genesis_hash"],
                allow_late_xpub_recovery=late_xpub,
            )
        except ExplorerUnavailable as e:
            if explorer_payload:
                return jsonify(explorer_payload(e)), 503
            return jsonify({"success": False, "error": str(e), "explorer_ok": False}), 503
        except PaymentVerificationError as e:
            return jsonify(public_payment_verification_error(e)), getattr(e, "http_status", 400)
        except Exception as e:
            return jsonify({"success": False, "error": f"Verification failed: {e}"}), 502

        try:
            if not callable(persist_address_credit):
                raise RuntimeError("Durable payment receipt service unavailable")
            persist_address_credit(db, intent=intent, tx_hash=tx_hash, chain=chain,
                                   product="wormhole", plan=f"wormhole:{tool}",
                                   fulfillment_reference=f"{tool}:{device}")
        except Exception as exc:
            db.rollback()
            print(f"[WORMHOLE] address receipt could not be committed: {type(exc).__name__}")
            return jsonify({"success": False, "error": "Payment was verified but its permanent address receipt could not be saved. Keep the same TXID; do not pay again.", "recovery_required": True, "txid": tx_hash}), 503

        try:
            db.execute("BEGIN IMMEDIATE")
            current_intent = db.execute(
                "SELECT * FROM payment_intents WHERE intent_id=? AND product='wormhole'", (intent_id,)
            ).fetchone()
            if snapshot_unchanged and not snapshot_unchanged(current_intent, intent):
                raise RuntimeError("Wormhole payment intent snapshot changed")
            allowed_now, late_now = intent_policy(db, current_intent, product="wormhole") if intent_policy else (payment_intent_can_be_verified(current_intent, now=_now()), False)
            if not allowed_now or bool(chain.get("late_xpub_recovery")) and not bool(late_now):
                raise PermissionError("Wormhole payment intent is no longer recoverable")
            actual_nch = int(chain["hours_received"])
            if not claim_tx(
                db, tx_hash, "wormhole", amount_nch=actual_nch, ref_id=f"{tool}:{device[:16]}",
                intent_id=intent_id, block_seq=chain.get("block_seq"),
                block_hash=chain.get("block_hash"), confirmations=chain.get("confirmations"),
            ):
                raise FileExistsError("Transaction already used")
            if record_address_credit:
                record_address_credit(
                    db, intent=current_intent, tx_hash=tx_hash, chain=chain,
                    product="wormhole", plan=f"wormhole:{tool}",
                    fulfillment_reference=f"{tool}:{device}",
                )

            now = _now()
            expires = now + timedelta(minutes=int(meta["ttl_minutes"]))
            prev = db.execute(
                """SELECT expires_at FROM wormhole_licenses
                    WHERE tool=? AND device_id=? AND status='active'
                    ORDER BY expires_at DESC LIMIT 1""",
                (tool, device),
            ).fetchone()
            if prev:
                try:
                    prev_exp = datetime.fromisoformat(prev["expires_at"])
                    if prev_exp.tzinfo is None:
                        prev_exp = prev_exp.replace(tzinfo=timezone.utc)
                    if prev_exp > now:
                        expires = prev_exp + timedelta(minutes=int(meta["ttl_minutes"]))
                except Exception:
                    pass

            db.execute(
                """INSERT INTO wormhole_licenses
                   (tool,device_id,tx_hash,amount_nch,created_at,expires_at,status)
                   VALUES (?,?,?,?,?,?,'active')""",
                (tool, device, tx_hash, actual_nch, now.isoformat(), expires.isoformat()),
            )
            changed = db.execute(
                "UPDATE payment_intents SET status='consumed',tx_hash=?,verified_at=? "
                "WHERE intent_id=? AND status IN ('pending','expired') AND product='wormhole'",
                (tx_hash, now.isoformat(), intent_id),
            )
            if changed.rowcount != 1:
                raise RuntimeError("Wormhole payment intent changed during activation")
            if enqueue_notification:
                enqueue_notification(db, device, "wormhole", "license_activated",
                                     dedupe_key=f"wormhole:license-activated:{tool}:{tx_hash}")
            result = {
                "success": True, "allowed": True, "tool": tool,
                "expires_at": expires.isoformat(), "amount_nch": actual_nch,
                "txid": tx_hash, "hours_received": actual_nch,
            }
            record_payment_fulfillment(
                db, intent_id=intent_id, product="wormhole", owner_key=f"wormhole:{device}",
                fulfillment_kind="license", resource_id=f"{tool}:{device}",
                tx_hash=tx_hash, result=result, fulfilled_at=now.isoformat(),
            )
            db.commit()
            return jsonify(result)
        except FileExistsError:
            db.rollback()
            return jsonify({"success": False, "error": "Transaction already used"}), 409
        except PermissionError:
            db.rollback()
            return jsonify({"success": False, "error": "Payment intent is no longer recoverable"}), 409
        except Exception as exc:
            db.rollback()
            print(f"[WORMHOLE] payment credit commit failed: {type(exc).__name__}")
            return jsonify({"success": False, "error": "Payment receipt could not be committed. Keep the same TXID; do not pay again."}), 503

    # Page routes (templates already exist; inject catalog server-side)
    if HAS_FLASK and render_template:
        @app.route("/wormhole")
        def wormhole_hub():
            try:
                from app import build_og_meta
                meta = build_og_meta("wormhole", path="/wormhole")
            except Exception:
                meta = {}
            return render_template(
                "wormhole.html",
                tools=WORMHOLE_TOOLS,
                pay_address="",
                **meta,
            )

        @app.route("/wormhole/dpo")
        def wormhole_dpo():
            try:
                from app import build_og_meta
                meta = build_og_meta("wormhole", path="/wormhole/dpo")
            except Exception:
                meta = {}
            return render_template(
                "wormhole_dpo.html",
                tool=WORMHOLE_TOOLS["dpo"],
                pay_address="",
                **meta,
            )

        @app.route("/wormhole/offline")
        def wormhole_offline():
            try:
                from app import build_og_meta
                meta = build_og_meta("wormhole", path="/wormhole/offline")
            except Exception:
                meta = {}
            return render_template(
                "wormhole_offline.html",
                tool=WORMHOLE_TOOLS["offline"],
                pay_address="",
                **meta,
            )
