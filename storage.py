"""
NESS Storage — private personal vault (not a share product; Burn is for sharing).

- Ownership: X-Device-Id (creator_key). List/get/delete fail-closed without it.
- Bytes on server are opaque (client encrypts via NessVault before upload).
- Backends: local disk (default) or IPFS HTTP API (STORAGE_BACKEND=ipfs).
"""

from __future__ import annotations

from payment_verification_errors import public_payment_verification_error

import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from config import (
    DB_PATH,
    STORAGE_BACKEND,
    STORAGE_DIR,
    STORAGE_IPFS_API,
    STORAGE_IPFS_GATEWAY,
    STORAGE_IPFS_TIMEOUT,
    STORAGE_TIERS,
)
from payment_security import payment_intent_is_live, payment_intent_can_be_verified
from payment_intents import (
    payment_intent_history_failure, load_payment_intent_for_verification, record_payment_fulfillment,
    load_payment_fulfillment, validate_payment_checkout_owner,
)
from notifications import device_id_from_owner_key

_deps = {}
_TOKEN_RE = re.compile(r"^[A-Za-z0-9_\-]{16,64}$")

PBKDF2_ITERATIONS = 100_000
PBKDF2_LEGACY_ITERATIONS = 600_000


def register(app, deps: dict):
    global _deps
    required_security_deps = ("_tx_already_used", "_claim_tx")
    missing = [name for name in required_security_deps if not callable(deps.get(name))]
    if missing:
        raise RuntimeError("NESS Storage payment security dependencies missing: " + ", ".join(missing))
    _deps = deps
    Path(STORAGE_DIR).mkdir(parents=True, exist_ok=True)
    _init_schema()
    _mount_routes(app, deps)


def _init_schema():
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS storage_objects (
            id               INTEGER PRIMARY KEY AUTOINCREMENT,
            public_token     TEXT UNIQUE NOT NULL,
            plan             TEXT NOT NULL,
            created_at       TEXT NOT NULL,
            expires_at       TEXT NOT NULL,
            max_downloads    INTEGER NOT NULL DEFAULT 0,
            download_count   INTEGER NOT NULL DEFAULT 0,
            password_hash    TEXT,
            transaction_hash TEXT UNIQUE,
            amount_nch       REAL,
            status           TEXT NOT NULL DEFAULT 'active',
            total_bytes      INTEGER NOT NULL DEFAULT 0,
            files_json       TEXT NOT NULL DEFAULT '[]',
            creator_key      TEXT NOT NULL,
            label            TEXT,
            backend          TEXT NOT NULL DEFAULT 'local'
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_storage_creator ON storage_objects(creator_key)"
    )
    cols = {r[1] for r in conn.execute("PRAGMA table_info(storage_objects)").fetchall()}
    if "backend" not in cols:
        conn.execute(
            "ALTER TABLE storage_objects ADD COLUMN backend TEXT NOT NULL DEFAULT 'local'"
        )
    conn.commit()
    conn.close()


def _storage_object_live(row, *, now=None) -> bool:
    """A storage object is readable only while its persisted lease is active."""
    try:
        if str(row["status"] or "").lower() != "active":
            return False
        expires = datetime.fromisoformat(str(row["expires_at"]).replace("Z", "+00:00"))
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        return expires > current
    except (KeyError, IndexError, TypeError, ValueError, OverflowError):
        return False


def _public_tiers():
    return {
        k: {
            "id": v["id"],
            "label": v["label"],
            "ttl_minutes": v["ttl_minutes"],
            "max_objects": v["max_objects"],
            "max_size_mb": v["max_size_mb"],
            "max_downloads": v["max_downloads"],
            "password": False,  # private vault: device vault, not share passphrase
            "is_paid": float(v.get("price_usdt", "0") or 0) > 0,
            "price_nch": None,
            "badge_class": v["badge_class"],
            "tagline": v["tagline"],
        }
        for k, v in STORAGE_TIERS.items()
    }


def _safe_plan(pid):
    pid = (pid or "").strip().lower()
    return pid if pid in STORAGE_TIERS else None


def _sanitize_filename(name: str) -> str:
    name = os.path.basename(name or "file.bin")
    name = re.sub(r"[^\w.\- ()\[\]]+", "_", name).strip("._") or "file.bin"
    return name[:180]


# ── Backends ─────────────────────────────────────────────────────────────

class LocalEncryptedBackend:
    name = "local"

    def put(self, token: str, filename: str, data: bytes) -> dict:
        d = Path(STORAGE_DIR) / token
        d.mkdir(parents=True, exist_ok=True)
        safe = _sanitize_filename(filename)
        dest = d / safe
        n = 1
        while dest.exists():
            stem, ext = os.path.splitext(safe)
            dest = d / f"{stem}_{n}{ext}"
            n += 1
        dest.write_bytes(data)
        return {"filename": dest.name, "ref": dest.name, "backend": self.name}

    def get(self, token: str, ref: str) -> bytes | None:
        path = Path(STORAGE_DIR) / token / _sanitize_filename(ref)
        if not path.is_file():
            return None
        return path.read_bytes()

    def delete_all(self, token: str):
        d = Path(STORAGE_DIR) / token
        if d.is_symlink():
            raise RuntimeError("Refusing to delete a symlinked storage object path")
        if d.exists():
            shutil.rmtree(d)
        if d.exists():
            raise RuntimeError("Local storage object directory remains after deletion")
        return True


