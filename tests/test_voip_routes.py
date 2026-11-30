"""Route-level NESS Voice tests without requiring Flask/Werkzeug."""
import base64
import json
import sqlite3
import time
from datetime import datetime, timezone

import voip
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature


def _b64u(raw):
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def keypair_and_jwk():
    private = ec.generate_private_key(ec.SECP256R1())
    numbers = private.public_key().public_numbers()
    jwk = {"kty": "EC", "crv": "P-256", "x": _b64u(numbers.x.to_bytes(32, "big")),
           "y": _b64u(numbers.y.to_bytes(32, "big"))}
    return private, jwk


def sign_payload(private, payload):
    der = private.sign(voip._json(payload).encode(), ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der)
    return _b64u(r.to_bytes(32, "big") + s.to_bytes(32, "big"))


class FakeRequest:
    is_json = True
    method = "POST"
    path = "/"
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


def _post(request, path, route, private, wallet_id, extra=None):
    payload = dict(extra or {})
    payload.update({"wallet_id": wallet_id, "method": "POST", "path": path, "timestamp": int(time.time()),
                    "nonce": base64.urlsafe_b64encode(__import__("secrets").token_bytes(18)).decode().rstrip("=")})
    payload["signature"] = sign_payload(private, payload)
    request.path = path
    request.data = payload
    result = route()
    # Flask-style handlers return (payload, status); normalize successful
    # responses while preserving non-2xx tuples for assertions.
    if isinstance(result, tuple) and len(result) == 2 and result[1] == 200:
        return result[0]
    return result


def _register_identity(request, routes, private, jwk):
    wallet_id = voip.wallet_id_for_jwk(jwk)
    nonce = base64.urlsafe_b64encode(__import__("secrets").token_bytes(18)).decode().rstrip("=")
    proof_payload = {"wallet_id": wallet_id, "public_jwk": jwk, "proof_nonce": nonce,
                     "purpose": "NESS-VOICE-IDENTITY-REGISTRATION-v1"}
    request.path = "/api/voip/identity"
    request.data = dict(proof_payload, proof=sign_payload(private, proof_payload))
    result = routes["/api/voip/identity"]()
    assert result["success"] is True
    return wallet_id


