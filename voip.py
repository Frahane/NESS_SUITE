"""NESS Voice — anonymous, cryptographically addressed WebRTC calling.

The service deliberately has no phone-number, email, or signup dependency.
Identity is a client-generated P-256 signing key. The server stores only its
public key and an opaque wallet identifier derived from that key.

Media is normally peer-to-peer WebRTC (DTLS-SRTP), with an optional paid
Coturn relay mode for 1:1 IP masking. The signaling server never receives
media. Signed SDP binds the WebRTC DTLS certificate fingerprint to the
caller/callee identity key, preventing a signaling relay from silently
substituting a media endpoint. This is classical cryptography, not PQC.

Billing is server-authoritative, based on server monotonic wall-clock intervals
between fresh, two-sided media heartbeats. No browser clock determines charges.
"""
from __future__ import annotations

from payment_verification_errors import public_payment_verification_error

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import time
import threading
from concurrent.futures import ThreadPoolExecutor
import socket
import ipaddress
from urllib.parse import urlparse
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from config import DB_PATH
from payment_security import payment_intent_is_live, payment_intent_can_be_verified
from payment_intents import (create_payment_intent as persist_payment_intent, PaymentIntentError,
                              payment_intent_failure_response, find_payment_checkout)
from voip_conferences import init_schema as _init_voip_conference_schema, cleanup as _cleanup_voip_conferences
from voip_ipmask import (
    init_schema as _init_voip_ipmask_schema,
    active_subscription as _active_ipmask_subscription,
    register_routes as _register_ipmask_subscription_routes,
)

try:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    CRYPTO_AVAILABLE = True
except Exception:  # pragma: no cover - fail closed at runtime
    CRYPTO_AVAILABLE = False

_deps: dict[str, Any] = {}
_WALLET_RE = re.compile(r"^nv_[A-Za-z0-9_-]{27}$")
_B64URL_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_ACTIVE_STATES = ("ringing", "accepted", "connected")
_MAX_SIGNAL_BYTES = 64 * 1024
_HEARTBEAT_FRESH_SEC = 5
_HEARTBEAT_MAX_DELTA_SEC = 2
_RECONNECT_GRACE_SEC = 25
_RING_TIMEOUT_SEC = 45
_CALL_FOREGROUND_LEASE_SEC = 9.0
_RESERVE_TARGET_SECONDS = 60
_PUSH_WORKER_STARTED = False
_PUSH_WORKER_LOCK = threading.Lock()
_PUSH_ALLOWED_SUFFIXES = (".push.services.mozilla.com", ".fcm.googleapis.com", ".push.apple.com")


def _voip_purchase_binding_ready() -> bool:
    """Hard release gate for Voice paid minutes.

    The generic per-intent xPub allocation and intent-bound destination check
    are now integrated, but the actual wallet vectors/configuration, live
    PrivateNess endpoint behavior, late-payment/reorg reconciliation and full
    Voice-specific adversarial acceptance suite are not yet certified. This
    must remain False until a deliberate code review releases it; no environment
    variable is allowed to bypass this barrier.
    """
    return False


def _revoke_native_suite_push_registration(db, device_id: str, now: float) -> None:
    """Revoke ordinary Suite alerts with their paired native device.

    A product-alert FCM/APNs token is a separate credential from the Voice call
    token. Device revocation must invalidate both in the same DB transaction.
    The table check keeps older database bootstrap order safe during migrations.
    """
    exists = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ness_native_suite_push_registrations'"
    ).fetchone()
    if not exists:
        return
    db.execute(
        "UPDATE ness_native_suite_push_registrations SET state='revoked',revoked_at=?,updated_at=? "
        "WHERE device_id=? AND state='active'", (now, now, device_id)
    )
    db.execute(
        "UPDATE ness_native_suite_notification_outbox SET state='suppressed',lease_until=NULL,lease_token=NULL "
        "WHERE device_id=? AND state IN ('pending','sending')", (device_id,)
    )


def _voip_prepaid_required() -> bool:
    """Whether outgoing direct calls require purchased Voice time.

    The default is deliberately free. Turning prepaid billing on is an
    explicit operator decision and does not bypass the purchase-binding gate.
    """
    value = os.environ.get("NESS_VOIP_PREPAID_REQUIRED", "0").strip().lower()
    return value in ("1", "true", "yes", "on")


def _env_enabled(name: str, default: str = "0") -> bool:
    return os.environ.get(name, default).strip().lower() in ("1", "true", "yes", "on")


def _voip_turn_urls() -> list[str]:
    """Return only syntactically valid TURN/TURNS endpoints from operator config."""
    valid: list[str] = []
    for raw in os.environ.get("NESS_VOIP_TURN_URLS", "").split(","):
        value = raw.strip()
        match = re.match(r"^(turn|turns):(.+)$", value, re.IGNORECASE)
        if not match or any(ch.isspace() for ch in value):
            continue
        authority_and_query = match.group(2).split("?", 1)
        authority = authority_and_query[0].strip()
        query = authority_and_query[1].strip().lower() if len(authority_and_query) > 1 else ""
        if not authority or authority.startswith("//"):
            continue
        try:
            parsed = urlparse(f"//{authority}")
            if not parsed.hostname or not parsed.port or not 1 <= int(parsed.port) <= 65535:
                continue
            if parsed.username or parsed.password or parsed.path or parsed.fragment:
                continue
        except ValueError:
            continue
        scheme = match.group(1).lower()
        if query and query not in ("transport=udp", "transport=tcp"):
            continue
        if scheme == "turns" and query == "transport=udp":
            continue
        if value not in valid:
            valid.append(value)
        if len(valid) >= 4:
            break
    return valid


def _legacy_voip_turn_relay_ips() -> tuple[str, ...]:
    """Read the deprecated one-relay allowlist for diagnostics only.

    Paid IP Privacy never uses this legacy configuration. It remains solely so
    older direct-mode tooling and migrations can inspect historic settings.
    """
    raw = os.environ.get("NESS_VOIP_TURN_RELAY_IPS", "")
    if len(raw) > 2048:
        return ()
    result: list[str] = []
    for item in raw.split(","):
        value = item.strip()
        if not value:
            continue
        if "%" in value:
            return ()
        try:
            parsed = ipaddress.ip_address(value)
        except ValueError:
            return ()
        if not parsed.is_global:
            return ()
        canonical = parsed.compressed
        if canonical not in result:
            result.append(canonical)
        if len(result) > 16:
            return ()
    return tuple(result)


def _privacy_route_urls(raw_urls: Any) -> tuple[str, ...]:
    """Accept only explicit turns: TCP ingress URLs, never STUN/plain TURN."""
    if not isinstance(raw_urls, list) or not 1 <= len(raw_urls) <= 4:
        return ()
    result: list[str] = []
    for raw in raw_urls:
        if not isinstance(raw, str):
            return ()
        value = raw.strip()
        if len(value) > 300 or any(ch.isspace() for ch in value):
            return ()
        match = re.fullmatch(r"turns:(.+)", value, re.IGNORECASE)
        if not match:
            return ()
        authority_query = match.group(1).split("?", 1)
        authority = authority_query[0].strip()
        query = authority_query[1].strip().lower() if len(authority_query) > 1 else ""
        if query != "transport=tcp" or not authority or authority.startswith("//"):
            return ()
        try:
            parsed = urlparse(f"//{authority}")
            if (not parsed.hostname or not parsed.port or not 1 <= int(parsed.port) <= 65535
                    or parsed.username or parsed.password or parsed.path or parsed.fragment):
                return ()
        except ValueError:
            return ()
        normalized = f"turns:{authority}?transport=tcp"
        if normalized in result:
            return ()
        result.append(normalized)
    return tuple(result)


def _privacy_route_ip_list(raw_ips: Any) -> tuple[str, ...]:
    if not isinstance(raw_ips, list) or not 1 <= len(raw_ips) <= 8:
        return ()
    result: list[str] = []
    for raw in raw_ips:
        if not isinstance(raw, str) or "%" in raw:
            return ()
        try:
            parsed = ipaddress.ip_address(raw.strip())
        except ValueError:
            return ()
        if not parsed.is_global:
            return ()
        canonical = parsed.compressed
        if canonical in result:
            return ()
        result.append(canonical)
    return tuple(result)


def _voip_privacy_relay_routes() -> tuple[dict, ...]:
    """Load and strictly validate the reciprocal two-operator relay topology.

    A client enters operator A's raw-TCP L4 ingress. Its browser TURN TLS
    session passes unchanged through an outer mTLS tunnel to operator B's
    Coturn. The other participant uses the reciprocal route. The ingress
    cannot inspect TURN metadata; Coturn sees the partner ingress address and
    the opposite Coturn relay address, never the original client source IP.
    """
    raw = os.environ.get("NESS_VOIP_PRIVACY_RELAY_ROUTES_JSON", "").strip()
    if not raw or len(raw.encode("utf-8")) > 16_384:
        return ()
    try:
        decoded = json.loads(raw)
    except (TypeError, ValueError, json.JSONDecodeError):
        return ()
    if not isinstance(decoded, list) or len(decoded) != 2:
        return ()
    routes: list[dict] = []
    ids: set[str] = set()
    all_urls: set[str] = set()
    all_ips: set[str] = set()
    required = {"operator_id", "ingress_urls", "egress_operator_id", "egress_relay_ips", "turn_secret"}
    for item in decoded:
        if not isinstance(item, dict) or set(item.keys()) != required:
            return ()
        operator_id = item.get("operator_id")
        egress_operator_id = item.get("egress_operator_id")
        secret = item.get("turn_secret")
        if (not isinstance(operator_id, str) or not re.fullmatch(r"[a-z0-9][a-z0-9._-]{2,63}", operator_id)
                or operator_id in ids):
            return ()
        if (not isinstance(egress_operator_id, str)
                or not re.fullmatch(r"[a-z0-9][a-z0-9._-]{2,63}", egress_operator_id)):
            return ()
        if not isinstance(secret, str) or len(secret.encode("utf-8")) < 32:
            return ()
        try:
            secret.encode("ascii")
        except UnicodeEncodeError:
            return ()
        urls = _privacy_route_urls(item.get("ingress_urls"))
        relay_ips = _privacy_route_ip_list(item.get("egress_relay_ips"))
        if not urls or not relay_ips:
            return ()
        if any(url in all_urls for url in urls) or any(ip in all_ips for ip in relay_ips):
            return ()
        ids.add(operator_id)
        all_urls.update(urls)
        all_ips.update(relay_ips)
        routes.append({
            "operator_id": operator_id,
            "ingress_urls": list(urls),
            "egress_operator_id": egress_operator_id,
            "egress_relay_ips": list(relay_ips),
            "turn_secret": secret,
        })
    by_id = {route["operator_id"]: route for route in routes}
    if len(by_id) != 2:
        return ()
    for route in routes:
        peer_id = route["egress_operator_id"]
        if peer_id == route["operator_id"] or peer_id not in by_id:
            return ()
        if by_id[peer_id]["egress_operator_id"] != route["operator_id"]:
            return ()
    # Canonical ordering is essential: route assignment must be deterministic
    # on every app worker and every request for the same call.
    return tuple(sorted(routes, key=lambda route: route["operator_id"]))


def _privacy_route_fingerprint(routes: tuple[dict, ...] | None = None) -> str:
    routes = routes if routes is not None else _voip_privacy_relay_routes()
    if len(routes) != 2:
        return ""
    canonical = []
    for route in routes:
        canonical.append({
            "operator_id": route["operator_id"],
            "ingress_urls": route["ingress_urls"],
            "egress_operator_id": route["egress_operator_id"],
            "egress_relay_ips": route["egress_relay_ips"],
            # Hash the secret into the configuration fingerprint without ever
            # persisting or exposing the raw secret in a call snapshot.
            "turn_secret_sha256": hashlib.sha256(route["turn_secret"].encode("ascii")).hexdigest(),
        })
    return hashlib.sha256(_json(canonical).encode("utf-8")).hexdigest()


def _voip_privacy_route_pair_snapshot(call_id: str) -> str:
    routes = _voip_privacy_relay_routes()
    fingerprint = _privacy_route_fingerprint(routes)
    if len(routes) != 2 or not fingerprint:
        return ""
    # Stable per-call ordering; caller/callee receive different ingress
    # operators, and retries/workers cannot independently choose another pair.
    offset = hashlib.sha256(str(call_id).encode("utf-8")).digest()[0] & 1
    caller_route, callee_route = routes[offset], routes[1 - offset]
    return _json({
        "v": 2,
        "caller_operator_id": caller_route["operator_id"],
        "callee_operator_id": callee_route["operator_id"],
        "route_fingerprint": fingerprint,
    })


def _voip_privacy_route_for_member(call, wallet_id: str) -> dict | None:
    """Resolve this call member's immutable cross-operator route or fail closed."""
    try:
        snapshot_raw = str(call["privacy_route_pair_json"] or "")
        snapshot = json.loads(snapshot_raw)
        if not isinstance(snapshot, dict) or snapshot.get("v") != 2:
            return None
        routes = _voip_privacy_relay_routes()
        if (len(routes) != 2 or not hmac.compare_digest(
                str(snapshot.get("route_fingerprint") or ""), _privacy_route_fingerprint(routes))):
            return None
        if wallet_id == str(call["caller_id"]):
            operator_id = snapshot.get("caller_operator_id")
        elif wallet_id == str(call["callee_id"]):
            operator_id = snapshot.get("callee_operator_id")
        else:
            return None
        route = next((item for item in routes if item["operator_id"] == operator_id), None)
        if not route:
            return None
        other_id = route["egress_operator_id"]
        if wallet_id == str(call["caller_id"]):
            if other_id != snapshot.get("callee_operator_id"):
                return None
        elif other_id != snapshot.get("caller_operator_id"):
            return None
        return route
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        return None


def _voip_turn_relay_ips(route_operator_id: str | None = None) -> tuple[str, ...]:
    """Pinned public egress addresses for the crossed TURN route pool."""
    routes = _voip_privacy_relay_routes()
    if routes:
        selected = [route for route in routes if route_operator_id is None or route["operator_id"] == route_operator_id]
        return tuple(ip for route in selected for ip in route["egress_relay_ips"])
    # Deprecated diagnostic fallback; never qualifies paid relay mode.
    return _legacy_voip_turn_relay_ips()


def _turn_configured() -> bool:
    """Legacy syntactic TURN readiness (not sufficient for paid IP Privacy)."""
    secret = os.environ.get("NESS_VOIP_TURN_SECRET", "")
    return len(secret.encode("utf-8")) >= 32 and bool(_voip_turn_urls()) and bool(_legacy_voip_turn_relay_ips())


def _voip_turn_privacy_urls(route: dict | None = None) -> tuple[str, ...]:
    """Return the public TLS/TCP ingress URL list for one crossed relay route."""
    if route is not None:
        return tuple(route.get("ingress_urls") or ())
    return ()


def _voip_privacy_operator_separation_confirmed() -> bool:
    routes = _voip_privacy_relay_routes()
    return bool(
        _env_enabled("NESS_VOIP_PRIVACY_CROSS_RELAY_CONFIRMED")
        and len(routes) == 2
        and routes[0]["operator_id"] != routes[1]["operator_id"]
        and routes[0]["egress_operator_id"] == routes[1]["operator_id"]
        and routes[1]["egress_operator_id"] == routes[0]["operator_id"]
    )


def _turn_privacy_configured() -> bool:
    """Require two reciprocal, independently operated crossed TURN paths."""
    return bool(
        os.environ.get("NESS_VOIP_TURN_TOPOLOGY", "").strip().lower() == "crossed_split_tls_v2"
        and _voip_privacy_relay_routes()
        and _voip_privacy_operator_separation_confirmed()
    )

def _voip_turn_credential_ttl() -> int | None:
    try:
        ttl = int(os.environ.get("NESS_VOIP_TURN_CREDENTIAL_TTL_SEC", "3600"))
    except (TypeError, ValueError):
        return None
    return ttl if 600 <= ttl <= 86400 else None


def _voip_turn_credential_renew_before(ttl: int | None = None) -> int | None:
    """Return the bounded renewal window for call-scoped TURN credentials.

    The same credential username is reused for the lifetime of a lease. This
    matters because Coturn quotas are keyed by username: minting a fresh
    timestamp on every ICE-config request would let retries evade per-user
    allocation quotas. A new username is only issued near expiry, once per
    participant/call lease generation.
    """
    ttl = ttl if ttl is not None else _voip_turn_credential_ttl()
    if ttl is None:
        return None
    try:
        renew_before = int(os.environ.get("NESS_VOIP_TURN_CREDENTIAL_RENEW_BEFORE_SEC", "180"))
    except (TypeError, ValueError):
        return None
    # At least 30 seconds of overlap is useful for both peers to negotiate an
    # ICE restart, but renewal may not consume half or more of the credential's
    # useful lifetime.
    if not 30 <= renew_before <= min(900, ttl // 2):
        return None
    return renew_before


def _voip_ip_masking_policy() -> dict:
    """Operational availability for the monthly 1:1 privacy subscription.

    Direct calls remain free. A relay-mode call has no per-minute wallet debit;
    the caller must hold an active 30-day subscription, snapshot into the call.
    """
    enabled = _env_enabled("NESS_VOIP_IP_MASKING_ENABLED")
    configured = _turn_privacy_configured()
    credential_ttl = _voip_turn_credential_ttl()
    renew_before = _voip_turn_credential_renew_before(credential_ttl)
    guardrails_confirmed = _env_enabled("NESS_VOIP_TURN_RELAY_GUARDRAILS_CONFIRMED")
    operator_separation_confirmed = _voip_privacy_operator_separation_confirmed()
    try:
        price = Decimal(str(os.environ.get("NESS_VOIP_IP_MASKING_SUBSCRIPTION_PRICE_USDT", "1.50")).strip())
        price_valid = price.is_finite() and Decimal("0") < price <= Decimal("1000")
    except (InvalidOperation, TypeError, ValueError):
        price = None
        price_valid = False
    relay_path_ready = bool(configured and guardrails_confirmed and credential_ttl and renew_before)
    return {
        "enabled": enabled,
        "available": bool(enabled and relay_path_ready),
        "relay_path_ready": relay_path_ready,
        "subscription_required": True,
        "subscription_days": 30,
        "credential_ttl_sec": credential_ttl,
        "credential_renew_before_sec": renew_before,
        "billing_payer": "caller",
        "billing_model": "monthly_subscription",
        "turn_configured": configured,
        "turn_topology": "crossed_split_tls_v2" if configured else "not_qualified",
        "cross_operator_separation_confirmed": operator_separation_confirmed,
        "turn_relay_ip_allowlist_configured": bool(_voip_turn_relay_ips()) if configured else False,
        "turn_relay_ip_count": len(_voip_turn_relay_ips()) if configured else 0,
        "relay_guardrails_confirmed": guardrails_confirmed,
    }


def _voip_group_call_policy() -> dict:
    """Expose the owner-paid group-call policy using the real PWA/SFU gates.

    Group media is browser/PWA-first and does not require an Android native host.
    The API must report ready only when the operator requested the feature, a
    positive owner-subscription price exists, and the exact SFU/client/revocation
    release gates pass. Subscription sales have an additional payment-binding gate
    in voip_conferences.py.
    """
    from decimal import Decimal, InvalidOperation
    raw_price_usdt = str(os.environ.get("NESS_VOIP_GROUP_SUBSCRIPTION_PRICE_USDT", "")).strip()
    try:
        price_usdt = Decimal(raw_price_usdt)
        price_valid = price_usdt.is_finite() and Decimal("0") < price_usdt <= Decimal("100000")
    except (InvalidOperation, ValueError):
        price_usdt = None
        price_valid = False
    try:
        maximum = int(os.environ.get("NESS_VOIP_GROUP_CALL_MAX_PARTICIPANTS", "4"))
    except (TypeError, ValueError):
        maximum = 4
    requested = _env_enabled("NESS_VOIP_GROUP_CALLS_ENABLED")
    try:
        from ness_voice_sfu import release_ready
        media_ready = bool(release_ready())
    except Exception:
        media_ready = False
    if not requested:
        reason = "group_calls_disabled"
    elif not price_valid:
        reason = "group_monthly_price_not_configured"
    elif not media_ready:
        reason = "sfu_or_client_release_gate_not_ready"
    else:
        reason = "ready"
    available = bool(requested and price_valid and media_ready)
    return {
        "enabled": available,
        "available": available,
        "operator_requested": requested,
        "subscription_plan": "monthly_30_day",
        "max_participants": max(3, min(8, maximum)),
        "billing_payer": "initiator_only",
        "billing_model": "monthly_owner_subscription",
        "invitees_pay": False,
        "participant_minute_billing": False,
        "reason": reason,
        "native_android_host_required": False,
        "client_platform": "browser_pwa",
    }


def _call_billing_enabled(call) -> bool:
    """Use the immutable call snapshot; NULL is legacy behavior only."""
    try:
        snapshot = call["billing_enabled"]
    except (KeyError, IndexError, TypeError):
        snapshot = None
    if snapshot is None:
        return _voip_prepaid_required()
    if snapshot not in (0, 1):
        raise sqlite3.IntegrityError("call billing snapshot is not boolean")
    return bool(snapshot)


def _call_billing_rate(call) -> int:
    try:
        value = int(call["billing_credit_seconds_per_minute"] or 0)
        snapshot = call["billing_enabled"]
    except (KeyError, IndexError, TypeError, ValueError):
        value, snapshot = 60, None
    if snapshot is None and value <= 0:
        return 60
    if value <= 0 or value > 3600:
        raise sqlite3.IntegrityError("billable call has an invalid snapshotted credit rate")
    return value


def _voip_sales_enabled() -> bool:
    return (os.environ.get("NESS_VOIP_ENABLE_SALES", "0").strip() == "1"
            and _voip_purchase_binding_ready())


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime | None = None) -> str:
    return (value or _now()).isoformat()


def _json(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), sort_keys=True, ensure_ascii=True)


def _b64u_decode(value: str) -> bytes:
    value = (value or "").strip()
    if not value or not _B64URL_RE.fullmatch(value):
        raise ValueError("Invalid base64url")
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _canonical_public_jwk(jwk: dict) -> dict:
    if not isinstance(jwk, dict):
        raise ValueError("Invalid public key")
    if jwk.get("kty") != "EC" or jwk.get("crv") != "P-256":
        raise ValueError("Only P-256 identity keys are supported")
    x = _b64u_decode(jwk.get("x", ""))
    y = _b64u_decode(jwk.get("y", ""))
    if len(x) != 32 or len(y) != 32:
        raise ValueError("Invalid P-256 public key coordinates")
    # Require canonical unpadded base64url to avoid alternate encodings of one key.
    if base64.urlsafe_b64encode(x).decode("ascii").rstrip("=") != jwk["x"]:
        raise ValueError("Non-canonical P-256 x coordinate")
    if base64.urlsafe_b64encode(y).decode("ascii").rstrip("=") != jwk["y"]:
        raise ValueError("Non-canonical P-256 y coordinate")
    return {"crv": "P-256", "kty": "EC", "x": jwk["x"], "y": jwk["y"]}


def wallet_id_for_jwk(jwk: dict) -> str:
    canonical = _canonical_public_jwk(jwk)
    digest = hashlib.sha256(_json(canonical).encode("utf-8")).digest()[:20]
    return "nv_" + base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def fingerprint_for_jwk(jwk: dict) -> str:
    canonical = _canonical_public_jwk(jwk)
    digest = hashlib.sha256(_json(canonical).encode("utf-8")).digest()
    raw = digest.hex().upper()
    return " ".join(raw[i:i + 4] for i in range(0, 64, 4))


def _public_key_from_jwk(jwk: dict):
    if not CRYPTO_AVAILABLE:
        raise RuntimeError("Cryptography dependency unavailable")
    key = _canonical_public_jwk(jwk)
    x = int.from_bytes(_b64u_decode(key["x"]), "big")
    y = int.from_bytes(_b64u_decode(key["y"]), "big")
    return ec.EllipticCurvePublicNumbers(x, y, ec.SECP256R1()).public_key()


def _verify_signature(public_jwk: dict, signed_payload: dict, signature_b64: str) -> bool:
    try:
        signature = _b64u_decode(signature_b64)
        if len(signature) != 64:
            return False
        r = int.from_bytes(signature[:32], "big")
        s = int.from_bytes(signature[32:], "big")
        der = encode_dss_signature(r, s)
        _public_key_from_jwk(public_jwk).verify(
            der, _json(signed_payload).encode("utf-8"), ec.ECDSA(hashes.SHA256())
        )
        return True
    except Exception:
        return False


_NATIVE_APP_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9]*(?:\.[A-Za-z][A-Za-z0-9]*){1,8}$")
_NATIVE_DEVICE_ID_RE = re.compile(r"^nd_[A-Za-z0-9_-]{27}$")
_NATIVE_CHALLENGE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{20,80}$")
_NATIVE_VERSION_RE = re.compile(r"^[0-9][A-Za-z0-9.+_-]{0,47}$")
_NATIVE_KEY_STORAGE_CLAIMS = {
    "android_keystore_hardware", "android_keystore_software",
    "apple_secure_enclave", "apple_keychain"
}
# Receipts are transport/alert observations only. Call-state transitions remain
# exclusively server-authoritative; a device receipt can never claim ANSWERED.
_NATIVE_RECEIPT_TYPES = {
    "push_received", "notification_presented", "alert_started", "alert_stopped"
}
_NATIVE_PUSH_PROVIDERS = {"fcm", "apns", "apns_voip"}


def _verify_signature_bytes(public_jwk: dict, message: bytes, signature_b64: str) -> bool:
    """Verify the native wire format: 64-byte P-256 r||s, SHA-256, no DER ambiguity."""
    try:
        signature = _b64u_decode(signature_b64)
        if len(signature) != 64 or not isinstance(message, bytes) or len(message) > 8192:
            return False
        r = int.from_bytes(signature[:32], "big")
        s = int.from_bytes(signature[32:], "big")
        if not (1 <= r < 2**256 and 1 <= s < 2**256):
            return False
        der = encode_dss_signature(r, s)
        _public_key_from_jwk(public_jwk).verify(der, message, ec.ECDSA(hashes.SHA256()))
        return True
    except Exception:
        return False


def _native_device_id(platform: str, app_id: str, public_jwk: dict) -> str:
    """Stable device-key handle; no hardware or app-attestation claim is implied."""
    canonical = _canonical_public_jwk(public_jwk)
    material = f"NESS-NATIVE-DEVICE-ID-v1\n{platform}\n{app_id}\n{_json(canonical)}".encode("ascii")
    return "nd_" + base64.urlsafe_b64encode(hashlib.sha256(material).digest()[:20]).decode("ascii").rstrip("=")


def _native_pairing_message(wallet_id: str, device_id: str, challenge_id: str,
                            challenge: str, expires_at: int) -> bytes:
    return ("NESS-VOICE-NATIVE-PAIR-v1\n" + wallet_id + "\n" + device_id + "\n" +
            challenge_id + "\n" + challenge + "\n" + str(int(expires_at))).encode("ascii")


def _native_push_token_message(wallet_id: str, device_id: str, challenge_id: str,
                               challenge: str, expires_at: int, provider: str,
                               token_hash: str) -> bytes:
    return ("NESS-VOICE-NATIVE-PUSH-TOKEN-v1\n" + wallet_id + "\n" + device_id + "\n" +
            challenge_id + "\n" + challenge + "\n" + str(int(expires_at)) + "\n" +
            provider + "\n" + token_hash).encode("ascii")


def _native_receipt_message(wallet_id: str, device_id: str, challenge_id: str,
                            challenge: str, expires_at: int, receipt_type: str,
                            object_id: str, device_timestamp: int) -> bytes:
    return ("NESS-VOICE-NATIVE-RECEIPT-v1\n" + wallet_id + "\n" + device_id + "\n" +
            challenge_id + "\n" + challenge + "\n" + str(int(expires_at)) + "\n" +
            receipt_type + "\n" + object_id + "\n" + str(int(device_timestamp))).encode("ascii")


def _native_call_status_message(wallet_id: str, device_id: str, call_id: str,
                                nonce: str, device_timestamp: int) -> bytes:
    """Canonical request signature for paired-device call-state reconciliation."""
    return ("NESS-VOICE-NATIVE-CALL-STATUS-v1\n" + wallet_id + "\n" + device_id + "\n" +
            call_id + "\n" + nonce + "\n" + str(int(device_timestamp))).encode("ascii")


def _native_proof_challenge_request_message(device_id: str, purpose: str, nonce: str,
                                             timestamp: int, provider: str = "",
                                             token_hash: str = "", receipt_type: str = "",
                                             object_id: str = "") -> bytes:
    """Canonical device signature for requesting a fresh proof challenge while WebView is idle."""
    fields = (device_id, purpose, provider or "-", token_hash or "-",
              receipt_type or "-", object_id or "-", nonce, str(int(timestamp)))
    return ("NESS-VOICE-NATIVE-PROOF-CHALLENGE-REQUEST-v1\n" + "\n".join(fields)).encode("ascii")


def _native_allowed_app_id(platform: str, app_id: str) -> bool:
    """Exact operator allowlist. Empty configuration disables enrollment, never widens it."""
    env_name = "NESS_NATIVE_ANDROID_APP_IDS" if platform == "android" else "NESS_NATIVE_IOS_APP_IDS"
    allowed = {item.strip() for item in os.environ.get(env_name, "").split(",") if item.strip()}
    return bool(allowed) and app_id in allowed


def _native_endpoint_rate_status(action: str, limit: int = 60) -> int:
    """Layer stable per-route/per-client-IP throttling over the coarse Voice pre-auth guard."""
    rate_ok = _deps.get("_rate_ok")
    rate_key = _deps.get("_rate_key")
    rate_global = _deps.get("_rate_global")
    if not callable(rate_ok) or not callable(rate_key) or not callable(rate_global):
        return 503
    if not rate_global(f"voip_native_{action}", limit=6000, window=60):
        return 503
    key = rate_key(f"voip_native_{action}")
    if not rate_ok(key, limit=limit, window=60):
        return 429
    return 200


