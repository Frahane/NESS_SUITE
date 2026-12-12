"""Paid TURN/IP-masking contract tests; no real TURN server or live payments."""
import base64
import json
import sqlite3
import time
from datetime import datetime, timezone

import pytest
import voip
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature


def _b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _token() -> str:
    import secrets
    return _b64u(secrets.token_bytes(24))


def _keypair():
    private = ec.generate_private_key(ec.SECP256R1())
    nums = private.public_key().public_numbers()
    jwk = {
        "kty": "EC", "crv": "P-256",
        "x": _b64u(nums.x.to_bytes(32, "big")),
        "y": _b64u(nums.y.to_bytes(32, "big")),
    }
    return private, jwk


def _sign(private, payload):
    der = private.sign(voip._json(payload).encode(), ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der)
    return _b64u(r.to_bytes(32, "big") + s.to_bytes(32, "big"))


def _signed_signal(private, call_id, sender, recipient, signal_type, data):
    message = {
        "v": 1,
        "call_id": call_id,
        "from": sender,
        "to": recipient,
        "type": signal_type,
        "data": data,
    }
    return {"message": message, "signature": _sign(private, message)}


class _Request:
    is_json = True
    method = "POST"
    path = "/"
    data = {}

    def get_json(self, silent=False):
        return self.data


class _App:
    def __init__(self):
        self.routes = {}

    def route(self, path, methods=None):
        def register(func):
            self.routes[path] = func
            return func
        return register


def _post_raw(request, path, route, private, wallet_id, extra=None):
    payload = dict(extra or {})
    payload.update({
        "wallet_id": wallet_id,
        "method": "POST",
        "path": path,
        "timestamp": int(time.time()),
        "nonce": _token(),
    })
    payload["signature"] = _sign(private, payload)
    request.path = path
    request.method = "POST"
    request.data = payload
    return route()


def _post(request, path, route, private, wallet_id, extra=None):
    result = _post_raw(request, path, route, private, wallet_id, extra)
    if isinstance(result, tuple) and len(result) == 2 and isinstance(result[0], dict):
        return result[0]
    return result


def _register_identity(request, routes, private, jwk):
    wallet_id = voip.wallet_id_for_jwk(jwk)
    proof_nonce = _token()
    payload = {
        "wallet_id": wallet_id,
        "public_jwk": jwk,
        "proof_nonce": proof_nonce,
        "purpose": "NESS-VOICE-IDENTITY-REGISTRATION-v1",
    }
    request.path = "/api/voip/identity"
    request.method = "POST"
    request.data = dict(payload, proof=_sign(private, payload))
    result = routes["/api/voip/identity"]()
    assert result["success"] is True
    return wallet_id


@pytest.fixture
def ledger_db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    voip._schema(conn)
    yield conn
    conn.close()


def _add_wallet(conn, balance=0):
    private, jwk = _keypair()
    wallet_id = voip.wallet_id_for_jwk(jwk)
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        "INSERT INTO voip_identities(wallet_id,public_jwk,fingerprint,created_at,last_seen) VALUES(?,?,?,?,?)",
        (wallet_id, voip._json(jwk), voip.fingerprint_for_jwk(jwk), now, now),
    )
    conn.execute(
        "INSERT INTO voip_wallets(wallet_id,balance_seconds,created_at,updated_at) VALUES(?,?,?,?)",
        (wallet_id, balance, now, now),
    )
    if balance:
        conn.execute(
            "INSERT INTO voip_ledger(wallet_id,event_type,seconds,delta_available,idempotency_key,created_at) "
            "VALUES(?,'PURCHASE',?,?,?,?)",
            (wallet_id, balance, balance, f"test-purchase:{wallet_id}", now),
        )
    conn.commit()
    return wallet_id, private, jwk


def _insert_connected(conn, caller, callee, *, call_id="relay-bill-test", rate=90,
                      remainder=0, billing_enabled=1, privacy_mode="relay", now=None):
    now = time.time() if now is None else float(now)
    stamp = datetime.fromtimestamp(now, timezone.utc).isoformat()
    conn.execute(
        """INSERT INTO voip_calls(
            call_id,caller_id,callee_id,state,created_at,ringing_until,
            caller_heartbeat,callee_heartbeat,caller_media_state,callee_media_state,last_billed_at,
            privacy_mode,billing_enabled,billing_credit_seconds_per_minute,billing_rate_remainder
        ) VALUES(?,?,?,'connected',?,?,?,?,?,?,?, ?,?,?,?)""",
        (call_id, caller, callee, stamp, stamp, now, now, "connected", "connected", now,
         privacy_mode, billing_enabled, rate, remainder),
    )
    return conn.execute("SELECT * FROM voip_calls WHERE call_id=?", (call_id,)).fetchone()



def _crossed_privacy_routes_json():
    return json.dumps([
        {
            "operator_id": "relay-a",
            "ingress_urls": ["turns:ingress-a.example.net:5349?transport=tcp"],
            "egress_operator_id": "relay-b",
            "egress_relay_ips": ["1.1.1.1"],
            "turn_secret": "b" * 64,
        },
        {
            "operator_id": "relay-b",
            "ingress_urls": ["turns:ingress-b.example.net:5349?transport=tcp"],
            "egress_operator_id": "relay-a",
            "egress_relay_ips": ["8.8.8.8"],
            "turn_secret": "a" * 64,
        },
    ])


def _set_crossed_privacy_env(monkeypatch, *, enabled="1", guardrails="1"):
    monkeypatch.setenv("NESS_VOIP_IP_MASKING_ENABLED", enabled)
    monkeypatch.setenv("NESS_VOIP_TURN_TOPOLOGY", "crossed_split_tls_v2")
    monkeypatch.setenv("NESS_VOIP_PRIVACY_RELAY_ROUTES_JSON", _crossed_privacy_routes_json())
    monkeypatch.setenv("NESS_VOIP_PRIVACY_CROSS_RELAY_CONFIRMED", "1")
    monkeypatch.setenv("NESS_VOIP_TURN_RELAY_GUARDRAILS_CONFIRMED", guardrails)
    monkeypatch.setenv("NESS_VOIP_TURN_CREDENTIAL_TTL_SEC", "3600")
    monkeypatch.setenv("NESS_VOIP_TURN_CREDENTIAL_RENEW_BEFORE_SEC", "180")

