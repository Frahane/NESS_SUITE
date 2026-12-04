#!/usr/bin/env python3
"""Reference NESS Burn webhook receiver with HMAC, freshness and replay defense.

Development/reference server only. Put production receivers behind a trusted
HTTPS-capable WSGI/ASGI server and keep the SQLite idempotency write in the
same transaction as the business side effect it protects.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import sqlite3
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ENDPOINT_ID = os.environ.get("NESS_BURN_WEBHOOK_ENDPOINT_ID", "").strip()
SIGNING_SECRET = os.environ.get("NESS_BURN_WEBHOOK_SECRET", "").strip()
DB_PATH = Path(os.environ.get("NESS_BURN_WEBHOOK_DB", "./burn-webhook-receiver.sqlite3"))
BIND_HOST = os.environ.get("NESS_BURN_WEBHOOK_BIND", "127.0.0.1")
BIND_PORT = int(os.environ.get("NESS_BURN_WEBHOOK_PORT", "8787"))
MAX_BODY = 256 * 1024
MAX_CLOCK_SKEW = 300
ID_RE = re.compile(r"^[A-Za-z0-9_-]{12,96}$")
EVENT_RE = re.compile(r"^[a-z][a-z0-9_.-]{1,63}$")
SIG_RE = re.compile(r"^v1=([0-9a-f]{64})$")


def init_db() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DB_PATH) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=FULL")
        db.execute("""CREATE TABLE IF NOT EXISTS processed_webhooks (
            delivery_id TEXT PRIMARY KEY,
            endpoint_id TEXT NOT NULL,
            event_type TEXT NOT NULL,
            body_sha256 TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            received_at INTEGER NOT NULL
        )""")


def verify_and_record(headers, raw_body: bytes) -> tuple[bool, bool]:
    """Return (accepted, duplicate); raise ValueError for invalid/replayed input."""
    endpoint_id = headers.get("X-Ness-Webhook-Endpoint", "")
    event_type = headers.get("X-Ness-Webhook-Event", "")
    delivery_id = headers.get("X-Ness-Webhook-Delivery", "")
    timestamp = headers.get("X-Ness-Webhook-Timestamp", "")
    supplied = headers.get("X-Ness-Webhook-Signature", "")
    if endpoint_id != ENDPOINT_ID or not ID_RE.fullmatch(delivery_id) or not EVENT_RE.fullmatch(event_type):
        raise ValueError("invalid webhook identity headers")
    if not timestamp.isascii() or not timestamp.isdigit() or len(timestamp) > 12:
        raise ValueError("invalid webhook timestamp")
    if abs(int(time.time()) - int(timestamp)) > MAX_CLOCK_SKEW:
        raise ValueError("stale webhook timestamp")
    match = SIG_RE.fullmatch(supplied)
    if not match:
        raise ValueError("invalid webhook signature format")
    signed = (timestamp.encode("ascii") + b"." + delivery_id.encode("ascii") + b"." +
              event_type.encode("ascii") + b"." + endpoint_id.encode("ascii") + b"." + raw_body)
    expected = hmac.new(SIGNING_SECRET.encode("utf-8"), signed, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, match.group(1)):
        raise ValueError("webhook signature mismatch")
    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("invalid webhook JSON") from exc
    if not isinstance(payload, dict) or payload.get("id") != delivery_id or payload.get("type") != event_type:
        raise ValueError("webhook body/header mismatch")

    digest = hashlib.sha256(raw_body).hexdigest()
    payload_json = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    with sqlite3.connect(DB_PATH, timeout=5, isolation_level=None) as db:
        db.execute("PRAGMA busy_timeout=5000")
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT endpoint_id,event_type,body_sha256 FROM processed_webhooks WHERE delivery_id=?",
            (delivery_id,),
        ).fetchone()
        if row:
            db.rollback()
            if row != (endpoint_id, event_type, digest):
                raise ValueError("delivery id replayed with different content")
            return True, True
        # In a production integration, insert the business effect in this same
        # transaction so duplicate deliveries cannot repeat a side effect.
        db.execute(
            "INSERT INTO processed_webhooks(delivery_id,endpoint_id,event_type,body_sha256,payload_json,received_at) VALUES(?,?,?,?,?,?)",
            (delivery_id, endpoint_id, event_type, digest, payload_json, int(time.time())),
        )
        db.commit()
    return True, False


class Handler(BaseHTTPRequestHandler):
    server_version = "NessBurnWebhookReference/1.0"

    def do_POST(self):  # noqa: N802 - BaseHTTPRequestHandler contract
        if self.path != "/webhooks/ness-burn":
            self.send_error(404)
            return
        if self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json":
            self.send_error(415)
            return
        try:
            length = int(self.headers.get("Content-Length", "-1"))
        except ValueError:
            length = -1
        if length < 0 or length > MAX_BODY:
            self.send_error(413)
            return
        raw_body = self.rfile.read(length)
        if len(raw_body) != length:
            self.send_error(400)
            return
        try:
            _accepted, duplicate = verify_and_record(self.headers, raw_body)
        except ValueError:
            self.send_response(401)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(b'{"success":false,"error":"invalid_webhook"}')
            return
        response = json.dumps({"success": True, "duplicate": duplicate}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(response)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(response)

    def log_message(self, _format, *_args):
        # Do not log request headers, signatures, secrets or payload data.
        return


def main() -> None:
    if len(SIGNING_SECRET) < 32 or not ENDPOINT_ID:
        raise SystemExit("Set NESS_BURN_WEBHOOK_ENDPOINT_ID and NESS_BURN_WEBHOOK_SECRET first")
    init_db()
    print(f"Reference receiver listening on http://{BIND_HOST}:{BIND_PORT}/webhooks/ness-burn")
    ThreadingHTTPServer((BIND_HOST, BIND_PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