def _native_push_storage_keyring() -> tuple[str, dict[str, bytes]]:
    """Load an independently managed, versioned native-token encryption keyring.

    The current key is configured separately from the Web Push subscription key.
    Retired key IDs may remain in NESS_VOIP_NATIVE_PUSH_STORAGE_KEYRING_JSON so
    deployments can decrypt tokens during a controlled rotation.
    """
    current_id = os.environ.get("NESS_VOIP_NATIVE_PUSH_STORAGE_KEY_ID", "v1").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", current_id):
        raise ValueError("Invalid native push storage key identifier")
    keys: dict[str, bytes] = {}
    raw_current = os.environ.get("NESS_VOIP_NATIVE_PUSH_STORAGE_KEY", "").strip()
    if raw_current:
        current = _b64u_decode(raw_current)
        if len(current) != 32:
            raise ValueError("Native push storage key must be 32 bytes")
        keys[current_id] = current
    retired_raw = os.environ.get("NESS_VOIP_NATIVE_PUSH_STORAGE_KEYRING_JSON", "").strip()
    if retired_raw:
        retired = json.loads(retired_raw)
        if not isinstance(retired, dict) or len(retired) > 8:
            raise ValueError("Invalid native push storage keyring")
        for key_id, encoded in retired.items():
            if not isinstance(key_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", key_id):
                raise ValueError("Invalid native push storage key identifier")
            if not isinstance(encoded, str):
                raise ValueError("Invalid native push storage key material")
            material = _b64u_decode(encoded)
            if len(material) != 32:
                raise ValueError("Native push storage keys must be 32 bytes")
            if key_id in keys and not hmac.compare_digest(keys[key_id], material):
                raise ValueError("Conflicting native push storage key identifier")
            keys[key_id] = material
    if current_id not in keys:
        raise ValueError("Current native push storage key is not configured")
    return current_id, keys


def _encrypt_native_push_token(token: str, device_id: str, provider: str) -> str:
    if not CRYPTO_AVAILABLE:
        raise RuntimeError("Cryptography dependency unavailable")
    key_id, keys = _native_push_storage_keyring()
    nonce = secrets.token_bytes(12)
    aad = f"NESS-VOICE-NATIVE-PUSH-v1:{provider}:{device_id}:{key_id}".encode("ascii")
    ciphertext = AESGCM(keys[key_id]).encrypt(nonce, token.encode("ascii"), aad)
    encoded = base64.urlsafe_b64encode(nonce + ciphertext).decode("ascii").rstrip("=")
    return f"v1.{key_id}.{encoded}"


def _decrypt_native_push_token(value: str, device_id: str, provider: str) -> str:
    """Decrypt a stored native token using its immutable envelope key ID."""
    if not CRYPTO_AVAILABLE:
        raise RuntimeError("Cryptography dependency unavailable")
    try:
        version, key_id, encoded = str(value).split(".", 2)
        if version != "v1" or not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", key_id):
            raise ValueError("Invalid native push token envelope")
        _, keys = _native_push_storage_keyring()
        key = keys.get(key_id)
        if key is None:
            raise ValueError("Native push token decryption key is unavailable")
        raw = _b64u_decode(encoded)
        if len(raw) < 12 + 16:
            raise ValueError("Invalid native push token ciphertext")
        aad = f"NESS-VOICE-NATIVE-PUSH-v1:{provider}:{device_id}:{key_id}".encode("ascii")
        return AESGCM(key).decrypt(raw[:12], raw[12:], aad).decode("ascii")
    except Exception as exc:
        raise ValueError("Native push token could not be decrypted") from exc


def _schema(conn: sqlite3.Connection) -> None:
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS voip_identities (
        wallet_id TEXT PRIMARY KEY,
        public_jwk TEXT NOT NULL,
        fingerprint TEXT NOT NULL,
        created_at TEXT NOT NULL,
        last_seen TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'active'
    );
    CREATE TABLE IF NOT EXISTS voip_wallets (
        wallet_id TEXT PRIMARY KEY REFERENCES voip_identities(wallet_id),
        balance_seconds INTEGER NOT NULL DEFAULT 0 CHECK(balance_seconds >= 0),
        reserved_seconds INTEGER NOT NULL DEFAULT 0 CHECK(reserved_seconds >= 0),
        fractional_millis INTEGER NOT NULL DEFAULT 0 CHECK(fractional_millis >= 0 AND fractional_millis < 1000),
        version INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS voip_payment_intents (
        intent_id TEXT PRIMARY KEY,
        wallet_id TEXT NOT NULL REFERENCES voip_identities(wallet_id),
        package_id TEXT NOT NULL,
        credited_seconds INTEGER NOT NULL,
        amount_nch INTEGER NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending',
        tx_hash TEXT UNIQUE,
        created_at TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        paid_at TEXT
    );
    CREATE TABLE IF NOT EXISTS voip_ledger (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        wallet_id TEXT NOT NULL REFERENCES voip_wallets(wallet_id),
        event_type TEXT NOT NULL,
        seconds INTEGER NOT NULL,
        elapsed_millis INTEGER NOT NULL DEFAULT 0,
        delta_available INTEGER NOT NULL DEFAULT 0,
        delta_reserved INTEGER NOT NULL DEFAULT 0,
        call_id TEXT,
        intent_id TEXT,
        tx_hash TEXT,
        idempotency_key TEXT NOT NULL UNIQUE,
        metadata_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_voip_ledger_wallet ON voip_ledger(wallet_id, id);
    CREATE TRIGGER IF NOT EXISTS voip_ledger_no_update
    BEFORE UPDATE ON voip_ledger BEGIN SELECT RAISE(ABORT, 'voip_ledger is append-only'); END;
    CREATE TRIGGER IF NOT EXISTS voip_ledger_no_delete
    BEFORE DELETE ON voip_ledger BEGIN SELECT RAISE(ABORT, 'voip_ledger is append-only'); END;
    CREATE TABLE IF NOT EXISTS voip_calls (
        call_id TEXT PRIMARY KEY,
        caller_id TEXT NOT NULL REFERENCES voip_identities(wallet_id),
        callee_id TEXT NOT NULL REFERENCES voip_identities(wallet_id),
        state TEXT NOT NULL,
        created_at TEXT NOT NULL,
        ringing_until TEXT NOT NULL,
        accepted_at TEXT,
        connected_at TEXT,
        ended_at TEXT,
        ended_by TEXT,
        end_reason TEXT,
        caller_heartbeat REAL,
        callee_heartbeat REAL,
        caller_media_state TEXT DEFAULT 'new',
        callee_media_state TEXT DEFAULT 'new',
        caller_disconnected_since REAL,
        callee_disconnected_since REAL,
        last_billed_at REAL,
        billable_millis INTEGER NOT NULL DEFAULT 0,
        billed_seconds INTEGER NOT NULL DEFAULT 0,
        reserved_seconds INTEGER NOT NULL DEFAULT 0,
        privacy_mode TEXT NOT NULL DEFAULT 'direct' CHECK(privacy_mode IN ('direct','relay')) ,
        privacy_route_pair_json TEXT NOT NULL DEFAULT '',
        billing_enabled INTEGER,
        billing_credit_seconds_per_minute INTEGER NOT NULL DEFAULT 60 CHECK(billing_credit_seconds_per_minute BETWEEN 0 AND 3600),
        billing_rate_remainder INTEGER NOT NULL DEFAULT 0 CHECK(billing_rate_remainder BETWEEN 0 AND 59),
        caller_seq INTEGER NOT NULL DEFAULT -1,
        callee_seq INTEGER NOT NULL DEFAULT -1,
        request_key TEXT,
        caller_device_id TEXT,
        callee_device_id TEXT,
        caller_tab_id TEXT,
        callee_tab_id TEXT,
        callee_alerted_at REAL,
        version INTEGER NOT NULL DEFAULT 0,
        last_transition_at REAL
    );
    CREATE INDEX IF NOT EXISTS idx_voip_calls_caller_state ON voip_calls(caller_id, state);
    CREATE INDEX IF NOT EXISTS idx_voip_calls_callee_state ON voip_calls(callee_id, state);
    -- One stable Coturn REST username per active call participant. Repeated
    -- /ice requests reuse the same expiry/username and therefore cannot mint
    -- unbounded per-user quota buckets by varying the timestamp.
    CREATE TABLE IF NOT EXISTS voip_turn_credential_leases (
        call_id TEXT NOT NULL REFERENCES voip_calls(call_id) ON DELETE CASCADE,
        wallet_id TEXT NOT NULL REFERENCES voip_identities(wallet_id) ON DELETE CASCADE,
        device_id TEXT NOT NULL,
        tab_id TEXT NOT NULL,
        generation INTEGER NOT NULL DEFAULT 1 CHECK(generation >= 1),
        expires_at INTEGER NOT NULL CHECK(expires_at > 0),
        issued_at REAL NOT NULL,
        updated_at REAL NOT NULL,
        opaque_tag TEXT NOT NULL DEFAULT '',
        route_operator_id TEXT NOT NULL DEFAULT '',
        PRIMARY KEY(call_id, wallet_id)
    );
    CREATE INDEX IF NOT EXISTS idx_voip_turn_lease_expiry ON voip_turn_credential_leases(expires_at);
    CREATE TABLE IF NOT EXISTS voip_signals (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        call_id TEXT NOT NULL REFERENCES voip_calls(call_id) ON DELETE CASCADE,
        sender_id TEXT NOT NULL,
        recipient_id TEXT NOT NULL,
        signal_type TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        created_at REAL NOT NULL,
        expires_at REAL NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_voip_signals_recipient ON voip_signals(recipient_id, id);
    CREATE TABLE IF NOT EXISTS voip_auth_nonces (
        wallet_id TEXT NOT NULL,
        nonce TEXT NOT NULL,
        created_at REAL NOT NULL,
        PRIMARY KEY(wallet_id, nonce)
    );
    CREATE TABLE IF NOT EXISTS voip_presence (
        wallet_id TEXT PRIMARY KEY REFERENCES voip_identities(wallet_id) ON DELETE CASCADE,
        state TEXT NOT NULL CHECK(state IN ('online','away','busy')),
        updated_at REAL NOT NULL,
        expires_at REAL NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_voip_presence_expiry ON voip_presence(expires_at);
    CREATE TABLE IF NOT EXISTS voip_presence_devices (
        wallet_id TEXT NOT NULL REFERENCES voip_identities(wallet_id) ON DELETE CASCADE,
        device_id TEXT NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('online','away','busy')),
        updated_at REAL NOT NULL,
        expires_at REAL NOT NULL,
        PRIMARY KEY(wallet_id, device_id)
    );
    CREATE INDEX IF NOT EXISTS idx_voip_presence_devices_expiry ON voip_presence_devices(expires_at);
    CREATE TABLE IF NOT EXISTS voip_call_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        call_id TEXT NOT NULL REFERENCES voip_calls(call_id) ON DELETE CASCADE,
        actor_id TEXT,
        event_type TEXT NOT NULL,
        from_state TEXT,
        to_state TEXT,
        details_json TEXT NOT NULL DEFAULT '{}',
        created_at REAL NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_voip_call_events_call ON voip_call_events(call_id,id);
    -- A live audio session is separate from the invitation being visible. A caller
    -- may report RINGING only while at least one authenticated callee browser has
    -- a fresh Web Audio heartbeat for the local ringtone engine.
    CREATE TABLE IF NOT EXISTS voip_call_audio_sessions (
        call_id TEXT NOT NULL REFERENCES voip_calls(call_id) ON DELETE CASCADE,
        device_id TEXT NOT NULL,
        tab_id TEXT NOT NULL,
        started_at REAL NOT NULL,
        last_seen_at REAL NOT NULL,
        stopped_at REAL,
        PRIMARY KEY(call_id, device_id, tab_id)
    );
    CREATE INDEX IF NOT EXISTS idx_voip_call_audio_live
        ON voip_call_audio_sessions(call_id, stopped_at, last_seen_at);
    -- A visible, authenticated Voice page temporarily owns presentation of a
    -- ringing invitation. This is separate from the Web Audio lease: foreground
    -- UI can be active even when audio is unavailable or not user-enabled.
    -- The short lease expires automatically if the page is frozen or killed.
    CREATE TABLE IF NOT EXISTS voip_call_foreground_sessions (
        call_id TEXT NOT NULL REFERENCES voip_calls(call_id) ON DELETE CASCADE,
        device_id TEXT NOT NULL,
        tab_id TEXT NOT NULL,
        started_at REAL NOT NULL,
        last_seen_at REAL NOT NULL,
        stopped_at REAL,
        PRIMARY KEY(call_id, device_id, tab_id)
    );
    CREATE INDEX IF NOT EXISTS idx_voip_call_foreground_live
        ON voip_call_foreground_sessions(call_id, stopped_at, last_seen_at);
    -- Hiding a history item is identity-scoped. The immutable call audit trail
    -- remains available to the other participant and to operational retention.
    CREATE TABLE IF NOT EXISTS voip_call_history_hidden (
        wallet_id TEXT NOT NULL REFERENCES voip_identities(wallet_id) ON DELETE CASCADE,
        call_id TEXT NOT NULL REFERENCES voip_calls(call_id) ON DELETE CASCADE,
        hidden_at TEXT NOT NULL,
        PRIMARY KEY(wallet_id, call_id)
    );
    CREATE INDEX IF NOT EXISTS idx_voip_history_hidden_wallet ON voip_call_history_hidden(wallet_id, hidden_at);
    CREATE TRIGGER IF NOT EXISTS voip_call_events_no_update
    BEFORE UPDATE ON voip_call_events BEGIN SELECT RAISE(ABORT, 'voip_call_events is append-only'); END;
    CREATE TABLE IF NOT EXISTS voip_push_subscriptions (
        subscription_id TEXT PRIMARY KEY,
        wallet_id TEXT NOT NULL REFERENCES voip_identities(wallet_id) ON DELETE CASCADE,
        endpoint TEXT NOT NULL UNIQUE,
        p256dh TEXT NOT NULL,
        auth_secret TEXT NOT NULL,
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL,
        last_success_at REAL,
        revoked_at REAL
    );
    CREATE INDEX IF NOT EXISTS idx_voip_push_owner ON voip_push_subscriptions(wallet_id, revoked_at);
    CREATE TABLE IF NOT EXISTS voip_push_outbox (
        event_id TEXT PRIMARY KEY,
        call_id TEXT NOT NULL REFERENCES voip_calls(call_id) ON DELETE CASCADE,
        recipient_id TEXT NOT NULL REFERENCES voip_identities(wallet_id) ON DELETE CASCADE,
        payload_json TEXT NOT NULL,
        expires_at REAL NOT NULL,
        state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','sending','sent','expired','dead')),
        attempts INTEGER NOT NULL DEFAULT 0,
        next_attempt_at REAL NOT NULL,
        created_at REAL NOT NULL,
        last_error TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_voip_push_outbox_due ON voip_push_outbox(state,next_attempt_at,expires_at);
    CREATE TABLE IF NOT EXISTS voip_push_attempts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        event_id TEXT NOT NULL REFERENCES voip_push_outbox(event_id) ON DELETE CASCADE,
        subscription_id TEXT NOT NULL,
        attempted_at REAL NOT NULL,
        outcome TEXT NOT NULL,
        http_status INTEGER
    );
    -- Browser receipts distinguish provider acceptance from actual Service Worker
    -- execution and notification posting. They are diagnostics only: never call
    -- authority, delivery proof, or an audible/human-hearing acknowledgement.
    CREATE TABLE IF NOT EXISTS voip_push_client_receipts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        event_id TEXT NOT NULL REFERENCES voip_push_outbox(event_id) ON DELETE CASCADE,
        alert_seq INTEGER NOT NULL CHECK(alert_seq BETWEEN 0 AND 14),
        source TEXT NOT NULL CHECK(source IN ('push','page_handoff')),
        stage TEXT NOT NULL CHECK(stage IN ('push_received','notification_posted','notification_failed','duplicate_suppressed','foreground_suppressed','handoff_received','handoff_notification_posted','handoff_notification_failed')),
        created_at REAL NOT NULL,
        UNIQUE(event_id,alert_seq,source,stage)
    );
    CREATE INDEX IF NOT EXISTS idx_voip_push_receipts_event ON voip_push_client_receipts(event_id,created_at);
    -- Explicit user-triggered background-push diagnostics are separate from
    -- real calls and from the general NESS Suite product-notification outbox.
    CREATE TABLE IF NOT EXISTS voip_push_test_events (
        event_id TEXT PRIMARY KEY,
        wallet_id TEXT NOT NULL REFERENCES voip_identities(wallet_id) ON DELETE CASCADE,
        subscription_id TEXT NOT NULL,
        provider_state TEXT NOT NULL CHECK(provider_state IN ('sending','accepted','rejected')),
        provider_http_status INTEGER,
        failure_code TEXT,
        client_receipt TEXT CHECK(client_receipt IN ('posted','failed') OR client_receipt IS NULL),
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL,
        expires_at REAL NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_voip_push_test_events_owner ON voip_push_test_events(wallet_id,created_at);
    CREATE INDEX IF NOT EXISTS idx_voip_push_test_events_subscription ON voip_push_test_events(wallet_id,subscription_id,created_at DESC);
    CREATE INDEX IF NOT EXISTS idx_voip_push_test_events_expiry ON voip_push_test_events(expires_at);
    CREATE TABLE IF NOT EXISTS voip_native_devices (
        device_id TEXT PRIMARY KEY,
        wallet_id TEXT NOT NULL REFERENCES voip_identities(wallet_id) ON DELETE CASCADE,
        platform TEXT NOT NULL CHECK(platform IN ('android','ios')),
        app_id TEXT NOT NULL,
        app_version TEXT NOT NULL,
        public_jwk TEXT NOT NULL,
        key_fingerprint TEXT NOT NULL,
        key_storage_claim TEXT NOT NULL,
        state TEXT NOT NULL DEFAULT 'active' CHECK(state IN ('active','revoked')),
        push_provider TEXT,
        push_token_ciphertext TEXT,
        push_token_hash TEXT,
        push_token_updated_at REAL,
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL,
        last_seen_at REAL NOT NULL,
        revoked_at REAL
    );
    CREATE INDEX IF NOT EXISTS idx_voip_native_devices_wallet ON voip_native_devices(wallet_id,state,updated_at);
    CREATE UNIQUE INDEX IF NOT EXISTS idx_voip_native_push_token_unique
        ON voip_native_devices(push_provider,push_token_hash)
        WHERE push_provider IS NOT NULL AND push_token_hash IS NOT NULL AND state='active';
    CREATE TABLE IF NOT EXISTS voip_native_pairing_challenges (
        challenge_id TEXT PRIMARY KEY,
        wallet_id TEXT NOT NULL REFERENCES voip_identities(wallet_id) ON DELETE CASCADE,
        device_id TEXT NOT NULL,
        platform TEXT NOT NULL CHECK(platform IN ('android','ios')),
        app_id TEXT NOT NULL,
        app_version TEXT NOT NULL,
        public_jwk TEXT NOT NULL,
        key_storage_claim TEXT NOT NULL,
        challenge_hash TEXT NOT NULL,
        created_at REAL NOT NULL,
        expires_at REAL NOT NULL,
        consumed_at REAL
    );
    CREATE INDEX IF NOT EXISTS idx_voip_native_pair_challenge_expiry ON voip_native_pairing_challenges(expires_at,consumed_at);
    CREATE TABLE IF NOT EXISTS voip_native_proof_challenges (
        challenge_id TEXT PRIMARY KEY,
        wallet_id TEXT NOT NULL REFERENCES voip_identities(wallet_id) ON DELETE CASCADE,
        device_id TEXT NOT NULL REFERENCES voip_native_devices(device_id) ON DELETE CASCADE,
        purpose TEXT NOT NULL CHECK(purpose IN ('push_token','receipt')),
        provider TEXT,
        token_hash TEXT,
        receipt_type TEXT,
        object_id TEXT,
        challenge_hash TEXT NOT NULL,
        created_at REAL NOT NULL,
        expires_at REAL NOT NULL,
        consumed_at REAL
    );
    CREATE INDEX IF NOT EXISTS idx_voip_native_proof_expiry ON voip_native_proof_challenges(expires_at,consumed_at);
    CREATE TABLE IF NOT EXISTS voip_native_request_nonces (
        device_id TEXT NOT NULL REFERENCES voip_native_devices(device_id) ON DELETE CASCADE,
        nonce_hash TEXT NOT NULL,
        created_at REAL NOT NULL,
        PRIMARY KEY(device_id,nonce_hash)
    );
    CREATE INDEX IF NOT EXISTS idx_voip_native_request_nonces_created ON voip_native_request_nonces(created_at);
    CREATE TABLE IF NOT EXISTS voip_native_receipts (
        receipt_id TEXT PRIMARY KEY,
        challenge_id TEXT NOT NULL UNIQUE,
        wallet_id TEXT NOT NULL REFERENCES voip_identities(wallet_id) ON DELETE CASCADE,
        device_id TEXT NOT NULL REFERENCES voip_native_devices(device_id) ON DELETE CASCADE,
        receipt_type TEXT NOT NULL,
        object_id TEXT NOT NULL,
        device_timestamp INTEGER NOT NULL,
        received_at REAL NOT NULL,
        signature_hash TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_voip_native_receipts_wallet ON voip_native_receipts(wallet_id,received_at);
    CREATE TRIGGER IF NOT EXISTS voip_native_receipts_no_update
    BEFORE UPDATE ON voip_native_receipts BEGIN SELECT RAISE(ABORT, 'voip_native_receipts is append-only'); END;
    CREATE TRIGGER IF NOT EXISTS voip_native_receipts_no_delete
    BEFORE DELETE ON voip_native_receipts BEGIN SELECT RAISE(ABORT, 'voip_native_receipts is append-only'); END;
    CREATE TABLE IF NOT EXISTS voip_blocks (
        owner_id TEXT NOT NULL,
        blocked_id TEXT NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY(owner_id, blocked_id)
    );
    """)
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS voip_native_push_delivery (
        event_id TEXT NOT NULL REFERENCES voip_push_outbox(event_id) ON DELETE CASCADE,
        device_id TEXT NOT NULL REFERENCES voip_native_devices(device_id) ON DELETE CASCADE,
        state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','sending','accepted','invalid','dead','expired')),
        attempts INTEGER NOT NULL DEFAULT 0,
        next_attempt_at REAL NOT NULL,
        updated_at REAL NOT NULL,
        last_status INTEGER,
        last_error TEXT,
        PRIMARY KEY(event_id,device_id)
    );
    CREATE INDEX IF NOT EXISTS idx_voip_native_push_delivery_due
        ON voip_native_push_delivery(state,next_attempt_at,updated_at);
    """)
    # Durable, bounded browser-notification reminders. These columns are additive
    # so existing Termux/VPS SQLite databases upgrade in place without data loss.
    push_cols = {r[1] for r in conn.execute("PRAGMA table_info(voip_push_outbox)").fetchall()}
    for col, definition in (
        ("reminder_count", "INTEGER NOT NULL DEFAULT 0"),
        ("reminder_next_at", "REAL"),
    ):
        if col not in push_cols:
            conn.execute(f"ALTER TABLE voip_push_outbox ADD COLUMN {col} {definition}")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_voip_push_reminders_due "
        "ON voip_push_outbox(state,reminder_next_at,expires_at)"
    )
    # Forward-compatible schema migration for databases created by early builds.
    call_cols = {r[1] for r in conn.execute("PRAGMA table_info(voip_calls)").fetchall()}
    for col, definition in (
        ("caller_disconnected_since", "REAL"),
        ("callee_disconnected_since", "REAL"),
        ("request_key", "TEXT"),
        ("caller_device_id", "TEXT"),
        ("callee_device_id", "TEXT"),
        ("caller_tab_id", "TEXT"),
        ("callee_tab_id", "TEXT"),
        ("privacy_mode", "TEXT NOT NULL DEFAULT 'direct'"),
        ("privacy_route_pair_json", "TEXT NOT NULL DEFAULT ''"),
        ("billing_enabled", "INTEGER"),
        ("billing_credit_seconds_per_minute", "INTEGER NOT NULL DEFAULT 60"),
        ("billing_rate_remainder", "INTEGER NOT NULL DEFAULT 0"),
        ("caller_media_engine", "TEXT"),
        ("callee_media_engine", "TEXT"),
        ("caller_media_engine_claimed_at", "REAL"),
        ("callee_media_engine_claimed_at", "REAL"),
        ("callee_alerted_at", "REAL"),
        ("version", "INTEGER NOT NULL DEFAULT 0"),
        ("last_transition_at", "REAL"),
    ):
        if col not in call_cols:
            conn.execute(f"ALTER TABLE voip_calls ADD COLUMN {col} {definition}")
    turn_lease_cols = {r[1] for r in conn.execute("PRAGMA table_info(voip_turn_credential_leases)").fetchall()}
    if "opaque_tag" not in turn_lease_cols:
        conn.execute("ALTER TABLE voip_turn_credential_leases ADD COLUMN opaque_tag TEXT NOT NULL DEFAULT ''")
    if "route_operator_id" not in turn_lease_cols:
        conn.execute("ALTER TABLE voip_turn_credential_leases ADD COLUMN route_operator_id TEXT NOT NULL DEFAULT ''")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_voip_call_request_key ON voip_calls(caller_id,request_key) WHERE request_key IS NOT NULL")
    # Database-level safety net: an identity can participate in only one live call,
    # regardless of whether it is the caller or callee. BEGIN IMMEDIATE serializes
    # normal route writes; these triggers protect against future code paths too.
    conn.executescript("""
    CREATE TRIGGER IF NOT EXISTS voip_one_active_call_insert
    BEFORE INSERT ON voip_calls WHEN NEW.state IN ('ringing','accepted','connected')
    BEGIN
      SELECT CASE WHEN EXISTS (
        SELECT 1 FROM voip_calls c WHERE c.state IN ('ringing','accepted','connected')
        AND (c.caller_id IN (NEW.caller_id,NEW.callee_id) OR c.callee_id IN (NEW.caller_id,NEW.callee_id))
      ) THEN RAISE(ABORT, 'identity already has an active call') END;
    END;
    CREATE TRIGGER IF NOT EXISTS voip_one_active_call_update
    BEFORE UPDATE OF caller_id,callee_id,state ON voip_calls WHEN NEW.state IN ('ringing','accepted','connected')
    BEGIN
      SELECT CASE WHEN EXISTS (
        SELECT 1 FROM voip_calls c WHERE c.call_id<>NEW.call_id AND c.state IN ('ringing','accepted','connected')
        AND (c.caller_id IN (NEW.caller_id,NEW.callee_id) OR c.callee_id IN (NEW.caller_id,NEW.callee_id))
      ) THEN RAISE(ABORT, 'identity already has an active call') END;
    END;
    CREATE TRIGGER IF NOT EXISTS voip_call_privacy_route_snapshot_guard
    BEFORE UPDATE OF privacy_route_pair_json ON voip_calls
    WHEN OLD.privacy_route_pair_json <> NEW.privacy_route_pair_json
    BEGIN SELECT RAISE(ABORT, 'call privacy route snapshot is immutable'); END;
    CREATE TRIGGER IF NOT EXISTS voip_call_relay_billing_guard_insert
    BEFORE INSERT ON voip_calls WHEN NEW.privacy_mode='relay'
      AND (COALESCE(NEW.billing_enabled,0)<>1 OR NEW.billing_credit_seconds_per_minute NOT BETWEEN 1 AND 3600)
    BEGIN SELECT RAISE(ABORT, 'relay calls must have a positive caller-funded billing snapshot'); END;
    CREATE TRIGGER IF NOT EXISTS voip_call_relay_billing_guard_update
    BEFORE UPDATE OF privacy_mode,billing_enabled,billing_credit_seconds_per_minute ON voip_calls
    WHEN NEW.privacy_mode IS NOT OLD.privacy_mode
      OR NEW.billing_enabled IS NOT OLD.billing_enabled
      OR NEW.billing_credit_seconds_per_minute IS NOT OLD.billing_credit_seconds_per_minute
    BEGIN SELECT RAISE(ABORT, 'call privacy and billing terms are immutable'); END;
    CREATE TRIGGER IF NOT EXISTS voip_turn_lease_insert_guard
    BEFORE INSERT ON voip_turn_credential_leases
    BEGIN
      SELECT CASE WHEN NOT EXISTS (
        SELECT 1 FROM voip_calls c WHERE c.call_id=NEW.call_id
          AND c.privacy_mode='relay' AND c.state IN ('accepted','connected')
          AND ((c.caller_id=NEW.wallet_id AND c.caller_device_id=NEW.device_id AND c.caller_tab_id=NEW.tab_id)
            OR (c.callee_id=NEW.wallet_id AND c.callee_device_id=NEW.device_id AND c.callee_tab_id=NEW.tab_id))
      ) THEN RAISE(ABORT, 'TURN lease requires the accepted call member device binding') END;
    END;
    CREATE TRIGGER IF NOT EXISTS voip_turn_lease_update_guard
    BEFORE UPDATE ON voip_turn_credential_leases
    BEGIN
      SELECT CASE WHEN NEW.call_id IS NOT OLD.call_id OR NEW.wallet_id IS NOT OLD.wallet_id
        OR NEW.device_id IS NOT OLD.device_id OR NEW.tab_id IS NOT OLD.tab_id
        OR NEW.generation <> OLD.generation + 1 OR NEW.expires_at <= OLD.expires_at
        OR NEW.opaque_tag = OLD.opaque_tag
        OR NEW.route_operator_id <> OLD.route_operator_id
        OR NEW.issued_at < OLD.issued_at OR NEW.updated_at < OLD.updated_at
      THEN RAISE(ABORT, 'TURN lease renewal must advance one immutable member lease') END;
      SELECT CASE WHEN NOT EXISTS (
        SELECT 1 FROM voip_calls c WHERE c.call_id=NEW.call_id
          AND c.privacy_mode='relay' AND c.state IN ('accepted','connected')
          AND ((c.caller_id=NEW.wallet_id AND c.caller_device_id=NEW.device_id AND c.caller_tab_id=NEW.tab_id)
            OR (c.callee_id=NEW.wallet_id AND c.callee_device_id=NEW.device_id AND c.callee_tab_id=NEW.tab_id))
      ) THEN RAISE(ABORT, 'TURN lease renewal requires the accepted call member device binding') END;
    END;
    """)
    wallet_cols = {r[1] for r in conn.execute("PRAGMA table_info(voip_wallets)").fetchall()}
    if "fractional_millis" not in wallet_cols:
        conn.execute("ALTER TABLE voip_wallets ADD COLUMN fractional_millis INTEGER NOT NULL DEFAULT 0")
    ledger_cols = {r[1] for r in conn.execute("PRAGMA table_info(voip_ledger)").fetchall()}
    if "elapsed_millis" not in ledger_cols:
        conn.execute("ALTER TABLE voip_ledger ADD COLUMN elapsed_millis INTEGER NOT NULL DEFAULT 0")
    # M5.3.1.28 widens the bounded Web Push alert sequence from 0..4 to
    # 0..14 (initial alert + up to fourteen 3-second reminders). SQLite cannot
    # alter a CHECK constraint in place, so rebuild only this diagnostics table.
    # The operation is savepoint-safe when _schema() is called inside an outer
    # transaction and preserves every existing receipt and its uniqueness key.
    receipt_schema_row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='voip_push_client_receipts'"
    ).fetchone()
    receipt_schema = " ".join(str(receipt_schema_row[0] or "").lower().split()) if receipt_schema_row else ""
    receipt_needs_migration = (
        bool(re.search(r"check\s*\(\s*alert_seq\s+between\s+0\s+and\s+4\s*\)", receipt_schema))
        or "foreground_suppressed" not in receipt_schema
    )
    if receipt_needs_migration:
        conn.execute("SAVEPOINT migrate_voip_push_receipt_sequence")
        try:
            conn.execute("DROP INDEX IF EXISTS idx_voip_push_receipts_event")
            conn.execute("""CREATE TABLE voip_push_client_receipts_v2 (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id TEXT NOT NULL REFERENCES voip_push_outbox(event_id) ON DELETE CASCADE,
                alert_seq INTEGER NOT NULL CHECK(alert_seq BETWEEN 0 AND 14),
                source TEXT NOT NULL CHECK(source IN ('push','page_handoff')),
                stage TEXT NOT NULL CHECK(stage IN ('push_received','notification_posted','notification_failed','duplicate_suppressed','foreground_suppressed','handoff_received','handoff_notification_posted','handoff_notification_failed')),
                created_at REAL NOT NULL,
                UNIQUE(event_id,alert_seq,source,stage)
            )""")
            conn.execute(
                "INSERT OR IGNORE INTO voip_push_client_receipts_v2 "
                "(id,event_id,alert_seq,source,stage,created_at) "
                "SELECT id,event_id,alert_seq,source,stage,created_at FROM voip_push_client_receipts"
            )
            conn.execute("DROP TABLE voip_push_client_receipts")
            conn.execute("ALTER TABLE voip_push_client_receipts_v2 RENAME TO voip_push_client_receipts")
            conn.execute(
                "CREATE INDEX idx_voip_push_receipts_event "
                "ON voip_push_client_receipts(event_id,created_at)"
            )
            conn.execute("RELEASE SAVEPOINT migrate_voip_push_receipt_sequence")
        except Exception:
            conn.execute("ROLLBACK TO SAVEPOINT migrate_voip_push_receipt_sequence")
            conn.execute("RELEASE SAVEPOINT migrate_voip_push_receipt_sequence")
            raise
    # Conference governance uses the same identity and SQLite database as 1:1 Voice.
    # The schema is additive and idempotent on both Termux and VPS.
    _init_voip_conference_schema(conn)
    _init_voip_ipmask_schema(conn)
    conn.commit()


def init_voip_schema(db_path: str | None = None) -> None:
    path = db_path or DB_PATH
    private_file = str(path) not in (":memory:", "") and not str(path).startswith("file:")
    if private_file:
        parent = os.path.dirname(os.path.abspath(os.path.expanduser(str(path))))
        if parent:
            os.makedirs(parent, mode=0o700, exist_ok=True)
    previous_umask = os.umask(0o077) if private_file else None
    try:
        conn = sqlite3.connect(path, timeout=10)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA busy_timeout=5000")
            _schema(conn)
        finally:
            conn.close()
    finally:
        if previous_umask is not None:
            os.umask(previous_umask)
    if private_file:
        try:
            os.chmod(os.path.expanduser(str(path)), 0o600)
        except OSError as exc:
            raise RuntimeError("Could not enforce private SQLite database permissions") from exc


def _db():
    return _deps["get_db"]()


def _jsonify(data, status=200):
    return _deps["jsonify"](data), status


def _body() -> dict:
    request = _deps["request"]
    data = request.get_json(silent=True) if getattr(request, "is_json", False) else None
    return data if isinstance(data, dict) else {}


def _auth(db, data: dict) -> str | None:
    """Verify a short-lived, one-use ECDSA request signature; fail closed."""
    if not CRYPTO_AVAILABLE:
        return None
    wallet_id = str(data.get("wallet_id") or "")
    signature = str(data.get("signature") or "")
    nonce = str(data.get("nonce") or "")
    try:
        ts = int(data.get("timestamp"))
    except (TypeError, ValueError):
        return None
    now = time.time()
    if not _WALLET_RE.fullmatch(wallet_id) or abs(now - ts) > 120:
        return None
    request = _deps.get("request")
    if request is not None:
        req_path = getattr(request, "path", None)
        req_method = getattr(request, "method", None)
        if req_path and data.get("path") != req_path:
            return None
        if req_method and str(data.get("method") or "").upper() != str(req_method).upper():
            return None
    if not (16 <= len(nonce) <= 80) or not _B64URL_RE.fullmatch(nonce):
        return None
    identity = db.execute(
        "SELECT public_jwk, status FROM voip_identities WHERE wallet_id = ?", (wallet_id,)
    ).fetchone()
    if not identity or identity["status"] != "active":
        return None
    signed = {k: v for k, v in data.items() if k != "signature"}
    try:
        public_jwk = json.loads(identity["public_jwk"])
    except Exception:
        return None
    if not _verify_signature(public_jwk, signed, signature):
        return None
    try:
        db.execute(
            "INSERT INTO voip_auth_nonces(wallet_id, nonce, created_at) VALUES (?, ?, ?)",
            (wallet_id, nonce, now),
        )
        db.execute("DELETE FROM voip_auth_nonces WHERE created_at < ?", (now - 300,))
        db.execute("UPDATE voip_identities SET last_seen = ? WHERE wallet_id = ?", (_iso(), wallet_id))
        db.commit()
    except sqlite3.IntegrityError:
        return None
    return wallet_id


def _signed_input(data: dict) -> dict:
    return {k: v for k, v in data.items() if k != "signature"}


def _is_member(call, wallet_id: str) -> bool:
    return wallet_id in (call["caller_id"], call["callee_id"])


def _valid_device_id(value: Any) -> bool:
    return isinstance(value, str) and 20 <= len(value) <= 80 and bool(_B64URL_RE.fullmatch(value))


def _device_for_request(data: dict) -> str | None:
    value = data.get("device_id")
    return value if _valid_device_id(value) else None


def _tab_for_request(data: dict) -> str | None:
    value = data.get("tab_id")
    return value if _valid_device_id(value) else None


def _record_call_event(db, call_id: str, event_type: str, from_state: str | None,
                       to_state: str | None, actor_id: str | None = None, details: dict | None = None) -> None:
    db.execute(
        "INSERT INTO voip_call_events(call_id,actor_id,event_type,from_state,to_state,details_json,created_at) "
        "VALUES (?,?,?,?,?,?,?)",
        (call_id, actor_id, event_type, from_state, to_state, _json(details or {}), time.time()),
    )
    db.execute("UPDATE voip_calls SET version=version+1,last_transition_at=? WHERE call_id=?",
               (time.time(), call_id))


def _require_call_device(call, wallet_id: str, device_id: str | None, tab_id: str | None = None) -> bool:
    """Bind media signaling/heartbeats to the exact device tab that owns the call."""
    column = "caller" if wallet_id == call["caller_id"] else "callee"
    registered_device = call[f"{column}_device_id"]
    registered_tab = call[f"{column}_tab_id"]
    # Legacy sessions without device binding remain operable during migration.
    if registered_device is None:
        return True
    if not device_id or not hmac.compare_digest(str(registered_device), device_id):
        return False
    if registered_tab is not None:
        return bool(tab_id and hmac.compare_digest(str(registered_tab), tab_id))
    return True


def _has_live_call_foreground_session(db, call_id: str, now: float | None = None) -> bool:
    """Return whether a callee Voice page has a fresh foreground-presentation lease."""
    current = time.time() if now is None else float(now)
    return bool(db.execute(
        "SELECT 1 FROM voip_call_foreground_sessions "
        "WHERE call_id=? AND stopped_at IS NULL AND last_seen_at>=? LIMIT 1",
        (str(call_id), current - _CALL_FOREGROUND_LEASE_SEC),
    ).fetchone())


def _bind_callee_alert_device(db, call, call_id: str, device_id: str, tab_id: str, now: float) -> bool:
    """Bind one live foreground ringtone lease to one authenticated device/tab.

    A second tab cannot claim a live lease. A stale lease may be taken over after
    its server-visible heartbeat expires; this prevents abandoned tabs from
    permanently monopolizing a ringing invitation.
    """
    registered_device = call["callee_device_id"]
    registered_tab = call["callee_tab_id"]
    if registered_device and registered_tab and             hmac.compare_digest(str(registered_device), device_id) and             hmac.compare_digest(str(registered_tab), tab_id):
        return True

    if registered_device:
        live = db.execute(
            "SELECT 1 FROM voip_call_audio_sessions WHERE call_id=? AND device_id=? AND tab_id=? "
            "AND stopped_at IS NULL AND last_seen_at>=? LIMIT 1",
            (call_id, registered_device, registered_tab or "", now - 7.0),
        ).fetchone()
        if live:
            return False
        # Only take over the exact stale binding we just inspected (CAS).
        if registered_tab is None:
            changed = db.execute(
                "UPDATE voip_calls SET callee_device_id=?,callee_tab_id=? WHERE call_id=? "
                "AND state='ringing' AND callee_device_id=? AND callee_tab_id IS NULL",
                (device_id, tab_id, call_id, registered_device),
            ).rowcount
        else:
            changed = db.execute(
                "UPDATE voip_calls SET callee_device_id=?,callee_tab_id=? WHERE call_id=? "
                "AND state='ringing' AND callee_device_id=? AND callee_tab_id=?",
                (device_id, tab_id, call_id, registered_device, registered_tab),
            ).rowcount
        return changed == 1

    changed = db.execute(
        "UPDATE voip_calls SET callee_device_id=?,callee_tab_id=? "
        "WHERE call_id=? AND state='ringing' AND callee_device_id IS NULL",
        (device_id, tab_id, call_id),
    ).rowcount
    return changed == 1


def _release_reserve(db, call, reason: str) -> None:
    current = db.execute("SELECT reserved_seconds FROM voip_calls WHERE call_id = ?", (call["call_id"],)).fetchone()
    reserved = int(current["reserved_seconds"] if current else 0)
    if reserved <= 0:
        return
    wallet_changed = db.execute(
        "UPDATE voip_wallets SET balance_seconds = balance_seconds + ?, "
        "reserved_seconds = reserved_seconds - ?, version = version + 1, updated_at = ? "
        "WHERE wallet_id = ? AND reserved_seconds >= ?",
        (reserved, reserved, _iso(), call["caller_id"], reserved),
    ).rowcount
    if wallet_changed != 1:
        raise sqlite3.IntegrityError("wallet reservation does not match call reserve")
    db.execute(
        "INSERT INTO voip_ledger "
        "(wallet_id,event_type,seconds,delta_available,delta_reserved,call_id,idempotency_key,metadata_json,created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (call["caller_id"], "RELEASE", reserved, reserved, -reserved, call["call_id"],
         f"release:{call['call_id']}", _json({"reason": reason}), _iso()),
    )
    call_changed = db.execute(
        "UPDATE voip_calls SET reserved_seconds = 0 WHERE call_id = ? AND reserved_seconds = ?",
        (call["call_id"], reserved),
    ).rowcount
    if call_changed != 1:
        raise sqlite3.IntegrityError("call reserve changed during settlement")


def _enqueue_native_call_control(db, call, reason: str) -> None:
    """Queue a bounded native stop signal; it never changes call authorization."""
    now = time.time()
    event_id = secrets.token_urlsafe(24)
    recipient_id = str(call["callee_id"])
    safe_reason = str(reason or "ended")[:80]
    payload = {
        "type": "call_stopped",
        "event_id": event_id,
        "call_id": str(call["call_id"]),
        "expires_at": int(now + 30),
        "reason": safe_reason,
    }
    db.execute(
        "INSERT INTO voip_push_outbox(event_id,call_id,recipient_id,payload_json,expires_at,state,attempts,next_attempt_at,created_at) "
        "VALUES(?,?,?,?,?,'pending',0,?,?)",
        (event_id, str(call["call_id"]), recipient_id, _json(payload), now + 30, now, now),
    )


def _end_call(db, call, state: str, reason: str, ended_by: str | None = None) -> None:
    """Atomically close a live call, release unused reserves, and record one transition."""
    current = db.execute("SELECT * FROM voip_calls WHERE call_id=?", (call["call_id"],)).fetchone()
    if not current or current["state"] not in _ACTIVE_STATES:
        return
    previous_state = current["state"]
    _release_reserve(db, current, reason)
    changed = db.execute(
        "UPDATE voip_calls SET state=?,ended_at=?,ended_by=?,end_reason=?,last_billed_at=NULL "
        "WHERE call_id=? AND state IN ('ringing','accepted','connected')",
        (state, _iso(), ended_by, reason[:80], current["call_id"]),
    ).rowcount
    if not changed:
        return
    _record_call_event(db, current["call_id"], "call_ended", previous_state, state, ended_by,
                       {"reason": reason[:80]})
    db.execute("UPDATE voip_call_audio_sessions SET stopped_at=? WHERE call_id=? AND stopped_at IS NULL",
               (time.time(), current["call_id"]))
    db.execute("UPDATE voip_push_outbox SET state='expired',reminder_next_at=NULL "
               "WHERE call_id=? AND state IN ('pending','sending','sent')",
               (current["call_id"],))
    _enqueue_native_call_control(db, current, reason)
    now = time.time()
    for recipient in (current["caller_id"], current["callee_id"]):
        db.execute(
            "INSERT INTO voip_signals(call_id,sender_id,recipient_id,signal_type,payload_json,created_at,expires_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (current["call_id"], "system", recipient,
             "ended", _json({"state": state, "reason": reason}), now, now + 120),
        )