def test_ip_masking_policy_requires_crossed_operators_and_fails_closed(monkeypatch):
    monkeypatch.setenv("NESS_VOIP_IP_MASKING_ENABLED", "1")
    monkeypatch.setenv("NESS_VOIP_TURN_TOPOLOGY", "split_tls_v1")
    monkeypatch.setenv("NESS_VOIP_TURN_URLS", "turn:relay.example.net:3478?transport=udp")
    monkeypatch.setenv("NESS_VOIP_TURN_RELAY_IPS", "1.1.1.1")
    monkeypatch.setenv("NESS_VOIP_TURN_SECRET", "s" * 40)
    monkeypatch.setenv("NESS_VOIP_TURN_RELAY_GUARDRAILS_CONFIRMED", "1")
    assert voip._voip_ip_masking_policy()["available"] is False

    _set_crossed_privacy_env(monkeypatch, guardrails="0")
    assert voip._voip_ip_masking_policy()["available"] is False
    assert voip._voip_ip_masking_policy()["relay_path_ready"] is False

    monkeypatch.setenv("NESS_VOIP_TURN_RELAY_GUARDRAILS_CONFIRMED", "1")
    policy = voip._voip_ip_masking_policy()
    assert policy["available"] is True
    assert policy["relay_path_ready"] is True
    assert policy["turn_topology"] == "crossed_split_tls_v2"
    assert policy["cross_operator_separation_confirmed"] is True
    assert policy["billing_model"] == "monthly_subscription"
    assert policy["subscription_required"] is True
    assert "subscription_price_usdt" not in policy

    monkeypatch.setenv("NESS_VOIP_PRIVACY_CROSS_RELAY_CONFIRMED", "0")
    assert voip._voip_ip_masking_policy()["available"] is False


def test_turn_url_parser_excludes_invalid_entries_and_rejects_credential_urls(monkeypatch):
    monkeypatch.setenv(
        "NESS_VOIP_TURN_URLS",
        "stun:stun.example.net:3478,turn:relay.example.net:3478?transport=udp,"
        "turn:bad.example.net:3478?transport=invalid,turn:user:pass@bad.example.net:3478,"
        "turns:tls-bad.example.net:5349?transport=udp,turn://double-slash.example.net:3478",
    )
    assert voip._voip_turn_urls() == ["turn:relay.example.net:3478?transport=udp"]
    monkeypatch.setenv("NESS_VOIP_TURN_SECRET", "s" * 40)
    monkeypatch.setenv("NESS_VOIP_TURN_RELAY_IPS", "1.1.1.1")
    assert voip._turn_configured() is True


def test_relay_sdp_rejects_private_origin_address_even_with_safe_relay_candidate(monkeypatch):
    monkeypatch.setenv("NESS_VOIP_TURN_RELAY_IPS", "1.1.1.1")
    leaked_origin = (
        "v=0\r\no=- 1 1 IN IP4 192.168.1.20\r\ns=-\r\nt=0 0\r\n"
        "c=IN IP4 0.0.0.0\r\na=candidate:1 1 udp 2122260223 1.1.1.1 55001 typ relay generation 0\r\n"
    )
    assert not voip._relay_sdp_is_safe(leaked_origin)


def test_relay_sdp_rejects_concrete_rtcp_address_and_unpinned_candidate(monkeypatch):
    monkeypatch.setenv("NESS_VOIP_TURN_RELAY_IPS", "1.1.1.1")
    concrete_rtcp = (
        "v=0\r\no=- 1 1 IN IP4 0.0.0.0\r\ns=-\r\nt=0 0\r\n"
        "c=IN IP4 0.0.0.0\r\na=rtcp:9 IN IP4 192.168.1.20\r\n"
        "a=candidate:1 1 udp 2122260223 1.1.1.1 55001 typ relay generation 0\r\n"
    )
    assert not voip._relay_sdp_is_safe(concrete_rtcp)
    unpinned_candidate = concrete_rtcp.replace("a=rtcp:9 IN IP4 192.168.1.20\r\n", "").replace("1.1.1.1", "8.8.8.8")
    assert not voip._relay_sdp_is_safe(unpinned_candidate)


def test_turn_relay_ip_allowlist_requires_public_literal_addresses(monkeypatch):
    monkeypatch.setenv("NESS_VOIP_TURN_RELAY_IPS", "1.1.1.1,2606:4700:4700::1111")
    assert voip._voip_turn_relay_ips() == ("1.1.1.1", "2606:4700:4700::1111")
    for invalid in ("192.168.1.10", "127.0.0.1", "10.0.0.1", "203.0.113.10", "not-an-ip"):
        monkeypatch.setenv("NESS_VOIP_TURN_RELAY_IPS", invalid)
        assert voip._voip_turn_relay_ips() == ()
    monkeypatch.setenv("NESS_VOIP_TURN_RELAY_IPS", "1.1.1.1,8.8.8.8," + ",".join(f"9.9.9.{i}" for i in range(1, 17)))
    assert voip._voip_turn_relay_ips() == ()  # More than 16 relay addresses is rejected.


def test_relay_candidate_must_match_explicit_public_relay_ip_allowlist(monkeypatch):
    monkeypatch.setenv("NESS_VOIP_TURN_RELAY_IPS", "1.1.1.1")
    assert voip._relay_candidate_is_safe("candidate:1 1 udp 2122260223 1.1.1.1 55001 typ relay generation 0")
    assert not voip._relay_candidate_is_safe("candidate:1 1 udp 2122260223 8.8.8.8 55001 typ relay generation 0")
    assert not voip._relay_candidate_is_safe("candidate:1 1 udp 2122260223 192.168.1.20 55001 typ relay generation 0")
    assert not voip._relay_candidate_is_safe("candidate:1 2 udp 2122260223 1.1.1.1 55001 typ relay generation 0")
    assert not voip._relay_candidate_is_safe("candidate:1 1 tcp 99999999999 1.1.1.1 55001 typ relay generation 0")


def test_turn_credentials_are_scoped_to_crossed_route_and_opaque(monkeypatch):
    _set_crossed_privacy_env(monkeypatch)
    monkeypatch.setenv("NESS_VOIP_STUN_URLS", "stun:stun.example.net:3478")
    bootstrap = voip._ice_servers("nv_" + "a" * 27)
    assert len(bootstrap) == 1
    assert bootstrap[0]["urls"] == ["stun:stun.example.net:3478"]
    assert "username" not in bootstrap[0]
    assert "credential" not in bootstrap[0]

    call_id = "call_" + "b" * 24
    wallet = "nv_" + "a" * 27
    route = voip._voip_privacy_relay_routes()[0]
    scoped = voip._ice_servers(wallet, call_id, allow_turn=True,
        credential_expires_at=int(time.time()) + 3600, opaque_tag="c" * 48, privacy_route=route)
    assert len(scoped) == 1
    assert scoped[0]["urls"] == route["ingress_urls"]
    assert wallet not in scoped[0]["username"]
    assert call_id not in scoped[0]["username"]
    assert scoped[0]["username"].endswith(":" + "c" * 48)
    assert scoped[0]["credential"]


