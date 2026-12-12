from __future__ import annotations

import base64
import hashlib
import hmac
import json
import urllib.error

import pytest

import ness_voice_sfu as sfu_module


def _decode_jwt(token):
    head, claims, signature = token.split(".")
    decode = lambda value: base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    return json.loads(decode(claims)), decode(signature), f"{head}.{claims}".encode("ascii")


def _configure(monkeypatch):
    monkeypatch.setenv("NESS_VOIP_SFU_ENABLED", "1")
    monkeypatch.setenv("NESS_VOIP_SFU_GUARDRAILS_CONFIRMED", "1")
    monkeypatch.setenv("NESS_VOIP_SFU_SERVER_IMAGE_ATTESTED", "1")
    monkeypatch.setenv("NESS_VOIP_SFU_SERVER_IMAGE_DIGEST", "sha256:" + "a" * 64)
    monkeypatch.setenv("NESS_VOIP_SFU_CLIENT_SDK_READY", "1")
    monkeypatch.setenv("NESS_VOIP_SFU_ANDROID_HOST_ATTESTED", "1")
    monkeypatch.setenv("NESS_VOIP_SFU_TOKEN_REVOCATION_READY", "1")
    monkeypatch.setattr(sfu_module, "client_sdk_artifact_ready", lambda: True)
    monkeypatch.setenv("NESS_VOIP_SFU_URL", "wss://media.example.test")
    monkeypatch.setenv("NESS_VOIP_SFU_API_KEY", "NESS_TEST_KEY")
    monkeypatch.setenv("NESS_VOIP_SFU_API_SECRET", "x" * 48)
    monkeypatch.setenv("NESS_VOIP_SFU_TOKEN_TTL_SEC", "60")


def test_client_token_is_room_scoped_short_lived_and_role_limited(monkeypatch):
    _configure(monkeypatch)
    cfg = sfu_module.config()
    token, expires = sfu_module.LiveKitSFU(cfg).participant_token(
        room="opaque-room", identity="opaque-participant", display_name="Guest",
        role="listener",
    )
    payload, signature, signing_input = _decode_jwt(token)
    expected = hmac.new(cfg.api_secret.encode(), signing_input, hashlib.sha256).digest()
    assert hmac.compare_digest(signature, expected)
    assert payload["iss"] == cfg.api_key
    assert payload["sub"] == "opaque-participant"
    assert payload["name"] == "NESS Voice participant"
    assert payload["video"] == {
        "room": "opaque-room", "roomJoin": True, "canPublish": False,
        "canPublishData": False, "canSubscribe": False, "canPublishSources": [],
        "canUpdateOwnMetadata": False,
    }
    assert expires == payload["exp"]
    assert 30 <= payload["exp"] - payload["iat"] <= 120
    assert payload["exp"] - payload["iat"] <= 90 - 15
    assert "wallet" not in token.lower()


def test_control_jwt_has_admin_scope_bound_to_one_room(monkeypatch):
    _configure(monkeypatch)
    client = sfu_module.LiveKitSFU()
    payload, signature, signing_input = _decode_jwt(client._control_token("opaque-room", create=True))
    expected = hmac.new(client.cfg.api_secret.encode(), signing_input, hashlib.sha256).digest()
    assert hmac.compare_digest(signature, expected)
    assert payload["video"] == {"room": "opaque-room", "roomAdmin": True, "roomCreate": True}


def test_non_loopback_plaintext_and_bad_token_ttl_are_rejected(monkeypatch):
    _configure(monkeypatch)
    monkeypatch.setenv("NESS_VOIP_SFU_URL", "ws://media.example.test")
    with pytest.raises(sfu_module.SFUError, match="WSS"):
        sfu_module.config()
    monkeypatch.setenv("NESS_VOIP_SFU_URL", "wss://media.example.test")
    monkeypatch.setenv("NESS_VOIP_SFU_TOKEN_TTL_SEC", "900")
    with pytest.raises(sfu_module.SFUError, match="TTL"):
        sfu_module.config()


def test_twirp_room_service_uses_short_lived_scoped_bearer_and_json(monkeypatch):
    _configure(monkeypatch)
    captured = {}

    class Response:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self, limit): return b'{"participants":[]}'

    def fake_urlopen(request, timeout):
        captured["url"] = request.full_url
        captured["headers"] = dict(request.header_items())
        captured["body"] = json.loads(request.data.decode())
        captured["timeout"] = timeout
        return Response()

    monkeypatch.setattr(sfu_module.urllib.request, "urlopen", fake_urlopen)
    result = sfu_module.LiveKitSFU()._request("ListParticipants", {"room": "opaque-room"})
    assert result == {"participants": []}
    assert captured["url"].endswith("/twirp/livekit.RoomService/ListParticipants")
    assert captured["body"] == {"room": "opaque-room"}
    assert captured["timeout"] == 4.0
    assert any(key.lower() == "authorization" and value.startswith("Bearer ")
               for key, value in captured["headers"].items())


