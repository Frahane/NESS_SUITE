"""Adversarial contract tests for M3 native-device enrollment and push control plane."""
import base64
import hashlib
import os
import sqlite3
import time
from pathlib import Path

import pytest
import voip
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature


def b64u(raw):
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def keypair_and_jwk():
    private = ec.generate_private_key(ec.SECP256R1())
    numbers = private.public_key().public_numbers()
    jwk = {
        "kty": "EC", "crv": "P-256",
        "x": b64u(numbers.x.to_bytes(32, "big")),
        "y": b64u(numbers.y.to_bytes(32, "big")),
    }
    return private, jwk


def sign_bytes(private, message):
    der = private.sign(message, ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der)
    return b64u(r.to_bytes(32, "big") + s.to_bytes(32, "big"))


def sign_payload(private, payload):
    der = private.sign(voip._json(payload).encode("utf-8"), ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der)
    return b64u(r.to_bytes(32, "big") + s.to_bytes(32, "big"))


class FakeRequest:
    method = "POST"
    path = "/"
    is_json = True
    data = {}

    def get_json(self, silent=False):
        return self.data


class FakeApp:
    def __init__(self):
        self.routes = {}

    def route(self, path, methods=None):
        def decorator(func):
            self.routes[path] = func
            return func
        return decorator


def unsigned_post(request, path, route, extra=None):
    """Submit with only device-held proof; no Voice identity signature is available."""
    request.path = path
    request.data = dict(extra or {})
    return route()


def signed_post(request, path, route, identity_private, wallet_id, extra=None):
    payload = dict(extra or {})
    payload.update({
        "wallet_id": wallet_id,
        "method": "POST",
        "path": path,
        "timestamp": int(time.time()),
        "nonce": b64u(os.urandom(18)),
    })
    payload["signature"] = sign_payload(identity_private, payload)
    request.path = path
    request.data = payload
    return route()


def register_identity(request, routes, private, jwk):
    wallet_id = voip.wallet_id_for_jwk(jwk)
    proof_nonce = b64u(os.urandom(18))
    proof_payload = {
        "wallet_id": wallet_id,
        "public_jwk": jwk,
        "proof_nonce": proof_nonce,
        "purpose": "NESS-VOICE-IDENTITY-REGISTRATION-v1",
    }
    request.path = "/api/voip/identity"
    request.data = dict(proof_payload, proof=sign_payload(private, proof_payload))
    result = routes["/api/voip/identity"]()
    assert result["success"] is True
    return wallet_id