def test_turn_credential_ttl_is_bounded_and_invalid_values_fail_closed(monkeypatch):
    _set_crossed_privacy_env(monkeypatch)
    wallet = "nv_" + "a" * 27
    call_id = "call_" + "b" * 24
    route = voip._voip_privacy_relay_routes()[0]
    monkeypatch.setenv("NESS_VOIP_TURN_CREDENTIAL_TTL_SEC", "599")
    assert voip._ice_servers(wallet, call_id, allow_turn=True, opaque_tag="a" * 48, privacy_route=route) == []
    monkeypatch.setenv("NESS_VOIP_TURN_CREDENTIAL_TTL_SEC", "86401")
    assert voip._ice_servers(wallet, call_id, allow_turn=True, opaque_tag="a" * 48, privacy_route=route) == []
    monkeypatch.setenv("NESS_VOIP_TURN_CREDENTIAL_TTL_SEC", "7200")
    result = voip._ice_servers(wallet, call_id, allow_turn=True,
        credential_expires_at=int(time.time()) + 7200, opaque_tag="a" * 48, privacy_route=route)
    assert result and result[0]["username"].split(":", 1)[0].isdigit()
    assert int(result[0]["username"].split(":", 1)[0]) - int(time.time()) in range(7198, 7202)


def test_group_call_policy_opens_only_after_operator_price_and_real_pwa_sfu_gate(monkeypatch):
    import ness_voice_sfu
    monkeypatch.setenv("NESS_VOIP_GROUP_CALLS_ENABLED", "1")
    monkeypatch.setenv("NESS_VOIP_GROUP_SUBSCRIPTION_PRICE_USDT", "5.00")
    # The retired per-participant variable is deliberately ignored.
    monkeypatch.setenv("NESS_VOIP_GROUP_CALL_CREDIT_SECONDS_PER_PARTICIPANT_MINUTE", "120")
    monkeypatch.setattr(ness_voice_sfu, "release_ready", lambda: False)
    blocked = voip._voip_group_call_policy()
    assert blocked["operator_requested"] is True
    assert "subscription_price_usdt" not in blocked
    assert blocked["subscription_plan"] == "monthly_30_day"
    assert blocked["enabled"] is False
    assert blocked["available"] is False
    assert blocked["reason"] == "sfu_or_client_release_gate_not_ready"
    assert blocked["native_android_host_required"] is False
    assert blocked["client_platform"] == "browser_pwa"

    monkeypatch.setattr(ness_voice_sfu, "release_ready", lambda: True)
    ready = voip._voip_group_call_policy()
    assert ready["enabled"] is True
    assert ready["available"] is True
    assert ready["reason"] == "ready"
    assert ready["billing_payer"] == "initiator_only"
    assert ready["billing_model"] == "monthly_owner_subscription"
    assert ready["invitees_pay"] is False
    assert ready["participant_minute_billing"] is False