def test_routes_register_identity_call_accept_and_block(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    voip._schema(conn)
    request = FakeRequest()
    monkeypatch.setitem(voip._deps, "request", None)
    app = FakeApp()
    throttled_targets = set()
    rate_checks = []
    def fake_rate_ok(key, limit=10, window=60):
        rate_checks.append((key, limit, window))
        if str(key).startswith("voip_calls_target:"):
            return str(key).split(":", 1)[1] not in throttled_targets
        return True
    monkeypatch.setattr(voip, "init_voip_schema", lambda: None)
    voip.register(app, {
        "get_db": lambda: conn,
        "jsonify": lambda payload: payload,
        "request": request,
        "HAS_FLASK": False,
        "render_template": None,
        "_claim_tx": lambda *a, **k: True,
        "_tx_already_used": lambda *a, **k: False,
        "_rate_ok": fake_rate_ok,
        "_rate_key": lambda *a, **k: "test",
        "_rate_global": lambda *a, **k: True,
        "verify_nch_payment_on_chain": lambda *a, **k: {"ok": True},
        "ExplorerUnavailable": RuntimeError,
        "PaymentVerificationError": RuntimeError,
        "_normalize_txid": lambda x: x.lower(),
        "_is_plausible_txid": lambda x: len(x) >= 16,
        "_explorer_unavailable_payload": lambda exc: {"success": False, "error": str(exc)},
    })

    caller_private, caller_jwk = keypair_and_jwk()
    callee_private, callee_jwk = keypair_and_jwk()
    caller = _register_identity(request, app.routes, caller_private, caller_jwk)
    callee = _register_identity(request, app.routes, callee_private, callee_jwk)

    now = datetime.now(timezone.utc).isoformat()
    conn.execute("UPDATE voip_wallets SET balance_seconds=60 WHERE wallet_id=?", (caller,))
    conn.execute("INSERT INTO voip_ledger(wallet_id,event_type,seconds,delta_available,idempotency_key,created_at) VALUES (?,'PURCHASE',60,60,?,?)",
                 (caller, f"test-credit:{caller}", now))
    conn.commit()

    wallet_result = _post(request, "/api/voip/wallet", app.routes["/api/voip/wallet"], caller_private, caller)
    assert wallet_result["wallet"]["balance_seconds"] == 60

    # A valid signature cannot be transplanted to a different API path.
    wrong_path = {"wallet_id": caller, "method": "POST", "path": "/api/voip/block",
                  "timestamp": int(time.time()),
                  "nonce": base64.urlsafe_b64encode(__import__("secrets").token_bytes(18)).decode().rstrip("=")}
    wrong_path["signature"] = sign_payload(caller_private, wrong_path)
    request.path = "/api/voip/wallet"
    request.data = wrong_path
    rejected = app.routes["/api/voip/wallet"]()
    assert rejected[1] == 401

    caller_device, caller_tab = _token(), _token()
    callee_device, callee_tab = _token(), _token()
    result = _post(request, "/api/voip/calls", app.routes["/api/voip/calls"], caller_private, caller,
                   {"callee_id": callee, "device_id": caller_device, "tab_id": caller_tab, "request_key": _token()})
    assert result["success"] is True
    call_id = result["call_id"]

    accept_route = app.routes["/api/voip/calls/<call_id>/accept"]
    accept = _post(request, f"/api/voip/calls/{call_id}/accept", lambda: accept_route(call_id),
                    callee_private, callee, {"device_id": callee_device, "tab_id": callee_tab})
    assert accept["state"] == "accepted"

    request.path = "/api/voip/block"
    request.data = {"wallet_id": callee, "blocked_id": caller, "method": "POST", "path": "/api/voip/block",
                    "timestamp": int(time.time()),
                    "nonce": base64.urlsafe_b64encode(__import__("secrets").token_bytes(18)).decode().rstrip("=")}
    request.data["signature"] = sign_payload(callee_private, request.data)
    blocked = app.routes["/api/voip/block"]()
    assert blocked["success"] is True
    assert blocked["active_calls_terminated"] == 1
    state = conn.execute("SELECT state,end_reason FROM voip_calls WHERE call_id=?", (call_id,)).fetchone()
    assert tuple(state) == ("rejected", "recipient_blocked")

    # Unblock the first pair so the caller can start a second ringing call.
    unblocked = _post(request, "/api/voip/unblock", app.routes["/api/voip/unblock"],
                      callee_private, callee, {"blocked_id": caller})
    assert unblocked["success"] is True

    other_private, other_jwk = keypair_and_jwk()
    other = _register_identity(request, app.routes, other_private, other_jwk)
    second_call = _post(request, "/api/voip/calls", app.routes["/api/voip/calls"], caller_private, caller,
                        {"callee_id": other, "device_id": caller_device, "tab_id": caller_tab, "request_key": _token()})
    assert second_call["success"] is True
    second_call_id = second_call["call_id"]

    # Blocking from the caller side must terminate its outgoing ringing call too.
    caller_block = _post(request, "/api/voip/block", app.routes["/api/voip/block"], caller_private, caller,
                         {"blocked_id": other})
    assert caller_block["success"] is True
    assert caller_block["active_calls_terminated"] == 1
    second_state = conn.execute("SELECT state,end_reason FROM voip_calls WHERE call_id=?", (second_call_id,)).fetchone()
    assert tuple(second_state) == ("cancelled", "caller_blocked")
    blocked_attempt = _post(request, "/api/voip/calls", app.routes["/api/voip/calls"], caller_private, caller,
                            {"callee_id": other, "device_id": caller_device, "tab_id": caller_tab, "request_key": _token()})
    assert blocked_attempt[1] == 403

    # Target-side throttling applies even when a distributed source uses a fresh identity/IP.
    conn.execute("UPDATE voip_wallets SET balance_seconds=60 WHERE wallet_id=?", (other,))
    conn.commit()
    throttled_targets.add(callee)
    target_throttled = _post(request, "/api/voip/calls", app.routes["/api/voip/calls"], other_private, other,
                             {"callee_id": callee, "device_id": _token(), "tab_id": _token(), "request_key": _token()})
    assert target_throttled[1] == 429
    assert (f"voip_calls_target:{callee}", 8, 60) in rate_checks
    assert blocked_attempt[0]["success"] is False

    import os
    old_sales = os.environ.get("NESS_VOIP_ENABLE_SALES")
    old_prices = os.environ.get("NESS_VOIP_PACKAGE_PRICES_NCH")
    try:
        # The environment toggle cannot override the code-level payment binding gate.
        os.environ["NESS_VOIP_ENABLE_SALES"] = "1"
        os.environ["NESS_VOIP_PACKAGE_PRICES_NCH"] = '{"5m":1}'
        config_result = app.routes["/api/voip/config"]()
        assert config_result["sales_enabled"] is False
        disabled = _post(request, "/api/voip/payment-intent", app.routes["/api/voip/payment-intent"],
                         caller_private, caller, {"package_id": "5m"})
        assert disabled[1] == 503
        assert disabled[0]["success"] is False
        verify_disabled = _post(request, "/api/voip/payment-verify", app.routes["/api/voip/payment-verify"],
                                caller_private, caller, {"intent_id": "not-an-intent", "tx_hash": "a" * 64})
        assert verify_disabled[1] == 503
        assert verify_disabled[0]["success"] is False
    finally:
        if old_sales is None:
            os.environ.pop("NESS_VOIP_ENABLE_SALES", None)
        else:
            os.environ["NESS_VOIP_ENABLE_SALES"] = old_sales
        if old_prices is None:
            os.environ.pop("NESS_VOIP_PACKAGE_PRICES_NCH", None)
        else:
            os.environ["NESS_VOIP_PACKAGE_PRICES_NCH"] = old_prices
    conn.close()


def test_presence_ttl_lookup_and_private_call_history(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    voip._schema(conn)
    request = FakeRequest()
    monkeypatch.setitem(voip._deps, "request", None)
    app = FakeApp()
    monkeypatch.setattr(voip, "init_voip_schema", lambda: None)
    voip.register(app, {
        "get_db": lambda: conn, "jsonify": lambda payload: payload, "request": request,
        "HAS_FLASK": False, "render_template": None, "_claim_tx": lambda *a, **k: True,
        "_tx_already_used": lambda *a, **k: False, "_rate_ok": lambda *a, **k: True,
        "_rate_key": lambda *a, **k: "test", "_rate_global": lambda *a, **k: True,
        "verify_nch_payment_on_chain": lambda *a, **k: {"ok": True},
        "ExplorerUnavailable": RuntimeError, "PaymentVerificationError": RuntimeError,
        "_normalize_txid": lambda x: x.lower(), "_is_plausible_txid": lambda x: len(x) >= 16,
        "_explorer_unavailable_payload": lambda exc: {"success": False, "error": str(exc)},
    })
    alice_private, alice_jwk = keypair_and_jwk()
    bob_private, bob_jwk = keypair_and_jwk()
    alice = _register_identity(request, app.routes, alice_private, alice_jwk)
    bob = _register_identity(request, app.routes, bob_private, bob_jwk)

    device_a = base64.urlsafe_b64encode(__import__("secrets").token_bytes(24)).decode().rstrip("=")
    tab_a = base64.urlsafe_b64encode(__import__("secrets").token_bytes(24)).decode().rstrip("=")
    online = _post(request, "/api/voip/presence", app.routes["/api/voip/presence"], alice_private, alice,
                   {"state": "online", "device_id": device_a, "tab_id": tab_a})
    assert online["success"] and online["state"] == "online" and online["ttl_seconds"] == 75
    lookup = _post(request, "/api/voip/presence/lookup", app.routes["/api/voip/presence/lookup"], bob_private, bob,
                   {"wallet_ids": [alice, alice]})
    assert lookup["success"] and lookup["presence"][alice] == "online"
    conn.execute("UPDATE voip_presence_devices SET expires_at=? WHERE wallet_id=?", (time.time() - 1, alice))
    conn.execute("UPDATE voip_presence SET expires_at=? WHERE wallet_id=?", (time.time() - 1, alice))
    conn.commit()
    expired = _post(request, "/api/voip/presence/lookup", app.routes["/api/voip/presence/lookup"], bob_private, bob,
                    {"wallet_ids": [alice]})
    assert expired["presence"][alice] == "offline"
    _post(request, "/api/voip/presence", app.routes["/api/voip/presence"], alice_private, alice,
          {"state": "online", "device_id": device_a, "tab_id": tab_a})

    conn.execute("INSERT INTO voip_calls(call_id,caller_id,callee_id,state,created_at,ringing_until,ended_at,end_reason,billed_seconds) VALUES (?,?,?,?,?,?,?,?,?)",
                 ("history-call-1", alice, bob, "missed", datetime.now(timezone.utc).isoformat(),
                  datetime.now(timezone.utc).isoformat(), datetime.now(timezone.utc).isoformat(), "no_answer", 0))
    conn.commit()
    history = _post(request, "/api/voip/history", app.routes["/api/voip/history"], alice_private, alice, {"limit": 10})
    assert history["success"] and len(history["calls"]) == 1
    assert history["calls"][0]["direction"] == "outgoing"
    assert history["calls"][0]["peer_id"] == bob

    # Removing a history item is scoped to the requesting identity; it does not
    # delete the call record or alter the other participant's history.
    delete_route = app.routes["/api/voip/history/<call_id>/delete"]
    removed = _post(request, "/api/voip/history/history-call-1/delete",
                    lambda: delete_route("history-call-1"), alice_private, alice)
    assert removed["success"] and removed["hidden"] is True
    own_history = _post(request, "/api/voip/history", app.routes["/api/voip/history"], alice_private, alice, {"limit": 10})
    peer_history = _post(request, "/api/voip/history", app.routes["/api/voip/history"], bob_private, bob, {"limit": 10})
    assert own_history["calls"] == []
    assert len(peer_history["calls"]) == 1
    assert conn.execute("SELECT COUNT(*) FROM voip_calls WHERE call_id='history-call-1'").fetchone()[0] == 1
    # Repeated delete requests are idempotent.
    removed_again = _post(request, "/api/voip/history/history-call-1/delete",
                          lambda: delete_route("history-call-1"), alice_private, alice)
    assert removed_again["success"] is True

    # A third identity must not be able to hide or probe another pair's call.
    outsider_private, outsider_jwk = keypair_and_jwk()
    outsider = _register_identity(request, app.routes, outsider_private, outsider_jwk)
    outsider_remove = _post(request, "/api/voip/history/history-call-1/delete",
                            lambda: delete_route("history-call-1"), outsider_private, outsider)
    assert outsider_remove[1] == 404
    assert conn.execute("SELECT COUNT(*) FROM voip_calls WHERE call_id='history-call-1'").fetchone()[0] == 1

    conn.execute("INSERT INTO voip_calls(call_id,caller_id,callee_id,state,created_at,ringing_until) VALUES (?,?,?,?,?,?)",
                 ("active-history-call", alice, bob, "ringing", datetime.now(timezone.utc).isoformat(),
                  datetime.now(timezone.utc).isoformat()))
    conn.commit()
    active_remove = _post(request, "/api/voip/history/active-history-call/delete",
                          lambda: delete_route("active-history-call"), alice_private, alice)
    assert active_remove[1] == 409
    conn.execute("UPDATE voip_calls SET state='cancelled',ended_at=?,end_reason='test_cleanup' WHERE call_id='active-history-call'",
                 (datetime.now(timezone.utc).isoformat(),))
    conn.commit()

    offline = _post(request, "/api/voip/presence", app.routes["/api/voip/presence"], alice_private, alice,
                    {"state": "offline", "device_id": device_a, "tab_id": tab_a})
    assert offline["success"] and offline["state"] == "offline"
    lookup = _post(request, "/api/voip/presence/lookup", app.routes["/api/voip/presence/lookup"], bob_private, bob,
                   {"wallet_ids": [alice]})
    assert lookup["presence"][alice] == "offline"

    recovery = _post(request, "/api/voip/recovery", app.routes["/api/voip/recovery"], alice_private, alice,
                     {"device_id": device_a, "tab_id": tab_a})
    assert recovery["success"] and recovery["active_calls"] == []


def test_presence_lookup_rejects_oversized_or_invalid_identity_list(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    voip._schema(conn)
    request = FakeRequest()
    monkeypatch.setitem(voip._deps, "request", None)
    app = FakeApp()
    monkeypatch.setattr(voip, "init_voip_schema", lambda: None)
    voip.register(app, {"get_db": lambda: conn, "jsonify": lambda p: p, "request": request,
        "HAS_FLASK": False, "render_template": None})
    private, jwk = keypair_and_jwk()
    wallet = _register_identity(request, app.routes, private, jwk)
    invalid = _post(request, "/api/voip/presence/lookup", app.routes["/api/voip/presence/lookup"], private, wallet,
                     {"wallet_ids": ["not-an-identity"]})
    assert invalid[1] == 400
    too_many = _post(request, "/api/voip/presence/lookup", app.routes["/api/voip/presence/lookup"], private, wallet,
                     {"wallet_ids": [wallet] * 101})
    assert too_many[1] == 400


def test_push_status_reconciles_exact_device_endpoint(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    voip._schema(conn)
    request = FakeRequest()
    monkeypatch.setitem(voip._deps, "request", None)
    app = FakeApp()
    rate_calls = []
    monkeypatch.setattr(voip, "init_voip_schema", lambda: None)
    voip.register(app, {
        "get_db": lambda: conn, "jsonify": lambda payload: payload, "request": request,
        "HAS_FLASK": False, "render_template": None, "_claim_tx": lambda *a, **k: True,
        "_tx_already_used": lambda *a, **k: False, "_rate_ok": lambda key, limit=10, window=60: rate_calls.append((key, limit, window)) or True,
        "_rate_key": lambda *a, **k: "test", "_rate_global": lambda *a, **k: True,
        "verify_nch_payment_on_chain": lambda *a, **k: {"ok": True},
        "ExplorerUnavailable": RuntimeError, "PaymentVerificationError": RuntimeError,
        "_normalize_txid": lambda x: x.lower(), "_is_plausible_txid": lambda x: len(x) >= 16,
        "_explorer_unavailable_payload": lambda exc: {"success": False, "error": str(exc)},
    })
    private, jwk = keypair_and_jwk()
    wallet_id = _register_identity(request, app.routes, private, jwk)
    endpoint = "https://fcm.googleapis.com/fcm/send/opaque-endpoint-token"
    missing = _post(request, "/api/voip/push/status", app.routes["/api/voip/push/status"], private, wallet_id,
                    {"endpoint": endpoint})
    assert missing["success"] is True
    assert missing["endpoint_registered"] is False
    conn.execute(
        "INSERT INTO voip_push_subscriptions(subscription_id,wallet_id,endpoint,p256dh,auth_secret,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
        ("sub-1", wallet_id, endpoint, "public-key", "encrypted-secret", 1, 1),
    )
    conn.commit()
    present = _post(request, "/api/voip/push/status", app.routes["/api/voip/push/status"], private, wallet_id,
                    {"endpoint": endpoint})
    assert present["endpoint_registered"] is True
    assert present["devices"] == 1
    assert any(call[0] == f"voip_push_status:{wallet_id}" for call in rate_calls)
    too_long = _post(request, "/api/voip/push/status", app.routes["/api/voip/push/status"], private, wallet_id,
                     {"endpoint": "https://fcm.googleapis.com/" + "x" * 2050})
    assert too_long[1] == 400
    conn.close()


def _continuity_world(monkeypatch, identity_count=4):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    voip._schema(conn)
    request = FakeRequest()
    monkeypatch.setitem(voip._deps, "request", None)
    app = FakeApp()
    monkeypatch.setattr(voip, "init_voip_schema", lambda: None)
    voip.register(app, {
        "get_db": lambda: conn, "jsonify": lambda payload: payload, "request": request,
        "HAS_FLASK": False, "render_template": None,
        "_claim_tx": lambda *a, **k: True, "_tx_already_used": lambda *a, **k: False,
        "_rate_ok": lambda *a, **k: True, "_rate_key": lambda *a, **k: "continuity",
        "_rate_global": lambda *a, **k: True,
        "verify_nch_payment_on_chain": lambda *a, **k: {"ok": True},
        "ExplorerUnavailable": RuntimeError, "PaymentVerificationError": RuntimeError,
        "_normalize_txid": lambda x: x.lower(), "_is_plausible_txid": lambda x: len(x) >= 16,
        "_explorer_unavailable_payload": lambda exc: {"success": False, "error": str(exc)},
    })
    people = []
    for _ in range(identity_count):
        private, jwk = keypair_and_jwk()
        wallet_id = _register_identity(request, app.routes, private, jwk)
        people.append({"private": private, "wallet": wallet_id})
    return conn, request, app, people


def _token(n=24):
    return base64.urlsafe_b64encode(__import__("secrets").token_bytes(n)).decode().rstrip("=")


def _fund_wallet(conn, wallet_id, seconds=300):
    now = datetime.now(timezone.utc).isoformat()
    conn.execute("UPDATE voip_wallets SET balance_seconds=? WHERE wallet_id=?", (seconds, wallet_id))
    conn.execute("INSERT INTO voip_ledger(wallet_id,event_type,seconds,delta_available,idempotency_key,created_at) VALUES (?,'PURCHASE',?,?,?,?)",
                 (wallet_id, seconds, seconds, f"continuity-fund:{wallet_id}", now))
    conn.commit()


def test_presence_aggregates_independent_device_leases_and_offline_is_device_scoped(monkeypatch):
    conn, request, app, people = _continuity_world(monkeypatch, 2)
    alice, bob = people
    device_a, device_b = _token(), _token()
    tab_a, tab_b = _token(), _token()

    online = _post(request, "/api/voip/presence", app.routes["/api/voip/presence"], alice["private"], alice["wallet"],
                   {"state": "online", "device_id": device_a, "tab_id": tab_a})
    away = _post(request, "/api/voip/presence", app.routes["/api/voip/presence"], alice["private"], alice["wallet"],
                 {"state": "away", "device_id": device_b, "tab_id": tab_b})
    assert online["state"] == "online" and away["state"] == "online"

    lookup = _post(request, "/api/voip/presence/lookup", app.routes["/api/voip/presence/lookup"],
                   bob["private"], bob["wallet"], {"wallet_ids": [alice["wallet"]]})
    assert lookup["presence"][alice["wallet"]] == "online"

    offline_a = _post(request, "/api/voip/presence", app.routes["/api/voip/presence"], alice["private"], alice["wallet"],
                       {"state": "offline", "device_id": device_a, "tab_id": tab_a})
    assert offline_a["state"] == "away"
    still_away = _post(request, "/api/voip/presence/lookup", app.routes["/api/voip/presence/lookup"],
                       bob["private"], bob["wallet"], {"wallet_ids": [alice["wallet"]]})
    assert still_away["presence"][alice["wallet"]] == "away"

    conn.execute("UPDATE voip_presence_devices SET expires_at=? WHERE wallet_id=?", (time.time() - 1, alice["wallet"]))
    conn.execute("UPDATE voip_presence SET expires_at=? WHERE wallet_id=?", (time.time() - 1, alice["wallet"]))
    conn.commit()
    expired = _post(request, "/api/voip/presence/lookup", app.routes["/api/voip/presence/lookup"],
                    bob["private"], bob["wallet"], {"wallet_ids": [alice["wallet"]]})
    assert expired["presence"][alice["wallet"]] == "offline"
    conn.close()


def test_call_creation_is_idempotent_and_push_outbox_is_not_duplicated(monkeypatch):
    conn, request, app, people = _continuity_world(monkeypatch, 3)
    caller, callee, other = people
    _fund_wallet(conn, caller["wallet"], 600)
    device, tab, request_key = _token(), _token(), _token()
    path = "/api/voip/calls"
    first = _post(request, path, app.routes[path], caller["private"], caller["wallet"], {
        "callee_id": callee["wallet"], "device_id": device, "tab_id": tab, "request_key": request_key,
    })
    second = _post(request, path, app.routes[path], caller["private"], caller["wallet"], {
        "callee_id": callee["wallet"], "device_id": device, "tab_id": tab, "request_key": request_key,
    })
    assert first["success"] and second["success"] and second["deduplicated"] is True
    assert first["call_id"] == second["call_id"]
    assert conn.execute("SELECT COUNT(*) FROM voip_calls WHERE caller_id=?", (caller["wallet"],)).fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM voip_push_outbox WHERE call_id=?", (first["call_id"],)).fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM voip_call_events WHERE call_id=?", (first["call_id"],)).fetchone()[0] == 1

    wrong_tab = _post(request, path, app.routes[path], caller["private"], caller["wallet"], {
        "callee_id": callee["wallet"], "device_id": device, "tab_id": _token(), "request_key": request_key,
    })
    wrong_peer = _post(request, path, app.routes[path], caller["private"], caller["wallet"], {
        "callee_id": other["wallet"], "device_id": device, "tab_id": tab, "request_key": request_key,
    })
    assert wrong_tab[1] == 409 and wrong_peer[1] == 409
    conn.close()


def test_accept_is_idempotent_for_owner_tab_and_rejects_other_tab_media_control(monkeypatch):
    conn, request, app, people = _continuity_world(monkeypatch, 2)
    caller, callee = people
    _fund_wallet(conn, caller["wallet"], 300)
    caller_device, caller_tab = _token(), _token()
    callee_device, callee_tab = _token(), _token()
    created = _post(request, "/api/voip/calls", app.routes["/api/voip/calls"], caller["private"], caller["wallet"], {
        "callee_id": callee["wallet"], "device_id": caller_device, "tab_id": caller_tab, "request_key": _token(),
    })
    cid = created["call_id"]
    accept_path = f"/api/voip/calls/{cid}/accept"
    first = _post(request, accept_path, lambda: app.routes["/api/voip/calls/<call_id>/accept"](cid), callee["private"], callee["wallet"], {
        "device_id": callee_device, "tab_id": callee_tab,
    })
    duplicate = _post(request, accept_path, lambda: app.routes["/api/voip/calls/<call_id>/accept"](cid), callee["private"], callee["wallet"], {
        "device_id": callee_device, "tab_id": callee_tab,
    })
    intruder_tab = _post(request, accept_path, lambda: app.routes["/api/voip/calls/<call_id>/accept"](cid), callee["private"], callee["wallet"], {
        "device_id": callee_device, "tab_id": _token(),
    })
    assert first["success"] and duplicate["deduplicated"] is True
    assert intruder_tab[1] == 409

    bad_signal = _post(request, f"/api/voip/calls/{cid}/signal", lambda: app.routes["/api/voip/calls/<call_id>/signal"](cid),
                       callee["private"], callee["wallet"], {
        "device_id": callee_device, "tab_id": _token(), "signal_type": "ice", "payload": {"candidate": "x"},
    })
    assert bad_signal[1] == 409
    good_signal = _post(request, f"/api/voip/calls/{cid}/signal", lambda: app.routes["/api/voip/calls/<call_id>/signal"](cid),
                        callee["private"], callee["wallet"], {
        "device_id": callee_device, "tab_id": callee_tab, "signal_type": "ice", "payload": {"candidate": "x"},
    })
    assert good_signal["success"] is True
    conn.close()


def test_recovery_closes_only_the_explicit_owner_session_and_releases_reserve_once(monkeypatch):
    conn, request, app, people = _continuity_world(monkeypatch, 3)
    caller, callee, observer = people
    _fund_wallet(conn, caller["wallet"], 70)
    device, tab = _token(), _token()
    created = _post(request, "/api/voip/calls", app.routes["/api/voip/calls"], caller["private"], caller["wallet"], {
        "callee_id": callee["wallet"], "device_id": device, "tab_id": tab, "request_key": _token(),
    })
    call_id = created["call_id"]
    conn.execute("UPDATE voip_calls SET state='connected',accepted_at=?,connected_at=?,reserved_seconds=20,"
                 "caller_heartbeat=?,callee_heartbeat=?,caller_media_state='connected',callee_media_state='connected',"
                 "last_billed_at=? WHERE call_id=?",
                 (_iso_test(), _iso_test(), time.time() - 90, time.time() - 90, time.time() - 90, call_id))
    conn.execute("UPDATE voip_wallets SET balance_seconds=50,reserved_seconds=20 WHERE wallet_id=?", (caller["wallet"],))
    conn.commit()

    # A different device must not terminate the call merely by asking for recovery.
    other_device_recovery = _post(request, "/api/voip/recovery", app.routes["/api/voip/recovery"], caller["private"], caller["wallet"], {
        "device_id": _token(), "tab_id": _token(),
    })
    assert len(other_device_recovery["other_device_calls"]) == 1
    assert conn.execute("SELECT state FROM voip_calls WHERE call_id=?", (call_id,)).fetchone()[0] == "connected"

    recovery = _post(request, "/api/voip/recovery", app.routes["/api/voip/recovery"], caller["private"], caller["wallet"], {
        "device_id": device, "tab_id": tab, "recovery_call_id": call_id,
    })
    assert recovery["reconciled_call_ids"] == [call_id]
    state = conn.execute("SELECT state,end_reason,reserved_seconds FROM voip_calls WHERE call_id=?", (call_id,)).fetchone()
    wallet = conn.execute("SELECT balance_seconds,reserved_seconds FROM voip_wallets WHERE wallet_id=?", (caller["wallet"],)).fetchone()
    assert tuple(state) == ("failed", "client_context_restarted", 0)
    assert tuple(wallet) == (70, 0)
    again = _post(request, "/api/voip/recovery", app.routes["/api/voip/recovery"], caller["private"], caller["wallet"], {
        "device_id": device, "tab_id": tab, "recovery_call_id": call_id,
    })
    assert again["reconciled_call_ids"] == []
    assert conn.execute("SELECT COUNT(*) FROM voip_ledger WHERE wallet_id=? AND event_type='RELEASE' AND call_id=?",
                        (caller["wallet"], call_id)).fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM voip_call_events WHERE call_id=? AND event_type='call_ended'",
                        (call_id,)).fetchone()[0] == 1
    with __import__("pytest").raises(sqlite3.IntegrityError):
        conn.execute("UPDATE voip_call_events SET event_type='rewritten' WHERE call_id=?", (call_id,))
    conn.rollback()
    conn.close()


def _iso_test():
    return datetime.now(timezone.utc).isoformat()


def test_identity_cannot_be_in_two_active_calls_even_when_participant_role_changes(monkeypatch):
    conn, request, app, people = _continuity_world(monkeypatch, 4)
    a, b, c, d = people
    now = _iso_test()
    conn.execute("INSERT INTO voip_calls(call_id,caller_id,callee_id,state,created_at,ringing_until) VALUES(?,?,?,'ringing',?,?)",
                 (_token(), a["wallet"], b["wallet"], now, now))
    conn.commit()
    with __import__("pytest").raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO voip_calls(call_id,caller_id,callee_id,state,created_at,ringing_until) VALUES(?,?,?,'ringing',?,?)",
                     (_token(), c["wallet"], a["wallet"], now, now))
    conn.rollback()
    with __import__("pytest").raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO voip_calls(call_id,caller_id,callee_id,state,created_at,ringing_until) VALUES(?,?,?,'ringing',?,?)",
                     (_token(), b["wallet"], d["wallet"], now, now))
    conn.rollback()
    conn.close()


