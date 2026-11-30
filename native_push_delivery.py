"""Provider delivery for NESS Voice native call wake-up hints.

This module never authorizes or mutates call state. Provider acceptance is not
recipient delivery; only device-signed receipts can report later observations.
"""
from __future__ import annotations
import json, os, time, sqlite3, hashlib
from typing import Callable


def _fcm_send(token: str, data: dict, ttl: int) -> tuple[str, int | None]:
    """Send FCM HTTP v1 data-only high-priority message using ADC/service account."""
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
    body = json.dumps({"message": {"token": token, "data": {k: str(v) for k,v in data.items()},
        "android": {"priority": "HIGH", "ttl": f"{max(1,min(45,int(ttl)))}s"}}}).encode()
    req = URLRequest(f"https://fcm.googleapis.com/v1/projects/{project}/messages:send", data=body,
        headers={"Authorization": f"Bearer {credentials.token}", "Content-Type": "application/json"}, method="POST")
    try:
        with urlopen(req, timeout=5) as response:
            return "accepted", int(response.status)
    except HTTPError as exc:
        try: body = json.loads(exc.read().decode("utf-8", "replace"))
        except Exception: body = {}
        details = body.get("error", {}).get("details", []) if isinstance(body, dict) else []
        codes = {str(x.get("errorCode", "")) for x in details if isinstance(x, dict)}
        invalid = exc.code == 404 or "UNREGISTERED" in codes
        return ("invalid", exc.code) if invalid else ("retry", exc.code)


def _apns_voip_send(token: str, data: dict, ttl: int, app_id: str) -> tuple[str, int | None]:
    """Send PushKit VoIP push. Requires a PushKit token, not a regular APNs token."""
    try:
        import httpx
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
    except Exception as exc:
        raise RuntimeError("APNs HTTP/2 or cryptography dependencies unavailable") from exc
    key_path = os.environ.get("NESS_APNS_AUTH_KEY_PATH", "").strip()
    key_id = os.environ.get("NESS_APNS_KEY_ID", "").strip()
    team_id = os.environ.get("NESS_APNS_TEAM_ID", "").strip()
    topic = os.environ.get("NESS_APNS_VOIP_TOPIC", "").strip()
    if not all((key_path,key_id,team_id,topic)):
        raise RuntimeError("APNs VoIP credentials are not configured")
    if not app_id or topic != app_id + ".voip":
        raise RuntimeError("APNs VoIP topic does not match the paired application identifier")
    with open(key_path, "rb") as f:
        private = serialization.load_pem_private_key(f.read(), password=None)
    if not isinstance(private, ec.EllipticCurvePrivateKey) or not isinstance(private.curve, ec.SECP256R1):
        raise RuntimeError("APNs auth key must be P-256")
    now = int(time.time())
    header = _b64(json.dumps({"alg":"ES256","kid":key_id},separators=(",",":" )).encode())
    claims = _b64(json.dumps({"iss":team_id,"iat":now},separators=(",",":" )).encode())
    signing = f"{header}.{claims}".encode()
    der = private.sign(signing, ec.ECDSA(hashes.SHA256()))
    r,s = decode_dss_signature(der)
    jwt = signing.decode()+"."+_b64(r.to_bytes(32,"big")+s.to_bytes(32,"big"))
    host = "https://api.push.apple.com"
    if os.environ.get("NESS_APNS_USE_SANDBOX", "0").strip() == "1": host = "https://api.sandbox.push.apple.com"
    url = f"{host}/3/device/{token}"
    payload = {"aps":{"content-available":1},"ness":data}
    headers = {"authorization":f"bearer {jwt}","apns-push-type":"voip","apns-priority":"10",
        "apns-topic":topic,"apns-expiration":str(int(now+max(1,min(45,int(ttl))))),"content-type":"application/json"}
    with httpx.Client(http2=True, timeout=5.0) as client:
        response = client.post(url, headers=headers, json=payload)
    if response.status_code == 200: return "accepted", 200
    try: reason = str(response.json().get("reason", ""))
    except Exception: reason = ""
    if response.status_code == 410 or (response.status_code == 400 and reason in {"BadDeviceToken", "DeviceTokenNotForTopic", "Unregistered"}):
        return "invalid", response.status_code
    return "retry", response.status_code