def test_relay_call_creation_snapshots_price_and_ice_is_member_device_bound(monkeypatch):
    monkeypatch.setenv("NESS_VOIP_PREPAID_REQUIRED", "0")
    monkeypatch.setenv("NESS_VOIP_IP_MASKING_ENABLED", "1")
    monkeypatch.setenv("NESS_VOIP_IP_MASKING_CREDIT_SECONDS_PER_MINUTE", "90")
    # A legacy single-relay setup must fail closed.
    monkeypatch.setenv("NESS_VOIP_TURN_URLS", "turn:relay.example.net:3478?transport=udp")
    monkeypatch.setenv("NESS_VOIP_TURN_RELAY_IPS", "1.1.1.1")
    monkeypatch.setenv("NESS_VOIP_TURN_SECRET", "z" * 48)
    monkeypatch.setenv("NESS_VOIP_TURN_RELAY_GUARDRAILS_CONFIRMED", "1")
    monkeypatch.setenv("NESS_VOIP_STUN_URLS", "stun:stun.example.net:3478")

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    voip._schema(conn)
    request = _Request()
    app = _App()
    monkeypatch.setattr(voip, "init_voip_schema", lambda: None)
    monkeypatch.setattr(voip, "_start_push_dispatcher", lambda: None)
    voip.register(app, {
        "get_db": lambda: conn,
        "jsonify": lambda payload: payload,
        "request": request,
        "HAS_FLASK": False,
        "render_template": None,
        "_claim_tx": lambda *a, **k: True,
        "_tx_already_used": lambda *a, **k: False,
        "_rate_ok": lambda *a, **k: True,
        "_rate_key": lambda *a, **k: "test",
        "_rate_global": lambda *a, **k: True,
        "verify_nch_payment_on_chain": lambda *a, **k: {"ok": True},
        "ExplorerUnavailable": RuntimeError,
        "PaymentVerificationError": RuntimeError,
        "_normalize_txid": lambda value: value.lower(),
        "_is_plausible_txid": lambda value: len(value) >= 16,
        "_explorer_unavailable_payload": lambda exc: {"success": False, "error": str(exc)},
    })

    caller_private, caller_jwk = _keypair()
    callee_private, callee_jwk = _keypair()
    other_private, other_jwk = _keypair()
    caller = _register_identity(request, app.routes, caller_private, caller_jwk)
    callee = _register_identity(request, app.routes, callee_private, callee_jwk)
    other = _register_identity(request, app.routes, other_private, other_jwk)
    conn.execute("UPDATE voip_wallets SET balance_seconds=180 WHERE wallet_id=?", (caller,))
    conn.commit()

    caller_device, caller_tab = _token(), _token()
    callee_device, callee_tab = _token(), _token()
    request_key = _token()
    # A TURN URL and secret must not expose the paid product until the operator
    # explicitly attests that Coturn quotas, bandwidth caps and monitoring are set.
    monkeypatch.delenv("NESS_VOIP_TURN_RELAY_GUARDRAILS_CONFIRMED", raising=False)
    blocked = _post_raw(
        request, "/api/voip/calls", app.routes["/api/voip/calls"], caller_private, caller,
        {"callee_id": callee, "device_id": caller_device, "tab_id": caller_tab,
         "request_key": request_key, "privacy_mode": "relay"},
    )
    assert blocked[1] == 503
    assert conn.execute("SELECT COUNT(*) FROM voip_calls").fetchone()[0] == 0
    _set_crossed_privacy_env(monkeypatch)
    now_epoch = time.time()
    now_iso = datetime.fromtimestamp(now_epoch, timezone.utc).isoformat()
    conn.execute("INSERT INTO voip_ipmask_subscription_payments(intent_id,owner_wallet_id,plan,amount_nch,state,created_at,expires_at) VALUES(?,?, 'monthly',100,'paid',?,?)",
                 ("ipmask-test-intent", caller, now_iso, now_iso))
    conn.execute("INSERT INTO voip_ipmask_subscriptions(subscription_id,owner_wallet_id,intent_id,tx_hash,amount_nch,starts_at,expires_at,created_at) VALUES(?,?,?,?,?,?,?,?)",
                 ("ipmask-test-sub", caller, "ipmask-test-intent", "a" * 64, 100, now_epoch-1, now_epoch+2*3600, now_epoch))
    conn.commit()
    created = _post(
        request, "/api/voip/calls", app.routes["/api/voip/calls"], caller_private, caller,
        {"callee_id": callee, "device_id": caller_device, "tab_id": caller_tab,
         "request_key": request_key, "privacy_mode": "relay"},
    )
    assert created["success"] is True
    assert created["privacy_mode"] == "relay"
    assert created["billing_credit_seconds_per_minute"] == 0
    call_id = created["call_id"]
    row = conn.execute("SELECT * FROM voip_calls WHERE call_id=?", (call_id,)).fetchone()
    assert (row["privacy_mode"], row["billing_enabled"], row["billing_credit_seconds_per_minute"], row["privacy_subscription_id"]) == ("relay", 0, 0, "ipmask-test-sub")
    assert json.loads(row["privacy_route_pair_json"])["v"] == 2
    caller_route = voip._voip_privacy_route_for_member(row, caller)
    callee_route = voip._voip_privacy_route_for_member(row, callee)
    assert caller_route and callee_route
    assert caller_route["operator_id"] != callee_route["operator_id"]
    assert caller_route["egress_operator_id"] == callee_route["operator_id"]

    # A retry with the same key and same terms is idempotent even if an
    # operator disables new relay calls after the original request succeeded.
    monkeypatch.setenv("NESS_VOIP_IP_MASKING_ENABLED", "0")
    retry = _post(
        request, "/api/voip/calls", app.routes["/api/voip/calls"], caller_private, caller,
        {"callee_id": callee, "device_id": caller_device, "tab_id": caller_tab,
         "request_key": request_key, "privacy_mode": "relay"},
    )
    assert retry["success"] is True and retry["deduplicated"] is True
    assert retry["call_id"] == call_id

    # The same key cannot silently switch to direct/free mode.
    conflict = _post_raw(
        request, "/api/voip/calls", app.routes["/api/voip/calls"], caller_private, caller,
        {"callee_id": callee, "device_id": caller_device, "tab_id": caller_tab,
         "request_key": request_key, "privacy_mode": "direct"},
    )
    assert conflict[1] == 409

    # No TURN credential is returned from the bootstrap route.
    bootstrap = _post(request, "/api/voip/ice", app.routes["/api/voip/ice"], caller_private, caller, {})
    assert all("username" not in item and "credential" not in item for item in bootstrap["ice_servers"])

    conn.execute(
        "UPDATE voip_calls SET state='accepted',callee_device_id=?,callee_tab_id=? WHERE call_id=?",
        (callee_device, callee_tab, call_id),
    )
    conn.commit()
    caller_ice = _post(
        request, "/api/voip/ice", app.routes["/api/voip/ice"], caller_private, caller,
        {"call_id": call_id, "device_id": caller_device, "tab_id": caller_tab},
    )
    assert caller_ice["success"] is True
    assert caller_ice["privacy_mode"] == "relay"
    assert caller_ice["ice_transport_policy"] == "relay"
    assert len(caller_ice["ice_servers"]) == 1
    assert caller_ice["ice_servers"][0]["urls"] == caller_route["ingress_urls"]
    assert caller_ice["expected_local_relay_ips"] == caller_route["egress_relay_ips"]
    assert caller_ice["expected_remote_relay_ips"] == callee_route["egress_relay_ips"]
    assert "turn_secret" not in json.dumps(caller_ice)
    first_turn_username = caller_ice["ice_servers"][0]["username"]
    assert call_id not in first_turn_username and caller not in first_turn_username
    assert len(first_turn_username.rsplit(":", 1)[1]) == 48
    caller_relay_ip = caller_route["egress_relay_ips"][0]
    first_turn_credential = caller_ice["ice_servers"][0]["credential"]
    first_turn_expiry = caller_ice["turn_credential_expires_at"]
    assert caller_ice["turn_credential_generation"] == 1
    assert caller_ice["turn_credential_renewable"] is True

    # Repeated ICE authorization must reuse the exact username/credential.
    # Coturn user-quota is keyed by username; minting a new timestamp per retry
    # would create extra independent quota buckets for the same call member.
    repeated_caller_ice = _post(
        request, "/api/voip/ice", app.routes["/api/voip/ice"], caller_private, caller,
        {"call_id": call_id, "device_id": caller_device, "tab_id": caller_tab},
    )
    assert repeated_caller_ice["ice_servers"][0]["username"] == first_turn_username
    assert repeated_caller_ice["ice_servers"][0]["credential"] == first_turn_credential
    assert repeated_caller_ice["turn_credential_generation"] == 1

    # The lease rotates once when inside the configured renewal window, then
    # subsequent retries reuse generation 2 instead of minting new users.
    renew_at = first_turn_expiry - caller_ice["turn_credential_renew_before_sec"] + 10
    monkeypatch.setattr(voip.time, "time", lambda: float(renew_at))
    renewed_caller_ice = _post(
        request, "/api/voip/ice", app.routes["/api/voip/ice"], caller_private, caller,
        {"call_id": call_id, "device_id": caller_device, "tab_id": caller_tab},
    )
    assert renewed_caller_ice["turn_credential_generation"] == 2
    assert renewed_caller_ice["turn_credential_renewable"] is True
    assert renewed_caller_ice["ice_servers"][0]["username"] != first_turn_username
    renewed_again = _post(
        request, "/api/voip/ice", app.routes["/api/voip/ice"], caller_private, caller,
        {"call_id": call_id, "device_id": caller_device, "tab_id": caller_tab},
    )
    assert renewed_again["ice_servers"][0]["username"] == renewed_caller_ice["ice_servers"][0]["username"]
    assert renewed_again["turn_credential_generation"] == 2

    callee_ice = _post(
        request, "/api/voip/ice", app.routes["/api/voip/ice"], callee_private, callee,
        {"call_id": call_id, "device_id": callee_device, "tab_id": callee_tab},
    )
    assert callee_ice["success"] is True
    assert callee_ice["privacy_mode"] == "relay"
    assert callee_ice["billing_payer"] == "monthly_subscription"
    assert callee_ice["billing_credit_seconds_per_minute"] == 0
    assert callee_ice["expected_local_relay_ips"] == callee_route["egress_relay_ips"]
    assert callee_ice["expected_remote_relay_ips"] == caller_route["egress_relay_ips"]

    # Both members independently renew their own short-lived TURN lease. The
    # callee must request a signed ICE restart from the caller (the only
    # designated offerer), and the server accepts only its current generation.
    callee_first_username = callee_ice["ice_servers"][0]["username"]
    callee_renew_at = callee_ice["turn_credential_expires_at"] - callee_ice["turn_credential_renew_before_sec"] + 10
    monkeypatch.setattr(voip.time, "time", lambda: float(callee_renew_at))
    renewed_callee_ice = _post(
        request, "/api/voip/ice", app.routes["/api/voip/ice"], callee_private, callee,
        {"call_id": call_id, "device_id": callee_device, "tab_id": callee_tab},
    )
    assert renewed_callee_ice["success"] is True
    assert renewed_callee_ice["turn_credential_generation"] == 2
    assert renewed_callee_ice["ice_servers"][0]["username"] != callee_first_username
    assert renewed_callee_ice["turn_credential_renewable"] is False
    assert renewed_callee_ice["turn_credential_expires_at"] == int(row["privacy_subscription_expires_at"])

    signal_path = f"/api/voip/calls/{call_id}/signal"
    signal_route = lambda: app.routes["/api/voip/calls/<call_id>/signal"](call_id)
    renewal_envelope = _signed_signal(
        callee_private, call_id, callee, caller, "relay-renewal-request",
        {"generation": renewed_callee_ice["turn_credential_generation"]},
    )
    accepted_renewal = _post(
        request, signal_path, signal_route, callee_private, callee,
        {"device_id": callee_device, "tab_id": callee_tab,
         "signal_type": "relay-renewal-request", "payload": renewal_envelope},
    )
    assert accepted_renewal["success"] is True

    stale_renewal = _post_raw(
        request, signal_path, signal_route, callee_private, callee,
        {"device_id": callee_device, "tab_id": callee_tab,
         "signal_type": "relay-renewal-request",
         "payload": _signed_signal(callee_private, call_id, callee, caller,
                                   "relay-renewal-request", {"generation": 1})},
    )
    assert stale_renewal[1] == 422
    wrong_sender_renewal = _post_raw(
        request, signal_path, signal_route, caller_private, caller,
        {"device_id": caller_device, "tab_id": caller_tab,
         "signal_type": "relay-renewal-request",
         "payload": _signed_signal(caller_private, call_id, caller, callee,
                                   "relay-renewal-request", {"generation": 2})},
    )
    assert wrong_sender_renewal[1] == 422
    extra_data_renewal = _post_raw(
        request, signal_path, signal_route, callee_private, callee,
        {"device_id": callee_device, "tab_id": callee_tab,
         "signal_type": "relay-renewal-request",
         "payload": _signed_signal(callee_private, call_id, callee, caller,
                                   "relay-renewal-request", {"generation": 2, "call_id": call_id})},
    )
    assert extra_data_renewal[1] == 422


    # The final TURN lease is capped at the paid entitlement boundary. It is
    # rotated once to that exact boundary, then explicitly marked non-renewable.
    # Renewal is calculated against the shrinking entitlement window, not a
    # fixed 180-second margin. Trigger just inside the effective half-remaining
    # window so the final lease can be capped exactly at subscription expiry.
    entitlement_gap = int(row["privacy_subscription_expires_at"]) - int(
        renewed_caller_ice["turn_credential_expires_at"]
    )
    assert entitlement_gap > 0
    final_renew_at = renewed_caller_ice["turn_credential_expires_at"] - max(1, entitlement_gap - 1)
    monkeypatch.setattr(voip.time, "time", lambda: float(final_renew_at))
    final_lease = _post(
        request, "/api/voip/ice", app.routes["/api/voip/ice"], caller_private, caller,
        {"call_id": call_id, "device_id": caller_device, "tab_id": caller_tab},
    )
    assert final_lease["turn_credential_generation"] == 3
    assert final_lease["turn_credential_renewable"] is False
    assert final_lease["turn_credential_expires_at"] == int(row["privacy_subscription_expires_at"])
    # The subscription's database timestamp may contain fractional seconds;
    # TURN signs whole-second expiries and must still mark this final lease closed.
    assert final_lease["turn_credential_expires_at"] == int(float(row["privacy_subscription_expires_at"]))
    final_lease_retry = _post(
        request, "/api/voip/ice", app.routes["/api/voip/ice"], caller_private, caller,
        {"call_id": call_id, "device_id": caller_device, "tab_id": caller_tab},
    )
    assert final_lease_retry["turn_credential_generation"] == 3
    assert final_lease_retry["turn_credential_renewable"] is False

    # Relay signaling is checked server-side as well as by the receiving UI.
    # Host/srflx candidates and relay candidates carrying raddr/rport are
    # rejected before they can expose the participant's address to the peer.
    signal_route = lambda: app.routes["/api/voip/calls/<call_id>/signal"](call_id)
    host_candidate = _signed_signal(
        caller_private, call_id, caller, callee, "ice",
        {"candidate": "candidate:1 1 udp 2122260223 192.168.1.20 54000 typ host", "sdpMid": "0", "sdpMLineIndex": 0},
    )
    blocked_host = _post_raw(
        request, f"/api/voip/calls/{call_id}/signal", signal_route, caller_private, caller,
        {"device_id": caller_device, "tab_id": caller_tab, "signal_type": "ice", "payload": host_candidate},
    )
    assert blocked_host[1] == 422

    related_address_candidate = _signed_signal(
        caller_private, call_id, caller, callee, "ice",
        {"candidate": f"candidate:2 1 udp 2122260223 {caller_relay_ip} 55000 typ relay raddr 192.168.1.20 rport 54000", "sdpMid": "0", "sdpMLineIndex": 0},
    )
    blocked_related_address = _post_raw(
        request, f"/api/voip/calls/{call_id}/signal", signal_route, caller_private, caller,
        {"device_id": caller_device, "tab_id": caller_tab, "signal_type": "ice", "payload": related_address_candidate},
    )
    assert blocked_related_address[1] == 422

    safe_relay_candidate = _signed_signal(
        caller_private, call_id, caller, callee, "ice",
        {"candidate": f"candidate:3 1 udp 2122260223 {caller_relay_ip} 55001 typ relay generation 0 ufrag a1b2", "sdpMid": "0", "sdpMLineIndex": 0},
    )
    accepted_relay_candidate = _post(
        request, f"/api/voip/calls/{call_id}/signal", signal_route, caller_private, caller,
        {"device_id": caller_device, "tab_id": caller_tab, "signal_type": "ice", "payload": safe_relay_candidate},
    )
    assert accepted_relay_candidate["success"] is True

    invalid_signature = dict(safe_relay_candidate)
    invalid_signature["signature"] = _token()
    blocked_bad_signature = _post_raw(
        request, f"/api/voip/calls/{call_id}/signal", signal_route, caller_private, caller,
        {"device_id": caller_device, "tab_id": caller_tab, "signal_type": "ice", "payload": invalid_signature},
    )
    assert blocked_bad_signature[1] == 422

    host_sdp = "v=0\r\no=- 1 1 IN IP4 0.0.0.0\r\ns=-\r\nt=0 0\r\nc=IN IP4 0.0.0.0\r\na=candidate:4 1 udp 1 192.168.1.20 54000 typ host\r\n"
    blocked_host_sdp = _post_raw(
        request, f"/api/voip/calls/{call_id}/signal", signal_route, caller_private, caller,
        {"device_id": caller_device, "tab_id": caller_tab, "signal_type": "offer",
         "payload": _signed_signal(caller_private, call_id, caller, callee, "offer", {"sdp": host_sdp})},
    )
    assert blocked_host_sdp[1] == 422

    safe_sdp = f"v=0\r\no=- 1 1 IN IP4 0.0.0.0\r\ns=-\r\nt=0 0\r\nc=IN IP4 0.0.0.0\r\na=candidate:5 1 udp 1 {caller_relay_ip} 55001 typ relay generation 0 ufrag a1b2\r\n"
    accepted_sdp = _post(
        request, f"/api/voip/calls/{call_id}/signal", signal_route, caller_private, caller,
        {"device_id": caller_device, "tab_id": caller_tab, "signal_type": "offer",
         "payload": _signed_signal(caller_private, call_id, caller, callee, "offer", {"sdp": safe_sdp})},
    )
    assert accepted_sdp["success"] is True

    not_member = _post_raw(
        request, "/api/voip/ice", app.routes["/api/voip/ice"], other_private, other,
        {"call_id": call_id, "device_id": _token(), "tab_id": _token()},
    )
    assert not_member[1] == 404

    # Operator can disable future relay calls without rewriting this accepted
    # call's immutable price snapshot or invalidating its active TURN flow.
    monkeypatch.setenv("NESS_VOIP_IP_MASKING_ENABLED", "0")
    continued = _post(
        request, "/api/voip/ice", app.routes["/api/voip/ice"], caller_private, caller,
        {"call_id": call_id, "device_id": caller_device, "tab_id": caller_tab},
    )
    assert continued["success"] is True and continued["privacy_mode"] == "relay"
    assert conn.execute("SELECT billing_credit_seconds_per_minute FROM voip_calls WHERE call_id=?", (call_id,)).fetchone()[0] == 0

    subscription_expiry = float(row["privacy_subscription_expires_at"])
    monkeypatch.setattr(voip.time, "time", lambda: subscription_expiry + 2)
    expired_lease = _post_raw(
        request, "/api/voip/ice", app.routes["/api/voip/ice"], caller_private, caller,
        {"call_id": call_id, "device_id": caller_device, "tab_id": caller_tab},
    )
    assert expired_lease[1] == 403
    assert expired_lease[0]["error_code"] == "IP_PRIVACY_SUBSCRIPTION_EXPIRED"
    conn.close()