def test_call_control_is_bound_to_originating_tab_and_expiration_is_terminal(monkeypatch):
    conn, request, app, people = _continuity_world(monkeypatch, 3)
    caller, callee, other = people
    _fund_wallet(conn, caller["wallet"], 180)
    device, tab = _token(), _token()
    created = _post(request, "/api/voip/calls", app.routes["/api/voip/calls"], caller["private"], caller["wallet"], {
        "callee_id": callee["wallet"], "device_id": device, "tab_id": tab, "request_key": _token(),
    })
    cid = created["call_id"]

    unauthorized_end = _post(request, f"/api/voip/calls/{cid}/end",
        lambda: app.routes["/api/voip/calls/<call_id>/end"](cid), caller["private"], caller["wallet"], {
            "device_id": device, "tab_id": _token(),
        })
    assert unauthorized_end[1] == 409
    assert conn.execute("SELECT state FROM voip_calls WHERE call_id=?", (cid,)).fetchone()[0] == "ringing"

    conn.execute("UPDATE voip_calls SET ringing_until=? WHERE call_id=?",
                 ((datetime.now(timezone.utc) - __import__("datetime").timedelta(seconds=1)).isoformat(), cid))
    conn.commit()
    status = _post(request, f"/api/voip/calls/{cid}/status",
        lambda: app.routes["/api/voip/calls/<call_id>/status"](cid), caller["private"], caller["wallet"], {})
    assert status["call"]["state"] == "missed"
    assert status["call"]["end_reason"] == "no_answer"
    assert conn.execute("SELECT state FROM voip_push_outbox WHERE call_id=?", (cid,)).fetchone()[0] == "expired"
    assert conn.execute("SELECT COUNT(*) FROM voip_call_events WHERE call_id=? AND event_type='call_ended'", (cid,)).fetchone()[0] == 1
    conn.close()