class IpfsBackend:
    """HTTP client for Kubo-style /api/v0/add and gateway fetch. Optional."""

    name = "ipfs"

    def __init__(self):
        if not STORAGE_IPFS_API:
            raise RuntimeError("STORAGE_IPFS_API is not configured")

    def put(self, token: str, filename: str, data: bytes) -> dict:
        # multipart add
        boundary = "----NESS" + secrets.token_hex(8)
        safe = _sanitize_filename(filename)
        body = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{safe}"\r\n'
            f"Content-Type: application/octet-stream\r\n\r\n"
        ).encode("utf-8") + data + f"\r\n--{boundary}--\r\n".encode("utf-8")
        req = urllib.request.Request(
            f"{STORAGE_IPFS_API}/api/v0/add?pin=true&cid-version=1",
            data=body,
            method="POST",
            headers={
                "Content-Type": f"multipart/form-data; boundary={boundary}",
                "User-Agent": "NESS-Suite/1.0",
            },
        )
        with urllib.request.urlopen(req, timeout=STORAGE_IPFS_TIMEOUT) as resp:
            out = json.loads(resp.read().decode("utf-8"))
        cid = out.get("Hash") or out.get("Cid") or out.get("cid")
        if not cid:
            raise RuntimeError("IPFS add returned no CID")
        return {"filename": safe, "ref": cid, "backend": self.name, "cid": cid}

    def get(self, token: str, ref: str) -> bytes | None:
        # prefer gateway; fall back to API cat
        urls = []
        if STORAGE_IPFS_GATEWAY:
            urls.append(f"{STORAGE_IPFS_GATEWAY}/ipfs/{ref}")
        urls.append(f"{STORAGE_IPFS_API}/api/v0/cat?arg={ref}")
        last = None
        for url in urls:
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "NESS-Suite/1.0"})
                if "api/v0/cat" in url:
                    req = urllib.request.Request(
                        url, data=b"", method="POST",
                        headers={"User-Agent": "NESS-Suite/1.0"},
                    )
                with urllib.request.urlopen(req, timeout=STORAGE_IPFS_TIMEOUT) as resp:
                    return resp.read()
            except Exception as exc:
                last = exc
                continue
        if last:
            print(f"[STORAGE] ipfs get failed: {last}")
        return None

    def delete_all(self, token: str):
        # CID-level pin ownership/refcounts are not durable yet. Never claim
        # deletion or unpin shared content without proving exclusive ownership.
        # Callers must keep the object pending and explain operator GC.
        return False



def _active_bytes(db, creator_key):
    row = db.execute(
        "SELECT COALESCE(SUM(total_bytes), 0) AS s FROM storage_objects "
        "WHERE creator_key = ? AND status = 'active' AND expires_at > ?",
        (creator_key, datetime.now(timezone.utc).isoformat()),
    ).fetchone()
    return int(row[0] if row else 0)


_disk_cache = {"at": 0.0, "mb": 0.0}
_disk_lock = __import__("threading").Lock()

def _disk_usage_mb() -> float:
    try:
        total = 0
        root = Path(STORAGE_DIR)
        if not root.is_dir():
            return 0.0
        for dirpath, _, files in os.walk(root):
            for f in files:
                try:
                    total += os.path.getsize(os.path.join(dirpath, f))
                except Exception:
                    pass
        return total / (1024 * 1024)
    except Exception:
        return 0.0


STORAGE_HARD_DISK_CAP_MB = int(os.environ.get("STORAGE_HARD_DISK_CAP_MB", "10000") or "10000")
FREE_TIER_DEVICE_BYTES = int(os.environ.get("STORAGE_FREE_DEVICE_MB", "150") or "150") * 1024 * 1024
FREE_TIER_DEVICE_OBJECTS = int(os.environ.get("STORAGE_FREE_DEVICE_OBJECTS", "3") or "3")

def get_backend():
    mode = (STORAGE_BACKEND or "local").lower()
    if mode == "ipfs":
        try:
            return IpfsBackend()
        except Exception as exc:
            print(f"[STORAGE] IPFS backend unavailable ({exc}); refusing silent local fallback")
            raise
    return LocalEncryptedBackend()


def _backend_for_object(backend_name: str):
    """Resolve the backend recorded on an object, never from mutable global config."""
    mode = str(backend_name or "local").strip().lower()
    if mode == "local":
        return LocalEncryptedBackend()
    if mode == "ipfs":
        return IpfsBackend()
    raise RuntimeError("Storage object uses an unsupported backend")


STORAGE_ORPHAN_GRACE_SECONDS = 24 * 60 * 60
_STORAGE_TOKEN_DIR_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")


def _cleanup_orphan_local_storage_dirs(conn, *, now_epoch: float | None = None,
                                       grace_seconds: int = STORAGE_ORPHAN_GRACE_SECONDS) -> dict:
    """Scavenge stale local upload directories left by interrupted operations.

    The global backend may have changed since an object was created. Active
    database tokens are preserved; stale paths with no active owner are pruned.
    IPFS CIDs are never unpinned here because they may be shared by other objects.
    """
    # Local orphan directories can survive a backend configuration switch.
    # Keep every token still present in the DB; only prune unregistered local paths.
    root = Path(STORAGE_DIR)
    if root.is_symlink() or not root.is_dir():
        return {"removed": 0, "skipped": 0, "backend": "local"}
    now_value = time.time() if now_epoch is None else float(now_epoch)
    grace = max(3600, int(grace_seconds))
    try:
        columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(storage_objects)").fetchall()}
        if "status" in columns:
            known = {str(row[0]) for row in conn.execute(
                "SELECT public_token FROM storage_objects WHERE status='active'"
            ).fetchall()}
        else:
            known = {str(row[0]) for row in conn.execute("SELECT public_token FROM storage_objects").fetchall()}
    except sqlite3.Error:
        return {"removed": 0, "skipped": 1, "backend": "local"}
    removed = skipped = 0
    try:
        for child in root.iterdir():
            if not _STORAGE_TOKEN_DIR_RE.fullmatch(child.name):
                continue
            if child.name in known or child.is_symlink() or not child.is_dir():
                continue
            try:
                if now_value - child.stat(follow_symlinks=False).st_mtime < grace:
                    skipped += 1
                    continue
                shutil.rmtree(child)
                removed += 1
            except OSError:
                skipped += 1
    except OSError:
        skipped += 1
    return {"removed": removed, "skipped": skipped, "backend": "local"}