def test_relay_billing_charges_snapshotted_rate_and_tracks_wall_time_separately(ledger_db, monkeypatch):
    monkeypatch.setenv("NESS_VOIP_PREPAID_REQUIRED", "0")
    caller, _, _ = _add_wallet(ledger_db, 200)
    callee, _, _ = _add_wallet(ledger_db, 0)
    now = time.time()
    call = _insert_connected(ledger_db, caller, callee, rate=90, now=now)
    assert voip._reserve_up_to(ledger_db, call, 60) == 60
    ledger_db.execute("UPDATE voip_calls SET last_billed_at=? WHERE call_id=?", (now - 2.0, call["call_id"]))
    call = ledger_db.execute("SELECT * FROM voip_calls WHERE call_id=?", (call["call_id"],)).fetchone()

    voip._tick_billing(ledger_db, call, now)

    current = ledger_db.execute("SELECT billable_millis,billed_seconds,reserved_seconds FROM voip_calls WHERE call_id=?", (call["call_id"],)).fetchone()
    assert tuple(current) == (2000, 3, 57)
    accrual = ledger_db.execute(
        "SELECT elapsed_millis,metadata_json FROM voip_ledger WHERE call_id=? AND event_type='TIME_ACCRUAL'",
        (call["call_id"],),
    ).fetchone()
    assert accrual["elapsed_millis"] == 3000  # wallet-credit ms, not wall-clock ms
    assert json.loads(accrual["metadata_json"])["accrued_wall_millis"] == 2000
    assert json.loads(accrual["metadata_json"])["credit_rate_seconds_per_minute"] == 90
    wallet = ledger_db.execute("SELECT balance_seconds,reserved_seconds,fractional_millis FROM voip_wallets WHERE wallet_id=?", (caller,)).fetchone()
    assert tuple(wallet) == (140, 57, 0)