def test_call_state_machine_records_created_accepted_connected_and_ended_once(monkeypatch):
    conn, request, app, people = _continuity_world(monkeypatch, 2)
    caller, callee = people
    _fund_wallet(conn, caller["wallet"], 120)
    caller_device, caller_tab = _token(), _token()
    callee_device, callee_tab = _token(), _token()
    created = _post(request, "/api/voip/calls", app.routes["/api/voip/calls"], caller["private"], caller["wallet"], {
        "callee_id": callee["wallet"], "device_id": caller_device, "tab_id": caller_tab, "request_key": _token(),
    })
    cid = created["call_id"]
    accepted = _post(request, f"/api/voip/calls/{cid}/accept",
        lambda: app.routes["/api/voip/calls/<call_id>/accept"](cid), callee["private"], callee["wallet"], {
            "device_id": callee_device, "tab_id": callee_tab,
        })
    assert accepted["state"] == "accepted"

    for person, device, tab, seq in ((caller, caller_device, caller_tab, 1), (callee, callee_device, callee_tab, 1)):
        heartbeat = _post(request, f"/api/voip/calls/{cid}/heartbeat",
            lambda cid=cid: app.routes["/api/voip/calls/<call_id>/heartbeat"](cid), person["private"], person["wallet"], {
                "device_id": device, "tab_id": tab, "seq": seq, "media_state": "connected",
            })
        assert heartbeat["success"] is True
    assert conn.execute("SELECT state FROM voip_calls WHERE call_id=?", (cid,)).fetchone()[0] == "connected"
    event_types = [r[0] for r in conn.execute("SELECT event_type FROM voip_call_events WHERE call_id=? ORDER BY id", (cid,))]
    assert event_types == ["call_created", "call_accepted", "media_connected"]

    ended = _post(request, f"/api/voip/calls/{cid}/end",
        lambda: app.routes["/api/voip/calls/<call_id>/end"](cid), caller["private"], caller["wallet"], {
            "device_id": caller_device, "tab_id": caller_tab,
        })
    assert ended["state"] == "ended"
    event_types = [r[0] for r in conn.execute("SELECT event_type FROM voip_call_events WHERE call_id=? ORDER BY id", (cid,))]
    assert event_types == ["call_created", "call_accepted", "media_connected", "call_ended"]
    conn.close()


