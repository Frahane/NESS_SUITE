"""
NESS Invoice — ephemeral NCH invoices (no on-chain memo required).

Payment identification on NESS / Skycoin Fiber (no memo field):
  1. Exact destination address (merchant pay-to)
  2. Minimum NCH (coin-hours) amount on outputs to that address
  3. Transaction hash submitted by the payer (anti-replay via UNIQUE)

Never rely on OP_RETURN / memo — Fiber does not expose a reliable memo path.
"""

from __future__ import annotations

from payment_verification_errors import public_payment_verification_error

import json
import re
import secrets
import sqlite3
import config
from datetime import datetime, timedelta, timezone
from pathlib import Path

from config import BASE_DIR, DB_PATH
from notifications import device_id_from_owner_key
from payment_intents import (resolve_chain_genesis_hash, PaymentIntentError,
                              payment_intent_failure_response)

# ── Limits (no service fee in MVP — merchant receives full amount) ───────────
INVOICE_MAX_ACTIVE_PER_DEVICE = 10
INVOICE_MAX_UNPAID_PER_PURPOSE = 3  # anti-abuse soft limit; global device cap still applies
INVOICE_MAX_TITLE = 120
INVOICE_MAX_DESCRIPTION = 2000
INVOICE_MIN_AMOUNT_NCH = 1
INVOICE_MAX_AMOUNT_NCH = 50_000_000
# Allowed lifetimes (hours)
INVOICE_TTL_CHOICES_HOURS = (1, 6, 24, 72, 168)  # 1h … 7d
INVOICE_DEFAULT_TTL_HOURS = 24

# Multi-purpose labels (UI). Stored as short codes.
PURPOSE_CHOICES = {
    "invoice": {"id": "invoice", "label": "Invoice", "hint": "Bill for work or a product"},
    "coffee": {"id": "coffee", "label": "Buy me a coffee", "hint": "Tips and small support"},
    "fund": {"id": "fund", "label": "Fundraiser", "hint": "Collect toward a goal"},
    "other": {"id": "other", "label": "Payment request", "hint": "Any NCH payment link"},
}
DEFAULT_PURPOSE = "invoice"

_ADDRESS_RE = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{20,50}$")  # Skycoin/Fiber base58

_deps: dict = {}


def register(app, deps: dict):
    """Wire invoice routes onto the shared Flask / MiniApp instance."""
    global _deps
    required_security_deps = ("_tx_already_used", "_claim_tx")
    missing = [name for name in required_security_deps if not callable(deps.get(name))]
    if missing:
        raise RuntimeError("NESS Invoice payment security dependencies missing: " + ", ".join(missing))
    _deps = deps
    _init_invoice_schema()
    _mount_routes(app, deps)