def test_relay_billing_carries_exact_fractional_rate_remainder(ledger_db, monkeypatch):
    monkeypatch.setenv("NESS_VOIP_PREPAID_REQUIRED", "0")
    caller, _, _ = _add_wallet(ledger_db, 100)
    callee, _, _ = _add_wallet(ledger_db, 0)
    now = time.time()
    call = _insert_connected(ledger_db, caller, callee, call_id="relay-fraction", rate=91, now=now)
    assert voip._reserve_up_to(ledger_db, call, 60) == 60
    ledger_db.execute("UPDATE voip_calls SET last_billed_at=? WHERE call_id=?", (now - 1, call["call_id"]))
    voip._tick_billing(ledger_db, ledger_db.execute("SELECT * FROM voip_calls WHERE call_id=?", (call["call_id"],)).fetchone(), now)
    first = ledger_db.execute("SELECT billing_rate_remainder,billed_seconds FROM voip_calls WHERE call_id=?", (call["call_id"],)).fetchone()
    wallet_first = ledger_db.execute("SELECT fractional_millis FROM voip_wallets WHERE wallet_id=?", (caller,)).fetchone()[0]
    assert tuple(first) == (40, 1)
    assert wallet_first == 516

    next_now = now + 1
    ledger_db.execute("UPDATE voip_calls SET caller_heartbeat=?,callee_heartbeat=?,last_billed_at=? WHERE call_id=?",
                      (next_now, next_now, now, call["call_id"]))
    second = ledger_db.execute("SELECT * FROM voip_calls WHERE call_id=?", (call["call_id"],)).fetchone()
    voip._tick_billing(ledger_db, second, next_now)
    final = ledger_db.execute("SELECT billing_rate_remainder,billable_millis,billed_seconds FROM voip_calls WHERE call_id=?", (call["call_id"],)).fetchone()
    wallet_final = ledger_db.execute("SELECT fractional_millis FROM voip_wallets WHERE wallet_id=?", (caller,)).fetchone()[0]
    assert tuple(final) == (20, 2000, 3)
    assert wallet_final == 33
    consumed = ledger_db.execute("SELECT COALESCE(SUM(seconds),0) FROM voip_ledger WHERE wallet_id=? AND event_type='CONSUMPTION'", (caller,)).fetchone()[0]
    assert consumed == 3