@pytest.fixture
def native_env(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    voip._schema(conn)
    request = FakeRequest()
    app = FakeApp()
    monkeypatch.setattr(voip, "init_voip_schema", lambda: None)
    monkeypatch.setattr(voip, "_start_push_dispatcher", lambda: None)
    monkeypatch.setenv("NESS_NATIVE_ANDROID_APP_IDS", "com.privateness.nesssuite.dev.debug")
    monkeypatch.setenv("NESS_NATIVE_IOS_APP_IDS", "network.privateness.nesssuite.dev")
    voip.register(app, {
        "get_db": lambda: conn,
        "jsonify": lambda payload: payload,
        "request": request,
        "HAS_FLASK": False,
        "render_template": None,
        "_rate_ok": lambda *a, **k: True,
        "_rate_key": lambda *a, **k: "native-test",
        "_rate_global": lambda *a, **k: True,
    })
    identity_private, identity_jwk = keypair_and_jwk()
    wallet_id = register_identity(request, app.routes, identity_private, identity_jwk)
    yield conn, request, app.routes, identity_private, wallet_id
    conn.close()


def pair_android(conn, request, routes, identity_private, wallet_id, device_private, device_jwk):
    app_id = "com.privateness.nesssuite.dev.debug"
    device_id = voip._native_device_id("android", app_id, device_jwk)
    begin = signed_post(request, "/api/voip/native/pair/begin", routes["/api/voip/native/pair/begin"],
                        identity_private, wallet_id, {
                            "platform": "android", "app_id": app_id, "app_version": "0.2.0-debug",
                            "public_jwk": device_jwk, "key_storage_claim": "android_keystore_hardware",
                        })
    assert begin["success"] is True
    message = voip._native_pairing_message(wallet_id, device_id, begin["challenge_id"],
                                            begin["challenge"], begin["expires_at"])
    signature = sign_bytes(device_private, message)
    complete = signed_post(request, "/api/voip/native/pair/complete", routes["/api/voip/native/pair/complete"],
                           identity_private, wallet_id, {
                               "challenge_id": begin["challenge_id"], "challenge": begin["challenge"],
                               "expires_at": begin["expires_at"], "device_signature": signature,
                           })
    return device_id, begin, complete


def _insert_push_event(conn, wallet_id, call_id, event_id):
    now = time.time()
    conn.execute(
        "INSERT INTO voip_calls(call_id,caller_id,callee_id,state,created_at,ringing_until) VALUES(?,?,?,'ringing',?,?)",
        (call_id, wallet_id, wallet_id, voip._iso(), voip._iso()),
    )
    conn.execute(
        "INSERT INTO voip_push_outbox(event_id,call_id,recipient_id,payload_json,expires_at,state,attempts,next_attempt_at,created_at) "
        "VALUES(?,?,?,?,?,'pending',0,?,?)",
        (event_id, call_id, wallet_id, voip._json({"type": "incoming_call", "event_id": event_id}), now + 30, now, now),
    )
    conn.commit()
    return now


def test_native_device_pairing_requires_two_distinct_proofs_and_is_one_time(native_env):
    conn, request, routes, identity_private, wallet_id = native_env
    device_private, device_jwk = keypair_and_jwk()
    device_id, begin, complete = pair_android(conn, request, routes, identity_private, wallet_id, device_private, device_jwk)
    assert complete["success"] is True
    assert complete["paired"] is True
    assert complete["device_id"] == device_id
    assert complete["hardware_attestation"] is False

    row = conn.execute("SELECT state,public_jwk,key_storage_claim,push_token_ciphertext FROM voip_native_devices WHERE device_id=?", (device_id,)).fetchone()
    assert row["state"] == "active"
    assert row["push_token_ciphertext"] is None
    assert row["key_storage_claim"] == "android_keystore_hardware"

    replay = signed_post(request, "/api/voip/native/pair/complete", routes["/api/voip/native/pair/complete"],
                         identity_private, wallet_id, {
                             "challenge_id": begin["challenge_id"], "challenge": begin["challenge"],
                             "expires_at": begin["expires_at"],
                             "device_signature": sign_bytes(device_private, voip._native_pairing_message(
                                 wallet_id, device_id, begin["challenge_id"], begin["challenge"], begin["expires_at"])),
                         })
    assert replay[1] == 409


def test_pairing_rejects_wrong_device_signature_and_unapproved_app_id(native_env, monkeypatch):
    conn, request, routes, identity_private, wallet_id = native_env
    device_private, device_jwk = keypair_and_jwk()
    begin = signed_post(request, "/api/voip/native/pair/begin", routes["/api/voip/native/pair/begin"],
                        identity_private, wallet_id, {
                            "platform": "android", "app_id": "com.privateness.nesssuite.dev.debug",
                            "app_version": "0.2.0", "public_jwk": device_jwk,
                            "key_storage_claim": "android_keystore_hardware",
                        })
    assert begin["success"] is True
    wrong_private, _ = keypair_and_jwk()
    bad = signed_post(request, "/api/voip/native/pair/complete", routes["/api/voip/native/pair/complete"],
                      identity_private, wallet_id, {
                          "challenge_id": begin["challenge_id"], "challenge": begin["challenge"],
                          "expires_at": begin["expires_at"],
                          "device_signature": sign_bytes(wrong_private, b"not-the-pairing-message"),
                      })
    assert bad[1] == 401
    assert conn.execute("SELECT COUNT(*) FROM voip_native_devices").fetchone()[0] == 0

    monkeypatch.setenv("NESS_NATIVE_ANDROID_APP_IDS", "")
    denied = signed_post(request, "/api/voip/native/pair/begin", routes["/api/voip/native/pair/begin"],
                        identity_private, wallet_id, {
                            "platform": "android", "app_id": "com.privateness.nesssuite.dev.debug",
                            "app_version": "0.2.0", "public_jwk": device_jwk,
                            "key_storage_claim": "android_keystore_hardware",
                        })
    assert denied[1] == 403


def test_pairing_allowlist_is_exact_and_never_accepts_wildcards(native_env, monkeypatch):
    conn, request, routes, identity_private, wallet_id = native_env
    device_private, device_jwk = keypair_and_jwk()
    monkeypatch.setenv("NESS_NATIVE_ANDROID_APP_IDS", "com.privateness.nesssuite.*")
    result = signed_post(request, "/api/voip/native/pair/begin", routes["/api/voip/native/pair/begin"],
                         identity_private, wallet_id, {
                             "platform": "android", "app_id": "com.privateness.nesssuite.dev.debug",
                             "app_version": "0.2.0", "public_jwk": device_jwk,
                             "key_storage_claim": "android_keystore_hardware",
                         })
    assert result[1] == 403
    assert conn.execute("SELECT COUNT(*) FROM voip_native_pairing_challenges").fetchone()[0] == 0


def test_pairing_prevents_device_key_rebinding_to_another_voice_identity(native_env):
    conn, request, routes, identity_private, wallet_id = native_env
    device_private, device_jwk = keypair_and_jwk()
    device_id, _, completed = pair_android(conn, request, routes, identity_private, wallet_id, device_private, device_jwk)
    assert completed["success"] is True

    second_private, second_jwk = keypair_and_jwk()
    second_wallet = register_identity(request, routes, second_private, second_jwk)
    result = signed_post(request, "/api/voip/native/pair/begin", routes["/api/voip/native/pair/begin"],
                         second_private, second_wallet, {
                             "platform": "android", "app_id": "com.privateness.nesssuite.dev.debug",
                             "app_version": "0.2.0", "public_jwk": device_jwk,
                             "key_storage_claim": "android_keystore_hardware",
                         })
    assert result[1] == 409
    assert conn.execute("SELECT wallet_id FROM voip_native_devices WHERE device_id=?", (device_id,)).fetchone()[0] == wallet_id


def test_native_push_token_is_device_proven_encrypted_and_never_returned(native_env, monkeypatch):
    conn, request, routes, identity_private, wallet_id = native_env
    device_private, device_jwk = keypair_and_jwk()
    device_id, _, completed = pair_android(conn, request, routes, identity_private, wallet_id, device_private, device_jwk)
    assert completed["success"] is True
    token = "fcm:registration-token_for-test-1234567890"
    token_hash = hashlib.sha256(token.encode("ascii")).hexdigest()
    challenge = signed_post(request, "/api/voip/native/device/proof-challenge", routes["/api/voip/native/device/proof-challenge"],
                            identity_private, wallet_id, {
                                "device_id": device_id, "purpose": "push_token", "provider": "fcm", "token_hash": token_hash,
                            })
    assert challenge["success"] is True
    proof_message = voip._native_push_token_message(wallet_id, device_id, challenge["challenge_id"],
                                                    challenge["challenge"], challenge["expires_at"], "fcm", token_hash)
    token_key = b64u(b"N" * 32)
    monkeypatch.setenv("NESS_VOIP_NATIVE_PUSH_STORAGE_KEY", token_key)
    monkeypatch.setenv("NESS_VOIP_NATIVE_PUSH_STORAGE_KEY_ID", "native-k1")
    result = unsigned_post(request, "/api/voip/native/device/push-token", routes["/api/voip/native/device/push-token"], {
        "device_id": device_id, "challenge_id": challenge["challenge_id"],
        "challenge": challenge["challenge"], "expires_at": challenge["expires_at"],
        "provider": "fcm", "token": token,
        "device_signature": sign_bytes(device_private, proof_message),
    })
    assert result["success"] is True
    assert result["registered"] is True
    assert "token" not in result
    row = conn.execute("SELECT push_token_ciphertext,push_token_hash,push_provider FROM voip_native_devices WHERE device_id=?", (device_id,)).fetchone()
    assert row["push_provider"] == "fcm"
    assert row["push_token_hash"] == token_hash
    assert row["push_token_ciphertext"].startswith("v1.native-k1.")
    assert voip._decrypt_native_push_token(row["push_token_ciphertext"], device_id, "fcm") == token
    # Rotation changes the write key while retaining the old key only for decrypt.
    monkeypatch.setenv("NESS_VOIP_NATIVE_PUSH_STORAGE_KEY_ID", "native-k2")
    monkeypatch.setenv("NESS_VOIP_NATIVE_PUSH_STORAGE_KEY", b64u(b"M" * 32))
    monkeypatch.setenv("NESS_VOIP_NATIVE_PUSH_STORAGE_KEYRING_JSON", __import__("json").dumps({"native-k1": token_key}))
    assert voip._decrypt_native_push_token(row["push_token_ciphertext"], device_id, "fcm") == token
    assert token not in row["push_token_ciphertext"]



def test_paired_device_can_request_background_proof_challenges_without_voice_key(native_env, monkeypatch):
    conn, request, routes, identity_private, wallet_id = native_env
    device_private, device_jwk = keypair_and_jwk()
    device_id, _, completed = pair_android(conn, request, routes, identity_private, wallet_id, device_private, device_jwk)
    assert completed["success"] is True

    token = "fcm:background-token-refresh-0123456789"
    token_hash = hashlib.sha256(token.encode("ascii")).hexdigest()
    nonce = b64u(os.urandom(24))
    timestamp = int(time.time())
    message = voip._native_proof_challenge_request_message(
        device_id, "push_token", nonce, timestamp, provider="fcm", token_hash=token_hash,
    )
    request_payload = {
        "device_id": device_id, "purpose": "push_token", "provider": "fcm", "token_hash": token_hash,
        "nonce": nonce, "device_timestamp": timestamp, "device_signature": sign_bytes(device_private, message),
    }
    forged = dict(request_payload)
    forged["device_signature"] = sign_bytes(device_private, b"wrong-canonical-request")
    rejected = unsigned_post(
        request, "/api/voip/native/device/proof-challenge", routes["/api/voip/native/device/proof-challenge"],
        forged,
    )
    assert rejected[1] == 401
    assert conn.execute("SELECT COUNT(*) FROM voip_native_request_nonces").fetchone()[0] == 0

    challenge = unsigned_post(
        request, "/api/voip/native/device/proof-challenge", routes["/api/voip/native/device/proof-challenge"],
        request_payload,
    )
    assert challenge["success"] is True
    assert challenge["authorization"] == "paired_device_signature"
    assert challenge["device_id"] == device_id

    # Finish the token rotation with only the native key. No Voice wallet_id,
    # identity signature, browser session or live WebView is supplied.
    monkeypatch.setenv("NESS_VOIP_NATIVE_PUSH_STORAGE_KEY", b64u(b"B" * 32))
    monkeypatch.setenv("NESS_VOIP_NATIVE_PUSH_STORAGE_KEY_ID", "background-k1")
    token_message = voip._native_push_token_message(
        wallet_id, device_id, challenge["challenge_id"], challenge["challenge"],
        challenge["expires_at"], "fcm", token_hash,
    )
    registered = unsigned_post(
        request, "/api/voip/native/device/push-token", routes["/api/voip/native/device/push-token"],
        {
            "device_id": device_id, "challenge_id": challenge["challenge_id"],
            "challenge": challenge["challenge"], "expires_at": challenge["expires_at"],
            "provider": "fcm", "token": token,
            "device_signature": sign_bytes(device_private, token_message),
        },
    )
    assert registered["success"] is True and registered["registered"] is True
    token_row = conn.execute(
        "SELECT push_token_ciphertext,push_token_hash FROM voip_native_devices WHERE device_id=?", (device_id,)
    ).fetchone()
    assert token_row["push_token_hash"] == token_hash
    assert voip._decrypt_native_push_token(token_row["push_token_ciphertext"], device_id, "fcm") == token
    token_replay = unsigned_post(
        request, "/api/voip/native/device/push-token", routes["/api/voip/native/device/push-token"],
        {
            "device_id": device_id, "challenge_id": challenge["challenge_id"],
            "challenge": challenge["challenge"], "expires_at": challenge["expires_at"],
            "provider": "fcm", "token": token,
            "device_signature": sign_bytes(device_private, token_message),
        },
    )
    assert token_replay[1] == 409

    replay = unsigned_post(
        request, "/api/voip/native/device/proof-challenge", routes["/api/voip/native/device/proof-challenge"],
        request_payload,
    )
    assert replay[1] == 409

    # A valid device signature cannot request an event receipt for a foreign/nonexistent event.
    bad_nonce = b64u(os.urandom(24))
    bad_timestamp = int(time.time())
    bad_message = voip._native_proof_challenge_request_message(
        device_id, "receipt", bad_nonce, bad_timestamp,
        receipt_type="notification_presented", object_id="event_not_owned_by_device",
    )
    bad_receipt = unsigned_post(
        request, "/api/voip/native/device/proof-challenge", routes["/api/voip/native/device/proof-challenge"],
        {
            "device_id": device_id, "purpose": "receipt", "receipt_type": "notification_presented",
            "object_id": "event_not_owned_by_device", "nonce": bad_nonce, "device_timestamp": bad_timestamp,
            "device_signature": sign_bytes(device_private, bad_message),
        },
    )
    assert bad_receipt[1] == 404


def test_native_receipts_are_device_signed_replay_protected_and_append_only(native_env):
    conn, request, routes, identity_private, wallet_id = native_env
    device_private, device_jwk = keypair_and_jwk()
    device_id, _, completed = pair_android(conn, request, routes, identity_private, wallet_id, device_private, device_jwk)
    assert completed["success"] is True
    object_id = "event_abcdefghijklmnop"
    call_id = "call_abcdefghijklmnopqrstu"
    now = _insert_push_event(conn, wallet_id, call_id, object_id)
    assert now
    request_nonce = b64u(os.urandom(24))
    request_timestamp = int(time.time())
    request_message = voip._native_proof_challenge_request_message(
        device_id, "receipt", request_nonce, request_timestamp,
        receipt_type="notification_presented", object_id=object_id,
    )
    challenge = unsigned_post(
        request, "/api/voip/native/device/proof-challenge", routes["/api/voip/native/device/proof-challenge"],
        {
            "device_id": device_id, "purpose": "receipt", "receipt_type": "notification_presented",
            "object_id": object_id, "nonce": request_nonce, "device_timestamp": request_timestamp,
            "device_signature": sign_bytes(device_private, request_message),
        },
    )
    assert challenge["success"] is True
    assert challenge["authorization"] == "paired_device_signature"
    timestamp = int(time.time())
    message = voip._native_receipt_message(wallet_id, device_id, challenge["challenge_id"], challenge["challenge"],
                                           challenge["expires_at"], "notification_presented", object_id, timestamp)
    extra = {
        "device_id": device_id, "challenge_id": challenge["challenge_id"], "challenge": challenge["challenge"],
        "expires_at": challenge["expires_at"], "receipt_type": "notification_presented", "object_id": object_id,
        "device_timestamp": timestamp, "device_signature": sign_bytes(device_private, message),
    }
    recorded = unsigned_post(request, "/api/voip/native/device/receipt", routes["/api/voip/native/device/receipt"], extra)
    assert recorded["success"] is True
    assert "human hearing" in recorded["semantic_limit"]
    assert conn.execute("SELECT COUNT(*) FROM voip_native_receipts").fetchone()[0] == 1
    replay = unsigned_post(request, "/api/voip/native/device/receipt", routes["/api/voip/native/device/receipt"], extra)
    assert replay[1] == 409
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("DELETE FROM voip_native_receipts")


def test_native_receipts_require_a_real_invitation_for_the_same_identity(native_env):
    conn, request, routes, identity_private, wallet_id = native_env
    device_private, device_jwk = keypair_and_jwk()
    device_id, _, completed = pair_android(conn, request, routes, identity_private, wallet_id, device_private, device_jwk)
    assert completed["success"] is True

    arbitrary = signed_post(request, "/api/voip/native/device/receipt-challenge", routes["/api/voip/native/device/receipt-challenge"],
                             identity_private, wallet_id, {
                                 "device_id": device_id, "receipt_type": "notification_presented",
                                 "object_id": "event_not_issued_by_server",
                             })
    assert arbitrary[1] == 404

    forged_action = signed_post(request, "/api/voip/native/device/receipt-challenge", routes["/api/voip/native/device/receipt-challenge"],
                                identity_private, wallet_id, {
                                    "device_id": device_id, "receipt_type": "call_answered",
                                    "object_id": "event_abcdefghijklmnop",
                                })
    assert forged_action[1] == 400


def test_revocation_clears_native_push_material_and_invalidates_pending_proofs(native_env):
    conn, request, routes, identity_private, wallet_id = native_env
    device_private, device_jwk = keypair_and_jwk()
    device_id, _, completed = pair_android(conn, request, routes, identity_private, wallet_id, device_private, device_jwk)
    assert completed["success"] is True
    revoke_route = routes["/api/voip/native/devices/<device_id>/revoke"]
    result = signed_post(request, f"/api/voip/native/devices/{device_id}/revoke",
                         lambda: revoke_route(device_id), identity_private, wallet_id, {})
    assert result["success"] is True and result["revoked"] is True
    row = conn.execute("SELECT state,push_token_ciphertext,push_token_hash FROM voip_native_devices WHERE device_id=?", (device_id,)).fetchone()
    assert tuple(row) == ("revoked", None, None)
    no_proof = signed_post(request, "/api/voip/native/device/receipt-challenge", routes["/api/voip/native/device/receipt-challenge"],
                           identity_private, wallet_id, {
                               "device_id": device_id, "receipt_type": "alert_started", "object_id": "event_abcdefghijklmnop",
                           })
    assert no_proof[1] == 404
    nonce = b64u(os.urandom(24)); timestamp = int(time.time())
    token_hash = hashlib.sha256(b"revoked-token-abcdefgh").hexdigest()
    message = voip._native_proof_challenge_request_message(
        device_id, "push_token", nonce, timestamp, provider="fcm", token_hash=token_hash,
    )
    background = unsigned_post(
        request, "/api/voip/native/device/proof-challenge", routes["/api/voip/native/device/proof-challenge"],
        {
            "device_id": device_id, "purpose": "push_token", "provider": "fcm", "token_hash": token_hash,
            "nonce": nonce, "device_timestamp": timestamp,
            "device_signature": sign_bytes(device_private, message),
        },
    )
    assert background[1] == 404


def pair_ios(conn, request, routes, identity_private, wallet_id, device_private, device_jwk):
    app_id = "network.privateness.nesssuite.dev"
    device_id = voip._native_device_id("ios", app_id, device_jwk)
    begin = signed_post(request, "/api/voip/native/pair/begin", routes["/api/voip/native/pair/begin"],
                        identity_private, wallet_id, {
                            "platform": "ios", "app_id": app_id, "app_version": "0.2.0",
                            "public_jwk": device_jwk, "key_storage_claim": "apple_keychain",
                        })
    message = voip._native_pairing_message(wallet_id, device_id, begin["challenge_id"],
                                            begin["challenge"], begin["expires_at"])
    complete = signed_post(request, "/api/voip/native/pair/complete", routes["/api/voip/native/pair/complete"],
                           identity_private, wallet_id, {
                               "challenge_id": begin["challenge_id"], "challenge": begin["challenge"],
                               "expires_at": begin["expires_at"], "device_signature": sign_bytes(device_private, message),
                           })
    assert complete["success"] is True
    return device_id


def test_paired_native_device_can_read_only_reconcile_its_incoming_call(native_env):
    conn, request, routes, identity_private, wallet_id = native_env
    device_private, device_jwk = keypair_and_jwk()
    device_id = pair_ios(conn, request, routes, identity_private, wallet_id, device_private, device_jwk)
    call_id = "call_status_test_0123456789012345"
    event_id = "push_event_status_012345678901"
    now = time.time()
    conn.execute(
        "INSERT INTO voip_calls(call_id,caller_id,callee_id,state,created_at,ringing_until) VALUES(?,?,?,'ringing',?,?)",
        (call_id, wallet_id, wallet_id, voip._iso(), voip._iso(__import__('datetime').datetime.fromtimestamp(now + 35, __import__('datetime').timezone.utc))),
    )
    conn.commit()
    nonce = b64u(os.urandom(24))
    timestamp = int(time.time())
    message = voip._native_call_status_message(wallet_id, device_id, call_id, nonce, timestamp)
    body = {"device_id": device_id, "call_id": call_id, "nonce": nonce,
            "device_timestamp": timestamp, "device_signature": sign_bytes(device_private, message)}
    status = unsigned_post(request, "/api/voip/native/device/call-status",
                           routes["/api/voip/native/device/call-status"], body)
    assert status["success"] is True
    assert status["state"] == "ringing"
    assert status["call_id"] == call_id
    assert status["control"] == "read_only_device_proof"

    # Call-state reconciliation is read-only and the nonce is single-use.
    replay = unsigned_post(request, "/api/voip/native/device/call-status",
                           routes["/api/voip/native/device/call-status"], body)
    assert replay[1] == 409
    conn.execute("UPDATE voip_calls SET state='cancelled' WHERE call_id=?", (call_id,))
    conn.commit()
    next_nonce = b64u(os.urandom(24)); next_time = int(time.time())
    next_body = {"device_id": device_id, "call_id": call_id, "nonce": next_nonce,
                 "device_timestamp": next_time,
                 "device_signature": sign_bytes(device_private, voip._native_call_status_message(
                     wallet_id, device_id, call_id, next_nonce, next_time))}
    stopped = unsigned_post(request, "/api/voip/native/device/call-status",
                            routes["/api/voip/native/device/call-status"], next_body)
    assert stopped["success"] is True and stopped["state"] == "cancelled"


def test_native_call_status_rejects_forgery_and_foreign_call(native_env):
    conn, request, routes, identity_private, wallet_id = native_env
    device_private, device_jwk = keypair_and_jwk()
    device_id = pair_ios(conn, request, routes, identity_private, wallet_id, device_private, device_jwk)
    call_id = "foreign_call_status_0123456789"
    nonce = b64u(os.urandom(24)); timestamp = int(time.time())
    forged = {"device_id": device_id, "call_id": call_id, "nonce": nonce,
              "device_timestamp": timestamp, "device_signature": sign_bytes(device_private, b"wrong-message")}
    rejected = unsigned_post(request, "/api/voip/native/device/call-status",
                             routes["/api/voip/native/device/call-status"], forged)
    assert rejected[1] == 401
    valid_nonce = b64u(os.urandom(24)); valid_time = int(time.time())
    foreign = {"device_id": device_id, "call_id": call_id, "nonce": valid_nonce,
               "device_timestamp": valid_time,
               "device_signature": sign_bytes(device_private, voip._native_call_status_message(
                   wallet_id, device_id, call_id, valid_nonce, valid_time))}
    missing = unsigned_post(request, "/api/voip/native/device/call-status",
                            routes["/api/voip/native/device/call-status"], foreign)
    assert missing[1] == 404