def _b64(value: bytes) -> str:
    import base64
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def dispatch_once(db_path: str, decrypt_token: Callable[[str,str,str],str], limit: int = 20) -> None:
    """Dispatch native call hints independently of Web Push state.

    FCM supports call-stop control hints. APNs VoIP is deliberately limited
    to genuine incoming-call invitations; subsequent lifecycle changes are
    reconciled over the paired device's network connection.
    """
    conn = sqlite3.connect(db_path, timeout=3)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=3000")
    try:
        now = time.time()
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("""INSERT OR IGNORE INTO voip_native_push_delivery(event_id,device_id,state,attempts,next_attempt_at,updated_at)
            SELECT o.event_id,d.device_id,'pending',0,?,? FROM voip_push_outbox o
            JOIN voip_native_devices d ON d.wallet_id=o.recipient_id AND d.state='active'
            WHERE o.expires_at>? AND o.state IN ('pending','sending','sent','dead')
              AND d.push_provider IN ('fcm','apns_voip') AND d.push_token_ciphertext IS NOT NULL
              AND json_valid(o.payload_json)
              AND json_extract(o.payload_json,'$.type') IN ('incoming_call','call_stopped')""", (now, now, now))
        # A stale claim is recoverable; each provider operation has a strict timeout.
        conn.execute("UPDATE voip_native_push_delivery SET state='pending',next_attempt_at=? WHERE state='sending' AND updated_at<?",
                     (now, now - 20))
        batch_limit = max(1, min(100, int(limit)))
        rows = conn.execute("""SELECT x.*,d.wallet_id,d.platform,d.app_id,d.push_provider,d.push_token_ciphertext,
                o.call_id,o.expires_at,o.payload_json
            FROM voip_native_push_delivery x
            JOIN voip_native_devices d ON d.device_id=x.device_id
            JOIN voip_push_outbox o ON o.event_id=x.event_id
            WHERE x.state='pending' AND x.next_attempt_at<=? AND d.state='active' AND o.expires_at>?
            ORDER BY o.created_at LIMIT ?""", (now, now, batch_limit)).fetchall()
        for row in rows:
            conn.execute("UPDATE voip_native_push_delivery SET state='sending',attempts=attempts+1,updated_at=? "
                         "WHERE event_id=? AND device_id=? AND state='pending'",
                         (now, row['event_id'], row['device_id']))
        conn.commit()

        for row in rows:
            status = None
            outcome = 'retry'
            error = None
            try:
                payload = json.loads(row['payload_json'])
                kind = str(payload.get('type') or '')
                if kind not in {'incoming_call', 'call_stopped'}:
                    outcome = 'expired'
                else:
                    live = conn.execute("SELECT state,ringing_until FROM voip_calls WHERE call_id=?",
                                        (row['call_id'],)).fetchone()
                    if not live:
                        outcome = 'expired'
                    elif kind == 'incoming_call' and live['state'] != 'ringing':
                        outcome = 'expired'
                    elif kind == 'call_stopped' and live['state'] == 'ringing':
                        # A stop hint is only valid after the authoritative call
                        # transition has left ringing. Never let a stale control
                        # message silence a still-live invitation.
                        outcome = 'expired'
                    else:
                        ring_exp = 0
                        if kind == 'incoming_call' and live['ringing_until']:
                            from datetime import datetime
                            try:
                                ring_exp = datetime.fromisoformat(live['ringing_until']).timestamp()
                            except Exception:
                                ring_exp = 0
                        # The outbox expiry bounds how long the server may
                        # attempt dispatch; it must not shorten the actual
                        # server-side ringing deadline carried to the device.
                        deadline = ring_exp if kind == 'incoming_call' else float(row['expires_at'])
                        # Apple explicitly reserves PushKit VoIP pushes for
                        # genuine incoming calls. Do not send a second VoIP push
                        # to cancel/end an already-reported call; iOS reconciles
                        # over its authenticated network path and local expiry.
                        if kind == 'call_stopped' and row['push_provider'] == 'apns_voip':
                            outcome = 'suppressed'
                        else:
                            ttl = max(0, min(45, int(deadline - time.time())))
                            if ttl <= 0:
                                outcome = 'expired'
                            else:
                                token = decrypt_token(row['push_token_ciphertext'], row['device_id'], row['push_provider'])
                                hint = {
                                    'type': kind,
                                    'event_id': str(payload.get('event_id') or row['event_id']),
                                    'call_id': str(row['call_id']),
                                    'expires_at': int(deadline),
                                }
                                if kind == 'call_stopped':
                                    hint['reason'] = str(payload.get('reason') or 'ended')[:80]
                                if row['push_provider'] == 'fcm':
                                    outcome, status = _fcm_send(token, hint, ttl)
                                elif row['push_provider'] == 'apns_voip':
                                    outcome, status = _apns_voip_send(token, hint, ttl, row['app_id'])
                                else:
                                    outcome = 'invalid'
            except Exception as exc:
                error = type(exc).__name__

            attempts = int(row['attempts']) + 1
            if outcome == 'retry' and attempts >= 3:
                outcome = 'dead'
            next_at = time.time() + min(8, 2 ** attempts) if outcome == 'retry' else time.time()
            persisted_state = 'pending' if outcome == 'retry' else outcome
            conn.execute("UPDATE voip_native_push_delivery SET state=?,next_attempt_at=?,updated_at=?,last_status=?,last_error=? "
                         "WHERE event_id=? AND device_id=?",
                         (persisted_state, next_at, time.time(), status, error, row['event_id'], row['device_id']))
            if outcome == 'invalid':
                conn.execute("UPDATE voip_native_devices SET push_provider=NULL,push_token_ciphertext=NULL,push_token_hash=NULL,"
                             "push_token_updated_at=NULL,updated_at=? WHERE device_id=?",
                             (time.time(), row['device_id']))
            conn.commit()

        conn.execute("UPDATE voip_native_push_delivery SET state='expired',updated_at=? "
                     "WHERE state IN ('pending','sending') AND event_id IN "
                     "(SELECT event_id FROM voip_push_outbox WHERE expires_at<=?)",
                     (time.time(), time.time()))
        conn.commit()
    finally:
        conn.close()