def test_relay_billing_caps_real_time_at_funded_balance_and_ends_call(ledger_db, monkeypatch):
    monkeypatch.setenv("NESS_VOIP_PREPAID_REQUIRED", "0")
    caller, _, _ = _add_wallet(ledger_db, 1)
    callee, _, _ = _add_wallet(ledger_db, 0)
    now = time.time()
    call = _insert_connected(ledger_db, caller, callee, call_id="relay-exhaust", rate=1200, now=now)
    assert voip._reserve_up_to(ledger_db, call, 1) == 1
    ledger_db.execute("UPDATE voip_calls SET last_billed_at=? WHERE call_id=?", (now - 2, call["call_id"]))
    voip._tick_billing(ledger_db, ledger_db.execute("SELECT * FROM voip_calls WHERE call_id=?", (call["call_id"],)).fetchone(), now)
    final = ledger_db.execute("SELECT state,end_reason,billable_millis,billed_seconds,reserved_seconds FROM voip_calls WHERE call_id=?", (call["call_id"],)).fetchone()
    assert tuple(final) == ("ended", "balance_exhausted", 50, 1, 0)
    wallet = ledger_db.execute("SELECT balance_seconds,reserved_seconds,fractional_millis FROM voip_wallets WHERE wallet_id=?", (caller,)).fetchone()
    assert tuple(wallet) == (0, 0, 0)


def test_free_call_billing_snapshot_stays_free_after_operator_switch(ledger_db, monkeypatch):
    monkeypatch.setenv("NESS_VOIP_PREPAID_REQUIRED", "1")
    caller, _, _ = _add_wallet(ledger_db, 30)
    callee, _, _ = _add_wallet(ledger_db, 0)
    now = time.time()
    call = _insert_connected(ledger_db, caller, callee, call_id="snapshot-free", rate=0,
                             billing_enabled=0, privacy_mode="direct", now=now)
    ledger_db.execute("UPDATE voip_calls SET last_billed_at=? WHERE call_id=?", (now - 2, call["call_id"]))
    voip._tick_billing(ledger_db, ledger_db.execute("SELECT * FROM voip_calls WHERE call_id=?", (call["call_id"],)).fetchone(), now)
    row = ledger_db.execute("SELECT billed_seconds,billable_millis FROM voip_calls WHERE call_id=?", (call["call_id"],)).fetchone()
    wallet = ledger_db.execute("SELECT balance_seconds,reserved_seconds FROM voip_wallets WHERE wallet_id=?", (caller,)).fetchone()
    assert tuple(row) == (0, 0)
    assert tuple(wallet) == (30, 0)


def test_call_privacy_and_billing_terms_are_immutable(ledger_db):
    caller, _, _ = _add_wallet(ledger_db, 30)
    callee, _, _ = _add_wallet(ledger_db, 0)
    now = datetime.now(timezone.utc).isoformat()
    ledger_db.execute(
        """INSERT INTO voip_calls(call_id,caller_id,callee_id,state,created_at,ringing_until,
            privacy_mode,billing_enabled,billing_credit_seconds_per_minute)
            VALUES('immutable-relay',?,?,'ringing',?,?,'relay',1,90)""",
        (caller, callee, now, now),
    )
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        ledger_db.execute("UPDATE voip_calls SET billing_credit_seconds_per_minute=60 WHERE call_id='immutable-relay'")
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        ledger_db.execute("UPDATE voip_calls SET privacy_mode='direct' WHERE call_id='immutable-relay'")
    with pytest.raises(sqlite3.IntegrityError, match="positive caller-funded"):
        ledger_db.execute(
            "INSERT INTO voip_calls(call_id,caller_id,callee_id,state,created_at,ringing_until,privacy_mode,billing_enabled,billing_credit_seconds_per_minute) "
            "VALUES('invalid-relay',?,?,'ringing',?,?,'relay',0,0)",
            (caller, callee, now, now),
        )