def _reserve_up_to(db, call, amount: int) -> int:
    """Move available seconds into an active call's short rolling reservation."""
    amount = max(0, int(amount))
    if amount == 0:
        return 0
    wallet = db.execute("SELECT balance_seconds FROM voip_wallets WHERE wallet_id = ?", (call["caller_id"],)).fetchone()
    available = int(wallet["balance_seconds"] if wallet else 0)
    reserve = min(amount, available)
    if reserve <= 0:
        return 0
    changed = db.execute(
        "UPDATE voip_wallets SET balance_seconds = balance_seconds - ?, reserved_seconds = reserved_seconds + ?, "
        "version = version + 1, updated_at = ? WHERE wallet_id = ? AND balance_seconds >= ?",
        (reserve, reserve, _iso(), call["caller_id"], reserve),
    ).rowcount
    if changed != 1:
        return 0
    call_changed = db.execute(
        "UPDATE voip_calls SET reserved_seconds = reserved_seconds + ? WHERE call_id = ?",
        (reserve, call["call_id"]),
    ).rowcount
    if call_changed != 1:
        raise sqlite3.IntegrityError("active call disappeared during reservation")
    db.execute(
        "INSERT INTO voip_ledger(wallet_id,event_type,seconds,delta_available,delta_reserved,call_id,idempotency_key,created_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (call["caller_id"], "RESERVATION", reserve, -reserve, reserve, call["call_id"],
         f"reserve:{call['call_id']}:{int(time.time() * 1000)}:{secrets.token_hex(4)}", _iso()),
    )
    return reserve


def _charge_seconds(db, call, seconds: int) -> int:
    """Consume reserved seconds; replenish from available balance as needed."""
    remaining = max(0, int(seconds))
    if remaining <= 0:
        return 0
    current = db.execute("SELECT reserved_seconds FROM voip_calls WHERE call_id = ?", (call["call_id"],)).fetchone()
    reserved = int(current["reserved_seconds"] if current else 0)
    if reserved < remaining:
        _reserve_up_to(db, call, min(_RESERVE_TARGET_SECONDS, remaining - reserved))
        current = db.execute("SELECT reserved_seconds FROM voip_calls WHERE call_id = ?", (call["call_id"],)).fetchone()
        reserved = int(current["reserved_seconds"] if current else 0)
    charged = min(remaining, reserved)
    if charged:
        call_changed = db.execute(
            "UPDATE voip_calls SET reserved_seconds = reserved_seconds - ?, billed_seconds = billed_seconds + ? "
            "WHERE call_id = ? AND reserved_seconds >= ?",
            (charged, charged, call["call_id"], charged),
        ).rowcount
        if call_changed != 1:
            raise sqlite3.IntegrityError("call reserve underflow during consumption")
        wallet_changed = db.execute(
            "UPDATE voip_wallets SET reserved_seconds = reserved_seconds - ?, version = version + 1, updated_at = ? "
            "WHERE wallet_id = ? AND reserved_seconds >= ?",
            (charged, _iso(), call["caller_id"], charged),
        ).rowcount
        if wallet_changed != 1:
            raise sqlite3.IntegrityError("wallet reserve underflow during consumption")
        db.execute(
            "INSERT INTO voip_ledger(wallet_id,event_type,seconds,delta_reserved,call_id,idempotency_key,created_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (call["caller_id"], "CONSUMPTION", charged, -charged, call["call_id"],
             f"consume:{call['call_id']}:{int(time.time() * 1000)}:{secrets.token_hex(4)}", _iso()),
        )
    return charged


def _tick_billing(db, call, now: float) -> None:
    """Accrue funded connected wall time into wallet-credit seconds.

    billing_credit_seconds_per_minute is snapshotted on each call. Rate 60
    preserves the historical one-credit-second-per-real-second behavior.
    Higher/lower positive rates apply proportionally without floating-point
    drift; wallet fractional_millis remains expressed in credit milliseconds.
    """
    if not _call_billing_enabled(call):
        # True free mode is a no-ledger mode. Keep the marker current so an
        # operator toggle cannot bill an interval that began in free mode.
        db.execute("UPDATE voip_calls SET last_billed_at=? WHERE call_id=?", (now, call["call_id"]))
        return
    fresh_caller = bool(call["caller_heartbeat"] and now - call["caller_heartbeat"] <= _HEARTBEAT_FRESH_SEC)
    fresh_callee = bool(call["callee_heartbeat"] and now - call["callee_heartbeat"] <= _HEARTBEAT_FRESH_SEC)
    connected = (call["caller_media_state"] == "connected" and call["callee_media_state"] == "connected")
    if not (fresh_caller and fresh_callee and connected):
        db.execute("UPDATE voip_calls SET last_billed_at = NULL WHERE call_id = ?", (call["call_id"],))
        return
    last = call["last_billed_at"]
    if not last:
        db.execute("UPDATE voip_calls SET last_billed_at = ? WHERE call_id = ?", (now, call["call_id"]))
        return
    requested_wall_ms = int(max(0.0, min(now - float(last), _HEARTBEAT_MAX_DELTA_SEC)) * 1000)
    if requested_wall_ms <= 0:
        return

    rate = _call_billing_rate(call)
    rate_remainder = int(call["billing_rate_remainder"] or 0)
    if not 0 <= rate_remainder < 60:
        raise sqlite3.IntegrityError("call billing rate remainder is outside 0..59")
    wallet = db.execute(
        "SELECT balance_seconds,reserved_seconds,fractional_millis FROM voip_wallets WHERE wallet_id = ?",
        (call["caller_id"],),
    ).fetchone()
    if not wallet:
        _end_call(db, call, "ended", "wallet_unavailable", call["caller_id"])
        return
    fraction = int(wallet["fractional_millis"] or 0)
    funded_capacity_credit_ms = max(
        0, (int(wallet["balance_seconds"]) + int(wallet["reserved_seconds"])) * 1000 - fraction
    )

    numerator = requested_wall_ms * rate + rate_remainder
    requested_credit_ms, next_rate_remainder = divmod(numerator, 60)
    accrued_wall_ms = requested_wall_ms
    accrued_credit_ms = requested_credit_ms
    exhausted = False
    if requested_credit_ms > funded_capacity_credit_ms:
        # Largest whole wall-millisecond interval whose floored credit charge
        # remains within the wallet's exact funded capacity.
        accrued_wall_ms = max(
            0,
            min(requested_wall_ms,
                ((funded_capacity_credit_ms + 1) * 60 - 1 - rate_remainder) // rate),
        )
        accrued_credit_ms, next_rate_remainder = divmod(
            accrued_wall_ms * rate + rate_remainder, 60
        )
        exhausted = True
    if accrued_wall_ms <= 0 or accrued_credit_ms <= 0:
        _end_call(db, call, "ended", "balance_exhausted", call["caller_id"])
        return

    combined_credit_ms = fraction + accrued_credit_ms
    due_seconds, new_fraction = divmod(combined_credit_ms, 1000)
    db.execute(
        "UPDATE voip_wallets SET fractional_millis = ?, updated_at = ? WHERE wallet_id = ?",
        (new_fraction, _iso(), call["caller_id"]),
    )
    db.execute(
        "INSERT INTO voip_ledger(wallet_id,event_type,seconds,elapsed_millis,call_id,idempotency_key,metadata_json,created_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (call["caller_id"], "TIME_ACCRUAL", 0, accrued_credit_ms, call["call_id"],
         f"time:{call['call_id']}:{int(time.time() * 1000)}:{secrets.token_hex(4)}",
         _json({"requested_wall_millis": requested_wall_ms,
                "accrued_wall_millis": accrued_wall_ms,
                "credit_rate_seconds_per_minute": rate,
                "privacy_mode": str(call["privacy_mode"] or "direct")}), _iso()),
    )
    db.execute(
        "UPDATE voip_calls SET billable_millis = billable_millis + ?, billing_rate_remainder = ?, last_billed_at = ? WHERE call_id = ?",
        (accrued_wall_ms, next_rate_remainder, now, call["call_id"]),
    )
    if due_seconds:
        charged = _charge_seconds(db, call, due_seconds)
        if charged < due_seconds:
            _end_call(db, call, "failed", "wallet_ledger_invariant", call["caller_id"])
            return
    if exhausted:
        latest = db.execute("SELECT * FROM voip_calls WHERE call_id = ?", (call["call_id"],)).fetchone()
        _end_call(db, latest, "ended", "balance_exhausted", call["caller_id"])


def _package_catalog() -> list[dict]:
    """Voice credit packages use USDT catalog anchors, never configured NCH amounts."""
    raw = os.environ.get("NESS_VOIP_PACKAGE_PRICES_USDT", "{}").strip() or "{}"
    try:
        prices = json.loads(raw)
        if not isinstance(prices, dict):
            prices = {}
    except Exception:
        prices = {}
    packages = [
        ("5m", "5 minutes", 5 * 60),
        ("15m", "15 minutes", 15 * 60),
        ("30m", "30 minutes", 30 * 60),
        ("60m", "60 minutes", 60 * 60),
        ("120m", "120 minutes", 120 * 60),
        ("300m", "300 minutes", 300 * 60),
    ]
    out = []
    for pid, label, seconds in packages:
        try:
            price = Decimal(str(prices.get(pid, "0")).strip())
            if not price.is_finite() or price < 0 or price > Decimal("1000000"):
                price = Decimal("0")
        except (InvalidOperation, TypeError, ValueError):
            price = Decimal("0")
        out.append({"id": pid, "label": label, "seconds": seconds, "minutes": seconds // 60,
                    "is_paid": price > 0, "price_nch": None,
                    "available": price > 0})
    return out


def _voip_paid_settlement_consistent(db: sqlite3.Connection, intent, tx_hash: str) -> bool:
    """Verify a settled Voice purchase across core intent, receipt and wallet ledger.

    This check is intentionally read-only. A paid flag by itself is not enough
    to report success after restart or a lost HTTP response.
    """
    try:
        txid = str(tx_hash or "").strip().lower()
        wallet_id = str(intent["wallet_id"] or "").strip()
        intent_id = str(intent["intent_id"] or "").strip()
        package_id = str(intent["package_id"] or "").strip()
        seconds = int(intent["credited_seconds"])
        amount = int(intent["amount_nch"])
        if (not re.fullmatch(r"[0-9a-f]{64}", txid)
                or not wallet_id or not intent_id or not package_id
                or seconds <= 0 or amount <= 0
                or str(intent["status"] or "").lower() != "paid"
                or str(intent["tx_hash"] or "").lower() != txid
                or str(intent["core_status"] or "").lower() != "paid"
                or str(intent["suite_tx_hash"] or "").lower() != txid
                or str(intent["suite_product"] or "").lower() != "voip"
                or str(intent["suite_plan"] or "") != package_id
                or int(intent["suite_amount_nch"]) != amount
                or str(intent["suite_wallet_id"] or "") != wallet_id):
            return False

        receipt_rows = db.execute(
            """SELECT * FROM payment_address_credits
                 WHERE tx_hash=? OR intent_id=?""", (txid, intent_id)
        ).fetchall()
        if len(receipt_rows) != 1:
            return False
        receipt = receipt_rows[0]
        stable_receipt_fields = (
            str(receipt["tx_hash"] or "").lower() == txid
            and str(receipt["intent_id"] or "") == intent_id
            and str(receipt["product"] or "").lower() == "voip"
            and str(receipt["plan"] or "") == package_id
            and str(receipt["pay_address"] or "") == str(intent["suite_pay_address"] or "")
            and str(receipt["address_source"] or "").lower() == str(intent["suite_address_source"] or "").lower()
            and str(receipt["wallet_id"] or "") == wallet_id
            and (receipt["derivation_branch"] == intent["suite_derivation_branch"])
            and (receipt["derivation_index"] == intent["suite_derivation_index"])
            and int(receipt["expected_amount_nch"]) == amount
            and int(receipt["received_amount_nch"]) == amount
            and str(receipt["asset_code"] or "") == "FIBER_COIN_HOURS"
            and str(receipt["chain_genesis_hash"] or "") == str(intent["suite_chain_genesis_hash"] or "")
            and int(receipt["block_seq"]) > 0
            and bool(re.fullmatch(r"[0-9a-f]{64}", str(receipt["block_hash"] or "").lower()))
            and int(receipt["confirmations"]) >= 1
            and int(receipt["block_timestamp"]) > 0
        )
        if not stable_receipt_fields:
            return False
        outputs = json.loads(receipt["outputs_json"] or "[]")
        if (not isinstance(outputs, list) or not outputs
                or any(not isinstance(item, dict)
                       or item.get("dst") != str(intent["suite_pay_address"] or "")
                       or isinstance(item.get("amount_atomic"), bool)
                       or not isinstance(item.get("amount_atomic"), int)
                       or item["amount_atomic"] <= 0 for item in outputs)
                or sum(item["amount_atomic"] for item in outputs) != amount):
            return False

        purchases = db.execute(
            """SELECT * FROM voip_ledger
                 WHERE intent_id=? OR tx_hash=? OR idempotency_key=?""",
            (intent_id, txid, f"purchase:{txid}"),
        ).fetchall()
        if len(purchases) != 1:
            return False
        purchase = purchases[0]
        metadata = json.loads(purchase["metadata_json"] or "{}")
        return bool(
            str(purchase["wallet_id"] or "") == wallet_id
            and str(purchase["event_type"] or "").upper() == "PURCHASE"
            and int(purchase["seconds"]) == seconds
            and int(purchase["delta_available"]) == seconds
            and int(purchase["delta_reserved"]) == 0
            and str(purchase["intent_id"] or "") == intent_id
            and str(purchase["tx_hash"] or "").lower() == txid
            and str(purchase["idempotency_key"] or "") == f"purchase:{txid}"
            and str(metadata.get("package_id") or "") == package_id
            and int(metadata.get("amount_nch") or 0) == amount
        )
    except (sqlite3.Error, KeyError, IndexError, TypeError, ValueError, json.JSONDecodeError):
        return False


def _ice_servers(wallet_id: str, call_id: str | None = None, *, allow_turn: bool = False,
                 credential_expires_at: int | None = None, opaque_tag: str | None = None,
                 privacy_route: dict | None = None) -> list[dict]:
    """Return STUN for direct calls or crossed-route TURN credentials for privacy calls."""
    servers: list[dict] = []
    if not allow_turn:
        stun = [x.strip() for x in os.environ.get("NESS_VOIP_STUN_URLS", "stun:stun.l.google.com:19302").split(",") if x.strip()]
        if stun:
            servers.append({"urls": stun})
        return servers
    if not call_id or not _turn_privacy_configured() or not isinstance(privacy_route, dict):
        return servers
    turn_urls = list(_voip_turn_privacy_urls(privacy_route))
    secret = str(privacy_route.get("turn_secret") or "")
    credential_ttl = _voip_turn_credential_ttl()
    if not turn_urls or len(secret.encode("utf-8")) < 32 or credential_ttl is None:
        return servers
    expiry = int(credential_expires_at or (int(time.time()) + credential_ttl))
    if expiry <= int(time.time()):
        return servers
    # Each egress operator receives a random, call-member-scoped username only.
    # It is stable for one lease generation to preserve Coturn quota accounting.
    tag = str(opaque_tag or "").strip()
    if not re.fullmatch(r"[a-f0-9]{48}", tag):
        return servers
    username = f"{expiry}:{tag}"
    credential = base64.b64encode(hmac.new(secret.encode("ascii"), username.encode(), hashlib.sha1).digest()).decode()
    servers.append({"urls": turn_urls, "username": username, "credential": credential})
    return servers

def _relay_candidate_is_safe(candidate: str, allowed_ips: tuple[str, ...] | set[str] | None = None) -> bool:
    """Require a syntactically valid relay candidate on a pinned public TURN IP."""
    if not isinstance(candidate, str):
        return False
    value = candidate.strip()
    if not value:
        # Empty trickle candidate marks end-of-candidates and carries no IP.
        return True
    if value.startswith("a="):
        value = value[2:]
    tokens = value.split()
    # ICE candidate grammar: foundation component transport priority address
    # port typ relay. This service requires RTCP mux, so component 1 only.
    if len(tokens) < 8 or not tokens[0].lower().startswith("candidate:"):
        return False
    if tokens[1] != "1" or tokens[2].lower() not in ("udp", "tcp"):
        return False
    try:
        priority = int(tokens[3])
        port = int(tokens[5])
        typ_index = next(i for i, token in enumerate(tokens) if token.lower() == "typ")
        candidate_ip = ipaddress.ip_address(tokens[4])
    except (ValueError, StopIteration):
        return False
    if not 0 <= priority <= 0xFFFFFFFF or not 1 <= port <= 65535:
        return False
    if typ_index != 6 or typ_index + 1 >= len(tokens) or tokens[typ_index + 1].lower() != "relay":
        return False
    # A relay candidate's raddr/rport fields can reveal the peer's host or
    # server-reflexive address. They are not needed for NESS relay-only routing.
    extensions = tokens[typ_index + 2:]
    if any(token.lower() in ("raddr", "rport") for token in extensions):
        return False
    allowed = set(allowed_ips if allowed_ips is not None else _voip_turn_relay_ips())
    return candidate_ip.is_global and candidate_ip.compressed in allowed


def _relay_sdp_is_safe(sdp: str, allowed_ips: tuple[str, ...] | set[str] | None = None) -> bool:
    """Reject SDP that can reveal host/srflx addresses in a paid relay call."""
    if not isinstance(sdp, str) or len(sdp.encode("utf-8")) > _MAX_SIGNAL_BYTES:
        return False
    for raw_line in sdp.replace("\r\n", "\n").split("\n"):
        line = raw_line.strip()
        lower = line.lower()
        if lower.startswith("a=candidate:"):
            if not _relay_candidate_is_safe(line[2:], allowed_ips):
                return False
        elif lower.startswith("a=remote-candidates:"):
            # This legacy SDP attribute contains explicit remote candidate IPs.
            return False
        elif lower.startswith("o="):
            # The SDP origin line also carries an address and is not an ICE candidate.
            fields = line[2:].split()
            if len(fields) < 6 or fields[5] not in ("0.0.0.0", "::", "0:0:0:0:0:0:0:0"):
                return False
        elif lower.startswith("c="):
            # WebRTC SDP normally uses the unspecified connection address. A
            # concrete connection address in relay mode is an IP disclosure.
            fields = line[2:].split()
            if len(fields) >= 3 and fields[2].split("/", 1)[0] not in ("0.0.0.0", "::", "0:0:0:0:0:0:0:0"):
                return False
        elif lower.startswith("a=rtcp:"):
            fields = line[len("a=rtcp:"):].split()
            if len(fields) >= 4 and fields[-1] not in ("0.0.0.0", "::", "0:0:0:0:0:0:0:0"):
                return False
    return True


def _validate_relay_signal(db: sqlite3.Connection, call, sender: str,
                           signal_type: str, envelope: dict) -> tuple[bool, str]:
    """Verify identity signature and enforce relay-only, IP-safe signaling.

    This is an additional server-side policy gate for paid relay calls. The
    receiver still verifies the same signature independently before applying
    remote descriptions/candidates.
    """
    if not isinstance(envelope, dict):
        return False, "Signed relay signaling envelope is required."
    message = envelope.get("message")
    signature = envelope.get("signature")
    if not isinstance(message, dict) or not isinstance(signature, str):
        return False, "Malformed relay signaling envelope."
    recipient = str(call["callee_id"] if sender == call["caller_id"] else call["caller_id"])
    if (message.get("v") != 1 or message.get("call_id") != str(call["call_id"])
            or message.get("from") != sender or message.get("to") != recipient
            or message.get("type") != signal_type or not isinstance(message.get("data"), dict)):
        return False, "Relay signaling identity or call binding mismatch."
    identity = db.execute("SELECT public_jwk FROM voip_identities WHERE wallet_id=? AND status='active'",
                          (sender,)).fetchone()
    if not identity:
        return False, "Relay signaling identity is unavailable."
    try:
        public_jwk = json.loads(identity["public_jwk"])
    except (TypeError, ValueError, json.JSONDecodeError):
        return False, "Relay signaling identity is invalid."
    if not _verify_signature(public_jwk, message, signature):
        return False, "Relay signaling signature verification failed."
    route = _voip_privacy_route_for_member(call, sender)
    if not route:
        return False, "The call's crossed privacy route is missing, changed or no longer qualified."
    allowed_ips = tuple(route["egress_relay_ips"])
    payload_data = message["data"]
    if signal_type in ("offer", "answer", "ice-restart"):
        if not _relay_sdp_is_safe(payload_data.get("sdp"), allowed_ips):
            return False, "Paid relay SDP contains a non-relay candidate or a private-address disclosure."
    elif signal_type == "ice":
        candidate = payload_data.get("candidate")
        if not _relay_candidate_is_safe(candidate, allowed_ips):
            return False, "Paid relay ICE candidate is not relay-only or contains a related-address disclosure."
    elif signal_type == "relay-renewal-request":
        # Only the callee may request that the caller (the designated offerer)
        # perform an ICE restart after the callee has rotated its own TURN lease.
        generation = payload_data.get("generation")
        if sender != str(call["callee_id"]) or set(payload_data) != {"generation"}:
            return False, "Relay renewal requests are restricted to the callee and one generation field."
        if type(generation) is not int or not 1 <= generation <= 2_147_483_647:
            return False, "Relay renewal request generation is invalid."
        lease = db.execute(
            "SELECT generation,expires_at,route_operator_id FROM voip_turn_credential_leases WHERE call_id=? AND wallet_id=?",
            (str(call["call_id"]), sender),
        ).fetchone()
        if (not lease or int(lease["generation"]) != generation
                or int(lease["expires_at"]) <= int(time.time())
                or not hmac.compare_digest(str(lease["route_operator_id"] or ""), str(route["operator_id"]))):
            return False, "Relay renewal request does not match the callee's current active TURN lease."
    else:
        return False, "Unsupported relay signaling type."
    return True, ""


def _push_storage_key() -> bytes | None:
    """Load a dedicated 256-bit key used to encrypt subscription auth secrets."""
    raw = os.environ.get("NESS_VOIP_PUSH_STORAGE_KEY", "").strip()
    if not raw:
        return None
    try:
        key = _b64u_decode(raw)
        return key if len(key) == 32 else None
    except Exception:
        return None


def _encrypt_push_secret(secret: str) -> str:
    key = _push_storage_key()
    if not key or not CRYPTO_AVAILABLE:
        raise RuntimeError("Push subscription encryption is not configured")
    nonce = secrets.token_bytes(12)
    ciphertext = AESGCM(key).encrypt(nonce, secret.encode("ascii"), b"NESS-VOICE-PUSH-AUTH-v1")
    return base64.urlsafe_b64encode(nonce + ciphertext).decode("ascii").rstrip("=")


def _decrypt_push_secret(value: str) -> str:
    key = _push_storage_key()
    if not key or not CRYPTO_AVAILABLE:
        raise RuntimeError("Push subscription encryption is not configured")
    raw = _b64u_decode(value)
    if len(raw) < 29:
        raise ValueError("Invalid encrypted subscription secret")
    return AESGCM(key).decrypt(raw[:12], raw[12:], b"NESS-VOICE-PUSH-AUTH-v1").decode("ascii")


def _push_transport_configured() -> bool:
    """Return true only when the complete Web Push sender stack is usable."""
    try:
        from webpush_runtime import webpush_ready
        return webpush_ready()
    except Exception:
        return False


def _native_voip_transport_configured() -> bool:
    """Check whether at least one native incoming-call delivery path can run."""
    try:
        _native_push_storage_keyring()
    except Exception:
        return False

    # FCM uses Google ADC/service-account credentials at delivery time.
    if os.environ.get("NESS_FCM_PROJECT_ID", "").strip():
        try:
            import google.auth  # noqa: F401
            from google.auth.transport.requests import Request  # noqa: F401
            return True
        except Exception:
            pass

    # APNs VoIP requires a PushKit topic and an HTTP/2-capable client.
    key_path = os.environ.get("NESS_APNS_AUTH_KEY_PATH", "").strip()
    key_id = os.environ.get("NESS_APNS_KEY_ID", "").strip()
    team_id = os.environ.get("NESS_APNS_TEAM_ID", "").strip()
    topic = os.environ.get("NESS_APNS_VOIP_TOPIC", "").strip()
    if not (key_path and key_id and team_id and topic.endswith(".voip")):
        return False
    try:
        import httpx
        import h2  # noqa: F401
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        path = Path(key_path).expanduser()
        if not path.is_absolute() or path.is_symlink() or not path.is_file() or path.stat().st_size > 16_384:
            return False
        private = serialization.load_pem_private_key(path.read_bytes(), password=None)
        return (isinstance(private, ec.EllipticCurvePrivateKey)
                and isinstance(private.curve, ec.SECP256R1))
    except Exception:
        return False


def _voip_push_poll_interval() -> float:
    """Poll the durable outbox frequently enough for the 3-second call cadence."""
    try:
        value = float(os.environ.get("NESS_VOIP_PUSH_POLL_INTERVAL_SECONDS", "1"))
    except (TypeError, ValueError):
        value = 1.0
    # Keep the maximum at one second: an older 2.5-second deployment setting
    # must not silently stretch every 3-second alert into a 5.5-second cadence.
    return max(0.5, min(1.0, value))


def _voip_push_reminder_interval() -> float:
    """Repeat unanswered-call notifications every three seconds by default."""
    try:
        value = float(os.environ.get("NESS_VOIP_PUSH_REMINDER_INTERVAL_SECONDS", "3"))
    except (TypeError, ValueError):
        value = 3.0
    return max(3.0, min(15.0, value))