def test_call_creation_rejects_missing_device_tab_or_idempotency_proof(monkeypatch):
    conn, request, app, people = _continuity_world(monkeypatch, 2)
    caller, callee = people
    _fund_wallet(conn, caller["wallet"], 60)
    missing = _post(request, "/api/voip/calls", app.routes["/api/voip/calls"], caller["private"], caller["wallet"], {
        "callee_id": callee["wallet"],
    })
    missing_key = _post(request, "/api/voip/calls", app.routes["/api/voip/calls"], caller["private"], caller["wallet"], {
        "callee_id": callee["wallet"], "device_id": _token(), "tab_id": _token(),
    })
    missing_tab = _post(request, "/api/voip/calls", app.routes["/api/voip/calls"], caller["private"], caller["wallet"], {
        "callee_id": callee["wallet"], "device_id": _token(), "request_key": _token(),
    })
    assert missing[1] == 400 and missing_key[1] == 400 and missing_tab[1] == 400
    assert conn.execute("SELECT COUNT(*) FROM voip_calls").fetchone()[0] == 0
    conn.close()


def test_media_interruption_and_recovery_are_recorded_without_billing_disconnected_time(monkeypatch):
    conn, request, app, people = _continuity_world(monkeypatch, 2)
    caller, callee = people
    _fund_wallet(conn, caller["wallet"], 180)
    caller_device, caller_tab = _token(), _token()
    callee_device, callee_tab = _token(), _token()
    created = _post(request, "/api/voip/calls", app.routes["/api/voip/calls"], caller["private"], caller["wallet"], {
        "callee_id": callee["wallet"], "device_id": caller_device, "tab_id": caller_tab, "request_key": _token(),
    })
    cid = created["call_id"]
    _post(request, f"/api/voip/calls/{cid}/accept",
        lambda: app.routes["/api/voip/calls/<call_id>/accept"](cid), callee["private"], callee["wallet"], {
            "device_id": callee_device, "tab_id": callee_tab,
        })
    def heartbeat(person, device, tab, seq, state):
        return _post(request, f"/api/voip/calls/{cid}/heartbeat",
            lambda: app.routes["/api/voip/calls/<call_id>/heartbeat"](cid), person["private"], person["wallet"], {
                "device_id": device, "tab_id": tab, "seq": seq, "media_state": state,
            })
    heartbeat(caller, caller_device, caller_tab, 1, "connected")
    heartbeat(callee, callee_device, callee_tab, 1, "connected")
    before = conn.execute("SELECT billable_millis FROM voip_calls WHERE call_id=?", (cid,)).fetchone()[0]
    heartbeat(caller, caller_device, caller_tab, 2, "disconnected")
    after_disconnect = conn.execute("SELECT billable_millis FROM voip_calls WHERE call_id=?", (cid,)).fetchone()[0]
    assert after_disconnect - before <= 2000
    heartbeat(caller, caller_device, caller_tab, 3, "connected")
    events = [row[0] for row in conn.execute("SELECT event_type FROM voip_call_events WHERE call_id=? ORDER BY id", (cid,))]
    assert events == ["call_created", "call_accepted", "media_connected", "media_interrupted", "media_recovered"]
    conn.close()


