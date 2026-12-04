"""Provider dispatch for ordinary NESS SUITE native service alerts.

This transport is deliberately separate from NESS Voice's high-priority FCM
and PushKit dispatch. Android receives data-only FCM hints; iOS uses ordinary
APNs alert pushes (never PushKit). Provider acceptance is not device delivery.
"""
from __future__ import annotations
import json
import os
import time
from typing import Any


def _b64url(raw: bytes) -> str:
    import base64
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _fcm_send(token: str, app_id: str, data: dict[str, Any], ttl: int) -> tuple[str, int | None]:
    try:
        import google.auth
        from google.auth.transport.requests import Request
    except Exception as exc:
        raise RuntimeError("FCM transport dependencies unavailable") from exc
    project = os.environ.get("NESS_FCM_PROJECT_ID", "").strip()
    if not project:
        raise RuntimeError("FCM project is not configured")
    credentials, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/firebase.messaging"])
    credentials.refresh(Request())
    if not credentials.token:
        raise RuntimeError("FCM OAuth token unavailable")
    from urllib.request import Request as URLRequest, urlopen
    from urllib.error import HTTPError
    payload = {
        "message": {
            "token": token,
            "data": {str(k): str(v) for k, v in data.items()},
            # Preserve the outbox's actual expiry. Clamping to 60 seconds can
            # extend a nearly-expired business event beyond its authorization
            # window; the client still enforces expires_at as a second gate.
            "android": {"priority": "NORMAL", "ttl": f"{max(1, min(7 * 86400, int(ttl)))}s"},
        }
    }
    req = URLRequest(
        f"https://fcm.googleapis.com/v1/projects/{project}/messages:send",
        data=json.dumps(payload, separators=(",", ":")).encode("utf-8"),
        headers={"Authorization": f"Bearer {credentials.token}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(req, timeout=8) as response:
            return ("accepted", int(response.status)) if 200 <= int(response.status) < 300 else ("retry", int(response.status))
    except HTTPError as exc:
        try:
            body = json.loads(exc.read().decode("utf-8", "replace"))
        except Exception:
            body = {}
        details = body.get("error", {}).get("details", []) if isinstance(body, dict) else []
        codes = {str(item.get("errorCode", "")) for item in details if isinstance(item, dict)}
        status = "invalid" if exc.code == 404 or "UNREGISTERED" in codes else "retry"
        return status, int(exc.code)


def _apns_jwt() -> str:
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
    key_path = os.environ.get("NESS_APNS_AUTH_KEY_PATH", "").strip()
    key_id = os.environ.get("NESS_APNS_KEY_ID", "").strip()
    team_id = os.environ.get("NESS_APNS_TEAM_ID", "").strip()
    if not all((key_path, key_id, team_id)):
        raise RuntimeError("APNs credentials are not configured")
    with open(key_path, "rb") as stream:
        private = serialization.load_pem_private_key(stream.read(16384), password=None)
    if not isinstance(private, ec.EllipticCurvePrivateKey) or not isinstance(private.curve, ec.SECP256R1):
        raise RuntimeError("APNs auth key must be P-256")
    now = int(time.time())
    head = _b64url(json.dumps({"alg": "ES256", "kid": key_id}, separators=(",", ":")).encode())
    claims = _b64url(json.dumps({"iss": team_id, "iat": now}, separators=(",", ":")).encode())
    signing = f"{head}.{claims}".encode("ascii")
    der = private.sign(signing, ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der)
    return signing.decode("ascii") + "." + _b64url(r.to_bytes(32, "big") + s.to_bytes(32, "big"))


def _apns_send(token: str, app_id: str, data: dict[str, Any], ttl: int) -> tuple[str, int | None]:
    try:
        import httpx
    except Exception as exc:
        raise RuntimeError("APNs HTTP/2 dependency unavailable") from exc
    if not app_id or len(app_id) > 255 or not all(part and part.replace("-", "").isalnum() for part in app_id.split(".")):
        raise ValueError("Invalid APNs application topic")
    if len(token) < 64 or len(token) > 128 or len(token) % 2 or any(ch not in "0123456789abcdefABCDEF" for ch in token):
        return "invalid", 400
    topic_override = os.environ.get("NESS_APNS_ALERT_TOPIC", "").strip()
    if topic_override and topic_override != app_id:
        raise ValueError("APNs alert topic must match paired application identifier")
    host = "https://api.sandbox.push.apple.com" if os.environ.get("NESS_APNS_USE_SANDBOX", "0").strip() == "1" else "https://api.push.apple.com"
    # The notification copy is static and generic; no message, invoice, mailbox,
    # file name, contact identity, amount or other private business data is sent.
    payload = {
        "aps": {
            "alert": {"title": "NESS SUITE", "body": "You have a new service alert."},
            "sound": "default",
        },
        "ness": data,
    }
    event_id = str(data.get("event_id", ""))
    if not event_id or len(event_id) > 64 or any(
        ch not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-" for ch in event_id
    ):
        raise ValueError("Invalid APNs collapse identifier")
    headers = {
        "authorization": f"bearer {_apns_jwt()}",
        "apns-push-type": "alert",
        "apns-priority": "10",
        "apns-topic": app_id,
        "apns-collapse-id": event_id,
        "apns-expiration": str(int(time.time()) + max(1, min(7 * 86400, int(ttl)))),
        "content-type": "application/json",
    }
    with httpx.Client(http2=True, timeout=8.0) as client:
        response = client.post(f"{host}/3/device/{token}", headers=headers, json=payload)
    if 200 <= response.status_code < 300:
        return "accepted", int(response.status_code)
    try:
        reason = str(response.json().get("reason", ""))
    except Exception:
        reason = ""
    invalid_reasons = {"BadDeviceToken", "DeviceTokenNotForTopic", "Unregistered"}
    if response.status_code == 410 or (response.status_code == 400 and reason in invalid_reasons):
        return "invalid", int(response.status_code)
    return "retry", int(response.status_code)


def send(provider: str, token: str, app_id: str, data: dict[str, Any], ttl: int) -> tuple[str, int | None]:
    if provider == "fcm":
        return _fcm_send(token, app_id, data, ttl)
    if provider == "apns":
        return _apns_send(token, app_id, data, ttl)
    return "invalid", 400