def _voip_push_reminder_max() -> int:
    """At most fourteen retries within the 45-second incoming-call lease."""
    try:
        value = int(os.environ.get("NESS_VOIP_PUSH_REMINDER_MAX", "14"))
    except (TypeError, ValueError):
        value = 14
    return max(0, min(14, value))


def _push_endpoint_is_allowed(endpoint: str) -> bool:
    """Reject non-HTTPS, local, literal-IP and unknown push-service endpoints."""
    try:
        parsed = urlparse(endpoint)
        host = (parsed.hostname or "").lower().rstrip(".")
        if parsed.scheme != "https" or not host or parsed.username or parsed.password:
            return False
        if parsed.port not in (None, 443):
            return False
        if host == "localhost" or host.endswith(".localhost"):
            return False
        try:
            ipaddress.ip_address(host)
            return False
        except ValueError:
            pass
        return any(host == suffix.lstrip(".") or host.endswith(suffix) for suffix in _PUSH_ALLOWED_SUFFIXES)
    except Exception:
        return False


def _deliver_voip_webpush_event(conn: sqlite3.Connection, row: sqlite3.Row, payload: dict,
                                private_key: str, subject: str, now: float) -> tuple[bool, int]:
    """Send to all registered devices concurrently, then persist outcomes on the DB thread."""
    from pywebpush import webpush

    subs = conn.execute(
        "SELECT * FROM voip_push_subscriptions WHERE wallet_id=? AND revoked_at IS NULL",
        (row["recipient_id"],),
    ).fetchall()
    if not subs:
        conn.commit()
        return True, 0

    encoded_payload = _json(payload)
    ttl = max(0, min(45, int(float(row["expires_at"]) - now)))

    def send_one(sub):
        """Perform network I/O only; never touch the shared SQLite connection here."""
        try:
            if not _push_endpoint_is_allowed(sub["endpoint"]):
                raise ValueError("Push endpoint rejected by egress policy")
            response = webpush(
                subscription_info={
                    "endpoint": sub["endpoint"],
                    "keys": {
                        "p256dh": sub["p256dh"],
                        "auth": _decrypt_push_secret(sub["auth_secret"]),
                    },
                },
                data=encoded_payload,
                vapid_private_key=private_key,
                vapid_claims={"sub": subject},
                headers={"Urgency": "high"},
                ttl=ttl,
                timeout=5,
            )
            return sub["subscription_id"], "sent", getattr(response, "status_code", 201)
        except Exception as exc:
            response = getattr(exc, "response", None)
            status = getattr(response, "status_code", None)
            return sub["subscription_id"], ("gone" if status in (404, 410) else "failed"), status

    # The subscribe endpoint caps identities at eight active devices. Parallel
    # bounded delivery keeps the worst-case provider wait below the 15-second
    # outbox lease; SQLite remains single-threaded and is never held over I/O.
    with ThreadPoolExecutor(max_workers=min(8, len(subs)), thread_name_prefix="ness-voip-webpush") as pool:
        results = list(pool.map(send_one, subs))

    any_sent = False
    any_failed = False
    for subscription_id, outcome, status in results:
        attempted_at = time.time()
        if outcome == "sent":
            any_sent = True
            conn.execute(
                "UPDATE voip_push_subscriptions SET last_success_at=?,updated_at=? WHERE subscription_id=?",
                (attempted_at, attempted_at, subscription_id),
            )
        elif outcome == "gone":
            conn.execute(
                "UPDATE voip_push_subscriptions SET revoked_at=?,updated_at=? WHERE subscription_id=?",
                (attempted_at, attempted_at, subscription_id),
            )
        else:
            any_failed = True
        conn.execute(
            "INSERT INTO voip_push_attempts(event_id,subscription_id,attempted_at,outcome,http_status) "
            "VALUES (?,?,?,?,?)",
            (row["event_id"], subscription_id, attempted_at, outcome, status),
        )

    # Persist endpoint results only after network work is complete. No SQLite
    # transaction or connection crosses the thread boundary.
    conn.commit()
    return ((any_sent and not any_failed) or not subs), len(subs)


def _push_dispatch_once() -> None:
    """Dispatch initial pushes and bounded reminders; delivery never authorizes a call."""
    private_key = os.environ.get("NESS_VOIP_VAPID_PRIVATE_KEY", "").strip()
    subject = os.environ.get("NESS_VOIP_VAPID_SUBJECT", "").strip()
    # Native provider delivery has an independent durable per-device state
    # machine. It must run even when Web Push/VAPID is not configured.
    if _native_voip_transport_configured():
        try:
            from native_push_delivery import dispatch_once as _dispatch_native_push
            _dispatch_native_push(DB_PATH, _decrypt_native_push_token)
        except Exception as exc:
            print(f"[VOIP NATIVE PUSH] dispatcher error: {type(exc).__name__}")
    if not _push_transport_configured():
        return
    try:
        from pywebpush import webpush  # noqa: F401 - fail closed if optional transport is incomplete
    except Exception:
        return

    conn = sqlite3.connect(DB_PATH, timeout=3)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=3000")
    try:
        now = time.time()
        # Claim initial delivery rows transactionally. The SQLite write lock makes
        # this safe across multiple Flask/Gunicorn workers sharing one DB.
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "UPDATE voip_push_outbox SET state='pending' "
            "WHERE state='sending' AND next_attempt_at<=?", (now,)
        )
        rows = conn.execute(
            "SELECT o.* FROM voip_push_outbox o WHERE o.state='pending' "
            "AND o.next_attempt_at<=? AND o.expires_at>? "
            "AND NOT EXISTS (SELECT 1 FROM voip_call_foreground_sessions f "
            "WHERE f.call_id=o.call_id AND f.stopped_at IS NULL AND f.last_seen_at>=?) "
            "ORDER BY o.created_at LIMIT 20",
            (now, now, now - _CALL_FOREGROUND_LEASE_SEC),
        ).fetchall()
        for row in rows:
            conn.execute(
                "UPDATE voip_push_outbox SET state='sending',attempts=attempts+1,next_attempt_at=? "
                "WHERE event_id=? AND state='pending'",
                (now + 15, row["event_id"]),
            )
        conn.commit()

        for row in rows:
            dispatch_now = time.time()
            if _has_live_call_foreground_session(conn, row["call_id"], dispatch_now):
                conn.execute(
                    "UPDATE voip_push_outbox SET state='pending',next_attempt_at=? "
                    "WHERE event_id=? AND state='sending'",
                    (dispatch_now + _voip_push_reminder_interval(), row["event_id"]),
                )
                conn.commit()
                continue
            live_call = conn.execute(
                "SELECT state,ringing_until FROM voip_calls WHERE call_id=?",
                (row["call_id"],),
            ).fetchone()
            if (not live_call or live_call["state"] != "ringing"
                    or datetime.fromisoformat(live_call["ringing_until"]) <= _now()):
                conn.execute(
                    "UPDATE voip_push_outbox SET state='expired',reminder_next_at=NULL WHERE event_id=?",
                    (row["event_id"],),
                )
                conn.commit()
                continue

            payload = {
                "type": "incoming_call",
                "event_id": str(row["event_id"]),
                "expires_at": int(row["expires_at"]),
                "alert_seq": 0,
            }
            delivered, subscription_count = _deliver_voip_webpush_event(
                conn, row, payload, private_key, subject, time.time()
            )
            completed_at = time.time()
            if delivered:
                next_reminder = (
                    completed_at + _voip_push_reminder_interval()
                    if subscription_count and _voip_push_reminder_max() > 0
                    and completed_at + _voip_push_reminder_interval() < float(row["expires_at"])
                    else None
                )
                conn.execute(
                    "UPDATE voip_push_outbox SET state='sent',last_error=NULL,reminder_count=0,reminder_next_at=? "
                    "WHERE event_id=?",
                    (next_reminder, row["event_id"]),
                )
            else:
                attempts = int(row["attempts"]) + 1
                if attempts >= 3:
                    conn.execute(
                        "UPDATE voip_push_outbox SET state='dead',last_error='delivery attempts exhausted',reminder_next_at=NULL "
                        "WHERE event_id=?", (row["event_id"],)
                    )
                else:
                    conn.execute(
                        "UPDATE voip_push_outbox SET state='pending',next_attempt_at=?,last_error='one or more delivery attempts failed' "
                        "WHERE event_id=?",
                        (completed_at + min(8, 2 ** attempts), row["event_id"]),
                    )
            conn.commit()

        # Re-alert only while the original call is still ringing. Reminder claims
        # are durable and atomic; a process restart cannot create an unbounded loop.
        reminder_limit = _voip_push_reminder_max()
        if reminder_limit > 0:
            reminder_now = time.time()
            conn.execute("BEGIN IMMEDIATE")
            due_reminders = conn.execute(
                "SELECT o.* FROM voip_push_outbox o WHERE o.state='sent' "
                "AND o.reminder_count<? AND o.reminder_next_at IS NOT NULL "
                "AND o.reminder_next_at<=? AND o.expires_at>? "
                "AND NOT EXISTS (SELECT 1 FROM voip_call_foreground_sessions f "
                "WHERE f.call_id=o.call_id AND f.stopped_at IS NULL AND f.last_seen_at>=?) "
                "ORDER BY o.reminder_next_at LIMIT 20",
                (reminder_limit, reminder_now, reminder_now, reminder_now - _CALL_FOREGROUND_LEASE_SEC),
            ).fetchall()
            claimed = []
            for row in due_reminders:
                next_count = int(row["reminder_count"]) + 1
                lease_until = reminder_now + 15.0
                changed = conn.execute(
                    "UPDATE voip_push_outbox SET reminder_count=?,reminder_next_at=? "
                    "WHERE event_id=? AND state='sent' AND reminder_count=? AND reminder_next_at<=?",
                    (next_count, lease_until, row["event_id"], row["reminder_count"], reminder_now),
                ).rowcount
                if changed == 1:
                    claimed.append((row, next_count))
            conn.commit()

            for row, alert_seq in claimed:
                reminder_time = time.time()
                if _has_live_call_foreground_session(conn, row["call_id"], reminder_time):
                    conn.execute(
                        "UPDATE voip_push_outbox SET reminder_count=?,reminder_next_at=? "
                        "WHERE event_id=? AND state='sent'",
                        (alert_seq - 1, reminder_time + _voip_push_reminder_interval(), row["event_id"]),
                    )
                    conn.commit()
                    continue
                live_call = conn.execute(
                    "SELECT state,ringing_until FROM voip_calls WHERE call_id=?",
                    (row["call_id"],),
                ).fetchone()
                if (not live_call or live_call["state"] != "ringing"
                        or datetime.fromisoformat(live_call["ringing_until"]) <= _now()
                        or float(row["expires_at"]) <= reminder_time):
                    conn.execute(
                        "UPDATE voip_push_outbox SET reminder_next_at=NULL WHERE event_id=?",
                        (row["event_id"],),
                    )
                    conn.commit()
                    continue

                payload = {
                    "type": "incoming_call",
                    "event_id": str(row["event_id"]),
                    "expires_at": int(row["expires_at"]),
                    "alert_seq": alert_seq,
                    "reminder": True,
                }
                delivered, subscription_count = _deliver_voip_webpush_event(
                    conn, row, payload, private_key, subject, reminder_time
                )
                completed_at = time.time()
                if delivered and subscription_count:
                    # Count only provider-accepted reminder fan-outs. If a
                    # partial/total transient failure occurs, retry the same
                    # alert sequence; the Service Worker deduplicates a push
                    # that it already presented on a device.
                    persisted_count = alert_seq
                    next_delay = _voip_push_reminder_interval()
                elif not delivered and subscription_count:
                    persisted_count = alert_seq - 1
                    next_delay = min(4.0, _voip_push_reminder_interval())
                else:
                    persisted_count = alert_seq
                    next_delay = None
                next_reminder = (
                    completed_at + next_delay
                    if next_delay is not None
                    and persisted_count < reminder_limit
                    and completed_at + next_delay < float(row["expires_at"])
                    else None
                )
                conn.execute(
                    "UPDATE voip_push_outbox SET reminder_count=?,reminder_next_at=? "
                    "WHERE event_id=? AND state='sent'",
                    (persisted_count, next_reminder, row["event_id"]),
                )
                conn.commit()

        cleanup_now = time.time()
        conn.execute(
            "UPDATE voip_push_outbox SET state='expired',reminder_next_at=NULL "
            "WHERE state IN ('pending','sending') AND expires_at<=?", (cleanup_now,)
        )
        conn.execute(
            "UPDATE voip_push_outbox SET reminder_next_at=NULL "
            "WHERE state='sent' AND expires_at<=?", (cleanup_now,)
        )
        # Keep only a short operational trace; old terminal events and attempts
        # are not a user-facing call history and must not grow without bound.
        conn.execute(
            "DELETE FROM voip_push_outbox WHERE state IN ('sent','expired','dead') AND created_at<?",
            (cleanup_now - 7 * 86400,),
        )
        conn.execute(
            "DELETE FROM voip_call_foreground_sessions WHERE stopped_at IS NOT NULL OR last_seen_at<?",
            (cleanup_now - 86400,),
        )
        conn.execute(
            "DELETE FROM voip_push_subscriptions WHERE revoked_at IS NOT NULL AND revoked_at<?",
            (cleanup_now - 30 * 86400,),
        )
        conn.commit()
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        print(f"[VOIP PUSH] dispatcher error: {type(exc).__name__}")
    finally:
        conn.close()


def _start_push_dispatcher() -> bool:
    """Start one bounded worker only when a real delivery transport is ready."""
    global _PUSH_WORKER_STARTED
    if not (_push_transport_configured() or _native_voip_transport_configured()):
        return False
    with _PUSH_WORKER_LOCK:
        if _PUSH_WORKER_STARTED:
            return True
        _PUSH_WORKER_STARTED = True

    interval = _voip_push_poll_interval()

    def loop():
        while True:
            try:
                _push_dispatch_once()
            except Exception as exc:
                print(f"[VOIP PUSH] dispatcher error: {type(exc).__name__}")
            time.sleep(interval)

    threading.Thread(target=loop, name="ness-voice-push", daemon=True).start()
    return True


def register(app, deps: dict) -> None:
    global _deps
    _deps = deps
    init_voip_schema()
    _mount_routes(app)
    from voip_conferences import register_routes as _register_conference_routes
    _register_conference_routes(app, deps, {
        "auth": _auth,
        "device_for_request": _device_for_request,
        "tab_for_request": _tab_for_request,
    })
    _register_ipmask_subscription_routes(app, deps, {
        "auth": _auth,
        "ip_masking_policy": _voip_ip_masking_policy,
        "execution_buffer_bps": lambda: max(0, min(5000, int(os.environ.get("NESS_XBTS_EXECUTION_BUFFER_BPS", "250")))),
    })
    _start_push_dispatcher()