def _invoice_paid_receipt_consistent(db: sqlite3.Connection, invoice, tx_hash: str) -> bool:
    """Fail closed unless a settled invoice has its exact permanent receipt and replay claim."""
    try:
        txid = str(tx_hash or "").strip().lower()
        invoice_id = int(invoice["id"])
        expected_intent = f"invoice:{invoice_id}"
        expected_address = str(invoice["pay_to_address"] or "")
        expected_purpose = str(invoice["purpose"] or "invoice")
        expected_amount = int(invoice["amount_nch"])
        received_amount = int(invoice["amount_received"])
        if (not re.fullmatch(r"[0-9a-f]{64}", txid) or not expected_address
                or expected_amount <= 0 or received_amount < expected_amount
                or str(invoice["status"] or "").lower() != "paid"
                or str(invoice["tx_hash"] or "").lower() != txid):
            return False
        rows = db.execute(
            "SELECT * FROM payment_address_credits WHERE tx_hash=? OR intent_id=?",
            (txid, expected_intent),
        ).fetchall()
        if len(rows) != 1:
            return False
        receipt = rows[0]
        if not (
            str(receipt["tx_hash"] or "").lower() == txid
            and str(receipt["intent_id"] or "") == expected_intent
            and str(receipt["product"] or "").lower() == "invoice"
            and str(receipt["plan"] or "") == expected_purpose
            and str(receipt["pay_address"] or "") == expected_address
            and str(receipt["address_source"] or "").lower() == "merchant"
            and int(receipt["expected_amount_nch"]) == expected_amount
            and int(receipt["received_amount_nch"]) == received_amount
            and str(receipt["asset_code"] or "") == "FIBER_COIN_HOURS"
            and str(receipt["chain_genesis_hash"] or "") == str(invoice["chain_genesis_hash"] or "")
            and int(receipt["block_seq"]) > 0
            and bool(re.fullmatch(r"[0-9a-f]{64}", str(receipt["block_hash"] or "").lower()))
            and int(receipt["confirmations"]) >= 1
            and int(receipt["block_timestamp"]) > 0
        ):
            return False
        outputs = json.loads(receipt["outputs_json"] or "[]")
        if (not isinstance(outputs, list) or not outputs
                or any(not isinstance(item, dict) or item.get("dst") != expected_address
                       or isinstance(item.get("amount_atomic"), bool)
                       or not isinstance(item.get("amount_atomic"), int)
                       or item["amount_atomic"] <= 0 for item in outputs)
                or sum(item["amount_atomic"] for item in outputs) != received_amount):
            return False
        used = db.execute(
            "SELECT product,intent_id,state FROM used_transactions WHERE tx_hash=?",
            (txid,),
        ).fetchone()
        if (not used or str(used["product"] or "") != "invoice"
                or str(used["intent_id"] or "") != expected_intent
                or str(used["state"] or "consumed") != "consumed"):
            return False
        return True
    except (sqlite3.Error, KeyError, IndexError, TypeError, ValueError, json.JSONDecodeError):
        return False


def _init_invoice_schema(get_db=None):
    conn = sqlite3.connect(DB_PATH, timeout=15)
    try:
        conn.execute("PRAGMA busy_timeout=15000")
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='invoices'"
        ).fetchone()
        if not exists:
            conn.execute("""CREATE TABLE invoices (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                public_token TEXT UNIQUE NOT NULL,
                manage_token TEXT UNIQUE NOT NULL,
                title TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                amount_nch INTEGER NOT NULL,
                pay_to_address TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'unpaid',
                tx_hash TEXT UNIQUE,
                amount_received INTEGER,
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                paid_at TEXT,
                creator_key TEXT,
                purpose TEXT NOT NULL DEFAULT 'invoice',
                chain_genesis_hash TEXT
            )""")
        cols = {r[1] for r in conn.execute("PRAGMA table_info(invoices)").fetchall()}
        if "purpose" not in cols:
            conn.execute("ALTER TABLE invoices ADD COLUMN purpose TEXT NOT NULL DEFAULT 'invoice'")
        if "chain_genesis_hash" not in cols:
            conn.execute("ALTER TABLE invoices ADD COLUMN chain_genesis_hash TEXT")
        indexes = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND name LIKE 'idx_invoice_%'"
        ).fetchall()}
        if "idx_invoice_public" not in indexes:
            conn.execute("CREATE UNIQUE INDEX idx_invoice_public ON invoices(public_token)")
        if "idx_invoice_manage" not in indexes:
            conn.execute("CREATE UNIQUE INDEX idx_invoice_manage ON invoices(manage_token)")
        if "idx_invoice_status" not in indexes:
            conn.execute("CREATE INDEX idx_invoice_status ON invoices(status, expires_at)")
        conn.commit()
    finally:
        conn.close()


def _new_token() -> str:
    return secrets.token_urlsafe(18)


def _valid_ness_address(addr: str) -> bool:
    addr = (addr or "").strip()
    return bool(_ADDRESS_RE.match(addr))


def _parse_ttl_hours(raw) -> int:
    try:
        h = int(raw)
    except (TypeError, ValueError):
        return INVOICE_DEFAULT_TTL_HOURS
    if h in INVOICE_TTL_CHOICES_HOURS:
        return h
    # nearest allowed
    return min(INVOICE_TTL_CHOICES_HOURS, key=lambda x: abs(x - h))