def cleanup_expired_storage():
    try:
        try:
            # Log at most once per 15 minutes (cleanup runs often)
            _du = _disk_usage_mb()
            _now = time.time()
            _last = getattr(cleanup_expired_storage, "_last_log_at", 0.0)
            if _now - _last >= 900:
                print(f"[STORAGE] disk usage {_du:.1f} MB / {STORAGE_HARD_DISK_CAP_MB} MB")
                cleanup_expired_storage._last_log_at = _now
        except Exception:
            pass
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        now = datetime.now(timezone.utc).isoformat()
        rows = conn.execute(
            "SELECT public_token, backend FROM storage_objects "
            "WHERE status='active' AND expires_at < ?",
            (now,),
        ).fetchall()
        for r in rows:
            object_backend = str(r["backend"] or "local").strip().lower()
            if object_backend == "local":
                try:
                    LocalEncryptedBackend().delete_all(r["public_token"])
                except Exception as exc:
                    # Keep status and DB row intact. The next cleanup cycle can
                    # retry; do not claim expiry while bytes remain locally.
                    print(f"[STORAGE] local expiry cleanup deferred for object {str(r['public_token'])[:8]}: {type(exc).__name__}")
                    continue
            elif object_backend == "ipfs":
                # Access expires now, but remote pins remain until a safe CID
                # ownership/refcount service exists and an operator runs GC.
                print(f"[STORAGE] IPFS object {str(r['public_token'])[:8]} expired; pin cleanup remains operator-managed")
            else:
                print(f"[STORAGE] unsupported stored backend for object {str(r['public_token'])[:8]}; expiry cleanup deferred")
                continue
            conn.execute(
                "UPDATE storage_objects SET status='expired' WHERE public_token=? AND status='active'",
                (r["public_token"],),
            )
        conn.commit()
        orphan_stats = _cleanup_orphan_local_storage_dirs(conn)
        if orphan_stats["removed"]:
            print(f"[STORAGE] removed {orphan_stats['removed']} stale unregistered local object director(y/ies)")
        conn.close()
    except Exception as exc:
        print(f"[STORAGE] cleanup error: {exc}")


def _device_key(deps) -> str | None:
    fn = deps.get("_client_device_id")
    if not callable(fn):
        return None
    try:
        d = fn() or ""
    except Exception:
        return None
    if not d or d == "anon" or len(d) < 16:
        return None
    return f"stg:{d}"