def test_release_gate_requires_explicit_operator_enablement(monkeypatch):
    _configure(monkeypatch)
    assert sfu_module.release_ready() is True
    monkeypatch.setenv("NESS_VOIP_SFU_GUARDRAILS_CONFIRMED", "0")
    assert sfu_module.release_ready() is False
    monkeypatch.setenv("NESS_VOIP_SFU_GUARDRAILS_CONFIRMED", "1")
    monkeypatch.setenv("NESS_VOIP_SFU_SERVER_IMAGE_ATTESTED", "0")
    assert sfu_module.release_ready() is False
    monkeypatch.setenv("NESS_VOIP_SFU_SERVER_IMAGE_ATTESTED", "1")
    monkeypatch.setenv("NESS_VOIP_SFU_CLIENT_SDK_READY", "0")
    assert sfu_module.release_ready() is False
    monkeypatch.setenv("NESS_VOIP_SFU_CLIENT_SDK_READY", "1")
    monkeypatch.setenv("NESS_VOIP_SFU_TOKEN_REVOCATION_READY", "0")
    assert sfu_module.release_ready() is False
    monkeypatch.setenv("NESS_VOIP_SFU_TOKEN_REVOCATION_READY", "1")
    # The universal browser/PWA release gate must not require a native Android
    # wrapper or an APK qualification. Optional native adapters have their own
    # platform-specific checks and cannot block iOS/macOS/Linux/desktop browsers.
    monkeypatch.setenv("NESS_VOIP_SFU_ANDROID_HOST_ATTESTED", "0")
    assert sfu_module.release_ready() is True
    monkeypatch.setenv("NESS_VOIP_SFU_ENABLED", "0")
    assert sfu_module.release_ready() is False


def test_server_image_attestation_rejects_unverifiable_digest(monkeypatch):
    _configure(monkeypatch)
    assert sfu_module.server_image_attested() is True
    monkeypatch.setenv("NESS_VOIP_SFU_SERVER_IMAGE_DIGEST", "latest")
    assert sfu_module.server_image_attested() is False
    monkeypatch.setenv("NESS_VOIP_SFU_SERVER_IMAGE_DIGEST", "sha256:" + "a" * 63 + "z")
    assert sfu_module.server_image_attested() is False
    monkeypatch.setenv("NESS_VOIP_SFU_SERVER_IMAGE_DIGEST", "sha256:" + "a" * 64)
    monkeypatch.setenv("NESS_VOIP_SFU_SERVER_IMAGE_ATTESTED", "0")
    assert sfu_module.server_image_attested() is False


def test_permission_update_sets_every_livekit_grant_dimension(monkeypatch):
    _configure(monkeypatch)
    captured = {}

    class Response:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self, limit): return b"{}"

    def fake_urlopen(request, timeout):
        captured["body"] = json.loads(request.data.decode())
        return Response()

    monkeypatch.setattr(sfu_module.urllib.request, "urlopen", fake_urlopen)
    client = sfu_module.LiveKitSFU()
    client.set_permissions("opaque-room", "opaque-participant",
                           can_publish=True, can_subscribe=True)
    assert captured["body"] == {
        "room": "opaque-room",
        "identity": "opaque-participant",
        "permission": {"canPublish": True, "canPublishData": False, "canSubscribe": True,
                       "canPublishSources": ["MICROPHONE"]},
    }


def test_permission_revocation_clears_every_allowed_publish_source(monkeypatch):
    _configure(monkeypatch)
    captured = []

    class Response:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self, limit): return b"{}"

    def fake_urlopen(request, timeout):
        captured.append(json.loads(request.data.decode()))
        return Response()

    monkeypatch.setattr(sfu_module.urllib.request, "urlopen", fake_urlopen)
    client = sfu_module.LiveKitSFU()
    client.set_permissions("opaque-room", "opaque-participant",
                           can_publish=False, can_subscribe=True)
    assert captured[0]["permission"] == {
        "canPublish": False,
        "canPublishData": False,
        "canSubscribe": True,
        "canPublishSources": [],
    }


def test_bootstrap_token_never_grants_media_even_for_speaker_role(monkeypatch):
    _configure(monkeypatch)
    client = sfu_module.LiveKitSFU()
    token, _ = client.participant_token(
        room="opaque-room", identity="opaque-speaker", display_name="Speaker",
        role="speaker",
    )
    payload, _, _ = _decode_jwt(token)
    assert payload["video"]["roomJoin"] is True
    assert payload["video"]["canPublish"] is False
    assert payload["video"]["canSubscribe"] is False
    assert payload["video"]["canPublishData"] is False
    assert payload["video"]["canPublishSources"] == []


def test_client_sdk_artifact_requires_regular_file_minimum_size_and_exact_sha(monkeypatch, tmp_path):
    bundle = tmp_path / "livekit-client-2.26.2.umd.js"
    content = b"x" * sfu_module.CLIENT_SDK_MIN_BYTES
    bundle.write_bytes(content)
    monkeypatch.setattr(sfu_module, "CLIENT_SDK_BUNDLE_PATH", bundle)
    monkeypatch.setenv("NESS_VOIP_SFU_CLIENT_SDK_READY", "1")
    monkeypatch.setenv("NESS_VOIP_SFU_CLIENT_SDK_SHA256", hashlib.sha256(content).hexdigest())
    assert sfu_module.client_sdk_artifact_ready() is True
    monkeypatch.setenv("NESS_VOIP_SFU_CLIENT_SDK_SHA256", "0" * 64)
    assert sfu_module.client_sdk_artifact_ready() is False
    monkeypatch.setenv("NESS_VOIP_SFU_CLIENT_SDK_SHA256", hashlib.sha256(content).hexdigest())
    bundle.unlink()
    bundle.symlink_to(tmp_path / "missing-target.js")
    assert sfu_module.client_sdk_artifact_ready() is False


def test_room_epoch_derivation_fences_previously_issued_room_credentials(monkeypatch):
    _configure(monkeypatch)
    cfg = sfu_module.config()
    first = sfu_module.room_name("conference_identifier_123456", cfg, generation=1)
    second = sfu_module.room_name("conference_identifier_123456", cfg, generation=2)
    assert first.startswith("nessc_") and second.startswith("nessc_")
    assert first != second
    assert first == sfu_module.room_name("conference_identifier_123456", cfg, generation=1)
    with pytest.raises(sfu_module.SFUError) as error:
        sfu_module.room_name("conference_identifier_123456", cfg, generation=0)
    assert error.value.code == "SFU_ROOM_GENERATION_INVALID"