def test_monthly_ipmask_checkout_settlement_and_replay_are_end_to_end(monkeypatch):
    import voip_ipmask

    for key, value in {
        "NESS_VOIP_IP_MASKING_ENABLED": "1",
        "NESS_VOIP_IP_MASKING_SUBSCRIPTION_PRICE_USDT": "1.50",
        "NESS_VOIP_IP_MASKING_SUBSCRIPTION_DAYS": "30",
        "NESS_VOIP_IP_MASKING_SUBSCRIPTION_SALES_ENABLED": "1",
        "NESS_VOIP_IP_MASKING_SUBSCRIPTION_PAYMENT_BINDING_CONFIRMED": "1",
        "NESS_VOIP_TURN_TOPOLOGY": "crossed_split_tls_v2",
        "NESS_VOIP_PRIVACY_RELAY_ROUTES_JSON": _crossed_privacy_routes_json(),
        "NESS_VOIP_PRIVACY_CROSS_RELAY_CONFIRMED": "1",
        "NESS_VOIP_TURN_CREDENTIAL_TTL_SEC": "3600",
        "NESS_VOIP_TURN_CREDENTIAL_RENEW_BEFORE_SEC": "180",
        "NESS_VOIP_TURN_RELAY_GUARDRAILS_CONFIRMED": "1",
        "NESS_XBTS_PRICING_ACTIVATION_CONFIRMED": "1",
    }.items():
        monkeypatch.setenv(key, value)

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    voip._schema(conn)
    conn.executescript("""
    CREATE TABLE payment_intents (
        intent_id TEXT PRIMARY KEY, product TEXT NOT NULL, plan TEXT NOT NULL,
        amount_nch INTEGER NOT NULL, pay_address TEXT NOT NULL, status TEXT NOT NULL,
        tx_hash TEXT, created_at TEXT NOT NULL, expires_at TEXT NOT NULL,
        verified_at TEXT, wallet_id TEXT, derivation_branch INTEGER,
        derivation_index INTEGER, address_source TEXT NOT NULL,
        chain_genesis_hash TEXT
    );
    CREATE TABLE payment_checkout_keys (
        product TEXT NOT NULL, checkout_owner TEXT NOT NULL, checkout_key_hash TEXT NOT NULL,
        intent_id TEXT NOT NULL, plan TEXT NOT NULL, amount_nch INTEGER NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY(product,checkout_owner,checkout_key_hash)
    );
    """)
    conn.commit()

    quote_checked = datetime.now(timezone.utc)
    quote_expiry = quote_checked.replace(microsecond=0).timestamp() + 600
    quote_checked_iso = quote_checked.isoformat().replace("+00:00", "Z")
    quote_expiry_iso = datetime.fromtimestamp(quote_expiry, timezone.utc).isoformat().replace("+00:00", "Z")
    quote = {
        "success": True, "pricing_available": True, "production_eligible": False,
        "market_capacity_sufficient": False,
        "token_amount_due": "15000", "amount_due_atomic_units": 15000,
        "catalog_price_usdt": "1.5", "target_usdt_with_buffer": "1.5375",
        "execution_buffer_bps": 250, "usdt_asset_id": "1.3.5589",
        "market_value_usdt": "1.538", "effective_usdt_per_asset": "0.0001025",
        "route": "direct", "head_block_number": 116900000,
        "head_block_time": quote_checked_iso,
        "checked_at_utc": quote_checked_iso,
        "quote_expires_at": quote_expiry_iso,
        "book_sha256": "a" * 64, "source": "XBTS_BITSHARES_ONCHAIN_ORDERBOOK",
    }
    monkeypatch.setattr(voip_ipmask, "get_oracle_status", lambda: {
        "enabled": True, "pricing_activation_confirmed": True,
    })
    monkeypatch.setattr(voip_ipmask, "get_settlement_quote", lambda *a, **k: dict(quote))

    def fake_persist(db, *, intent_id, product, plan, amount_nch, created_at, expires_at,
                     commit, checkout_key, checkout_owner):
        digest = __import__("hashlib").sha256(checkout_key.encode("ascii")).hexdigest()
        existing = db.execute(
            "SELECT intent_id FROM payment_checkout_keys WHERE product=? AND checkout_owner=? AND checkout_key_hash=?",
            (product, checkout_owner, digest),
        ).fetchone()
        if existing:
            row = db.execute("SELECT * FROM payment_intents WHERE intent_id=?", (existing[0],)).fetchone()
            return {"intent_id": row["intent_id"], "amount_nch": row["amount_nch"],
                    "pay_address": row["pay_address"], "created_at": row["created_at"],
                    "expires_at": row["expires_at"], "address_source": "xpub",
                    "status": row["status"], "resumed": True}
        address = "NCH-INTENT-RECEIVE-ADDRESS"
        db.execute("""INSERT INTO payment_intents(
            intent_id,product,plan,amount_nch,pay_address,status,created_at,expires_at,
            wallet_id,derivation_branch,derivation_index,address_source,chain_genesis_hash
        ) VALUES(?,?,?,?,?,'pending',?,?,?,0,7,'xpub','')""",
            (intent_id, product, plan, amount_nch, address, created_at, expires_at, "privateness-treasury"))
        db.execute("""INSERT INTO payment_checkout_keys(
            product,checkout_owner,checkout_key_hash,intent_id,plan,amount_nch,created_at
        ) VALUES(?,?,?,?,?,?,?)""",
            (product, checkout_owner, digest, intent_id, plan, amount_nch, created_at))
        return {"intent_id": intent_id, "amount_nch": amount_nch, "pay_address": address,
                "created_at": created_at, "expires_at": expires_at,
                "address_source": "xpub", "status": "pending", "resumed": False}

    monkeypatch.setattr(voip_ipmask, "persist_payment_intent", fake_persist)
    monkeypatch.setattr(voip, "init_voip_schema", lambda: None)
    monkeypatch.setattr(voip, "_start_push_dispatcher", lambda: None)
    request = _Request()
    app = _App()
    txid = "b" * 64
    dependencies = {
        "get_db": lambda: conn, "jsonify": lambda payload: payload,
        "request": request, "HAS_FLASK": False, "render_template": None,
        "_rate_ok": lambda *a, **k: True, "_rate_key": lambda value: value,
        "_claim_tx": lambda *a, **k: True, "_tx_already_used": lambda *a, **k: False,
        "verify_nch_payment_on_chain": lambda *a, **k: {
            "ok": True, "hours_received": 15000, "block_seq": 116900001,
            "block_hash": "c" * 40, "confirmations": 3,
        },
        "ExplorerUnavailable": type("ExplorerUnavailable", (RuntimeError,), {}),
        "PaymentVerificationError": type("PaymentVerificationError", (RuntimeError,), {}),
        "_normalize_txid": lambda value: str(value).lower(),
        "_is_plausible_txid": lambda value: len(value) == 64,
        "_payment_intent_verification_policy": lambda *a, **k: (True, False),
        "_payment_intent_snapshot_unchanged": lambda *a, **k: True,
        "_persist_verified_payment_address_credit": lambda *a, **k: None,
        "_record_payment_address_credit": lambda *a, **k: None,
        "_explorer_unavailable_payload": lambda exc: {"success": False},
    }
    voip.register(app, dependencies)
    private, jwk = _keypair()
    wallet_id = _register_identity(request, app.routes, private, jwk)

    status = _post(request, "/api/voip/ip-masking/subscription/status",
                   app.routes["/api/voip/ip-masking/subscription/status"], private, wallet_id)
    assert status["success"] is True
    assert status["ip_masking"]["billing_model"] == "monthly_subscription"
    assert status["ip_masking"]["sales_available"] is True
    assert status["subscription"]["price_nch"] == "15000"
    assert "price_usdt" not in status["subscription"]
    assert "market_valuation" not in status["subscription"]
    assert "subscription_price_usdt" not in status["ip_masking"]

    checkout_key = _token() + _token()
    intent = _post(request, "/api/voip/ip-masking/subscription/intent",
                   app.routes["/api/voip/ip-masking/subscription/intent"], private, wallet_id,
                   {"checkout_key": checkout_key})
    assert intent["success"] is True, intent
    assert intent["amount_nch"] == 15000
    assert intent["amount_asset"] == "NCH"
    assert "catalog_price_usdt" not in intent
    assert intent["address_source"] == "xpub"
    assert intent["pay_address"] == "NCH-INTENT-RECEIVE-ADDRESS"

    verified = _post(request, "/api/voip/ip-masking/subscription/verify",
                     app.routes["/api/voip/ip-masking/subscription/verify"], private, wallet_id,
                     {"intent_id": intent["intent_id"], "tx_hash": txid})
    assert verified["success"] is True
    assert verified["subscription"]["active"] is True
    assert verified["subscription"]["expires_at"] - verified["subscription"]["starts_at"] == 30 * 86400
    assert conn.execute("SELECT status FROM payment_intents WHERE intent_id=?", (intent["intent_id"],)).fetchone()[0] == "paid"

    replay = _post(request, "/api/voip/ip-masking/subscription/verify",
                   app.routes["/api/voip/ip-masking/subscription/verify"], private, wallet_id,
                   {"intent_id": intent["intent_id"], "tx_hash": txid})
    assert replay["success"] is True and replay["already_paid"] is True
    assert conn.execute("SELECT COUNT(*) FROM voip_ipmask_subscriptions").fetchone()[0] == 1
    conn.close()


def test_ip_privacy_customer_copy_uses_monthly_entitlement_not_voice_minute_billing():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    js = (root / "static/js/voip.js").read_text(encoding="utf-8")
    html = (root / "templates/voip.html").read_text(encoding="utf-8")

    assert "IP hidden from you · this call remains free to you" in js
    assert "Answering remains free" in js
    assert "Monthly IP privacy is active for this call" in js
    assert "credit-seconds per connected minute" not in js
    assert "caller pays the displayed Voice-credit rate" not in js
    assert 'id="call-ip-masking" type="checkbox" aria-describedby=' in html
    assert "Hide my IP address" in html
    assert "Optional monthly protection" not in html
    assert "When active, calls use relay-only media routing" not in html
    assert "The other caller cannot see your public IP." in html
    assert 'input.disabled = false;' in js
    assert 'IP privacy relay is not deployed yet.' in js
