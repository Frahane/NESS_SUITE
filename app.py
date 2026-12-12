#!/usr/bin/env python3
"""
Ness TempMail
Single-file sovereign temporary email service.

Design principles:
  1. Zero hard dependency on external services for RECEPTION (sovereign inbound SMTP).
  2. Graceful degradation: the UI always renders, even when Flask or aiosmtpd
     are not installed. A stdlib http.server shim takes over HTTP if needed.
  3. Multi-tier commercial logic paid in NESS Coin-Hours (NCH).
     Free teaser + graduated paid plans (30m → 5h → 24h → 7d → 30d)
     with increasing capacity, personalization, and features.
  4. SQLite in WAL mode so Flask (reads) and SMTP (writes) never block.
  5. Everything in English: comments, identifiers, UI strings, log messages.

Dependencies:
  - Required for HTTP:      flask        (falls back to stdlib http.server if absent)
  - Required for SMTP rx:   aiosmtpd     (SMTP disabled if absent)
  - Always available:       sqlite3, email, threading, http.server, urllib, json

Run:
  pip install flask aiosmtpd      # optional, both fall back gracefully
  python app.py
"""

import base64
import json
import logging
import os
import random
import re
import secrets
import sqlite3
import string
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from email import policy
from email.parser import BytesParser
from http.server import HTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlparse, parse_qs

from payment_verification_errors import public_payment_verification_error

if __name__ == "__main__" and os.environ.get("NESS_ENV", "development").strip().lower() == "production":
    raise SystemExit(
        "Refusing to run the Flask/stdlib development server in production. "
        "Use: python scripts/serve.py"
    )

# ==========================================================================
# 1. OPTIONAL DEPENDENCIES - GRACEFUL RESOLUTION
# ==========================================================================

try:
    from flask import (
        Flask,
        g,
        jsonify,
        render_template,
        render_template_string,
        request,
    )
    HAS_FLASK = True
except ImportError:
    HAS_FLASK = False

try:
    from aiosmtpd.controller import Controller
    from aiosmtpd.smtp import SMTP as AioSMTPServer
    HAS_AIOSMTPD = True
except ImportError:
    HAS_AIOSMTPD = False
    AioSMTPServer = None

# ==========================================================================
# 2. CONFIGURATION
# ==========================================================================

from fiber_payment_assets import get_fiber_asset  # noqa: E402

from config import (  # noqa: E402
    BASE_DIR,
    CLEANUP_INTERVAL,
    DB_PATH,
    DOMAIN,
    EXPLORER_TIMEOUT_SEC,
    HTTP_HOST,
    HTTP_PORT,
    HSTS_ENABLED,
    HSTS_INCLUDE_SUBDOMAINS,
    HSTS_MAX_AGE,
    HSTS_PRELOAD,
    NCH_XPUB_ENABLED,
    NCH_NODE_URL,
    NCH_CHAIN_GENESIS_HASH,
    NCH_CHAIN_EXPECTED_COIN_NAME,
    NCH_CHAIN_EXPECTED_TICKER,
    NCH_CHAIN_EXPECTED_HOURS_TICKER,
    NCH_PAYMENT_CHAIN_IDENTITY_MODE,
    NESS_EXPLORER_URLS,
    PAYMENT_MIN_CONFIRMATIONS,
    PAYMENT_TX_MAX_AGE_SEC,
    SMTP_FALLBACK_PORT,
    SMTP_HOST,
    SMTP_PORT,
    TIERS,
    TRUSTED_PROXIES,
)
from payment_security import payment_intent_is_live, payment_intent_can_be_verified
from payment_intents import (create_payment_intent as persist_payment_intent, PaymentIntentError,
                              payment_intent_failure_response, ensure_payment_intent_ledger,
                              cleanup_payment_intent_records, payment_intent_history_failure, load_payment_intent_for_verification,
                              record_payment_fulfillment, load_payment_fulfillment,
                              validate_payment_checkout_owner,
                              payment_intent_late_xpub_recovery_allowed,
                              ensure_payment_address_credit_schema,
                              record_payment_address_credit, find_payment_checkout)

import burn as burn_product
import invoice as invoice_product
import storage as storage_product
import wormhole as wormhole_product
import ssh as ssh_product
import voip as voip_product
import notifications as notifications_product
import console as console_product


# ==========================================================================
# 3. DATABASE LAYER (SQLite, WAL, concurrent-safe)
# ==========================================================================

def _open_db():
    """Open a fresh SQLite connection configured for concurrent use."""
    conn = sqlite3.connect(DB_PATH, timeout=15, check_same_thread=False)
    if str(DB_PATH) not in (":memory:", ""):
        try:
            os.chmod(DB_PATH, 0o600)
        except OSError as exc:
            conn.close()
            raise RuntimeError("Could not enforce private SQLite database permissions") from exc
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    # Payment claims and service entitlements must survive power loss after
    # COMMIT. FULL is intentionally preferred over a small write-latency gain.
    conn.execute("PRAGMA synchronous=FULL;")
    conn.execute("PRAGMA busy_timeout=15000;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn

# Thread-local storage used only in fallback (non-Flask) mode
_local = threading.local()

def get_db():
    """Return the current request's DB connection."""
    if HAS_FLASK:
        if "db" not in g:
            g.db = _open_db()
        return g.db
    else:
        if not hasattr(_local, "db") or _local.db is None:
            _local.db = _open_db()
        return _local.db

def _close_db_local():
    """Close the thread-local connection (fallback mode only)."""
    if hasattr(_local, "db") and _local.db is not None:
        try:
            _local.db.close()
        except Exception:
            pass
        _local.db = None

def init_db():
    """Create or migrate the core schema; always release the connection."""
    conn = _open_db()
    try:
        c = conn.cursor()
        c.execute("""
            CREATE TABLE IF NOT EXISTS mailboxes (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                public_token TEXT UNIQUE,
                address      TEXT UNIQUE NOT NULL,
                plan         TEXT NOT NULL DEFAULT 'free',
                created_at   TEXT NOT NULL,
                expires_at   TEXT NOT NULL,
                max_messages INTEGER NOT NULL,
                device_id    TEXT
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS messages (
                id               INTEGER PRIMARY KEY AUTOINCREMENT,
                mailbox_id       INTEGER NOT NULL,
                sender           TEXT,
                recipient        TEXT,
                subject          TEXT,
                body             TEXT,
                body_html        TEXT,
                raw_email        TEXT,
                attachments_json TEXT DEFAULT '[]',
                received_at      TEXT NOT NULL,
                FOREIGN KEY (mailbox_id) REFERENCES mailboxes (id) ON DELETE CASCADE
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS subscriptions (
                id               INTEGER PRIMARY KEY AUTOINCREMENT,
                mailbox_id       INTEGER NOT NULL,
                plan             TEXT NOT NULL,
                transaction_hash TEXT UNIQUE,
                amount_nch       REAL,
                activated_at     TEXT NOT NULL,
                expires_at       TEXT NOT NULL,
                FOREIGN KEY (mailbox_id) REFERENCES mailboxes (id) ON DELETE CASCADE
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS used_transactions (
                tx_hash    TEXT PRIMARY KEY,
                product    TEXT NOT NULL,
                ref_id     INTEGER,
                amount_nch INTEGER,
                used_at    TEXT NOT NULL
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS payment_intents (
                id               INTEGER PRIMARY KEY AUTOINCREMENT,
                intent_id        TEXT UNIQUE NOT NULL,
                plan             TEXT NOT NULL,
                amount_nch       REAL NOT NULL,
                pay_address      TEXT NOT NULL,
                status           TEXT NOT NULL DEFAULT 'pending',
                tx_hash          TEXT,
                mailbox_id       INTEGER,
                created_at       TEXT NOT NULL,
                expires_at       TEXT NOT NULL,
                verified_at      TEXT,
                chain_genesis_hash TEXT
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS nch_chain_identity (
                singleton_id INTEGER PRIMARY KEY CHECK(singleton_id = 1),
                genesis_hash TEXT NOT NULL CHECK(length(genesis_hash) = 64),
                coin_name TEXT NOT NULL DEFAULT '',
                ticker TEXT NOT NULL DEFAULT '',
                hours_ticker TEXT NOT NULL DEFAULT '',
                source_mode TEXT NOT NULL DEFAULT '',
                source_url TEXT NOT NULL DEFAULT '',
                verified_at TEXT NOT NULL
            )
        """)
        # Lightweight migrations for existing DBs
        # The replay ledger is permanent: a blockchain transaction must never
        # become spendable by the application again just because an audit row aged out.
        used_cols = {r[1] for r in c.execute("PRAGMA table_info(used_transactions)").fetchall()}
        if "intent_id" not in used_cols:
            c.execute("ALTER TABLE used_transactions ADD COLUMN intent_id TEXT")
        if "state" not in used_cols:
            c.execute("ALTER TABLE used_transactions ADD COLUMN state TEXT NOT NULL DEFAULT 'consumed'")
        if "block_seq" not in used_cols:
            c.execute("ALTER TABLE used_transactions ADD COLUMN block_seq INTEGER")
        if "block_hash" not in used_cols:
            c.execute("ALTER TABLE used_transactions ADD COLUMN block_hash TEXT")
        if "confirmations" not in used_cols:
            c.execute("ALTER TABLE used_transactions ADD COLUMN confirmations INTEGER")
        c.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_used_transactions_intent ON used_transactions(intent_id) WHERE intent_id IS NOT NULL AND intent_id <> ''")
        pi_cols = {r[1] for r in c.execute("PRAGMA table_info(payment_intents)").fetchall()}
        if "product" not in pi_cols:
            c.execute("ALTER TABLE payment_intents ADD COLUMN product TEXT NOT NULL DEFAULT 'mail'")
        if "wallet_id" not in pi_cols:
            c.execute("ALTER TABLE payment_intents ADD COLUMN wallet_id TEXT")
        if "derivation_branch" not in pi_cols:
            c.execute("ALTER TABLE payment_intents ADD COLUMN derivation_branch INTEGER")
        if "derivation_index" not in pi_cols:
            c.execute("ALTER TABLE payment_intents ADD COLUMN derivation_index INTEGER")
        if "address_source" not in pi_cols:
            c.execute("ALTER TABLE payment_intents ADD COLUMN address_source TEXT NOT NULL DEFAULT 'legacy'")
        if "chain_genesis_hash" not in pi_cols:
            c.execute("ALTER TABLE payment_intents ADD COLUMN chain_genesis_hash TEXT")
        c.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_payment_intents_xpub_path "
            "ON payment_intents(wallet_id, derivation_branch, derivation_index) "
            "WHERE wallet_id IS NOT NULL AND derivation_branch IS NOT NULL AND derivation_index IS NOT NULL"
        )
        msg_cols = {r[1] for r in c.execute("PRAGMA table_info(messages)").fetchall()}
        if "attachments_json" not in msg_cols:
            c.execute("ALTER TABLE messages ADD COLUMN attachments_json TEXT DEFAULT '[]'")
        if "body_html" not in msg_cols:
            c.execute("ALTER TABLE messages ADD COLUMN body_html TEXT")

        mb_cols = {r[1] for r in c.execute("PRAGMA table_info(mailboxes)").fetchall()}
        if "public_token" not in mb_cols:
            c.execute("ALTER TABLE mailboxes ADD COLUMN public_token TEXT")
        if "device_id" not in mb_cols:
            c.execute("ALTER TABLE mailboxes ADD COLUMN device_id TEXT")
        c.execute("CREATE INDEX IF NOT EXISTS idx_mailboxes_device_id ON mailboxes(device_id)")
        # Backfill opaque tokens for any legacy rows (closes IDOR on old DBs)
        for row in c.execute(
            "SELECT id FROM mailboxes WHERE public_token IS NULL OR public_token = ''"
        ).fetchall():
            c.execute(
                "UPDATE mailboxes SET public_token = ? WHERE id = ?",
                (secrets.token_urlsafe(18), row[0]),
            )
        c.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_mailboxes_public_token "
            "ON mailboxes(public_token)"
        )
        conn.commit()
        # Install durable intent history triggers and backfill any legacy xPub
        # allocator rows whose short-lived operational intent was already pruned.
        ensure_payment_intent_ledger(conn)
        ensure_payment_address_credit_schema(conn)
        conn.commit()
    finally:
        conn.close()

# Core TempMail schema is required under both direct execution and WSGI imports.
# Fail fast if the persistent database cannot be initialized: silently starting
# without the mailbox tables would break SMTP ingestion and notification events.
if str(DB_PATH) not in (":memory:", ""):
    Path(DB_PATH).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
init_db()

# ==========================================================================
# 4. REQUEST / RESPONSE SHIMS (only used when Flask is absent)
# ==========================================================================

if not HAS_FLASK:
    class _ShimRequest:
        def __init__(self, method, path, args, form, headers):
            self.method = method
            self.path = path
            self.args = args
            self.form = form
            self.headers = headers

    _current_request = None

    class _RequestProxy:
        def __getattr__(self, name):
            return getattr(_current_request, name)

    request = _RequestProxy()

    def jsonify(data):
        return data

    def render_template_string(s):
        return s

    class MiniApp:
        """Minimal Flask-compatible HTTP app backed by the standard library."""

        def __init__(self, name):
            self.name = name
            self.routes = []

        def route(self, path, methods=None):
            methods = methods or ["GET"]
            def decorator(fn):
                self.routes.append((path, methods, fn))
                return fn
            return decorator

        def run(self, host="127.0.0.1", port=5000, **kwargs):
            app = self
            class Handler(BaseHTTPRequestHandler):
                def do_GET(self):     self._handle("GET")
                def do_POST(self):    self._handle("POST")
                def do_PUT(self):     self._handle("PUT")
                def do_DELETE(self):  self._handle("DELETE")

                def _handle(self, method):
                    parsed = urlparse(self.path)
                    path = parsed.path
                    args = {k: v[0] for k, v in parse_qs(parsed.query).items()}
                    form = {}
                    if method in ("POST", "PUT"):
                        try:
                            length = int(self.headers.get("Content-Length", 0) or 0)
                            if length > 0:
                                body = self.rfile.read(length).decode("utf-8")
                                form = {k: v[0] for k, v in parse_qs(body).items()}
                        except Exception:
                            pass

                    for pattern, methods, handler in app.routes:
                        if method not in methods:
                            continue
                        # Convert Flask-style path converters to safe named groups
                        regex = re.sub(r"<int:([a-zA-Z_][a-zA-Z0-9_]*)>", r"(?P<\1>\\d+)", pattern)
                        regex = re.sub(r"<([a-zA-Z_][a-zA-Z0-9_]*)>", r"(?P<\1>[^/]+)", regex)
                        try:
                            m = re.match("^" + regex + "$", path)
                        except re.error:
                            continue
                        if not m:
                            continue
                        kwargs = {
                            k: (int(v) if v.isdigit() else v)
                            for k, v in m.groupdict().items()
                        }
                        global _current_request
                        _current_request = _ShimRequest(
                            method, path, args, form, dict(self.headers)
                        )
                        try:
                            result = handler(**kwargs)
                            self._send_result(result)
                        except Exception as exc:
                            self._send_json({"error": str(exc)}, 500)
                        finally:
                            _close_db_local()
                        return

                    # Static files (stdlib fallback)
                    if method == "GET" and path.startswith("/static/"):
                        rel = path[len("/static/"):]
                        static_root = BASE_DIR / "static"
                        candidate = (static_root / rel).resolve()
                        try:
                            candidate.relative_to(static_root.resolve())
                        except ValueError:
                            self._send_json({"error": "Not found"}, 404)
                            return
                        if candidate.is_file():
                            data = candidate.read_bytes()
                            ctype = "application/octet-stream"
                            if rel.endswith(".css"):
                                ctype = "text/css; charset=utf-8"
                            elif rel.endswith(".js"):
                                ctype = "application/javascript; charset=utf-8"
                            elif rel.endswith(".png"):
                                ctype = "image/png"
                            elif rel.endswith(".svg"):
                                ctype = "image/svg+xml"
                            self.send_response(200)
                            self.send_header("Content-Type", ctype)
                            self.send_header("Content-Length", str(len(data)))
                            self.end_headers()
                            self.wfile.write(data)
                            return

                    self._send_json({"error": "Not found"}, 404)

                def _send_result(self, result):
                    status = 200
                    if isinstance(result, tuple):
                        body = result[0]
                        if len(result) > 1:
                            status = result[1]
                    else:
                        body = result

                    if isinstance(body, (dict, list)):
                        self._send_json(body, status)
                    else:
                        self.send_response(status)
                        self.send_header("Content-Type", "text/html; charset=utf-8")
                        self.end_headers()
                        self.wfile.write(str(body).encode("utf-8"))

                def _send_json(self, data, status=200):
                    payload = json.dumps(data).encode("utf-8")
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)

                def log_message(self, fmt, *args):
                    pass

            HTTPServer((host, port), Handler).serve_forever()

    app = MiniApp(__name__)
else:
    app = Flask(
        __name__,
        template_folder=str(BASE_DIR / "templates"),
        static_folder=str(BASE_DIR / "static"),
        static_url_path="/static",
    )
    # Hard body cap (Burn Month up to 1 GB + margin). Reverse proxy should also limit.
        # Single-request body ceiling (not the same as marketed tier quota).
    # Large tiers above this need chunked upload (future) or raise MAX_CONTENT_LENGTH_MB on a capable host.
    _cap = int(__import__("os").environ.get("MAX_CONTENT_LENGTH_MB", "2048") or "2048")
    app.config["MAX_CONTENT_LENGTH"] = max(_cap, 64) * 1024 * 1024