def test_caller_can_cancel_after_acceptance_before_media_connects(monkeypatch):
    monkeypatch.setenv("NESS_VOIP_PREPAID_REQUIRED", "0")
    conn, request, app, people = _continuity_world(monkeypatch, 2)
    caller, callee = people
    caller_device, caller_tab = _token(), _token()
    callee_device, callee_tab = _token(), _token()
    created = _post(request, "/api/voip/calls", app.routes["/api/voip/calls"], caller["private"], caller["wallet"], {
        "callee_id": callee["wallet"], "device_id": caller_device, "tab_id": caller_tab, "request_key": _token(),
    })
    call_id = created["call_id"]
    accepted = _post(request, f"/api/voip/calls/{call_id}/accept",
        lambda: app.routes["/api/voip/calls/<call_id>/accept"](call_id), callee["private"], callee["wallet"], {
            "device_id": callee_device, "tab_id": callee_tab,
        })
    assert accepted["state"] == "accepted"
    cancelled = _post(request, f"/api/voip/calls/{call_id}/cancel",
        lambda: app.routes["/api/voip/calls/<call_id>/cancel"](call_id), caller["private"], caller["wallet"], {
            "device_id": caller_device, "tab_id": caller_tab,
        })
    assert cancelled["success"] and cancelled["state"] == "cancelled"
    row = conn.execute("SELECT state,end_reason,connected_at FROM voip_calls WHERE call_id=?", (call_id,)).fetchone()
    assert tuple(row) == ("cancelled", "caller_cancelled", None)
    history = _post(request, "/api/voip/history", app.routes["/api/voip/history"], caller["private"], caller["wallet"], {"limit": 10})
    assert history["calls"][0]["state"] == "cancelled"
    conn.close()


def test_recipient_foreground_alert_is_authenticated_idempotent_and_caller_visible(monkeypatch):
    conn, request, app, people = _continuity_world(monkeypatch, 2)
    caller, callee = people
    caller_device, caller_tab = _token(), _token()
    callee_device, callee_tab = _token(), _token()
    created = _post(request, "/api/voip/calls", app.routes["/api/voip/calls"],
                    caller["private"], caller["wallet"], {
        "callee_id": callee["wallet"], "device_id": caller_device,
        "tab_id": caller_tab, "request_key": _token(),
    })
    assert created["success"] is True
    call_id = created["call_id"]
    alert_path = f"/api/voip/calls/{call_id}/alert-presented"
    alert_route = lambda: app.routes["/api/voip/calls/<call_id>/alert-presented"](call_id)
    status_path = f"/api/voip/calls/{call_id}/status"
    status_route = lambda: app.routes["/api/voip/calls/<call_id>/status"](call_id)

    before = _post(request, status_path, status_route, caller["private"], caller["wallet"])
    assert before["call"]["state"] == "ringing"
    assert before["call"]["recipient_alerted"] is False

    # Caller identity cannot acknowledge its own remote alert.
    wrong_side = _post(request, alert_path, alert_route, caller["private"], caller["wallet"], {
        "device_id": caller_device, "tab_id": caller_tab,
    })
    assert wrong_side[1] == 404

    # A signed callee request still needs a concrete device and tab context.
    missing_context = _post(request, alert_path, alert_route, callee["private"], callee["wallet"])
    assert missing_context[1] == 400
    assert conn.execute("SELECT callee_alerted_at FROM voip_calls WHERE call_id=?", (call_id,)).fetchone()[0] is None

    first = _post(request, alert_path, alert_route, callee["private"], callee["wallet"], {
        "device_id": callee_device, "tab_id": callee_tab,
    })
    assert first["success"] is True and first["alerted"] is True and first["deduplicated"] is False
    first_at = conn.execute("SELECT callee_alerted_at FROM voip_calls WHERE call_id=?", (call_id,)).fetchone()[0]
    assert isinstance(first_at, (float, int))

    # Another tab/device may display the invitation too, but it cannot rewrite
    # the first presentation timestamp or create another audit event.
    duplicate = _post(request, alert_path, alert_route, callee["private"], callee["wallet"], {
        "device_id": _token(), "tab_id": _token(),
    })
    assert duplicate["success"] is True and duplicate["deduplicated"] is True
    second_at = conn.execute("SELECT callee_alerted_at FROM voip_calls WHERE call_id=?", (call_id,)).fetchone()[0]
    assert second_at == first_at
    assert conn.execute(
        "SELECT COUNT(*) FROM voip_call_events WHERE call_id=? AND event_type='recipient_alert_presented'",
        (call_id,),
    ).fetchone()[0] == 1

    after = _post(request, status_path, status_route, caller["private"], caller["wallet"])
    assert after["call"]["recipient_alerted"] is True
    hidden_from_callee = _post(request, status_path, status_route, callee["private"], callee["wallet"])
    assert hidden_from_callee["call"]["recipient_alerted"] is False

    accept_path = f"/api/voip/calls/{call_id}/accept"
    accepted = _post(request, accept_path,
                     lambda: app.routes["/api/voip/calls/<call_id>/accept"](call_id),
                     callee["private"], callee["wallet"], {
        "device_id": callee_device, "tab_id": callee_tab,
    })
    assert accepted["success"] is True and accepted["state"] == "accepted"
    late_ack = _post(request, alert_path, alert_route, callee["private"], callee["wallet"], {
        "device_id": callee_device, "tab_id": callee_tab,
    })
    assert late_ack[1] == 409
    conn.close()