def _mount_routes(app, deps):
    get_db = deps["get_db"]
    jsonify = deps["jsonify"]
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

    @app.route("/storage")
    def storage_shell():
        if HAS_FLASK and render_template:
            try:
                from app import build_og_meta
                meta = build_og_meta("storage", path="/storage")
            except Exception:
                meta = {}
            return render_template(
                "storage.html",
                pay_address="",
                tiers=_public_tiers(),
                storage_backend=(STORAGE_BACKEND or "local"),
                **meta,
            )
        return ("Storage UI requires Flask templates", 500)

    # No anonymous public object page — private vault only
    @app.route("/storage/o/<token>")
    def storage_legacy_public(token):
        return jsonify({
            "success": False,
            "error": "NESS Storage is a private vault. Use the Storage app while signed in on your device. For shareable encrypted drops, use NESS Burn.",
        }), 404

    @app.route("/api/storage/health", methods=["GET"])
    def api_storage_health():
        return jsonify({
            "success": True,
            "product": "storage",
            "backend": STORAGE_BACKEND or "local",
            "private": True,
        })

    def _read_blobs(tier, fr):
        uploaded = fr.files.getlist("files") or []
        if not uploaded:
            return None, (jsonify({"success": False, "error": "No file provided"}), 400)
        max_n = int(tier.get("max_objects") or 0)  # 0 = unlimited
        max_bytes = int(tier["max_size_mb"]) * 1024 * 1024
        if fr.content_length and fr.content_length > max_bytes + 512 * 1024:
            return None, (jsonify({
                "success": False,
                "error": f"Request too large (max {tier['max_size_mb']} MB).",
            }), 413)
        total = 0
        blobs = []
        for f in uploaded:
            data = f.read()
            total += len(data)
            if total > max_bytes:
                return None, (jsonify({
                    "success": False,
                    "error": f"Total size exceeds {tier['max_size_mb']} MB.",
                }), 400)
            fname = _sanitize_filename(getattr(f, "filename", None) or "object.bin")
            mime = getattr(f, "mimetype", None) or "application/octet-stream"
            blobs.append((fname, data, mime))
        return blobs, None

    def _active_count(db, creator_key):
        row = db.execute(
            "SELECT COUNT(*) AS c FROM storage_objects "
            "WHERE creator_key = ? AND status = 'active' AND expires_at > ?",
            (creator_key, datetime.now(timezone.utc).isoformat()),
        ).fetchone()
        return int(row[0] if row else 0)

    def _store(db, creator_key, plan_id, tier, blobs, tx_hash, amount, label, payment_intent_id=None):
        backend = get_backend()
        token = secrets.token_urlsafe(18)
        now = datetime.now(timezone.utc)
        expires = now + timedelta(minutes=int(tier["ttl_minutes"]))
        meta = []
        total = 0
        try:
            for fname, data, mime in blobs:
                put = backend.put(token, fname, data)
                meta.append({
                    "filename": put.get("filename") or fname,
                    "ref": put.get("ref") or put.get("filename"),
                    "size": len(data),
                    "content_type": mime,
                    "cid": put.get("cid"),
                })
                total += len(data)
            import json as _json
            db.execute(
                """INSERT INTO storage_objects
                   (public_token, plan, expires_at, transaction_hash, amount_nch,
                    status, total_bytes, files_json, creator_key, label, backend)
                   VALUES (?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?)""",
                (
                    token,
                    plan_id,
                    expires.isoformat(),
                    tx_hash,
                    amount,
                    total,
                    _json.dumps(meta),
                    creator_key,
                    label or None,
                    getattr(backend, "name", "local"),
                ),
            )
            # Device keys are stored as stg:<device-id>; enqueue the alert in
            # the same transaction as the durable object record. Payload text
            # is generic and never includes filenames, labels, or object tokens.
            enqueue = _deps.get("_enqueue_notification")
            if enqueue:
                device_id = device_id_from_owner_key(creator_key, "stg")
                enqueue(db, device_id, "storage", "object_created",
                        dedupe_key=f"storage:object-created:{token}")
            result = {
                "success": True,
                "token": token,
                "plan": plan_id,
                "expires_at": expires.isoformat(),
                "files": meta,
                "badge_class": tier.get("badge_class") or "",
                "backend": getattr(backend, "name", "local"),
                "private": True,
            }
            if payment_intent_id and tx_hash:
                record_payment_fulfillment(
                    db, intent_id=payment_intent_id, product="storage",
                    owner_key=(f"storage:{creator_key[4:]}" if creator_key.startswith("stg:") else creator_key),
                    fulfillment_kind="purchase",
                    resource_id=token, tx_hash=tx_hash, result=result,
                )
            db.commit()
            return result
        except Exception:
            try:
                backend.delete_all(token)
            except Exception:
                pass
            raise


    @app.route("/api/storage/create", methods=["POST"])
    def api_storage_create():
        if rate_global and not rate_global("stg_create", limit=60, window=60):
            return jsonify({"success": False, "error": "Global request rate limit reached. Please retry shortly."}), 429
        if not rate_ok(rate_key("stg_create"), limit=6, window=60):
            return jsonify({"success": False, "error": "Too many uploads. Slow down."}), 429
        creator = _device_key(deps)
        if not creator:
            return jsonify({
                "success": False,
                "error": "Device identity required for private storage.",
            }), 400
        if not HAS_FLASK:
            return jsonify({"success": False, "error": "Flask required"}), 503
        from flask import request as fr
        plan_id = _safe_plan(fr.form.get("plan") or "spark") or "spark"
        tier = STORAGE_TIERS[plan_id]
        if float(tier.get("price_usdt", "0") or 0) > 0:
            return jsonify({
                "success": False,
                "error": "This plan requires NCH payment.",
            }), 402
        db = get_db()
        if _disk_usage_mb() >= STORAGE_HARD_DISK_CAP_MB:
            return jsonify({"success": False, "error": "Storage is at capacity. Try again later."}), 503
        if plan_id == "spark":
            if _active_count(db, creator) >= FREE_TIER_DEVICE_OBJECTS:
                return jsonify({"success": False, "error": "Free tier allows 3 active objects. Upgrade or delete."}), 400
            if _active_bytes(db, creator) >= FREE_TIER_DEVICE_BYTES:
                return jsonify({"success": False, "error": "Free tier storage is full. Upgrade or delete."}), 400
        _mo = int(tier.get("max_objects") or 0)
        if _mo > 0 and _active_count(db, creator) >= _mo:
            return jsonify({
                "success": False,
                "error": f"Plan allows at most {_mo} active object(s).",
            }), 400
        blobs, err = _read_blobs(tier, fr)
        if err:
            return err
        label = (fr.form.get("label") or "").strip()[:120]
        try:
            return jsonify(_store(db, creator, plan_id, tier, blobs, None, None, label))
        except Exception as exc:
            print(f"[STORAGE] create: {exc}")
            return jsonify({"success": False, "error": "Could not store object"}), 500

    @app.route("/api/storage/pay", methods=["POST"])
    def api_storage_pay():
        if not callable(record_address_credit):
            return jsonify({"success": False, "error": "Payment address credit ledger unavailable. Keep the same TXID; do not pay again."}), 503
        if rate_global and not rate_global("stg_pay", limit=30, window=60):
            return jsonify({"success": False, "error": "Global request rate limit reached. Please retry shortly."}), 429
        if not rate_ok(rate_key("stg_pay"), limit=10, window=60):
            return jsonify({"success": False, "error": "Too many attempts"}), 429
        creator = _device_key(deps)
        if not creator:
            return jsonify({
                "success": False,
                "error": "Device identity required for private storage.",
            }), 400
        if not HAS_FLASK:
            return jsonify({"success": False, "error": "Flask required"}), 503
        from flask import request as fr
        plan_id = _safe_plan(fr.form.get("plan"))
        if not plan_id or float(STORAGE_TIERS[plan_id].get("price_usdt", "0") or 0) <= 0:
            return jsonify({"success": False, "error": "Invalid paid plan"}), 400
        tier = STORAGE_TIERS[plan_id]
        tx_hash = normalize_txid(fr.form.get("tx_hash") or "")
        if not is_plausible_txid(tx_hash):
            return jsonify({"success": False, "error": "Invalid transaction hash"}), 400
        intent_id = (fr.form.get("intent_id") or "").strip()
        if not intent_id:
            return jsonify({"success": False, "error": "Missing payment intent"}), 400
        db = get_db()
        checkout_owner = f"storage:{creator[4:]}" if creator.startswith("stg:") else creator
        if validate_payment_checkout_owner(
            db, intent_id=intent_id, product="storage", owner_key=checkout_owner
        ) is False:
            return jsonify({"success": False, "error": "payment_intent_owner_mismatch"}), 403
        intent = load_payment_intent_for_verification(db, intent_id=intent_id, product="storage")
        if not intent:
            historical_failure = payment_intent_history_failure(db, intent_id, "storage")
            if historical_failure:
                body, status = historical_failure
                return jsonify(body), status
            return jsonify({"success": False, "error": "Payment intent not found or already used"}), 404
        if (intent["plan"] or "") != plan_id:
            return jsonify({"success": False, "error": "Plan mismatch"}), 400
        if intent["status"] == "paid":
            if (intent["tx_hash"] or "").lower() != tx_hash.lower():
                return jsonify({"success": False, "error": "Payment intent was settled by a different transaction"}), 409
            replay = load_payment_fulfillment(
                db, intent_id=intent_id, product="storage", owner_key=(f"storage:{creator[4:]}" if creator.startswith("stg:") else creator), tx_hash=tx_hash
            )
            if replay:
                return jsonify(replay)
            return jsonify({
                "success": False, "error": "payment_fulfillment_recovery_required",
                "message": "Payment was verified, but the storage result needs operator recovery. Do not pay again.",
                "recovery_required": True, "txid": tx_hash,
            }), 503
        if intent["status"] not in ("pending", "expired"):
            historical_failure = payment_intent_history_failure(db, intent_id, "storage")
            if historical_failure:
                body, status = historical_failure
                return jsonify(body), status
            return jsonify({"success": False, "error": "Payment intent is not verifiable"}), 409
        if tx_already(db, tx_hash, product="storage", intent_id=intent_id):
            return jsonify({"success": False, "error": "Transaction already used"}), 409
        allowed, late_xpub = intent_policy(db, intent, product="storage") if intent_policy else (payment_intent_can_be_verified(intent), False)
        if not allowed:
            return jsonify({"success": False, "error": "Payment intent expired or is not safely recoverable"}), 410
        required_nch = int(intent["amount_nch"])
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
            payload_fn = deps.get("_explorer_unavailable_payload")
            if payload_fn:
                return jsonify(payload_fn(e)), 503
            return jsonify({"success": False, "error": str(e), "explorer_ok": False}), 503
        except PaymentVerificationError as e:
            return jsonify(public_payment_verification_error(e)), getattr(e, "http_status", 400)

        # All business validation BEFORE claim (never consume NCH on quota/upload failure)
        if _disk_usage_mb() >= STORAGE_HARD_DISK_CAP_MB:
            return jsonify({
                "success": False,
                "error": "Storage is at capacity. Try again later.",
            }), 503
        _mo = int(tier.get("max_objects") or 0)
        if _mo > 0 and _active_count(db, creator) >= _mo:
            return jsonify({
                "success": False,
                "error": f"Plan allows at most {_mo} active object(s).",
            }), 400
        blobs, err = _read_blobs(tier, fr)
        if err:
            return err
        label = (fr.form.get("label") or "").strip()[:120]

        try:
            if not callable(persist_address_credit):
                raise RuntimeError("Durable payment receipt service unavailable")
            persist_address_credit(db, intent=intent, tx_hash=tx_hash, chain=chain,
                                   product="storage", plan=plan_id)
        except Exception as exc:
            db.rollback()
            print(f"[STORAGE] address receipt could not be committed: {type(exc).__name__}")
            return jsonify({"success": False, "error": "Payment was verified but its permanent address receipt could not be saved. Keep the same TXID; do not pay again.", "recovery_required": True, "txid": tx_hash}), 503

        try:
            db.execute("BEGIN IMMEDIATE")
            current_intent = db.execute(
                "SELECT * FROM payment_intents WHERE intent_id=? AND product='storage'", (intent_id,)
            ).fetchone()
            if snapshot_unchanged and not snapshot_unchanged(current_intent, intent):
                raise RuntimeError("Storage payment intent snapshot changed")
            allowed_now, late_now = intent_policy(db, current_intent, product="storage") if intent_policy else (payment_intent_can_be_verified(current_intent), False)
            if not allowed_now or bool(chain.get("late_xpub_recovery")) and not bool(late_now):
                raise PermissionError("Storage payment intent is no longer recoverable")
            if not claim_tx(
                db, tx_hash, "storage", amount_nch=int(chain["hours_received"]), intent_id=intent_id,
                block_seq=chain.get("block_seq"), block_hash=chain.get("block_hash"),
                confirmations=chain.get("confirmations"),
            ):
                raise FileExistsError("Transaction already used")
            if record_address_credit:
                record_address_credit(
                    db, intent=current_intent, tx_hash=tx_hash, chain=chain,
                    product="storage", plan=plan_id,
                )
            changed = db.execute(
                "UPDATE payment_intents SET status='paid', tx_hash=?, verified_at=? WHERE intent_id=? AND status IN ('pending','expired') AND product='storage'",
                (tx_hash, datetime.now(timezone.utc).isoformat(), intent_id),
            )
            if changed.rowcount != 1:
                raise RuntimeError("Storage payment intent changed during activation")
        except FileExistsError:
            db.rollback()
            return jsonify({"success": False, "error": "Transaction already used"}), 409
        except PermissionError:
            db.rollback()
            return jsonify({"success": False, "error": "Payment intent is no longer recoverable"}), 409
        except Exception as exc:
            db.rollback()
            print(f"[STORAGE] payment intent commit guard failed: {type(exc).__name__}")
            return jsonify({"success": False, "error": "Payment receipt or intent could not be committed. Keep the same TXID; do not pay again."}), 503
        try:
            state_change = db.execute(
                "UPDATE used_transactions SET state='consumed' WHERE tx_hash=? AND intent_id=? AND product='storage' AND state IN ('consumed','provisioning')",
                (tx_hash, intent_id),
            )
            if state_change.rowcount != 1:
                raise RuntimeError("Storage TXID claim state changed unexpectedly")
            return jsonify(_store(
                db, creator, plan_id, tier, blobs,
                tx_hash, int(chain["hours_received"]), label, payment_intent_id=intent_id,
            ))
        except FileExistsError:
            db.rollback()
            return jsonify({"success": False, "error": "Transaction already used"}), 409
        except PermissionError:
            db.rollback()
            return jsonify({"success": False, "error": "Payment intent is no longer recoverable"}), 409
        except Exception as exc:
            print(f"[STORAGE] pay: {exc}")
            # Preserve the permanent TXID binding. Only this exact intent may
            # retry provisioning; another product/intent cannot consume the TX.
            try:
                db.execute(
                    "UPDATE used_transactions SET state='provisioning_failed' WHERE tx_hash=? AND intent_id=? AND product='storage'",
                    (tx_hash, intent_id),
                )
                db.execute(
                    "UPDATE payment_intents SET status='pending', tx_hash=NULL, verified_at=NULL WHERE intent_id=? AND product='storage'",
                    (intent_id,),
                )
                db.commit()
            except Exception as rb:
                db.rollback()
                print(f"[STORAGE] provisioning recovery state failed: {rb}")
            return jsonify({
                "success": False,
                "error": "Storage provisioning failed after chain verification. The TXID remains bound to this payment intent; retry this same intent or contact support.",
                "txid": tx_hash,
            }), 500

    @app.route("/api/storage/mine", methods=["GET"])
    def api_storage_mine():
        creator = _device_key(deps)
        if not creator:
            return jsonify({"success": True, "items": []})
        if not rate_ok(rate_key("stg_mine"), limit=30, window=60):
            return jsonify({"success": False, "error": "Too many requests"}), 429
        db = get_db()
        now = datetime.now(timezone.utc).isoformat()
        rows = db.execute(
            "SELECT public_token, plan, created_at, expires_at, total_bytes, "
            "files_json, label, backend, status "
            "FROM storage_objects WHERE creator_key = ? AND status = 'active' "
            "AND expires_at > ? ORDER BY created_at DESC LIMIT 100",
            (creator, now),
        ).fetchall()
        items = []
        for r in rows:
            files = json.loads(r[5] or "[]")
            items.append({
                "token": r[0],
                "plan": r[1],
                "created_at": r[2],
                "expires_at": r[3],
                "total_bytes": r[4],
                "files": files,
                "label": r[6] or "",
                "backend": r[7] or "local",
            })
        return jsonify({"success": True, "items": items})

    @app.route("/api/storage/<token>", methods=["GET"])
    def api_storage_get(token):
        token = (token or "").strip()
        if not _TOKEN_RE.match(token):
            return jsonify({"success": False, "error": "Not found"}), 404
        creator = _device_key(deps)
        if not creator:
            return jsonify({"success": False, "error": "Device identity required"}), 400
        db = get_db()
        row = db.execute(
            "SELECT * FROM storage_objects WHERE public_token = ? AND creator_key = ?",
            (token, creator),
        ).fetchone()
        if not row:
            return jsonify({"success": False, "error": "Not found"}), 404
        if not _storage_object_live(row):
            return jsonify({"success": False, "error": "Expired or deleted"}), 410
        files = json.loads(row["files_json"] or "[]")
        return jsonify({
            "success": True,
            "token": token,
            "plan": row["plan"],
            "label": row["label"] or "",
            "expires_at": row["expires_at"],
            "files": files,
            "total_bytes": row["total_bytes"],
            "backend": row["backend"] if "backend" in row.keys() else "local",
            "private": True,
        })

    @app.route("/api/storage/<token>/file/<int:idx>", methods=["GET"])
    def api_storage_file(token, idx):
        token = (token or "").strip()
        if not _TOKEN_RE.match(token):
            return jsonify({"success": False, "error": "Not found"}), 404
        creator = _device_key(deps)
        if not creator:
            return jsonify({"success": False, "error": "Device identity required"}), 400
        if not rate_ok(rate_key("stg_get"), limit=60, window=60):
            return jsonify({"success": False, "error": "Too many requests"}), 429
        db = get_db()
        row = db.execute(
            "SELECT * FROM storage_objects WHERE public_token = ? AND creator_key = ?",
            (token, creator),
        ).fetchone()
        if not row:
            return jsonify({"success": False, "error": "Not found"}), 404
        if not _storage_object_live(row):
            return jsonify({"success": False, "error": "Expired or deleted"}), 410
        files = json.loads(row["files_json"] or "[]")
        if idx < 0 or idx >= len(files):
            return jsonify({"success": False, "error": "File not found"}), 404
        meta = files[idx]
        ref = meta.get("ref") or meta.get("filename")
        try:
            backend = _backend_for_object(row["backend"])
        except Exception as exc:
            print(f"[STORAGE] object backend unavailable: {type(exc).__name__}")
            return jsonify({
                "success": False,
                "error": "Storage backend temporarily unavailable. Try again shortly.",
            }), 503
        data = backend.get(token, ref)
        if data is None:
            return jsonify({"success": False, "error": "File missing"}), 404
        if HAS_FLASK:
            from flask import Response
            return Response(
                data,
                mimetype="application/octet-stream",
                headers={
                    "Content-Disposition": f'attachment; filename="{meta.get("filename") or "object.bin"}"',
                    "Cache-Control": "no-store",
                    "X-Content-Type-Options": "nosniff",
                },
            )
        return data

    @app.route("/api/storage/<token>/renew", methods=["POST"])
    def api_storage_renew(token):
        """Extend object TTL: remaining + full plan duration after paid intent."""
        if not callable(record_address_credit):
            return jsonify({"success": False, "error": "Payment address credit ledger unavailable. Keep the same TXID; do not pay again."}), 503
        token = (token or "").strip()
        if not _TOKEN_RE.match(token):
            return jsonify({"success": False, "error": "Not found"}), 404
        if not rate_ok(rate_key("stg_renew"), limit=10, window=60):
            return jsonify({"success": False, "error": "Too many attempts"}), 429
        if rate_global and not rate_global("stg_renew", limit=30, window=60):
            return jsonify({"success": False, "error": "Global request rate limit reached. Please retry shortly."}), 429
        creator = _device_key(deps)
        if not creator:
            return jsonify({"success": False, "error": "Device identity required"}), 400
        if not HAS_FLASK:
            return jsonify({"success": False, "error": "Flask required"}), 503
        from flask import request as fr
        plan_id = _safe_plan(fr.form.get("plan"))
        intent_id = (fr.form.get("intent_id") or "").strip()
        tx_hash = normalize_txid(fr.form.get("tx_hash") or "")
        if not plan_id or not intent_id or not is_plausible_txid(tx_hash):
            return jsonify({"success": False, "error": "Invalid renew request"}), 400
        if float(STORAGE_TIERS[plan_id].get("price_usdt", "0") or 0) <= 0:
            return jsonify({"success": False, "error": "Renew requires a paid plan"}), 400
        db = get_db()
        if validate_payment_checkout_owner(
            db, intent_id=intent_id, product="storage",
            owner_key=(f"storage:{creator[4:]}" if creator.startswith("stg:") else creator),
        ) is False:
            return jsonify({"success": False, "error": "payment_intent_owner_mismatch"}), 403
        row = db.execute(
            "SELECT * FROM storage_objects WHERE public_token = ? AND creator_key = ?",
            (token, creator),
        ).fetchone()
        if not row:
            return jsonify({"success": False, "error": "Not found"}), 404
        intent = load_payment_intent_for_verification(db, intent_id=intent_id, product="storage")
        if not intent:
            historical_failure = payment_intent_history_failure(db, intent_id, "storage")
            if historical_failure:
                body, status = historical_failure
                return jsonify(body), status
            return jsonify({"success": False, "error": "Invalid payment intent"}), 404
        if (intent["plan"] or "") != plan_id:
            return jsonify({"success": False, "error": "Invalid payment intent"}), 404
        if intent["status"] == "paid":
            if (intent["tx_hash"] or "").lower() != tx_hash.lower():
                return jsonify({"success": False, "error": "Payment intent was settled by a different transaction"}), 409
            replay = load_payment_fulfillment(
                db, intent_id=intent_id, product="storage", owner_key=(f"storage:{creator[4:]}" if creator.startswith("stg:") else creator), tx_hash=tx_hash
            )
            if replay and replay.get("resource_id") in (None, token):
                replay.pop("resource_id", None)
                return jsonify(replay)
            return jsonify({
                "success": False, "error": "payment_fulfillment_recovery_required",
                "message": "This renewal was already verified; its exact outcome requires recovery. Do not pay again.",
                "recovery_required": True, "txid": tx_hash,
            }), 503
        if intent["status"] not in ("pending", "expired"):
            return jsonify({"success": False, "error": "Payment intent is not verifiable"}), 409
        if row["status"] != "active":
            return jsonify({"success": False, "error": "Storage object is no longer renewable"}), 409
        allowed, late_xpub = intent_policy(db, intent, product="storage") if intent_policy else (payment_intent_can_be_verified(intent), False)
        if not allowed:
            return jsonify({"success": False, "error": "Payment intent expired or is not safely recoverable"}), 410
        required_nch = int(intent["amount_nch"])
        if tx_already(db, tx_hash, product="storage", intent_id=intent_id):
            return jsonify({"success": False, "error": "Transaction already used"}), 409
        try:
            chain = verify_nch(
                tx_hash, expected_address=intent["pay_address"],
                min_hours=required_nch, exact_amount=False,
                not_before=intent["created_at"],
                expected_chain_genesis_hash=intent["chain_genesis_hash"],
                allow_late_xpub_recovery=late_xpub,
            )
        except ExplorerUnavailable as e:
            payload_fn = deps.get("_explorer_unavailable_payload")
            if payload_fn:
                return jsonify(payload_fn(e)), 503
            return jsonify({"success": False, "error": str(e)}), 503
        except PaymentVerificationError as e:
            return jsonify(public_payment_verification_error(e)), getattr(e, "http_status", 400)
        try:
            if not callable(persist_address_credit):
                raise RuntimeError("Durable payment receipt service unavailable")
            persist_address_credit(db, intent=intent, tx_hash=tx_hash, chain=chain,
                                   product="storage", plan=plan_id, fulfillment_reference=token)
        except Exception as exc:
            db.rollback()
            print(f"[STORAGE] renewal address receipt could not be committed: {type(exc).__name__}")
            return jsonify({"success": False, "error": "Payment was verified but its permanent address receipt could not be saved. Keep the same TXID; do not pay again.", "recovery_required": True, "txid": tx_hash}), 503
        try:
            db.execute("BEGIN IMMEDIATE")
            current_intent = db.execute(
                "SELECT * FROM payment_intents WHERE intent_id=? AND product='storage'", (intent_id,)
            ).fetchone()
            current_object = db.execute(
                "SELECT * FROM storage_objects WHERE public_token=? AND creator_key=?", (token, creator)
            ).fetchone()
            if not current_object or current_object["status"] != "active":
                raise LookupError("Storage renewal target is no longer active")
            if snapshot_unchanged and not snapshot_unchanged(current_intent, intent):
                raise RuntimeError("Storage renewal intent snapshot changed")
            allowed_now, late_now = intent_policy(db, current_intent, product="storage") if intent_policy else (payment_intent_can_be_verified(current_intent), False)
            if not allowed_now or bool(chain.get("late_xpub_recovery")) and not bool(late_now):
                raise PermissionError("Storage renewal intent is no longer recoverable")
            if not claim_tx(
                db, tx_hash, "storage", amount_nch=int(chain["hours_received"]), intent_id=intent_id,
                block_seq=chain.get("block_seq"), block_hash=chain.get("block_hash"),
                confirmations=chain.get("confirmations"),
            ):
                raise FileExistsError("Transaction already used")
            if record_address_credit:
                record_address_credit(
                    db, intent=current_intent, tx_hash=tx_hash, chain=chain,
                    product="storage", plan=plan_id, fulfillment_reference=token,
                )
        except FileExistsError:
            db.rollback()
            return jsonify({"success": False, "error": "Transaction already used"}), 409
        except PermissionError:
            db.rollback()
            return jsonify({"success": False, "error": "Payment intent is no longer recoverable"}), 409
        except LookupError:
            db.rollback()
            return jsonify({"success": False, "error": "Storage object is no longer renewable"}), 409
        except Exception as exc:
            db.rollback()
            print(f"[STORAGE] renewal receipt binding failed: {type(exc).__name__}")
            return jsonify({"success": False, "error": "Payment receipt could not be recorded. Keep the same TXID; do not pay again."}), 503
        now = datetime.now(timezone.utc)
        try:
            exp = datetime.fromisoformat(str(row["expires_at"]).replace("Z", "+00:00"))
            if exp.tzinfo is None:
                exp = exp.replace(tzinfo=timezone.utc)
        except Exception:
            exp = now
        remaining = max(0.0, (exp - now).total_seconds())
        new_exp = now + timedelta(seconds=remaining) + timedelta(
            minutes=int(STORAGE_TIERS[plan_id]["ttl_minutes"])
        )
        object_update = db.execute(
            "UPDATE storage_objects SET expires_at = ?, plan = ? WHERE public_token = ? AND creator_key = ? AND status='active'",
            (new_exp.isoformat(), plan_id, token, creator),
        )
        if object_update.rowcount != 1:
            db.rollback()
            return jsonify({"success": False, "error": "Storage entitlement changed during renewal"}), 409
        try:
            state_change = db.execute(
                "UPDATE used_transactions SET state='consumed' WHERE tx_hash=? AND intent_id=? AND product='storage' AND state IN ('consumed','provisioning')",
                (tx_hash, intent_id),
            )
            if state_change.rowcount != 1:
                raise RuntimeError("Storage renewal TXID claim state changed unexpectedly")
            intent_update = db.execute(
                "UPDATE payment_intents SET status='paid', tx_hash=?, verified_at=? WHERE intent_id=? AND status IN ('pending','expired') AND product='storage'",
                (tx_hash, now.isoformat(), intent_id),
            )
            if intent_update.rowcount != 1:
                raise RuntimeError("Storage renewal payment intent changed")
            result = {"success": True, "expires_at": new_exp.isoformat(), "plan": plan_id}
            record_payment_fulfillment(
                db, intent_id=intent_id, product="storage", owner_key=(f"storage:{creator[4:]}" if creator.startswith("stg:") else creator),
                fulfillment_kind="renewal", resource_id=token, tx_hash=tx_hash, result=result,
                fulfilled_at=now.isoformat(),
            )
            db.commit()
        except Exception:
            db.rollback()
            return jsonify({"success": False, "error": "Storage renewal could not be committed"}), 500
        return jsonify({"success": True, "expires_at": new_exp.isoformat(), "plan": plan_id})

    @app.route("/api/storage/<token>", methods=["DELETE"])
    def api_storage_delete(token):
        token = (token or "").strip()
        if not _TOKEN_RE.match(token):
            return jsonify({"success": False, "error": "Not found"}), 404
        creator = _device_key(deps)
        if not creator:
            return jsonify({"success": False, "error": "Device identity required"}), 400
        if not rate_ok(rate_key("stg_del"), limit=20, window=60):
            return jsonify({"success": False, "error": "Too many requests"}), 429
        db = get_db()
        row = db.execute(
            "SELECT * FROM storage_objects WHERE public_token = ? AND creator_key = ?",
            (token, creator),
        ).fetchone()
        if not row:
            return jsonify({"success": False, "error": "Not found"}), 404
        try:
            object_backend = _backend_for_object(row["backend"])
            deleted = object_backend.delete_all(token)
        except Exception as exc:
            print(f"[STORAGE] object deletion failed: {type(exc).__name__}")
            return jsonify({"success": False, "error": "storage_delete_unavailable", "message": "Storage deletion could not be confirmed. The object was not marked deleted."}), 503
        if deleted is not True:
            return jsonify({
                "success": False,
                "error": "ipfs_pin_gc_required",
                "message": "This object is stored on IPFS. Its pin cannot be safely removed until CID ownership/refcounts are available. The object was not marked deleted.",
            }), 503
        db.execute(
            "UPDATE storage_objects SET status='deleted' WHERE public_token = ? AND status='active'",
            (token,),
        )
        try:
            db.commit()
        except Exception:
            pass
        return jsonify({"success": True})