if HAS_FLASK and app is not None:
    @app.context_processor
    def _ness_og_context():
        """Default Open Graph tags from path; views may override via render_template kwargs."""
        try:
            from flask import request, has_request_context
            path = request.path if has_request_context() else "/"
        except Exception:
            path = "/"
        meta = build_og_meta(og_slug_from_path(path), path=path)
        return meta


    @app.teardown_appcontext
    def _close_db(_exc=None):
        db = g.pop("db", None)
        if db is not None:
            db.close()

    @app.after_request
    def _security_headers(resp):
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "no-referrer"
        # Camera is denied by default and enabled only on the explicit NESS Voice
        # route. Without this route-scoped allowance, getUserMedia is blocked by
        # Permissions-Policy before the browser/WebView can request OS permission.
        # Burn voice notes require same-origin microphone access.
        camera_policy = "(self)" if request.path in ("/voip", "/voip/") else "()"
        resp.headers["Permissions-Policy"] = (
            f"camera={camera_policy}, microphone=(self), geolocation=()"
        )
        if request.path == "/voip":
            # NESS Voice loads all executable code locally. The only cross-origin
            # network exceptions are exact operator-configured LiveKit WSS/API
            # origins; invalid/plaintext remote endpoints are silently excluded
            # here and independently rejected by the SFU adapter.
            connect_sources = ["'self'"]
            try:
                from ness_voice_sfu import csp_connect_origins
                connect_sources.extend(csp_connect_origins())
            except Exception:
                pass
            connect_src = " ".join(dict.fromkeys(connect_sources))
            resp.headers["Content-Security-Policy"] = (
                "default-src 'self'; "
                "script-src 'self'; "
                "style-src 'self'; "
                "font-src 'self'; "
                "img-src 'self' data: blob:; "
                "media-src 'self' blob:; "
                "worker-src 'self' blob:; "
                f"connect-src {connect_src}; "
                "object-src 'none'; "
                "base-uri 'self'; "
                "form-action 'self'; "
                "frame-ancestors 'none'; "
                "upgrade-insecure-requests"
            )
        else:
            resp.headers["Content-Security-Policy"] = (
                "default-src 'self'; "
                "script-src 'self' https://code.jquery.com https://cdn.jsdelivr.net 'unsafe-inline'; "
                "style-src 'self' https://fonts.googleapis.com 'unsafe-inline'; "
                "font-src https://fonts.gstatic.com data:; "
                "img-src 'self' data: blob:; "
                "media-src 'self' blob:; "
                "connect-src 'self' blob:; "
                "base-uri 'self'; "
                "form-action 'self'; "
                "frame-ancestors 'none'"
            )
        hsts = _hsts_header_value()
        if hsts and _request_is_https():
            resp.headers["Strict-Transport-Security"] = hsts
        # Do not let an installed Android/PWA browser reuse an old HTML shell
        # or stale payment-verification JavaScript after a server deployment.
        # Static assets remain cacheable by their versioned URLs; the HTML must
        # be revalidated so it can point at the current asset version.
        if resp.mimetype == "text/html":
            resp.headers["Cache-Control"] = "no-store, private, max-age=0"
            resp.headers["Pragma"] = "no-cache"
        # Avoid caching sensitive or stateful JSON endpoints.
        if request.path.startswith("/api/"):
            resp.headers["Cache-Control"] = "no-store"
        return resp

# ==========================================================================
# Runtime health endpoints intentionally expose no configuration values,
# paths, secrets, provider IDs or database diagnostics to unauthenticated callers.
if HAS_FLASK and app is not None:
    @app.get("/health/live")
    def health_live():
        return jsonify({"status": "live"}), 200

    @app.get("/health/ready")
    def health_ready():
        conn = None
        try:
            conn = sqlite3.connect(DB_PATH, timeout=2)
            conn.execute("PRAGMA busy_timeout=2000")
            integrity = conn.execute("PRAGMA quick_check(1)").fetchone()
            if not integrity or str(integrity[0]).lower() != "ok":
                raise RuntimeError("database_integrity")
            required_tables = {
                "mailboxes", "messages", "used_transactions", "payment_intents",
                "burn_drops", "invoices", "storage_objects", "voip_native_devices",
                "ness_native_suite_push_registrations", "ness_native_suite_notification_outbox",
                "ness_native_suite_notification_receipts",
            }
            present = {row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()}
            if not required_tables.issubset(present):
                raise RuntimeError("schema_incomplete")
            from scripts.backup_health import inspect_backup_health
            backup_ok, _backup_reason = inspect_backup_health(
                os.environ.get("NESS_BACKUP_DIR", ""), DB_PATH,
                required_remote=os.environ.get("NESS_BACKUP_OFFSITE_REMOTE", ""),
                max_age_seconds=36 * 60 * 60,
            )
            if not backup_ok:
                raise RuntimeError("verified_backup_missing_or_stale")
            if not _smtp_started:
                raise RuntimeError("smtp_unavailable")
        except Exception:
            return jsonify({"status": "not_ready"}), 503
        finally:
            if conn is not None:
                conn.close()
        return jsonify({"status": "ready"}), 200

# 5. SMTP RECEPTION
# ==========================================================================

# Attachment / SMTP sizing (keep coherent with each other)
# data_size_limit (SMTP) ≈ 15 MB · HARD_ATTACHMENT under that · body store 500 KB
# Align with highest TempMail tier (month = 50 MB) + SMTP envelope margin
HARD_ATTACHMENT_CAP_BYTES = 50 * 1024 * 1024
SMTP_DATA_SIZE_LIMIT = 55 * 1024 * 1024
SMTP_LINE_LENGTH_LIMIT = 100 * 1024  # above RFC 998; covers broken MUAs, not 1 MB abuse
INLINE_IMAGE_SINGLE_CAP = 512 * 1024          # per image on free (no file attachments)
INLINE_IMAGE_TOTAL_CAP_FREE = 600 * 1024      # total inline payload per message on free
BODY_TEXT_STORE_LIMIT = 500_000
BODY_HTML_STORE_LIMIT = 500_000
RAW_EMAIL_STORE_LIMIT = 600_000


def _extract_email_parts(msg, allow_attachments=True, max_attachment_bytes=0):
    """Parse body (text + html) and optional attachments from an email.message."""
    body_text = ""
    body_html = ""
    attachments = []

    def _part_filename(part):
        name = part.get_filename()
        if name:
            # Neutralize path components (../../etc/passwd style)
            base = os.path.basename(str(name).replace("\\", "/"))
            base = re.sub(r"[^\w.\- ()\[\]]+", "_", base).strip("._")
            return base[:180] or "attachment.bin"
        ctype = part.get_content_type() or "application/octet-stream"
        ext = ctype.split("/")[-1] if "/" in ctype else "bin"
        ext = re.sub(r"[^a-zA-Z0-9]", "", ext)[:12] or "bin"
        return f"attachment.{ext}"

    inline_total = 0
    if msg.is_multipart():
        for part in msg.walk():
            ctype = part.get_content_type()
            disp = str(part.get("Content-Disposition") or "")
            content_id = str(part.get("Content-ID") or "").strip().strip("<>")
            is_inline_image = bool(content_id and ctype.startswith("image/"))
            is_attach = (
                "attachment" in disp.lower()
                or part.get_filename()
                or is_inline_image
            )
            if is_attach:
                # Tier gate applies to real attachments only — inline cid images
                # (signatures / logos) remain available on free discovery tier.
                if not allow_attachments and not is_inline_image:
                    continue
                try:
                    payload = part.get_payload(decode=True) or b""
                except Exception:
                    payload = b""
                # Free tier: per-image + total inline caps (DoS resistance)
                if is_inline_image and not allow_attachments:
                    if len(payload) > INLINE_IMAGE_SINGLE_CAP:
                        continue
                    inline_total += len(payload)
                    if inline_total > INLINE_IMAGE_TOTAL_CAP_FREE:
                        continue
                elif max_attachment_bytes and len(payload) > max_attachment_bytes:
                    continue
                if len(payload) > HARD_ATTACHMENT_CAP_BYTES:
                    continue
                attachments.append({
                    "filename": _part_filename(part)[:180],
                    "content_type": ctype,
                    "size": len(payload),
                    "data_b64": base64.b64encode(payload).decode("ascii"),
                    "content_id": content_id,
                })
                continue
            if ctype == "text/plain" and not body_text:
                try:
                    body_text = part.get_content()
                except Exception:
                    body_text = ""
            elif ctype == "text/html" and not body_html:
                try:
                    body_html = part.get_content()
                except Exception:
                    body_html = ""
    else:
        ctype = msg.get_content_type()
        try:
            content = msg.get_content()
        except Exception:
            try:
                content = msg.get_payload(decode=True)
                if isinstance(content, bytes):
                    content = content.decode("utf-8", errors="replace")
            except Exception:
                content = ""
        if ctype == "text/html":
            body_html = content if isinstance(content, str) else str(content or "")
        else:
            body_text = content if isinstance(content, str) else str(content or "")

    if not body_text and body_html:
        # Crude strip for preview when only HTML is present
        body_text = re.sub(r"<[^>]+>", " ", body_html)
        body_text = re.sub(r"\s+", " ", body_text).strip()

    return (
        str(body_text)[:BODY_TEXT_STORE_LIMIT] if body_text else "",
        str(body_html)[:BODY_HTML_STORE_LIMIT] if body_html else "",
        attachments,
    )