def test_recipient_alert_acknowledgement_expires_with_the_call(monkeypatch):
    conn, request, app, people = _continuity_world(monkeypatch, 2)
    caller, callee = people
    created = _post(request, "/api/voip/calls", app.routes["/api/voip/calls"],
                    caller["private"], caller["wallet"], {
        "callee_id": callee["wallet"], "device_id": _token(),
        "tab_id": _token(), "request_key": _token(),
    })
    call_id = created["call_id"]
    conn.execute("UPDATE voip_calls SET ringing_until=? WHERE call_id=?", ("2000-01-01T00:00:00+00:00", call_id))
    conn.commit()
    result = _post(request, f"/api/voip/calls/{call_id}/alert-presented",
                   lambda: app.routes["/api/voip/calls/<call_id>/alert-presented"](call_id),
                   callee["private"], callee["wallet"], {
        "device_id": _token(), "tab_id": _token(),
    })
    assert result[1] == 410
    row = conn.execute("SELECT state,callee_alerted_at FROM voip_calls WHERE call_id=?", (call_id,)).fetchone()
    assert row["state"] == "missed"
    assert row["callee_alerted_at"] is None
    conn.close()


def test_existing_call_database_is_forward_migrated_for_recipient_alert_timestamp():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    voip._schema(conn)
    conn.execute("ALTER TABLE voip_calls DROP COLUMN callee_alerted_at")
    assert "callee_alerted_at" not in {row[1] for row in conn.execute("PRAGMA table_info(voip_calls)")}
    voip._schema(conn)
    assert "callee_alerted_at" in {row[1] for row in conn.execute("PRAGMA table_info(voip_calls)")}
    conn.close()


def test_ringtone_lease_is_bound_to_one_tab_and_never_confused_with_push(monkeypatch):
    conn, request, app, people = _continuity_world(monkeypatch, 2)
    caller, callee = people
    _fund_wallet(conn, caller["wallet"], 180)
    caller_device, caller_tab = _token(), _token()
    callee_device, callee_tab = _token(), _token()
    created = _post(request, "/api/voip/calls", app.routes["/api/voip/calls"],
                    caller["private"], caller["wallet"], {
        "callee_id": callee["wallet"], "device_id": caller_device,
        "tab_id": caller_tab, "request_key": _token(),
    })
    assert created["success"] is True
    call_id = created["call_id"]

    alert_path = f"/api/voip/calls/{call_id}/alert-presented"
    alert_route = lambda: app.routes["/api/voip/calls/<call_id>/alert-presented"](call_id)
    presented = _post(request, alert_path, alert_route, callee["private"], callee["wallet"], {
        "device_id": callee_device, "tab_id": callee_tab,
    })
    assert presented["success"] is True

    audio_path = f"/api/voip/calls/{call_id}/alert-audio"
    audio_route = lambda: app.routes["/api/voip/calls/<call_id>/alert-audio"](call_id)
    missing_mode = _post(request, audio_path, audio_route, callee["private"], callee["wallet"], {
        "device_id": callee_device, "tab_id": callee_tab, "action": "start",
    })
    assert missing_mode[1] == 400

    invalid_probe = _post(request, audio_path, audio_route, callee["private"], callee["wallet"], {
        "device_id": callee_device, "tab_id": callee_tab, "action": "start", "mode": "web_audio",
        "output_evidence": "speaker_confirmed",
    })
    assert invalid_probe[1] == 400

    started = _post(request, audio_path, audio_route, callee["private"], callee["wallet"], {
        "device_id": callee_device, "tab_id": callee_tab, "action": "start", "mode": "web_audio",
        "output_evidence": "output_timestamp",
    })
    assert started["success"] is True and started["active"] is True and started["changed"] is True
    start_event = conn.execute(
        "SELECT details_json FROM voip_call_events WHERE call_id=? AND event_type='recipient_audio_ring_started' ORDER BY id DESC LIMIT 1",
        (call_id,),
    ).fetchone()
    assert json.loads(start_event[0])["renderer_probe"] == "output_timestamp"

    caller_status_path = f"/api/voip/calls/{call_id}/status"
    caller_status = _post(request, caller_status_path,
                          lambda: app.routes["/api/voip/calls/<call_id>/status"](call_id),
                          caller["private"], caller["wallet"])
    assert caller_status["call"]["recipient_alerted"] is True
    assert caller_status["call"]["recipient_ring_audio_active"] is True
    assert caller_status["call"]["recipient_alert_state"] == "ringing"

    # A different signed tab for the same identity cannot claim/refresh this audio lease.
    other_tab = _post(request, audio_path, audio_route, callee["private"], callee["wallet"], {
        "device_id": _token(), "tab_id": _token(), "action": "heartbeat",
    })
    assert other_tab[1] == 409

    heartbeat = _post(request, audio_path, audio_route, callee["private"], callee["wallet"], {
        "device_id": callee_device, "tab_id": callee_tab, "action": "heartbeat",
    })
    assert heartbeat["success"] is True and heartbeat["active"] is True

    stopped = _post(request, audio_path, audio_route, callee["private"], callee["wallet"], {
        "device_id": callee_device, "tab_id": callee_tab, "action": "stop",
    })
    assert stopped["success"] is True and stopped["active"] is False
    caller_after_stop = _post(request, caller_status_path,
                               lambda: app.routes["/api/voip/calls/<call_id>/status"](call_id),
                               caller["private"], caller["wallet"])
    assert caller_after_stop["call"]["recipient_ring_audio_active"] is False
    assert caller_after_stop["call"]["recipient_alert_state"] == "presented"

    # Explicit stop releases the owner lease so a different active tab can take
    # over the same still-ringing invitation; it cannot overlap the first lease.
    takeover_device, takeover_tab = _token(), _token()
    takeover = _post(request, audio_path, audio_route, callee["private"], callee["wallet"], {
        "device_id": takeover_device, "tab_id": takeover_tab, "action": "start", "mode": "web_audio",
    })
    assert takeover["success"] is True and takeover["active"] is True
    takeover_stop = _post(request, audio_path, audio_route, callee["private"], callee["wallet"], {
        "device_id": takeover_device, "tab_id": takeover_tab, "action": "stop",
    })
    assert takeover_stop["success"] is True and takeover_stop["active"] is False

    event_types = [row[0] for row in conn.execute(
        "SELECT event_type FROM voip_call_events WHERE call_id=? ORDER BY id", (call_id,)
    )]
    assert event_types.count("recipient_audio_ring_started") == 2
    assert event_types.count("recipient_audio_ring_stopped") == 2
    assert conn.execute("SELECT COUNT(*) FROM voip_call_audio_sessions WHERE call_id=? AND stopped_at IS NULL",
                        (call_id,)).fetchone()[0] == 0
    conn.close()