def cleanup_invoices_expired():
    """Expire unpaid invoices past TTL. Dedicated connection (no Flask context)."""
    conn = None
    try:
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000;")
        now = datetime.now(timezone.utc).isoformat()
        conn.execute(
            "UPDATE invoices SET status = 'expired' "
            "WHERE status = 'unpaid' AND expires_at < ?",
            (now,),
        )
        # Paid invoices are merchant financial records, not disposable UI
        # sessions. Retain them indefinitely so their title, purpose, amount,
        # merchant destination and TXID remain reconcilable with the permanent
        # payment_address_credits / used_transactions ledgers. Only unpaid
        # terminal invoices may be pruned after the operational retention.
        cutoff = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
        conn.execute(
            "DELETE FROM invoices WHERE status IN ('expired','cancelled') "
            "AND tx_hash IS NULL AND created_at < ?",
            (cutoff,),
        )
        conn.commit()
    except Exception as exc:
        print(f"[INVOICE] cleanup error: {exc}")
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def _mount_routes(app, deps: dict):
    get_db = deps["get_db"]
    jsonify = deps["jsonify"]
    request = deps["request"]
    HAS_FLASK = deps["HAS_FLASK"]
    render_template = deps.get("render_template")
    _rate_ok = deps["_rate_ok"]
    _rate_key = deps["_rate_key"]
    _owner_key = deps.get("_owner_key") or (lambda kind="inv": _rate_key(kind))

    def _invoice_owner_keys():
        """Current stable key + legacy rate_key form (inv:ip:device)."""
        keys = []
        try:
            keys.append(_owner_key("inv"))
        except Exception:
            pass
        try:
            leg = _rate_key("inv")
            if leg not in keys:
                keys.append(leg)
        except Exception:
            pass
        return keys

    def _device_id_only():
        try:
            # deps may expose via owner key "inv:DEVICE"
            ok = _owner_key("inv")
            if isinstance(ok, str) and ok.startswith("inv:"):
                return ok.split(":", 1)[1]
        except Exception:
            pass
        return "anon"

    def _fetch_mine_rows(db, statuses=None):
        statuses = statuses or ("unpaid", "paid", "expired", "cancelled")
        owner_keys = _invoice_owner_keys()
        device = _device_id_only()
        st_ph = ",".join("?" * len(statuses))
        params = list(statuses)
        clauses = []
        if owner_keys:
            ph = ",".join("?" * len(owner_keys))
            clauses.append(f"creator_key IN ({ph})")
            params.extend(owner_keys)
        # Legacy rows: any creator_key that ends with this device id
        if device and device != "anon" and len(device) >= 8:
            clauses.append("creator_key LIKE ?")
            params.append("%" + device)
        if not clauses:
            return []
        where_own = "(" + " OR ".join(clauses) + ")"
        sql = (
            f"SELECT public_token, title, description, amount_nch, purpose, status, "
            f"expires_at, created_at, paid_at, creator_key "
            f"FROM invoices WHERE status IN ({st_ph}) AND {where_own} "
            f"ORDER BY created_at DESC LIMIT 40"
        )
        return db.execute(sql, tuple(params)).fetchall()

    def _row_to_mine_item(row):
        purpose = (row["purpose"] if "purpose" in row.keys() else "invoice") or "invoice"
        return {
            "token": row["public_token"],
            "title": row["title"],
            "amount_nch": row["amount_nch"],
            "purpose": purpose,
            "purpose_label": PURPOSE_CHOICES.get(purpose, PURPOSE_CHOICES["invoice"])["label"],
            "status": row["status"],
            "expires_at": row["expires_at"],
            "created_at": row["created_at"],
            "public_path": f"/invoice/i/{row['public_token']}",
        }
    verify_nch = deps["verify_nch_payment_on_chain"]
    ExplorerUnavailable = deps["ExplorerUnavailable"]
    PaymentVerificationError = deps["PaymentVerificationError"]
    _normalize_txid = deps["_normalize_txid"]
    _is_plausible_txid = deps["_is_plausible_txid"]
    probe_explorer_cached = deps["probe_explorer_cached"]
    explorer_payload = deps["_explorer_unavailable_payload"]
    json_mod = deps.get("json", json)
    record_address_credit = deps.get("_record_payment_address_credit")
    persist_address_credit = deps.get("_persist_verified_payment_address_credit")

    def _page(extra=None):
        extra = extra or {}
        if HAS_FLASK and render_template:
            try:
                from app import build_og_meta
                meta = build_og_meta("invoice", path="/invoice")
                meta.update(extra)
            except Exception:
                meta = dict(extra)
            return render_template("invoice.html", **meta)
        html = (BASE_DIR / "templates" / "invoice.html").read_text(encoding="utf-8")
        return html

    @app.route("/invoice")
    def invoice_index():
        return _page()

    @app.route("/invoice/i/<token>")
    def invoice_public_page(token):
        """Public pay link — Open Graph image follows invoice purpose."""
        purpose = "invoice"
        title_override = None
        desc_override = None
        try:
            db = get_db()
            row = db.execute(
                "SELECT purpose, title, description, amount_nch, status FROM invoices WHERE public_token = ?",
                (token,),
            ).fetchone()
            if row:
                purpose = (row["purpose"] if "purpose" in row.keys() else "invoice") or "invoice"
                purpose = str(purpose).strip().lower()
                if purpose not in ("invoice", "coffee", "fund", "other", "tips"):
                    purpose = "invoice"
                t = (row["title"] or "").strip()
                if t:
                    title_override = t[:80]
                amt = row["amount_nch"]
                label = PURPOSE_CHOICES.get(purpose, PURPOSE_CHOICES["invoice"])["label"]
                if amt is not None:
                    desc_override = f"{label} · {amt} NCH — PrivateNess Network"
        except Exception as exc:
            print(f"[INVOICE] public og lookup: {exc}")

        if HAS_FLASK and render_template:
            try:
                from app import build_og_meta
                meta = build_og_meta(
                    purpose,
                    title=title_override,
                    description=desc_override,
                    path=f"/invoice/i/{token}",
                )
            except Exception:
                meta = {}
            return render_template("invoice.html", **meta)
        return _page()

    @app.route("/api/invoice/ping", methods=["GET"])
    def api_invoice_ping():
        return jsonify({"success": True, "service": "invoice", "ok": True})

    @app.route("/api/invoice/meta", methods=["GET"])
    def api_invoice_meta_static():
        return jsonify({
            "success": True,
            "ttl_choices_hours": list(INVOICE_TTL_CHOICES_HOURS),
            "default_ttl_hours": INVOICE_DEFAULT_TTL_HOURS,
            "min_amount_nch": INVOICE_MIN_AMOUNT_NCH,
            "max_amount_nch": INVOICE_MAX_AMOUNT_NCH,
            "note": (
                "Matched by destination address, NCH amount, and transaction hash."
            ),
            "purposes": list(PURPOSE_CHOICES.values()),
        })

    @app.route("/api/invoice/create", methods=["POST"])
    def api_invoice_create():
        try:
            return _api_invoice_create_impl()
        except Exception as exc:
            print(f"[INVOICE] create error: {exc}")
            return jsonify({"success": False, "error": "Could not create payment link. Try again."}), 500

    def _api_invoice_create_impl():
        if not _rate_ok(_rate_key("inv_create"), limit=8, window=60):
            return jsonify({"success": False, "error": "Too many invoices — slow down."}), 429
        _rate_global = deps.get("_rate_global")
        if _rate_global and not _rate_global("inv_create", limit=200, window=60):
            return jsonify({"success": False, "error": "Global request rate limit reached. Please retry shortly."}), 429
        if HAS_FLASK:
            from flask import request as fr
            if fr.content_length and fr.content_length > 64 * 1024:
                return jsonify({"success": False, "error": "Request too large"}), 413

        # Ensure schema (purpose column) exists even if process started before migration
        try:
            _init_invoice_schema()
        except Exception as exc:
            print(f"[INVOICE] schema ensure: {exc}")

        body = {}
        form = {}
        if HAS_FLASK:
            from flask import request as fr
            body = fr.get_json(silent=True) or {}
            form = fr.form or {}
            # Also accept raw JSON body edge-cases
            if not body and fr.data:
                try:
                    import json as _json
                    body = _json.loads(fr.data.decode("utf-8") or "{}")
                except Exception:
                    body = {}
        else:
            form = getattr(request, "form", {}) or {}

        def pick(key, default=""):
            if key in body and body[key] is not None:
                return body[key]
            return form.get(key, default)

        title = (str(pick("title", "")) or "").strip()
        description = (str(pick("description", "")) or "").strip()
        pay_to = (str(pick("pay_to_address", "")) or "").strip()
        purpose = (str(pick("purpose", DEFAULT_PURPOSE)) or DEFAULT_PURPOSE).strip().lower()
        if purpose not in PURPOSE_CHOICES:
            purpose = DEFAULT_PURPOSE
        raw_amount = pick("amount_nch", 0)
        if isinstance(raw_amount, bool):
            amount = 0
        elif isinstance(raw_amount, int):
            amount = raw_amount
        elif isinstance(raw_amount, str) and re.fullmatch(r"[0-9]+", raw_amount.strip()):
            amount = int(raw_amount.strip())
        else:
            amount = 0
        ttl_hours = _parse_ttl_hours(pick("ttl_hours", INVOICE_DEFAULT_TTL_HOURS))

        if not title or len(title) > INVOICE_MAX_TITLE:
            return jsonify({
                "success": False,
                "error": f"Title required (max {INVOICE_MAX_TITLE} characters).",
            }), 400
        if len(description) > INVOICE_MAX_DESCRIPTION:
            return jsonify({
                "success": False,
                "error": f"Description max {INVOICE_MAX_DESCRIPTION} characters.",
            }), 400
        if amount < INVOICE_MIN_AMOUNT_NCH or amount > INVOICE_MAX_AMOUNT_NCH:
            return jsonify({
                "success": False,
                "error": f"Amount must be between {INVOICE_MIN_AMOUNT_NCH} and {INVOICE_MAX_AMOUNT_NCH} NCH.",
            }), 400
        if not _valid_ness_address(pay_to):
            return jsonify({
                "success": False,
                "error": "Invalid NESS address (Skycoin/Fiber base58, 20–50 characters).",
            }), 400

        device = _device_id_only()
        if not device or device == "anon" or len(device) < 16:
            return jsonify({
                "success": False,
                "error": "Device identity missing. Enable localStorage and reload.",
            }), 400
        creator_key = _owner_key("inv")
        owner_keys = _invoice_owner_keys()
        db = get_db()
        try:
            chain_genesis_hash = resolve_chain_genesis_hash(db)
        except PaymentIntentError as exc:
            payload, status = payment_intent_failure_response("invoice_checkout", exc)
            return jsonify(payload), status
        try:
            active_n = len(_fetch_mine_rows(db, statuses=("unpaid",)))
        except Exception:
            active_n = 0
        if active_n >= INVOICE_MAX_ACTIVE_PER_DEVICE:
            return jsonify({
                "success": False,
                "error": f"At most {INVOICE_MAX_ACTIVE_PER_DEVICE} unpaid payment links per device.",
            }), 400

        # One unpaid link per purpose (invoice / coffee / fund / other)
        same_n = 0
        try:
            for r in _fetch_mine_rows(db, statuses=("unpaid",)):
                p = (r["purpose"] if "purpose" in r.keys() else "invoice") or "invoice"
                if p == purpose:
                    same_n += 1
        except Exception as exc:
            print(f"[INVOICE] purpose count: {exc}")
        if same_n >= INVOICE_MAX_UNPAID_PER_PURPOSE:
            label = PURPOSE_CHOICES.get(purpose, {}).get("label", purpose)
            existing_item = None
            try:
                for r in _fetch_mine_rows(db, statuses=("unpaid",)):
                    p = (r["purpose"] if "purpose" in r.keys() else "invoice") or "invoice"
                    if p == purpose:
                        existing_item = _row_to_mine_item(r)
                        break
            except Exception as exc:
                print(f"[INVOICE] existing lookup: {exc}")
            return jsonify({
                "success": False,
                "error": (
                    f"You already have the maximum unpaid « {label} » links. "
                    "Open one from My links, or pick another purpose."
                ),
                "existing": existing_item,
            }), 409

        now = datetime.now(timezone.utc)
        expires = now + timedelta(hours=ttl_hours)
        public_token = _new_token()
        manage_token = _new_token()

        db.execute(
            """INSERT INTO invoices
               (public_token, manage_token, title, description, amount_nch,
                pay_to_address, status, created_at, expires_at, creator_key, purpose, chain_genesis_hash)
               VALUES (?, ?, ?, ?, ?, ?, 'unpaid', ?, ?, ?, ?, ?)""",
            (
                public_token,
                manage_token,
                title,
                description,
                amount,
                pay_to,
                now.isoformat(),
                expires.isoformat(),
                creator_key,
                purpose,
                chain_genesis_hash,
            ),
        )
        db.commit()

        return jsonify({
            "success": True,
            "token": public_token,
            "manage_token": manage_token,
            "amount_nch": amount,
            "pay_to_address": pay_to,
            "purpose": purpose,
            "purpose_label": PURPOSE_CHOICES[purpose]["label"],
            "expires_at": expires.isoformat(),
            "public_path": f"/invoice/i/{public_token}",
        })

    def _row_public(row):
        return {
            "token": row["public_token"],
            "title": row["title"],
            "description": row["description"],
            "purpose": (row["purpose"] if "purpose" in row.keys() else "invoice") or "invoice",
            "purpose_label": PURPOSE_CHOICES.get(
                (row["purpose"] if "purpose" in row.keys() else "invoice") or "invoice",
                PURPOSE_CHOICES["invoice"],
            )["label"],
            "amount_nch": row["amount_nch"],
            "pay_to_address": row["pay_to_address"],
            "status": row["status"],
            "created_at": row["created_at"],
            "expires_at": row["expires_at"],
            "paid_at": row["paid_at"],
            "tx_hash": row["tx_hash"],
            "amount_received": row["amount_received"],
        }

    @app.route("/api/invoice/mine", methods=["GET"])
    def api_invoice_mine():
        """List this device's recent invoices (no manage tokens). Source of truth for My links."""
        if not _rate_ok(_rate_key("inv_mine"), limit=30, window=60):
            return jsonify({"success": False, "error": "Too many requests"}), 429
        if _device_id_only() == "anon":
            return jsonify({"success": True, "items": []})
        db = get_db()
        try:
            rows = _fetch_mine_rows(db)
        except Exception as exc:
            print(f"[INVOICE] mine error: {exc}")
            return jsonify({"success": True, "items": [], "warning": str(exc)})
        items = [_row_to_mine_item(row) for row in rows]
        return jsonify({"success": True, "items": items})

    @app.route("/api/invoice/<token>", methods=["GET"])
    def api_invoice_get(token):
        token = (token or "").strip()
        if not token or len(token) < 16:
            return jsonify({"success": False, "error": "Invalid token"}), 404
        db = get_db()
        row = db.execute(
            "SELECT * FROM invoices WHERE public_token = ?", (token,)
        ).fetchone()
        if not row:
            return jsonify({"success": False, "error": "Invoice not found"}), 404

        # Lazy expire
        if row["status"] == "unpaid":
            exp = datetime.fromisoformat(row["expires_at"])
            if exp.tzinfo is None:
                exp = exp.replace(tzinfo=timezone.utc)
            if exp <= datetime.now(timezone.utc):
                db.execute(
                    "UPDATE invoices SET status = 'expired' WHERE id = ?",
                    (row["id"],),
                )
                db.commit()
                row = db.execute(
                    "SELECT * FROM invoices WHERE id = ?", (row["id"],)
                ).fetchone()

        return jsonify({"success": True, "invoice": _row_public(row)})

    @app.route("/api/invoice/<token>/verify", methods=["POST"])
    def api_invoice_verify(token):
        if not callable(record_address_credit):
            return jsonify({"success": False, "error": "Payment address credit ledger unavailable. Keep the same TXID; do not pay again."}), 503
        _rate_global = deps.get("_rate_global")
        if _rate_global and not _rate_global("inv_verify", limit=120, window=60):
            return jsonify({"success": False, "error": "Global request rate limit reached. Please retry shortly."}), 429
        if not _rate_ok(_rate_key("inv_verify"), limit=12, window=60):
            return jsonify({"success": False, "error": "Too many verification attempts"}), 429

        token = (token or "").strip()
        if HAS_FLASK:
            from flask import request as fr
            body = fr.get_json(silent=True) or {}
            tx_hash = (body.get("tx_hash") or fr.form.get("tx_hash") or "").strip()
        else:
            tx_hash = (request.form.get("tx_hash") or "").strip()

        if not _is_plausible_txid(tx_hash):
            return jsonify({"success": False, "error": "Invalid transaction hash"}), 400

        db = get_db()
        row = db.execute(
            "SELECT * FROM invoices WHERE public_token = ?", (token,)
        ).fetchone()
        if not row:
            return jsonify({"success": False, "error": "Invoice not found"}), 404

        if row["status"] == "paid":
            settled_tx = _normalize_txid(row["tx_hash"] or "")
            submitted_tx = _normalize_txid(tx_hash)
            if not settled_tx or settled_tx != submitted_tx:
                return jsonify({
                    "success": False,
                    "error": "invoice_paid_by_different_transaction",
                    "message": "This invoice was already settled by another transaction. The submitted TXID was not accepted.",
                }), 409
            if not _invoice_paid_receipt_consistent(db, row, submitted_tx):
                return jsonify({
                    "success": False,
                    "error": "invoice_settlement_integrity_mismatch",
                    "message": "This invoice is marked paid, but its permanent address receipt and replay ledger do not agree. Do not pay again; contact the merchant with the same transaction hash.",
                    "recovery_required": True,
                    "txid": submitted_tx,
                }), 503
            return jsonify({
                "success": True,
                "already_paid": True,
                "same_transaction": True,
                "receipt_verified": True,
                "replay_ledger_verified": True,
                "invoice": _row_public(row),
            })

        if row["status"] != "unpaid":
            return jsonify({
                "success": False,
                "error": f"Invoice is {row['status']}",
            }), 410

        exp = datetime.fromisoformat(row["expires_at"])
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        if exp <= datetime.now(timezone.utc):
            db.execute(
                "UPDATE invoices SET status = 'expired' WHERE id = ?", (row["id"],)
            )
            db.commit()
            return jsonify({"success": False, "error": "Invoice expired"}), 410

        # Anti-replay cross-product (mail + burn + invoice)
        tx_used = deps["_tx_already_used"]
        if tx_used(db, _normalize_txid(tx_hash), product="invoice", intent_id="invoice:" + str(row["id"])):
            return jsonify({
                "success": False,
                "error": "This transaction was already used.",
            }), 409

        try:
            chain = verify_nch(
                tx_hash,
                min_hours=int(row["amount_nch"]),
                expected_address=row["pay_to_address"],
                not_before=row["created_at"],
                expected_chain_genesis_hash=row["chain_genesis_hash"],
            )
        except ExplorerUnavailable as exc:
            return jsonify(explorer_payload(exc)), 503
        except PaymentVerificationError as exc:
            return jsonify(public_payment_verification_error(exc)), getattr(exc, "http_status", 400) or 400
        except Exception as exc:
            print(f"[INVOICE] verify error: {exc}")
            return jsonify({"success": False, "error": "Verification failed"}), 500

        txid = chain["txid"]
        received = int(chain["hours_received"])
        paid_at = datetime.now(timezone.utc).isoformat()

        try:
            db.execute("BEGIN IMMEDIATE")
            current_invoice = db.execute("SELECT * FROM invoices WHERE id=?", (row["id"],)).fetchone()
            immutable_invoice_fields = (
                "id", "public_token", "creator_key", "purpose", "amount_nch",
                "pay_to_address", "created_at", "expires_at", "chain_genesis_hash",
            )
            if (not current_invoice or current_invoice["status"] != "unpaid"
                    or current_invoice["tx_hash"]
                    or any(str(current_invoice[key] or "") != str(row[key] or "")
                           for key in immutable_invoice_fields)):
                raise PermissionError("Invoice state or payment destination changed during verification")
            # The merchant destination is snapshotted on the invoice. A config
            # toggle or merchant edit after chain proof must never redirect it.
            claim = deps["_claim_tx"]
            if not claim(
                db, _normalize_txid(tx_hash), "invoice", amount_nch=received,
                intent_id="invoice:" + str(row["id"]),
                block_seq=chain.get("block_seq"), block_hash=chain.get("block_hash"),
                confirmations=chain.get("confirmations"),
            ):
                raise FileExistsError("Transaction already used")
            if record_address_credit:
                invoice_receipt = {
                    "intent_id": "invoice:" + str(row["id"]), "product": "invoice",
                    "plan": str(current_invoice["purpose"] or "invoice"),
                    "amount_nch": int(current_invoice["amount_nch"]),
                    "pay_address": str(current_invoice["pay_to_address"]),
                    "address_source": "merchant",
                    "created_at": str(current_invoice["created_at"]),
                }
                record_address_credit(
                    db, intent=invoice_receipt, tx_hash=_normalize_txid(tx_hash),
                    chain=chain, product="invoice", plan=invoice_receipt["plan"],
                    fulfillment_reference=str(current_invoice["id"]), address_source="merchant",
                )
            updated = db.execute(
                """UPDATE invoices
                   SET status = 'paid', tx_hash = ?, amount_received = ?, paid_at = ?
                   WHERE id = ? AND status = 'unpaid'""",
                (txid, received, paid_at, row["id"]),
            )
            if updated.rowcount != 1:
                db.rollback()
                return jsonify({"success": False, "error": "Invoice state changed during payment verification."}), 409
            device_id = device_id_from_owner_key(row["creator_key"], "inv")
            enqueue = deps.get("_enqueue_notification")
            if enqueue:
                enqueue(db, device_id, "pay", "payment_received",
                        dedupe_key=f"pay:invoice-paid:{row['id']}:{txid}")
            db.commit()
        except (sqlite3.IntegrityError, FileExistsError):
            db.rollback()
            return jsonify({
                "success": False,
                "error": "This transaction was already used (anti-replay).",
            }), 409
        except PermissionError:
            db.rollback()
            return jsonify({"success": False, "error": "Invoice state changed during payment verification"}), 409
        except Exception as exc:
            db.rollback()
            print(f"[INVOICE] entitlement commit failed: {exc}")
            return jsonify({"success": False, "error": "Invoice payment could not be committed"}), 500

        row = db.execute(
            "SELECT * FROM invoices WHERE id = ?", (row["id"],)
        ).fetchone()
        return jsonify({"success": True, "invoice": _row_public(row)})

    @app.route("/api/invoice/manage/<manage_token>/rotate", methods=["POST"])
    def api_invoice_rotate_manage(manage_token):
        """Rotate manage token (session hardening). Old token becomes invalid."""
        manage_token = (manage_token or "").strip()
        if not manage_token or len(manage_token) < 16:
            return jsonify({"success": False, "error": "Invalid manage token"}), 404
        db = get_db()
        row = db.execute(
            "SELECT * FROM invoices WHERE manage_token = ?", (manage_token,)
        ).fetchone()
        if not row:
            return jsonify({"success": False, "error": "Not found"}), 404
        new_mt = _new_token()
        db.execute(
            "UPDATE invoices SET manage_token = ? WHERE id = ?",
            (new_mt, row["id"]),
        )
        db.commit()
        return jsonify({
            "success": True,
            "manage_token": new_mt,
            "token": row["public_token"],
        })

    @app.route("/api/invoice/manage/<manage_token>/cancel", methods=["POST"])
    def api_invoice_cancel(manage_token):
        manage_token = (manage_token or "").strip()
        if not manage_token or len(manage_token) < 16:
            return jsonify({"success": False, "error": "Invalid manage token"}), 404
        db = get_db()
        row = db.execute(
            "SELECT * FROM invoices WHERE manage_token = ?", (manage_token,)
        ).fetchone()
        if not row:
            return jsonify({"success": False, "error": "Not found"}), 404
        if row["status"] != "unpaid":
            return jsonify({"success": False, "error": f"Cannot cancel — status is {row['status']}"}), 400
        db.execute(
            "UPDATE invoices SET status = 'cancelled' WHERE id = ?", (row["id"],)
        )
        db.commit()
        return jsonify({"success": True, "status": "cancelled"})