class CatchAllHandler:
    """
    Inbound SMTP for registered mailboxes only.

    Design notes:
      - Despite the historical name, this is NOT an open catch-all.
        Unregistered recipients are silently ignored (no 550 bounce) to
        avoid address enumeration and backscatter.
      - When a mailbox is at max_messages capacity we also accept with 250
        and drop the message rather than bounce — same rationale for a
        temporary-mail product.
    """

    async def handle_DATA(self, server, session, envelope):
        conn = None
        try:
            mail_from = envelope.mail_from
            rcpt_tos = envelope.rcpt_tos
            data = envelope.content

            msg = BytesParser(policy=policy.default).parsebytes(data)
            subject = msg.get("Subject", "(no subject)")

            conn = _open_db()
            now = datetime.now(timezone.utc).isoformat()
            for rcpt in rcpt_tos:
                rcpt_lower = rcpt.lower().strip()
                row = conn.execute(
                    """SELECT m.id, m.max_messages, m.plan, m.device_id
                       FROM mailboxes m WHERE m.address = ?""",
                    (rcpt_lower,),
                ).fetchone()
                if not row:
                    # Unknown address: drop quietly (no bounce / no leak)
                    continue
                count = conn.execute(
                    "SELECT COUNT(*) AS c FROM messages WHERE mailbox_id = ?",
                    (row["id"],),
                ).fetchone()["c"]
                if count >= row["max_messages"]:
                    # Full inbox: 250 OK to sender, message discarded by design
                    print(
                        f"[SMTP] Dropped message for {rcpt_lower}: "
                        f"mailbox full ({count}/{row['max_messages']})"
                    )
                    continue

                tier = TIERS.get(row["plan"], TIERS["free"])
                allow_att = bool(tier.get("attachments"))
                max_bytes = int(tier.get("max_attachment_mb") or 0) * 1024 * 1024
                body_text, body_html, attachments = _extract_email_parts(
                    msg, allow_attachments=allow_att, max_attachment_bytes=max_bytes
                )
                if not body_text and not body_html:
                    body_text = "(empty message)"

                message_cursor = conn.execute(
                    """INSERT INTO messages
                       (mailbox_id, sender, recipient, subject, body, body_html,
                        raw_email, attachments_json, received_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        row["id"],
                        mail_from,
                        rcpt_lower,
                        subject,
                        body_text,
                        body_html or None,
                        data[:RAW_EMAIL_STORE_LIMIT].decode("utf-8", errors="replace"),
                        json.dumps(attachments),
                        now,
                    ),
                )
                notifications_product.enqueue_notification(
                    conn, row["device_id"], "tempmail", "new_message",
                    dedupe_key=f"tempmail:message:{message_cursor.lastrowid}",
                )
            conn.commit()
            return "250 Message accepted"
        except Exception as exc:
            print(f"[SMTP] handle_DATA error: {exc}")
            return "451 Temporary failure"
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass


_smtp_lock = threading.Lock()
_smtp_started = False
_smtp_bound_port = None
_smtp_controller = None


def start_smtp_server():
    """
    Bind SMTP once per process.
    Port 25 needs root; on Termux we fall through 2525, 2526, … 
    Failures are logged — never crash the HTTP UI.
    """
    global _smtp_started, _smtp_bound_port, _smtp_controller

    if not HAS_AIOSMTPD:
        return

    with _smtp_lock:
        if _smtp_started:
            print(f"[SMTP] Already listening on {_smtp_bound_port} — skip duplicate start")
            return

        handler = CatchAllHandler()
        # Prefer configured ports, then a small free range for dev/Termux
        ports_to_try = []
        for p in (SMTP_PORT, SMTP_FALLBACK_PORT, 2526, 2527, 2528, 8025):
            if p not in ports_to_try:
                ports_to_try.append(p)

        # Local test clients (and some MUAs) can emit base64 / large bodies that
        # trip aiosmtpd's strict RFC 5321 line limit (~998 octets).
        # 1) Patch class attributes on the SMTP implementation.
        # 2) Prefer a Controller subclass that sets server_class (supported on
        #    aiosmtpd 1.4+ without passing forbidden kwargs into SMTP.__init__).
        _controller_cls = Controller
        if AioSMTPServer is not None:
            try:
                AioSMTPServer.line_length_limit = SMTP_LINE_LENGTH_LIMIT
            except Exception:
                pass
            try:
                AioSMTPServer.data_size_limit = SMTP_DATA_SIZE_LIMIT
            except Exception:
                pass
            try:
                import aiosmtpd.smtp as _aiosmtpd_smtp
                _aiosmtpd_smtp.SMTP.line_length_limit = SMTP_LINE_LENGTH_LIMIT
                if hasattr(_aiosmtpd_smtp.SMTP, "data_size_limit"):
                    _aiosmtpd_smtp.SMTP.data_size_limit = SMTP_DATA_SIZE_LIMIT
            except Exception:
                pass

            class _NESS_SMTP(AioSMTPServer):
                line_length_limit = SMTP_LINE_LENGTH_LIMIT
                data_size_limit = SMTP_DATA_SIZE_LIMIT

            class _NESS_Controller(Controller):
                server_class = _NESS_SMTP

            _controller_cls = _NESS_Controller

        last_err = None
        for port in ports_to_try:
            try:
                controller = _controller_cls(
                    handler,
                    hostname=SMTP_HOST,
                    port=port,
                )
                controller.start()
                _smtp_controller = controller
                _smtp_started = True
                _smtp_bound_port = port
                print(f"[SMTP] Listening on {SMTP_HOST}:{port}")
                if port != 25:
                    print(
                        "[SMTP] Non-privileged port. Public MX still expects :25 "
                        "on a VPS (or a forward 25 → this port)."
                    )
                return
            except PermissionError as e:
                last_err = e
                print(
                    f"[SMTP] Permission denied on {SMTP_HOST}:{port} "
                    f"(ports < 1024 need root). Trying next…"
                )
            except OSError as e:
                last_err = e
                print(f"[SMTP] Could not bind {SMTP_HOST}:{port}: {e}. Trying next…")
            except TypeError as e:
                # Incompatible Controller kwargs on exotic builds — retry bare
                last_err = e
                print(f"[SMTP] Controller TypeError on {port}: {e}. Trying next…")
                continue
            except Exception as e:
                last_err = e
                print(f"[SMTP] Unexpected error on {port}: {e}. Trying next…")
                continue

        print(
            f"[SMTP] Disabled — no free port in {ports_to_try}. "
            f"Last error: {last_err}. HTTP UI remains available."
        )



def stop_smtp_server():
    """Stop the process-local SMTP listener cleanly when the WSGI server exits."""
    global _smtp_started, _smtp_bound_port, _smtp_controller
    with _smtp_lock:
        controller = _smtp_controller
        _smtp_controller = None
        _smtp_started = False
        _smtp_bound_port = None
    if controller is not None:
        try:
            controller.stop()
        except Exception as exc:
            print(f"[SMTP] shutdown warning: {type(exc).__name__}")


_runtime_cleanup_started = False
_runtime_cleanup_lock = threading.Lock()

def start_runtime_services(*, require_smtp: bool = True) -> None:
    """Start singleton process services for the production WSGI entry point."""
    global _runtime_cleanup_started
    if require_smtp and not HAS_AIOSMTPD:
        raise RuntimeError("aiosmtpd is required for production TempMail reception")
    start_smtp_server()
    if require_smtp and not _smtp_started:
        raise RuntimeError("SMTP listener failed to bind; refusing production startup")
    if require_smtp:
        configured_port = int(os.environ.get("SMTP_PORT", "25"))
        bound_port = int(_smtp_bound_port or 0)
        forwarded = os.environ.get("NESS_SMTP_EXTERNAL_PORT_FORWARD") == "1"
        if bound_port != configured_port and not (forwarded and bound_port == int(os.environ.get("SMTP_FALLBACK_PORT", "2525"))):
            stop_smtp_server()
            raise RuntimeError("SMTP bound port does not match the configured public ingress")
    with _runtime_cleanup_lock:
        if not _runtime_cleanup_started:
            thread = threading.Thread(
                target=cleanup_expired, name="ness-suite-cleanup", daemon=True
            )
            thread.start()
            _runtime_cleanup_started = True


def cleanup_expired():
    while True:
        conn = None
        try:
            conn = sqlite3.connect(DB_PATH)
            conn.execute("PRAGMA busy_timeout=5000;")
            now = datetime.now(timezone.utc)
            now_iso = now.isoformat()
            conn.execute("DELETE FROM mailboxes WHERE expires_at < ?", (now_iso,))
            # Expire pending checkout intents without deleting their payment
            # evidence. Retain operational rows for 90 days; the permanent
            # payment_intent_ledger mirrors all changes and survives pruning.
            cleanup_payment_intent_records(conn, now=now, retention_days=90)
            # Never prune used_transactions. TXID replay protection is a permanent
            # financial invariant, not a 365-day audit convenience.
            conn.commit()
        except Exception as exc:
            print(f"[CLEANUP] error: {exc}")
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
        try:
            burn_product.cleanup_burn_expired()
            invoice_product.cleanup_invoices_expired()
        except Exception as exc:
            print(f"[BURN] cleanup error: {exc}")
        try:
            from storage import cleanup_expired_storage
            cleanup_expired_storage()
            try:
                from ssh import cleanup_ssh_expired
                cleanup_ssh_expired()
            except Exception as exc:
                print(f"[SSH] cleanup error: {exc}")
        except Exception as _stg_exc:
            print(f"[CLEANUP] storage: {_stg_exc}")
        try:
            voip_product.cleanup_voip_expired()
        except Exception as exc:
            print(f"[VOIP] cleanup error: {exc}")
        try:
            from burn_public_api import process_webhook_outbox
            webhook_stats = process_webhook_outbox(limit=10)
            if webhook_stats.get("claimed") or webhook_stats.get("blocked"):
                print(f"[BURN-API] webhook dispatcher: {webhook_stats}")
        except Exception as exc:
            print(f"[BURN-API] webhook dispatcher warning: {type(exc).__name__}")

        time.sleep(CLEANUP_INTERVAL)

# ==========================================================================
# 6. TEMPLATES & ROUTES
# ==========================================================================

# Pre-serialize tiers for the frontend (safe subset)
def _public_tiers():
    out = {}
    for k, v in TIERS.items():
        out[k] = {
            "id": v["id"],
            "label": v["label"],
            "ttl_minutes": v["ttl_minutes"],
            "max_messages": v["max_messages"],
            "custom_address": v["custom_address"],
            "custom_mode": v["custom_mode"],
            "attachments": v["attachments"],
            "max_attachment_mb": v["max_attachment_mb"],
            "priority": v["priority"],
            "api_access": v["api_access"],
            # The browser receives a paid/free bit only.  Commercial anchors
            # remain server-side; live NCH card prices come from the NCH-only
            # catalogue quote endpoint below.
            "is_paid": float(v.get("price_usdt", "0") or 0) > 0,
            "price_nch": None,
            "badge_class": v["badge_class"],
            "tagline": v["tagline"],
        }
    return out



# ── Open Graph / social cards ───────────────────────────────────────────────
# Images live at static/og/og-<slug>.png (1200×630). Named by product / purpose.

_OG_CATALOG = {
    "home": {
        "title": "NESS SUITE — PrivateNess Network",
        "description": "One connected workspace for PrivateNess Network services, identity, payments and private communication.",
        "image": "og-home.png",
    },
    "tempmail": {
        "title": "NESS TempMail",
        "description": "Sovereign temporary email — disposable inboxes with NCH plans.",
        "image": "og-tempmail.png",
    },
    "burn": {
        "title": "NESS Burn",
        "description": "Ephemeral publish — notes, files, and voice that expire and burn.",
        "image": "og-burn.png",
    },
    "invoice": {
        "title": "NESS Pay — Invoice",
        "description": "Request payment in NESS Coin-hours (NCH).",
        "image": "og-invoice.png",
    },
    "coffee": {
        "title": "NESS Pay — Buy me a coffee",
        "description": "Tips and small support in NESS Coin-hours.",
        "image": "og-coffee.png",
    },
    "fund": {
        "title": "NESS Pay — Fundraiser",
        "description": "Collect toward a goal with NESS Coin-hours.",
        "image": "og-fund.png",
    },
    "other": {
        "title": "NESS Pay — Payment request",
        "description": "Custom NCH payment link on PrivateNess Network.",
        "image": "og-other.png",
    },
    "tips": {
        "title": "NESS Pay — Tips",
        "description": "Support with NESS Coin-hours.",
        "image": "og-tips.png",
    },
    "storage": {
        "title": "NESS Storage",
        "description": "Private encrypted vault on your device — not for sharing.",
        "image": "og-storage.png",
    },
    "wormhole": {
        "title": "NESS Wormhole",
        "description": "Physical possession and offline sealed pairs — client-side tools.",
        "image": "og-wormhole.png",
    },
    "ssh": {
        "title": "EmerSSH (SSH Access)",
        "description": "EmerSSH — manage SSH public keys on Emercoin NVS.",
        "image": "og-suite.png",
    },
    "voip": {
        "title": "NESS Voice",
        "description": "Private, anonymous, pay-per-second voice calls powered by NCH.",
        "image": "og-suite.png",
    },
}


def _hsts_header_value() -> str:
    """Return the configured HSTS header value, or an empty string."""
    if not HSTS_ENABLED or HSTS_MAX_AGE <= 0:
        return ""
    value = f"max-age={int(HSTS_MAX_AGE)}"
    if HSTS_INCLUDE_SUBDOMAINS or HSTS_PRELOAD:
        value += "; includeSubDomains"
    if HSTS_PRELOAD:
        value += "; preload"
    return value


def _request_is_https() -> bool:
    """Trust X-Forwarded-Proto only when the immediate peer is a trusted proxy."""
    try:
        if getattr(request, "is_secure", False):
            return True
        peer = getattr(request, "remote_addr", None) or ""
        if peer in TRUSTED_PROXIES:
            proto = (request.headers.get("X-Forwarded-Proto") or "").split(",", 1)[0].strip().lower()
            return proto == "https"
    except Exception:
        return False
    return False


def _is_loopback_host(host: str) -> bool:
    """Recognize local Host values; never treat an arbitrary Host as canonical."""
    host = (host or "").strip().lower()
    if host.startswith("["):
        name = host[1:host.find("]")] if "]" in host else ""
    elif host.count(":") == 1:
        name = host.rsplit(":", 1)[0]
    else:
        name = host
    return name in ("localhost", "127.0.0.1", "::1")


def _validated_public_origin(value: str, default_scheme: str = "https") -> str:
    """Validate an origin before it is emitted into crawler-visible metadata."""
    raw = str(value or "").strip()
    if not raw or any(ch in raw for ch in "\r\n\t ,\\"):
        return ""
    candidate = raw if "://" in raw else f"{default_scheme}://{raw}"
    try:
        parsed = urlparse(candidate)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
            return ""
        if parsed.username is not None or parsed.password is not None:
            return ""
        if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
            return ""
        port = parsed.port
        host = (parsed.hostname or "").lower().rstrip(".")
        if not host:
            return ""
        # Public metadata may use HTTPS. Plain HTTP is accepted only for
        # loopback development origins; never emit an insecure public OG URL.
        loopback = host in {"localhost", "127.0.0.1", "::1"}
        if parsed.scheme.lower() == "http" and not loopback:
            return ""
        if ":" in host:
            import ipaddress
            try:
                ipaddress.IPv6Address(host)
            except ValueError:
                return ""
            host_for_netloc = f"[{host}]"
        else:
            if not re.fullmatch(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)(?:\.(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?))*", host):
                return ""
            host_for_netloc = host
        netloc = host_for_netloc + (f":{port}" if port is not None else "")
        return f"{parsed.scheme.lower()}://{netloc}"
    except (TypeError, ValueError):
        return ""


def public_base_url() -> str:
    """Prefer PUBLIC_BASE_URL; otherwise derive only from loopback or a trusted TLS proxy."""
    try:
        from config import PUBLIC_BASE_URL as _PBU, TRUSTED_PROXIES as _TRUSTED
        configured = _validated_public_origin(_PBU) if _PBU else ""
        if configured:
            return configured
    except Exception:
        _TRUSTED = {"127.0.0.1", "::1"}
    if HAS_FLASK:
        try:
            from flask import request as _req, has_request_context
            if not has_request_context():
                return ""
            if _is_loopback_host(_req.host):
                return _req.url_root.rstrip("/")
            peer = str(_req.remote_addr or "")
            if peer not in _TRUSTED or not _request_is_https():
                return ""
            # Reverse proxies must overwrite X-Forwarded-Host; the header is
            # trusted only when the immediate peer is explicitly trusted and
            # X-Forwarded-Proto has already passed the HTTPS check.
            forwarded = (_req.headers.get("X-Forwarded-Host") or "").split(",", 1)[0].strip()
            candidate = forwarded or str(_req.host or "")
            return _validated_public_origin(candidate, default_scheme="https")
        except Exception:
            return ""
    return ""


def build_og_meta(slug: str, *, title: str | None = None, description: str | None = None,
                  path: str | None = None) -> dict:
    """Return dict for templates: og_title, og_description, og_image, og_url, og_slug."""
    base = public_base_url()
    key = (slug or "tempmail").strip().lower()
    if key not in _OG_CATALOG:
        key = "tempmail"
    cat = _OG_CATALOG[key]
    img_name = cat["image"]
    image = f"{base}/static/og/{img_name}" if base else f"/static/og/{img_name}"
    url_path = path if path is not None else "/"
    if not url_path.startswith("/"):
        url_path = "/" + url_path
    og_url = f"{base}{url_path}" if base else url_path
    return {
        "og_slug": key,
        "og_title": title or cat["title"],
        "og_description": description or cat["description"],
        "og_image": image,
        "og_url": og_url,
        "og_image_alt": title or cat["title"],
    }


def og_slug_from_path(path: str) -> str:
    p = path or "/"
    if p.rstrip("/") == "/suite":
        return "home"
    if p.startswith("/voip"):
        return "voip"
    if p.startswith("/ssh-access"):
        return "ssh"
    if p.startswith("/burn"):
        return "burn"
    if p.startswith("/storage"):
        return "storage"
    if p.startswith("/wormhole"):
        return "wormhole"
    if p.startswith("/invoice"):
        return "invoice"
    return "tempmail"


@app.route("/suite")
def suite_home():
    if not HAS_FLASK:
        return "NESS SUITE requires Flask", 503
    return render_template("suite.html")


@app.route("/")
def index():
    """Serve the main UI from templates/index.html + static assets."""
    if HAS_FLASK:
        return render_template(
            "index.html",
            domain=DOMAIN,
            pay_address="",
            tiers=_public_tiers(),
        )
    # Stdlib fallback: inject bootstrap constants without Jinja
    html = (Path(__file__).resolve().parent / "templates" / "index.html").read_text(
        encoding="utf-8"
    )
    html = re.sub(
        r"\{\{\s*domain\s*\|\s*tojson\s*\}\}",
        json.dumps(DOMAIN),
        html,
    )
    html = re.sub(
        r"\{\{\s*pay_address\s*\|\s*tojson\s*\}\}",
        json.dumps(""),
        html,
    )
    html = re.sub(
        r"\{\{\s*tiers\s*\|\s*tojson\s*\}\}",
        json.dumps(_public_tiers()),
        html,
    )
    return html


@app.route("/api/status", methods=["GET"])
def api_status():
    explorer_ok, explorer_detail = probe_explorer_cached()
    return jsonify({
        "smtp_enabled": HAS_AIOSMTPD,
        "flask_enabled": HAS_FLASK,
        "domain": DOMAIN,
        "payment_address": None,
        "payment_address_mode": "per_intent_xpub" if NCH_XPUB_ENABLED else "legacy_static_until_xpub_enabled",
        "tiers": _public_tiers(),
        "explorer_ok": explorer_ok,
        "explorer": explorer_detail,
    })


@app.route("/api/catalog/nch-prices", methods=["GET"])
def api_catalog_nch_prices():
    """Return short-lived NCH-only display quotes for approved service catalogues."""
    if not _rate_global("catalog_nch_prices", limit=180, window=60):
        return jsonify({"success": False, "error": "service_busy"}), 503
    if not _rate_ok(_rate_key("catalog_nch_prices"), limit=30, window=60):
        return jsonify({"success": False, "error": "rate_limited"}), 429
    product = str(request.args.get("product") or "").strip().lower()
    allowed = {"mail", "burn", "storage", "ssh", "wormhole", "burn_api", "voip", "ip_privacy", "groups"}
    if product not in allowed:
        return jsonify({"success": False, "error": "catalog_product_invalid"}), 400
    try:
        from catalog_pricing import quote_catalog_prices
        payload = quote_catalog_prices(product)
    except Exception:
        # Customer-facing errors must never contain private commercial anchors
        # or internal oracle details.
        return jsonify({"success": False, "error": "pricing_unavailable"}), 503
    response = jsonify(payload)
    response.headers["Cache-Control"] = "private, max-age=10"
    response.headers["Vary"] = "Cookie"
    return response


# ==========================================================================
# PAYMENT VERIFICATION — PrivateNess / NCH (on-chain, no simulation)
# ==========================================================================

class ExplorerUnavailable(Exception):
    """
    Raised when no PrivateNess explorer endpoint yields usable JSON.

    kind:
      - "offline"       — local network / DNS / unreachable (no HTTP from any host)
      - "explorer_down" — hosts responded but API unusable, or mixed/remote failure
    """

    def __init__(self, message, kind="explorer_down"):
        super().__init__(message)
        self.kind = kind if kind in ("offline", "explorer_down") else "explorer_down"


class PaymentVerificationError(Exception):
    """Raised when a transaction cannot satisfy the payment verification policy."""
    def __init__(self, message, http_status=400, *, code=None, details=None):
        super().__init__(message)
        self.http_status = http_status
        self.code = str(code or "payment_verification_failed")
        self.details = details if isinstance(details, dict) else {}


def _is_connectivity_error(exc):
    """True when the failure looks like local network / DNS, not an HTTP API error."""
    if isinstance(exc, TimeoutError):
        return True
    if isinstance(exc, urllib.error.HTTPError):
        return False
    msg = str(exc).lower()
    # Note: ECONNREFUSED / errno 111 means a host answered with RST — that is
    # explorer_down semantics, not "no internet". Do not classify as offline.
    reasons = (
        "network is unreachable",
        "no route to host",
        "name or service not known",
        "no address associated",
        "temporary failure in name resolution",
        "nodename nor servname",
        "failed to resolve",
        "getaddrinfo",
        "dns",
        "errno 7",
        "errno -2",
        "errno -3",
        "errno 101",
        "errno 51",
        "errno 8",
        "gaierror",
        "timed out",
        "timeout",
        "offline",
        "network unreachable",
        "connectivity",
    )
    return any(r in msg for r in reasons)


def _normalize_txid(tx_hash):
    """Normalize the 32-byte Skycoin/Fiber transaction hash representation."""
    value = (tx_hash or "").strip().lower()
    if value.startswith("0x"):
        value = value[2:]
    return value


def _is_plausible_txid(tx_hash):
    """Skycoin/Fiber transaction IDs are exactly 32 bytes encoded as hex."""
    value = _normalize_txid(tx_hash)
    return len(value) == 64 and bool(re.fullmatch(r"[0-9a-f]{64}", value))


def _claim_tx(
    db, txid: str, product: str, amount_nch=None, ref_id=None, *,
    intent_id=None, block_seq=None, block_hash=None, confirmations=None,
) -> bool:
    """
    Atomically bind one chain TXID to one product/payment intent.

    A failed provisioning attempt may be retried only by the exact same
    product+intent+TXID tuple after its ledger state has explicitly been set
    to ``provisioning_failed``. Every other reuse is rejected.
    The caller owns the surrounding SQLite transaction and must commit the
    entitlement and claim together.
    """
    txid = _normalize_txid(txid)
    product = str(product or "").strip().lower()
    intent_id = str(intent_id or "").strip() or None
    allowed_products = {"mail", "burn", "burn_api", "invoice", "wormhole", "storage", "ssh", "voip"}
    if not _is_plausible_txid(txid) or product not in allowed_products or not intent_id:
        return False
    try:
        amount_nch = _strict_nonnegative_int(amount_nch, "claimed NCH amount")
        block_seq = _strict_nonnegative_int(block_seq, "claimed block sequence")
        confirmations = _strict_nonnegative_int(confirmations, "claimed confirmations")
    except (TypeError, ValueError):
        return False
    block_hash = str(block_hash or "").strip().lower()
    if amount_nch < 1 or block_seq < 1 or confirmations < 1 or not re.fullmatch(r"[0-9a-f]{64}", block_hash):
        return False
    now = datetime.now(timezone.utc).isoformat()
    try:
        if intent_id:
            # A failed Storage provisioning retry must claim the failed state
            # atomically. A read-then-return would let two concurrent retries
            # both pass and provision twice.
            retry = db.execute(
                """UPDATE used_transactions
                   SET state='provisioning', block_seq=?, block_hash=?, confirmations=?
                   WHERE tx_hash=? AND product=? AND intent_id=?
                     AND state='provisioning_failed'""",
                (block_seq, block_hash, confirmations, txid, product, intent_id),
            )
            if retry.rowcount == 1:
                return True

        db.execute(
            """INSERT INTO used_transactions
               (tx_hash, product, ref_id, amount_nch, used_at, intent_id, state,
                block_seq, block_hash, confirmations)
               VALUES (?, ?, ?, ?, ?, ?, 'consumed', ?, ?, ?)""",
            (txid, product, ref_id, amount_nch, now, intent_id,
             block_seq, block_hash, confirmations),
        )
        return True
    except sqlite3.IntegrityError:
        return False
    except Exception as exc:
        print(f"[PAY] claim_tx unexpected error for {txid[:16]}…: {exc}")
        return False


def _payment_intent_verification_policy(db, intent, *, product: str) -> tuple[bool, bool]:
    """Return (eligible, late_xpub_authorized) for one immutable payment intent.

    Normal live requests keep the configured transaction-age window. Only an
    expired xPub intent whose operational row, permanent ledger, allocator and
    wallet registry still match may use late recovery. Shared/static addresses
    never bypass the age window.
    """
    if intent is None:
        return False, False
    try:
        state = str(intent["status"] or "").strip().lower()
    except (KeyError, IndexError, TypeError):
        return False, False
    if state == "pending" and payment_intent_is_live(intent):
        return True, False
    late = payment_intent_late_xpub_recovery_allowed(db, intent, product=product)
    return bool(late), bool(late)


def _persist_verified_payment_address_credit(
    db, *, intent, tx_hash: str, chain: dict, product: str,
    plan: str | None = None, fulfillment_reference: str | None = None,
    address_source: str | None = None,
):
    """Durably record a verified inbound address credit before entitlement work.

    This is a small payment-settlement saga boundary: canonical chain proof and
    the immutable intent are committed to the append-only address-credit ledger
    first. The service entitlement and global TXID consumption follow in their
    own transaction. If provisioning then fails, the financial receipt remains
    durable and an exact same-intent/same-TXID retry can finish fulfillment.
    The receipt's UNIQUE TXID and intent constraints prevent cross-intent reuse.
    """
    if db.in_transaction:
        raise RuntimeError("Address-credit receipt must be committed before entitlement transaction")
    product = str(product or "").strip().lower()
    intent_id = str(intent["intent_id"] if intent is not None else "")
    if not product or not intent_id or not isinstance(chain, dict):
        raise PaymentIntentError("Incomplete verified payment receipt request")

    try:
        db.execute("BEGIN IMMEDIATE")
        current = db.execute(
            "SELECT * FROM payment_intents WHERE intent_id=? AND product=?",
            (intent_id, product),
        ).fetchone()
        if not _payment_intent_snapshot_unchanged(current, intent):
            raise PaymentIntentError("Payment intent changed before address credit", code="payment_credit_intent_changed")
        if current["status"] not in ("pending", "expired") or str(current["tx_hash"] or "").strip():
            raise PaymentIntentError("Payment intent is not available for address credit", code="payment_credit_intent_not_pending")
        allowed, late_xpub = _payment_intent_verification_policy(db, current, product=product)
        if not allowed or (bool(chain.get("late_xpub_recovery")) and not late_xpub):
            raise PaymentIntentError("Payment intent is not eligible for verified address credit", code="payment_credit_recovery_denied")
        if _tx_already_used(db, tx_hash, product=product, intent_id=intent_id):
            raise PaymentIntentError("Transaction is already bound to another payment", code="payment_credit_txid_replayed")
        record_payment_address_credit(
            db, intent=current, tx_hash=tx_hash, chain=chain,
            product=product, plan=plan, fulfillment_reference=fulfillment_reference,
            address_source=address_source,
        )
        db.commit()
        return dict(current)
    except Exception:
        db.rollback()
        raise


def _payment_intent_snapshot_unchanged(current, original) -> bool:
    """Compare every immutable field that influenced chain verification."""
    if current is None or original is None:
        return False
    fields = (
        "intent_id", "product", "plan", "amount_nch", "pay_address",
        "created_at", "expires_at", "address_source", "wallet_id",
        "derivation_branch", "derivation_index", "chain_genesis_hash",
    )
    try:
        for field in fields:
            if str(current[field] if current[field] is not None else "") != str(original[field] if original[field] is not None else ""):
                return False
    except (KeyError, IndexError, TypeError):
        return False
    return True


def _tx_already_used(db, txid: str, *, product=None, intent_id=None) -> bool:
    """Check the permanent suite ledger, allowing only an exact failed-intent retry."""
    txid = _normalize_txid(txid)
    if not _is_plausible_txid(txid):
        return True
    product = str(product or "").strip().lower() or None
    intent_id = str(intent_id or "").strip() or None

    row = db.execute(
        "SELECT tx_hash, product, intent_id, state FROM used_transactions WHERE tx_hash=?",
        (txid,),
    ).fetchone()
    if row:
        return not bool(
            product and intent_id
            and row["product"] == product
            and row["intent_id"] == intent_id
            and row["state"] == "provisioning_failed"
        )

    # A durable address receipt is also a permanent TXID reservation. It may be
    # replayed only by the exact same product+intent pair to finish provisioning.
    try:
        credit = db.execute(
            "SELECT tx_hash,product,intent_id FROM payment_address_credits WHERE tx_hash=?",
            (txid,),
        ).fetchone()
    except sqlite3.OperationalError:
        credit = None
    if credit:
        return not bool(product and intent_id and credit["product"] == product and credit["intent_id"] == intent_id)
    if intent_id:
        try:
            credit_by_intent = db.execute(
                "SELECT tx_hash,product,intent_id FROM payment_address_credits WHERE intent_id=?",
                (intent_id,),
            ).fetchone()
        except sqlite3.OperationalError:
            credit_by_intent = None
        if credit_by_intent and not (credit_by_intent["tx_hash"] == txid and credit_by_intent["product"] == product):
            return True

    if intent_id:
        other = db.execute(
            "SELECT 1 FROM used_transactions WHERE intent_id=?", (intent_id,)
        ).fetchone()
        if other:
            return True

    # Legacy product tables remain a defence-in-depth migration bridge. The
    # permanent used_transactions primary key is the authoritative arbiter.
    for sql in (
        "SELECT 1 FROM subscriptions WHERE transaction_hash = ?",
        "SELECT 1 FROM burn_drops WHERE transaction_hash = ?",
        "SELECT 1 FROM burn_api_payments WHERE tx_hash = ?",
        "SELECT 1 FROM invoices WHERE tx_hash = ?",
        "SELECT 1 FROM wormhole_licenses WHERE tx_hash = ?",
        "SELECT 1 FROM storage_objects WHERE transaction_hash = ?",
        "SELECT 1 FROM ssh_licenses WHERE tx_hash = ?",
        "SELECT 1 FROM voip_ledger WHERE tx_hash = ?",
        "SELECT 1 FROM voip_payment_intents WHERE tx_hash = ?",
    ):
        try:
            if db.execute(sql, (txid,)).fetchone():
                return True
        except sqlite3.OperationalError as exc:
            # Some product tables are created lazily by their module. Do not
            # hide arbitrary SQL failures.
            if "no such table" not in str(exc).lower():
                raise
    return False

_NODE_API_PATHS = {
    "/api/health": "/api/v1/health",
    "/api/transaction": "/api/v1/transaction",
    "/api/block": "/api/v1/block",
}


def _url_origin_and_path(value):
    """Return a strict normalized origin/path pair for redirect validation."""
    try:
        parsed = urllib.parse.urlsplit(str(value or ""))
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
            raise ValueError
        if parsed.username is not None or parsed.password is not None:
            raise ValueError
        port = parsed.port
        host = parsed.hostname.lower()
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        origin = f"{parsed.scheme.lower()}://{host}" + (f":{port}" if port is not None else "")
        return origin, parsed.path or "/", parsed.query
    except (TypeError, ValueError) as exc:
        raise PaymentVerificationError("Malformed chain API response URL", http_status=503) from exc


def _explorer_get(path, query=None, *, base_url=None):
    """Read a Fiber API from the preferred PrivateNess node or public explorers.

    NCH_NODE_URL is an optional preferred remote PrivateNess Fiber API, not a
    requirement to run a local daemon. When it is unavailable or does not expose
    the direct-node API, configured public Explorer mirrors are tried in order.
    Once a transaction source is selected, callers pass ``base_url`` so every
    subsequent proof (health, genesis, block, head) remains pinned to that one
    source; a verification never mixes data from different servers.
    """
    qs = ("?" + urllib.parse.urlencode(query)) if query else ""
    last_err = None
    saw_404 = False
    http_404_count = 0
    network_failures = 0
    total_failures = 0

    sources = []
    if NCH_NODE_URL:
        sources.append((NCH_NODE_URL, True))
    sources.extend((url, False) for url in NESS_EXPLORER_URLS if url and url != NCH_NODE_URL)

    if base_url is not None:
        match = next((item for item in sources if item[0] == base_url), None)
        if match is None:
            raise PaymentVerificationError("Untrusted explorer or chain API base URL", http_status=503)
        bases = [match]
    else:
        bases = sources

    if not bases:
        raise PaymentVerificationError("No NCH node or public explorer endpoint is configured", http_status=503)
    if path not in _NODE_API_PATHS:
        raise PaymentVerificationError("Unsupported Fiber API path", http_status=503)

    for base, direct_node_mode in bases:
        api_path = _NODE_API_PATHS[path] if direct_node_mode else path
        url = f"{base}{api_path}{qs}"
        try:
            req = urllib.request.Request(
                url,
                headers={
                    "Accept": "application/json",
                    "User-Agent": "NESS-Suite/1.0 (+payment-verify)",
                },
                method="GET",
            )
            with urllib.request.urlopen(req, timeout=EXPLORER_TIMEOUT_SEC) as resp:
                final_url = resp.geturl() if callable(getattr(resp, "geturl", None)) else url
                requested_origin, requested_path, requested_query = _url_origin_and_path(url)
                final_origin, final_path, final_query = _url_origin_and_path(final_url)
                if (final_origin != requested_origin or final_path != requested_path
                        or final_query != requested_query):
                    # A redirect is a trust-boundary violation, not a failover hint.
                    raise PaymentVerificationError(
                        "Chain API redirected outside the pinned origin or endpoint",
                        http_status=503,
                    )
                if resp.status != 200:
                    total_failures += 1
                    last_err = f"HTTP {resp.status} from {base}"
                    continue
                raw = resp.read()
                try:
                    payload = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    total_failures += 1
                    last_err = f"Invalid JSON from {base}"
                    continue
                if not isinstance(payload, dict):
                    total_failures += 1
                    last_err = f"Non-object JSON response from {base}"
                    continue
                return payload, base
        except urllib.error.HTTPError as exc:
            total_failures += 1
            if exc.code == 404:
                saw_404 = True
                http_404_count += 1
            last_err = f"HTTP {exc.code} from {base}"
            # Fail over only while selecting a source. A base_url call is pinned.
            continue
        except urllib.error.URLError as exc:
            total_failures += 1
            network_failures += 1
            last_err = f"{base}: {exc.reason}"
            continue
        except (TimeoutError, OSError) as exc:
            total_failures += 1
            network_failures += 1
            last_err = f"{base}: {type(exc).__name__}"
            continue

    if saw_404 and http_404_count == len(bases):
        if base_url is not None and path != "/api/transaction":
            raise PaymentVerificationError(
                f"Required explorer endpoint {path} is unavailable on the transaction's source node",
                http_status=503,
            )
        raise PaymentVerificationError(
            "Transaction not found on configured PrivateNess sources",
            http_status=404,
            code="transaction_not_found",
        )
    if network_failures > 0 and network_failures == total_failures:
        raise ExplorerUnavailable(
            last_err or "No network path to PrivateNess node or public explorers",
            kind="offline",
        )
    raise ExplorerUnavailable(
        last_err or "All configured PrivateNess chain sources are unavailable or incompatible",
        kind="explorer_down",
    )


_probe_cache = {"at": 0.0, "ok": False, "detail": {}, "in_flight": False}
_probe_lock = threading.Lock()
PROBE_CACHE_TTL = 20  # seconds


def probe_explorer():
    """
    Lightweight health check (uncached).
    Returns (ok: bool, detail: dict).
    detail may include connectivity: "offline" | "explorer_down".
    """
    try:
        data, base = _explorer_get("/api/health")
        fiber = data.get("fiber") or {}
        return True, {
            "url": base,
            "mode": "direct-node" if NCH_NODE_URL else "public-explorer",
            "coin": fiber.get("display_name") or fiber.get("name") or data.get("coin"),
            "ticker": fiber.get("ticker"),
            "hours_ticker": fiber.get("coin_hours_ticker") or "NCH",
            "head_seq": (data.get("blockchain") or {}).get("head", {}).get("seq"),
            "connectivity": "ok",
        }
    except ExplorerUnavailable as e:
        return False, {
            "error": str(e),
            "connectivity": getattr(e, "kind", "explorer_down"),
        }
    except (PaymentVerificationError, Exception) as e:
        return False, {"error": str(e), "connectivity": "explorer_down"}


def probe_explorer_cached():
    now = time.time()
    with _probe_lock:
        if now - _probe_cache["at"] < PROBE_CACHE_TTL:
            return _probe_cache["ok"], _probe_cache["detail"]
        if _probe_cache.get("in_flight"):
            return _probe_cache["ok"], _probe_cache["detail"]
        _probe_cache["in_flight"] = True
    try:
        ok, detail = probe_explorer()
    except Exception as exc:
        ok, detail = False, {"error": str(exc)}
    with _probe_lock:
        _probe_cache.update({
            "at": time.time(),
            "ok": ok,
            "detail": detail,
            "in_flight": False,
        })
    return ok, detail



# ── Rate limit: trusted client IP, in-process fixed windows (single-node) ─
_rate_buckets = {}
_rate_lock = threading.Lock()
_DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9_\-]{16,64}$")
def _client_ip():
    """
    Client IP for rate-limiting.
    - Works with Flask and the stdlib MiniApp shim (no remote_addr attribute).
    - X-Forwarded-For is only trusted when peer is in TRUSTED_PROXIES.
    """
    peer = getattr(request, "remote_addr", None) or "unknown"
    if peer in TRUSTED_PROXIES:
        fwd = (request.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
        if fwd and re.fullmatch(r"[0-9a-fA-F\.:]{3,45}", fwd):
            return fwd
    return peer


def _client_device_id():
    """
    Opaque device identifier from the browser (localStorage → header).
    Missing / malformed → 'anon' (still rate-limited together with IP).
    """
    raw = (request.headers.get("X-Device-Id") or "").strip()
    if not raw or not _DEVICE_ID_RE.fullmatch(raw):
        return "anon"
    return raw


def _rate_key(action):
    """Rate-limit key: action + IP only (device ID is client-controlled)."""
    return f"{action}:{_client_ip()}"


def _owner_key(kind="inv"):
    """Stable resource owner id: device only (survives IP change & process restart).

    Rate limits use _rate_key (trusted client IP only). Ownership of invoices/drops
    must not include IP or process memory — only the browser device id.
    """
    return f"{kind}:{_client_device_id()}"


def _rate_global(action, limit=100, window=60):
    """Process-wide fixed-window bucket across clients; bounds single-node bursts."""
    return _rate_ok(f"global:{action}", limit=limit, window=window)


def _rate_ok(key, limit=10, window=60):

    """Thread-safe in-process fixed-window request counter."""
    now = time.time()
    with _rate_lock:
        count, reset = _rate_buckets.get(key, (0, now + window))
        if now > reset:
            count, reset = 0, now + window
        count += 1
        _rate_buckets[key] = (count, reset)
        if len(_rate_buckets) > 8000:
            dead = [k for k, (_, r) in _rate_buckets.items() if now > r]
            for k in dead[:2000]:
                _rate_buckets.pop(k, None)
        return count <= limit


def _safe_plan_id(raw):
    """Whitelist plan identifiers — never interpolate client strings into SQL."""
    pid = (raw or "").strip().lower()
    return pid if pid in TIERS else None


def _safe_int(raw, default=0, minimum=None, maximum=None):
    try:
        n = int(raw)
    except (TypeError, ValueError):
        return default
    if minimum is not None:
        n = max(minimum, n)
    if maximum is not None:
        n = min(maximum, n)
    return n


def _new_public_token():
    # ~144 bits URL-safe; not enumerable
    return secrets.token_urlsafe(18)


def _mailbox_by_token(db, token):
    """Resolve mailbox by opaque token. Returns row or None."""
    token = (token or "").strip()
    if not token or len(token) < 16 or len(token) > 64:
        return None
    if not re.fullmatch(r"[A-Za-z0-9_\-]+", token):
        return None
    return db.execute(
        "SELECT * FROM mailboxes WHERE public_token = ?", (token,)
    ).fetchone()


def fetch_transaction(tx_hash):
    """Fetch the standard Skycoin/Fiber transaction record from the explorer.

    The standard response includes the complete status flags (including
    ``unknown``) and the transaction outputs needed for settlement. The
    upstream verbose response omits ``status.unknown`` on documented builds
    while adding larger input/output detail that this verifier does not need.
    Keep the request small and the status contract explicit.
    """
    txid = _normalize_txid(tx_hash)
    data, base = _explorer_get("/api/transaction", {"txid": txid})
    if not isinstance(data, dict):
        raise PaymentVerificationError("Explorer returned a malformed transaction payload", http_status=503)
    return data, base


def fetch_chain_head(explorer_base=None):
    """Return the canonical chain head from the same explorer as the transaction."""
    data, base = _explorer_get("/api/health", base_url=explorer_base)
    try:
        head = data["blockchain"]["head"]
        seq = _strict_nonnegative_int(head.get("seq"), "chain head sequence")
        block_hash = str(head.get("block_hash") or "").lower()
    except (KeyError, TypeError, AttributeError, ValueError) as exc:
        raise PaymentVerificationError("Explorer returned malformed blockchain head metadata", http_status=503) from exc
    if not re.fullmatch(r"[0-9a-f]{64}", block_hash):
        raise PaymentVerificationError("Explorer returned an invalid chain head hash", http_status=503)
    return {"seq": seq, "block_hash": block_hash, "explorer": base}


def fetch_block(block_seq, explorer_base=None):
    """Fetch a block with transaction IDs from the transaction's source explorer."""
    # The canonical-inclusion verifier only needs the standard block header
    # and body.txns list. The non-verbose Fiber response is smaller and has the
    # stable documented shape; verbose mode adds unnecessary transaction data.
    data, base = _explorer_get(
        "/api/block", {"seq": int(block_seq)}, base_url=explorer_base
    )
    if not isinstance(data, dict):
        raise PaymentVerificationError("Explorer returned a malformed block payload", http_status=503)
    return data, base


def _strict_nonnegative_int(value, label):
    """Parse integer JSON/API values without float truncation or bool coercion."""
    if isinstance(value, bool):
        raise ValueError(f"Invalid {label}")
    if isinstance(value, int):
        result = value
    elif isinstance(value, str) and re.fullmatch(r"[0-9]+", value.strip()):
        result = int(value.strip())
    else:
        raise ValueError(f"Invalid {label}")
    if result < 0:
        raise ValueError(f"Invalid {label}")
    return result


def _tx_record(payload):
    """Return normalized transaction object while preserving Skycoin response variants."""
    if not isinstance(payload, dict):
        raise PaymentVerificationError("Malformed transaction response", http_status=503)
    txn = payload.get("txn") or payload.get("transaction")
    if not isinstance(txn, dict):
        raise PaymentVerificationError("Transaction payload is missing its transaction object", http_status=503)
    if isinstance(txn.get("txn"), dict):
        txn = txn["txn"]
    return txn


def _extract_asset_outputs(tx_payload, asset_code="FIBER_COIN_HOURS"):
    """Normalize one Fiber asset field without confusing coins and coin-hours."""
    spec = get_fiber_asset(asset_code)
    txn = _tx_record(tx_payload)
    raw_outs = txn.get("outputs")
    if not isinstance(raw_outs, list) or not raw_outs:
        raise PaymentVerificationError("Transaction has no readable outputs", http_status=400)
    outputs = []
    for pos, output in enumerate(raw_outs):
        if not isinstance(output, dict):
            raise PaymentVerificationError(f"Malformed transaction output at position {pos}", http_status=503)
        dst = output.get("dst") or output.get("address")
        if not isinstance(dst, str) or not dst.strip():
            raise PaymentVerificationError(f"Output {pos} has no valid destination address", http_status=503)
        try:
            amount_atomic = spec.parse_output(output.get(spec.output_field))
        except ValueError as exc:
            raise PaymentVerificationError(f"Invalid output {pos} {spec.output_field} amount", http_status=503) from exc
        item = {"dst": dst.strip(), "asset_code": spec.code, "amount_atomic": amount_atomic}
        if spec.output_field == "hours":
            item["hours"] = amount_atomic
        else:
            item["coins_atomic"] = amount_atomic
            item["coins"] = spec.format_atomic(amount_atomic)
        outputs.append(item)
    return outputs


def _extract_outputs(tx_payload):
    """Backward-compatible NCH output normalizer used by legacy callers."""
    return [
        {"dst": item["dst"], "hours": item["amount_atomic"]}
        for item in _extract_asset_outputs(tx_payload, "FIBER_COIN_HOURS")
    ]


def _verify_tx_identity(payload, requested_txid):
    txn = _tx_record(payload)
    returned = str(txn.get("txid") or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", returned) or returned != requested_txid:
        raise PaymentVerificationError("Explorer transaction ID does not match the requested TXID", http_status=503)
    return txn


def _tx_status(payload):
    """Parse both documented Fiber transaction-status response variants.

    Standard responses contain ``confirmed``, ``unconfirmed`` and
    ``unknown``. The upstream ``verbose=1`` response omits ``unknown`` while
    retaining the two mutually exclusive state flags. When that field is
    absent, its state is inferred only from an unambiguous confirmed or
    unconfirmed flag pair; missing/ambiguous metadata still fails closed.
    """
    status = payload.get("status")
    if not isinstance(status, dict):
        raise PaymentVerificationError("Explorer omitted transaction confirmation status", http_status=503)

    def _bool_flag(value, label):
        if value is True:
            return True
        if value is False:
            return False
        # A few Fiber builds serialize booleans as JSON integers. Strings,
        # floats and arbitrary truthy values are deliberately not accepted.
        if type(value) is int and value == 1:
            return True
        if type(value) is int and value == 0:
            return False
        raise ValueError(f"invalid {label} status flag")

    try:
        confirmed = _bool_flag(status.get("confirmed"), "confirmed")
        unconfirmed = _bool_flag(status.get("unconfirmed"), "unconfirmed")
    except ValueError as exc:
        raise PaymentVerificationError(
            "Explorer returned missing or invalid confirmed/unconfirmed status flags",
            http_status=503,
        ) from exc

    if confirmed and unconfirmed:
        raise PaymentVerificationError(
            "Explorer returned contradictory confirmed and unconfirmed status flags",
            http_status=503,
        )

    if "unknown" in status:
        try:
            unknown = _bool_flag(status.get("unknown"), "unknown")
        except ValueError as exc:
            raise PaymentVerificationError(
                "Explorer returned an invalid unknown transaction-status flag",
                http_status=503,
            ) from exc
        if unknown and (confirmed or unconfirmed):
            raise PaymentVerificationError(
                "Explorer returned contradictory unknown and transaction-status flags",
                http_status=503,
            )
    else:
        # The documented verbose response omits `unknown`. Its omission is
        # safe to interpret only when one of the two explicit state flags is
        # true. Both false means the transaction is not known to this source.
        unknown = not confirmed and not unconfirmed

    if unknown:
        raise PaymentVerificationError(
            "Explorer cannot determine this transaction's chain status",
            http_status=402,
            code="transaction_status_unavailable",
        )
    if unconfirmed:
        raise PaymentVerificationError(
            "Transaction is not confirmed in a canonical block",
            http_status=402,
            code="transaction_unconfirmed",
        )
    if not confirmed:
        # An explicit unknown=false combined with both state flags false is
        # internally inconsistent; do not treat it as a payable transaction.
        raise PaymentVerificationError(
            "Explorer returned an indeterminate transaction-status combination",
            http_status=503,
        )

    try:
        confirmations = _strict_nonnegative_int(status.get("height"), "transaction confirmations")
        block_seq = _strict_nonnegative_int(status.get("block_seq"), "transaction block sequence")
    except ValueError as exc:
        raise PaymentVerificationError(
            "Explorer returned invalid confirmation depth or inclusion block metadata",
            http_status=503,
        ) from exc
    if confirmations < 1 or block_seq < 1:
        raise PaymentVerificationError(
            "Explorer marked a transaction confirmed without valid inclusion metadata",
            http_status=503,
        )
    return confirmations, block_seq


def _verify_canonical_inclusion(txid, block_seq, explorer_base):
    """Verify inclusion and a stable same-node chain snapshot; fail closed on reorgs."""
    head_before = fetch_chain_head(explorer_base)
    if head_before["seq"] < block_seq:
        raise PaymentVerificationError("Explorer chain head is behind the transaction inclusion block", http_status=503)

    block_data, block_explorer = fetch_block(block_seq, explorer_base)

    def _block_identity(data):
        if not isinstance(data, dict):
            raise PaymentVerificationError("Explorer returned malformed block data", http_status=503)
        header = data.get("header")
        body = data.get("body")
        if not isinstance(header, dict) or not isinstance(body, dict):
            raise PaymentVerificationError("Explorer returned incomplete block data", http_status=503)
        try:
            seq = _strict_nonnegative_int(header.get("seq"), "block sequence")
        except ValueError as exc:
            raise PaymentVerificationError("Explorer returned invalid block sequence", http_status=503) from exc
        block_hash = str(header.get("block_hash") or "").strip().lower()
        try:
            block_timestamp = _strict_nonnegative_int(header.get("timestamp"), "block timestamp")
        except ValueError as exc:
            raise PaymentVerificationError("Explorer returned invalid block timestamp", http_status=503) from exc
        if seq != block_seq or not re.fullmatch(r"[0-9a-f]{64}", block_hash) or block_timestamp <= 0:
            raise PaymentVerificationError("Explorer block does not match the transaction inclusion reference", http_status=503)
        txns = body.get("txns")
        if not isinstance(txns, list):
            raise PaymentVerificationError("Explorer block is missing its transaction list", http_status=503)
        included = any(
            isinstance(item, dict) and str(item.get("txid") or "").strip().lower() == txid
            for item in txns
        )
        if not included:
            raise PaymentVerificationError(
                "Transaction is not present in the reported inclusion block",
                http_status=402,
                code="transaction_inclusion_pending",
            )
        return block_hash, block_timestamp

    block_hash, block_timestamp = _block_identity(block_data)
    head_middle = fetch_chain_head(explorer_base)
    block_check, _ = fetch_block(block_seq, explorer_base)
    if _block_identity(block_check) != (block_hash, block_timestamp):
        raise PaymentVerificationError("Transaction inclusion block changed during verification (possible reorganization)", http_status=503)
    head_after = fetch_chain_head(explorer_base)

    # A chain head must not move backwards; if its sequence is unchanged, its
    # hash must be unchanged. The inclusion block is independently re-read.
    for earlier, later in ((head_before, head_middle), (head_middle, head_after)):
        if later["seq"] < earlier["seq"] or (
            later["seq"] == earlier["seq"] and later["block_hash"] != earlier["block_hash"]
        ):
            raise PaymentVerificationError("Explorer chain head changed inconsistently during verification", http_status=503)
    if head_after["seq"] < block_seq:
        raise PaymentVerificationError("Explorer chain head is behind the transaction inclusion block", http_status=503)
    confirmations = head_after["seq"] - block_seq + 1
    return {
        "block_seq": block_seq,
        "block_hash": block_hash,
        "block_timestamp": block_timestamp,
        "head_seq": head_after["seq"],
        "head_hash": head_after["block_hash"],
        "confirmations": confirmations,
        "explorer": head_after["explorer"] or block_explorer,
    }



def _iso8601_unix_timestamp(value, label):
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return int(parsed.astimezone(timezone.utc).timestamp())
    except (TypeError, ValueError, OverflowError) as exc:
        raise PaymentVerificationError(f"Invalid server-side {label}", http_status=500) from exc

_NO_INTENT_CHAIN_BINDING = object()


def verify_nch_chain_identity(chain_base, expected_chain_genesis_hash=_NO_INTENT_CHAIN_BINDING):
    """Return source-bound Fiber payment context without static chain recognition.

    The transaction source selected by ``fetch_transaction`` is authoritative.
    This function deliberately performs no health/genesis/name/ticker lookup in
    source-bound mode. The verifier subsequently proves the TXID, canonical
    block inclusion, stable chain head, exact receiving address, asset field,
    amount and confirmation depth against this same source. This avoids
    rejecting a compatible Skycoin/Fiber wallet merely because display names,
    tickers or genesis hashes differ from a historical PrivateNess pin.

    Runtime configuration retires the legacy ``strict-genesis`` dotenv override.
    The alternate branch remains only to preserve isolated legacy-unit-test coverage.
    """
    if NCH_PAYMENT_CHAIN_IDENTITY_MODE != "strict-genesis":
        base = str(chain_base or "").rstrip("/")
        if not base:
            raise PaymentVerificationError("Selected Fiber payment source is missing", http_status=503)
        return {
            "genesis_hash": "",
            "coin_name": "",
            "ticker": "",
            "hours_ticker": "",
            "node_url": base,
            "chain_source_url": base,
            "chain_source_mode": "direct-node" if base == NCH_NODE_URL and NCH_NODE_URL else "public-explorer",
            "identity_mode": "source-bound",
        }

    configured_hash = str(NCH_CHAIN_GENESIS_HASH or "").strip().lower()
    if configured_hash and not re.fullmatch(r"[0-9a-f]{64}", configured_hash):
        raise PaymentVerificationError(
            "NCH_CHAIN_GENESIS_HASH must be empty or an exact 64-character genesis hash",
            http_status=503,
        )
    if expected_chain_genesis_hash is _NO_INTENT_CHAIN_BINDING:
        # Compatibility for direct/internal verification calls with an explicit
        # deployment pin. Product settlements always supply their intent snapshot.
        pinned_hash = configured_hash
    else:
        intent_hash = str(expected_chain_genesis_hash or "").strip().lower()
        if not re.fullmatch(r"[0-9a-f]{64}", intent_hash):
            raise PaymentVerificationError(
                "Payment intent is not bound to a valid blockchain genesis identity; create a new intent",
                http_status=409,
            )
        if configured_hash and intent_hash != configured_hash:
            raise PaymentVerificationError(
                "Payment intent belongs to a different blockchain than the configured genesis pin",
                http_status=409,
            )
        pinned_hash = intent_hash
    if not re.fullmatch(r"[0-9a-f]{64}", pinned_hash):
        raise PaymentVerificationError(
            "NCH_CHAIN_GENESIS_HASH or a verified payment-intent genesis pin is required",
            http_status=503,
        )

    health, health_base = _explorer_get("/api/health", base_url=chain_base)
    if health_base != chain_base or not isinstance(health, dict):
        raise PaymentVerificationError("Chain health response did not come from the transaction source node", http_status=503)
    fiber = health.get("fiber") if isinstance(health.get("fiber"), dict) else {}
    coin_name = str(fiber.get("name") or fiber.get("display_name") or health.get("coin") or "").strip().lower()
    ticker = str(fiber.get("ticker") or "").strip().upper()
    hours_ticker = str(fiber.get("coin_hours_ticker") or "").strip().upper()
    if not coin_name or not ticker or not hours_ticker:
        raise PaymentVerificationError("Selected Fiber node omitted its coin identity metadata", http_status=503)
    if NCH_CHAIN_EXPECTED_COIN_NAME and coin_name != NCH_CHAIN_EXPECTED_COIN_NAME:
        raise PaymentVerificationError("Selected node coin name does not match NCH_CHAIN_EXPECTED_COIN_NAME", http_status=503)
    if NCH_CHAIN_EXPECTED_TICKER and ticker != NCH_CHAIN_EXPECTED_TICKER:
        raise PaymentVerificationError("Selected node ticker does not match NCH_CHAIN_EXPECTED_TICKER", http_status=503)
    if NCH_CHAIN_EXPECTED_HOURS_TICKER and hours_ticker != NCH_CHAIN_EXPECTED_HOURS_TICKER:
        raise PaymentVerificationError("Selected node coin-hours ticker does not match NCH_CHAIN_EXPECTED_HOURS_TICKER", http_status=503)

    genesis_payload, genesis_base = fetch_block(0, chain_base)
    if genesis_base != chain_base or not isinstance(genesis_payload, dict):
        raise PaymentVerificationError("Could not read genesis block from the transaction source node", http_status=503)
    header = genesis_payload.get("header")
    if not isinstance(header, dict):
        header = ((genesis_payload.get("block") or {}).get("header")
                  if isinstance(genesis_payload.get("block"), dict) else None)
    if not isinstance(header, dict):
        raise PaymentVerificationError("Selected node returned a malformed genesis block", http_status=503)
    try:
        genesis_seq = _strict_nonnegative_int(header.get("seq"), "genesis sequence")
    except ValueError as exc:
        raise PaymentVerificationError("Selected node returned an invalid genesis sequence", http_status=503) from exc
    actual_hash = str(header.get("block_hash") or "").strip().lower()
    if genesis_seq != 0 or not re.fullmatch(r"[0-9a-f]{64}", actual_hash):
        raise PaymentVerificationError("Selected node returned an invalid sequence-0 genesis block", http_status=503)
    if actual_hash != pinned_hash:
        raise PaymentVerificationError("Selected Fiber source genesis hash does not match this payment intent's pinned chain", http_status=503)
    return {
        "genesis_hash": actual_hash,
        "coin_name": coin_name,
        "ticker": ticker,
        "hours_ticker": hours_ticker,
        "node_url": chain_base,  # legacy response key retained for compatibility
        "chain_source_url": chain_base,
        "chain_source_mode": "direct-node" if chain_base == NCH_NODE_URL and NCH_NODE_URL else "public-explorer",
        "identity_mode": "strict-genesis",
    }


def verify_fiber_asset_payment_on_chain(
    tx_hash, expected_address, required_amount_atomic, asset_code,
    exact_amount=False, *, not_before=None,
    expected_chain_genesis_hash=_NO_INTENT_CHAIN_BINDING,
    allow_late_xpub_recovery=False,
):
    """Verify one Fiber asset using a single source-bound transaction proof.

    ``required_amount_atomic`` is an integer in the asset's smallest unit.
    Base coins use 10^-6 coins; coin-hours use whole integer hours. The caller
    must persist the asset code on the payment intent so it cannot be changed
    when a transaction is later submitted for settlement.
    """
    try:
        spec = get_fiber_asset(asset_code)
    except ValueError as exc:
        raise PaymentVerificationError("Unsupported server-side Fiber payment asset", http_status=500) from exc
    if not _is_plausible_txid(tx_hash):
        raise PaymentVerificationError("Invalid transaction hash format")
    txid = _normalize_txid(tx_hash)
    expected = str(expected_address or "").strip()
    if not expected:
        raise PaymentVerificationError("Payment destination is not configured", http_status=503)
    try:
        required_units = _strict_nonnegative_int(required_amount_atomic, "required Fiber asset amount")
    except ValueError as exc:
        raise PaymentVerificationError("Invalid server-side payment amount", http_status=500) from exc
    if required_units <= 0:
        raise PaymentVerificationError("Paid service amount must be greater than zero", http_status=500)

    payload, explorer_base = fetch_transaction(txid)
    chain_identity = verify_nch_chain_identity(explorer_base, expected_chain_genesis_hash)
    _verify_tx_identity(payload, txid)
    reported_confirmations, block_seq = _tx_status(payload)
    canonical = _verify_canonical_inclusion(txid, block_seq, explorer_base)
    if reported_confirmations > canonical["confirmations"]:
        raise PaymentVerificationError("Explorer confirmation metadata is internally inconsistent", http_status=503)
    required_confirmations = max(1, int(PAYMENT_MIN_CONFIRMATIONS))
    if canonical["confirmations"] < required_confirmations:
        raise PaymentVerificationError(
            f"Need at least {required_confirmations} confirmations; current depth is {canonical['confirmations']}.",
            http_status=402,
            code="confirmations_pending",
            details={
                "current_confirmations": canonical["confirmations"],
                "required_confirmations": required_confirmations,
            },
        )

    block_timestamp = canonical["block_timestamp"]
    age = int(time.time()) - block_timestamp
    if age > PAYMENT_TX_MAX_AGE_SEC and allow_late_xpub_recovery is not True:
        raise PaymentVerificationError(
            "Transaction is too old for a new activation and has no verified late-xPub recovery authorization",
            http_status=400, code="transaction_too_old",
        )
    if allow_late_xpub_recovery is True and not_before is None:
        raise PaymentVerificationError(
            "Late xPub recovery requires the immutable payment-intent creation time",
            http_status=500, code="late_recovery_binding_missing",
        )
    if age < -300:
        raise PaymentVerificationError("Block timestamp is in the future", http_status=400)
    if not_before is not None:
        intent_created = _iso8601_unix_timestamp(not_before, "payment intent creation time")
        if block_timestamp < intent_created:
            raise PaymentVerificationError("Transaction was included before this payment intent was created", http_status=400)

    outputs = _extract_asset_outputs(payload, spec.code)
    matched = [item for item in outputs if item["dst"] == expected]
    if not matched:
        raise PaymentVerificationError(
            "No output pays the required payment address",
            http_status=402,
            code="payment_address_mismatch",
        )
    received_units = sum(item["amount_atomic"] for item in matched)
    comparison_failed = received_units != required_units if exact_amount else received_units < required_units
    if comparison_failed:
        if spec.output_field == "hours":
            message = (
                f"Amount mismatch: got {spec.format_atomic(received_units)} NCH, need exactly {spec.format_atomic(required_units)}."
                if exact_amount else
                f"Insufficient NCH received: got {spec.format_atomic(received_units)}, need {spec.format_atomic(required_units)}."
            )
        else:
            message = (
                f"Amount mismatch: got {spec.format_atomic(received_units)} base coins, need exactly {spec.format_atomic(required_units)}."
                if exact_amount else
                f"Insufficient base coins received: got {spec.format_atomic(received_units)}, need {spec.format_atomic(required_units)}."
            )
        raise PaymentVerificationError(
            message,
            http_status=402,
            code="payment_amount_mismatch" if exact_amount else "payment_amount_insufficient",
            details={
                "received_amount": spec.format_atomic(received_units),
                "required_amount": spec.format_atomic(required_units),
                "asset_code": spec.code,
            },
        )

    result = {
        "ok": True,
        "txid": txid,
        "asset_code": spec.code,
        "asset_amount_atomic": received_units,
        "asset_amount": spec.format_atomic(received_units),
        "confirmed": True,
        "height": canonical["confirmations"],
        "confirmations": canonical["confirmations"],
        "block_seq": canonical["block_seq"],
        "block_hash": canonical["block_hash"],
        "block_timestamp": canonical["block_timestamp"],
        "head_seq": canonical["head_seq"],
        "head_hash": canonical["head_hash"],
        "explorer": explorer_base,
        "chain_genesis_hash": chain_identity["genesis_hash"],
        "chain_coin_name": chain_identity["coin_name"],
        "chain_ticker": chain_identity["ticker"],
        "chain_hours_ticker": chain_identity["hours_ticker"],
        "outputs_matched": matched,
        "timestamp": block_timestamp,
        "late_xpub_recovery": bool(age > PAYMENT_TX_MAX_AGE_SEC and allow_late_xpub_recovery is True),
    }
    if spec.output_field == "hours":
        result["hours_received"] = received_units
    else:
        result["coins_atomic_received"] = received_units
        result["coins_received"] = spec.format_atomic(received_units)
    return result


def verify_nch_payment_on_chain(
    tx_hash, expected_address, min_hours, exact_amount=False, *, not_before=None,
    expected_chain_genesis_hash=_NO_INTENT_CHAIN_BINDING,
    allow_late_xpub_recovery=False,
):
    """Backward-compatible NCH coin-hours verifier using the shared Fiber rail."""
    return verify_fiber_asset_payment_on_chain(
        tx_hash, expected_address, min_hours, "FIBER_COIN_HOURS", exact_amount,
        not_before=not_before,
        expected_chain_genesis_hash=expected_chain_genesis_hash,
        allow_late_xpub_recovery=allow_late_xpub_recovery,
    )


def _generate_random_local(length=10):
    return "".join(random.choices(string.ascii_lowercase + string.digits, k=length))


def _validate_custom_local(local, mode):
    """Return (ok, error_message)."""
    if not local:
        return True, None
    local = local.lower().strip()
    if mode == "prefix":
        if not re.match(r"^[a-z0-9]{3,8}$", local):
            return False, "Prefix must be 3–8 alphanumeric characters"
    elif mode == "full":
        if not re.match(r"^[a-z0-9][a-z0-9._-]{1,30}[a-z0-9]$", local) and not re.match(r"^[a-z0-9]{3,32}$", local):
            return False, "Local-part must be 3–32 chars (a-z, 0-9, ., _, -)"
    else:
        return False, "Custom address not allowed on this plan"
    return True, None


def _build_address(tier, custom_local=None):
    """
    Allocate a candidate address. Caller must INSERT and handle rare
    UNIQUE races (IntegrityError) by regenerating.
    """
    db = get_db()
    c = db.cursor()
    if custom_local and tier.get("custom_address"):
        ok, err = _validate_custom_local(custom_local, tier.get("custom_mode"))
        if not ok:
            return None, err
        base_local = custom_local.lower().strip()
        if tier.get("custom_mode") == "prefix":
            # prefix + random suffix — retry a few times if collision
            for _ in range(8):
                local = base_local + _generate_random_local(4)
                address = f"{local}@{DOMAIN}"
                if not c.execute(
                    "SELECT 1 FROM mailboxes WHERE address = ?", (address,)
                ).fetchone():
                    return address, None
            return None, "Address already taken"
        address = f"{base_local}@{DOMAIN}"
        if c.execute("SELECT 1 FROM mailboxes WHERE address = ?", (address,)).fetchone():
            return None, "Address already taken"
        return address, None
    # Random
    for _ in range(12):
        address = f"{_generate_random_local()}@{DOMAIN}"
        if not c.execute("SELECT 1 FROM mailboxes WHERE address = ?", (address,)).fetchone():
            return address, None
    return None, "Could not allocate address"


@app.route("/api/mailbox", methods=["POST"])
def create_mailbox():
    """Create a free mailbox (paid plans go through /api/payment/verify)."""
    if not _rate_ok(_rate_key("mb_create"), limit=8, window=60):
        return jsonify({
            "success": False,
            "error": "Too many mailbox requests. Slow down.",
        }), 429

    db = get_db()
    plan_id = _safe_plan_id(request.form.get("plan") or "free") or "free"
    if plan_id not in TIERS:
        return jsonify({"success": False, "error": "Unknown plan"}), 400

    tier = TIERS[plan_id]
    # Only free tier can be created without payment
    if float(tier.get("price_usdt", "0") or 0) > 0:
        return jsonify({
            "success": False,
            "error": "This plan requires payment. Use the checkout flow.",
        }), 402

    custom_local = (request.form.get("custom_local") or "").strip() or None
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(minutes=tier["ttl_minutes"])

    address = None
    public_token = None
    last_err = "Could not allocate address"
    for _attempt in range(5):
        address, err = _build_address(tier, custom_local)
        if err:
            last_err = err
            # Full/custom taken is terminal; random/prefix may retry
            if "taken" in (err or "") and tier.get("custom_mode") == "full":
                return jsonify({"success": False, "error": err}), 400
            continue
        public_token = _new_public_token()
        try:
            db.execute(
                """INSERT INTO mailboxes
                   (public_token, address, plan, created_at, expires_at, max_messages, device_id)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    public_token,
                    address,
                    tier["id"],
                    now.isoformat(),
                    expires_at.isoformat(),
                    tier["max_messages"],
                    _client_device_id() if _client_device_id() != "anon" else None,
                ),
            )
            db.commit()
            break
        except sqlite3.IntegrityError:
            db.rollback()
            address = None
            public_token = None
            continue
    else:
        return jsonify({"success": False, "error": last_err}), 400

    return jsonify({
        "success": True,
        "token": public_token,
        "address": address,
        "plan": tier["id"],
        "plan_label": tier["label"],
        "badge_class": tier["badge_class"],
        "max_messages": tier["max_messages"],
        "expires_at": expires_at.isoformat(),
    })


@app.route("/api/mailbox/<token>", methods=["GET"])
def get_mailbox(token):
    """Return mailbox state for session restore after page reload (opaque token)."""
    db = get_db()
    mb = _mailbox_by_token(db, token)
    if not mb:
        return jsonify({"success": False, "error": "Mailbox not found"}), 404
    if mb["expires_at"] < datetime.now(timezone.utc).isoformat():
        return jsonify({"success": False, "error": "Mailbox expired"}), 410

    plan_id = mb["plan"]
    tier = TIERS.get(plan_id, TIERS["free"])
    current_device = _client_device_id()
    mailbox_device = str(mb["device_id"] or "")
    binding_state = ("current_device" if mailbox_device and mailbox_device == current_device
                     else "legacy_unbound" if not mailbox_device else "other_device")
    return jsonify({
        "success": True,
        "token": mb["public_token"],
        "address": mb["address"],
        "plan": plan_id,
        "plan_label": tier["label"],
        "badge_class": tier["badge_class"],
        "max_messages": mb["max_messages"],
        "expires_at": mb["expires_at"],
        "created_at": mb["created_at"],
        # Coarse state only: never disclose the other device's identifier.
        "notification_binding": binding_state,
    })


@app.route("/api/mailbox/<token>/claim-device", methods=["POST"])
def claim_legacy_mailbox_device(token):
    """Bind a pre-notification mailbox once, without transferring ownership."""
    device_id = _client_device_id()
    if device_id == "anon":
        return jsonify({"success": False, "error": "A valid NESS device identifier is required."}), 403
    if not _rate_global("mb_device_claim", limit=90, window=60):
        return jsonify({"success": False, "error": "Mailbox binding service is busy."}), 503
    if not _rate_ok(_rate_key("mb_device_claim"), limit=15, window=60):
        return jsonify({"success": False, "error": "Too many mailbox binding requests."}), 429
    if not _rate_ok(f"mb_device_claim:{device_id}", limit=6, window=3600):
        return jsonify({"success": False, "error": "Mailbox notification binding limit reached for this device."}), 429

    db = get_db()
    try:
        db.execute("BEGIN IMMEDIATE")
        mailbox = _mailbox_by_token(db, token)
        if not mailbox:
            db.rollback()
            return jsonify({"success": False, "error": "Mailbox not found."}), 404
        if mailbox["expires_at"] < datetime.now(timezone.utc).isoformat():
            db.rollback()
            return jsonify({"success": False, "error": "Mailbox expired."}), 410
        owner = str(mailbox["device_id"] or "")
        if owner == device_id:
            db.commit()
            return jsonify({"success": True, "binding": "current_device", "already_bound": True})
        if owner:
            db.rollback()
            return jsonify({"success": False, "error": "This mailbox is already bound to another device and cannot be transferred by notification setup."}), 409
        changed = db.execute(
            "UPDATE mailboxes SET device_id=? WHERE id=? AND (device_id IS NULL OR device_id='')",
            (device_id, mailbox["id"]),
        )
        if changed.rowcount != 1:
            db.rollback()
            return jsonify({"success": False, "error": "Mailbox ownership changed during binding. Reload and try again."}), 409
        db.commit()
        return jsonify({"success": True, "binding": "current_device", "already_bound": False})
    except sqlite3.Error:
        db.rollback()
        return jsonify({"success": False, "error": "Could not bind mailbox notification ownership."}), 500


def _attachment_meta(attachments_json):
    """Return attachment list without base64 payloads (for list views)."""
    try:
        items = json.loads(attachments_json or "[]")
    except Exception:
        items = []
    out = []
    for a in items:
        out.append({
            "filename": a.get("filename") or "file",
            "content_type": a.get("content_type") or "application/octet-stream",
            "size": int(a.get("size") or 0),
        })
    return out


@app.route("/api/messages/<token>", methods=["GET"])
def get_messages(token):
    """Paginated inbox list. Query: page (1-based), per_page (default 8, max 25)."""
    db = get_db()
    mb = _mailbox_by_token(db, token)
    if not mb:
        return jsonify({"success": False, "error": "Mailbox not found"}), 404
    if mb["expires_at"] < datetime.now(timezone.utc).isoformat():
        return jsonify({"success": False, "error": "Mailbox expired"}), 410

    mailbox_id = mb["id"]
    page = _safe_int(request.args.get("page"), default=1, minimum=1, maximum=10_000)
    per_page = _safe_int(request.args.get("per_page"), default=8, minimum=1, maximum=25)

    total = db.execute(
        "SELECT COUNT(*) AS c FROM messages WHERE mailbox_id = ?",
        (mailbox_id,),
    ).fetchone()["c"]
    offset = (page - 1) * per_page

    rows = db.execute(
        """SELECT id, sender, recipient, subject, body, attachments_json, received_at
           FROM messages WHERE mailbox_id = ?
           ORDER BY received_at DESC
           LIMIT ? OFFSET ?""",
        (mailbox_id, per_page, offset),
    ).fetchall()

    messages = []
    for r in rows:
        atts = _attachment_meta(r["attachments_json"])
        preview = (r["body"] or "").strip().replace("\n", " ")
        if len(preview) > 160:
            preview = preview[:160] + "…"
        messages.append({
            "id": r["id"],
            "sender": r["sender"],
            "recipient": r["recipient"],
            "subject": r["subject"] or "(no subject)",
            "preview": preview,
            "received_at": r["received_at"],
            "attachment_count": len(atts),
            "attachments": atts,
        })

    total_pages = max(1, (total + per_page - 1) // per_page)
    return jsonify({
        "success": True,
        "messages": messages,
        "pagination": {
            "page": page,
            "per_page": per_page,
            "total": total,
            "total_pages": total_pages,
            "has_prev": page > 1,
            "has_next": page < total_pages,
        },
    })


@app.route("/api/messages/<token>/<int:message_id>", methods=["GET"])
def get_message_detail(token, message_id):
    """Full message body + attachments (with downloadable base64)."""
    db = get_db()
    mb = _mailbox_by_token(db, token)
    if not mb:
        return jsonify({"success": False, "error": "Mailbox not found"}), 404
    if mb["expires_at"] < datetime.now(timezone.utc).isoformat():
        return jsonify({"success": False, "error": "Mailbox expired"}), 410

    row = db.execute(
        """SELECT id, sender, recipient, subject, body, body_html,
                  attachments_json, received_at
           FROM messages
           WHERE id = ? AND mailbox_id = ?""",
        (message_id, mb["id"]),
    ).fetchone()
    if not row:
        return jsonify({"success": False, "error": "Message not found"}), 404

    try:
        attachments = json.loads(row["attachments_json"] or "[]")
    except Exception:
        attachments = []

    return jsonify({
        "success": True,
        "message": {
            "id": row["id"],
            "sender": row["sender"],
            "recipient": row["recipient"],
            "subject": row["subject"] or "(no subject)",
            "body": row["body"] or "",
            "body_html": row["body_html"] or "",
            "received_at": row["received_at"],
            "attachments": attachments,
        },
    })


def _explorer_unavailable_payload(exc_or_detail):
    """Build a consistent API body for explorer/connectivity failures."""
    if isinstance(exc_or_detail, ExplorerUnavailable):
        kind = getattr(exc_or_detail, "kind", "explorer_down")
        detail = str(exc_or_detail)
    elif isinstance(exc_or_detail, dict):
        kind = exc_or_detail.get("connectivity") or "explorer_down"
        detail = exc_or_detail.get("error")
    else:
        kind = "explorer_down"
        detail = str(exc_or_detail) if exc_or_detail else None
    if kind == "offline":
        error = "No internet connection — verify your network and try again"
    else:
        error = "PrivateNess explorer is down"
    return {
        "success": False,
        "explorer_ok": False,
        "connectivity": kind,
        "error": error,
        "detail": detail,
    }


@app.route("/api/payment/explorer", methods=["GET"])
def payment_explorer_status():
    """Public probe so the UI can warn on offline vs explorer-down."""
    ok, detail = probe_explorer_cached()
    if ok:
        return jsonify({"success": True, "explorer_ok": True, **detail})
    body = _explorer_unavailable_payload(detail)
    return jsonify(body), 503



@app.route("/api/payment/intent", methods=["POST"])
def create_payment_intent():
    """Create a short-lived payment intent (anti front-running via secret intent_id)."""
    if not _rate_global("pay_intent", limit=120, window=60):
        return jsonify({"success": False, "error": "Global request rate limit reached. Please retry shortly."}), 429
    if not _rate_ok(_rate_key("pay_intent"), limit=20, window=60):
        return jsonify({"success": False, "error": "Too many attempts"}), 429

    body = {}
    try:
        if getattr(request, "is_json", False):
            body = request.get_json(silent=True) or {}
    except Exception:
        body = {}
    product = (request.form.get("product") or body.get("product") or "mail").strip().lower()
    if product not in ("mail", "burn", "storage", "wormhole"):
        return jsonify({"success": False, "error": "Invalid product"}), 400
    plan_id = (request.form.get("plan") or body.get("plan") or "").strip().lower()
    checkout_key = (request.form.get("checkout_key") or body.get("checkout_key") or "").strip()
    if not checkout_key:
        return jsonify({"success": False, "error": "checkout_key_required; reload the current application before retrying"}), 400
    device_id = _client_device_id()
    if device_id == "anon":
        return jsonify({"success": False, "error": "device_identity_required_for_checkout_recovery"}), 403
    checkout_owner = f"{product}:{device_id}"

    if product == "wormhole":
        if plan_id.startswith("wormhole:"):
            plan_id = plan_id.split(":", 1)[1]
        intent_plan = f"wormhole:{plan_id}"
    else:
        intent_plan = plan_id

    # An existing checkout must resume its original quote even if XBTS is now
    # offline or the market has moved. Never recalculate an already-created intent.
    db = get_db()
    try:
        resumed_intent = find_payment_checkout(
            db, product=product, plan=intent_plan, checkout_key=checkout_key, checkout_owner=checkout_owner
        )
    except PaymentIntentError as exc:
        payload, status = payment_intent_failure_response("suite_checkout_recovery", exc)
        return jsonify(payload), status
    if resumed_intent:
        return jsonify({
            "success": True, "intent_id": resumed_intent["intent_id"],
            "amount_nch": resumed_intent["amount_nch"], "pay_address": resumed_intent["pay_address"],
            "expires_at": resumed_intent["expires_at"], "plan": plan_id, "product": product,
            "address_source": resumed_intent.get("address_source", "unknown"),
            "recoverable_after_expiry": resumed_intent.get("address_source") == "xpub",
            "status": resumed_intent.get("status", "pending"), "resumed": True,
        })

    try:
        from catalog_pricing import quote_catalog_item, CatalogPricingError
        pricing_snapshot = quote_catalog_item(product, plan_id)
        amount = int(pricing_snapshot["settlement_amount"])
    except (CatalogPricingError, Exception) as exc:
        reason = getattr(exc, "code", "pricing_unavailable")
        logging.getLogger("ness.pricing").warning(
            "catalog_quote_unavailable product=%s plan=%s code=%s exception=%s",
            product, plan_id, reason, type(exc).__name__,
        )
        return jsonify({
            "success": False, "error": "pricing_unavailable",
            "message": "The live market cannot prepare this price right now. Please retry shortly.",
            "retryable": True,
        }), 503

    intent_id = secrets.token_urlsafe(18)
    now = datetime.now(timezone.utc)
    expires = now + timedelta(minutes=15)
    try:
        created_intent = persist_payment_intent(
            db, intent_id=intent_id, product=product, plan=intent_plan,
            amount_nch=amount, created_at=now.isoformat(), expires_at=expires.isoformat(),
            checkout_key=checkout_key, checkout_owner=checkout_owner,
            pricing_snapshot=pricing_snapshot,
        )
    except PaymentIntentError as exc:
        payload, status = payment_intent_failure_response("suite_checkout", exc)
        return jsonify(payload), status
    return jsonify({
        "success": True,
        "intent_id": created_intent["intent_id"],
        "amount_nch": created_intent["amount_nch"],
        "pay_address": created_intent["pay_address"],
        "expires_at": created_intent["expires_at"],
        "plan": plan_id,
        "product": product,
        "address_source": created_intent.get("address_source", "unknown"),
        "recoverable_after_expiry": created_intent.get("address_source") == "xpub",
        "status": created_intent.get("status", "pending"),
        "resumed": bool(created_intent.get("resumed", False)),
    })



@app.route("/api/mailbox/renew", methods=["POST"])
def api_mailbox_renew():
    """Renew a mailbox only after atomic chain-credit + intent settlement."""
    if not _rate_ok(_rate_key("mail_renew"), limit=10, window=60):
        return jsonify({"success": False, "error": "Too many attempts"}), 429
    token = (request.form.get("token") or "").strip()
    plan_id = _safe_plan_id(request.form.get("plan"))
    intent_id = (request.form.get("intent_id") or "").strip()
    tx_hash = _normalize_txid(request.form.get("tx_hash") or "")
    if not token or not plan_id or not intent_id or not _is_plausible_txid(tx_hash):
        return jsonify({"success": False, "error": "Invalid renew request"}), 400
    if float(TIERS[plan_id].get("price_usdt", "0") or 0) <= 0:
        return jsonify({"success": False, "error": "Renew requires a paid plan"}), 400

    db = get_db()
    device_id = _client_device_id()
    if validate_payment_checkout_owner(
        db, intent_id=intent_id, product="mail", owner_key=f"mail:{device_id}"
    ) is False:
        return jsonify({"success": False, "error": "payment_intent_owner_mismatch"}), 403
    intent = load_payment_intent_for_verification(db, intent_id=intent_id, product="mail")
    if not intent:
        historical_failure = payment_intent_history_failure(db, intent_id, "mail")
        if historical_failure:
            body, status = historical_failure
            return jsonify(body), status
        return jsonify({"success": False, "error": "Payment intent not found"}), 404
    if (intent["plan"] or "") != plan_id:
        return jsonify({"success": False, "error": "Invalid payment intent"}), 404
    if intent["status"] == "paid":
        if (intent["tx_hash"] or "").lower() != tx_hash:
            return jsonify({"success": False, "error": "Payment intent was settled by a different transaction"}), 409
        replay = load_payment_fulfillment(
            db, intent_id=intent_id, product="mail", owner_key=f"mail:{device_id}", tx_hash=tx_hash
        )
        if replay and replay.get("resource_id") == token:
            replay.pop("resource_id", None)
            return jsonify(replay)
        return jsonify({
            "success": False, "error": "payment_fulfillment_recovery_required",
            "message": "This mailbox renewal was already verified; its exact outcome requires recovery. Do not pay again.",
            "recovery_required": True, "txid": tx_hash,
        }), 503
    if intent["status"] not in ("pending", "expired"):
        return jsonify({"success": False, "error": "Payment intent is not verifiable"}), 409
    allowed, late_xpub = _payment_intent_verification_policy(db, intent, product="mail")
    if not allowed:
        return jsonify({
            "success": False, "error": "payment_intent_expired_or_not_recoverable",
            "message": "This payment request cannot be safely recovered. Preserve the transaction hash and contact support. Do not pay again.",
            "recovery_required": True,
        }), 410
    required_nch = int(intent["amount_nch"])
    try:
        chain = verify_nch_payment_on_chain(
            tx_hash, expected_address=intent["pay_address"],
            min_hours=required_nch, exact_amount=False,
            not_before=intent["created_at"],
            expected_chain_genesis_hash=intent["chain_genesis_hash"],
            allow_late_xpub_recovery=late_xpub,
        )
    except ExplorerUnavailable as e:
        return jsonify(_explorer_unavailable_payload(e)), 503
    except PaymentVerificationError as e:
        return jsonify(public_payment_verification_error(e)), getattr(e, "http_status", 400)

    try:
        _persist_verified_payment_address_credit(
            db, intent=intent, tx_hash=tx_hash, chain=chain, product="mail",
            plan=plan_id, fulfillment_reference=token,
        )
    except Exception as exc:
        db.rollback()
        print(f"[PAY] mailbox renewal address-credit journal failed: {type(exc).__name__}")
        return jsonify({"success": False, "error": "Blockchain payment was verified, but its permanent address receipt could not be saved. Keep the same TXID; do not pay again.", "recovery_required": True, "txid": tx_hash}), 503

    now = datetime.now(timezone.utc)
    try:
        db.execute("BEGIN IMMEDIATE")
        current = db.execute(
            "SELECT * FROM payment_intents WHERE intent_id=? AND product='mail'", (intent_id,)
        ).fetchone()
        if not _payment_intent_snapshot_unchanged(current, intent):
            raise RuntimeError("Payment intent snapshot changed during verification")
        allowed_now, late_now = _payment_intent_verification_policy(db, current, product="mail")
        if not allowed_now or bool(chain.get("late_xpub_recovery")) and not bool(late_now) or current["status"] not in ("pending", "expired"):
            raise PermissionError("Payment intent is no longer eligible for settlement")
        if _tx_already_used(db, tx_hash, product="mail", intent_id=intent_id):
            raise FileExistsError("Transaction already used")
        mb = _mailbox_by_token(db, token)
        if not mb:
            raise LookupError("Mailbox not found")
        if not _claim_tx(
            db, tx_hash, "mail", amount_nch=int(chain["hours_received"]), intent_id=intent_id,
            block_seq=chain.get("block_seq"), block_hash=chain.get("block_hash"),
            confirmations=chain.get("confirmations"),
        ):
            raise FileExistsError("Transaction already used")
        record_payment_address_credit(
            db, intent=current, tx_hash=tx_hash, chain=chain, product="mail",
            plan=plan_id, fulfillment_reference=token,
        )
        try:
            exp = datetime.fromisoformat(str(mb["expires_at"]).replace("Z", "+00:00"))
            if exp.tzinfo is None:
                exp = exp.replace(tzinfo=timezone.utc)
        except Exception:
            exp = now
        remaining = max(0, (exp - now).total_seconds())
        new_exp = now + timedelta(seconds=remaining) + timedelta(minutes=int(TIERS[plan_id]["ttl_minutes"]))
        updated = db.execute(
            "UPDATE mailboxes SET expires_at=?, plan=? WHERE public_token=?",
            (new_exp.isoformat(), plan_id, token),
        )
        if updated.rowcount != 1:
            raise RuntimeError("Mailbox disappeared during renewal")
        changed = db.execute(
            "UPDATE payment_intents SET status='paid',tx_hash=?,verified_at=? "
            "WHERE intent_id=? AND status IN ('pending','expired') AND product='mail'",
            (tx_hash, now.isoformat(), intent_id),
        )
        if changed.rowcount != 1:
            raise RuntimeError("Mailbox renewal payment intent changed")
        result = {"success": True, "expires_at": new_exp.isoformat(), "plan": plan_id,
                  "hours_received": int(chain["hours_received"]), "txid": tx_hash}
        record_payment_fulfillment(
            db, intent_id=intent_id, product="mail", owner_key=f"mail:{device_id}",
            fulfillment_kind="renewal", resource_id=token, tx_hash=tx_hash,
            result=result, fulfilled_at=now.isoformat(),
        )
        db.commit()
        return jsonify(result)
    except FileExistsError:
        db.rollback()
        return jsonify({"success": False, "error": "Transaction already used"}), 409
    except PermissionError:
        db.rollback()
        return jsonify({"success": False, "error": "payment_intent_no_longer_eligible", "recovery_required": True}), 409
    except LookupError:
        db.rollback()
        return jsonify({"success": False, "error": "Mailbox not found"}), 404
    except Exception as exc:
        db.rollback()
        print(f"[PAY] mailbox renewal atomic settlement failed: {type(exc).__name__}")
        return jsonify({"success": False, "error": "Mailbox renewal could not be committed. Keep the same TXID; do not pay again.", "recovery_required": True}), 503


_PAYMENT_VERIFY_RETRY_MESSAGE = (
    "We couldn't verify this transfer yet. Your service has not been activated. "
    "Keep this transaction hash; do not send another payment. Please retry shortly."
)


_PAYMENT_VERIFICATION_PUBLIC_ERRORS = {
    "transaction_not_found": (
        "We couldn't find this transfer on the network yet. Check that the transaction hash is correct and that your wallet broadcast the payment. Keep the same hash and try again shortly.",
        True,
    ),
    "transaction_status_unavailable": (
        "The network has not confirmed the status of this transfer yet. Keep the same transaction hash and try again shortly. Do not send another payment.",
        True,
    ),
    "transaction_unconfirmed": (
        "Your transfer has been found but is not confirmed yet. Keep the same transaction hash and try again after the network confirms it. Do not send another payment.",
        True,
    ),
    "transaction_inclusion_pending": (
        "The network has not completed the confirmation record for this transfer yet. Keep the same transaction hash and try again shortly. Do not send another payment.",
        True,
    ),
    "confirmations_pending": (
        "Your transfer is confirmed but has not reached the required confirmation depth. Keep the same transaction hash and try again after more confirmations. Do not send another payment.",
        True,
    ),
    "payment_address_mismatch": (
        "This transfer does not show a payment to the address created for this order. Compare the destination in your wallet with the address shown by NESS SUITE. Do not send another payment until the destination has been checked.",
        False,
    ),
    "payment_amount_insufficient": (
        "The amount received for this order is below the required amount. Keep this transaction hash and contact support before making another transfer.",
        False,
    ),
    "payment_amount_mismatch": (
        "The amount in this transfer does not match the amount required for this order. Keep this transaction hash and contact support before making another transfer.",
        False,
    ),
}


def _payment_verification_failure_response(exc):
    """Return stable, actionable payment errors without leaking explorer internals.

    Business rejections retain a machine-readable code and a customer-safe
    message. Infrastructure or malformed upstream metadata failures receive a
    support reference; detailed diagnostics stay in the operator log. A failed
    verification never activates a service or consumes the payment intent.
    """
    status = int(getattr(exc, "http_status", 503) or 503)
    code = str(getattr(exc, "code", "payment_verification_failed"))
    details = getattr(exc, "details", {})
    if status < 500:
        message, retryable = _PAYMENT_VERIFICATION_PUBLIC_ERRORS.get(
            code,
            (
                "We couldn't verify this transfer for the current payment request. Check the transaction details and keep the same hash while contacting support if the issue continues.",
                status in (404, 402),
            ),
        )
        payload = {
            "success": False,
            "error": code,
            "code": code,
            "message": message,
            "retryable": retryable,
            "payment_status": "unverified",
            "activation_status": "not_activated",
            "explorer_ok": True,
        }
        if code == "confirmations_pending":
            current = details.get("current_confirmations")
            required = details.get("required_confirmations")
            if isinstance(current, int) and isinstance(required, int):
                payload["current_confirmations"] = current
                payload["required_confirmations"] = required
                payload["message"] = (
                    f"Your transfer has {current} of {required} required confirmations. "
                    "Keep the same transaction hash and try again after more confirmations. "
                    "Do not send another payment."
                )
        logging.getLogger("ness.payments").info(
            "payment_verification_rejected code=%s status=%s retryable=%s current_confirmations=%s required_confirmations=%s",
            code,
            status,
            retryable,
            payload.get("current_confirmations"),
            payload.get("required_confirmations"),
        )
        return payload, status

    reference = secrets.token_hex(4).upper()
    detail = str(exc).replace("\n", " ")[:500]
    logging.getLogger("ness.payments").error(
        "payment_verification_failed reference=%s status=%s exception=%s detail=%s",
        reference, status, type(exc).__name__, detail,
    )
    return {
        "success": False,
        "error": "payment_verification_unavailable",
        "message": _PAYMENT_VERIFY_RETRY_MESSAGE,
        "reference": reference,
        "retryable": True,
        "payment_status": "unverified",
        "activation_status": "not_activated",
    }, 503


def _explorer_verification_unavailable_response(exc):
    """Safe customer response for a chain source outage; never expose raw URLs."""
    reference = secrets.token_hex(4).upper()
    kind = getattr(exc, "kind", "explorer_down")
    logging.getLogger("ness.payments").error(
        "payment_verification_source_unavailable reference=%s kind=%s exception=%s",
        reference, kind, type(exc).__name__,
    )
    if kind == "offline":
        message = (
            "Your internet connection is unavailable. Keep this transaction hash; "
            "do not send another payment. Retry when your connection is restored."
        )
    else:
        message = _PAYMENT_VERIFY_RETRY_MESSAGE
    return {
        "success": False,
        "error": "payment_verification_unavailable",
        "message": message,
        "reference": reference,
        "retryable": True,
        "payment_status": "unverified",
        "activation_status": "not_activated",
    }, 503


@app.route("/api/payment/verify", methods=["POST"])
def verify_payment():
    """
    On-chain NCH payment verification + plan activation.

    Security model:
      • Never trust the client amount — price comes from TIERS[plan].
      • Resolve tx via PrivateNess explorer (no simulation on failure).
      • Require confirmed tx, correct destination address, sufficient hours (NCH).
      • Enforce unique transaction_hash (anti-replay).
      • Reject oversized / malformed txids early.
    """
    plan_id = _safe_plan_id(request.form.get("plan"))
    if not plan_id or float(TIERS[plan_id].get("price_usdt", "0") or 0) <= 0:
        return jsonify({"success": False, "error": "Invalid paid plan"}), 400

    tier = TIERS[plan_id]
    required_nch = 0  # authoritative amount is loaded from the immutable payment intent below
    tx_hash = _normalize_txid(request.form.get("tx_hash") or "")
    intent_id = (request.form.get("intent_id") or "").strip()

    # Opaque token only — never accept sequential numeric mailbox ids from clients
    client_token = (request.form.get("token") or "").strip() or None
    custom_local = (request.form.get("custom_local") or "").strip() or None

    if not _is_plausible_txid(tx_hash):
        return jsonify({"success": False, "error": "Invalid transaction hash"}), 400

    if not intent_id:
        return jsonify({
            "success": False,
            "error": "Missing payment intent. Re-open the payment dialog and try again.",
        }), 400

    if not _rate_global("pay_verify", limit=120, window=60):
        return jsonify({"success": False, "error": "Global request rate limit reached. Please retry shortly."}), 429
    if not _rate_ok(_rate_key("pay_verify"), limit=12, window=60):
        return jsonify({"success": False, "error": "Too many verification attempts"}), 429

    db = get_db()

    intent = load_payment_intent_for_verification(db, intent_id=intent_id, product="mail")
    if validate_payment_checkout_owner(
        db, intent_id=intent_id, product="mail", owner_key=f"mail:{_client_device_id()}"
    ) is False:
        return jsonify({"success": False, "error": "payment_intent_owner_mismatch"}), 403
    if not intent:
        historical_failure = payment_intent_history_failure(db, intent_id, "mail")
        if historical_failure:
            body, status = historical_failure
            return jsonify(body), status
        return jsonify({"success": False, "error": "payment_intent_not_found"}), 404
    if intent["status"] == "paid":
        if (intent["tx_hash"] or "").lower() != tx_hash.lower():
            return jsonify({"success": False, "error": "payment_intent_settled_by_different_tx"}), 409
        device_id = _client_device_id()
        replay = load_payment_fulfillment(
            db, intent_id=intent_id, product="mail", owner_key=f"mail:{device_id}", tx_hash=tx_hash
        )
        if replay:
            if client_token and replay.get("token") != client_token:
                return jsonify({"success": False, "error": "payment_fulfillment_owner_mismatch"}), 403
            replay.pop("resource_id", None)
            return jsonify(replay)
        # Compatibility recovery for a pre-fulfillment-ledger purchase. Never
        # infer an entitlement from amount/address; require exact TXID, plan and
        # the same device binding recorded on the mailbox.
        legacy = db.execute(
            """SELECT m.*, s.plan AS paid_plan, s.amount_nch AS paid_amount,
                      s.expires_at AS subscription_expires_at
                 FROM subscriptions s JOIN mailboxes m ON m.id=s.mailbox_id
                WHERE s.transaction_hash=? ORDER BY s.id DESC LIMIT 1""",
            (tx_hash,),
        ).fetchone()
        current_device = _client_device_id()
        if (legacy and legacy["paid_plan"] == plan_id
                and (client_token is None or legacy["public_token"] == client_token)
                and (current_device == "anon" or legacy["device_id"] == current_device)):
            legacy_tier = TIERS.get(legacy["plan"], TIERS["free"])
            return jsonify({
                "success": True, "already_fulfilled": True,
                "message": "Payment was already verified and the mailbox is active.",
                "token": legacy["public_token"], "address": legacy["address"],
                "plan": legacy["plan"], "plan_label": legacy_tier["label"],
                "badge_class": legacy_tier["badge_class"],
                "max_messages": legacy_tier["max_messages"],
                "expires_at": legacy["expires_at"],
                "hours_received": int(legacy["paid_amount"] or intent["amount_nch"]),
                "txid": tx_hash,
            })
        return jsonify({
            "success": False, "error": "payment_fulfillment_recovery_required",
            "message": "Payment was verified but its mailbox result could not be safely reloaded. Do not pay again; contact support with the same TXID.",
            "recovery_required": True, "txid": tx_hash,
        }), 503
    if intent["status"] not in ("pending", "expired"):
        return jsonify({"success": False, "error": "payment_intent_already_settled"}), 409
    # One policy for every entry point: a live intent is eligible normally;
    # an expired intent is eligible only through exact, complete xPub recovery.
    # Do not let the legacy lifecycle helper pre-empt that recovery decision.
    allowed, late_xpub = _payment_intent_verification_policy(db, intent, product="mail")
    if not allowed:
        if intent["status"] == "pending" and not payment_intent_is_live(intent):
            db.execute(
                "UPDATE payment_intents SET status='expired' WHERE intent_id=? AND status='pending'",
                (intent_id,),
            )
            db.commit()
        return jsonify({
            "success": False,
            "error": "payment_intent_expired_or_not_recoverable",
            "message": "This payment request cannot be safely recovered. Preserve the transaction hash and contact support. Do not pay again.",
            "recovery_required": True,
        }), 410
    if (intent["plan"] or "") != plan_id:
        return jsonify({"success": False, "error": "Plan mismatch with payment intent"}), 400
    required_nch = int(intent["amount_nch"])


    # Anti-replay cross-product (mail + burn + invoice)
    if _tx_already_used(db, tx_hash, product="mail", intent_id=intent_id):
        return jsonify({"success": False, "error": "Transaction already used"}), 409

    # Pre-validate address allocation BEFORE on-chain verification so a doomed
    # request never leaves the user charged with no mailbox.
    if not client_token and custom_local:
        ok, err = _validate_custom_local(custom_local, tier.get("custom_mode"))
        if not ok:
            return jsonify({"success": False, "error": err}), 400
        if tier.get("custom_mode") == "full":
            candidate = f"{custom_local.lower().strip()}@{DOMAIN}"
            if db.execute(
                "SELECT 1 FROM mailboxes WHERE address = ?", (candidate,)
            ).fetchone():
                return jsonify({"success": False, "error": "Address already taken"}), 409

    # ── On-chain verification (no simulation) ─────────────────────────────
    try:
        chain = verify_nch_payment_on_chain(
            tx_hash,
            expected_address=intent["pay_address"],
            min_hours=required_nch,
            exact_amount=False,
            not_before=intent["created_at"],
            expected_chain_genesis_hash=intent["chain_genesis_hash"],
            allow_late_xpub_recovery=late_xpub,
        )
    except ExplorerUnavailable as e:
        body, status = _explorer_verification_unavailable_response(e)
        return jsonify(body), status
    except PaymentVerificationError as e:
        body, status = _payment_verification_failure_response(e)
        return jsonify(body), status

    try:
        _persist_verified_payment_address_credit(
            db, intent=intent, tx_hash=tx_hash, chain=chain, product="mail",
            plan=plan_id, fulfillment_reference=str(client_token or "new-mailbox"),
        )
    except Exception as exc:
        db.rollback()
        print(f"[PAY] mailbox payment address-credit journal failed: {type(exc).__name__}")
        return jsonify({"success": False, "error": "Blockchain payment was verified, but its permanent address receipt could not be saved. Keep the same TXID; do not pay again.", "recovery_required": True, "txid": tx_hash}), 503

    hours_received = int(chain["hours_received"])
    now = datetime.now(timezone.utc)
    owner_key = f"mail:{_client_device_id()}"
    try:
        # The network proof is obtained before locking SQLite. Once verified,
        # re-read all immutable intent fields under a writer lock and commit
        # address credit, TXID consumption and mailbox entitlement together.
        db.execute("BEGIN IMMEDIATE")
        current_intent = db.execute(
            "SELECT * FROM payment_intents WHERE intent_id=? AND product='mail'", (intent_id,)
        ).fetchone()
        if not _payment_intent_snapshot_unchanged(current_intent, intent):
            raise RuntimeError("Payment intent changed after chain verification")
        allowed_now, late_now = _payment_intent_verification_policy(db, current_intent, product="mail")
        if (not allowed_now or bool(chain.get("late_xpub_recovery")) and not bool(late_now)
                or current_intent["status"] not in ("pending", "expired")):
            raise PermissionError("Payment intent is no longer eligible")
        if _tx_already_used(db, tx_hash, product="mail", intent_id=intent_id):
            raise FileExistsError("Transaction already used")

        mailbox_id = None
        address = None
        public_token = None
        if client_token:
            mb = _mailbox_by_token(db, client_token)
            if not mb:
                raise LookupError("Upgrade target mailbox was not found")
            mailbox_id = mb["id"]
            address = mb["address"]
            public_token = mb["public_token"]
            current_tier = TIERS.get(mb["plan"], TIERS["free"])
            if float(tier.get("price_usdt", "0") or 0) < float(current_tier.get("price_usdt", "0") or 0):
                raise ValueError("Cannot downgrade an active mailbox")

        if not _claim_tx(
            db, tx_hash, "mail", amount_nch=hours_received, intent_id=intent_id,
            block_seq=chain.get("block_seq"), block_hash=chain.get("block_hash"),
            confirmations=chain.get("confirmations"),
        ):
            raise FileExistsError("Transaction already used")
        record_payment_address_credit(
            db, intent=current_intent, tx_hash=tx_hash, chain=chain,
            product="mail", plan=plan_id,
            fulfillment_reference=str(client_token or "new-mailbox"),
        )
        changed = db.execute(
            "UPDATE payment_intents SET status='paid',tx_hash=?,verified_at=? "
            "WHERE intent_id=? AND status IN ('pending','expired') AND product='mail'",
            (tx_hash, now.isoformat(), intent_id),
        )
        if changed.rowcount != 1:
            raise RuntimeError("Payment intent changed during settlement")

        new_expires = now + timedelta(minutes=tier["ttl_minutes"])
        if client_token:
            updated = db.execute(
                """UPDATE mailboxes SET plan=?,expires_at=?,max_messages=?,
                       device_id=COALESCE(device_id,?) WHERE id=?""",
                (tier["id"], new_expires.isoformat(), tier["max_messages"],
                 _client_device_id() if _client_device_id() != "anon" else None, mailbox_id),
            )
            if updated.rowcount != 1:
                raise RuntimeError("Mailbox upgrade target disappeared")
        else:
            # Keep address allocation and insert inside the same transaction.
            # A uniqueness collision retries only this savepoint, not the TXID.
            last_error = None
            for _attempt in range(5):
                candidate_address, err = _build_address(tier, custom_local)
                if err:
                    raise RuntimeError(f"Mailbox address allocation failed: {err}")
                candidate_token = _new_public_token()
                db.execute("SAVEPOINT mailbox_allocation")
                try:
                    db.execute(
                        """INSERT INTO mailboxes
                           (public_token,address,plan,created_at,expires_at,max_messages,device_id)
                           VALUES (?,?,?,?,?,?,?)""",
                        (candidate_token, candidate_address, tier["id"], now.isoformat(),
                         new_expires.isoformat(), tier["max_messages"],
                         _client_device_id() if _client_device_id() != "anon" else None),
                    )
                    mailbox_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
                    db.execute("RELEASE SAVEPOINT mailbox_allocation")
                    address, public_token = candidate_address, candidate_token
                    last_error = None
                    break
                except sqlite3.IntegrityError as exc:
                    db.execute("ROLLBACK TO SAVEPOINT mailbox_allocation")
                    db.execute("RELEASE SAVEPOINT mailbox_allocation")
                    last_error = exc
            if last_error is not None or mailbox_id is None:
                raise RuntimeError("Mailbox address allocation retries exhausted")

        db.execute(
            """INSERT INTO subscriptions
               (mailbox_id,plan,transaction_hash,amount_nch,activated_at,expires_at)
               VALUES (?,?,?,?,?,?)""",
            (mailbox_id, tier["id"], chain["txid"], hours_received, now.isoformat(), new_expires.isoformat()),
        )
        result = {
            "success": True,
            "message": "Payment verified on-chain. Plan activated.",
            "token": public_token,
            "address": address,
            "plan": tier["id"],
            "plan_label": tier["label"],
            "badge_class": tier["badge_class"],
            "max_messages": tier["max_messages"],
            "expires_at": new_expires.isoformat(),
            "hours_received": hours_received,
            "txid": chain["txid"],
            "explorer": chain["explorer"],
            "confirmations": chain["confirmations"],
            "confirmations_height": chain["confirmations"],
            "block_seq": chain["block_seq"],
        }
        record_payment_fulfillment(
            db, intent_id=intent_id, product="mail", owner_key=owner_key,
            fulfillment_kind="purchase_or_upgrade", resource_id=str(public_token or client_token),
            tx_hash=tx_hash, result=result, fulfilled_at=now.isoformat(),
        )
        db.commit()
    except FileExistsError:
        db.rollback()
        return jsonify({"success": False, "error": "Transaction already used"}), 409
    except PermissionError:
        db.rollback()
        return jsonify({"success": False, "error": "payment_intent_no_longer_eligible", "recovery_required": True}), 409
    except LookupError:
        db.rollback()
        return jsonify({
            "success": False,
            "error": "Payment destination resource was not found. No payment was consumed; keep the same TXID and contact support.",
            "recovery_required": True, "txid": tx_hash,
        }), 404
    except ValueError as exc:
        db.rollback()
        return jsonify({"success": False, "error": str(exc)}), 400
    except sqlite3.IntegrityError:
        db.rollback()
        return jsonify({"success": False, "error": "Transaction already used or entitlement conflict"}), 409
    except Exception as exc:
        db.rollback()
        print(f"[PAY] atomic address-credit settlement failed: {type(exc).__name__}")
        return jsonify({
            "success": False,
            "error": "Payment proof was verified but settlement needs recovery. Keep the same TXID; do not pay again.",
            "recovery_required": True, "txid": tx_hash,
        }), 503

    return jsonify(result)


# ==========================================================================
# 7. SUITE PRODUCTS
# ==========================================================================

burn_product.register(app, {
    "get_db": get_db,
    "jsonify": jsonify,
    "request": request,
    "HAS_FLASK": HAS_FLASK,
    "render_template": render_template if HAS_FLASK else None,
    "read_service_worker": lambda: open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "service-worker.js"), "rb").read(),
    "read_manifest": lambda: open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "manifest.webmanifest"), "rb").read(),
    "_rate_ok": _rate_ok,
    "_rate_key": _rate_key,
    "_client_ip": _client_ip,
    "_client_device_id": _client_device_id,
    "_tx_already_used": _tx_already_used,
    "_claim_tx": _claim_tx,
    "persist_payment_intent": persist_payment_intent,
    "_rate_global": _rate_global,
    "verify_nch_payment_on_chain": verify_nch_payment_on_chain,
    "_payment_intent_verification_policy": _payment_intent_verification_policy,
    "_payment_intent_snapshot_unchanged": _payment_intent_snapshot_unchanged,
    "_late_xpub_recovery_allowed": payment_intent_late_xpub_recovery_allowed,
    "_record_payment_address_credit": record_payment_address_credit,
    "_persist_verified_payment_address_credit": _persist_verified_payment_address_credit,
    "ExplorerUnavailable": ExplorerUnavailable,
    "PaymentVerificationError": PaymentVerificationError,
    "_normalize_txid": _normalize_txid,
    "_is_plausible_txid": _is_plausible_txid,
    "probe_explorer_cached": probe_explorer_cached,
    "_explorer_unavailable_payload": _explorer_unavailable_payload,
    "_enqueue_notification": notifications_product.enqueue_notification,
    "Path": Path,
    "json": json,
})

invoice_product.register(app, {
    "get_db": get_db,
    "jsonify": jsonify,
    "request": request,
    "HAS_FLASK": HAS_FLASK,
    "render_template": render_template if HAS_FLASK else None,
    "read_service_worker": lambda: open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "service-worker.js"), "rb").read(),
    "read_manifest": lambda: open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "manifest.webmanifest"), "rb").read(),
    "_rate_ok": _rate_ok,
    "_rate_key": _rate_key,
    "_tx_already_used": _tx_already_used,
    "_claim_tx": _claim_tx,
    "_rate_global": _rate_global,
    "_owner_key": _owner_key,
    "verify_nch_payment_on_chain": verify_nch_payment_on_chain,
    "_payment_intent_verification_policy": _payment_intent_verification_policy,
    "_payment_intent_snapshot_unchanged": _payment_intent_snapshot_unchanged,
    "_late_xpub_recovery_allowed": payment_intent_late_xpub_recovery_allowed,
    "_record_payment_address_credit": record_payment_address_credit,
    "_persist_verified_payment_address_credit": _persist_verified_payment_address_credit,
    "ExplorerUnavailable": ExplorerUnavailable,
    "PaymentVerificationError": PaymentVerificationError,
    "_normalize_txid": _normalize_txid,
    "_is_plausible_txid": _is_plausible_txid,
    "probe_explorer_cached": probe_explorer_cached,
    "_explorer_unavailable_payload": _explorer_unavailable_payload,
    "_enqueue_notification": notifications_product.enqueue_notification,
    "Path": Path,
    "json": json,
})

storage_product.register(app, {
    "get_db": get_db,
    "jsonify": jsonify,
    "request": request,
    "HAS_FLASK": HAS_FLASK,
    "render_template": render_template if HAS_FLASK else None,
    "read_service_worker": lambda: open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "service-worker.js"), "rb").read(),
    "read_manifest": lambda: open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "manifest.webmanifest"), "rb").read(),
    "_rate_ok": _rate_ok,
    "_rate_key": _rate_key,
    "_rate_global": _rate_global,
    "_client_ip": _client_ip,
    "_client_device_id": _client_device_id,
    "_claim_tx": _claim_tx,
    "_tx_already_used": _tx_already_used,
    "verify_nch_payment_on_chain": verify_nch_payment_on_chain,
    "_payment_intent_verification_policy": _payment_intent_verification_policy,
    "_payment_intent_snapshot_unchanged": _payment_intent_snapshot_unchanged,
    "_late_xpub_recovery_allowed": payment_intent_late_xpub_recovery_allowed,
    "_record_payment_address_credit": record_payment_address_credit,
    "_persist_verified_payment_address_credit": _persist_verified_payment_address_credit,
    "ExplorerUnavailable": ExplorerUnavailable,
    "PaymentVerificationError": PaymentVerificationError,
    "_normalize_txid": _normalize_txid,
    "_is_plausible_txid": _is_plausible_txid,
    "probe_explorer_cached": probe_explorer_cached,
    "_explorer_unavailable_payload": _explorer_unavailable_payload,
    "_enqueue_notification": notifications_product.enqueue_notification,
})

wormhole_product.register(app, {
    "get_db": get_db,
    "jsonify": jsonify,
    "request": request,
    "HAS_FLASK": HAS_FLASK,
    "render_template": render_template if HAS_FLASK else None,
    "read_service_worker": lambda: open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "service-worker.js"), "rb").read(),
    "read_manifest": lambda: open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "manifest.webmanifest"), "rb").read(),
    "_rate_ok": _rate_ok,
    "_rate_key": _rate_key,
    "_rate_global": _rate_global,
    "_client_device_id": _client_device_id,
    "_claim_tx": _claim_tx,
    "_tx_already_used": _tx_already_used,
    "verify_nch_payment_on_chain": verify_nch_payment_on_chain,
    "_payment_intent_verification_policy": _payment_intent_verification_policy,
    "_payment_intent_snapshot_unchanged": _payment_intent_snapshot_unchanged,
    "_late_xpub_recovery_allowed": payment_intent_late_xpub_recovery_allowed,
    "_record_payment_address_credit": record_payment_address_credit,
    "_persist_verified_payment_address_credit": _persist_verified_payment_address_credit,
    "ExplorerUnavailable": ExplorerUnavailable,
    "PaymentVerificationError": PaymentVerificationError,
    "_normalize_txid": _normalize_txid,
    "_is_plausible_txid": _is_plausible_txid,
    "_explorer_unavailable_payload": _explorer_unavailable_payload,
    "_enqueue_notification": notifications_product.enqueue_notification,
})

ssh_product.register(app, {
    "get_db": get_db,
    "jsonify": jsonify,
    "request": request,
    "HAS_FLASK": HAS_FLASK,
    "render_template": render_template if HAS_FLASK else None,
    "read_service_worker": lambda: open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "service-worker.js"), "rb").read(),
    "read_manifest": lambda: open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "manifest.webmanifest"), "rb").read(),
    "_rate_ok": _rate_ok,
    "_rate_key": _rate_key,
    "_rate_global": _rate_global,
    "_client_device_id": _client_device_id,
    "_owner_key": _owner_key,
    "_claim_tx": _claim_tx,
    "_tx_already_used": _tx_already_used,
    "verify_nch_payment_on_chain": verify_nch_payment_on_chain,
    "_payment_intent_verification_policy": _payment_intent_verification_policy,
    "_payment_intent_snapshot_unchanged": _payment_intent_snapshot_unchanged,
    "_late_xpub_recovery_allowed": payment_intent_late_xpub_recovery_allowed,
    "_record_payment_address_credit": record_payment_address_credit,
    "_persist_verified_payment_address_credit": _persist_verified_payment_address_credit,
    "ExplorerUnavailable": ExplorerUnavailable,
    "PaymentVerificationError": PaymentVerificationError,
    "_normalize_txid": _normalize_txid,
    "_is_plausible_txid": _is_plausible_txid,
    "_explorer_unavailable_payload": _explorer_unavailable_payload,
    "_enqueue_notification": notifications_product.enqueue_notification,
})

voip_product.register(app, {
    "get_db": get_db,
    "jsonify": jsonify,
    "request": request,
    "HAS_FLASK": HAS_FLASK,
    "render_template": render_template if HAS_FLASK else None,
    "read_service_worker": lambda: open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "service-worker.js"), "rb").read(),
    "read_manifest": lambda: open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "manifest.webmanifest"), "rb").read(),
    "_claim_tx": _claim_tx,
    "_tx_already_used": _tx_already_used,
    "_rate_ok": _rate_ok,
    "_rate_key": _rate_key,
    "_rate_global": _rate_global,
    "verify_nch_payment_on_chain": verify_nch_payment_on_chain,
    "_payment_intent_verification_policy": _payment_intent_verification_policy,
    "_payment_intent_snapshot_unchanged": _payment_intent_snapshot_unchanged,
    "_late_xpub_recovery_allowed": payment_intent_late_xpub_recovery_allowed,
    "_record_payment_address_credit": record_payment_address_credit,
    "_persist_verified_payment_address_credit": _persist_verified_payment_address_credit,
    "ExplorerUnavailable": ExplorerUnavailable,
    "PaymentVerificationError": PaymentVerificationError,
    "_normalize_txid": _normalize_txid,
    "_is_plausible_txid": _is_plausible_txid,
    "_explorer_unavailable_payload": _explorer_unavailable_payload,
})

notifications_product.register(app, {
    "get_db": get_db,
    "jsonify": jsonify,
    "request": request,
    "_rate_ok": _rate_ok,
    "_rate_global": _rate_global,
    "_rate_key": _rate_key,
    # Reuse the exact paired-device P-256 verifier; service alert registration
    # is a distinct purpose and storage namespace, not a second identity system.
    "_native_verify_signature": voip_product._verify_signature_bytes,
})

# NESS Console — merged from Jeff build; control endpoints disabled by default.
if HAS_FLASK:
    console_product.register(app, {
        "jsonify": jsonify,
        "request": request,
        "render_template": render_template if HAS_FLASK else None,
        "_rate_ok": _rate_ok,
        "_rate_key": _rate_key,
        "smtp_available": HAS_AIOSMTPD,
        "smtp_port": lambda: _smtp_bound_port,
        "smtp_start": start_smtp_server,
        "smtp_stop": lambda: False,  # no safe SMTP stop lifecycle exists yet
        "http_port": HTTP_PORT,
    })







# ==========================================================================
# 8. ENTRY POINT
# ==========================================================================

if __name__ == "__main__":
    try:
        burn_product._init_burn_schema()
    except Exception as exc:
        print(f"[BURN] schema init: {exc}")
    try:
        invoice_product._init_invoice_schema()
    except Exception as exc:
        print(f"[INVOICE] schema init: {exc}")
    try:
        start_runtime_services(require_smtp=False)
    except Exception as exc:
        print(f"[RUNTIME] startup warning: {type(exc).__name__}")

    print("=" * 60)
    print("  NESS Suite")
    print("=" * 60)
    print(f"  Domain           : {DOMAIN}")
    print(f"  Database         : {DB_PATH}")
    try:
        _c = _open_db()
        inv_u = _c.execute("SELECT COUNT(*) FROM invoices WHERE status='unpaid'").fetchone()[0]
        br_a = _c.execute("SELECT COUNT(*) FROM burn_drops WHERE status='active'").fetchone()[0]
        mb = _c.execute("SELECT COUNT(*) FROM mailboxes").fetchone()[0]
        _c.close()
        print(f"  Persisted        : mailboxes={mb}  unpaid_invoices={inv_u}  active_burns={br_a}")
    except Exception as _exc:
        print(f"  Persisted        : (counts unavailable: {_exc})")
    print(f"  Payment mode     : {'xPub per-intent (fail-closed)' if NCH_XPUB_ENABLED else 'legacy shared address'}")
    print(f"  Explorer         : {NESS_EXPLORER_URLS[0]}")
    print(f"  HTTP             : http://{HTTP_HOST}:{HTTP_PORT}")
    print(f"  SMTP             : {'enabled' if HAS_AIOSMTPD else 'disabled'}")
    print(f"  Flask            : {'yes' if HAS_FLASK else 'stdlib fallback'}")
    print("  Plans:")
    for pid, t in TIERS.items():
        print(f"    · {t['label']:10s}  {t['ttl_minutes']:>6d} min  "
              f"{t['max_messages']:>4d} msg  {float(t.get('price_usdt', '0')):>7.2f} USDT")
    print("=" * 60)

    # Non-blocking explorer probe — fills cache without delaying HTTP bind
    def _bg_probe():
        ok, detail = probe_explorer()
        with _probe_lock:
            _probe_cache["at"] = time.time()
            _probe_cache["ok"] = ok
            _probe_cache["detail"] = detail
        print(f"  Explorer status  : {'OK' if ok else 'DOWN'} {detail}")

    threading.Thread(target=_bg_probe, daemon=True).start()

    # Production default: debug off. Dev: FLASK_DEBUG=1 python app.py
    # No payment bypass — verify against real PrivateNess chain (NCH).
    _debug = os.environ.get("FLASK_DEBUG") == "1"
    app.run(
        host=HTTP_HOST,
        port=HTTP_PORT,
        debug=_debug,
        use_reloader=False,
    )