def test_call_media_engine_claim_is_participant_scoped_immutable_and_native_gated(monkeypatch):
    conn, request, app, people = _continuity_world(monkeypatch, 2)
    caller, callee = people
    _fund_wallet(conn, caller["wallet"], 120)
    caller_device, caller_tab = _token(), _token()
    callee_device, callee_tab = _token(), _token()
    created = _post(request, "/api/voip/calls", app.routes["/api/voip/calls"],
                    caller["private"], caller["wallet"], {
                        "callee_id": callee["wallet"], "device_id": caller_device,
                        "tab_id": caller_tab, "request_key": _token(),
                    })
    call_id = created["call_id"]
    accepted = _post(request, f"/api/voip/calls/{call_id}/accept",
                     lambda: app.routes["/api/voip/calls/<call_id>/accept"](call_id),
                     callee["private"], callee["wallet"], {
                         "device_id": callee_device, "tab_id": callee_tab,
                     })
    assert accepted["state"] == "accepted"

    claim_route = lambda: app.routes["/api/voip/calls/<call_id>/media-engine/claim"](call_id)
    wrong_tab = _post(request, f"/api/voip/calls/{call_id}/media-engine/claim", claim_route,
                      caller["private"], caller["wallet"], {
                          "device_id": caller_device, "tab_id": _token(),
                          "engine": "web", "protocol_version": 1,
                      })
    assert isinstance(wrong_tab, tuple) and wrong_tab[1] == 409

    web_claim = _post(request, f"/api/voip/calls/{call_id}/media-engine/claim", claim_route,
                      caller["private"], caller["wallet"], {
                          "device_id": caller_device, "tab_id": caller_tab,
                          "engine": "web", "protocol_version": 1,
                      })
    assert web_claim["success"] and web_claim["claimed_now"] is True
    repeated_web_claim = _post(request, f"/api/voip/calls/{call_id}/media-engine/claim", claim_route,
                               caller["private"], caller["wallet"], {
                                   "device_id": caller_device, "tab_id": caller_tab,
                                   "engine": "web", "protocol_version": 1,
                               })
    assert repeated_web_claim["success"] and repeated_web_claim["claimed_now"] is False

    native_id = "nd_" + _token(20)
    native_disabled = _post(request, f"/api/voip/calls/{call_id}/media-engine/claim", claim_route,
                             caller["private"], caller["wallet"], {
                                 "device_id": caller_device, "tab_id": caller_tab,
                                 "engine": "native", "protocol_version": 1,
                                 "native_device_id": native_id,
                             })
    assert isinstance(native_disabled, tuple) and native_disabled[1] == 403

    now = time.time()
    conn.execute(
        "INSERT INTO voip_native_devices(device_id,wallet_id,platform,app_id,app_version,public_jwk,"
        "key_fingerprint,key_storage_claim,state,created_at,updated_at,last_seen_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (native_id, caller["wallet"], "android", "com.privateness.nesssuite", "0.2.0",
         json.dumps({"kty": "EC", "crv": "P-256", "x": "x", "y": "y"}),
         "a" * 64, "keystore", "active", now, now, now),
    )
    conn.commit()
    native_stays_disabled_after_pairing = _post(request, f"/api/voip/calls/{call_id}/media-engine/claim", claim_route,
                                                 caller["private"], caller["wallet"], {
                                                     "device_id": caller_device, "tab_id": caller_tab,
                                                     "engine": "native", "protocol_version": 1,
                                                     "native_device_id": native_id,
                                                 })
    assert isinstance(native_stays_disabled_after_pairing, tuple) and native_stays_disabled_after_pairing[1] == 403

    # The other participant has an independent media-engine lock.
    callee_native_id = "nd_" + _token(20)
    conn.execute(
        "INSERT INTO voip_native_devices(device_id,wallet_id,platform,app_id,app_version,public_jwk,"
        "key_fingerprint,key_storage_claim,state,created_at,updated_at,last_seen_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (callee_native_id, callee["wallet"], "ios", "com.privateness.nesssuite", "0.2.0",
         json.dumps({"kty": "EC", "crv": "P-256", "x": "x", "y": "y"}),
         "b" * 64, "secure_enclave", "active", now, now, now),
    )
    conn.commit()
    callee_native_claim = _post(request, f"/api/voip/calls/{call_id}/media-engine/claim", claim_route,
                                callee["private"], callee["wallet"], {
                                    "device_id": callee_device, "tab_id": callee_tab,
                                    "engine": "native", "protocol_version": 1,
                                    "native_device_id": callee_native_id,
                                })
    assert isinstance(callee_native_claim, tuple) and callee_native_claim[1] == 403

    callee_web_claim = _post(request, f"/api/voip/calls/{call_id}/media-engine/claim", claim_route,
                             callee["private"], callee["wallet"], {
                                 "device_id": callee_device, "tab_id": callee_tab,
                                 "engine": "web", "protocol_version": 1,
                             })
    assert callee_web_claim["success"] and callee_web_claim["engine"] == "web"

    # Once a participant has claimed Web, its heartbeat cannot report Native.
    mismatched_heartbeat = _post(request, f"/api/voip/calls/{call_id}/heartbeat",
        lambda: app.routes["/api/voip/calls/<call_id>/heartbeat"](call_id),
        callee["private"], callee["wallet"], {
            "device_id": callee_device, "tab_id": callee_tab,
            "seq": 1, "media_state": "connected", "media_engine": "native",
        })
    assert isinstance(mismatched_heartbeat, tuple) and mismatched_heartbeat[1] == 409

    callee_heartbeat = _post(request, f"/api/voip/calls/{call_id}/heartbeat",
        lambda: app.routes["/api/voip/calls/<call_id>/heartbeat"](call_id),
        callee["private"], callee["wallet"], {
            "device_id": callee_device, "tab_id": callee_tab,
            "seq": 1, "media_state": "connected", "media_engine": "web",
        })
    web_heartbeat = _post(request, f"/api/voip/calls/{call_id}/heartbeat",
        lambda: app.routes["/api/voip/calls/<call_id>/heartbeat"](call_id),
        caller["private"], caller["wallet"], {
            "device_id": caller_device, "tab_id": caller_tab,
            "seq": 1, "media_state": "connected", "media_engine": "web",
        })
    assert callee_heartbeat["success"] and web_heartbeat["success"]

    rows = conn.execute(
        "SELECT caller_media_engine,callee_media_engine FROM voip_calls WHERE call_id=?", (call_id,)
    ).fetchone()
    assert tuple(rows) == ("web", "web")
    conn.close()