def _mount_routes(app) -> None:
    request = _deps["request"]
    jsonify = _deps["jsonify"]

    if hasattr(app, "before_request"):
        @app.before_request
        def _voip_request_size_guard():
            path = getattr(request, "path", "") or ""
            method = str(getattr(request, "method", "GET") or "GET").upper()
            length = getattr(request, "content_length", None)
            if path.startswith("/api/voip/") and length is not None and length > 128 * 1024:
                return jsonify({"success": False, "error": "NESS Voice request exceeds the 128 KB limit."}), 413
            if path.startswith("/api/voip/") and method == "POST":
                # Coarse pre-auth circuit breaker: protect ECDSA verification and
                # database work even on routes with no narrower business limit.
                # The shared helper keys this only by trusted client IP, never by
                # caller-supplied device IDs. Existing route-specific limits stay
                # in force as a second, stricter layer.
                rate_ok = _deps.get("_rate_ok")
                rate_key = _deps.get("_rate_key")
                rate_global = _deps.get("_rate_global")
                if not callable(rate_ok) or not callable(rate_key) or not callable(rate_global):
                    return jsonify({"success": False, "error": "Voice request protection is unavailable."}), 503
                if not rate_global("voip_pre_auth", limit=12000, window=60):
                    response = jsonify({"success": False, "error": "Voice service is temporarily busy."})
                    response.status_code = 503
                    response.headers["Retry-After"] = "60"
                    return response
                if not rate_ok(rate_key("voip_pre_auth"), limit=600, window=60):
                    response = jsonify({"success": False, "error": "Too many Voice API requests from this network. Try again shortly."})
                    response.status_code = 429
                    response.headers["Retry-After"] = "60"
                    return response
            return None

    @app.route("/voip", methods=["GET"])
    def voip_page():
        if not _deps.get("HAS_FLASK"):
            return "NESS Voice requires Flask", 503
        return _deps["render_template"]("voip.html")

    @app.route("/api/voip/native/pair/begin", methods=["POST"])
    def voip_native_pair_begin():
        """Start identity-authorized pairing; device private key never leaves the OS keystore."""
        data = _body(); db = _db(); wallet_id = _auth(db, data)
        if not wallet_id:
            return jsonify({"success": False, "error": "Authentication failed"}), 401
        platform = str(data.get("platform") or "")
        app_id = str(data.get("app_id") or "")
        app_version = str(data.get("app_version") or "")
        key_storage_claim = str(data.get("key_storage_claim") or "")
        try:
            public_jwk = _canonical_public_jwk(data.get("public_jwk"))
        except Exception:
            return jsonify({"success": False, "error": "Invalid native device public key"}), 400
        if platform not in ("android", "ios") or not _NATIVE_APP_ID_RE.fullmatch(app_id):
            return jsonify({"success": False, "error": "Invalid native application identity"}), 400
        if not _NATIVE_VERSION_RE.fullmatch(app_version) or key_storage_claim not in _NATIVE_KEY_STORAGE_CLAIMS:
            return jsonify({"success": False, "error": "Invalid native device metadata"}), 400
        if (platform == "android" and not key_storage_claim.startswith("android_")) or \
           (platform == "ios" and not key_storage_claim.startswith("apple_")):
            return jsonify({"success": False, "error": "Device key metadata does not match the platform"}), 400
        if not _native_allowed_app_id(platform, app_id):
            return jsonify({"success": False, "error": "This native application identifier is not approved by the server operator."}), 403

        device_id = _native_device_id(platform, app_id, public_jwk)
        existing = db.execute("SELECT wallet_id,public_jwk,state FROM voip_native_devices WHERE device_id=?", (device_id,)).fetchone()
        if existing and (existing["wallet_id"] != wallet_id or json.loads(existing["public_jwk"]) != public_jwk):
            return jsonify({"success": False, "error": "This installation key is already associated with another identity."}), 409

        count = int(db.execute("SELECT COUNT(*) FROM voip_native_devices WHERE wallet_id=? AND state='active' AND device_id<>?",
                               (wallet_id, device_id)).fetchone()[0])
        if count >= 8:
            return jsonify({"success": False, "error": "This identity already has the maximum of eight active native installations."}), 409

        now = int(time.time())
        challenge_id = secrets.token_urlsafe(24)
        challenge = secrets.token_urlsafe(32)
        expires_at = now + 120
        try:
            db.execute("DELETE FROM voip_native_pairing_challenges WHERE expires_at<? OR consumed_at IS NOT NULL", (now - 300,))
            db.execute(
                "INSERT INTO voip_native_pairing_challenges(challenge_id,wallet_id,device_id,platform,app_id,app_version,public_jwk,key_storage_claim,challenge_hash,created_at,expires_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (challenge_id, wallet_id, device_id, platform, app_id, app_version, _json(public_jwk),
                 key_storage_claim, hashlib.sha256(challenge.encode("ascii")).hexdigest(), now, expires_at),
            )
            db.commit()
        except sqlite3.Error:
            db.rollback()
            return jsonify({"success": False, "error": "Could not start native device pairing."}), 500
        return jsonify({"success": True, "device_id": device_id, "challenge_id": challenge_id,
                        "challenge": challenge, "expires_at": expires_at,
                        "purpose": "NESS-VOICE-NATIVE-PAIR-v1"})

    @app.route("/api/voip/native/pair/complete", methods=["POST"])
    def voip_native_pair_complete():
        """Consume a one-use challenge signed by both the Voice identity and device key."""
        data = _body(); db = _db(); wallet_id = _auth(db, data)
        if not wallet_id:
            return jsonify({"success": False, "error": "Authentication failed"}), 401
        challenge_id = str(data.get("challenge_id") or "")
        challenge = str(data.get("challenge") or "")
        signature = str(data.get("device_signature") or "")
        expires_raw = data.get("expires_at")
        if not _NATIVE_CHALLENGE_ID_RE.fullmatch(challenge_id) or not _B64URL_RE.fullmatch(challenge) or \
           isinstance(expires_raw, bool) or not isinstance(expires_raw, int):
            return jsonify({"success": False, "error": "Invalid pairing proof"}), 400
        try:
            expires_at = int(expires_raw)
            challenge_bytes = _b64u_decode(challenge)
        except (TypeError, ValueError):
            return jsonify({"success": False, "error": "Invalid pairing proof"}), 400
        if len(challenge_bytes) != 32:
            return jsonify({"success": False, "error": "Invalid pairing challenge"}), 400
        pending = db.execute("SELECT * FROM voip_native_pairing_challenges WHERE challenge_id=? AND wallet_id=?",
                             (challenge_id, wallet_id)).fetchone()
        now = int(time.time())
        if not pending or pending["consumed_at"] is not None or pending["expires_at"] < now or int(pending["expires_at"]) != expires_at:
            return jsonify({"success": False, "error": "Pairing challenge is missing, expired or already consumed."}), 409
        supplied_hash = hashlib.sha256(challenge.encode("ascii")).hexdigest()
        if not hmac.compare_digest(str(pending["challenge_hash"]), supplied_hash):
            return jsonify({"success": False, "error": "Pairing challenge mismatch"}), 401
        if not _native_allowed_app_id(str(pending["platform"]), str(pending["app_id"])):
            return jsonify({"success": False, "error": "This native application identifier is no longer approved."}), 403
        public_jwk = json.loads(pending["public_jwk"])
        message = _native_pairing_message(wallet_id, pending["device_id"], challenge_id, challenge, expires_at)
        if not _verify_signature_bytes(public_jwk, message, signature):
            return jsonify({"success": False, "error": "Native device proof rejected"}), 401

        try:
            db.execute("BEGIN IMMEDIATE")
            locked = db.execute("SELECT * FROM voip_native_pairing_challenges WHERE challenge_id=? AND wallet_id=?",
                                (challenge_id, wallet_id)).fetchone()
            if not locked or locked["consumed_at"] is not None or locked["expires_at"] < time.time():
                db.rollback()
                return jsonify({"success": False, "error": "Pairing challenge was already consumed or expired."}), 409
            if not _native_allowed_app_id(str(locked["platform"]), str(locked["app_id"])):
                db.rollback()
                return jsonify({"success": False, "error": "This native application identifier is no longer approved."}), 403
            count = int(db.execute("SELECT COUNT(*) FROM voip_native_devices WHERE wallet_id=? AND state='active' AND device_id<>?",
                                   (wallet_id, pending["device_id"])).fetchone()[0])
            if count >= 8:
                db.rollback()
                return jsonify({"success": False, "error": "This identity already has the maximum of eight active native installations."}), 409
            existing = db.execute("SELECT wallet_id,public_jwk FROM voip_native_devices WHERE device_id=?",
                                  (pending["device_id"],)).fetchone()
            if existing and (existing["wallet_id"] != wallet_id or json.loads(existing["public_jwk"]) != public_jwk):
                db.rollback()
                return jsonify({"success": False, "error": "Native installation association conflict."}), 409
            db.execute(
                "INSERT INTO voip_native_devices(device_id,wallet_id,platform,app_id,app_version,public_jwk,key_fingerprint,key_storage_claim,state,created_at,updated_at,last_seen_at) "
                "VALUES(?,?,?,?,?,?,?,?, 'active',?,?,?) "
                "ON CONFLICT(device_id) DO UPDATE SET platform=excluded.platform,app_id=excluded.app_id,app_version=excluded.app_version,"
                "public_jwk=excluded.public_jwk,key_fingerprint=excluded.key_fingerprint,key_storage_claim=excluded.key_storage_claim,"
                "state='active',push_provider=NULL,push_token_ciphertext=NULL,push_token_hash=NULL,push_token_updated_at=NULL,"
                "updated_at=excluded.updated_at,last_seen_at=excluded.last_seen_at,revoked_at=NULL",
                (pending["device_id"], wallet_id, pending["platform"], pending["app_id"], pending["app_version"],
                 pending["public_jwk"], fingerprint_for_jwk(public_jwk), pending["key_storage_claim"], now, now, now),
            )
            changed = db.execute("UPDATE voip_native_pairing_challenges SET consumed_at=? WHERE challenge_id=? AND consumed_at IS NULL",
                                 (now, challenge_id)).rowcount
            if changed != 1:
                db.rollback()
                return jsonify({"success": False, "error": "Pairing challenge was already consumed."}), 409
            db.commit()
        except sqlite3.IntegrityError:
            db.rollback()
            return jsonify({"success": False, "error": "Native installation is already registered."}), 409
        except sqlite3.Error:
            db.rollback()
            return jsonify({"success": False, "error": "Could not complete native device pairing."}), 500
        return jsonify({"success": True, "paired": True, "device_id": pending["device_id"],
                        "key_fingerprint": fingerprint_for_jwk(public_jwk),
                        "key_storage_claim": pending["key_storage_claim"],
                        "hardware_attestation": False})

    @app.route("/api/voip/native/devices", methods=["POST"])
    def voip_native_devices():
        data = _body(); db = _db(); wallet_id = _auth(db, data)
        if not wallet_id:
            return jsonify({"success": False, "error": "Authentication failed"}), 401
        rows = db.execute(
            "SELECT device_id,platform,app_id,app_version,key_fingerprint,key_storage_claim,state,"
            "push_provider,push_token_updated_at,created_at,updated_at,last_seen_at,revoked_at "
            "FROM voip_native_devices WHERE wallet_id=? ORDER BY updated_at DESC LIMIT 16", (wallet_id,)
        ).fetchall()
        devices = [{key: row[key] for key in row.keys()} for row in rows]
        return jsonify({"success": True, "devices": devices})

    @app.route("/api/voip/native/devices/<device_id>/revoke", methods=["POST"])
    def voip_native_device_revoke(device_id):
        data = _body(); db = _db(); wallet_id = _auth(db, data)
        if not wallet_id:
            return jsonify({"success": False, "error": "Authentication failed"}), 401
        if not _NATIVE_DEVICE_ID_RE.fullmatch(device_id):
            return jsonify({"success": False, "error": "Invalid native device identifier"}), 400
        now = time.time()
        result = db.execute(
            "UPDATE voip_native_devices SET state='revoked',push_provider=NULL,push_token_ciphertext=NULL,"
            "push_token_hash=NULL,push_token_updated_at=NULL,updated_at=?,revoked_at=? "
            "WHERE device_id=? AND wallet_id=? AND state='active'", (now, now, device_id, wallet_id)
        )
        db.execute("UPDATE voip_native_proof_challenges SET consumed_at=? WHERE device_id=? AND consumed_at IS NULL",
                   (now, device_id))
        db.execute("DELETE FROM voip_native_pairing_challenges WHERE device_id=?", (device_id,))
        _revoke_native_suite_push_registration(db, device_id, now)
        db.commit()
        return jsonify({"success": True, "revoked": result.rowcount == 1})

    @app.route("/api/voip/native/device/proof-challenge", methods=["POST"])
    def voip_native_device_proof_challenge():
        """Issue a one-use proof challenge for either the owner or the paired device.

        The device-signed path is deliberately narrow: a paired installation may
        rotate its own provider token or attest an event-bound receipt while the
        WebView/Voice identity key is unavailable. It cannot perform account actions.
        """
        data = _body(); db = _db()
        device_id = str(data.get("device_id") or "")
        purpose = str(data.get("purpose") or "")
        if not _NATIVE_DEVICE_ID_RE.fullmatch(device_id):
            return jsonify({"success": False, "error": "Invalid native device identifier"}), 400
        rate_status = _native_endpoint_rate_status("proof_challenge", limit=60)
        if rate_status != 200:
            return jsonify({"success": False, "error": "Native proof-challenge service is busy or rate limited."}), rate_status
        device = db.execute(
            "SELECT wallet_id,platform,public_jwk FROM voip_native_devices WHERE device_id=? AND state='active'",
            (device_id,),
        ).fetchone()
        if not device:
            return jsonify({"success": False, "error": "Active native device not found"}), 404
        wallet_id = str(device["wallet_id"])

        provider = token_hash = receipt_type = object_id = None
        if purpose == "push_token":
            provider = str(data.get("provider") or "")
            token_hash = str(data.get("token_hash") or "")
            if provider not in _NATIVE_PUSH_PROVIDERS or \
               (device["platform"] == "android" and provider != "fcm") or \
               (device["platform"] == "ios" and provider not in {"apns", "apns_voip"}):
                return jsonify({"success": False, "error": "Push provider does not match native platform"}), 400
            if not re.fullmatch(r"[0-9a-f]{64}", token_hash):
                return jsonify({"success": False, "error": "Invalid push token digest"}), 400
        elif purpose == "receipt":
            receipt_type = str(data.get("receipt_type") or "")
            object_id = str(data.get("object_id") or "")
            if receipt_type not in _NATIVE_RECEIPT_TYPES or not re.fullmatch(r"[A-Za-z0-9_-]{12,96}", object_id):
                return jsonify({"success": False, "error": "Invalid native receipt context"}), 400
        else:
            return jsonify({"success": False, "error": "Unsupported native proof purpose"}), 400

        # Existing Voice identity flow remains supported for interactive pairing
        # and administration. If it is absent, require a fresh device-key proof.
        owner_wallet = _auth(db, data)
        device_authenticated = False
        nonce = ""
        now = int(time.time())
        if owner_wallet:
            if owner_wallet != wallet_id:
                return jsonify({"success": False, "error": "Native device belongs to another Voice identity"}), 403
        else:
            expected_device_fields = {"device_id", "purpose", "nonce", "device_timestamp", "device_signature"}
            expected_device_fields.update({"provider", "token_hash"} if purpose == "push_token" else {"receipt_type", "object_id"})
            if set(data.keys()) != expected_device_fields:
                return jsonify({"success": False, "error": "Native proof-challenge request schema is invalid"}), 400
            nonce = str(data.get("nonce") or "")
            signature = str(data.get("device_signature") or "")
            timestamp_raw = data.get("device_timestamp")
            try:
                timestamp = int(timestamp_raw)
                nonce_bytes = _b64u_decode(nonce)
            except (TypeError, ValueError):
                return jsonify({"success": False, "error": "Native proof-challenge request authentication failed"}), 401
            if isinstance(timestamp_raw, bool) or not isinstance(timestamp_raw, int) or \
               not _B64URL_RE.fullmatch(nonce) or len(nonce_bytes) != 24 or abs(now - timestamp) > 120 or \
               any(key in data for key in ("wallet_id", "signature", "method", "path", "timestamp")):
                return jsonify({"success": False, "error": "Native proof-challenge request is invalid or expired"}), 400
            message = _native_proof_challenge_request_message(
                device_id, purpose, nonce, timestamp, provider or "", token_hash or "",
                receipt_type or "", object_id or "",
            )
            if not _verify_signature_bytes(json.loads(device["public_jwk"]), message, signature):
                return jsonify({"success": False, "error": "Native proof-challenge device signature rejected"}), 401
            device_authenticated = True

        if purpose == "receipt":
            # Do not expose invitation-existence information until the caller
            # has proven either account ownership or possession of the paired key.
            event = db.execute(
                "SELECT 1 FROM voip_push_outbox WHERE event_id=? AND recipient_id=?",
                (object_id, wallet_id),
            ).fetchone()
            if not event:
                return jsonify({"success": False, "error": "Native receipt does not reference an invitation for this identity"}), 404

        expires_at = now + 120
        challenge_id = secrets.token_urlsafe(24)
        challenge = secrets.token_urlsafe(32)
        try:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute(
                "SELECT wallet_id,state FROM voip_native_devices WHERE device_id=?",
                (device_id,),
            ).fetchone()
            if not current or current["state"] != "active" or current["wallet_id"] != wallet_id:
                db.rollback()
                return jsonify({"success": False, "error": "Native device is no longer active"}), 404
            if purpose == "receipt":
                current_event = db.execute(
                    "SELECT 1 FROM voip_push_outbox WHERE event_id=? AND recipient_id=?",
                    (object_id, wallet_id),
                ).fetchone()
                if not current_event:
                    db.rollback()
                    return jsonify({"success": False, "error": "Native receipt invitation is no longer available"}), 404
            if device_authenticated:
                db.execute("DELETE FROM voip_native_request_nonces WHERE created_at<?", (now - 600,))
                db.execute(
                    "INSERT INTO voip_native_request_nonces(device_id,nonce_hash,created_at) VALUES(?,?,?)",
                    (device_id, hashlib.sha256(nonce.encode("ascii")).hexdigest(), now),
                )
            db.execute("DELETE FROM voip_native_proof_challenges WHERE expires_at<? OR consumed_at IS NOT NULL", (now - 300,))
            db.execute(
                "INSERT INTO voip_native_proof_challenges(challenge_id,wallet_id,device_id,purpose,provider,token_hash,receipt_type,object_id,challenge_hash,created_at,expires_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (challenge_id,wallet_id,device_id,purpose,provider,token_hash,receipt_type,object_id,
                 hashlib.sha256(challenge.encode("ascii")).hexdigest(),now,expires_at),
            )
            db.commit()
        except sqlite3.IntegrityError:
            db.rollback()
            return jsonify({"success": False, "error": "Native proof-challenge request was replayed"}), 409
        except sqlite3.Error:
            db.rollback()
            return jsonify({"success": False, "error": "Could not issue native device proof challenge"}), 500
        return jsonify({"success": True,"challenge_id":challenge_id,"challenge":challenge,"expires_at":expires_at,
                        "purpose":purpose,"device_id":device_id,"provider":provider,"token_hash":token_hash,
                        "receipt_type":receipt_type,"object_id":object_id,
                        "authorization":"paired_device_signature" if device_authenticated else "voice_identity"})

    @app.route("/api/voip/native/device/call-status", methods=["POST"])
    def voip_native_device_call_status():
        """Return only the paired callee device's authoritative call lifecycle state.

        This narrow device-key endpoint lets PushKit apps reconcile a ringing
        CallKit surface over the already-established network path. It is not a
        call-control API and cannot answer, reject, bill or mutate a call.
        """
        data = _body(); db = _db()
        if set(data.keys()) != {"device_id", "call_id", "nonce", "device_timestamp", "device_signature"}:
            return jsonify({"success": False, "error": "Native call-status request schema is invalid"}), 400
        device_id = str(data.get("device_id") or "")
        call_id = str(data.get("call_id") or "")
        nonce = str(data.get("nonce") or "")
        signature = str(data.get("device_signature") or "")
        timestamp_raw = data.get("device_timestamp")
        if not _NATIVE_DEVICE_ID_RE.fullmatch(device_id) or not re.fullmatch(r"[A-Za-z0-9_-]{20,80}", call_id):
            return jsonify({"success": False, "error": "Invalid native call-status identifiers"}), 400
        if isinstance(timestamp_raw, bool) or not isinstance(timestamp_raw, int):
            return jsonify({"success": False, "error": "Invalid native call-status timestamp"}), 400
        try:
            nonce_bytes = _b64u_decode(nonce)
        except (TypeError, ValueError):
            return jsonify({"success": False, "error": "Invalid native call-status nonce"}), 400
        if not _B64URL_RE.fullmatch(nonce) or len(nonce_bytes) != 24:
            return jsonify({"success": False, "error": "Invalid native call-status nonce"}), 400
        now = int(time.time())
        if abs(now - timestamp_raw) > 90:
            return jsonify({"success": False, "error": "Native call-status timestamp is outside the accepted window"}), 400
        rate_status = _native_endpoint_rate_status("call_status", limit=90)
        if rate_status != 200:
            return jsonify({"success": False, "error": "Native call-status service is busy or rate limited."}), rate_status
        device = db.execute("SELECT wallet_id,public_jwk FROM voip_native_devices WHERE device_id=? AND state='active'",
                            (device_id,)).fetchone()
        if not device:
            return jsonify({"success": False, "error": "Active native device not found"}), 404
        wallet_id = str(device["wallet_id"])
        message = _native_call_status_message(wallet_id, device_id, call_id, nonce, timestamp_raw)
        if not _verify_signature_bytes(json.loads(device["public_jwk"]), message, signature):
            return jsonify({"success": False, "error": "Native call-status device signature rejected"}), 401
        try:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM voip_native_request_nonces WHERE created_at<?", (time.time() - 600,))
            db.execute("INSERT INTO voip_native_request_nonces(device_id,nonce_hash,created_at) VALUES(?,?,?)",
                       (device_id, hashlib.sha256(nonce.encode("ascii")).hexdigest(), time.time()))
            call = db.execute("SELECT * FROM voip_calls WHERE call_id=? AND callee_id=?",
                              (call_id, wallet_id)).fetchone()
            if not call:
                db.rollback()
                return jsonify({"success": False, "error": "Call invitation not found for this paired identity"}), 404
            _cleanup_one_call(db, call)
            current = db.execute("SELECT state,ringing_until FROM voip_calls WHERE call_id=? AND callee_id=?",
                                 (call_id, wallet_id)).fetchone()
            db.commit()
        except sqlite3.IntegrityError:
            db.rollback()
            return jsonify({"success": False, "error": "Native call-status request was replayed"}), 409
        except sqlite3.Error:
            db.rollback()
            return jsonify({"success": False, "error": "Could not reconcile native call state"}), 500
        try:
            from datetime import datetime
            expires_at = int(datetime.fromisoformat(current["ringing_until"]).timestamp())
        except Exception:
            expires_at = 0
        return jsonify({"success": True, "call_id": call_id, "state": str(current["state"]),
                        "expires_at": expires_at, "server_time": int(time.time()),
                        "control": "read_only_device_proof"})

    @app.route("/api/voip/native/device/push-token", methods=["POST"])
    def voip_native_device_push_token():
        # This submission is intentionally device-authenticated, not browser-
        # identity-authenticated: the one-use challenge was created by either
        # the Voice identity or a nonce-protected paired-device request. The
        # native host can therefore rotate a token while the WebView is idle.
        data = _body(); db = _db()
        if set(data.keys()) != {"device_id", "challenge_id", "challenge", "expires_at", "provider", "token", "device_signature"}:
            return jsonify({"success": False, "error": "Native push token request schema is invalid"}), 400
        device_id = str(data.get("device_id") or "")
        challenge_id = str(data.get("challenge_id") or "")
        challenge = str(data.get("challenge") or "")
        signature = str(data.get("device_signature") or "")
        provider = str(data.get("provider") or "")
        token = str(data.get("token") or "")
        expires_raw = data.get("expires_at")
        if isinstance(expires_raw, bool) or not isinstance(expires_raw, int):
            return jsonify({"success": False, "error": "Invalid native push token expiry"}), 400
        try:
            expires_at = int(expires_raw)
            challenge_bytes = _b64u_decode(challenge)
            token_bytes = token.encode("ascii")
        except (TypeError, ValueError, UnicodeEncodeError):
            return jsonify({"success": False, "error": "Invalid native push token proof"}), 400
        if not _NATIVE_DEVICE_ID_RE.fullmatch(device_id) or not _NATIVE_CHALLENGE_ID_RE.fullmatch(challenge_id) or len(challenge_bytes) != 32:
            return jsonify({"success": False, "error": "Invalid native push token proof"}), 400
        rate_status = _native_endpoint_rate_status("push_token", limit=30)
        if rate_status != 200:
            return jsonify({"success": False, "error": "Native push-token service is busy or rate limited."}), rate_status
        if not 8 <= len(token_bytes) <= 4096 or not re.fullmatch(r"[A-Za-z0-9:._-]+", token):
            return jsonify({"success": False, "error": "Invalid native push token"}), 400
        token_hash = hashlib.sha256(token_bytes).hexdigest()
        row = db.execute(
            "SELECT c.*,d.platform,d.public_jwk,d.wallet_id AS device_wallet_id FROM voip_native_proof_challenges c "
            "JOIN voip_native_devices d ON d.device_id=c.device_id "
            "WHERE c.challenge_id=? AND c.device_id=? AND c.purpose='push_token' AND d.state='active'",
            (challenge_id,device_id),
        ).fetchone()
        now = int(time.time())
        if not row or row["consumed_at"] is not None or row["expires_at"] < now or int(row["expires_at"]) != expires_at:
            return jsonify({"success": False, "error": "Native push token challenge is missing, expired or consumed"}), 409
        wallet_id = str(row["wallet_id"])
        if wallet_id != str(row["device_wallet_id"]):
            return jsonify({"success": False, "error": "Native push token challenge ownership mismatch"}), 409
        if row["provider"] != provider or row["token_hash"] != token_hash or not hmac.compare_digest(
            str(row["challenge_hash"]), hashlib.sha256(challenge.encode("ascii")).hexdigest()
        ):
            return jsonify({"success": False, "error": "Native push token challenge mismatch"}), 401
        if (row["platform"] == "android" and provider != "fcm") or (row["platform"] == "ios" and provider not in {"apns", "apns_voip"}):
            return jsonify({"success": False, "error": "Push provider does not match native platform"}), 400
        message = _native_push_token_message(wallet_id,device_id,challenge_id,challenge,expires_at,provider,token_hash)
        if not _verify_signature_bytes(json.loads(row["public_jwk"]),message,signature):
            return jsonify({"success": False, "error": "Native push token proof rejected"}), 401
        try:
            encrypted = _encrypt_native_push_token(token,device_id,provider)
        except Exception:
            return jsonify({"success": False, "error": "Call alerts are temporarily unavailable. Please try again later."}), 503
        try:
            db.execute("BEGIN IMMEDIATE")
            locked = db.execute("SELECT consumed_at,expires_at FROM voip_native_proof_challenges WHERE challenge_id=?",
                                (challenge_id,)).fetchone()
            if not locked or locked["consumed_at"] is not None or locked["expires_at"] < time.time():
                db.rollback()
                return jsonify({"success": False, "error": "Native push token challenge was already consumed"}), 409
            changed_device = db.execute("UPDATE voip_native_devices SET push_provider=?,push_token_ciphertext=?,push_token_hash=?,"
                                        "push_token_updated_at=?,updated_at=?,last_seen_at=? WHERE device_id=? AND wallet_id=? AND state='active'",
                                        (provider,encrypted,token_hash,time.time(),time.time(),time.time(),device_id,wallet_id)).rowcount
            changed_challenge = db.execute("UPDATE voip_native_proof_challenges SET consumed_at=? WHERE challenge_id=? AND consumed_at IS NULL",
                                           (time.time(),challenge_id)).rowcount
            if changed_device != 1 or changed_challenge != 1:
                db.rollback()
                return jsonify({"success": False, "error": "Native push token challenge lost its active device or one-use state"}), 409
            db.commit()
        except sqlite3.IntegrityError:
            db.rollback()
            return jsonify({"success": False, "error": "This push token is already associated with another active installation."}), 409
        except sqlite3.Error:
            db.rollback()
            return jsonify({"success": False, "error": "Could not register native push token"}), 500
        return jsonify({"success": True,"registered":True,"provider":provider,"token_hash":token_hash})

    @app.route("/api/voip/native/device/push-token/revoke", methods=["POST"])
    def voip_native_device_push_token_revoke():
        data = _body(); db = _db(); wallet_id = _auth(db, data)
        if not wallet_id:
            return jsonify({"success": False, "error": "Authentication failed"}), 401
        device_id = str(data.get("device_id") or "")
        if not _NATIVE_DEVICE_ID_RE.fullmatch(device_id):
            return jsonify({"success": False, "error": "Invalid native device identifier"}), 400
        db.execute("UPDATE voip_native_devices SET push_provider=NULL,push_token_ciphertext=NULL,push_token_hash=NULL,"
                   "push_token_updated_at=NULL,updated_at=? WHERE device_id=? AND wallet_id=? AND state='active'",
                   (time.time(),device_id,wallet_id))
        db.execute("UPDATE voip_native_proof_challenges SET consumed_at=? WHERE device_id=? AND purpose='push_token' AND consumed_at IS NULL",
                   (time.time(),device_id))
        db.commit()
        return jsonify({"success":True,"revoked":True})

    @app.route("/api/voip/native/device/receipt-challenge", methods=["POST"])
    def voip_native_device_receipt_challenge():
        data = _body(); db = _db(); wallet_id = _auth(db, data)
        if not wallet_id:
            return jsonify({"success": False, "error": "Authentication failed"}), 401
        device_id = str(data.get("device_id") or "")
        receipt_type = str(data.get("receipt_type") or "")
        object_id = str(data.get("object_id") or "")
        if not _NATIVE_DEVICE_ID_RE.fullmatch(device_id):
            return jsonify({"success":False,"error":"Invalid native device identifier"}),400
        rate_status = _native_endpoint_rate_status("receipt_challenge", limit=60)
        if rate_status != 200:
            return jsonify({"success":False,"error":"Native receipt-challenge service is busy or rate limited."}),rate_status
        device = db.execute("SELECT 1 FROM voip_native_devices WHERE device_id=? AND wallet_id=? AND state='active'",
                            (device_id,wallet_id)).fetchone()
        if not device:
            return jsonify({"success":False,"error":"Active native device not found"}),404
        if receipt_type not in _NATIVE_RECEIPT_TYPES or not re.fullmatch(r"[A-Za-z0-9_-]{12,96}",object_id):
            return jsonify({"success":False,"error":"Invalid native receipt context"}),400
        # object_id is a server-created push event ID, not a caller-selected
        # call ID. Bind receipts to an actual invitation addressed to this wallet.
        event = db.execute("SELECT event_id FROM voip_push_outbox WHERE event_id=? AND recipient_id=?",
                           (object_id,wallet_id)).fetchone()
        if not event:
            return jsonify({"success":False,"error":"Native receipt does not reference an invitation for this identity"}),404
        now=int(time.time()); expires_at=now+120; challenge_id=secrets.token_urlsafe(24); challenge=secrets.token_urlsafe(32)
        try:
            db.execute("INSERT INTO voip_native_proof_challenges(challenge_id,wallet_id,device_id,purpose,receipt_type,object_id,challenge_hash,created_at,expires_at) VALUES(?,?,?,'receipt',?,?,?,?,?)",
                       (challenge_id,wallet_id,device_id,receipt_type,object_id,hashlib.sha256(challenge.encode("ascii")).hexdigest(),now,expires_at))
            db.commit()
        except sqlite3.Error:
            db.rollback(); return jsonify({"success":False,"error":"Could not issue receipt challenge"}),500
        return jsonify({"success":True,"challenge_id":challenge_id,"challenge":challenge,"expires_at":expires_at,
                        "receipt_type":receipt_type,"object_id":object_id})

    @app.route("/api/voip/native/device/receipt", methods=["POST"])
    def voip_native_device_receipt():
        # A background native process cannot depend on the Voice private key or
        # a live WebView. The challenge was provisioned by the owner, paired
        # device, or future push dispatcher; the device key is the sole submitter proof.
        data = _body(); db = _db()
        if set(data.keys()) != {"device_id", "challenge_id", "challenge", "expires_at", "receipt_type", "object_id", "device_timestamp", "device_signature"}:
            return jsonify({"success":False,"error":"Native receipt request schema is invalid"}),400
        device_id = str(data.get("device_id") or ""); challenge_id = str(data.get("challenge_id") or "")
        challenge = str(data.get("challenge") or ""); signature = str(data.get("device_signature") or "")
        receipt_type = str(data.get("receipt_type") or ""); object_id = str(data.get("object_id") or "")
        expires_raw = data.get("expires_at")
        timestamp_raw = data.get("device_timestamp")
        if isinstance(expires_raw, bool) or not isinstance(expires_raw, int) or \
           isinstance(timestamp_raw, bool) or not isinstance(timestamp_raw, int):
            return jsonify({"success":False,"error":"Invalid native receipt timestamp or expiry"}),400
        try:
            expires_at = int(expires_raw); device_timestamp = int(timestamp_raw); challenge_bytes = _b64u_decode(challenge)
        except (TypeError,ValueError):
            return jsonify({"success":False,"error":"Invalid native receipt proof"}),400
        if not _NATIVE_DEVICE_ID_RE.fullmatch(device_id) or not _NATIVE_CHALLENGE_ID_RE.fullmatch(challenge_id) or len(challenge_bytes)!=32:
            return jsonify({"success":False,"error":"Invalid native receipt proof"}),400
        if receipt_type not in _NATIVE_RECEIPT_TYPES or not re.fullmatch(r"[A-Za-z0-9_-]{12,96}",object_id):
            return jsonify({"success":False,"error":"Invalid native receipt context"}),400
        rate_status = _native_endpoint_rate_status("receipt", limit=120)
        if rate_status != 200:
            return jsonify({"success":False,"error":"Native receipt service is busy or rate limited."}),rate_status
        now=int(time.time())
        if abs(now-device_timestamp)>120:
            return jsonify({"success":False,"error":"Native receipt timestamp is outside the accepted window"}),400
        row=db.execute("SELECT c.*,d.public_jwk,d.wallet_id AS device_wallet_id FROM voip_native_proof_challenges c JOIN voip_native_devices d ON d.device_id=c.device_id "
                       "WHERE c.challenge_id=? AND c.device_id=? AND c.purpose='receipt' AND d.state='active'",
                       (challenge_id,device_id)).fetchone()
        if not row or row["consumed_at"] is not None or row["expires_at"]<now or int(row["expires_at"])!=expires_at:
            return jsonify({"success":False,"error":"Native receipt challenge is missing, expired or consumed"}),409
        wallet_id = str(row["wallet_id"])
        if wallet_id != str(row["device_wallet_id"]):
            return jsonify({"success":False,"error":"Native receipt challenge ownership mismatch"}),409
        if row["receipt_type"]!=receipt_type or row["object_id"]!=object_id or not hmac.compare_digest(
            str(row["challenge_hash"]),hashlib.sha256(challenge.encode("ascii")).hexdigest()):
            return jsonify({"success":False,"error":"Native receipt challenge mismatch"}),401
        message=_native_receipt_message(wallet_id,device_id,challenge_id,challenge,expires_at,receipt_type,object_id,device_timestamp)
        if not _verify_signature_bytes(json.loads(row["public_jwk"]),message,signature):
            return jsonify({"success":False,"error":"Native receipt signature rejected"}),401
        receipt_id=secrets.token_urlsafe(18)
        try:
            db.execute("BEGIN IMMEDIATE")
            locked=db.execute("SELECT consumed_at,expires_at FROM voip_native_proof_challenges WHERE challenge_id=?",(challenge_id,)).fetchone()
            if not locked or locked["consumed_at"] is not None or locked["expires_at"]<time.time():
                db.rollback(); return jsonify({"success":False,"error":"Native receipt challenge was already consumed"}),409
            current_event = db.execute("SELECT 1 FROM voip_push_outbox WHERE event_id=? AND recipient_id=?",
                                       (object_id,wallet_id)).fetchone()
            if not current_event:
                db.rollback(); return jsonify({"success":False,"error":"Native invitation is no longer available for receipt recording"}),404
            db.execute("INSERT INTO voip_native_receipts(receipt_id,challenge_id,wallet_id,device_id,receipt_type,object_id,device_timestamp,received_at,signature_hash) VALUES(?,?,?,?,?,?,?,?,?)",
                       (receipt_id,challenge_id,wallet_id,device_id,receipt_type,object_id,device_timestamp,time.time(),hashlib.sha256(_b64u_decode(signature)).hexdigest()))
            changed = db.execute("UPDATE voip_native_proof_challenges SET consumed_at=? WHERE challenge_id=? AND consumed_at IS NULL",(time.time(),challenge_id)).rowcount
            if changed != 1:
                db.rollback(); return jsonify({"success":False,"error":"Native receipt challenge lost its one-use state"}),409
            db.commit()
        except sqlite3.IntegrityError:
            db.rollback(); return jsonify({"success":False,"error":"Native receipt replay rejected"}),409
        except sqlite3.Error:
            db.rollback(); return jsonify({"success":False,"error":"Could not record native receipt"}),500
        return jsonify({"success":True,"recorded":True,"receipt_id":receipt_id,
                        "semantic_limit":"Device-signed activity receipt only; not proof of acoustic output or human hearing."})

    @app.route("/api/voip/push/public-key", methods=["GET"])
    def voip_push_public_key():
        key = os.environ.get("NESS_VOIP_VAPID_PUBLIC_KEY", "").strip()
        configured = _push_transport_configured()
        return jsonify({"success": True, "supported": configured, "public_key": key if configured else None})

    @app.route("/api/voip/push/subscribe", methods=["POST"])
    def voip_push_subscribe():
        data = _body(); db = _db(); wallet_id = _auth(db, data)
        if not wallet_id:
            return jsonify({"success": False, "error": "Authentication failed"}), 401
        sub = data.get("subscription")
        if not isinstance(sub, dict):
            return jsonify({"success": False, "error": "Invalid push subscription"}), 400
        endpoint = str(sub.get("endpoint") or "")
        keys = sub.get("keys") if isinstance(sub.get("keys"), dict) else {}
        p256dh, auth_secret = str(keys.get("p256dh") or ""), str(keys.get("auth") or "")
        if len(endpoint) > 2048 or not _push_endpoint_is_allowed(endpoint) or not (32 <= len(p256dh) <= 200) or not (16 <= len(auth_secret) <= 100):
            return jsonify({"success": False, "error": "Unsupported or invalid browser push subscription"}), 400
        try:
            _b64u_decode(p256dh); _b64u_decode(auth_secret)
        except Exception:
            return jsonify({"success": False, "error": "Invalid subscription key encoding"}), 400
        rate_ok = _deps.get("_rate_ok"); rate_global = _deps.get("_rate_global")
        if rate_global and not rate_global("voip_push_subscribe", limit=240, window=60):
            return jsonify({"success": False, "error": "Notification service is busy."}), 503
        if rate_ok and not rate_ok(f"voip_push_subscribe:{wallet_id}", limit=8, window=3600):
            return jsonify({"success": False, "error": "Too many device registration changes. Try again later."}), 429
        storage_key = _push_storage_key()
        if not storage_key:
            return jsonify({"success": False, "error": "Call alerts are temporarily unavailable. Please try again later."}), 503
        try:
            encrypted_auth_secret = _encrypt_push_secret(auth_secret)
        except Exception:
            return jsonify({"success": False, "error": "Could not protect the browser subscription."}), 503
        now = time.time(); sub_id = secrets.token_urlsafe(18)
        try:
            db.execute("BEGIN IMMEDIATE")
            already_owned = db.execute("SELECT 1 FROM voip_push_subscriptions WHERE endpoint=? AND wallet_id=? AND revoked_at IS NULL", (endpoint,wallet_id)).fetchone()
            active_devices = int(db.execute("SELECT COUNT(*) FROM voip_push_subscriptions WHERE wallet_id=? AND revoked_at IS NULL", (wallet_id,)).fetchone()[0])
            if not already_owned and active_devices >= 8:
                db.rollback()
                return jsonify({"success": False, "error": "This identity already has the maximum of eight registered devices."}), 409
            db.execute("UPDATE voip_push_subscriptions SET revoked_at=? WHERE endpoint=? AND wallet_id<>? AND revoked_at IS NULL", (now,endpoint,wallet_id))
            db.execute("INSERT INTO voip_push_subscriptions(subscription_id,wallet_id,endpoint,p256dh,auth_secret,created_at,updated_at) VALUES(?,?,?,?,?,?,?) ON CONFLICT(endpoint) DO UPDATE SET wallet_id=excluded.wallet_id,p256dh=excluded.p256dh,auth_secret=excluded.auth_secret,updated_at=excluded.updated_at,revoked_at=NULL", (sub_id,wallet_id,endpoint,p256dh,encrypted_auth_secret,now,now))
            db.commit()
        except sqlite3.Error:
            db.rollback(); return jsonify({"success": False, "error": "Could not register this device"}), 500
        return jsonify({"success": True, "registered": True})

    @app.route("/api/voip/push/unsubscribe", methods=["POST"])
    def voip_push_unsubscribe():
        data = _body(); db = _db(); wallet_id = _auth(db, data)
        if not wallet_id: return jsonify({"success": False, "error": "Authentication failed"}), 401
        endpoint = str(data.get("endpoint") or "")
        db.execute("UPDATE voip_push_subscriptions SET revoked_at=?,updated_at=? WHERE wallet_id=? AND endpoint=? AND revoked_at IS NULL", (time.time(),time.time(),wallet_id,endpoint))
        db.commit()
        return jsonify({"success": True, "revoked": True})

    @app.route("/api/voip/push/status", methods=["POST"])
    def voip_push_status():
        data = _body(); db = _db(); wallet_id = _auth(db, data)
        if not wallet_id: return jsonify({"success": False, "error": "Authentication failed"}), 401
        rate_ok = _deps.get("_rate_ok"); rate_global = _deps.get("_rate_global")
        if rate_global and not rate_global("voip_push_status", limit=300, window=60):
            return jsonify({"success": False, "error": "Notification status service is busy."}), 503
        if rate_ok and not rate_ok(f"voip_push_status:{wallet_id}", limit=60, window=60):
            return jsonify({"success": False, "error": "Too many notification status checks."}), 429
        endpoint = str(data.get("endpoint") or "")
        if len(endpoint) > 2048:
            return jsonify({"success": False, "error": "Invalid subscription endpoint."}), 400
        count = int(db.execute("SELECT COUNT(*) FROM voip_push_subscriptions WHERE wallet_id=? AND revoked_at IS NULL", (wallet_id,)).fetchone()[0])
        endpoint_registered = False
        if endpoint:
            endpoint_registered = bool(db.execute(
                "SELECT 1 FROM voip_push_subscriptions WHERE wallet_id=? AND endpoint=? AND revoked_at IS NULL LIMIT 1",
                (wallet_id, endpoint)
            ).fetchone())
        return jsonify({"success": True, "registered": count > 0, "endpoint_registered": endpoint_registered,
                        "devices": count, "transport_configured": _push_transport_configured()})

    @app.route("/api/voip/push/test", methods=["POST"])
    def voip_push_test():
        """Send one real Web Push to this identity's exact current installation.

        This diagnostic does not create a call, write call history, fan out to
        other devices, or treat provider acceptance as proof of user-visible
        sound/vibration. The endpoint is matched against the signed identity's
        own active subscription before any network request is made.
        """
        data = _body()
        db = _db()
        wallet_id = _auth(db, data)
        if not wallet_id:
            return jsonify({"success": False, "error_code": "IDENTITY_AUTH_FAILED",
                            "error": "Unlock or restore your NESS Voice identity, then retry."}), 401

        rate_global = _deps.get("_rate_global")
        rate_ok = _deps.get("_rate_ok")
        if callable(rate_global) and not rate_global("voip_push_test", limit=120, window=60):
            return jsonify({"success": False, "error_code": "TEST_SERVICE_BUSY",
                            "error": "The background-alert test service is busy. Try again shortly."}), 503
        if callable(rate_ok) and not rate_ok(f"voip_push_test:{wallet_id}", limit=3, window=300):
            return jsonify({"success": False, "error_code": "TEST_RATE_LIMITED",
                            "error": "For safety, this identity can send only three background-alert tests every five minutes."}), 429

        endpoint = str(data.get("endpoint") or "")
        if not endpoint or len(endpoint) > 2048:
            return jsonify({"success": False, "error_code": "INVALID_SUBSCRIPTION_ENDPOINT",
                            "error": "The current installation has no valid browser push endpoint. Re-enable call notifications first."}), 400
        if not _push_endpoint_is_allowed(endpoint):
            return jsonify({"success": False, "error_code": "UNSUPPORTED_PUSH_ENDPOINT",
                            "error": "This browser's push provider is not supported by the server configuration."}), 400
        subscription = db.execute(
            "SELECT subscription_id,endpoint,p256dh,auth_secret FROM voip_push_subscriptions "
            "WHERE wallet_id=? AND endpoint=? AND revoked_at IS NULL LIMIT 1",
            (wallet_id, endpoint),
        ).fetchone()
        if not subscription:
            return jsonify({"success": False, "error_code": "PUSH_SUBSCRIPTION_NOT_REGISTERED",
                            "error": "This NESS SUITE installation is not linked to the active NESS Voice identity. Enable call notifications or complete device registration first."}), 409

        if not _push_transport_configured():
            return jsonify({"success": False, "error_code": "PUSH_TRANSPORT_NOT_READY",
                            "error": "The server's Web Push sender is not ready. Check VAPID configuration and the Web Push runtime on the server."}), 503

        private_key = os.environ.get("NESS_VOIP_VAPID_PRIVATE_KEY", "").strip()
        subject = os.environ.get("NESS_VOIP_VAPID_SUBJECT", "").strip()
        if not private_key or not subject:
            return jsonify({"success": False, "error_code": "PUSH_TRANSPORT_NOT_READY",
                            "error": "The server's Web Push signing configuration is incomplete."}), 503

        try:
            auth_secret = _decrypt_push_secret(subscription["auth_secret"])
        except Exception:
            return jsonify({"success": False, "error_code": "PUSH_SUBSCRIPTION_CREDENTIALS_INVALID",
                            "error": "The saved push credentials for this installation cannot be decrypted. Re-enable call notifications to register a fresh subscription."}), 503

        try:
            from pywebpush import webpush
        except Exception:
            return jsonify({"success": False, "error_code": "PUSH_SENDER_DEPENDENCY_MISSING",
                            "error": "The server is missing its Web Push sender dependency. Install the project's Web Push requirements and restart NESS SUITE."}), 503

        now = time.time()
        event_id = secrets.token_urlsafe(24)
        expires_at = now + 180
        try:
            db.execute("DELETE FROM voip_push_test_events WHERE created_at<?", (now - 7 * 86400,))
            db.execute(
                "INSERT INTO voip_push_test_events(event_id,wallet_id,subscription_id,provider_state,created_at,updated_at,expires_at) "
                "VALUES(?,?,?,'sending',?,?,?)",
                (event_id, wallet_id, subscription["subscription_id"], now, now, expires_at),
            )
            db.commit()
        except sqlite3.Error:
            db.rollback()
            return jsonify({"success": False, "error_code": "TEST_EVENT_PERSIST_FAILED",
                            "error": "The server could not create a secure background-alert test record."}), 503

        payload = {
            "type": "voip_test_alert",
            "event_id": event_id,
            "expires_at": int(expires_at),
        }
        try:
            response = webpush(
                subscription_info={
                    "endpoint": subscription["endpoint"],
                    "keys": {"p256dh": subscription["p256dh"], "auth": auth_secret},
                },
                data=_json(payload),
                vapid_private_key=private_key,
                vapid_claims={"sub": subject},
                headers={"Urgency": "high"},
                ttl=120,
                timeout=6,
            )
            provider_status = int(getattr(response, "status_code", 201) or 201)
            if not 200 <= provider_status < 300:
                raise RuntimeError(f"Push provider returned HTTP {provider_status}")
            db.execute(
                "UPDATE voip_push_test_events SET provider_state='accepted',provider_http_status=?,updated_at=? WHERE event_id=?",
                (provider_status, time.time(), event_id),
            )
            db.commit()
            return jsonify({"success": True, "event_id": event_id, "provider_accepted": True,
                            "provider_http_status": provider_status, "expires_at": int(expires_at)}), 202
        except Exception as exc:
            provider_response = getattr(exc, "response", None)
            provider_status = getattr(provider_response, "status_code", None)
            try:
                provider_status = int(provider_status) if provider_status is not None else None
            except (TypeError, ValueError):
                provider_status = None
            if provider_status in (404, 410):
                failure_code = "PUSH_SUBSCRIPTION_EXPIRED"
                db.execute(
                    "UPDATE voip_push_subscriptions SET revoked_at=?,updated_at=? WHERE subscription_id=? AND revoked_at IS NULL",
                    (time.time(), time.time(), subscription["subscription_id"]),
                )
                http_status = 410
                message = "The push provider reports that this installation's subscription has expired. Re-enable call notifications to register a fresh one."
            elif provider_status in (401, 403):
                failure_code = "PUSH_VAPID_AUTH_REJECTED"
                http_status = 502
                message = "The push provider rejected the server's VAPID credentials. Check that the public/private VAPID keys match and that the configured subject is valid."
            elif provider_status == 429:
                failure_code = "PUSH_PROVIDER_RATE_LIMITED"
                http_status = 429
                message = "The push provider is rate-limiting requests. Wait before trying another test."
            elif provider_status is not None and provider_status >= 500:
                failure_code = "PUSH_PROVIDER_UNAVAILABLE"
                http_status = 502
                message = "The push provider is temporarily unavailable. Retry when the network service recovers."
            elif isinstance(exc, (ValueError, TypeError)):
                failure_code = "PUSH_PAYLOAD_OR_SUBSCRIPTION_INVALID"
                http_status = 422
                message = "The provider rejected the subscription or test payload. Re-enable call notifications to refresh this installation's subscription."
            else:
                failure_code = "PUSH_PROVIDER_REQUEST_FAILED"
                http_status = 502
                message = "The server could not complete the request to the push provider. Check server connectivity and Web Push logs."
            # Keep an operator-visible diagnostic without logging the endpoint,
            # subscription keys, VAPID material, request payload, or exception text.
            logger = getattr(app, "logger", None)
            if logger is not None and callable(getattr(logger, "warning", None)):
                logger.warning(
                    "NESS Voice background-push test failed: code=%s provider_http_status=%s exception_type=%s",
                    failure_code, provider_status, type(exc).__name__,
                )
            db.execute(
                "UPDATE voip_push_test_events SET provider_state='rejected',provider_http_status=?,failure_code=?,updated_at=? WHERE event_id=?",
                (provider_status, failure_code, time.time(), event_id),
            )
            db.commit()
            return jsonify({"success": False, "error_code": failure_code, "error": message,
                            "provider_http_status": provider_status}), http_status

    @app.route("/api/voip/push/test/latest", methods=["POST"])
    def voip_push_test_latest():
        """Restore the latest background-alert test for this exact subscription.

        Results are scoped to the authenticated NESS Voice identity and active
        subscription endpoint. This is durable diagnostic history, not proof of
        audible or haptic output.
        """
        data = _body(); db = _db(); wallet_id = _auth(db, data)
        if not wallet_id:
            return jsonify({"success": False, "error_code": "IDENTITY_AUTH_FAILED",
                            "error": "Unlock or restore your NESS Voice identity to view this installation's last alert check."}), 401
        endpoint = str(data.get("endpoint") or "")
        if not endpoint or len(endpoint) > 2048 or not _push_endpoint_is_allowed(endpoint):
            return jsonify({"success": False, "error_code": "INVALID_SUBSCRIPTION_ENDPOINT",
                            "error": "This installation's notification link could not be identified. Re-enable call notifications and try again."}), 400
        rate_ok = _deps.get("_rate_ok")
        if callable(rate_ok) and not rate_ok(f"voip_push_test_latest:{wallet_id}", limit=30, window=60):
            return jsonify({"success": False, "error_code": "TEST_STATUS_RATE_LIMITED",
                            "error": "The alert-check history is being requested too often. Try again shortly."}), 429
        subscription = db.execute(
            "SELECT subscription_id FROM voip_push_subscriptions "
            "WHERE wallet_id=? AND endpoint=? AND revoked_at IS NULL LIMIT 1",
            (wallet_id, endpoint),
        ).fetchone()
        if not subscription:
            return jsonify({"success": True, "found": False, "state": "not_registered"})
        event = db.execute(
            "SELECT event_id,provider_state,provider_http_status,failure_code,client_receipt,created_at,updated_at,expires_at "
            "FROM voip_push_test_events WHERE wallet_id=? AND subscription_id=? "
            "ORDER BY created_at DESC,rowid DESC LIMIT 1",
            (wallet_id, subscription["subscription_id"]),
        ).fetchone()
        if not event:
            return jsonify({"success": True, "found": False, "state": "not_tested"})
        now = time.time()
        if event["client_receipt"] == "posted":
            state = "received"
        elif event["client_receipt"] == "failed":
            state = "display_failed"
        elif event["provider_state"] == "rejected":
            state = "rejected"
        elif event["provider_state"] == "sending":
            state = "sending"
        elif float(event["expires_at"]) <= now:
            state = "no_receipt"
        else:
            state = "awaiting_receipt"
        return jsonify({
            "success": True, "found": True, "state": state,
            "event_id": event["event_id"], "created_at": float(event["created_at"]),
            "updated_at": float(event["updated_at"]),
            "provider_http_status": event["provider_http_status"],
            "failure_code": event["failure_code"],
            "client_receipt": event["client_receipt"],
        })

    @app.route("/api/voip/push/test/status", methods=["POST"])
    def voip_push_test_status():
        data = _body(); db = _db(); wallet_id = _auth(db, data)
        if not wallet_id:
            return jsonify({"success": False, "error_code": "IDENTITY_AUTH_FAILED", "error": "Identity authentication failed."}), 401
        event_id = str(data.get("event_id") or "")
        if not re.fullmatch(r"[A-Za-z0-9_-]{20,100}", event_id):
            return jsonify({"success": False, "error_code": "INVALID_TEST_EVENT", "error": "Invalid test event identifier."}), 400
        rate_ok = _deps.get("_rate_ok")
        if callable(rate_ok) and not rate_ok(f"voip_push_test_status:{wallet_id}", limit=30, window=60):
            return jsonify({"success": False, "error_code": "TEST_STATUS_RATE_LIMITED", "error": "Too many test status checks. Try again shortly."}), 429
        event = db.execute(
            "SELECT provider_state,provider_http_status,failure_code,client_receipt,created_at,expires_at "
            "FROM voip_push_test_events WHERE event_id=? AND wallet_id=?",
            (event_id, wallet_id),
        ).fetchone()
        if not event:
            return jsonify({"success": False, "error_code": "TEST_EVENT_NOT_FOUND", "error": "Background-alert test event was not found."}), 404
        if time.time() > float(event["expires_at"]):
            return jsonify({"success": True, "state": "expired", "provider_accepted": event["provider_state"] == "accepted",
                            "client_receipt": event["client_receipt"], "provider_http_status": event["provider_http_status"]})
        return jsonify({"success": True, "state": event["provider_state"],
                        "provider_accepted": event["provider_state"] == "accepted",
                        "client_receipt": event["client_receipt"],
                        "provider_http_status": event["provider_http_status"],
                        "failure_code": event["failure_code"]})

    @app.route("/api/voip/push/test/receipt", methods=["POST"])
    def voip_push_test_receipt():
        data = _body()
        event_id = str(data.get("event_id") or "")
        stage = str(data.get("stage") or "")
        if (not re.fullmatch(r"[A-Za-z0-9_-]{20,100}", event_id)
                or stage not in ("posted", "failed")):
            return jsonify({"success": False, "error_code": "INVALID_TEST_RECEIPT", "error": "Invalid background-alert receipt."}), 400
        rate_global = _deps.get("_rate_global")
        if callable(rate_global) and not rate_global("voip_push_test_receipt", limit=600, window=60):
            return jsonify({"success": False, "error_code": "TEST_RECEIPT_RATE_LIMITED", "error": "Test diagnostics are temporarily busy."}), 429
        db = _db(); now = time.time()
        changed = db.execute(
            "UPDATE voip_push_test_events SET client_receipt=COALESCE(client_receipt,?),updated_at=? "
            "WHERE event_id=? AND expires_at>?",
            (stage, now, event_id, now),
        ).rowcount
        db.commit()
        if not changed:
            return jsonify({"success": False, "error_code": "TEST_EVENT_EXPIRED", "error": "The background-alert test event is unknown or has expired."}), 410
        return jsonify({"success": True, "recorded": True})

    @app.route("/api/voip/push/client-receipt", methods=["POST"])
    def voip_push_client_receipt():
        """Accept minimal SW execution receipts using the unguessable push event ID.

        Receipts are telemetry only. They cannot accept/decline calls, change call
        state, or prove that Android displayed a notification or emitted sound.
        """
        data = _body()
        event_id = str(data.get("event_id") or "")
        stage = str(data.get("stage") or "")
        source = str(data.get("source") or "push")
        alert_seq_raw = data.get("alert_seq", 0)
        if isinstance(alert_seq_raw, bool) or not isinstance(alert_seq_raw, int):
            return jsonify({"success": False, "error": "Invalid alert sequence."}), 400
        alert_seq = alert_seq_raw
        allowed = {
            "push": {"push_received", "notification_posted", "notification_failed", "duplicate_suppressed", "foreground_suppressed"},
            "page_handoff": {"handoff_received", "handoff_notification_posted", "handoff_notification_failed"},
        }
        if (not re.fullmatch(r"[A-Za-z0-9_-]{20,100}", event_id)
                or source not in allowed or stage not in allowed[source]
                or not 0 <= alert_seq <= 14):
            return jsonify({"success": False, "error": "Invalid push receipt."}), 400
        rate_global = _deps.get("_rate_global")
        if callable(rate_global) and not rate_global("voip_push_client_receipt", limit=3600, window=60):
            return jsonify({"success": False, "error": "Push diagnostics are temporarily busy."}), 429
        db = _db()
        row = db.execute("SELECT expires_at FROM voip_push_outbox WHERE event_id=?", (event_id,)).fetchone()
        if not row:
            return jsonify({"success": False, "error": "Push event not found."}), 404
        now = time.time()
        if now > float(row["expires_at"]) + 120:
            return jsonify({"success": False, "error": "Push event has expired."}), 410
        db.execute(
            "INSERT OR IGNORE INTO voip_push_client_receipts(event_id,alert_seq,source,stage,created_at) VALUES(?,?,?,?,?)",
            (event_id, alert_seq, source, stage, now),
        )
        db.commit()
        return jsonify({"success": True, "recorded": True})

    @app.route("/service-worker.js", methods=["GET"])
    def voip_service_worker():
        response = app.response_class(_deps["read_service_worker"](), mimetype="application/javascript") if _deps.get("read_service_worker") else app.response_class("/* service worker unavailable */", mimetype="application/javascript")
        response.headers["Service-Worker-Allowed"] = "/"
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.route("/manifest.webmanifest", methods=["GET"])
    def voip_manifest():
        if not _deps.get("read_manifest"):
            return "", 404
        response = app.response_class(
            _deps["read_manifest"](),
            mimetype="application/manifest+json",
        )
        # Installed browsers must be able to observe changes to start_url after
        # deployment. The service worker has its own stricter cache policy.
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.route("/api/voip/config", methods=["GET"])
    def voip_config():
        turn_configured = _turn_privacy_configured()
        sales_enabled = _voip_sales_enabled()
        prepaid_required = _voip_prepaid_required()
        ip_masking = _voip_ip_masking_policy()
        group_calls = _voip_group_call_policy()
        # TURN is never silently forced for all users. Relay-only ICE is a
        # per-call paid choice and is enforced from the immutable call row.
        return jsonify({"success": True, "packages": _package_catalog(), "sales_enabled": sales_enabled,
                        "prepaid_required": prepaid_required,
                        "ice_transport_policy": "all",
                        "turn_configured": turn_configured,
                        "ip_masking": ip_masking,
                        "group_calls": group_calls,
                        "security": {"media": "WebRTC DTLS-SRTP", "signaling": "signed identity-bound SDP",
                                     "post_quantum": False,
                                     "ip_privacy_topology": "crossed_split_tls_v2" if turn_configured else "not_qualified",
                                     "note": "Each participant enters one independent operator and is relayed by the other operator; public IP candidates are not disclosed to the call partner. ISP, NESS HTTPS edge and timing-correlation visibility are outside this guarantee."}})

    @app.route("/api/voip/ice", methods=["POST"])
    def voip_ice_credentials():
        data = _body(); db = _db(); wallet_id = _auth(db, data)
        if not wallet_id:
            return jsonify({"success": False, "error": "Authentication failed"}), 401
        rate_ok = _deps.get("_rate_ok"); rate_key = _deps.get("_rate_key")
        if rate_ok and rate_key and not rate_ok(rate_key(f"voip_ice:{wallet_id}"), limit=12, window=60):
            return jsonify({"success": False, "error": "TURN credential request rate limit reached."}), 429
        call_id = str(data.get("call_id") or "").strip()
        if not call_id:
            # Bootstrap gets STUN only. No reusable TURN credential is exposed
            # before an accepted call exists.
            return jsonify({"success": True, "privacy_mode": "direct",
                            "ice_transport_policy": "all", "ice_servers": _ice_servers(wallet_id)})
        device_id = _device_for_request(data)
        tab_id = _tab_for_request(data)
        call = db.execute("SELECT * FROM voip_calls WHERE call_id=?", (call_id,)).fetchone()
        if not call or not _is_member(call, wallet_id) or call["state"] not in ("accepted", "connected"):
            return jsonify({"success": False, "error": "An accepted call is required for call-scoped ICE credentials."}), 404
        if not _require_call_device(call, wallet_id, device_id, tab_id):
            return jsonify({"success": False, "error": "This call is controlled by another registered device or tab."}), 409
        privacy_mode = str(call["privacy_mode"] or "direct")
        if privacy_mode != "relay":
            return jsonify({"success": True, "privacy_mode": "direct", "ice_transport_policy": "all",
                            "ice_servers": _ice_servers(wallet_id)})

        if not _voip_ip_masking_policy().get("relay_path_ready"):
            return jsonify({"success": False, "error": "The crossed IP privacy relay is not qualified. The call cannot fall back to direct media."}), 503
        privacy_route = _voip_privacy_route_for_member(call, wallet_id)
        if not privacy_route:
            return jsonify({"success": False, "error": "The crossed privacy route is no longer qualified; direct fallback is forbidden."}), 503
        peer_privacy_route = next((route for route in _voip_privacy_relay_routes()
                                   if route["operator_id"] == privacy_route["egress_operator_id"]), None)
        if not peer_privacy_route:
            return jsonify({"success": False, "error": "The opposite relay route is unavailable; direct fallback is forbidden."}), 503
        configured_credential_ttl = _voip_turn_credential_ttl()
        configured_renew_before = _voip_turn_credential_renew_before(configured_credential_ttl)
        if configured_credential_ttl is None or configured_renew_before is None:
            return jsonify({"success": False, "error": "TURN credential lease policy is invalid; relay credentials were not issued."}), 503

        # BEGIN IMMEDIATE makes lease creation/renewal one stable generation per
        # call member. Repeated /ice requests now return the exact same TURN
        # username until the renewal window, preventing timestamp-based quota
        # bucket multiplication against Coturn user-quota.
        db.execute("BEGIN IMMEDIATE")
        call = db.execute("SELECT * FROM voip_calls WHERE call_id=?", (call_id,)).fetchone()
        if (not call or not _is_member(call, wallet_id)
                or call["state"] not in ("accepted", "connected")
                or str(call["privacy_mode"] or "direct") != "relay"):
            db.rollback()
            return jsonify({"success": False, "error": "The accepted relay call is no longer active."}), 404
        if not _require_call_device(call, wallet_id, device_id, tab_id):
            db.rollback()
            return jsonify({"success": False, "error": "This call is controlled by another registered device or tab."}), 409
        now_epoch = int(time.time())
        now_mono = time.time()
        subscription_id = str(call["privacy_subscription_id"] or "")
        subscription_expires_at = float(call["privacy_subscription_expires_at"] or 0)
        active_subscription = _active_ipmask_subscription(db, str(call["caller_id"]), now_mono)
        if (not subscription_id or subscription_expires_at <= now_mono or not active_subscription
                or not hmac.compare_digest(str(active_subscription["subscription_id"]), subscription_id)
                or abs(float(active_subscription["expires_at"]) - subscription_expires_at) > 0.001):
            db.rollback()
            return jsonify({"success": False, "error_code": "IP_PRIVACY_SUBSCRIPTION_EXPIRED",
                            "error": "The monthly IP Privacy subscription is no longer active."}), 403
        subscription_expiry_epoch = int(subscription_expires_at)
        remaining_subscription_sec = subscription_expiry_epoch - now_epoch
        if remaining_subscription_sec < 1:
            db.rollback()
            return jsonify({"success": False, "error_code": "IP_PRIVACY_SUBSCRIPTION_EXPIRED",
                            "error": "The monthly IP Privacy subscription has expired."}), 403
        credential_ttl = min(int(configured_credential_ttl), remaining_subscription_sec)
        # Shorten the final lease to the exact subscription boundary. When that
        # lease reaches the entitlement expiry it is marked non-renewable; the
        # client ends the call at that boundary without requesting credentials
        # that would outlive the paid subscription.
        renew_before = min(int(configured_renew_before), max(30, credential_ttl // 2))
        lease = db.execute(
            "SELECT * FROM voip_turn_credential_leases WHERE call_id=? AND wallet_id=?",
            (call_id, wallet_id),
        ).fetchone()
        if lease is None:
            if remaining_subscription_sec < 60:
                db.rollback()
                return jsonify({"success": False, "error_code": "IP_PRIVACY_SUBSCRIPTION_EXPIRING",
                                "error": "The monthly IP Privacy subscription is too close to expiry to start a protected call."}), 403
            expiry = min(now_epoch + credential_ttl, subscription_expiry_epoch)
            generation = 1
            opaque_tag = secrets.token_hex(24)
            db.execute(
                "INSERT INTO voip_turn_credential_leases(call_id,wallet_id,device_id,tab_id,generation,expires_at,issued_at,updated_at,opaque_tag,route_operator_id) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (call_id, wallet_id, device_id, tab_id, generation, expiry, now_mono, now_mono, opaque_tag,
                 privacy_route["operator_id"]),
            )
            lease_event = "turn_credentials_issued"
        else:
            if (not hmac.compare_digest(str(lease["device_id"]), str(device_id))
                    or not hmac.compare_digest(str(lease["tab_id"]), str(tab_id))):
                db.rollback()
                return jsonify({"success": False, "error": "TURN credentials are bound to another device or tab."}), 409
            if not hmac.compare_digest(str(lease["route_operator_id"] or ""), str(privacy_route["operator_id"])):
                db.rollback()
                return jsonify({"success": False, "error": "The call's TURN route changed; reconnect to preserve privacy."}), 409
            expiry = int(lease["expires_at"])
            generation = int(lease["generation"])
            opaque_tag = str(lease["opaque_tag"] or "")
            if expiry > subscription_expiry_epoch:
                db.rollback()
                return jsonify({"success": False, "error_code": "IP_PRIVACY_LEASE_EXCEEDS_ENTITLEMENT",
                                "error": "The existing TURN lease exceeds the paid subscription boundary."}), 409
            if expiry <= now_epoch + renew_before and expiry < subscription_expiry_epoch:
                next_expiry = min(now_epoch + int(configured_credential_ttl), subscription_expiry_epoch)
                next_generation = generation + 1
                next_opaque_tag = secrets.token_hex(24)
                if next_expiry <= expiry:
                    db.rollback()
                    return jsonify({"success": False, "error": "The subscription does not permit a safe TURN credential renewal."}), 403
                changed = db.execute(
                    "UPDATE voip_turn_credential_leases SET generation=?,expires_at=?,issued_at=?,updated_at=?,opaque_tag=? "
                    "WHERE call_id=? AND wallet_id=? AND generation=? AND expires_at=?",
                    (next_generation, next_expiry, now_mono, now_mono, next_opaque_tag, call_id, wallet_id, generation, expiry),
                ).rowcount
                if changed != 1:
                    db.rollback()
                    return jsonify({"success": False, "error": "TURN credential lease changed concurrently; retry safely."}), 409
                expiry, generation, opaque_tag = next_expiry, next_generation, next_opaque_tag
                lease_event = "turn_credentials_renewed"
            else:
                lease_event = None
        if lease_event:
            _record_call_event(db, call_id, lease_event, call["state"], call["state"], wallet_id,
                               {"generation": generation, "expires_at": expiry,
                                "credential_ttl_sec": credential_ttl})
        servers = _ice_servers(wallet_id, call_id, allow_turn=True, credential_expires_at=expiry,
                               opaque_tag=opaque_tag, privacy_route=privacy_route)
        has_turn = any(any(str(url).lower().startswith(("turn:", "turns:")) for url in (item.get("urls") if isinstance(item.get("urls"), list) else [item.get("urls")])) for item in servers)
        if not has_turn:
            db.rollback()
            return jsonify({"success": False, "error": "TURN credentials could not be generated."}), 503
        credential_renewable = bool(int(expiry) < int(subscription_expiry_epoch))
        db.commit()
        return jsonify({"success": True, "privacy_mode": "relay", "ice_transport_policy": "relay",
                        "billing_payer": "monthly_subscription", "billing_credit_seconds_per_minute": 0,
                        "turn_credential_expires_at": expiry,
                        "turn_credential_generation": generation,
                        "turn_credential_renew_before_sec": renew_before,
                        "turn_credential_renewable": credential_renewable,
                        "expected_local_relay_ips": list(privacy_route["egress_relay_ips"]),
                        "expected_remote_relay_ips": list(peer_privacy_route["egress_relay_ips"]),
                        "ice_servers": servers})

    @app.route("/api/voip/identity", methods=["POST"])
    def voip_identity_register():
        data = _body()
        rate_global = _deps.get("_rate_global")
        rate_ok = _deps.get("_rate_ok")
        rate_key = _deps.get("_rate_key")
        if rate_global and not rate_global("voip_identity", limit=180, window=60):
            return jsonify({"success": False, "error": "Identity service busy"}), 503
        if rate_ok and rate_key and not rate_ok(rate_key("voip_identity"), limit=12, window=60):
            return jsonify({"success": False, "error": "Too many identity registrations"}), 429
        try:
            pub = _canonical_public_jwk(data.get("public_jwk"))
            wallet_id = str(data.get("wallet_id") or "")
            proof_nonce = str(data.get("proof_nonce") or "")
            proof = str(data.get("proof") or "")
            if not _WALLET_RE.fullmatch(wallet_id) or wallet_id_for_jwk(pub) != wallet_id:
                return jsonify({"success": False, "error": "Identity fingerprint mismatch"}), 400
            if not (16 <= len(proof_nonce) <= 80):
                return jsonify({"success": False, "error": "Invalid proof"}), 400
            proof_payload = {"wallet_id": wallet_id, "public_jwk": pub, "proof_nonce": proof_nonce,
                             "purpose": "NESS-VOICE-IDENTITY-REGISTRATION-v1"}
            if not _verify_signature(pub, proof_payload, proof):
                return jsonify({"success": False, "error": "Identity proof rejected"}), 401
        except Exception as exc:
            return jsonify({"success": False, "error": "Invalid identity key"}), 400
        db = _db()
        now = _iso()
        try:
            existing = db.execute("SELECT public_jwk FROM voip_identities WHERE wallet_id = ?", (wallet_id,)).fetchone()
            if existing and json.loads(existing["public_jwk"]) != pub:
                return jsonify({"success": False, "error": "Identity conflict"}), 409
            db.execute(
                "INSERT OR IGNORE INTO voip_identities(wallet_id,public_jwk,fingerprint,created_at,last_seen) VALUES (?,?,?,?,?)",
                (wallet_id, _json(pub), fingerprint_for_jwk(pub), now, now),
            )
            db.execute(
                "INSERT OR IGNORE INTO voip_wallets(wallet_id,balance_seconds,reserved_seconds,created_at,updated_at) VALUES (?,0,0,?,?)",
                (wallet_id, now, now),
            )
            db.commit()
        except sqlite3.Error:
            db.rollback()
            return jsonify({"success": False, "error": "Identity registration failed"}), 500
        return jsonify({"success": True, "wallet_id": wallet_id, "fingerprint": fingerprint_for_jwk(pub)})

    @app.route("/api/voip/wallet", methods=["POST"])
    def voip_wallet():
        data = _body(); db = _db(); wallet_id = _auth(db, data)
        if not wallet_id:
            return jsonify({"success": False, "error": "Authentication failed"}), 401
        wallet = db.execute("SELECT balance_seconds,reserved_seconds,fractional_millis,version FROM voip_wallets WHERE wallet_id = ?", (wallet_id,)).fetchone()
        if not wallet:
            return jsonify({"success": False, "error": "Wallet not found"}), 404
        totals = db.execute("SELECT COALESCE(SUM(delta_available),0),COALESCE(SUM(delta_reserved),0),"
                            "COALESCE(SUM(CASE WHEN event_type='PURCHASE' THEN seconds ELSE 0 END),0),"
                            "COALESCE(SUM(CASE WHEN event_type='CONSUMPTION' THEN seconds ELSE 0 END),0),"
                            "COALESCE(SUM(elapsed_millis),0) "
                            "FROM voip_ledger WHERE wallet_id=?", (wallet_id,)).fetchone()
        expected_fraction = int(totals[4]) - int(totals[3]) * 1000
        if (int(totals[0]) != int(wallet["balance_seconds"]) or
                int(totals[1]) != int(wallet["reserved_seconds"]) or
                expected_fraction != int(wallet["fractional_millis"]) or
                not 0 <= expected_fraction < 1000):
            print(f"[VOIP] wallet ledger invariant failed for {wallet_id}")
            return jsonify({"success": False, "error": "Wallet audit mismatch. Spending is temporarily locked."}), 503
        purchased, consumed = int(totals[2]), int(totals[3])
        return jsonify({"success": True, "wallet": {"wallet_id": wallet_id,
            "balance_seconds": int(wallet["balance_seconds"]), "reserved_seconds": int(wallet["reserved_seconds"]),
            "fractional_millis": int(wallet["fractional_millis"]),
            "purchased_seconds": int(purchased), "consumed_seconds": int(consumed), "version": int(wallet["version"])}})

    @app.route("/api/voip/payment-intent", methods=["POST"])
    def voip_payment_intent():
        data = _body(); db = _db(); wallet_id = _auth(db, data)
        if not wallet_id:
            return jsonify({"success": False, "error": "Authentication failed"}), 401
        if not _voip_sales_enabled():
            return jsonify({"success": False, "error": "Voice credit sales are locked in this build. A unique, chain-verified deposit address must be bound to each intent and anonymous Voice wallet before purchases can open."}), 503
        rate_ok = _deps.get("_rate_ok"); rate_key = _deps.get("_rate_key")
        if rate_ok and rate_key and not rate_ok(rate_key("voip_purchase_intent"), limit=10, window=60):
            return jsonify({"success": False, "error": "Too many purchase attempts"}), 429
        package_id = str(data.get("package_id") or "")
        checkout_key = str(data.get("checkout_key") or "").strip()
        if not checkout_key or len(checkout_key) < 32 or len(checkout_key) > 128:
            return jsonify({"success": False, "error": "checkout_key_required"}), 400
        package = next((p for p in _package_catalog() if p["id"] == package_id and p["available"]), None)
        if not package:
            return jsonify({"success": False, "error": "Package is not configured for sale"}), 400
        checkout_owner = f"voip:{wallet_id}"
        plan = package_id
        try:
            # Resume the immutable amount/address first; a changed market quote
            # must never strand a previously created wallet purchase.
            created_intent = find_payment_checkout(
                db, product="voip", plan=plan,
                checkout_key=checkout_key, checkout_owner=checkout_owner,
            )
            if created_intent is None:
                from catalog_pricing import quote_catalog_item
                pricing_snapshot = quote_catalog_item("voip", package_id)
                now = _now(); expires = now + timedelta(minutes=15)
                created_intent = persist_payment_intent(
                    db, intent_id=secrets.token_urlsafe(24), product="voip", plan=plan,
                    amount_nch=int(pricing_snapshot["settlement_amount"]),
                    created_at=now.isoformat(), expires_at=expires.isoformat(), commit=False,
                    checkout_key=checkout_key, checkout_owner=checkout_owner,
                    pricing_snapshot=pricing_snapshot,
                )
                db.execute("""INSERT INTO voip_payment_intents
                    (intent_id,wallet_id,package_id,credited_seconds,amount_nch,status,created_at,expires_at)
                    VALUES (?,?,?,?,?,'pending',?,?)""",
                    (created_intent["intent_id"], wallet_id, package_id, int(package["seconds"]),
                     int(created_intent["amount_nch"]), now.isoformat(), expires.isoformat()))
                db.commit()
            else:
                existing_voice = db.execute(
                    "SELECT * FROM voip_payment_intents WHERE intent_id=?", (created_intent["intent_id"],)
                ).fetchone()
                if (not existing_voice or existing_voice["wallet_id"] != wallet_id
                        or existing_voice["package_id"] != package_id
                        or int(existing_voice["amount_nch"]) != int(created_intent["amount_nch"])):
                    return jsonify({"success": False, "error": "Payment checkout binding conflict"}), 409
        except Exception as exc:
            db.rollback()
            if isinstance(exc, PaymentIntentError):
                payload, status = payment_intent_failure_response("voip_checkout", exc)
                return jsonify(payload), status
            from catalog_pricing import CatalogPricingError
            if isinstance(exc, CatalogPricingError):
                return jsonify({"success": False, "error": exc.code, "message": str(exc)}), 503
            return jsonify({"success": False, "error": "payment_unavailable", "message": "Voice pricing is temporarily unavailable."}), 503
        # Repeated requests return the original immutable intent binding.
        intent_id = created_intent["intent_id"]
        expires_value = created_intent["expires_at"]
        amount_value = int(created_intent["amount_nch"])
        address_value = created_intent["pay_address"]
        return jsonify({"success": True, "intent_id": intent_id, "amount_nch": amount_value,
                        "pay_address": address_value, "expires_at": expires_value,
                        "package": package, "address_source": created_intent.get("address_source", "unknown"),
                        "recoverable_after_expiry": created_intent.get("address_source") == "xpub",
                        "status": created_intent.get("status", "pending"),
                        "resumed": bool(created_intent.get("resumed", False))})

    @app.route("/api/voip/payment-verify", methods=["POST"])
    def voip_payment_verify():
        if not callable(_deps.get("_record_payment_address_credit")):
            return jsonify({"success": False, "error": "Payment address credit ledger unavailable. Keep the same TXID; do not pay again."}), 503
        data = _body(); db = _db(); wallet_id = _auth(db, data)
        if not wallet_id:
            return jsonify({"success": False, "error": "Authentication failed"}), 401
        if not _voip_sales_enabled():
            return jsonify({"success": False, "error": "Voice payment verification is locked until unique per-intent payment binding is enabled."}), 503
        intent_id = str(data.get("intent_id") or "")
        tx_hash = _deps["_normalize_txid"](str(data.get("tx_hash") or ""))
        if not _deps["_is_plausible_txid"](tx_hash):
            return jsonify({"success": False, "error": "Invalid transaction hash"}), 400
        intent = db.execute("""SELECT v.*,p.status AS core_status,p.expires_at AS core_expires,
            p.product AS suite_product,p.plan AS suite_plan,p.amount_nch AS suite_amount_nch,
            p.pay_address AS suite_pay_address,p.address_source AS suite_address_source,
            p.wallet_id AS suite_wallet_id,p.derivation_branch AS suite_derivation_branch,
            p.derivation_index AS suite_derivation_index,p.tx_hash AS suite_tx_hash,
            p.created_at AS suite_created_at,p.chain_genesis_hash AS suite_chain_genesis_hash
            FROM voip_payment_intents v JOIN payment_intents p ON p.intent_id=v.intent_id
            WHERE v.intent_id=? AND v.wallet_id=? AND p.product='voip'""", (intent_id,wallet_id)).fetchone()
        if not intent:
            return jsonify({"success": False, "error": "Payment intent not found"}), 404
        if intent["status"] == "paid":
            if str(intent["tx_hash"] or "").lower() != tx_hash.lower():
                return jsonify({"success": False, "error": "Payment intent was settled by a different transaction."}), 409
            if not _voip_paid_settlement_consistent(db, intent, tx_hash):
                return jsonify({
                    "success": False,
                    "error": "voice_payment_settlement_integrity_mismatch",
                    "message": "This Voice purchase is marked paid, but its permanent address receipt and wallet purchase ledger do not agree. Do not pay again; contact support with the same transaction hash.",
                    "recovery_required": True,
                    "txid": tx_hash,
                }), 503
            return jsonify({"success": True, "already_paid": True,
                            "credited_seconds": int(intent["credited_seconds"]),
                            "receipt_verified": True, "wallet_ledger_verified": True})
        suite_intent = {
            "intent_id": intent_id, "product": intent["suite_product"],
            "plan": intent["suite_plan"], "amount_nch": intent["suite_amount_nch"],
            "pay_address": intent["suite_pay_address"], "status": intent["core_status"],
            "tx_hash": intent["suite_tx_hash"], "created_at": intent["suite_created_at"],
            "expires_at": intent["core_expires"], "address_source": intent["suite_address_source"],
            "wallet_id": intent["suite_wallet_id"],
            "derivation_branch": intent["suite_derivation_branch"],
            "derivation_index": intent["suite_derivation_index"],
            "chain_genesis_hash": intent["suite_chain_genesis_hash"],
        }
        policy = _deps.get("_payment_intent_verification_policy")
        allowed, late_xpub = policy(db, suite_intent, product="voip") if policy else (payment_intent_can_be_verified(intent, now=_now()), False)
        if intent["status"] not in ("pending", "expired") or not allowed:
            return jsonify({"success": False, "error": "Payment intent expired or is not safely recoverable"}), 410
        if _deps["_tx_already_used"](db, tx_hash, product="voip", intent_id=intent_id):
            return jsonify({"success": False, "error": "Transaction already used"}), 409
        try:
            chain = _deps["verify_nch_payment_on_chain"](
                tx_hash, expected_address=intent["pay_address"],
                min_hours=int(intent["amount_nch"]), exact_amount=True,
                not_before=intent["suite_created_at"],
                expected_chain_genesis_hash=intent["suite_chain_genesis_hash"],
                allow_late_xpub_recovery=late_xpub)
        except _deps["ExplorerUnavailable"] as exc:
            return jsonify(_deps["_explorer_unavailable_payload"](exc)), 503
        except _deps["PaymentVerificationError"] as exc:
            return jsonify(public_payment_verification_error(exc)), getattr(exc, "http_status", 400) or 400
        except Exception as exc:
            print(f"[VOIP] payment verification error: {exc}")
            return jsonify({"success": False, "error": "Payment verification failed"}), 500
        try:
            persist_credit = _deps.get("_persist_verified_payment_address_credit")
            if not callable(persist_credit):
                raise RuntimeError("Durable payment receipt service unavailable")
            persist_credit(db, intent=suite_intent, tx_hash=tx_hash, chain=chain,
                           product="voip", plan=str(suite_intent["plan"]),
                           fulfillment_reference=wallet_id)
        except Exception as exc:
            db.rollback()
            print(f"[VOIP] address receipt could not be committed: {type(exc).__name__}")
            return jsonify({"success": False, "error": "Payment was verified but its permanent address receipt could not be saved. Keep the same TXID; do not pay again.", "recovery_required": True, "txid": tx_hash}), 503
        try:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute("SELECT * FROM voip_payment_intents WHERE intent_id=?", (intent_id,)).fetchone()
            current_suite_row = db.execute("SELECT * FROM payment_intents WHERE intent_id=? AND product='voip'", (intent_id,)).fetchone()
            if not current or current["status"] not in ("pending", "expired") or current["wallet_id"] != wallet_id or not current_suite_row:
                db.rollback()
                return jsonify({"success": False, "error": "Intent already processed"}), 409
            current_suite = dict(current_suite_row)
            if _deps.get("_payment_intent_snapshot_unchanged") and not _deps["_payment_intent_snapshot_unchanged"](current_suite, suite_intent):
                raise RuntimeError("VoIP suite payment intent snapshot changed")
            allowed_now, late_now = policy(db, current_suite, product="voip") if policy else (payment_intent_can_be_verified(current, now=_now()), False)
            if not allowed_now or bool(chain.get("late_xpub_recovery")) and not bool(late_now):
                raise PermissionError("VoIP payment intent is no longer recoverable")
            actual_nch = int(chain["hours_received"])
            if not _deps["_claim_tx"](
                db, tx_hash, "voip", amount_nch=actual_nch, ref_id=None,
                intent_id=intent_id, block_seq=chain.get("block_seq"),
                block_hash=chain.get("block_hash"), confirmations=chain.get("confirmations"),
            ):
                raise FileExistsError("Transaction already used")
            if _deps.get("_record_payment_address_credit"):
                _deps["_record_payment_address_credit"](
                    db, intent=current_suite, tx_hash=tx_hash, chain=chain,
                    product="voip", plan=str(current_suite["plan"]), fulfillment_reference=wallet_id,
                )
            seconds = int(current["credited_seconds"])
            wallet_update = db.execute("UPDATE voip_wallets SET balance_seconds=balance_seconds+?,version=version+1,updated_at=? WHERE wallet_id=?",
                                        (seconds, _iso(), wallet_id))
            if wallet_update.rowcount != 1:
                raise RuntimeError("VoIP wallet disappeared during payment credit")
            db.execute("""INSERT INTO voip_ledger(wallet_id,event_type,seconds,delta_available,intent_id,tx_hash,idempotency_key,metadata_json,created_at)
                       VALUES (?,'PURCHASE',?,?,?, ?,?,?,?)""",
                       (wallet_id, seconds, seconds, intent_id, tx_hash, f"purchase:{tx_hash}",
                        _json({"package_id": current["package_id"], "amount_nch": actual_nch}), _iso()))
            voip_intent_update = db.execute("UPDATE voip_payment_intents SET status='paid',tx_hash=?,paid_at=? WHERE intent_id=? AND status='pending'",
                                            (tx_hash, _iso(), intent_id))
            suite_intent_update = db.execute("UPDATE payment_intents SET status='paid',tx_hash=?,verified_at=? WHERE intent_id=? AND status IN ('pending','expired') AND product='voip'",
                                             (tx_hash, _iso(), intent_id))
            if voip_intent_update.rowcount != 1 or suite_intent_update.rowcount != 1:
                raise RuntimeError("VoIP payment intent changed during credit")
            db.commit()
        except (PermissionError, FileExistsError) as exc:
            db.rollback()
            return jsonify({"success": False, "error": "Payment intent is no longer eligible or transaction is already used"}), 409
        except Exception as exc:
            db.rollback()
            print(f"[VOIP] atomic credit error: {type(exc).__name__}")
            return jsonify({"success": False, "error": "Could not credit wallet; transaction is not acknowledged"}), 500
        return jsonify({"success": True, "credited_seconds": seconds,
                        "hours_received": chain.get("hours_received")})

    @app.route("/api/voip/calls", methods=["POST"])
    def voip_create_call():
        data = _body(); db = _db(); caller = _auth(db, data)
        if not caller:
            return jsonify({"success": False, "error": "Authentication failed"}), 401
        callee = str(data.get("callee_id") or "")
        if not _WALLET_RE.fullmatch(callee) or callee == caller:
            return jsonify({"success": False, "error": "Invalid recipient identity"}), 400
        device_id = _device_for_request(data)
        tab_id = _tab_for_request(data)
        if not device_id or not tab_id:
            return jsonify({"success": False, "error": "A registered device and tab session are required to create a call."}), 400
        request_key = str(data.get("request_key") or "")
        privacy_mode = str(data.get("privacy_mode") or "direct").strip().lower()
        if privacy_mode not in ("direct", "relay"):
            return jsonify({"success": False, "error": "Invalid call privacy mode."}), 400
        if not (22 <= len(request_key) <= 80 and _B64URL_RE.fullmatch(request_key)):
            return jsonify({"success": False, "error": "A valid idempotency key is required for every call attempt."}), 400
        rate_ok = _deps.get("_rate_ok"); rate_key = _deps.get("_rate_key"); rate_global = _deps.get("_rate_global")
        if rate_global and not rate_global("voip_calls", limit=300, window=60):
            return jsonify({"success": False, "error": "Call service busy"}), 503
        if rate_ok and rate_key and not rate_ok(rate_key("voip_calls"), limit=12, window=60):
            return jsonify({"success": False, "error": "Call attempt limit reached"}), 429
        db.execute("BEGIN IMMEDIATE")
        prior = db.execute("SELECT call_id,callee_id,state,ringing_until,caller_device_id,caller_tab_id,privacy_mode,billing_credit_seconds_per_minute,privacy_subscription_id,privacy_subscription_expires_at FROM voip_calls WHERE caller_id=? AND request_key=?",
                           (caller, request_key)).fetchone()
        if prior:
            db.rollback()
            if prior["callee_id"] != callee:
                return jsonify({"success": False, "error": "This call request key is already bound to another recipient."}), 409
            if str(prior["privacy_mode"] or "direct") != privacy_mode:
                return jsonify({"success": False, "error": "This call request key is already bound to a different privacy/billing mode."}), 409
            if prior["caller_device_id"] is not None and not hmac.compare_digest(prior["caller_device_id"], device_id):
                return jsonify({"success": False, "error": "This request key belongs to another registered device."}), 409
            if prior["caller_tab_id"] is not None and not hmac.compare_digest(prior["caller_tab_id"], tab_id):
                return jsonify({"success": False, "error": "This request key belongs to another browser tab."}), 409
            return jsonify({"success": True, "call_id": prior["call_id"], "state": prior["state"],
                            "privacy_mode": str(prior["privacy_mode"] or "direct"),
                            "billing_credit_seconds_per_minute": int(prior["billing_credit_seconds_per_minute"] or 0),
                            "privacy_subscription_expires_at": prior["privacy_subscription_expires_at"],
                            "deduplicated": True, "expires_in": max(0, int((datetime.fromisoformat(prior["ringing_until"]) - _now()).total_seconds()))}), 200
        # Idempotent retries above return the immutable call snapshot even when
        # an operator has disabled new relay calls since the original request.
        # Current policy is evaluated only for a genuinely new call.
        privacy_subscription_id = None
        privacy_subscription_expires_at = None
        if privacy_mode == "relay":
            relay_policy = _voip_ip_masking_policy()
            if not relay_policy["available"]:
                db.rollback()
                return jsonify({"success": False, "error_code": "IP_MASKING_UNAVAILABLE",
                    "error": "The privacy option is temporarily unavailable."}), 503
            privacy_subscription = _active_ipmask_subscription(db, caller, time.time())
            if not privacy_subscription:
                db.rollback()
                return jsonify({"success": False, "error_code": "IP_MASKING_SUBSCRIPTION_REQUIRED",
                    "error": "Activate the monthly privacy plan to hide your network address during this call."}), 402
            # Monthly subscription covers relay use for its validity window.
            # It is not additionally debited from the prepaid Voice-time wallet.
            billing_enabled = 0
            billing_rate = 0
            privacy_subscription_id = str(privacy_subscription["subscription_id"])
            privacy_subscription_expires_at = float(privacy_subscription["expires_at"])
        else:
            billing_enabled = 1 if _voip_prepaid_required() else 0
            billing_rate = 60 if billing_enabled else 0
        if not db.execute("SELECT 1 FROM voip_identities WHERE wallet_id=? AND status='active'", (callee,)).fetchone():
            db.rollback()
            return jsonify({"success": False, "error": "Recipient identity not found"}), 404
        blocked_relationship = db.execute(
            "SELECT 1 FROM voip_blocks WHERE (owner_id=? AND blocked_id=?) OR (owner_id=? AND blocked_id=?) LIMIT 1",
            (caller, callee, callee, caller),
        ).fetchone()
        if blocked_relationship:
            db.rollback()
            return jsonify({"success": False, "error": "Recipient is unavailable"}), 403
        if db.execute("SELECT 1 FROM voip_calls WHERE state IN ('ringing','accepted','connected') AND (caller_id=? OR callee_id=?)", (caller,caller)).fetchone():
            db.rollback()
            return jsonify({"success": False, "error": "You already have an active call"}), 409
        if db.execute("SELECT 1 FROM voip_calls WHERE state IN ('ringing','accepted','connected') AND (caller_id=? OR callee_id=?)", (callee,callee)).fetchone():
            db.rollback()
            return jsonify({"success": False, "error": "Recipient is busy"}), 409
        if billing_enabled:
            wallet = db.execute("SELECT balance_seconds,reserved_seconds FROM voip_wallets WHERE wallet_id=?", (caller,)).fetchone()
            if not wallet or int(wallet["balance_seconds"]) <= 0:
                db.rollback()
                message = ("IP masking requires prepaid Voice credits. Add Voice credit before placing a relayed call."
                           if privacy_mode == "relay" else "No available minutes. Add NCH voice credit before calling.")
                return jsonify({"success": False, "error": message}), 402
        # Count only attempts that passed identity, block, busy and funding checks.
        # This limits distributed inbox flooding without leaking the local contact book.
        if rate_ok and not rate_ok(f"voip_calls_target:{callee}", limit=8, window=60):
            db.rollback()
            return jsonify({"success": False, "error": "Recipient is temporarily unavailable"}), 429
        call_id = secrets.token_urlsafe(24); now = _now(); now_epoch = time.time()
        privacy_route_pair_json = _voip_privacy_route_pair_snapshot(call_id) if privacy_mode == "relay" else ""
        if privacy_mode == "relay" and not privacy_route_pair_json:
            db.rollback()
            return jsonify({"success": False, "error_code": "IP_MASKING_ROUTE_SNAPSHOT_FAILED",
                            "error": "A crossed privacy route could not be reserved for this call."}), 503
        try:
            db.execute("""INSERT INTO voip_calls(call_id,caller_id,callee_id,state,created_at,ringing_until,request_key,caller_device_id,caller_tab_id,
                       privacy_mode,privacy_route_pair_json,billing_enabled,billing_credit_seconds_per_minute,billing_rate_remainder,
                       privacy_subscription_id,privacy_subscription_expires_at)
                       VALUES (?,?,?,'ringing',?,?,?,?,?,?,?,?,?,0,?,?)""",
                       (call_id, caller, callee, now.isoformat(), (now + timedelta(seconds=_RING_TIMEOUT_SEC)).isoformat(),
                        request_key, device_id, tab_id, privacy_mode, privacy_route_pair_json, billing_enabled, billing_rate,
                        privacy_subscription_id, privacy_subscription_expires_at))
            _record_call_event(db, call_id, "call_created", None, "ringing", caller,
                               {"direction": "outgoing", "privacy_mode": privacy_mode,
                                "billing_enabled": bool(billing_enabled),
                                "billing_credit_seconds_per_minute": billing_rate,
                                "billing_payer": "caller" if billing_enabled else ("monthly_privacy_subscription" if privacy_mode == "relay" else None),
                                "privacy_subscription_id": privacy_subscription_id,
                                "privacy_subscription_expires_at": privacy_subscription_expires_at,
                                "request_key_hash": hashlib.sha256(request_key.encode()).hexdigest()})
            # Push is a wake-up hint only. The recipient must fetch and authenticate
            # the live invitation; the payload contains no identity or call authority.
            push_event_id = secrets.token_urlsafe(24)
            push_now = time.time()
            db.execute("INSERT INTO voip_push_outbox(event_id,call_id,recipient_id,payload_json,expires_at,state,attempts,next_attempt_at,created_at) VALUES(?,?,?,?,?,'pending',0,?,?)",
                       (push_event_id,call_id,callee,_json({"type":"incoming_call","event_id":push_event_id}),push_now+min(45,_RING_TIMEOUT_SEC),push_now,push_now))
            db.commit()
        except sqlite3.IntegrityError as exc:
            db.rollback()
            if "active call" in str(exc).lower():
                return jsonify({"success": False, "error": "You or the recipient already has an active call."}), 409
            return jsonify({"success": False, "error": "Could not create call"}), 500
        except sqlite3.Error:
            db.rollback()
            return jsonify({"success": False, "error": "Could not create call"}), 500
        return jsonify({"success": True, "call_id": call_id, "state": "ringing", "expires_in": _RING_TIMEOUT_SEC,
                        "privacy_mode": privacy_mode, "billing_credit_seconds_per_minute": billing_rate,
                        "privacy_subscription_expires_at": privacy_subscription_expires_at,
                        "deduplicated": False})

    @app.route("/api/voip/incoming", methods=["POST"])
    def voip_incoming():
        data = _body(); db = _db(); wallet_id = _auth(db, data)
        if not wallet_id:
            return jsonify({"success": False, "error": "Authentication failed"}), 401
        rows = db.execute("""SELECT c.call_id,c.caller_id,c.state,c.created_at,c.ringing_until,
                   c.privacy_mode,c.billing_credit_seconds_per_minute,
                   i.public_jwk,i.fingerprint,po.event_id AS push_event_id,
                   CAST(po.expires_at AS INTEGER) AS push_expires_at,
                   (SELECT MAX(r.created_at) FROM voip_push_client_receipts r
                    WHERE r.event_id=po.event_id AND (
                      (r.source='push' AND r.stage='notification_posted') OR
                      (r.source='page_handoff' AND r.stage='handoff_notification_posted')
                    )) AS push_alert_posted_at
            FROM voip_calls c JOIN voip_identities i ON i.wallet_id=c.caller_id
            LEFT JOIN voip_push_outbox po ON po.call_id=c.call_id AND po.recipient_id=c.callee_id
            WHERE c.callee_id=? AND c.state='ringing' AND c.ringing_until>?
            ORDER BY c.created_at DESC LIMIT 10""", (wallet_id, _iso())).fetchall()
        return jsonify({"success": True, "calls": [dict(r) for r in rows]})

    @app.route("/api/voip/calls/<call_id>/accept", methods=["POST"])
    def voip_accept(call_id):
        data = _body(); db = _db(); wallet_id = _auth(db, data)
        if not wallet_id:
            return jsonify({"success": False, "error": "Authentication failed"}), 401
        db.execute("BEGIN IMMEDIATE")
        call = db.execute("SELECT * FROM voip_calls WHERE call_id=?", (call_id,)).fetchone()
        if not call or call["callee_id"] != wallet_id:
            db.rollback()
            return jsonify({"success": False, "error": "Call not found"}), 404
        device_id = _device_for_request(data)
        tab_id = _tab_for_request(data)
        if not device_id or not tab_id:
            db.rollback()
            return jsonify({"success": False, "error": "A registered device and tab session are required to accept a call."}), 400
        if call["state"] in ("accepted", "connected"):
            same_device = bool(device_id and call["callee_device_id"] and hmac.compare_digest(call["callee_device_id"], device_id)
                               and tab_id and call["callee_tab_id"] and hmac.compare_digest(call["callee_tab_id"], tab_id))
            db.rollback()
            if same_device:
                return jsonify({"success": True, "call_id": call_id, "state": call["state"],
                                "privacy_mode": str(call["privacy_mode"] or "direct"),
                                "billing_credit_seconds_per_minute": int(call["billing_credit_seconds_per_minute"] or 0),
                                "deduplicated": True})
            return jsonify({"success": False, "error": "This call was already accepted on another device."}), 409
        if str(call["privacy_mode"] or "direct") == "relay" and not _voip_ip_masking_policy()["available"]:
            db.rollback()
            return jsonify({"success": False, "error": "This paid IP-masking call is no longer available under the current relay configuration. No call credits were charged."}), 503
        if call["state"] != "ringing" or datetime.fromisoformat(call["ringing_until"]) <= _now():
            _end_call(db, call, "missed", "no_answer")
            db.commit()
            return jsonify({"success": False, "error": "Call has expired"}), 410
        other_active = db.execute(
            "SELECT call_id FROM voip_calls WHERE call_id<>? AND state IN ('ringing','accepted','connected') "
            "AND (caller_id=? OR callee_id=?) LIMIT 1", (call_id, wallet_id, wallet_id)
        ).fetchone()
        if other_active:
            _end_call(db, call, "rejected", "recipient_busy", wallet_id)
            db.commit()
            return jsonify({"success": False, "error": "This identity already has another active call."}), 409
        try:
            changed = db.execute("UPDATE voip_calls SET state='accepted',accepted_at=?,callee_device_id=?,callee_tab_id=? WHERE call_id=? AND state='ringing'",
                                 (_iso(), device_id, tab_id, call_id)).rowcount
        except sqlite3.IntegrityError:
            db.rollback()
            return jsonify({"success": False, "error": "This identity already has another active call."}), 409
        if not changed:
            db.rollback()
            return jsonify({"success": False, "error": "Call was accepted or closed on another session."}), 409
        _record_call_event(db, call_id, "call_accepted", "ringing", "accepted", wallet_id,
                           {"device_bound": bool(device_id)})
        db.execute("UPDATE voip_call_audio_sessions SET stopped_at=? WHERE call_id=? AND stopped_at IS NULL",
                   (time.time(), call_id))
        db.execute("UPDATE voip_push_outbox SET state='expired' WHERE call_id=? AND state IN ('pending','sending')", (call_id,))
        _enqueue_native_call_control(db, call, "answered")
        db.commit()
        return jsonify({"success": True, "call_id": call_id, "state": "accepted",
                        "privacy_mode": str(call["privacy_mode"] or "direct"),
                        "billing_credit_seconds_per_minute": int(call["billing_credit_seconds_per_minute"] or 0),
                        "deduplicated": False})

    @app.route("/api/voip/calls/<call_id>/reject", methods=["POST"])
    @app.route("/api/voip/calls/<call_id>/cancel", methods=["POST"])
    @app.route("/api/voip/calls/<call_id>/end", methods=["POST"])
    def voip_end_or_reject(call_id):
        data = _body(); db = _db(); wallet_id = _auth(db, data)
        if not wallet_id:
            return jsonify({"success": False, "error": "Authentication failed"}), 401
        db.execute("BEGIN IMMEDIATE")
        call = db.execute("SELECT * FROM voip_calls WHERE call_id=?", (call_id,)).fetchone()
        if not call or not _is_member(call, wallet_id):
            db.rollback()
            return jsonify({"success": False, "error": "Call not found"}), 404
        path = request.path.rsplit("/", 1)[-1]
        # A caller's signed identity is sufficient authority to cancel its own
        # pending invitation from a replacement tab/device. Unlike media
        # signaling, cancellation is an account-level safety action; requiring
        # the original tab binding can strand a call after a tab crash/reload.
        # Connected-call termination remains bound to the active device/tab.
        if path == "end" and not _require_call_device(
            call, wallet_id, _device_for_request(data), _tab_for_request(data)
        ):
            db.rollback()
            return jsonify({"success": False, "error": "This call is controlled by another device or tab for this identity."}), 409
        if (path == "cancel" and call["caller_id"] == wallet_id
                and call["state"] in ("cancelled", "rejected", "missed", "failed", "ended")):
            db.rollback()
            return jsonify({"success": True, "state": call["state"], "deduplicated": True})
        if path == "reject" and call["callee_id"] == wallet_id and call["state"] == "ringing":
            state, reason = "rejected", "recipient_rejected"
        elif path == "cancel" and call["caller_id"] == wallet_id and call["state"] in ("ringing", "accepted"):
            # A caller may cancel during ringing or while the recipient is
            # establishing media. Once media is connected, the explicit /end
            # transition is required so the audit history remains truthful.
            state, reason = "cancelled", "caller_cancelled"
        elif path == "end":
            requested_reason = str(data.get("reason") or "")
            allowed_reasons = {"participant_ended", "media_recovery_exhausted", "client_context_restarted", "user_cancelled"}
            state, reason = "ended", requested_reason if requested_reason in allowed_reasons else "participant_ended"
            if call["state"] == "connected":
                _tick_billing(db, call, time.time())
                call = db.execute("SELECT * FROM voip_calls WHERE call_id=?", (call_id,)).fetchone()
        else:
            db.rollback()
            return jsonify({"success": False, "error": "Not allowed"}), 403
        _end_call(db, call, state, reason, wallet_id)
        db.execute("UPDATE voip_push_outbox SET state='expired' WHERE call_id=? AND state IN ('pending','sending')", (call_id,))
        db.commit()
        return jsonify({"success": True, "state": state})

    @app.route("/api/voip/calls/<call_id>/alert-presented", methods=["POST"])
    def voip_call_alert_presented(call_id):
        """Record that the callee's foreground NESS Voice UI displayed the invitation.

        This is deliberately distinct from call creation and Push delivery. It is
        only evidence that the authenticated recipient page presented the live
        invitation while foregrounded; it does not claim that an OS ringtone was
        played or heard.
        """
        data = _body(); db = _db(); wallet_id = _auth(db, data)
        if not wallet_id:
            return jsonify({"success": False, "error": "Authentication failed"}), 401
        if not _device_for_request(data) or not _tab_for_request(data):
            return jsonify({"success": False, "error": "A registered device and tab session are required."}), 400
        rate_ok = _deps.get("_rate_ok"); rate_key = _deps.get("_rate_key")
        if rate_ok and rate_key and not rate_ok(rate_key("voip_call_alert_presented"), limit=20, window=60):
            return jsonify({"success": False, "error": "Call alert acknowledgement rate limit reached."}), 429

        db.execute("BEGIN IMMEDIATE")
        call = db.execute("SELECT * FROM voip_calls WHERE call_id=?", (call_id,)).fetchone()
        # Do not disclose call existence to identities other than the callee.
        if not call or call["callee_id"] != wallet_id:
            db.rollback()
            return jsonify({"success": False, "error": "Call not found"}), 404

        _cleanup_one_call(db, call)
        call = db.execute("SELECT * FROM voip_calls WHERE call_id=?", (call_id,)).fetchone()
        if not call or call["state"] != "ringing":
            db.commit()
            return jsonify({"success": False, "error": "Call is no longer ringing."}), 410 if call and call["state"] in ("missed", "rejected", "cancelled", "ended", "failed") else 409

        now = time.time()
        changed = 0
        if call["callee_alerted_at"] is None:
            changed = db.execute(
                "UPDATE voip_calls SET callee_alerted_at=? WHERE call_id=? AND state='ringing' AND callee_alerted_at IS NULL",
                (now, call_id),
            ).rowcount
            if changed:
                _record_call_event(db, call_id, "recipient_alert_presented", "ringing", "ringing", wallet_id,
                                   {"presentation": "foreground_ui"})
        db.commit()
        return jsonify({"success": True, "alerted": True, "deduplicated": not bool(changed)})

    @app.route("/api/voip/calls/<call_id>/foreground-presence", methods=["POST"])
    def voip_call_foreground_presence(call_id):
        """Lease foreground handling of a ringing call so Web Push cannot compete.

        This is intentionally separate from the Web Audio lease: a visible call
        screen owns foreground presentation even if the user has not enabled
        in-page audio. The lease expires quickly if the browser is frozen/killed.
        """
        data = _body(); db = _db(); wallet_id = _auth(db, data)
        if not wallet_id:
            return jsonify({"success": False, "error": "Authentication failed"}), 401
        device_id = _device_for_request(data); tab_id = _tab_for_request(data)
        if not device_id or not tab_id:
            return jsonify({"success": False, "error": "A registered device and tab session are required."}), 400
        action = str(data.get("action") or "").strip().lower()
        if action not in ("start", "heartbeat", "stop"):
            return jsonify({"success": False, "error": "Invalid foreground alert action."}), 400
        rate_ok = _deps.get("_rate_ok"); rate_key = _deps.get("_rate_key")
        if rate_ok and rate_key and not rate_ok(rate_key("voip_call_foreground_presence"), limit=45, window=60):
            return jsonify({"success": False, "error": "Foreground call-presence rate limit reached."}), 429

        db.execute("BEGIN IMMEDIATE")
        call = db.execute("SELECT * FROM voip_calls WHERE call_id=?", (call_id,)).fetchone()
        if not call or call["callee_id"] != wallet_id:
            db.rollback()
            return jsonify({"success": False, "error": "Call not found"}), 404

        now = time.time()
        session = db.execute(
            "SELECT started_at,last_seen_at,stopped_at FROM voip_call_foreground_sessions "
            "WHERE call_id=? AND device_id=? AND tab_id=?",
            (call_id, device_id, tab_id),
        ).fetchone()
        if action == "stop":
            changed = db.execute(
                "UPDATE voip_call_foreground_sessions SET stopped_at=?,last_seen_at=? "
                "WHERE call_id=? AND device_id=? AND tab_id=? AND stopped_at IS NULL",
                (now, now, call_id, device_id, tab_id),
            ).rowcount
            if changed:
                _record_call_event(db, call_id, "recipient_foreground_alert_stopped", "ringing", "ringing", wallet_id,
                                   {"device_bound": True})
            db.commit()
            return jsonify({"success": True, "action": action, "active": False, "changed": bool(changed)})

        _cleanup_one_call(db, call)
        call = db.execute("SELECT state FROM voip_calls WHERE call_id=?", (call_id,)).fetchone()
        if not call or call["state"] != "ringing":
            db.commit()
            return jsonify({"success": False, "error": "The call is no longer ringing."}), 410 if call else 404

        was_live = bool(session and session["stopped_at"] is None and
                        float(session["last_seen_at"]) >= now - _CALL_FOREGROUND_LEASE_SEC)
        db.execute(
            "INSERT INTO voip_call_foreground_sessions(call_id,device_id,tab_id,started_at,last_seen_at,stopped_at) "
            "VALUES(?,?,?,?,?,NULL) ON CONFLICT(call_id,device_id,tab_id) DO UPDATE SET "
            "started_at=CASE WHEN voip_call_foreground_sessions.stopped_at IS NOT NULL "
            "THEN excluded.started_at ELSE voip_call_foreground_sessions.started_at END, "
            "last_seen_at=excluded.last_seen_at,stopped_at=NULL",
            (call_id, device_id, tab_id, now, now),
        )
        if not was_live:
            _record_call_event(db, call_id, "recipient_foreground_alert_started", "ringing", "ringing", wallet_id,
                               {"device_bound": True})
        # Pause pending delivery and the next reminder while this page owns the
        # live invitation. On stop/lease expiry the next alert resumes after one
        # normal reminder interval instead of immediately stacking over the UI.
        resume_after = now + _voip_push_reminder_interval()
        db.execute(
            "UPDATE voip_push_outbox SET "
            "next_attempt_at=CASE WHEN state IN ('pending','sending') THEN MAX(next_attempt_at,?) ELSE next_attempt_at END, "
            "reminder_next_at=CASE WHEN state='sent' AND reminder_next_at IS NOT NULL THEN MAX(reminder_next_at,?) ELSE reminder_next_at END "
            "WHERE call_id=? AND expires_at>?",
            (resume_after, resume_after, call_id, now),
        )
        db.commit()
        return jsonify({"success": True, "action": action, "active": True,
                        "lease_expires_in": int(_CALL_FOREGROUND_LEASE_SEC), "changed": not was_live})

    @app.route("/api/voip/calls/<call_id>/alert-audio", methods=["POST"])
    def voip_call_alert_audio(call_id):
        """Track a callee's live in-page ringtone engine, never Push delivery.

        `start` is sent only after the foreground Web Audio graph has started and an
        output-pipeline probe advances (`getOutputTimestamp` when available, otherwise
        the weaker AudioContext clock); `heartbeat` renews the tab-bound lease and
        `stop` withdraws it. The caller may label the state RINGING · PWA only while
        a signed lease has a recent heartbeat. The probe is client telemetry, not a
        hardware attestation: it cannot prove speaker output or human hearing, and
        Android volume, routing, silent mode and DND remain outside the PWA's control.
        """
        data = _body(); db = _db(); wallet_id = _auth(db, data)
        if not wallet_id:
            return jsonify({"success": False, "error": "Authentication failed"}), 401
        device_id = _device_for_request(data); tab_id = _tab_for_request(data)
        if not device_id or not tab_id:
            return jsonify({"success": False, "error": "A registered device and tab session are required."}), 400
        action = str(data.get("action") or "").strip().lower()
        if action not in ("start", "heartbeat", "stop"):
            return jsonify({"success": False, "error": "Invalid audio alert action."}), 400
        if action == "start" and data.get("mode") != "web_audio":
            return jsonify({"success": False, "error": "Only an active NESS Voice Web Audio session can confirm ringtone playback."}), 400
        renderer_probe = str(data.get("output_evidence") or "unspecified").strip().lower()
        if action == "start" and renderer_probe not in ("output_timestamp", "audio_context_clock", "unspecified"):
            return jsonify({"success": False, "error": "Invalid audio renderer evidence type."}), 400
        rate_ok = _deps.get("_rate_ok")
        if rate_ok and not rate_ok(f"voip_call_audio:{wallet_id}", limit=50, window=60):
            return jsonify({"success": False, "error": "Call audio acknowledgement rate limit reached."}), 429

        db.execute("BEGIN IMMEDIATE")
        call = db.execute("SELECT * FROM voip_calls WHERE call_id=?", (call_id,)).fetchone()
        if not call or call["callee_id"] != wallet_id:
            db.rollback()
            return jsonify({"success": False, "error": "Call not found"}), 404
        _cleanup_one_call(db, call)
        call = db.execute("SELECT * FROM voip_calls WHERE call_id=?", (call_id,)).fetchone()
        if not call or call["state"] != "ringing":
            db.commit()
            status = 410 if call and call["state"] in ("missed", "rejected", "cancelled", "ended", "failed") else 409
            return jsonify({"success": False, "error": "The call is no longer ringing."}), status

        now = time.time()
        # Audio rows are live leases, not a permanent event log. Append-only
        # voip_call_events retains the audit history; expired leases are pruned.
        db.execute(
            "DELETE FROM voip_call_audio_sessions WHERE call_id=? "
            "AND (stopped_at IS NOT NULL OR last_seen_at<?)",
            (call_id, now - 7.0),
        )
        if action == "start":
            if not _bind_callee_alert_device(db, call, call_id, device_id, tab_id, now):
                db.rollback()
                return jsonify({"success": False, "error": "Another device or tab currently owns the live ringtone session."}), 409
        elif not call["callee_device_id"] or not _require_call_device(call, wallet_id, device_id, tab_id):
            db.rollback()
            return jsonify({"success": False, "error": "This device/tab does not own an active ringtone session."}), 409

        session = db.execute(
            "SELECT started_at,last_seen_at,stopped_at FROM voip_call_audio_sessions "
            "WHERE call_id=? AND device_id=? AND tab_id=?", (call_id, device_id, tab_id)
        ).fetchone()
        changed = False
        if action == "start":
            active = bool(session and session["stopped_at"] is None and now - float(session["last_seen_at"]) <= 7.0)
            if active:
                db.execute("UPDATE voip_call_audio_sessions SET last_seen_at=? WHERE call_id=? AND device_id=? AND tab_id=?",
                           (now, call_id, device_id, tab_id))
            else:
                total = db.execute("SELECT COUNT(*) FROM voip_call_audio_sessions WHERE call_id=?", (call_id,)).fetchone()[0]
                if not session and int(total) >= 8:
                    db.rollback()
                    return jsonify({"success": False, "error": "Too many alert sessions for this invitation."}), 429
                db.execute(
                    "INSERT INTO voip_call_audio_sessions(call_id,device_id,tab_id,started_at,last_seen_at,stopped_at) "
                    "VALUES (?,?,?,?,?,NULL) ON CONFLICT(call_id,device_id,tab_id) DO UPDATE SET "
                    "started_at=excluded.started_at,last_seen_at=excluded.last_seen_at,stopped_at=NULL",
                    (call_id, device_id, tab_id, now, now),
                )
                changed = True
                _record_call_event(db, call_id, "recipient_audio_ring_started", "ringing", "ringing", wallet_id,
                                   {"mode": "web_audio", "renderer_probe": renderer_probe})
        elif action == "heartbeat":
            if not session or session["stopped_at"] is not None:
                db.rollback()
                return jsonify({"success": False, "error": "No active audio alert session exists for this device and tab."}), 409
            changed = db.execute(
                "UPDATE voip_call_audio_sessions SET last_seen_at=? WHERE call_id=? AND device_id=? AND tab_id=? AND stopped_at IS NULL",
                (now, call_id, device_id, tab_id),
            ).rowcount == 1
            if not changed:
                db.rollback()
                return jsonify({"success": False, "error": "Audio alert session is no longer active."}), 409
        else:  # stop
            if session and session["stopped_at"] is None:
                changed = db.execute(
                    "UPDATE voip_call_audio_sessions SET stopped_at=?,last_seen_at=? "
                    "WHERE call_id=? AND device_id=? AND tab_id=? AND stopped_at IS NULL",
                    (now, now, call_id, device_id, tab_id),
                ).rowcount == 1
                if changed:
                    _record_call_event(db, call_id, "recipient_audio_ring_stopped", "ringing", "ringing", wallet_id,
                                       {"mode": "web_audio"})
                    db.execute(
                        "UPDATE voip_calls SET callee_device_id=NULL,callee_tab_id=NULL "
                        "WHERE call_id=? AND state='ringing' AND callee_device_id=? AND callee_tab_id=?",
                        (call_id, device_id, tab_id),
                    )
        db.commit()
        return jsonify({"success": True, "action": action, "active": action != "stop", "changed": bool(changed)})

    @app.route("/api/voip/calls/<call_id>/status", methods=["POST"])
    def voip_call_status(call_id):
        data = _body(); db = _db(); wallet_id = _auth(db, data)
        if not wallet_id:
            return jsonify({"success": False, "error": "Authentication failed"}), 401
        call = db.execute("SELECT * FROM voip_calls WHERE call_id=?", (call_id,)).fetchone()
        if not call or not _is_member(call, wallet_id):
            return jsonify({"success": False, "error": "Call not found"}), 404
        _cleanup_one_call(db, call)
        db.commit()
        call = db.execute("SELECT * FROM voip_calls WHERE call_id=?", (call_id,)).fetchone()
        peer_id = call["callee_id"] if wallet_id == call["caller_id"] else call["caller_id"]
        peer = db.execute("SELECT public_jwk,fingerprint FROM voip_identities WHERE wallet_id=?", (peer_id,)).fetchone()
        recipient_audio_active = False
        recipient_foreground_active = False
        recipient_push_alerted_at = None
        recipient_push_alert_seq = None
        if wallet_id == call["caller_id"] and call["state"] == "ringing":
            now = time.time()
            live_audio = db.execute(
                "SELECT 1 FROM voip_call_audio_sessions WHERE call_id=? AND stopped_at IS NULL AND last_seen_at>=? LIMIT 1",
                (call_id, now - 7.0),
            ).fetchone()
            recipient_audio_active = bool(live_audio)
            recipient_foreground_active = _has_live_call_foreground_session(db, call_id, now)
            push_alert = db.execute(
                "SELECT r.created_at AS posted_at,r.alert_seq "
                "FROM voip_push_outbox o JOIN voip_push_client_receipts r ON r.event_id=o.event_id "
                "WHERE o.call_id=? AND o.recipient_id=? AND ((r.source='push' AND r.stage='notification_posted') "
                "OR (r.source='page_handoff' AND r.stage='handoff_notification_posted')) "
                "ORDER BY r.created_at DESC,r.id DESC LIMIT 1",
                (call_id, call["callee_id"]),
            ).fetchone()
            recipient_push_alerted_at = push_alert["posted_at"] if push_alert else None
            recipient_push_alert_seq = push_alert["alert_seq"] if push_alert else None
        caller_view = wallet_id == call["caller_id"]
        recipient_push_alerted = bool(recipient_push_alerted_at) if caller_view else False
        recipient_foreground_ui_presented = bool(call["callee_alerted_at"]) if caller_view else False
        recipient_alerted = recipient_push_alerted or recipient_foreground_ui_presented or recipient_foreground_active
        recipient_alert_state = (
            "ringing" if recipient_audio_active else
            "foreground_active" if recipient_foreground_active else
            "background_alerted" if recipient_push_alerted else
            "presented" if recipient_foreground_ui_presented else "pending"
        ) if caller_view else "private"
        return jsonify({"success": True, "call": {"call_id": call_id, "state": call["state"],
            "end_reason": call["end_reason"], "billed_seconds": int(call["billed_seconds"]),
            "billable_millis": int(call["billable_millis"]), "peer_id": peer_id,
            # These observations are caller-visible but never prove human hearing.
            "recipient_alerted": recipient_alerted,
            "recipient_push_alerted": recipient_push_alerted,
            "recipient_push_alerted_at": recipient_push_alerted_at,
            "recipient_push_alert_seq": recipient_push_alert_seq,
            "recipient_foreground_active": recipient_foreground_active if caller_view else False,
            "recipient_ring_audio_active": recipient_audio_active,
            "recipient_alert_state": recipient_alert_state,
            "peer_public_jwk": json.loads(peer["public_jwk"]) if peer else None,
            "peer_fingerprint": peer["fingerprint"] if peer else None}})

    @app.route("/api/voip/calls/<call_id>/media-engine/claim", methods=["POST"])
    def voip_call_media_engine_claim(call_id):
        """Lock one media implementation to this participant for this call.

        This is an ownership guard, not call authorization or a billing signal.
        The Web engine remains the default. Native is gated until its complete
        signaling/audio handoff has passed release qualification.
        """
        data = _body(); db = _db(); wallet_id = _auth(db, data)
        if not wallet_id:
            return jsonify({"success": False, "error": "Authentication failed"}), 401
        engine = str(data.get("engine") or "")
        protocol_version = data.get("protocol_version")
        if engine not in ("web", "native") or isinstance(protocol_version, bool) or protocol_version != 1:
            return jsonify({"success": False, "error": "Invalid media-engine claim"}), 400
        native_device_id = str(data.get("native_device_id") or "")
        if engine == "native":
            # Fail closed until M5.3 ships the complete native PeerConnection
            # transport and a device-key-signed, call-bound ownership proof.
            # A paired device ID plus a Web identity signature is NOT proof that
            # the native process which owns the media engine is the caller.
            return jsonify({"success": False, "error": "Native WebRTC media ownership is not release-qualified"}), 403
        elif native_device_id:
            return jsonify({"success": False, "error": "Unexpected native device binding"}), 400

        db.execute("BEGIN IMMEDIATE")
        call = db.execute("SELECT * FROM voip_calls WHERE call_id=?", (call_id,)).fetchone()
        if not call or not _is_member(call, wallet_id) or call["state"] not in ("accepted", "connected"):
            db.rollback()
            return jsonify({"success": False, "error": "Call is not active"}), 404
        if not _require_call_device(call, wallet_id, _device_for_request(data), _tab_for_request(data)):
            db.rollback()
            return jsonify({"success": False, "error": "This call is controlled by another device for this identity."}), 409

        side = "caller" if wallet_id == call["caller_id"] else "callee"
        engine_column = f"{side}_media_engine"
        claimed_column = f"{side}_media_engine_claimed_at"
        locked_engine = call[engine_column]
        if locked_engine and locked_engine != engine:
            db.rollback()
            return jsonify({"success": False, "error": "Media engine is already locked for this participant and call."}), 409
        claimed_now = False
        if locked_engine is None:
            now = time.time()
            changed = db.execute(
                f"UPDATE voip_calls SET {engine_column}=?,{claimed_column}=? "
                f"WHERE call_id=? AND {engine_column} IS NULL",
                (engine, now, call_id),
            ).rowcount
            if changed != 1:
                db.rollback()
                return jsonify({"success": False, "error": "Media-engine ownership changed concurrently."}), 409
            _record_call_event(db, call_id, "media_engine_claimed", call["state"], call["state"], wallet_id,
                               {"participant": side, "engine": engine, "protocol_version": 1})
            claimed_now = True
        db.commit()
        return jsonify({"success": True, "call_id": call_id, "participant": side,
                        "engine": engine, "locked": True, "claimed_now": claimed_now,
                        "switch_allowed": False})

    @app.route("/api/voip/calls/<call_id>/signal", methods=["POST"])
    def voip_send_signal(call_id):
        data = _body(); db = _db(); sender = _auth(db, data)
        if not sender:
            return jsonify({"success": False, "error": "Authentication failed"}), 401
        rate_ok = _deps.get("_rate_ok"); rate_key = _deps.get("_rate_key")
        if rate_ok and rate_key and not rate_ok(rate_key("voip_signal"), limit=240, window=60):
            return jsonify({"success": False, "error": "Signaling rate limit reached"}), 429
        db.execute("BEGIN IMMEDIATE")
        call = db.execute("SELECT * FROM voip_calls WHERE call_id=?", (call_id,)).fetchone()
        if not call or not _is_member(call, sender) or call["state"] not in ("accepted", "connected"):
            db.rollback()
            return jsonify({"success": False, "error": "Call is not active"}), 404
        if not _require_call_device(call, sender, _device_for_request(data), _tab_for_request(data)):
            db.rollback()
            return jsonify({"success": False, "error": "This call is controlled by another device for this identity."}), 409
        kind = str(data.get("signal_type") or "")
        payload = data.get("payload")
        if kind not in ("offer", "answer", "ice", "ice-restart", "relay-renewal-request") or not isinstance(payload, dict):
            db.rollback()
            return jsonify({"success": False, "error": "Invalid signaling payload"}), 400
        if kind == "relay-renewal-request" and rate_ok and rate_key:
            renewal_key = rate_key(f"voip_relay_renewal:{call_id}:{sender}")
            if not rate_ok(renewal_key, limit=3, window=60):
                db.rollback()
                return jsonify({"success": False, "error": "Relay renewal request rate limit reached."}), 429
        raw = _json(payload)
        if len(raw.encode("utf-8")) > _MAX_SIGNAL_BYTES:
            db.rollback()
            return jsonify({"success": False, "error": "Signaling payload too large"}), 413
        if str(call["privacy_mode"] or "direct") == "relay":
            valid_relay_signal, relay_error = _validate_relay_signal(db, call, sender, kind, payload)
            if not valid_relay_signal:
                db.rollback()
                return jsonify({"success": False, "error": relay_error or "Unsafe paid relay signaling payload."}), 422
        recipient = call["callee_id"] if sender == call["caller_id"] else call["caller_id"]
        now = time.time()
        db.execute("INSERT INTO voip_signals(call_id,sender_id,recipient_id,signal_type,payload_json,created_at,expires_at) VALUES (?,?,?,?,?,?,?)",
                   (call_id, sender, recipient, kind, raw, now, now + 120))
        db.commit()
        return jsonify({"success": True})

    @app.route("/api/voip/signals", methods=["POST"])
    def voip_poll_signals():
        data = _body(); db = _db(); wallet_id = _auth(db, data)
        if not wallet_id:
            return jsonify({"success": False, "error": "Authentication failed"}), 401
        call_id = str(data.get("call_id") or "")
        if not call_id or len(call_id) > 80:
            return jsonify({"success": False, "error": "Missing call scope"}), 400
        try: after = max(0, int(data.get("after") or 0))
        except (TypeError, ValueError): return jsonify({"success": False, "error": "Invalid signal cursor"}), 400
        call = db.execute("SELECT caller_id,callee_id FROM voip_calls WHERE call_id=?", (call_id,)).fetchone()
        if not call or wallet_id not in (call["caller_id"], call["callee_id"]):
            return jsonify({"success": False, "error": "Call not found"}), 404
        full_call = db.execute("SELECT * FROM voip_calls WHERE call_id=?", (call_id,)).fetchone()
        if not _require_call_device(full_call, wallet_id, _device_for_request(data), _tab_for_request(data)):
            return jsonify({"success": False, "error": "This call is controlled by another device for this identity."}), 409
        rows = db.execute("""SELECT s.id,s.call_id,s.sender_id,s.signal_type,s.payload_json
            FROM voip_signals s
            WHERE s.call_id=? AND s.recipient_id=? AND s.id>? AND s.expires_at>?
            ORDER BY s.id LIMIT 100""", (call_id, wallet_id, after, time.time())).fetchall()
        signals = []
        for row in rows:
            try: payload = json.loads(row["payload_json"])
            except Exception: payload = {}
            signals.append({"id": row["id"], "call_id": row["call_id"], "sender_id": row["sender_id"],
                            "signal_type": row["signal_type"], "payload": payload})
        return jsonify({"success": True, "signals": signals, "last_id": signals[-1]["id"] if signals else after})

    @app.route("/api/voip/calls/<call_id>/heartbeat", methods=["POST"])
    def voip_heartbeat(call_id):
        data = _body(); db = _db(); wallet_id = _auth(db, data)
        if not wallet_id:
            return jsonify({"success": False, "error": "Authentication failed"}), 401
        try: seq = int(data.get("seq"))
        except (TypeError, ValueError): return jsonify({"success": False, "error": "Invalid heartbeat"}), 400
        media_state = str(data.get("media_state") or "")
        if media_state not in ("connected", "disconnected", "failed"):
            return jsonify({"success": False, "error": "Invalid media state"}), 400
        db.execute("BEGIN IMMEDIATE")
        call = db.execute("SELECT * FROM voip_calls WHERE call_id=?", (call_id,)).fetchone()
        if not call or not _is_member(call, wallet_id) or call["state"] not in ("accepted", "connected"):
            db.rollback()
            return jsonify({"success": False, "error": "Call is not active"}), 404
        if not _require_call_device(call, wallet_id, _device_for_request(data), _tab_for_request(data)):
            db.rollback()
            return jsonify({"success": False, "error": "This call is controlled by another device for this identity."}), 409
        side = "caller" if wallet_id == call["caller_id"] else "callee"
        engine_column = f"{side}_media_engine"
        claimed_column = f"{side}_media_engine_claimed_at"
        locked_engine = call[engine_column]
        requested_engine = data.get("media_engine")
        if requested_engine is None:
            requested_engine = locked_engine or "web"  # legacy clients remain WebRTC-WebView clients
        if requested_engine not in ("web", "native"):
            db.rollback()
            return jsonify({"success": False, "error": "Invalid media engine heartbeat"}), 400
        if locked_engine and locked_engine != requested_engine:
            db.rollback()
            return jsonify({"success": False, "error": "Media engine changed during an active call; call teardown is required."}), 409
        if requested_engine == "native" and not locked_engine:
            # Native mode must go through the explicit paired-installation claim route.
            db.rollback()
            return jsonify({"success": False, "error": "Native media engine was not explicitly claimed."}), 409
        prior_media_state = str(call[f"{side}_media_state"] or "new")
        if seq <= int(call[f"{side}_seq"]):
            db.rollback()
            return jsonify({"success": False, "error": "Replayed heartbeat"}), 409
        now = time.time()
        # Settle the final connected interval before accepting a disconnect/failure report.
        if media_state != "connected" and call["state"] == "connected" and call[f"{side}_media_state"] == "connected":
            _tick_billing(db, call, now)
            call = db.execute("SELECT * FROM voip_calls WHERE call_id=?", (call_id,)).fetchone()
            if call["state"] not in _ACTIVE_STATES:
                db.commit()
                return jsonify({"success": True, "state": call["state"], "billed_seconds": int(call["billed_seconds"]),
                                "end_reason": call["end_reason"]})
        db.execute(f"UPDATE voip_calls SET {side}_heartbeat=?,{side}_media_state=?,{side}_seq=?,"
                   f"{engine_column}=COALESCE({engine_column},?),"
                   f"{claimed_column}=COALESCE({claimed_column},?),"
                   f"{side}_disconnected_since=CASE WHEN ?='connected' THEN NULL ELSE COALESCE({side}_disconnected_since, ?) END "
                   "WHERE call_id=?",
                   (now, media_state, seq, requested_engine, now, media_state, now, call_id))
        call = db.execute("SELECT * FROM voip_calls WHERE call_id=?", (call_id,)).fetchone()
        if media_state == "failed":
            _record_call_event(db, call_id, "media_failed", call["state"], call["state"], wallet_id,
                               {"participant": side})
            _end_call(db, call, "failed", "media_connection_failed", wallet_id)
            db.commit()
        else:
            fresh_both = (call["caller_heartbeat"] and call["callee_heartbeat"] and
                          now - call["caller_heartbeat"] <= _HEARTBEAT_FRESH_SEC and
                          now - call["callee_heartbeat"] <= _HEARTBEAT_FRESH_SEC and
                          call["caller_media_state"] == "connected" and call["callee_media_state"] == "connected")
            if call["state"] == "connected" and media_state == "disconnected" and prior_media_state == "connected":
                _record_call_event(db, call_id, "media_interrupted", "connected", "recovering", wallet_id,
                                   {"participant": side})
            if fresh_both and call["state"] == "accepted":
                if _call_billing_enabled(call):
                    wallet = db.execute("SELECT balance_seconds FROM voip_wallets WHERE wallet_id=?", (call["caller_id"],)).fetchone()
                    if not wallet or int(wallet["balance_seconds"]) <= 0:
                        _end_call(db, call, "ended", "balance_exhausted", call["caller_id"])
                    else:
                        db.execute("UPDATE voip_calls SET state='connected',connected_at=? WHERE call_id=?", (_iso(), call_id))
                        _record_call_event(db, call_id, "media_connected", "accepted", "connected", wallet_id)
                        call = db.execute("SELECT * FROM voip_calls WHERE call_id=?", (call_id,)).fetchone()
                        _reserve_up_to(db, call, min(_RESERVE_TARGET_SECONDS, int(wallet["balance_seconds"])))
                        db.execute("UPDATE voip_calls SET last_billed_at=? WHERE call_id=?", (now, call_id))
                else:
                    db.execute("UPDATE voip_calls SET state='connected',connected_at=?,last_billed_at=? WHERE call_id=?", (_iso(), now, call_id))
                    _record_call_event(db, call_id, "media_connected", "accepted", "connected", wallet_id)
            elif call["state"] == "connected":
                other_side = "callee" if side == "caller" else "caller"
                if media_state == "connected" and prior_media_state != "connected" and call[f"{other_side}_media_state"] == "connected":
                    _record_call_event(db, call_id, "media_recovered", "recovering", "connected", wallet_id,
                                       {"participant": side})
                _tick_billing(db, call, now)
            db.commit()
        latest = db.execute("SELECT state,billed_seconds,end_reason FROM voip_calls WHERE call_id=?", (call_id,)).fetchone()
        return jsonify({"success": True, "state": latest["state"], "billed_seconds": int(latest["billed_seconds"]),
                        "end_reason": latest["end_reason"]})

    @app.route("/api/voip/presence", methods=["POST"])
    def voip_presence_update():
        data = _body(); db = _db(); wallet_id = _auth(db, data)
        if not wallet_id:
            return jsonify({"success": False, "error": "Authentication failed"}), 401
        rate_ok = _deps.get("_rate_ok")
        if rate_ok and not rate_ok(f"voip_presence:{wallet_id}", limit=12, window=60):
            return jsonify({"success": False, "error": "Presence update rate limit reached"}), 429
        state = str(data.get("state") or "online").lower()
        if state not in ("online", "away", "busy", "offline"):
            return jsonify({"success": False, "error": "Invalid presence state"}), 400
        device_id = _device_for_request(data)
        if not device_id:
            return jsonify({"success": False, "error": "A valid device identifier is required for presence updates."}), 400
        now = time.time()
        db.execute("BEGIN IMMEDIATE")
        if state == "offline":
            db.execute("DELETE FROM voip_presence_devices WHERE wallet_id=? AND device_id=?", (wallet_id, device_id))
        else:
            active = db.execute("SELECT 1 FROM voip_calls WHERE state IN ('ringing','accepted','connected') AND (caller_id=? OR callee_id=?) LIMIT 1", (wallet_id, wallet_id)).fetchone()
            if active:
                state = "busy"
            db.execute("INSERT INTO voip_presence_devices(wallet_id,device_id,state,updated_at,expires_at) VALUES (?,?,?,?,?) "
                       "ON CONFLICT(wallet_id,device_id) DO UPDATE SET state=excluded.state,updated_at=excluded.updated_at,expires_at=excluded.expires_at",
                       (wallet_id, device_id, state, now, now + 75))
        # Keep the legacy single-row table synchronized as a compatibility projection;
        # the aggregate is derived from all live device leases.
        db.execute("DELETE FROM voip_presence WHERE wallet_id=?", (wallet_id,))
        rows = db.execute("SELECT state FROM voip_presence_devices WHERE wallet_id=? AND expires_at>?", (wallet_id, now)).fetchall()
        live_states = {r[0] for r in rows}
        active = db.execute("SELECT 1 FROM voip_calls WHERE state IN ('ringing','accepted','connected') AND (caller_id=? OR callee_id=?) LIMIT 1", (wallet_id, wallet_id)).fetchone()
        aggregate = "busy" if active or "busy" in live_states else "online" if "online" in live_states else "away" if "away" in live_states else "offline"
        if aggregate != "offline":
            db.execute("INSERT INTO voip_presence(wallet_id,state,updated_at,expires_at) VALUES (?,?,?,?) "
                       "ON CONFLICT(wallet_id) DO UPDATE SET state=excluded.state,updated_at=excluded.updated_at,expires_at=excluded.expires_at",
                       (wallet_id, aggregate, now, now + 75))
        db.commit()
        return jsonify({"success": True, "state": aggregate, "device_state": state,
                        "ttl_seconds": 75 if state != "offline" else 0})

    @app.route("/api/voip/presence/lookup", methods=["POST"])
    def voip_presence_lookup():
        data = _body(); db = _db(); requester = _auth(db, data)
        if not requester:
            return jsonify({"success": False, "error": "Authentication failed"}), 401
        rate_ok = _deps.get("_rate_ok")
        if rate_ok and not rate_ok(f"voip_presence_lookup:{requester}", limit=20, window=60):
            return jsonify({"success": False, "error": "Presence lookup rate limit reached"}), 429
        ids = data.get("wallet_ids")
        if not isinstance(ids, list) or len(ids) > 100 or any(not isinstance(x, str) or not _WALLET_RE.fullmatch(x) for x in ids):
            return jsonify({"success": False, "error": "Invalid identity list"}), 400
        ids = list(dict.fromkeys(x for x in ids if x != requester))
        if not ids:
            return jsonify({"success": True, "presence": {}})
        now = time.time(); placeholders = ",".join("?" for _ in ids)
        device_rows = db.execute(
            f"SELECT wallet_id,state,COUNT(*) AS devices FROM voip_presence_devices WHERE wallet_id IN ({placeholders}) AND expires_at>? GROUP BY wallet_id,state",
            (*ids, now),
        ).fetchall()
        legacy_rows = db.execute(
            f"SELECT wallet_id,state FROM voip_presence WHERE wallet_id IN ({placeholders}) AND expires_at>?",
            (*ids, now),
        ).fetchall()
        active_rows = db.execute(
            f"SELECT caller_id,callee_id FROM voip_calls WHERE state IN ('ringing','accepted','connected') AND (caller_id IN ({placeholders}) OR callee_id IN ({placeholders}))",
            (*ids, *ids),
        ).fetchall()
        states = {wallet_id: set() for wallet_id in ids}
        for row in device_rows + legacy_rows:
            states[row["wallet_id"]].add(row["state"])
        busy_ids = {r["caller_id"] for r in active_rows} | {r["callee_id"] for r in active_rows}
        result = {}
        for wallet_id in ids:
            current = states[wallet_id]
            result[wallet_id] = "busy" if wallet_id in busy_ids or "busy" in current else "online" if "online" in current else "away" if "away" in current else "offline"
        return jsonify({"success": True, "presence": result, "observed_at": int(now)})

    @app.route("/api/voip/history", methods=["POST"])
    def voip_call_history():
        data = _body(); db = _db(); wallet_id = _auth(db, data)
        if not wallet_id:
            return jsonify({"success": False, "error": "Authentication failed"}), 401
        try:
            limit = max(1, min(50, int(data.get("limit", 30))))
            before = int(data.get("before_id", 0) or 0)
        except (TypeError, ValueError):
            return jsonify({"success": False, "error": "Invalid history cursor"}), 400
        rows = db.execute("""SELECT c.rowid AS cursor_id,c.call_id,c.caller_id,c.callee_id,c.state,c.created_at,c.accepted_at,c.connected_at,c.ended_at,
                    c.end_reason,c.billed_seconds
                    FROM voip_calls AS c
                    WHERE (c.caller_id=? OR c.callee_id=?)
                      AND c.state NOT IN ('ringing','accepted','connected')
                      AND (?=0 OR c.rowid<?)
                      AND NOT EXISTS (SELECT 1 FROM voip_call_history_hidden AS h
                                      WHERE h.wallet_id=? AND h.call_id=c.call_id)
                    ORDER BY c.rowid DESC LIMIT ?""",
                    (wallet_id, wallet_id, before, before, wallet_id, limit)).fetchall()
        items = []
        for row in rows:
            outgoing = row["caller_id"] == wallet_id
            items.append({"call_id": row["call_id"], "direction": "outgoing" if outgoing else "incoming",
                "peer_id": row["callee_id"] if outgoing else row["caller_id"], "state": row["state"],
                "created_at": row["created_at"], "connected_at": row["connected_at"], "ended_at": row["ended_at"],
                "end_reason": row["end_reason"], "billed_seconds": int(row["billed_seconds"] or 0),
            "transition_count": int(db.execute("SELECT COUNT(*) FROM voip_call_events WHERE call_id=?", (row["call_id"],)).fetchone()[0]),
            "cursor": int(row["cursor_id"])})
        return jsonify({"success": True, "calls": items, "next_before_id": items[-1]["cursor"] if items else None})

    @app.route("/api/voip/history/<call_id>/delete", methods=["POST"])
    def voip_call_history_delete(call_id):
        data = _body(); db = _db(); wallet_id = _auth(db, data)
        if not wallet_id:
            return jsonify({"success": False, "error": "Authentication failed"}), 401
        call_id = str(call_id or "")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", call_id):
            return jsonify({"success": False, "error": "Invalid call reference"}), 400
        rate_ok = _deps.get("_rate_ok")
        rate_global = _deps.get("_rate_global")
        if rate_global and not rate_global("voip_history_delete", limit=120, window=60):
            return jsonify({"success": False, "error": "History service is busy. Try again shortly."}), 503
        if rate_ok and not rate_ok(f"voip_history_delete:{wallet_id}", limit=30, window=60):
            return jsonify({"success": False, "error": "Too many history changes. Try again shortly."}), 429
        try:
            db.execute("BEGIN IMMEDIATE")
            call = db.execute("SELECT call_id,caller_id,callee_id,state FROM voip_calls WHERE call_id=?",
                              (call_id,)).fetchone()
            if not call or not _is_member(call, wallet_id):
                db.rollback()
                # Do not disclose whether another identity's call exists.
                return jsonify({"success": False, "error": "Call history item not found"}), 404
            if call["state"] in _ACTIVE_STATES:
                db.rollback()
                return jsonify({"success": False, "error": "An active call cannot be removed from history."}), 409
            db.execute("INSERT OR IGNORE INTO voip_call_history_hidden(wallet_id,call_id,hidden_at) VALUES(?,?,?)",
                       (wallet_id, call_id, _iso()))
            db.commit()
        except sqlite3.Error:
            db.rollback()
            return jsonify({"success": False, "error": "Could not update this call history."}), 500
        return jsonify({"success": True, "hidden": True, "call_id": call_id})

    @app.route("/api/voip/recovery", methods=["POST"])
    def voip_recovery_state():
        data = _body(); db = _db(); wallet_id = _auth(db, data)
        if not wallet_id:
            return jsonify({"success": False, "error": "Authentication failed"}), 401
        device_id = _device_for_request(data); tab_id = _tab_for_request(data)
        if not device_id or not tab_id:
            return jsonify({"success": False, "error": "A valid device and tab session are required for recovery."}), 400
        marker = str(data.get("recovery_call_id") or "")
        if marker and (len(marker) > 80 or not re.fullmatch(r"[A-Za-z0-9_-]{16,80}", marker)):
            return jsonify({"success": False, "error": "Invalid recovery marker."}), 400
        now = time.time(); reconciled = []
        db.execute("BEGIN IMMEDIATE")
        if marker:
            call = db.execute("SELECT * FROM voip_calls WHERE call_id=? AND (caller_id=? OR callee_id=?)",
                              (marker, wallet_id, wallet_id)).fetchone()
            if call and call["state"] in _ACTIVE_STATES:
                side = "caller" if call["caller_id"] == wallet_id else "callee"
                owns_device = call[f"{side}_device_id"] and hmac.compare_digest(call[f"{side}_device_id"], device_id)
                owns_tab = call[f"{side}_tab_id"] and hmac.compare_digest(call[f"{side}_tab_id"], tab_id)
                if owns_device and owns_tab:
                    # A full navigation destroys the RTCPeerConnection. Settle only
                    # the last server-confirmed interval; then release all unused reserve.
                    if call["state"] == "connected":
                        _tick_billing(db, call, now)
                        call = db.execute("SELECT * FROM voip_calls WHERE call_id=?", (marker,)).fetchone()
                    if call and call["state"] in _ACTIVE_STATES:
                        _end_call(db, call, "failed", "client_context_restarted", wallet_id)
                        reconciled.append(marker)
        db.execute("DELETE FROM voip_presence_devices WHERE wallet_id=? AND device_id=?", (wallet_id, device_id))
        db.commit()
        active = db.execute("SELECT call_id,state,caller_id,callee_id,created_at,ringing_until,accepted_at,connected_at,caller_device_id,callee_device_id,caller_tab_id,callee_tab_id FROM voip_calls WHERE (caller_id=? OR callee_id=?) AND state IN ('ringing','accepted','connected') ORDER BY created_at DESC LIMIT 10", (wallet_id, wallet_id)).fetchall()
        current_tab_calls = []
        other_tab_calls = []
        other_device_calls = []
        for row in active:
            side = "caller" if row["caller_id"] == wallet_id else "callee"
            owner_device = row[f"{side}_device_id"]
            owner_tab = row[f"{side}_tab_id"]
            item = {"call_id": row["call_id"], "state": row["state"], "role": side, "created_at": row["created_at"]}
            if owner_device == device_id and owner_tab == tab_id:
                current_tab_calls.append(item)
            elif owner_device == device_id:
                other_tab_calls.append(item)
            else:
                other_device_calls.append(item)
        return jsonify({"success": True, "active_calls": current_tab_calls,
                        "other_tab_calls": other_tab_calls, "other_device_calls": other_device_calls,
                        "reconciled_call_ids": reconciled, "server_time": int(now),
                        "recovery_policy": "Only a call explicitly marked by this tab can be closed after a full reload. Sibling tabs and other devices are never ended by a generic recovery scan."})

    @app.route("/api/voip/blocks", methods=["POST"])
    def voip_list_blocks():
        data = _body(); db = _db(); owner = _auth(db, data)
        if not owner:
            return jsonify({"success": False, "error": "Authentication failed"}), 401
        rows = db.execute("SELECT blocked_id FROM voip_blocks WHERE owner_id=? ORDER BY created_at DESC", (owner,)).fetchall()
        return jsonify({"success": True, "blocked_ids": [r[0] for r in rows]})

    @app.route("/api/voip/block", methods=["POST"])
    def voip_block():
        data = _body(); db = _db(); owner = _auth(db, data)
        if not owner:
            return jsonify({"success": False, "error": "Authentication failed"}), 401
        blocked = str(data.get("blocked_id") or "")
        if not _WALLET_RE.fullmatch(blocked) or blocked == owner:
            return jsonify({"success": False, "error": "Invalid identity"}), 400
        db.execute("BEGIN IMMEDIATE")
        try:
            db.execute("INSERT OR IGNORE INTO voip_blocks(owner_id,blocked_id,created_at) VALUES (?,?,?)", (owner, blocked, _iso()))
            # A local block is authoritative in both call directions. Previously only
            # inbound calls were terminated, leaving an outgoing call active after block.
            active = db.execute(
                "SELECT * FROM voip_calls WHERE state IN ('ringing','accepted','connected') "
                "AND ((callee_id=? AND caller_id=?) OR (caller_id=? AND callee_id=?))",
                (owner, blocked, owner, blocked),
            ).fetchall()
            for call in active:
                if call["state"] == "connected":
                    _tick_billing(db, call, time.time())
                    call = db.execute("SELECT * FROM voip_calls WHERE call_id=?", (call["call_id"],)).fetchone()
                if call["caller_id"] == owner:
                    _end_call(db, call, "cancelled", "caller_blocked", owner)
                else:
                    _end_call(db, call, "rejected", "recipient_blocked", owner)
            db.commit()
        except Exception:
            db.rollback()
            raise
        return jsonify({"success": True, "active_calls_terminated": len(active)})

    @app.route("/api/voip/unblock", methods=["POST"])
    def voip_unblock():
        data = _body(); db = _db(); owner = _auth(db, data)
        if not owner:
            return jsonify({"success": False, "error": "Authentication failed"}), 401
        blocked = str(data.get("blocked_id") or "")
        if not _WALLET_RE.fullmatch(blocked):
            return jsonify({"success": False, "error": "Invalid identity"}), 400
        db.execute("DELETE FROM voip_blocks WHERE owner_id=? AND blocked_id=?", (owner, blocked))
        db.commit()
        return jsonify({"success": True})


def _cleanup_one_call(db, call, now_epoch: float | None = None) -> None:
    now = time.time() if now_epoch is None else now_epoch
    if call["state"] == "ringing" and datetime.fromisoformat(call["ringing_until"]) <= _now():
        _end_call(db, call, "missed", "no_answer")
        return
    if call["state"] == "accepted":
        accepted_at = call["accepted_at"]
        try:
            accepted_epoch = datetime.fromisoformat(accepted_at).timestamp() if accepted_at else now
        except Exception:
            accepted_epoch = now
        if now - accepted_epoch > _RECONNECT_GRACE_SEC:
            _end_call(db, call, "failed", "connection_setup_timeout")
    elif call["state"] == "connected":
        caller_stale = not call["caller_heartbeat"] or now - call["caller_heartbeat"] > _RECONNECT_GRACE_SEC
        callee_stale = not call["callee_heartbeat"] or now - call["callee_heartbeat"] > _RECONNECT_GRACE_SEC
        caller_disconnected = bool(call["caller_disconnected_since"] and now - call["caller_disconnected_since"] > _RECONNECT_GRACE_SEC)
        callee_disconnected = bool(call["callee_disconnected_since"] and now - call["callee_disconnected_since"] > _RECONNECT_GRACE_SEC)
        if caller_stale or callee_stale or caller_disconnected or callee_disconnected:
            _end_call(db, call, "ended", "connection_timeout")


def _cleanup_db(db) -> None:
    now = time.time()
    db.execute("DELETE FROM voip_signals WHERE expires_at < ?", (now,))
    db.execute("DELETE FROM voip_presence WHERE expires_at < ?", (now,))
    db.execute("DELETE FROM voip_presence_devices WHERE expires_at < ?", (now,))
    rows = db.execute("SELECT * FROM voip_calls WHERE state IN ('ringing','accepted','connected')").fetchall()
    for call in rows:
        _cleanup_one_call(db, call, now)
    _cleanup_voip_conferences(db, now)
    db.execute("DELETE FROM voip_calls WHERE state NOT IN ('ringing','accepted','connected') AND ended_at < ?",
               ((_now() - timedelta(days=90)).isoformat(),))
    db.commit()


def cleanup_voip_expired() -> None:
    conn = None
    try:
        conn = sqlite3.connect(DB_PATH, timeout=5)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=5000")
        _cleanup_db(conn)
    except Exception as exc:
        print(f"[VOIP] cleanup error: {exc}")
    finally:
        if conn:
            conn.close()
