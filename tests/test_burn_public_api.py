"""Integration tests for the paid NESS Burn Developer API."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path

import pytest

try:
    from flask import Flask, g, jsonify, request
    HAS_TEST_FLASK = True
except ImportError:
    Flask = g = jsonify = request = None
    HAS_TEST_FLASK = False

import config
import burn_public_api as api


class ExplorerUnavailable(Exception):
    pass


class PaymentVerificationError(Exception):
    http_status = 400


def _schema(path: Path) -> None:
    db = sqlite3.connect(path)
    db.executescript(
        """
        CREATE TABLE payment_intents (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            intent_id TEXT UNIQUE NOT NULL,
            plan TEXT NOT NULL,
            amount_nch INTEGER NOT NULL,
            pay_address TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            tx_hash TEXT,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            verified_at TEXT,
            product TEXT NOT NULL
        );
        CREATE TABLE used_transactions (
            tx_hash TEXT PRIMARY KEY,
            product TEXT NOT NULL,
            intent_id TEXT NOT NULL,
            amount_nch INTEGER NOT NULL,
            block_seq INTEGER NOT NULL,
            block_hash TEXT NOT NULL,
            confirmations INTEGER NOT NULL
        );
        CREATE TABLE payment_checkout_keys (
            product TEXT NOT NULL, checkout_owner TEXT NOT NULL, checkout_key TEXT NOT NULL,
            intent_id TEXT NOT NULL UNIQUE, plan TEXT NOT NULL, amount_nch INTEGER NOT NULL,
            created_at TEXT NOT NULL, PRIMARY KEY(product,checkout_owner,checkout_key)
        );
        CREATE TABLE burn_drops (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            public_token TEXT UNIQUE NOT NULL,
            plan TEXT NOT NULL,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            max_downloads INTEGER NOT NULL,
            download_count INTEGER NOT NULL DEFAULT 0,
            burn_after INTEGER NOT NULL DEFAULT 0,
            password_hash TEXT,
            transaction_hash TEXT UNIQUE,
            amount_nch REAL,
            status TEXT NOT NULL DEFAULT 'active',
            total_bytes INTEGER NOT NULL DEFAULT 0,
            files_json TEXT NOT NULL DEFAULT '[]',
            allow_view INTEGER NOT NULL DEFAULT 1,
            allow_download INTEGER NOT NULL DEFAULT 1,
            creator_key TEXT,
            enc_meta TEXT
        );
        """
    )
    db.commit()
    db.close()


@pytest.fixture()
def burn_api_app(tmp_path, monkeypatch):
    if not HAS_TEST_FLASK:
        pytest.skip("Flask is not installed in this source-audit environment")
    db_path = tmp_path / "burn-api-test.sqlite3"
    storage = tmp_path / "burn-storage"
    storage.mkdir(mode=0o700)
    _schema(db_path)
    monkeypatch.setattr(config, "DB_PATH", str(db_path))
    monkeypatch.setattr(config, "BURN_STORAGE_DIR", str(storage))
    monkeypatch.setattr(config, "BURN_API_ENABLED", True)
    monkeypatch.setattr(config, "BURN_API_KEY_PEPPER", "test-only-pepper-with-more-than-32-bytes")
    monkeypatch.setattr(config, "BURN_API_RATE_LIMIT_PEPPER", "test-only-independent-rate-limit-pepper")
    monkeypatch.setattr(config, "NCH_XPUB_ENABLED", True)
    monkeypatch.setattr(config, "NCH_ACCOUNT_XPUB", "xpub-test-account")
    monkeypatch.setattr(config, "NCH_XPUB_WALLET_ID", "privateness-treasury")
    monkeypatch.setattr(config, "NESS_EXPLORER_URLS", ["https://ness-explorer.example.test"])
    monkeypatch.setattr(config, "BURN_API_MONTH_PRICE_USDT", "0.59")
    monkeypatch.setattr(config, "BURN_API_MONTH_PRICE_NCH", 0)
    monkeypatch.setattr(config, "BURN_API_MONTH_DAYS", 30)
    monkeypatch.setenv("NESS_XBTS_ORACLE_ENABLED", "1")
    monkeypatch.setenv("NESS_XBTS_PRICING_ACTIVATION_CONFIRMED", "1")
    monkeypatch.setattr(config, "BURN_API_MONTHLY_REQUESTS", 30)
    monkeypatch.setattr(config, "BURN_API_MONTHLY_DROPS", 3)
    monkeypatch.setattr(config, "BURN_API_MONTHLY_BYTES_MB", 10)
    monkeypatch.setattr(config, "BURN_API_MAX_DROP_MB", 2)
    monkeypatch.setattr(config, "BURN_API_MAX_FILES_PER_DROP", 3)

    app = Flask(__name__)
    app.config.update(TESTING=True, MAX_CONTENT_LENGTH=3 * 1024 * 1024)

    def get_db():
        if "burn_test_db" not in g:
            conn = sqlite3.connect(db_path, timeout=5)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA busy_timeout=5000")
            g.burn_test_db = conn
        return g.burn_test_db

    @app.teardown_appcontext
    def close_db(_error=None):
        conn = g.pop("burn_test_db", None)
        if conn is not None:
            conn.close()

    def persist_intent(db, *, intent_id, product, plan, amount_nch, created_at, expires_at, commit=True,
                       checkout_key=None, checkout_owner=None):
        db.execute("BEGIN IMMEDIATE")
        if checkout_key is not None:
            mapped = db.execute(
                "SELECT intent_id,plan,amount_nch FROM payment_checkout_keys WHERE product=? AND checkout_owner=? AND checkout_key=?",
                (product, checkout_owner, checkout_key),
            ).fetchone()
            if mapped:
                if mapped["plan"] != plan or int(mapped["amount_nch"]) != int(amount_nch):
                    raise RuntimeError("checkout key binding conflict")
                existing = db.execute("SELECT * FROM payment_intents WHERE intent_id=?", (mapped["intent_id"],)).fetchone()
                if not existing:
                    raise RuntimeError("checkout intent missing")
                return {
                    "intent_id": existing["intent_id"], "pay_address": existing["pay_address"],
                    "amount_nch": existing["amount_nch"], "plan": existing["plan"],
                    "expires_at": existing["expires_at"], "status": existing["status"],
                    "resumed": True,
                }
        db.execute(
            "INSERT INTO payment_intents(intent_id,plan,amount_nch,pay_address,status,created_at,expires_at,product) VALUES(?,?,?,'nch-test-address','pending',?,?,?)",
            (intent_id, plan, amount_nch, created_at, expires_at, product),
        )
        if checkout_key is not None:
            db.execute(
                "INSERT INTO payment_checkout_keys(product,checkout_owner,checkout_key,intent_id,plan,amount_nch,created_at) VALUES(?,?,?,?,?,?,?)",
                (product, checkout_owner, checkout_key, intent_id, plan, amount_nch, created_at),
            )
        if commit:
            db.commit()
        return {
            "intent_id": intent_id, "pay_address": "nch-test-address", "amount_nch": amount_nch,
            "plan": plan, "expires_at": expires_at, "status": "pending", "resumed": False,
        }

    def already_used(db, tx_hash, *, product=None, intent_id=None):
        return db.execute("SELECT 1 FROM used_transactions WHERE tx_hash=?", (tx_hash,)).fetchone() is not None

    def claim_tx(db, tx_hash, product, amount_nch=None, ref_id=None, *, intent_id=None, block_seq=None, block_hash=None, confirmations=None):
        try:
            db.execute(
                "INSERT INTO used_transactions(tx_hash,product,intent_id,amount_nch,block_seq,block_hash,confirmations) VALUES(?,?,?,?,?,?,?)",
                (tx_hash, product, intent_id, amount_nch, block_seq, block_hash, confirmations),
            )
            return True
        except sqlite3.IntegrityError:
            return False

    def destroy_drop(db, row):
        db.execute("UPDATE burn_drops SET status='burned',files_json='[]' WHERE id=?", (row["id"],))
        db.commit()

    def verify_nch(*_args, **_kwargs):
        return {"block_seq": 123, "block_hash": "a" * 64, "confirmations": 8}

    api.register(app, {
        "get_db": get_db,
        "jsonify": jsonify,
        "request": request,
        "HAS_FLASK": True,
        "_rate_ok": lambda *_a, **_kw: True,
        "_rate_key": lambda value: value,
        "_rate_global": lambda *_a, **_kw: True,
        "_client_device_id": lambda: str(request.headers.get("X-Device-Id") or "deviceid0123456789abcdef"),
        "persist_payment_intent": persist_intent,
        "verify_nch_payment_on_chain": verify_nch,
        "ExplorerUnavailable": ExplorerUnavailable,
        "PaymentVerificationError": PaymentVerificationError,
        "_normalize_txid": lambda value: str(value or "").strip().lower(),
        "_is_plausible_txid": lambda value: bool(__import__("re").fullmatch(r"[0-9a-f]{64}", str(value or ""))),
        "_explorer_unavailable_payload": lambda _exc: {"success": False, "error": "explorer_unavailable"},
        "_tx_already_used": already_used,
        "_claim_tx": claim_tx,
        "_sanitize_filename": lambda name: Path(str(name or "file.bin")).name[:180],
        "_drop_dir": lambda token: storage / token,
        "_parse_enc_meta": lambda raw: raw if raw and len(raw) < 4096 else None,
        "_hash_password": lambda value: "test-hash:" + value,
        "_destroy_drop": destroy_drop,
    })
    return app, db_path, storage


def _json(client, path, body):
    return client.post(path, json=body, headers={"X-Device-Id": "deviceid0123456789abcdef"})


def _checkout_key(seed):
    return ("checkout_key_" + str(seed).replace("-", "_") + "_0123456789abcdef")[:64].ljust(32, "x")


def _activate(client):
    intent_response = _json(client, "/api/burn/api/intent", {"checkout_key": _checkout_key("activate_new")})
    assert intent_response.status_code == 200
    intent = intent_response.get_json()
    assert intent_response.headers.get("Cache-Control", "").startswith("no-store")
    assert intent["amount_nch"] == 5000
    assert intent["plan"] == "month"
    assert len(intent["license_secret"]) == 43
    tx_hash = "1" * 64
    verify_response = _json(client, "/api/burn/api/verify", {
        "license_id": intent["license_id"],
        "license_secret": intent["license_secret"],
        "intent_id": intent["intent_id"],
        "tx_hash": tx_hash,
    })
    assert verify_response.status_code == 200
    issued = verify_response.get_json()
    assert issued["success"] is True
    assert issued["api_key"].startswith("nburn_live_")
    return intent, issued


def test_burn_api_intent_resumes_same_license_secret_and_payment_address(burn_api_app):
    app, db_path, _storage = burn_api_app
    client = app.test_client()
    key = _checkout_key("network_response_lost")
    first = _json(client, "/api/burn/api/intent", {"checkout_key": key})
    assert first.status_code == 200
    first_data = first.get_json()
    second = _json(client, "/api/burn/api/intent", {"checkout_key": key})
    assert second.status_code == 200
    second_data = second.get_json()
    assert second_data["resumed"] is True
    assert second_data["intent_id"] == first_data["intent_id"]
    assert second_data["license_id"] == first_data["license_id"]
    assert second_data["license_secret"] == first_data["license_secret"]
    assert second_data["pay_address"] == first_data["pay_address"]
    db = sqlite3.connect(db_path)
    try:
        assert db.execute("SELECT COUNT(*) FROM payment_intents WHERE product='burn_api'").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM burn_api_payments").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM burn_api_licenses").fetchone()[0] == 1
    finally:
        db.close()


def test_burn_api_pending_recovery_secret_is_encrypted_and_erased_on_activation(burn_api_app):
    app, db_path, _storage = burn_api_app
    client = app.test_client()
    intent = _json(client, "/api/burn/api/intent", {"checkout_key": _checkout_key("secret_ciphertext")}).get_json()
    db = sqlite3.connect(db_path)
    db.row_factory = sqlite3.Row
    pending = db.execute("SELECT secret_hash,pending_secret_ciphertext FROM burn_api_licenses WHERE license_id=?", (intent["license_id"],)).fetchone()
    assert pending["pending_secret_ciphertext"]
    assert intent["license_secret"] not in pending["pending_secret_ciphertext"]
    db.close()
    verified = _json(client, "/api/burn/api/verify", {
        "license_id": intent["license_id"], "license_secret": intent["license_secret"],
        "intent_id": intent["intent_id"], "tx_hash": "a" * 64,
    })
    assert verified.status_code == 200
    db = sqlite3.connect(db_path)
    try:
        assert db.execute("SELECT pending_secret_ciphertext FROM burn_api_licenses WHERE license_id=?", (intent["license_id"],)).fetchone()[0] is None
    finally:
        db.close()


def test_paid_license_activation_and_bearer_auth(burn_api_app):
    app, db_path, _storage = burn_api_app
    client = app.test_client()
    intent, issued = _activate(client)
    db = sqlite3.connect(db_path)
    db.row_factory = sqlite3.Row
    license_row = db.execute("SELECT * FROM burn_api_licenses WHERE license_id=?", (intent["license_id"],)).fetchone()
    key_row = db.execute("SELECT * FROM burn_api_keys WHERE license_id=?", (intent["license_id"],)).fetchone()
    payment = db.execute("SELECT * FROM burn_api_payments WHERE intent_id=?", (intent["intent_id"],)).fetchone()
    assert license_row["status"] == "active"
    assert payment["status"] == "paid"
    assert issued["api_key"] not in key_row["key_hash"]
    assert key_row["key_hash"] != issued["api_key"]
    db.close()

    status = client.get("/api/v1/burn/status", headers={"Authorization": "Bearer " + issued["api_key"]})
    assert status.status_code == 200
    assert status.get_json()["license"]["plan"] == "month"
    assert status.get_json()["license"]["usage"]["requests"] == 1
    assert client.get("/api/v1/burn/status").status_code == 401
    catalog = client.get("/api/v1/burn/catalog")
    assert catalog.status_code == 200
    assert catalog.get_json()["product"]["available"] is True
    assert catalog.get_json()["product"]["price_nch"] == 5000
    assert catalog.headers.get("Cache-Control") == "public, max-age=60"


def test_rotation_revokes_every_previous_key(burn_api_app):
    app, _db_path, _storage = burn_api_app
    client = app.test_client()
    intent, issued = _activate(client)
    rotated = _json(client, "/api/burn/api/keys", {
        "license_id": intent["license_id"], "license_secret": intent["license_secret"], "action": "rotate"
    })
    assert rotated.status_code == 200
    fresh = rotated.get_json()["api_key"]
    assert fresh != issued["api_key"]
    old_status = client.get("/api/v1/burn/status", headers={"Authorization": "Bearer " + issued["api_key"]})
    new_status = client.get("/api/v1/burn/status", headers={"Authorization": "Bearer " + fresh})
    assert old_status.status_code == 401
    assert new_status.status_code == 200


def test_client_encrypted_month_drop_create_list_and_delete(burn_api_app):
    app, _db_path, _storage = burn_api_app
    client = app.test_client()
    intent, issued = _activate(client)
    envelope = json.dumps({"v": 1, "alg": "AES-GCM-256", "wrap": {
        "mode": "link", "iv": __import__("base64").b64encode(b"i" * 12).decode(),
        "ct": __import__("base64").b64encode(b"c" * 48).decode()
    }})
    upload = client.post(
        "/api/v1/burn/drops",
        headers={"Authorization": "Bearer " + issued["api_key"], "Idempotency-Key": "api-upload-0000000000001"},
        data={"enc_meta": envelope, "allow_view": "1", "allow_download": "1", "files": (BytesIO(b"x" * 32), "ciphertext.bin")},
        content_type="multipart/form-data",
    )
    assert upload.status_code == 201, upload.get_json()
    drop = upload.get_json()
    assert drop["plan"] == "month"
    assert drop["encrypted"] is True
    assert drop["files"][0]["sha256"]
    assert (Path(_storage) / drop["token"] / "ciphertext.bin").is_file()

    replay = client.post(
        "/api/v1/burn/drops",
        headers={"Authorization": "Bearer " + issued["api_key"], "Idempotency-Key": "api-upload-0000000000001"},
        data={"enc_meta": envelope, "allow_view": "1", "allow_download": "1", "files": (BytesIO(b"x" * 32), "ciphertext.bin")},
        content_type="multipart/form-data",
    )
    assert replay.status_code == 201
    assert replay.headers.get("Idempotency-Replayed") == "true"
    assert replay.get_json()["token"] == drop["token"]

    conflict = client.post(
        "/api/v1/burn/drops",
        headers={"Authorization": "Bearer " + issued["api_key"], "Idempotency-Key": "api-upload-0000000000001"},
        data={"enc_meta": envelope, "allow_view": "1", "allow_download": "1", "files": (BytesIO(b"y" * 32), "ciphertext.bin")},
        content_type="multipart/form-data",
    )
    assert conflict.status_code == 409
    listing = client.get("/api/v1/burn/drops", headers={"Authorization": "Bearer " + issued["api_key"]})
    assert listing.status_code == 200
    assert listing.get_json()["items"][0]["token"] == drop["token"]

    deleted = client.delete(f"/api/v1/burn/drops/{drop['token']}", headers={"Authorization": "Bearer " + issued["api_key"]})
    assert deleted.status_code == 200
    metadata = client.get(f"/api/v1/burn/drops/{drop['token']}", headers={"Authorization": "Bearer " + issued["api_key"]})
    assert metadata.status_code == 404


def test_api_key_scope_blocks_write_and_disabled_api_fails_closed(burn_api_app, monkeypatch):
    app, _db_path, _storage = burn_api_app
    client = app.test_client()
    intent, issued = _activate(client)
    read_key = _json(client, "/api/burn/api/keys", {
        "license_id": intent["license_id"], "license_secret": intent["license_secret"],
        "action": "create", "label": "read-only", "scopes": ["drops:read"]
    })
    assert read_key.status_code == 200
    blocked = client.post("/api/v1/burn/drops", headers={"Authorization": "Bearer " + read_key.get_json()["api_key"]}, data={})
    assert blocked.status_code == 403
    monkeypatch.setattr(config, "BURN_API_ENABLED", False)
    disabled = client.get("/api/v1/burn/status", headers={"Authorization": "Bearer " + issued["api_key"]})
    assert disabled.status_code == 503
    # Revocation remains available during an operator-disabled state.
    revoked = _json(client, "/api/burn/api/keys", {
        "license_id": intent["license_id"], "license_secret": intent["license_secret"], "action": "revoke_license"
    })
    assert revoked.status_code == 200
    assert revoked.get_json()["revoked"] is True


def test_duplicate_chain_transaction_cannot_activate_another_license(burn_api_app):
    app, _db_path, _storage = burn_api_app
    client = app.test_client()
    _first_intent, _first_issued = _activate(client)
    second = _json(client, "/api/burn/api/intent", {"checkout_key": _checkout_key("activate_second")})
    new_intent = second.get_json()
    replay = _json(client, "/api/burn/api/verify", {
        "license_id": new_intent["license_id"], "license_secret": new_intent["license_secret"],
        "intent_id": new_intent["intent_id"], "tx_hash": "1" * 64
    })
    assert replay.status_code == 409
    assert replay.get_json()["error"] == "transaction_already_used"



def test_key_digest_is_domain_separated_and_never_plaintext(monkeypatch):
    monkeypatch.setattr(config, "BURN_API_KEY_PEPPER", "x" * 48)
    a = api._digest("api-key", "same-secret")
    b = api._digest("license", "same-secret")
    assert a != b
    assert len(a) == 64
    assert "same-secret" not in a
    assert api._secret_matches("api-key", "same-secret", a)
    assert not api._secret_matches("license", "same-secret", a)


def test_key_digest_fails_closed_without_32_byte_pepper(monkeypatch):
    monkeypatch.setattr(config, "BURN_API_KEY_PEPPER", "short")
    with pytest.raises(RuntimeError):
        api._digest("api-key", "secret")


def test_public_catalog_exposes_limits_but_never_pepper(monkeypatch):
    monkeypatch.setattr(config, "BURN_API_ENABLED", True)
    monkeypatch.setattr(config, "BURN_API_KEY_PEPPER", "z" * 64)
    monkeypatch.setattr(config, "BURN_API_RATE_LIMIT_PEPPER", "independent-rate-limit-secret-with-32-bytes")
    monkeypatch.setattr(config, "BURN_API_MAX_DROP_MB", 2)
    monkeypatch.setattr(config, "BURN_API_MONTH_PRICE_USDT", "0.59")
    monkeypatch.setattr(config, "NCH_XPUB_ENABLED", True)
    monkeypatch.setattr(config, "NCH_ACCOUNT_XPUB", "xpub-test-account")
    monkeypatch.setattr(config, "NCH_XPUB_WALLET_ID", "privateness-treasury")
    monkeypatch.setattr(config, "NESS_EXPLORER_URLS", ["https://ness-explorer.example.test"])
    monkeypatch.setenv("NESS_XBTS_ORACLE_ENABLED", "1")
    monkeypatch.setenv("NESS_XBTS_PRICING_ACTIVATION_CONFIRMED", "1")
    monkeypatch.setattr("catalog_pricing.quote_catalog_prices", lambda product: {"quotes": {"month": {"status": "quoted", "amount_nch": "59000"}}})
    catalog = api.public_catalog()
    assert catalog["available"] is True
    assert catalog["price_nch"] == "59000"
    assert catalog["price_status"] == "quoted"
    assert "price_usdt" not in catalog
    assert "price_currency" not in catalog
    assert catalog["settlement_asset"] == "NCH"
    assert catalog["duration_days"] == 30
    assert catalog["limits"]["max_drop_bytes"] == 2 * 1024 * 1024
    assert "pepper" not in json.dumps(catalog).lower()
    monkeypatch.setattr(config, "BURN_API_KEY_PEPPER", "")
    assert api.public_catalog()["available"] is False


def test_upload_parser_sanitizes_names_deduplicates_and_hashes(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "BURN_API_KEY_PEPPER", "x" * 48)

    class Upload:
        def __init__(self, filename, payload):
            self.filename = filename
            self.mimetype = "application/octet-stream"
            self.stream = BytesIO(payload)

    class Files:
        def getlist(self, _name):
            return [Upload("../../secret.bin", b"a" * 32), Upload("secret.bin", b"b" * 32)]
        def get(self, _name):
            return None

    class FakeRequest:
        files = Files()

    files, total = api._read_files_from_request(FakeRequest(), tmp_path, {"max_size_mb": 1}, 3)
    assert total == 64
    assert [item["filename"] for item in files] == ["secret.bin", "secret_1.bin"]
    assert all(len(item["sha256"]) == 64 for item in files)
    assert (tmp_path / "secret.bin").read_bytes() == b"a" * 32


def test_upload_parser_rejects_ciphertext_smaller_than_gcm_envelope(tmp_path):
    class Upload:
        filename = "tiny.bin"
        mimetype = "application/octet-stream"
        stream = BytesIO(b"x" * 28)

    class Files:
        def getlist(self, _name):
            return [Upload()]
        def get(self, _name):
            return None

    class FakeRequest:
        files = Files()

    with pytest.raises(ValueError, match="ciphertext_too_small"):
        api._read_files_from_request(FakeRequest(), tmp_path, {"max_size_mb": 1}, 3)


def test_openapi_documents_paid_entitlement_and_versioned_api():
    doc = api._openapi_document()
    assert doc["openapi"] == "3.1.0"
    assert "/api/burn/api/intent" in doc["paths"]
    assert "/api/burn/api/verify" in doc["paths"]
    assert "/api/v1/burn/drops" in doc["paths"]
    assert "/api/v1/burn/catalog" in doc["paths"]
    upload = doc["paths"]["/api/v1/burn/drops"]["post"]
    assert upload["parameters"][0]["name"] == "Idempotency-Key"
    assert upload["parameters"][0]["required"] is True
    assert doc["components"]["securitySchemes"]["BurnApiKey"]["scheme"] == "bearer"


def test_encryption_envelope_requires_a_real_gcm_wrapped_32_byte_dek():
    import base64
    valid = json.dumps({"v": 1, "alg": "AES-GCM-256", "wrap": {
        "mode": "link", "iv": base64.b64encode(b"i" * 12).decode(),
        "ct": base64.b64encode(b"c" * 48).decode()
    }})
    assert api._valid_encryption_envelope(valid) == (True, "link")
    invalid = json.dumps({"v": 1, "alg": "AES-GCM-256", "wrap": {"mode": "link", "iv": "AA==", "ct": "AQ=="}})
    assert api._valid_encryption_envelope(invalid) == (False, None)


def test_reference_sdk_streaming_ciphertext_matches_burn_aes_gcm_wire_format(tmp_path):
    import base64
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from examples.ness_burn_api_client import encrypt_file

    source = tmp_path / "source.bin"
    destination = tmp_path / "cipher.bin"
    plaintext = (b"NESS Burn client encryption test" * 1000) + b"!"
    source.write_bytes(plaintext)
    envelope, link_key = encrypt_file(source, destination)
    packed = destination.read_bytes()
    assert len(packed) == len(plaintext) + 28
    link_raw = base64.urlsafe_b64decode(link_key + "=")
    wrap = envelope["wrap"]
    dek = AESGCM(link_raw).decrypt(base64.b64decode(wrap["iv"]), base64.b64decode(wrap["ct"]), None)
    decoded = AESGCM(dek).decrypt(packed[:12], packed[12:], None)
    assert decoded == plaintext
    assert api._valid_encryption_envelope(json.dumps(envelope)) == (True, "link")


def test_renewal_preserves_existing_keys_without_consuming_another_key_slot(burn_api_app):
    app, db_path, _storage = burn_api_app
    client = app.test_client()
    intent, issued = _activate(client)
    renewal_intent = _json(client, "/api/burn/api/intent", {
        "license_id": intent["license_id"], "license_secret": intent["license_secret"],
        "checkout_key": _checkout_key("renew_existing")
    }).get_json()
    renewal = _json(client, "/api/burn/api/verify", {
        "license_id": intent["license_id"], "license_secret": intent["license_secret"],
        "intent_id": renewal_intent["intent_id"], "tx_hash": "2" * 64
    })
    assert renewal.status_code == 200
    assert renewal.get_json()["keys_preserved"] is True
    assert "api_key" not in renewal.get_json()
    db = sqlite3.connect(db_path)
    assert db.execute("SELECT COUNT(*) FROM burn_api_keys WHERE license_id=? AND revoked_at IS NULL", (intent["license_id"],)).fetchone()[0] == 1
    db.close()
    assert client.get("/api/v1/burn/status", headers={"Authorization": "Bearer " + issued["api_key"]}).status_code == 200


def test_replayed_paid_verification_is_side_effect_free(burn_api_app):
    app, db_path, _storage = burn_api_app
    client = app.test_client()
    intent, issued = _activate(client)
    replay = _json(client, "/api/burn/api/verify", {
        "license_id": intent["license_id"], "license_secret": intent["license_secret"],
        "intent_id": intent["intent_id"], "tx_hash": "1" * 64,
    })
    assert replay.status_code == 200
    assert replay.get_json()["already_verified"] is True
    assert replay.get_json()["keys_preserved"] is True
    assert "api_key" not in replay.get_json()
    db = sqlite3.connect(db_path)
    active = db.execute(
        "SELECT COUNT(*) FROM burn_api_keys WHERE license_id=? AND revoked_at IS NULL",
        (intent["license_id"],),
    ).fetchone()[0]
    db.close()
    assert active == 1
    assert client.get("/api/v1/burn/status", headers={"Authorization": "Bearer " + issued["api_key"]}).status_code == 200


def test_upload_fingerprint_binds_ciphertext_metadata_and_policy():
    files = [{"filename": "cipher.bin", "size": 64, "content_type": "application/octet-stream", "sha256": "a" * 64}]
    envelope = json.dumps({"v": 1, "alg": "AES-GCM-256", "wrap": {"mode": "link", "iv": "a" * 16, "ct": "b" * 64}})
    first = api._upload_fingerprint(files, envelope, allow_view=True, allow_download=True, burn_after=False)
    same = api._upload_fingerprint(files, envelope, allow_view=True, allow_download=True, burn_after=False)
    changed = api._upload_fingerprint(files, envelope, allow_view=True, allow_download=False, burn_after=False)
    assert first == same
    assert first != changed
    assert api.IDEMPOTENCY_KEY_RE.fullmatch("a" * 16)
    assert not api.IDEMPOTENCY_KEY_RE.fullmatch("short")


def test_idempotency_schema_is_created_additively(tmp_path):
    db_path = tmp_path / "schema.sqlite3"
    api._init_schema(db_path)
    db = sqlite3.connect(db_path)
    columns = {row[1] for row in db.execute("PRAGMA table_info(burn_api_idempotency)")}
    assert {"license_id", "idempotency_key", "request_hash", "response_json", "response_status", "created_at"}.issubset(columns)
    indexes = {row[1] for row in db.execute("PRAGMA index_list(burn_api_idempotency)")}
    assert indexes
    db.close()


def test_reference_sdk_retries_identical_upload_with_same_idempotency_key(tmp_path, monkeypatch):
    from examples import ness_burn_api_client as sdk

    payload = tmp_path / "ciphertext.bin"
    payload.write_bytes(b"c" * 128)
    sent = []
    instances = []

    class Response:
        status = 201

        @staticmethod
        def read(_limit):
            return b'{"success":true,"token":"drop-token"}'

    class FakeConnection:
        def __init__(self, *_args, **_kwargs):
            self.headers = {}
            self.body = bytearray()
            instances.append(self)

        def putrequest(self, *_args, **_kwargs):
            pass

        def putheader(self, name, value):
            self.headers[name] = value

        def endheaders(self):
            pass

        def send(self, data):
            self.body.extend(data)

        def getresponse(self):
            sent.append((dict(self.headers), bytes(self.body)))
            if len(sent) == 1:
                raise ConnectionResetError("simulated lost response after upload")
            return Response()

        def close(self):
            pass

    monkeypatch.setattr(sdk.http.client, "HTTPSConnection", FakeConnection)
    monkeypatch.setattr(sdk.time, "sleep", lambda _value: None)
    result = sdk._send_file(
        "burn.example.net", 443, "nburn_live_test", payload,
        {"v": 1, "alg": "AES-GCM-256", "wrap": {"mode": "link", "iv": "a", "ct": "b"}},
        "ciphertext.bin", "upload-idempotency-key-0001",
    )
    assert result["token"] == "drop-token"
    assert len(sent) == 2
    assert sent[0][0]["Idempotency-Key"] == sent[1][0]["Idempotency-Key"] == "upload-idempotency-key-0001"
    assert sent[0][1] == sent[1][1]
