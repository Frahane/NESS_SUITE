"""Server-enforced LiveKit SFU adapter for NESS Voice conferences.

Uses LiveKit's documented Twirp RoomService API and HS256 JWT grants with only
Python's standard library. The API secret never leaves this server. No TURN
credentials, participant wallet IDs, or NESS identity keys are sent to clients.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from stat import S_ISREG
from typing import Any


CLIENT_SDK_VERSION = "2.26.2"
CLIENT_SDK_BUNDLE_PATH = (Path(__file__).resolve().parent / "static" / "vendor" /
                           f"livekit-client-{CLIENT_SDK_VERSION}.umd.js")
CLIENT_SDK_MIN_BYTES = 100_000


class SFUError(RuntimeError):
    """A fail-closed media control or configuration failure."""

    def __init__(self, code: str, message: str = "SFU operation failed"):
        super().__init__(message)
        self.code = code


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _json_bytes(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def _jwt(payload: dict, api_key: str, api_secret: str) -> str:
    header = _b64url(_json_bytes({"alg": "HS256", "typ": "JWT"}))
    claims = _b64url(_json_bytes(payload))
    signing_input = f"{header}.{claims}".encode("ascii")
    signature = hmac.new(api_secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    return f"{header}.{claims}.{_b64url(signature)}"


def _env_bool(name: str) -> bool:
    return os.environ.get(name, "0").strip().lower() in {"1", "true", "yes", "on"}


def _local_host(host: str) -> bool:
    host = (host or "").lower().strip("[]")
    return host in {"localhost", "127.0.0.1", "::1"}


@dataclass(frozen=True)
class SFUConfig:
    ws_url: str
    api_url: str
    api_key: str
    api_secret: str
    token_ttl: int
    timeout: float


def config(*, require_enabled: bool = True) -> SFUConfig:
    if require_enabled and not _env_bool("NESS_VOIP_SFU_ENABLED"):
        raise SFUError("SFU_DISABLED", "NESS Voice SFU is disabled by the operator")
    ws_url = os.environ.get("NESS_VOIP_SFU_URL", "").strip().rstrip("/")
    api_url = os.environ.get("NESS_VOIP_SFU_API_URL", "").strip().rstrip("/")
    api_key = os.environ.get("NESS_VOIP_SFU_API_KEY", "").strip()
    api_secret = os.environ.get("NESS_VOIP_SFU_API_SECRET", "").strip()
    if not ws_url or not api_key or len(api_secret) < 32:
        raise SFUError("SFU_NOT_CONFIGURED", "SFU URL and server credentials are not configured")
    parsed = urllib.parse.urlsplit(ws_url)
    if parsed.scheme not in {"wss", "ws"} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise SFUError("SFU_URL_INVALID", "SFU client URL must be a plain ws(s) origin")
    if parsed.scheme == "ws" and not _local_host(parsed.hostname):
        raise SFUError("SFU_TLS_REQUIRED", "Non-loopback SFU endpoints must use WSS")
    if not api_url:
        api_url = ("https://" if parsed.scheme == "wss" else "http://") + parsed.netloc
    api_parsed = urllib.parse.urlsplit(api_url)
    if api_parsed.scheme not in {"https", "http"} or not api_parsed.hostname or api_parsed.username or api_parsed.password or api_parsed.query or api_parsed.fragment:
        raise SFUError("SFU_API_URL_INVALID", "SFU API URL must be an HTTP(S) origin")
    if api_parsed.scheme == "http" and not _local_host(api_parsed.hostname):
        raise SFUError("SFU_TLS_REQUIRED", "Non-loopback SFU API endpoints must use HTTPS")
    ttl_raw = os.environ.get("NESS_VOIP_SFU_TOKEN_TTL_SEC", "60")
    try:
        ttl = int(ttl_raw)
    except (TypeError, ValueError):
        ttl = 0
    try:
        lease = int(os.environ.get("NESS_VOIP_CONFERENCE_MEMBER_LEASE_SEC", "90"))
    except (TypeError, ValueError):
        lease = 0
    if not 30 <= ttl <= 120:
        raise SFUError("SFU_TOKEN_TTL_INVALID", "SFU participant token TTL must be between 30 and 120 seconds")
    if not 45 <= lease <= 600 or ttl > lease - 15:
        raise SFUError("SFU_TOKEN_TTL_EXCEEDS_MEMBER_LEASE",
                       "SFU token TTL must end at least 15 seconds before the conference member lease")
    try:
        timeout = float(os.environ.get("NESS_VOIP_SFU_TIMEOUT_SEC", "4"))
    except (TypeError, ValueError):
        timeout = 0
    if not 1 <= timeout <= 10:
        raise SFUError("SFU_TIMEOUT_INVALID", "SFU control timeout must be between 1 and 10 seconds")
    return SFUConfig(ws_url, api_url, api_key, api_secret, ttl, timeout)


def client_sdk_artifact_ready() -> bool:
    """Verify the locally served browser SDK instead of trusting an env flag alone.

    The expected digest is supplied by the release manifest/operator after the exact
    upstream package has been vendored and independently reviewed. Symlinks, missing
    files, undersized placeholders and malformed digests fail closed.
    """
    if not _env_bool("NESS_VOIP_SFU_CLIENT_SDK_READY"):
        return False
    expected = os.environ.get("NESS_VOIP_SFU_CLIENT_SDK_SHA256", "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        return False
    try:
        info = CLIENT_SDK_BUNDLE_PATH.lstat()
        if not S_ISREG(info.st_mode) or info.st_size < CLIENT_SDK_MIN_BYTES:
            return False
        digest = hashlib.sha256()
        with CLIENT_SDK_BUNDLE_PATH.open("rb") as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(chunk)
        return hmac.compare_digest(digest.hexdigest(), expected)
    except (OSError, RuntimeError):
        return False


def server_image_attested() -> bool:
    """Require an operator attestation for the exact reviewed LiveKit image.

    The NESS API credentials cannot reveal the container image actually running
    on the remote media host. A syntactically valid immutable digest plus an
    explicit operator attestation are therefore mandatory release evidence.
    The attestation must only be set after SBOM/dependency and CVE review.
    """
    digest = os.environ.get("NESS_VOIP_SFU_SERVER_IMAGE_DIGEST", "").strip().lower()
    return (_env_bool("NESS_VOIP_SFU_SERVER_IMAGE_ATTESTED")
            and bool(re.fullmatch(r"sha256:[0-9a-f]{64}", digest)))


def release_ready() -> bool:
    """True only after the cross-platform browser/PWA client and SFU qualify.

    The same local LiveKit JavaScript SDK runs in supported browsers and installed
    PWAs on Android, iOS/iPadOS, macOS, Windows and Linux. A native Android host,
    if an operator maintains one separately, is an optional integration and must
    never gate the browser/PWA release. Browser support is checked at runtime by
    the client. Self-hosted token fencing, server guardrails and the exact server
    image remain mandatory infrastructure gates.
    """
    try:
        config()
    except SFUError:
        return False
    return (_env_bool("NESS_VOIP_SFU_GUARDRAILS_CONFIRMED")
            and server_image_attested()
            and _env_bool("NESS_VOIP_SFU_CLIENT_SDK_READY")
            and client_sdk_artifact_ready()
            and _env_bool("NESS_VOIP_SFU_TOKEN_REVOCATION_READY"))


def room_name(conference_id: str, cfg: SFUConfig | None = None, *, generation: int = 1) -> str:
    """Derive a private LiveKit room name for one authorization generation.

    Rotation creates a new SFU room after restrictive moderation. It fences
    previously refreshed self-hosted participant JWTs: those credentials remain
    bound to the old room and cannot re-enter the new authorization epoch.
    """
    cfg = cfg or config()
    try:
        epoch = int(generation)
    except (TypeError, ValueError):
        raise SFUError("SFU_ROOM_GENERATION_INVALID") from None
    if epoch < 1 or epoch > 2**31 - 1:
        raise SFUError("SFU_ROOM_GENERATION_INVALID")
    source = f"room:{conference_id}:{epoch}"
    digest = hmac.new(cfg.api_secret.encode(), source.encode(), hashlib.sha256).hexdigest()[:36]
    return "nessc_" + digest


def csp_connect_origins() -> tuple[str, ...]:
    """Return exact validated SFU origins for the /voip CSP connect-src list."""
    values = []
    for env_name, allowed in (("NESS_VOIP_SFU_URL", {"wss", "ws"}),
                              ("NESS_VOIP_SFU_API_URL", {"https", "http"})):
        raw = os.environ.get(env_name, "").strip().rstrip("/")
        if not raw:
            continue
        parsed = urllib.parse.urlsplit(raw)
        if (parsed.scheme not in allowed or not parsed.hostname or parsed.username or parsed.password
                or parsed.query or parsed.fragment or parsed.path not in ("", "/")):
            continue
        if parsed.scheme in {"ws", "http"} and not _local_host(parsed.hostname):
            continue
        origin = f"{parsed.scheme}://{parsed.netloc}"
        if origin not in values:
            values.append(origin)
    return tuple(values)


def participant_identity(conference_id: str, wallet_id: str, cfg: SFUConfig | None = None) -> str:
    cfg = cfg or config()
    digest = hmac.new(cfg.api_secret.encode(), ("participant:" + conference_id + ":" + wallet_id).encode(), hashlib.sha256).hexdigest()[:32]
    return "nessp_" + digest


class LiveKitSFU:
    def __init__(self, cfg: SFUConfig | None = None):
        self.cfg = cfg or config()

    def _control_token(self, room: str, *, create: bool = False) -> str:
        now = int(time.time())
        return _jwt({
            "iss": self.cfg.api_key,
            "sub": "ness-voice-control",
            "iat": now,
            "nbf": now - 1,
            "exp": now + 60,
            "jti": _b64url(os.urandom(18)),
            "video": {"room": room, "roomAdmin": True, "roomCreate": bool(create)},
        }, self.cfg.api_key, self.cfg.api_secret)

    def _request(self, method: str, payload: dict, *, create: bool = False) -> dict:
        room = str(payload.get("name") or payload.get("room") or "")
        if not room:
            raise SFUError("SFU_ROOM_REQUIRED")
        url = self.cfg.api_url + "/twirp/livekit.RoomService/" + method
        request = urllib.request.Request(
            url,
            data=_json_bytes(payload),
            headers={
                "Authorization": "Bearer " + self._control_token(room, create=create),
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.cfg.timeout) as response:
                raw = response.read(1024 * 1024)
                if response.status < 200 or response.status >= 300:
                    raise SFUError("SFU_HTTP_ERROR")
        except urllib.error.HTTPError as exc:
            # Do not pass provider response bodies or URLs back to end users.
            if exc.code == 409:
                code = "SFU_ROOM_EXISTS"
            elif exc.code == 404:
                code = "SFU_NOT_FOUND"
            else:
                code = "SFU_UNAVAILABLE" if exc.code >= 500 else "SFU_REJECTED"
            raise SFUError(code, f"LiveKit control request failed ({exc.code})") from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise SFUError("SFU_UNAVAILABLE", "LiveKit control plane is unreachable") from None
        try:
            data = json.loads(raw.decode("utf-8")) if raw else {}
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise SFUError("SFU_BAD_RESPONSE", "LiveKit returned an invalid response") from None
        if not isinstance(data, dict):
            raise SFUError("SFU_BAD_RESPONSE", "LiveKit returned an invalid response")
        return data

    def create_room(self, room: str, capacity: int, ttl_seconds: int) -> None:
        try:
            self._request("CreateRoom", {
                "name": room,
                "emptyTimeout": max(60, min(3600, int(ttl_seconds))),
                "departureTimeout": 20,
                "maxParticipants": max(3, min(8, int(capacity))),
                "metadata": json.dumps({"service": "NESS Voice", "protocol": "conference-v1"}, separators=(",", ":")),
            }, create=True)
        except SFUError as exc:
            # Idempotent recovery: a prior create may have succeeded before NESS
            # lost its HTTP response. Confirm that exact opaque room exists.
            if exc.code != "SFU_ROOM_EXISTS":
                raise
            self._request("ListParticipants", {"room": room})

    def delete_room(self, room: str) -> None:
        try:
            self._request("DeleteRoom", {"room": room}, create=True)
        except SFUError as exc:
            # Delete is idempotent: a lost response may mean the room is already gone.
            if exc.code != "SFU_NOT_FOUND":
                raise

    def list_participants(self, room: str) -> list[dict]:
        data = self._request("ListParticipants", {"room": room})
        participants = data.get("participants", [])
        if not isinstance(participants, list):
            raise SFUError("SFU_BAD_RESPONSE", "LiveKit participant list is invalid")
        return [p for p in participants if isinstance(p, dict) and isinstance(p.get("identity"), str)]

    def remove_participant(self, room: str, identity: str) -> None:
        try:
            self._request("RemoveParticipant", {"room": room, "identity": identity})
        except SFUError as exc:
            # Removal is idempotent when a participant has already disconnected.
            if exc.code != "SFU_NOT_FOUND":
                raise

    def set_permissions(self, room: str, identity: str, *, can_publish: bool,
                        can_subscribe: bool) -> None:
        """Apply the complete server-authoritative voice-only permission set.

        NESS group rooms are audio-only. A speaker may publish only the
        microphone source; camera, screen-share and screen-share-audio remain
        prohibited even if a modified client attempts to publish them. Every
        permission is explicit because omitted LiveKit grants can be permissive.
        """
        self._request("UpdateParticipant", {
            "room": room,
            "identity": identity,
            "permission": {
                "canPublish": bool(can_publish),
                "canPublishData": False,
                "canSubscribe": bool(can_subscribe),
                "canPublishSources": ["MICROPHONE"] if can_publish else [],
            },
        })

    def set_can_publish(self, room: str, identity: str, allowed: bool) -> None:
        # Compatibility wrapper for restrictive/grant call sites. Admitted NESS
        # participants may subscribe; publishing is independently role-gated.
        self.set_permissions(room, identity, can_publish=bool(allowed), can_subscribe=True)

    def participant_token(self, *, room: str, identity: str, display_name: str,
                          role: str) -> tuple[str, int]:
        now = int(time.time())
        expires = now + self.cfg.token_ttl
        token = _jwt({
            "iss": self.cfg.api_key,
            "sub": identity,
            # Do not send a user-entered display name to LiveKit logs/traces.
            "name": "NESS Voice participant",
            "iat": now,
            "nbf": now - 1,
            "exp": expires,
            "jti": _b64url(os.urandom(18)),
            "video": {
                "room": room,
                "roomJoin": True,
                # Bootstrap credentials intentionally carry no media privilege.
                # NESS grants subscribe/publish only after the participant has
                # connected and a fresh DB↔SFU reconciliation confirms membership.
                "canPublish": False,
                "canPublishData": False,
                "canSubscribe": False,
                "canPublishSources": [],
                "canUpdateOwnMetadata": False,
            },
            "metadata": json.dumps({"service": "NESS Voice", "role": role}, separators=(",", ":")),
        }, self.cfg.api_key, self.cfg.api_secret)
        return token, expires
