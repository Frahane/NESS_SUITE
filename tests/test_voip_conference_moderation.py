"""Integration-style route tests for the NESS Voice conference governance plane."""
from __future__ import annotations

import base64
import secrets
import sqlite3
import time
from datetime import datetime, timezone

import pytest
import voip

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature


def _b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _token() -> str:
    return secrets.token_urlsafe(24)


def _keypair():
    private = ec.generate_private_key(ec.SECP256R1())
    numbers = private.public_key().public_numbers()
    jwk = {"kty": "EC", "crv": "P-256", "x": _b64u(numbers.x.to_bytes(32, "big")),
           "y": _b64u(numbers.y.to_bytes(32, "big"))}
    return private, jwk


def _sign(private, payload):
    der = private.sign(voip._json(payload).encode(), ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der)
    return _b64u(r.to_bytes(32, "big") + s.to_bytes(32, "big"))


class FakeRequest:
    is_json = True
    method = "POST"
    path = "/"
    data = None

    def get_json(self, silent=False):
        return self.data


class FakeApp:
    def __init__(self):
        self.routes = {}

    def route(self, path, methods=None):
        def register(func):
            self.routes[path] = func
            return func
        return register


def _register_identity(request, routes, private, jwk):
    wallet = voip.wallet_id_for_jwk(jwk)
    proof_nonce = _token()
    payload = {"wallet_id": wallet, "public_jwk": jwk, "proof_nonce": proof_nonce,
               "purpose": "NESS-VOICE-IDENTITY-REGISTRATION-v1"}
    request.path = "/api/voip/identity"
    request.method = "POST"
    request.data = dict(payload, proof=_sign(private, payload))
    result = routes["/api/voip/identity"]()
    assert result["success"] is True
    return wallet


def _request(request, path, route, private, wallet, device, tab, extra=None):
    payload = dict(extra or {})
    payload.update({"wallet_id": wallet, "device_id": device, "tab_id": tab,
                    "method": "POST", "path": path, "timestamp": int(time.time()), "nonce": _token()})
    payload["signature"] = _sign(private, payload)
    request.path = path
    request.method = "POST"
    request.data = payload
    result = route()
    if isinstance(result, tuple) and len(result) == 2:
        body, status = result
        return body, status
    return result, 200


@pytest.fixture
def conference_env(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    voip._schema(conn)
    request = FakeRequest()
    monkeypatch.setitem(voip._deps, "request", None)
    app = FakeApp()
    monkeypatch.setattr(voip, "init_voip_schema", lambda: None)
    voip.register(app, {
        "get_db": lambda: conn,
        "jsonify": lambda payload: payload,
        "request": request,
        "HAS_FLASK": False,
        "render_template": None,
        "_rate_ok": lambda *a, **k: True,
        "_rate_key": lambda *a, **k: "conference-test",
        "_rate_global": lambda *a, **k: True,
    })
    identities = {}
    for name in ("owner", "moderator", "speaker", "listener", "intruder"):
        private, jwk = _keypair()
        identities[name] = {"private": private, "jwk": jwk,
                            "wallet": _register_identity(request, app.routes, private, jwk),
                            "device": _token(), "tab": _token()}
    yield conn, request, app, identities
    conn.close()


def _call(env, name, suffix, extra=None):
    conn, request, app, ids = env
    user = ids[name]
    path = "/api/voip/conferences" + suffix
    route = app.routes.get(path)
    route_args = ()
    if route is None:
        # Resolve Flask-style variable route patterns in the lightweight test app.
        parts = suffix.strip("/").split("/")
        if len(parts) >= 2 and parts[0] not in {"create", "join", "list", "invites"}:
            conference_id = parts[0]
            route_key = "/api/voip/conferences/<conference_id>/" + "/".join(parts[1:])
            route = app.routes.get(route_key)
            route_args = (conference_id,)
        if route is None:
            raise AssertionError(f"No route registered for {path}; known routes: {sorted(app.routes)}")
    def invoke():
        return route(*route_args)
    payload = dict(extra or {})
    if path.endswith("/conferences/create") or path.endswith("/invites/create"):
        payload.setdefault("request_id", secrets.token_urlsafe(24))
    return _request(request, path, invoke, user["private"], user["wallet"], user["device"], user["tab"], payload)


def _create(env):
    result, status = _call(env, "owner", "/create", {"request_id": secrets.token_urlsafe(24), "title": "Quarterly review", "display_name": "Host", "max_participants": 4})
    assert status == 201 and result["success"]
    return result["conference"]["conference_id"], result["invite"]["token"]


def _join(env, who, room_id, token):
    return _call(env, who, "/join", {"conference_id": room_id, "invite_token": token, "display_name": who.title()})


def _moderate(env, who, room_id, action, target=None, **extra):
    data = {"action": action, **extra}
    if target:
        data["target_wallet_id"] = env[3][target]["wallet"]
    return _call(env, who, f"/{room_id}/moderate", data)


def test_room_creation_invite_join_waiting_and_moderator_admission(conference_env):
    env = conference_env
    conn, _, _, ids = env
    room_id, token = _create(env)
    joined, status = _join(env, "listener", room_id, token)
    assert status == 202
    assert joined["member_state"] == "waiting"

    state, status = _call(env, "owner", f"/{room_id}/state")
    assert status == 200, result
    assert state["waiting_count"] == 1
    target = ids["listener"]["wallet"]
    admitted, status = _moderate(env, "owner", room_id, "admit", "listener")
    assert status == 200 and admitted["member"]["member_state"] == "active"
    state, _ = _call(env, "owner", f"/{room_id}/state")
    assert any(p["wallet_id"] == target and p["member_state"] == "active" for p in state["participants"])
    assert conn.execute("SELECT COUNT(*) FROM voip_conference_audit WHERE conference_id=?", (room_id,)).fetchone()[0] >= 3


def test_member_cannot_self_admit_or_moderate_and_owner_can_promote_moderator(conference_env):
    env = conference_env
    room_id, token = _create(env)
    assert _join(env, "moderator", room_id, token)[1] == 202
    denied, status = _moderate(env, "moderator", room_id, "admit", "moderator")
    assert status == 403
    promoted, status = _moderate(env, "owner", room_id, "admit", "moderator")
    assert status == 200, result
    promoted, status = _moderate(env, "owner", room_id, "promote_moderator", "moderator")
    assert status == 200 and promoted["member"]["role"] == "moderator"
    assert _moderate(env, "moderator", room_id, "transfer_owner", "owner")[1] == 403


def test_floor_grant_revoke_mute_all_and_hand_raise(conference_env):
    env = conference_env
    room_id, invite = _create(env)
    assert _join(env, "speaker", room_id, invite)[1] == 202
    assert _moderate(env, "owner", room_id, "admit", "speaker")[1] == 200
    raised, status = _call(env, "speaker", f"/{room_id}/heartbeat/raise-hand", {"raised": True})
    assert status == 200 and raised["hand_raised"] is True
    granted, status = _moderate(env, "owner", room_id, "grant_speaker", "speaker")
    assert status == 200, result
    assert granted["member"]["role"] == "speaker"
    assert granted["member"]["is_muted"] == 0
    muted, status = _moderate(env, "owner", room_id, "mute", "speaker")
    assert status == 200 and muted["member"]["is_muted"] == 1
    unmuted, status = _moderate(env, "owner", room_id, "unmute", "speaker")
    assert status == 200 and unmuted["member"]["is_muted"] == 0
    all_muted, status = _moderate(env, "owner", room_id, "mute_all")
    assert status == 200 and all_muted["moderators_exempt"] is True
    state, _ = _call(env, "owner", f"/{room_id}/state")
    member = next(p for p in state["participants"] if p["wallet_id"] == env[3]["speaker"]["wallet"])
    assert member["is_muted"] == 1


def test_locked_room_rejects_join_and_unlock_restores_invitation(conference_env):
    env = conference_env
    room_id, token = _create(env)
    assert _moderate(env, "owner", room_id, "lock")[0]["is_locked"] is True
    assert _join(env, "listener", room_id, token)[1] == 423
    assert _moderate(env, "owner", room_id, "unlock")[0]["is_locked"] is False
    assert _join(env, "listener", room_id, token)[1] == 202


def test_room_invitation_is_shared_with_all_remaining_capacity_and_can_be_revoked(conference_env):
    env = conference_env
    conn = env[0]
    room_id, token = _create(env)  # default capacity is four, including the owner
    invite_row = conn.execute(
        "SELECT max_uses FROM voip_conference_invites WHERE conference_id=? AND revoked_at IS NULL",
        (room_id,),
    ).fetchone()
    assert invite_row["max_uses"] == 3
    assert _join(env, "listener", room_id, token)[1] == 202
    assert _join(env, "speaker", room_id, token)[1] == 202
    assert _join(env, "moderator", room_id, token)[1] == 202
    # The one shared URL cannot be reused beyond the three guest slots.
    assert _join(env, "intruder", room_id, token)[1] == 403
    invite, status = _call(env, "owner", "/invites/create", {"conference_id": room_id, "max_uses": 2, "ttl_seconds": 600})
    assert status == 200, result
    invite_id = invite["invite"]["invite_id"]
    revoked, status = _call(env, "owner", f"/{room_id}/invites/revoke", {"invite_id": invite_id})
    assert status == 200 and revoked["revoked"] is True
    assert _join(env, "intruder", room_id, invite["invite"]["token"])[1] == 403


def test_kick_ban_and_owner_only_unban(conference_env):
    env = conference_env
    room_id, token = _create(env)
    assert _join(env, "listener", room_id, token)[1] == 202
    assert _moderate(env, "owner", room_id, "admit", "listener")[1] == 200
    kicked, status = _moderate(env, "owner", room_id, "kick", "listener", reason="disruptive")
    assert status == 200 and kicked["member"]["member_state"] == "kicked"
    extra, status = _call(env, "owner", "/invites/create", {"conference_id": room_id, "max_uses": 2, "ttl_seconds": 600})
    assert status == 200, result
    assert _join(env, "listener", room_id, extra["invite"]["token"])[1] == 202
    assert _moderate(env, "owner", room_id, "admit", "listener")[1] == 200
    banned, status = _moderate(env, "owner", room_id, "ban", "listener", reason="repeat abuse")
    assert status == 200 and banned["member"]["member_state"] == "banned"
    assert _moderate(env, "owner", room_id, "unban", "listener")[1] == 400  # use dedicated owner endpoint
    unbanned, status = _call(env, "owner", f"/{room_id}/unban", {"target_wallet_id": env[3]["listener"]["wallet"]})
    assert status == 200 and unbanned["unbanned"] is True


def test_moderator_cannot_kick_or_mute_owner_or_other_moderator(conference_env):
    env = conference_env
    room_id, token = _create(env)
    assert _join(env, "moderator", room_id, token)[1] == 202
    assert _moderate(env, "owner", room_id, "admit", "moderator")[1] == 200
    assert _moderate(env, "owner", room_id, "promote_moderator", "moderator")[1] == 200
    # Create a third active member and promote to speaker; a moderator may manage a speaker.
    extra, _ = _call(env, "owner", "/invites/create", {"conference_id": room_id, "max_uses": 3, "ttl_seconds": 600})
    assert _join(env, "speaker", room_id, extra["invite"]["token"])[1] == 202
    assert _moderate(env, "owner", room_id, "admit", "speaker")[1] == 200
    assert _moderate(env, "moderator", room_id, "kick", "owner")[1] == 403
    assert _moderate(env, "moderator", room_id, "mute", "moderator")[1] == 400
    assert _moderate(env, "moderator", room_id, "grant_speaker", "speaker")[1] == 200
    assert _moderate(env, "moderator", room_id, "kick", "speaker")[1] == 200


def test_report_requires_review_and_actioned_requires_actual_kick_or_ban(conference_env):
    env = conference_env
    room_id, token = _create(env)
    assert _join(env, "listener", room_id, token)[1] == 202
    assert _moderate(env, "owner", room_id, "admit", "listener")[1] == 200
    report, status = _call(env, "listener", f"/{room_id}/reports/create", {
        "target_wallet_id": env[3]["owner"]["wallet"], "category": "harassment", "details": "test report"})
    # Reports may not target the room owner; owner is not an eligible moderation target.
    assert status == 201
    owner_report_id = report["report_id"]
    dismissed, status = _call(env, "owner", f"/{room_id}/reports/review", {"report_id": owner_report_id, "state": "dismissed"})
    assert status == 200 and dismissed["state"] == "dismissed"
    # Report another active participant using a third identity.
    extra, _ = _call(env, "owner", "/invites/create", {"conference_id": room_id, "max_uses": 2, "ttl_seconds": 600})
    assert _join(env, "speaker", room_id, extra["invite"]["token"])[1] == 202
    assert _moderate(env, "owner", room_id, "admit", "speaker")[1] == 200
    report, status = _call(env, "listener", f"/{room_id}/reports/create", {
        "target_wallet_id": env[3]["speaker"]["wallet"], "category": "spam", "details": "Repeated unsolicited interruption"})
    assert status == 201
    report_id = report["report_id"]
    resolved, status = _call(env, "owner", f"/{room_id}/reports/review", {"report_id": report_id, "state": "actioned"})
    assert status == 409
    assert _moderate(env, "owner", room_id, "ban", "speaker", reason="report substantiated")[1] == 200
    resolved, status = _call(env, "owner", f"/{room_id}/reports/review", {"report_id": report_id, "state": "actioned"})
    assert status == 200 and resolved["state"] == "actioned"


def test_owner_transfer_and_leave_lifecycle(conference_env):
    env = conference_env
    room_id, token = _create(env)
    assert _join(env, "moderator", room_id, token)[1] == 202
    assert _moderate(env, "owner", room_id, "admit", "moderator")[1] == 200
    assert _moderate(env, "owner", room_id, "promote_moderator", "moderator")[1] == 200
    transferred, status = _moderate(env, "owner", room_id, "transfer_owner", "moderator")
    assert status == 200 and transferred["owner_wallet_id"] == env[3]["moderator"]["wallet"]
    left, status = _call(env, "owner", f"/{room_id}/leave")
    assert status == 200 and left["member_state"] == "left"
    ended, status = _moderate(env, "moderator", room_id, "end")
    assert status == 200 and ended["state"] == "ended"
    archived, status = _call(env, "moderator", f"/{room_id}/state")
    assert status == 200 and archived["archive_read_only"] is True
    audit, status = _call(env, "moderator", f"/{room_id}/audit", {"after": 0, "limit": 50})
    assert status == 200 and any(event["action"] == "conference_ended" for event in audit["events"])
    assert _moderate(env, "moderator", room_id, "lock")[1] == 403


def test_group_audio_start_fails_closed_without_sfu_and_keeps_room_in_lobby(conference_env, monkeypatch):
    monkeypatch.setenv("NESS_VOIP_CONFERENCES_ENABLED", "1")
    monkeypatch.setenv("NESS_VOIP_GROUP_CALLS_ENABLED", "1")
    monkeypatch.setenv("NESS_VOIP_SFU_ENABLED", "0")
    env = conference_env
    # Room governance is intentionally available even when media release is not.
    room_id, token = _create(env)
    joined, join_status = _join(env, "listener", room_id, token)
    assert join_status == 202 and joined["member_state"] == "waiting"
    admitted, admit_status = _moderate(env, "owner", room_id, "admit", "listener")
    assert admit_status == 200 and admitted["member"]["member_state"] == "active"

    result, status = _call(env, "owner", f"/{room_id}/start")
    assert status == 503
    assert result["error_code"] == "GROUP_MEDIA_NOT_READY"
    assert env[0].execute("SELECT state FROM voip_conferences WHERE conference_id=?", (room_id,)).fetchone()[0] == "lobby"


def test_audit_is_append_only_and_visible_only_to_owner_or_moderator(conference_env):
    env = conference_env
    room_id, token = _create(env)
    denied, status = _call(env, "listener", f"/{room_id}/audit", {"after": 0, "limit": 20})
    assert status == 403
    result, status = _call(env, "owner", f"/{room_id}/audit", {"after": 0, "limit": 20})
    assert status == 200 and any(event["action"] == "conference_created" for event in result["events"])
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        env[0].execute("UPDATE voip_conference_audit SET action='tampered' WHERE conference_id=?", (room_id,))


def test_cleanup_expires_stale_members_and_room_leases_with_audit(conference_env):
    env = conference_env
    conn = env[0]
    room_id, token = _create(env)
    assert _join(env, "listener", room_id, token)[1] == 202
    conn.execute("UPDATE voip_conference_members SET last_seen_at=? WHERE conference_id=? AND wallet_id=?",
                 (time.time() - 120, room_id, env[3]["listener"]["wallet"]))
    conn.commit()
    stats = voip._cleanup_voip_conferences(conn, time.time())
    state = conn.execute("SELECT member_state FROM voip_conference_members WHERE conference_id=? AND wallet_id=?",
                         (room_id, env[3]["listener"]["wallet"])).fetchone()[0]
    assert stats["stale_members_released"] == 1
    assert state == "left"
    assert conn.execute("SELECT COUNT(*) FROM voip_conference_audit WHERE conference_id=? AND action='member_lease_expired'", (room_id,)).fetchone()[0] == 1


def test_owner_can_reclaim_stale_room_session_without_reusing_single_use_invite(conference_env):
    env = conference_env
    conn = env[0]
    room_id, token = _create(env)
    conn.execute("UPDATE voip_conference_members SET last_seen_at=? WHERE conference_id=? AND wallet_id=?",
                 (time.time() - 120, room_id, env[3]["owner"]["wallet"]))
    conn.commit()
    voip._cleanup_voip_conferences(conn, time.time())
    reclaimed, status = _join(env, "owner", room_id, token)
    assert status == 200 and reclaimed["session_reclaimed"] is True


def test_join_rejects_blocked_pair_in_same_room(conference_env):
    env = conference_env
    room_id, token = _create(env)
    assert _join(env, "listener", room_id, token)[1] == 202
    conn = env[0]
    conn.execute("INSERT INTO voip_blocks(owner_id,blocked_id,created_at) VALUES(?,?,?)",
                 (env[3]["intruder"]["wallet"], env[3]["listener"]["wallet"], datetime.now(timezone.utc).isoformat()))
    conn.commit()
    invite, status = _call(env, "owner", "/invites/create", {"conference_id": room_id, "max_uses": 2, "ttl_seconds": 600})
    assert status == 200, result
    joined, status = _join(env, "intruder", room_id, invite["invite"]["token"])
    assert status == 403


def test_foreign_room_cannot_be_queried_by_non_member(conference_env):
    env = conference_env
    room_id, _ = _create(env)
    response, status = _call(env, "intruder", f"/{room_id}/state")
    assert status == 403


def test_invitation_inventory_and_temporary_ban_lifecycle(conference_env):
    env = conference_env
    conn, _, _, ids = env
    room_id, initial = _create(env)
    created, status = _call(env, "owner", "/invites/create", {
        "conference_id": room_id, "max_uses": 3, "ttl_seconds": 900
    })
    assert status == 200, result
    invite_id = created["invite"]["invite_id"]
    inventory, status = _call(env, "owner", f"/{room_id}/invites/list")
    assert status == 200, result
    assert any(row["invite_id"] == invite_id and row["status"] == "active" for row in inventory["invites"])
    assert _join(env, "listener", room_id, created["invite"]["token"])[1] == 202
    assert _moderate(env, "owner", room_id, "admit", "listener")[1] == 200
    banned, status = _moderate(env, "owner", room_id, "ban", "listener", reason="temporary timeout", ban_duration_seconds=120)
    assert status == 200 and banned["member"]["member_state"] == "banned"
    assert conn.execute("SELECT expires_at FROM voip_conference_bans WHERE conference_id=? AND wallet_id=?", (room_id, ids["listener"]["wallet"])).fetchone()[0] is not None
    # Expiry is enforced at join time and an expired ban is removed atomically.
    conn.execute("UPDATE voip_conference_bans SET expires_at=? WHERE conference_id=? AND wallet_id=?", (time.time()-1, room_id, ids["listener"]["wallet"]))
    conn.commit()
    second, status = _call(env, "owner", "/invites/create", {"conference_id": room_id, "max_uses": 2, "ttl_seconds": 600})
    assert status == 200, result
    joined, status = _join(env, "listener", room_id, second["invite"]["token"])
    assert status == 202 and joined["member_state"] == "waiting"
    assert conn.execute("SELECT 1 FROM voip_conference_bans WHERE conference_id=? AND wallet_id=?", (room_id, ids["listener"]["wallet"])).fetchone() is None


def test_ended_room_is_read_only_and_owner_can_replay_end(conference_env):
    env = conference_env
    room_id, _ = _create(env)
    ended, status = _moderate(env, "owner", room_id, "end")
    assert status == 200 and ended["state"] == "ended"
    repeated, status = _call(env, "owner", f"/{room_id}/moderate", {"action": "end"})
    # The API must treat the exact owner end retry as an idempotent terminal replay.
    assert status == 200 and repeated["deduplicated"] is True
    assert _moderate(env, "owner", room_id, "unlock")[1] == 403


def test_same_device_can_resume_lease_expired_membership_but_starts_muted(conference_env):
    env = conference_env
    conn, _, _, ids = env
    room_id, token = _create(env)
    assert _join(env, "speaker", room_id, token)[1] == 202
    assert _moderate(env, "owner", room_id, "admit", "speaker")[1] == 200
    assert _moderate(env, "owner", room_id, "grant_speaker", "speaker")[1] == 200
    conn.execute("UPDATE voip_conference_members SET last_seen_at=? WHERE conference_id=? AND wallet_id=?",
                 (time.time() - 120, room_id, ids["speaker"]["wallet"]))
    conn.commit()
    stats = voip._cleanup_voip_conferences(conn, time.time())
    assert stats["stale_members_released"] == 1
    resumed, status = _join(env, "speaker", room_id, token)
    assert status == 200 and resumed["session_resumed"] is True
    assert resumed["member_state"] == "active" and resumed["is_muted"] is True
    row = conn.execute("SELECT member_state,role,is_muted,left_reason FROM voip_conference_members WHERE conference_id=? AND wallet_id=?",
                       (room_id, ids["speaker"]["wallet"])).fetchone()
    assert tuple(row) == ("active", "speaker", 1, "")


def test_voluntary_leave_cannot_use_lease_resume_without_fresh_invite(conference_env):
    env = conference_env
    conn, _, _, ids = env
    room_id, _ = _create(env)
    # This attendee uses a dedicated one-use invite; leaving cannot recycle it.
    single_use, status = _call(env, "owner", "/invites/create", {
        "conference_id": room_id, "max_uses": 1, "ttl_seconds": 600
    })
    assert status == 200
    token = single_use["invite"]["token"]
    assert _join(env, "listener", room_id, token)[1] == 202
    assert _moderate(env, "owner", room_id, "admit", "listener")[1] == 200
    left, status = _call(env, "listener", f"/{room_id}/leave")
    assert status == 200 and left["member_state"] == "left"
    conn.execute("UPDATE voip_conference_members SET last_seen_at=? WHERE conference_id=? AND wallet_id=?",
                 (time.time() - 120, room_id, ids["listener"]["wallet"]))
    conn.commit()
    attempt, status = _join(env, "listener", room_id, token)
    assert status == 403
    assert conn.execute("SELECT left_reason FROM voip_conference_members WHERE conference_id=? AND wallet_id=?",
                        (room_id, ids["listener"]["wallet"])).fetchone()[0] == "voluntary_leave"


def test_lease_expired_resume_does_not_require_an_invitation_token(conference_env):
    env = conference_env
    conn, _, _, ids = env
    room_id, token = _create(env)
    assert _join(env, "listener", room_id, token)[1] == 202
    assert _moderate(env, "owner", room_id, "admit", "listener")[1] == 200
    conn.execute("UPDATE voip_conference_members SET last_seen_at=? WHERE conference_id=? AND wallet_id=?",
                 (time.time() - 120, room_id, ids["listener"]["wallet"]))
    conn.commit()
    voip._cleanup_voip_conferences(conn, time.time())
    resumed, status = _call(env, "listener", "/join", {"conference_id": room_id, "display_name": "Listener"})
    assert status == 200 and resumed["session_resumed"] is True


def test_owner_can_list_and_revoke_active_bans(conference_env):
    env = conference_env
    room_id, invite = _create(env)
    assert _join(env, "listener", room_id, invite)[1] == 202
    assert _moderate(env, "owner", room_id, "admit", "listener")[1] == 200
    banned, status = _moderate(env, "owner", room_id, "ban", "listener", reason="policy violation", ban_duration_seconds=3600)
    assert status == 200 and banned["member"]["member_state"] == "banned"
    listing, status = _call(env, "owner", f"/{room_id}/bans/list")
    assert status == 200 and len(listing["bans"]) == 1
    assert listing["bans"][0]["wallet_id"] == env[3]["listener"]["wallet"]
    assert _call(env, "moderator", f"/{room_id}/bans/list")[1] == 403
    revoked, status = _call(env, "owner", f"/{room_id}/unban", {"target_wallet_id": env[3]["listener"]["wallet"]})
    assert status == 200 and revoked["unbanned"] is True
    listing, status = _call(env, "owner", f"/{room_id}/bans/list")
    assert status == 200 and listing["bans"] == []


def test_audit_uses_newest_first_cursor_pagination_without_duplicates(conference_env):
    env = conference_env
    room_id, _ = _create(env)
    for action in ("lock", "unlock", "mute_all", "lock", "unlock"):
        assert _moderate(env, "owner", room_id, action)[1] == 200
    first, status = _call(env, "owner", f"/{room_id}/audit", {"limit": 3})
    assert status == 200 and len(first["events"]) == 3 and first["has_more"] is True
    ids_first = [event["id"] for event in first["events"]]
    assert ids_first == sorted(ids_first, reverse=True)
    second, status = _call(env, "owner", f"/{room_id}/audit", {"before": first["next_cursor"], "limit": 3})
    assert status == 200 and len(second["events"]) >= 1
    ids_second = [event["id"] for event in second["events"]]
    assert max(ids_second) < min(ids_first)
    assert not set(ids_first).intersection(ids_second)


def test_stale_same_device_tab_rebind_forces_mute_and_lowers_hand(conference_env):
    env = conference_env
    conn, _, _, ids = env
    room_id, token = _create(env)
    assert _join(env, "speaker", room_id, token)[1] == 202
    assert _moderate(env, "owner", room_id, "admit", "speaker")[1] == 200
    assert _moderate(env, "owner", room_id, "grant_speaker", "speaker")[1] == 200
    conn.execute("UPDATE voip_conference_members SET last_seen_at=?,hand_raised=1,is_muted=0 WHERE conference_id=? AND wallet_id=?",
                 (time.time() - 40, room_id, ids["speaker"]["wallet"]))
    conn.commit()
    ids["speaker"]["tab"] = _token()
    rebound, status = _call(env, "speaker", "/join", {"conference_id": room_id, "display_name": "Speaker"})
    assert status == 200 and rebound["session_rebound"] is True and rebound["is_muted"] is True
    row = conn.execute("SELECT is_muted,hand_raised FROM voip_conference_members WHERE conference_id=? AND wallet_id=?",
                       (room_id, ids["speaker"]["wallet"])).fetchone()
    assert tuple(row) == (1, 0)


def test_conference_control_plane_operator_gate_is_explicit_and_fail_closed(conference_env, monkeypatch):
    env = conference_env
    conn = env[0]
    room_id, _ = _create(env)
    before = conn.execute("SELECT COUNT(*) FROM voip_conferences").fetchone()[0]
    monkeypatch.setenv("NESS_VOIP_CONFERENCES_ENABLED", "0")
    result, status = _call(env, "owner", "/create", {"title": "Must not exist", "display_name": "Host", "max_participants": 4})
    assert status == 503 and result["error_code"] == "CONFERENCES_DISABLED"
    assert conn.execute("SELECT COUNT(*) FROM voip_conferences").fetchone()[0] == before


def test_owner_can_cancel_lobby_once_and_closed_archive_is_read_only(conference_env):
    env = conference_env
    room_id, _ = _create(env)
    cancelled, status = _moderate(env, "owner", room_id, "cancel")
    assert status == 200 and cancelled["state"] == "cancelled"
    repeated, status = _call(env, "owner", f"/{room_id}/moderate", {"action": "cancel"})
    assert status == 200 and repeated["deduplicated"] is True
    state, status = _call(env, "owner", f"/{room_id}/state")
    assert status == 200 and state["archive_read_only"] is True
    assert _moderate(env, "owner", room_id, "unlock")[1] == 403


def test_cleanup_closes_expired_live_rooms_and_releases_all_members(conference_env):
    env = conference_env
    conn, _, _, ids = env
    room_id, token = _create(env)
    assert _join(env, "listener", room_id, token)[1] == 202
    assert _moderate(env, "owner", room_id, "admit", "listener")[1] == 200
    conn.execute("UPDATE voip_conferences SET state='live',expires_at=? WHERE conference_id=?", (time.time() - 1, room_id))
    conn.commit()
    result = voip._cleanup_voip_conferences(conn, time.time())
    assert result["expired_rooms_closed"] == 1
    room = conn.execute("SELECT state FROM voip_conferences WHERE conference_id=?", (room_id,)).fetchone()
    assert room["state"] == "ended"
    members = conn.execute("SELECT member_state,is_muted,left_reason FROM voip_conference_members WHERE conference_id=?", (room_id,)).fetchall()
    assert all(row["member_state"] == "left" and row["is_muted"] == 1 and row["left_reason"] == "conference_expired" for row in members)
    assert conn.execute("SELECT COUNT(*) FROM voip_conference_audit WHERE conference_id=? AND action='conference_expired'", (room_id,)).fetchone()[0] == 1


def test_ban_duration_rejects_floats_and_booleans_without_partial_moderation(conference_env):
    env = conference_env
    conn, _, _, ids = env
    room_id, token = _create(env)
    assert _join(env, "listener", room_id, token)[1] == 202
    assert _moderate(env, "owner", room_id, "admit", "listener")[1] == 200
    for invalid in (60.5, True, "60.5", "-60"):
        result, status = _moderate(env, "owner", room_id, "ban", "listener", ban_duration_seconds=invalid)
        assert status == 400
        member = conn.execute("SELECT member_state FROM voip_conference_members WHERE conference_id=? AND wallet_id=?",
                              (room_id, ids["listener"]["wallet"])).fetchone()[0]
        assert member == "active"
        assert conn.execute("SELECT 1 FROM voip_conference_bans WHERE conference_id=? AND wallet_id=?",
                            (room_id, ids["listener"]["wallet"])).fetchone() is None


def test_cleanup_expired_temporary_ban_is_audited_exactly_once(conference_env):
    env = conference_env
    conn, _, _, ids = env
    room_id, invite = _create(env)
    assert _join(env, "listener", room_id, invite)[1] == 202
    assert _moderate(env, "owner", room_id, "admit", "listener")[1] == 200
    assert _moderate(env, "owner", room_id, "ban", "listener", ban_duration_seconds=60)[1] == 200
    conn.execute("UPDATE voip_conference_bans SET expires_at=? WHERE conference_id=? AND wallet_id=?",
                 (time.time() - 1, room_id, ids["listener"]["wallet"]))
    conn.commit()
    first = voip._cleanup_voip_conferences(conn, time.time())
    second = voip._cleanup_voip_conferences(conn, time.time())
    assert first["expired_bans_removed"] == 1
    assert second["expired_bans_removed"] == 0
    count = conn.execute("SELECT COUNT(*) FROM voip_conference_audit WHERE conference_id=? AND action='participant_ban_expired'",
                         (room_id,)).fetchone()[0]
    assert count == 1


def test_room_creation_idempotency_reuses_same_room_and_rotates_lost_initial_invite(conference_env):
    env = conference_env
    conn = env[0]
    request_id = secrets.token_urlsafe(24)
    payload = {"request_id": request_id, "title": "Exactly once room", "display_name": "Host", "max_participants": 4}
    first, status = _call(env, "owner", "/create", payload)
    assert status == 201 and first["replayed"] is False
    second, status = _call(env, "owner", "/create", payload)
    assert status == 200 and second["replayed"] is True
    assert first["conference"]["conference_id"] == second["conference"]["conference_id"]
    assert first["invite"]["token"] != second["invite"]["token"]
    assert first["invite"]["max_uses"] == 3
    assert second["invite"]["max_uses"] == 3
    assert conn.execute("SELECT COUNT(*) FROM voip_conferences WHERE owner_wallet_id=?",
                        (env[3]["owner"]["wallet"],)).fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM voip_conference_invites WHERE conference_id=? AND request_id=? AND revoked_at IS NOT NULL",
                        (second["conference"]["conference_id"], request_id)).fetchone()[0] == 1
    assert _join(env, "listener", second["conference"]["conference_id"], first["invite"]["token"])[1] == 403
    assert _join(env, "listener", second["conference"]["conference_id"], second["invite"]["token"])[1] == 202
    conflict, status = _call(env, "owner", "/create", {**payload, "title": "Different title"})
    assert status == 409 and conflict["error_code"] == "IDEMPOTENCY_CONFLICT"


def test_invite_creation_idempotency_rotates_lost_token_and_rejects_parameter_change(conference_env):
    env = conference_env
    conn = env[0]
    room_id, _ = _create(env)
    request_id = secrets.token_urlsafe(24)
    payload = {"conference_id": room_id, "request_id": request_id, "max_uses": 2, "ttl_seconds": 900}
    first, status = _call(env, "owner", "/invites/create", payload)
    assert status == 200 and first["replayed"] is False
    second, status = _call(env, "owner", "/invites/create", payload)
    assert status == 200 and second["replayed"] is True
    assert first["invite"]["token"] != second["invite"]["token"]
    active_count = conn.execute("SELECT COUNT(*) FROM voip_conference_invites WHERE conference_id=? AND request_id=? AND revoked_at IS NULL",
                                (room_id, request_id)).fetchone()[0]
    assert active_count == 1
    assert _join(env, "listener", room_id, first["invite"]["token"])[1] == 403
    assert _join(env, "listener", room_id, second["invite"]["token"])[1] == 202
    conflict, status = _call(env, "owner", "/invites/create", {**payload, "max_uses": 5})
    assert status == 409 and conflict["error_code"] == "IDEMPOTENCY_CONFLICT"


def test_legacy_invite_schema_migrates_request_id_exactly_once():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    # Simulate the previous control-plane schema before request-id idempotency.
    conn.execute("""CREATE TABLE voip_conference_invites (
        invite_id TEXT PRIMARY KEY,
        conference_id TEXT NOT NULL REFERENCES voip_conferences(conference_id),
        token_hash TEXT NOT NULL UNIQUE,
        created_by TEXT NOT NULL REFERENCES voip_identities(wallet_id),
        max_uses INTEGER NOT NULL CHECK(max_uses BETWEEN 1 AND 24),
        uses_count INTEGER NOT NULL DEFAULT 0 CHECK(uses_count >= 0),
        created_at REAL NOT NULL,
        expires_at REAL NOT NULL,
        revoked_at REAL,
        CHECK(uses_count <= max_uses)
    )""")
    voip_conferences_module = __import__("voip_conferences")
    voip_conferences_module.init_schema(conn)
    columns = [row[1] for row in conn.execute("PRAGMA table_info(voip_conference_invites)")]
    assert columns.count("request_id") == 1
    # Re-running migration must remain idempotent.
    voip_conferences_module.init_schema(conn)
    columns = [row[1] for row in conn.execute("PRAGMA table_info(voip_conference_invites)")]
    assert columns.count("request_id") == 1
    conn.close()


def test_moderation_retries_are_idempotent_after_lost_http_response(conference_env):
    env = conference_env
    conn, _, _, ids = env
    room_id, invite = _create(env)
    assert _join(env, "listener", room_id, invite)[1] == 202

    admitted, status = _moderate(env, "owner", room_id, "admit", "listener")
    assert status == 200, result
    replay, status = _moderate(env, "owner", room_id, "admit", "listener")
    assert status == 200 and replay["deduplicated"] is True

    muted, status = _moderate(env, "owner", room_id, "mute", "listener")
    assert status == 200, result
    replay, status = _moderate(env, "owner", room_id, "mute", "listener")
    assert status == 200 and replay["deduplicated"] is True

    kicked, status = _moderate(env, "owner", room_id, "kick", "listener", reason="spam")
    assert status == 200, result
    replay, status = _moderate(env, "owner", room_id, "kick", "listener", reason="spam")
    assert status == 200 and replay["deduplicated"] is True
    assert conn.execute("SELECT COUNT(*) FROM voip_conference_audit WHERE conference_id=? AND action='kick'",
                        (room_id,)).fetchone()[0] == 1


def test_temporary_ban_retry_requires_same_actor_reason_and_duration(conference_env):
    env = conference_env
    conn, _, _, ids = env
    room_id, invite = _create(env)
    assert _join(env, "listener", room_id, invite)[1] == 202
    assert _moderate(env, "owner", room_id, "admit", "listener")[1] == 200
    first, status = _moderate(env, "owner", room_id, "ban", "listener", reason="cooldown", ban_duration_seconds=3600)
    assert status == 200, result
    replay, status = _moderate(env, "owner", room_id, "ban", "listener", reason="cooldown", ban_duration_seconds=3600)
    assert status == 200 and replay["deduplicated"] is True
    changed, status = _moderate(env, "owner", room_id, "ban", "listener", reason="different", ban_duration_seconds=3600)
    assert status == 409
    changed, status = _moderate(env, "owner", room_id, "ban", "listener", reason="cooldown", ban_duration_seconds=7200)
    assert status == 409
    assert conn.execute("SELECT COUNT(*) FROM voip_conference_audit WHERE conference_id=? AND action='ban'",
                        (room_id,)).fetchone()[0] == 1


def test_owner_transfer_retry_from_former_owner_is_idempotent(conference_env):
    env = conference_env
    room_id, invite = _create(env)
    assert _join(env, "moderator", room_id, invite)[1] == 202
    assert _moderate(env, "owner", room_id, "admit", "moderator")[1] == 200
    assert _moderate(env, "owner", room_id, "promote_moderator", "moderator")[1] == 200
    first, status = _moderate(env, "owner", room_id, "transfer_owner", "moderator")
    assert status == 200, result
    replay, status = _moderate(env, "owner", room_id, "transfer_owner", "moderator")
    assert status == 200 and replay["deduplicated"] is True
    assert env[0].execute("SELECT owner_wallet_id FROM voip_conferences WHERE conference_id=?", (room_id,)).fetchone()[0] == env[3]["moderator"]["wallet"]


def test_deny_and_speaker_floor_retries_are_idempotent(conference_env):
    env = conference_env
    room_id, invite = _create(env)
    assert _join(env, "listener", room_id, invite)[1] == 202
    first, status = _moderate(env, "owner", room_id, "deny", "listener")
    assert status == 200 and first["member"]["member_state"] == "declined"
    replay, status = _moderate(env, "owner", room_id, "deny", "listener")
    assert status == 200 and replay["deduplicated"] is True

    # A second invitation creates a new waiting lifecycle for the same identity.
    new_invite, status = _call(env, "owner", "/invites/create", {
        "conference_id": room_id, "max_uses": 1, "ttl_seconds": 600
    })
    assert status == 200, result
    assert _join(env, "speaker", room_id, new_invite["invite"]["token"])[1] == 202
    assert _moderate(env, "owner", room_id, "admit", "speaker")[1] == 200
    grant, status = _moderate(env, "owner", room_id, "grant_speaker", "speaker")
    assert status == 200, result
    replay, status = _moderate(env, "owner", room_id, "grant_speaker", "speaker")
    assert status == 200 and replay["deduplicated"] is True
    revoke, status = _moderate(env, "owner", room_id, "revoke_speaker", "speaker")
    assert status == 200, result
    replay, status = _moderate(env, "owner", room_id, "revoke_speaker", "speaker")
    assert status == 200 and replay["deduplicated"] is True


def test_leave_and_raise_hand_retries_are_idempotent(conference_env):
    env = conference_env
    room_id, invite = _create(env)
    assert _join(env, "listener", room_id, invite)[1] == 202
    assert _moderate(env, "owner", room_id, "admit", "listener")[1] == 200
    first, status = _call(env, "listener", f"/{room_id}/heartbeat/raise-hand", {"raised": True})
    assert status == 200, result
    replay, status = _call(env, "listener", f"/{room_id}/heartbeat/raise-hand", {"raised": True})
    assert status == 200 and replay["deduplicated"] is True
    left, status = _call(env, "listener", f"/{room_id}/leave")
    assert status == 200, result
    replay, status = _call(env, "listener", f"/{room_id}/leave")
    assert status == 200 and replay["deduplicated"] is True


def test_invite_revocation_and_unban_retries_are_idempotent(conference_env):
    env = conference_env
    room_id, invite = _create(env)
    created, status = _call(env, "owner", "/invites/create", {
        "conference_id": room_id, "max_uses": 1, "ttl_seconds": 600
    })
    assert status == 200, result
    invite_id = created["invite"]["invite_id"]
    revoked, status = _call(env, "owner", f"/{room_id}/invites/revoke", {"invite_id": invite_id})
    assert status == 200 and revoked["revoked"] is True
    replay, status = _call(env, "owner", f"/{room_id}/invites/revoke", {"invite_id": invite_id})
    assert status == 200 and replay["deduplicated"] is True

    assert _join(env, "listener", room_id, invite)[1] == 202
    assert _moderate(env, "owner", room_id, "admit", "listener")[1] == 200
    assert _moderate(env, "owner", room_id, "ban", "listener", reason="policy")[1] == 200
    first, status = _call(env, "owner", f"/{room_id}/unban", {"target_wallet_id": env[3]["listener"]["wallet"]})
    assert status == 200 and first["unbanned"] is True
    replay, status = _call(env, "owner", f"/{room_id}/unban", {"target_wallet_id": env[3]["listener"]["wallet"]})
    assert status == 200 and replay["deduplicated"] is True


def test_report_creation_and_resolution_retries_are_idempotent(conference_env):
    env = conference_env
    room_id, invite = _create(env)
    extra, status = _call(env, "owner", "/invites/create", {"conference_id": room_id, "max_uses": 2, "ttl_seconds": 600})
    assert status == 200, result
    assert _join(env, "listener", room_id, extra["invite"]["token"])[1] == 202
    assert _moderate(env, "owner", room_id, "admit", "listener")[1] == 200
    assert _join(env, "speaker", room_id, extra["invite"]["token"])[1] == 202
    assert _moderate(env, "owner", room_id, "admit", "speaker")[1] == 200
    payload = {"target_wallet_id": env[3]["speaker"]["wallet"], "category": "spam", "details": "Repeated interruption"}
    first, status = _call(env, "listener", f"/{room_id}/reports/create", payload)
    assert status == 201
    replay, status = _call(env, "listener", f"/{room_id}/reports/create", payload)
    assert status == 200 and replay["deduplicated"] is True and replay["report_id"] == first["report_id"]
    resolved, status = _call(env, "owner", f"/{room_id}/reports/review", {"report_id": first["report_id"], "state": "dismissed"})
    assert status == 200, result
    replay, status = _call(env, "owner", f"/{room_id}/reports/review", {"report_id": first["report_id"], "state": "dismissed"})
    assert status == 200 and replay["deduplicated"] is True


def _grant_group_subscription(conn, owner_wallet_id, *, expires_at=None):
    now = time.time()
    intent_id = "test-intent-" + secrets.token_urlsafe(18)
    subscription_id = "test-sub-" + secrets.token_urlsafe(18)
    tx_hash = "ab" * 32
    created_iso = datetime.fromtimestamp(now, timezone.utc).isoformat()
    expiry = now + 30 * 24 * 60 * 60 if expires_at is None else float(expires_at)
    conn.execute(
        "INSERT INTO voip_group_subscription_payments"
        "(intent_id,owner_wallet_id,plan,amount_nch,state,tx_hash,subscription_id,created_at,expires_at,paid_at) "
        "VALUES(?,?, 'monthly',1000,'paid',?,?,?, ?,?)",
        (intent_id, owner_wallet_id, tx_hash, subscription_id, created_iso, created_iso,
         created_iso),
    )
    conn.execute(
        "INSERT INTO voip_group_subscriptions"
        "(subscription_id,owner_wallet_id,intent_id,tx_hash,amount_nch,starts_at,expires_at,created_at) "
        "VALUES(?,?,?,?,1000,?,?,?)",
        (subscription_id, owner_wallet_id, intent_id, tx_hash, min(now - 100, expiry - 1), expiry, now),
    )
    conn.commit()
    return subscription_id


def _configure_livekit(monkeypatch, *, client_ready=True, rate=60):
    import ness_voice_sfu
    monkeypatch.setenv("NESS_VOIP_SFU_ENABLED", "1")
    monkeypatch.setenv("NESS_VOIP_SFU_URL", "wss://media.example.test")
    monkeypatch.setenv("NESS_VOIP_SFU_API_KEY", "NESS_TEST_KEY")
    monkeypatch.setenv("NESS_VOIP_SFU_API_SECRET", "k" * 48)
    monkeypatch.setenv("NESS_VOIP_SFU_API_URL", "https://media.example.test")
    monkeypatch.setenv("NESS_VOIP_SFU_TOKEN_TTL_SEC", "60")
    monkeypatch.setenv("NESS_VOIP_SFU_TIMEOUT_SEC", "2")
    monkeypatch.setenv("NESS_VOIP_SFU_GUARDRAILS_CONFIRMED", "1")
    monkeypatch.setenv("NESS_VOIP_SFU_SERVER_IMAGE_ATTESTED", "1")
    monkeypatch.setenv("NESS_VOIP_SFU_SERVER_IMAGE_DIGEST", "sha256:" + "a" * 64)
    monkeypatch.setenv("NESS_VOIP_SFU_CLIENT_SDK_READY", "1" if client_ready else "0")
    monkeypatch.setenv("NESS_VOIP_SFU_ANDROID_HOST_ATTESTED", "1")
    monkeypatch.setattr(ness_voice_sfu, "client_sdk_artifact_ready", lambda: client_ready)
    monkeypatch.setenv("NESS_VOIP_SFU_TOKEN_REVOCATION_READY", "1")
    monkeypatch.setenv("NESS_VOIP_GROUP_CALLS_ENABLED", "1")
    monkeypatch.setenv("NESS_VOIP_GROUP_SUBSCRIPTION_PRICE_USDT", "5.00")
    monkeypatch.setenv("NESS_VOIP_GROUP_SUBSCRIPTION_DAYS", "30")
    return ness_voice_sfu


def test_livekit_start_invite_admit_and_listener_token_are_server_scoped(conference_env, monkeypatch):
    from types import SimpleNamespace
    sfu_module = _configure_livekit(monkeypatch)
    conn, _, _, ids = conference_env
    # Owner is entitled by the monthly subscription, not by Voice credits.
    # Invitee has an explicit zero-balance wallet and must still join for free.
    conn.execute("UPDATE voip_wallets SET balance_seconds=0,reserved_seconds=0,fractional_millis=0 WHERE wallet_id IN (?,?)",
                 (ids["owner"]["wallet"], ids["listener"]["wallet"]))
    _grant_group_subscription(conn, ids["owner"]["wallet"])

    state = {"created": [], "deleted": [], "permissions": [], "removed": []}
    class FakeSFU:
        def __init__(self):
            self.cfg = SimpleNamespace(api_secret="k" * 48, api_key="NESS_TEST_KEY",
                                       ws_url="wss://media.example.test", token_ttl=60)
        def create_room(self, room, capacity, ttl):
            state["created"].append((room, capacity))
        def delete_room(self, room):
            state["deleted"].append(room)
        def list_participants(self, room):
            return []
        def set_can_publish(self, room, identity, allowed):
            state["permissions"].append((identity, allowed))
        def remove_participant(self, room, identity):
            state["removed"].append(identity)
        def participant_token(self, **kwargs):
            return "test-token", int(time.time()) + 60
    monkeypatch.setattr(sfu_module, "LiveKitSFU", FakeSFU)

    room_id, _ = _create(conference_env)
    started, status = _call(conference_env, "owner", f"/{room_id}/start")
    assert status == 200 and started["media_provider"] == "livekit"
    assert started["media_state"] == "ready" and state["created"]

    invite, status = _call(conference_env, "owner", "/invites/create", {
        "conference_id": room_id, "max_uses": 1, "ttl_seconds": 600,
    })
    assert status == 200, result
    joined, status = _join(conference_env, "listener", room_id, invite["invite"]["token"])
    assert status == 202 and joined["member_state"] == "waiting"
    admitted, status = _moderate(conference_env, "owner", room_id, "admit", "listener")
    assert status == 200, result
    token, status = _call(conference_env, "listener", f"/{room_id}/media/token")
    assert status == 200, result
    assert token["provider"] == "livekit" and token["token"] == "test-token"
    assert token["permissions"] == {"can_publish": False, "can_subscribe": False, "can_publish_data": False}
    assert token["server_authorization_pending"] is True
    assert token["identity"].startswith("nessp_")
    assert ids["listener"]["wallet"] not in token["identity"]
    guest_wallet = conn.execute("SELECT balance_seconds,reserved_seconds,fractional_millis FROM voip_wallets WHERE wallet_id=?",
                                (ids["listener"]["wallet"],)).fetchone()
    assert tuple(guest_wallet) == (0, 0, 0)
    owner_wallet = conn.execute("SELECT balance_seconds,reserved_seconds,fractional_millis FROM voip_wallets WHERE wallet_id=?",
                                (ids["owner"]["wallet"],)).fetchone()
    assert tuple(owner_wallet) == (0, 0, 0)


def test_group_subscription_status_exposes_initiator_only_payer_and_no_fake_usdt_value(conference_env, monkeypatch):
    _configure_livekit(monkeypatch)
    monkeypatch.setenv("NESS_XBTS_ORACLE_ENABLED", "0")
    conn, request, app, ids = conference_env
    path = "/api/voip/group-subscription/status"
    result, status = _request(request, path, app.routes[path], ids["owner"]["private"],
                             ids["owner"]["wallet"], ids["owner"]["device"], ids["owner"]["tab"])
    assert status == 200 and result["success"] is True
    assert "price_usdt" not in result["subscription"]
    assert "market_value_usdt" not in result["subscription"]
    assert result["subscription"]["price_nch"] is None
    assert result["subscription"]["duration_days"] == 30
    assert result["subscription"]["active"] is False
    assert result["subscription"]["sales_available"] is False
    assert result["subscription"]["control_plane_available"] is True
    assert result["billing"] == {"payer": "initiator_only", "invitees_pay": False}


def test_group_subscription_sales_require_live_xbts_market_and_media_payment_qualification(conference_env, monkeypatch):
    import ness_voice_sfu
    import voip_conferences as conference_routes
    _configure_livekit(monkeypatch)
    monkeypatch.setenv("NESS_VOIP_GROUP_SUBSCRIPTION_SALES_ENABLED", "1")
    monkeypatch.setenv("NESS_VOIP_GROUP_SUBSCRIPTION_PAYMENT_BINDING_CONFIRMED", "1")
    monkeypatch.setattr(conference_routes, "get_xbts_oracle_status", lambda: {
        "enabled": True, "pricing_activation_confirmed": True, "quote_ttl_seconds": 600,
    })
    monkeypatch.setattr(conference_routes, "get_xbts_settlement_quote", lambda *args, **kwargs: {
        "success": True, "asset": "NCH", "pricing_available": True,
        "token_amount_due": "512500", "amount_due_atomic_units": 512500, "settlement_precision": 0,
        "catalog_price_usdt": "5", "target_usdt_with_buffer": "5.125",
        "execution_buffer_bps": 250, "usdt_asset": "XBTSX.USDT", "usdt_asset_id": "1.3.5589",
        "market_value_usdt": "5.125", "effective_usdt_per_asset": "0.00001",
        "route": "direct", "production_eligible": True, "route_is_atomic": True,
        "head_block_number": 123456, "head_block_time": "2026-12-09T12:00:00Z",
        "checked_at_utc": "2026-12-09T12:00:01Z", "quote_expires_at": "2026-12-09T12:10:01Z",
        "book_sha256": "a" * 64, "source": "XBTS_BITSHARES_ONCHAIN_ORDERBOOK",
    })

    # The payment primitives are wired, but a 30-day product must not be sold
    # while the group audio service itself cannot be started.
    for name in (
        "_claim_tx", "_tx_already_used", "verify_nch_payment_on_chain",
        "_payment_intent_verification_policy", "_payment_intent_snapshot_unchanged",
        "_persist_verified_payment_address_credit", "_record_payment_address_credit",
        "_normalize_txid", "_is_plausible_txid", "ExplorerUnavailable",
        "PaymentVerificationError",
    ):
        monkeypatch.setitem(voip._deps, name, lambda *args, **kwargs: None)

    conn, request, app, ids = conference_env
    path = "/api/voip/group-subscription/status"
    monkeypatch.setattr(ness_voice_sfu, "release_ready", lambda: False)
    blocked, status = _request(request, path, app.routes[path], ids["owner"]["private"],
                               ids["owner"]["wallet"], ids["owner"]["device"], ids["owner"]["tab"])
    assert status == 200
    assert blocked["subscription"]["sales_available"] is False
    assert blocked["subscription"]["media_release_ready"] is False

    monkeypatch.setattr(ness_voice_sfu, "release_ready", lambda: True)
    ready, status = _request(request, path, app.routes[path], ids["owner"]["private"],
                             ids["owner"]["wallet"], ids["owner"]["device"], ids["owner"]["tab"])
    assert status == 200
    assert ready["subscription"]["sales_available"] is True
    assert ready["subscription"]["media_release_ready"] is True




def test_public_settlement_quote_endpoint_does_not_expose_private_catalogue_anchors(conference_env):
    conn, request, app, ids = conference_env
    request.args = {"asset": "NCH", "price_usdt": "5.00"}
    result, status = app.routes["/api/economics/settlement-quote"]()
    assert status == 404
    assert result["success"] is False
    assert result["error_code"] == "NOT_FOUND"
    assert "catalog_price_usdt" not in result
    assert "amount_due_atomic_units" not in result


def test_public_market_value_endpoint_does_not_expose_usdt_valuation(conference_env):
    conn, request, app, ids = conference_env
    request.args = {"asset": "NCH", "amount": "2500000"}
    result, status = app.routes["/api/economics/market-value"]()
    assert status == 404
    assert result["success"] is False
    assert result["error_code"] == "NOT_FOUND"
    assert "market_value_usdt" not in result


def test_group_checkout_stores_immutable_live_xbts_market_snapshot(conference_env, monkeypatch):
    import voip_conferences as conference_routes
    _configure_livekit(monkeypatch)
    monkeypatch.setenv("NESS_VOIP_GROUP_SUBSCRIPTION_PRICE_USDT", "5.00")
    monkeypatch.setenv("NESS_VOIP_GROUP_SUBSCRIPTION_SALES_ENABLED", "1")
    monkeypatch.setenv("NESS_VOIP_GROUP_SUBSCRIPTION_PAYMENT_BINDING_CONFIRMED", "1")
    monkeypatch.setattr(conference_routes, "_group_sfu_policy", lambda: (True, "5.00", "ready"))
    monkeypatch.setattr(conference_routes, "get_xbts_oracle_status", lambda: {
        "enabled": True, "pricing_activation_confirmed": True, "quote_ttl_seconds": 600,
    })
    from datetime import datetime, timedelta, timezone
    quote_expiry = (datetime.now(timezone.utc) + timedelta(minutes=9)).isoformat().replace("+00:00", "Z")
    market_quote = {
        "success": True, "asset": "NCH", "pricing_available": True,
        "production_eligible": False, "market_capacity_sufficient": False,
        "token_amount_due": "512500", "amount_due_atomic_units": 512500, "settlement_precision": 0,
        "catalog_price_usdt": "5", "target_usdt_with_buffer": "5.125",
        "execution_buffer_bps": 250, "usdt_asset": "XBTSX.USDT", "usdt_asset_id": "1.3.5589",
        "market_value_usdt": "5.125", "effective_usdt_per_asset": "0.00001",
        "route": "direct", "production_eligible": True, "route_is_atomic": True,
        "head_block_number": 116821234, "head_block_time": "2026-12-09T17:00:00Z",
        "checked_at_utc": "2026-12-09T17:00:01Z", "quote_expires_at": quote_expiry,
        "book_sha256": "b" * 64, "source": "XBTS_BITSHARES_ONCHAIN_ORDERBOOK",
    }
    monkeypatch.setattr(conference_routes, "get_xbts_settlement_quote", lambda *args, **kwargs: market_quote)
    for name in (
        "_claim_tx", "_tx_already_used", "verify_nch_payment_on_chain",
        "_payment_intent_verification_policy", "_payment_intent_snapshot_unchanged",
        "_persist_verified_payment_address_credit", "_record_payment_address_credit",
        "_normalize_txid", "_is_plausible_txid", "ExplorerUnavailable",
        "PaymentVerificationError",
    ):
        monkeypatch.setitem(voip._deps, name, lambda *args, **kwargs: None)

    def fake_persist(db, **kwargs):
        return {
            "intent_id": kwargs["intent_id"], "amount_nch": kwargs["amount_nch"],
            "pay_address": "NCH_TEST_RECEIVE_ADDRESS", "expires_at": kwargs["expires_at"],
            "address_source": "xpub", "status": "pending", "resumed": False,
        }
    monkeypatch.setattr(conference_routes, "persist_payment_intent", fake_persist)

    conn, request, app, ids = conference_env
    route = app.routes["/api/voip/group-subscription/intent"]
    result, status = _request(request, "/api/voip/group-subscription/intent", route,
                              ids["owner"]["private"], ids["owner"]["wallet"],
                              ids["owner"]["device"], ids["owner"]["tab"],
                              {"checkout_key": "g" * 48})
    assert status == 200 and result["success"] is True
    assert result["amount_nch"] == 512_500
    assert "catalog_price_usdt" not in result
    assert "market_value_usdt" not in result
    assert result["amount_nch"] == 512500
    saved = conn.execute("SELECT * FROM voip_group_subscription_payments WHERE intent_id=?",
                         (result["intent_id"],)).fetchone()
    assert saved["catalog_price_usdt"] == "5"
    assert saved["target_usdt_with_buffer"] == "5.125"
    assert saved["execution_buffer_bps"] == 250
    assert saved["market_asset_id"] == "1.3.5589"
    assert saved["market_value_usdt"] == "5.125"
    assert saved["market_route"] == "direct"
    assert saved["market_block_number"] == 116821234
    assert saved["market_book_sha256"] == "b" * 64
    assert "market_quote_expires_at" not in result


def test_group_checkout_resumes_existing_intent_without_requiring_live_xbts(conference_env, monkeypatch):
    import hashlib
    import voip_conferences as conference_routes
    conn, request, app, ids = conference_env
    wallet = ids["owner"]["wallet"]
    checkout_key = "r" * 48
    checkout_owner = f"voip_group:{wallet}"
    key_hash = hashlib.sha256(checkout_key.encode("ascii")).hexdigest()
    conn.execute("CREATE TABLE payment_checkout_keys (product TEXT,checkout_owner TEXT,checkout_key_hash TEXT,intent_id TEXT,plan TEXT,amount_nch INTEGER,created_at TEXT)")
    conn.execute("INSERT INTO payment_checkout_keys VALUES('voip_group',?,?,?,'monthly',5000000,'2026-12-09T00:00:00Z')",
                 (checkout_owner, key_hash, "existing-group-intent"))
    conn.execute("""INSERT INTO voip_group_subscription_payments
        (intent_id,owner_wallet_id,plan,amount_nch,state,created_at,expires_at)
        VALUES(?,?, 'monthly',5000000,'pending','2026-12-09T00:00:00Z','2026-12-09T23:00:00Z')""",
        ("existing-group-intent", wallet))
    conn.commit()
    monkeypatch.setattr(conference_routes, "get_xbts_oracle_status", lambda: {"enabled": False})
    monkeypatch.setattr(conference_routes, "get_xbts_settlement_quote",
                        lambda *args, **kwargs: pytest.fail("market oracle must not be called for an existing idempotent checkout"))
    monkeypatch.setattr(conference_routes, "persist_payment_intent", lambda db, **kwargs: {
        "intent_id": "existing-group-intent", "amount_nch": 5_000_000,
        "pay_address": "NCH_EXISTING_RECEIVE_ADDRESS", "expires_at": "2026-12-09T23:00:00Z",
        "address_source": "xpub", "status": "pending", "resumed": True,
    })
    route = app.routes["/api/voip/group-subscription/intent"]
    result, status = _request(request, "/api/voip/group-subscription/intent", route,
                              ids["owner"]["private"], wallet, ids["owner"]["device"], ids["owner"]["tab"],
                              {"checkout_key": checkout_key})
    assert status == 200 and result["success"] is True
    assert result["resumed"] is True
    assert "market_value_usdt" not in result
    assert "catalog_price_usdt" not in result


def test_sfu_client_sdk_gate_keeps_start_closed_even_if_server_is_configured(conference_env, monkeypatch):
    _configure_livekit(monkeypatch, client_ready=False)
    room_id, _ = _create(conference_env)
    result, status = _call(conference_env, "owner", f"/{room_id}/start")
    assert status == 503
    assert result["reason"] == "sfu_client_sdk_not_qualified"
    assert conference_env[0].execute("SELECT state FROM voip_conferences WHERE conference_id=?", (room_id,)).fetchone()[0] == "lobby"


def test_sfu_token_revocation_gate_keeps_start_closed_even_with_client_sdk(conference_env, monkeypatch):
    _configure_livekit(monkeypatch)
    monkeypatch.setenv("NESS_VOIP_SFU_TOKEN_REVOCATION_READY", "0")
    room_id, _ = _create(conference_env)
    result, status = _call(conference_env, "owner", f"/{room_id}/start")
    assert status == 503
    assert result["reason"] == "sfu_token_revocation_not_qualified"
    assert conference_env[0].execute("SELECT state FROM voip_conferences WHERE conference_id=?", (room_id,)).fetchone()[0] == "lobby"


def test_start_requires_active_owner_subscription_even_when_sfu_is_qualified(conference_env, monkeypatch):
    from types import SimpleNamespace
    sfu_module = _configure_livekit(monkeypatch)
    state = {"created": []}
    class FakeSFU:
        def __init__(self):
            self.cfg = SimpleNamespace(api_secret="k" * 48, api_key="NESS_TEST_KEY",
                                       ws_url="wss://media.example.test", token_ttl=60)
        def create_room(self, room, capacity, ttl): state["created"].append(room)
    monkeypatch.setattr(sfu_module, "LiveKitSFU", FakeSFU)
    room_id, _ = _create(conference_env)
    result, status = _call(conference_env, "owner", f"/{room_id}/start")
    assert status == 402 and result["error_code"] == "GROUP_SUBSCRIPTION_REQUIRED"
    assert state["created"] == []
    assert conference_env[0].execute("SELECT state FROM voip_conferences WHERE conference_id=?", (room_id,)).fetchone()[0] == "lobby"


def test_heartbeat_returns_cleanly_after_subscription_expiry_deletes_livekit_room(conference_env, monkeypatch):
    from types import SimpleNamespace
    import ness_voice_sfu
    _configure_livekit(monkeypatch)
    conn, _, _, ids = conference_env
    room_id, _ = _create(conference_env)
    subscription_id = _grant_group_subscription(conn, ids["owner"]["wallet"], expires_at=time.time() - 5)
    conn.execute("UPDATE voip_conferences SET state='live',media_provider='sfu',media_state='ready',"
                 "sfu_room_name='opaque-room',owner_subscription_id=? WHERE conference_id=?",
                 (subscription_id, room_id))
    conn.commit()
    deleted = []
    class FakeSFU:
        def __init__(self):
            self.cfg = SimpleNamespace(api_secret="k" * 48)
        def list_participants(self, room): return []
        def delete_room(self, room): deleted.append(room)
    monkeypatch.setattr(ness_voice_sfu, "LiveKitSFU", FakeSFU)
    result, status = _call(conference_env, "owner", f"/{room_id}/heartbeat")
    assert status == 200 and result["success"] is True
    assert result["member_state"] == "left"
    assert result["media"]["subscription_expired"] is True
    assert result["media"]["media_state"] == "closed"
    assert result["error_code"] == "GROUP_SUBSCRIPTION_EXPIRED"
    assert deleted == ["opaque-room"]


def test_monthly_owner_subscription_does_not_debit_participant_voice_wallets(conference_env, monkeypatch):
    import ness_voice_sfu
    from voip_conferences import _reconcile_conference_media
    _configure_livekit(monkeypatch)
    conn, _, _, ids = conference_env
    room_id, invite_token = _create(conference_env)
    owner_wallet = ids["owner"]["wallet"]
    listener_wallet = ids["listener"]["wallet"]
    assert _join(conference_env, "listener", room_id, invite_token)[1] == 202
    assert _moderate(conference_env, "owner", room_id, "admit", "listener")[1] == 200
    subscription_id = _grant_group_subscription(conn, owner_wallet)
    conn.execute("UPDATE voip_wallets SET balance_seconds=100,reserved_seconds=37,fractional_millis=0 WHERE wallet_id=?", (owner_wallet,))
    conn.execute("UPDATE voip_wallets SET balance_seconds=250,reserved_seconds=11,fractional_millis=0 WHERE wallet_id=?", (listener_wallet,))
    conn.execute("UPDATE voip_conferences SET state='live',media_provider='sfu',media_state='ready',"
                 "sfu_room_name='opaque-room',billing_rate=NULL,owner_subscription_id=? WHERE conference_id=?",
                 (subscription_id, room_id))
    conn.commit()
    identity = ness_voice_sfu.participant_identity(room_id, listener_wallet)
    outcome = _reconcile_conference_media(conn, room_id, [{"identity": identity}], now=time.time() + 5)
    assert outcome["checked"] == 1 and outcome["subscription_expired"] is False
    owner = conn.execute("SELECT balance_seconds,reserved_seconds,fractional_millis FROM voip_wallets WHERE wallet_id=?", (owner_wallet,)).fetchone()
    guest = conn.execute("SELECT balance_seconds,reserved_seconds,fractional_millis FROM voip_wallets WHERE wallet_id=?", (listener_wallet,)).fetchone()
    assert tuple(owner) == (100, 37, 0)
    assert tuple(guest) == (250, 11, 0)
    assert conn.execute("SELECT COUNT(*) FROM voip_conference_billing_events WHERE conference_id=?", (room_id,)).fetchone()[0] == 0


def test_expired_owner_subscription_closes_room_and_retries_sfu_room_deletion(conference_env, monkeypatch):
    from types import SimpleNamespace
    import ness_voice_sfu
    from voip_conferences import _reconcile_conference_media, process_media_outbox
    _configure_livekit(monkeypatch)
    conn, _, _, ids = conference_env
    room_id, invite_token = _create(conference_env)
    owner_wallet = ids["owner"]["wallet"]
    assert _join(conference_env, "listener", room_id, invite_token)[1] == 202
    assert _moderate(conference_env, "owner", room_id, "admit", "listener")[1] == 200
    subscription_id = _grant_group_subscription(conn, owner_wallet, expires_at=time.time() - 10)
    conn.execute("UPDATE voip_wallets SET balance_seconds=1,reserved_seconds=19,fractional_millis=0 WHERE wallet_id=?", (owner_wallet,))
    conn.execute("UPDATE voip_conferences SET state='live',media_provider='sfu',media_state='ready',"
                 "sfu_room_name='opaque-room',billing_rate=NULL,owner_subscription_id=? WHERE conference_id=?",
                 (subscription_id, room_id))
    conn.commit()
    outcome = _reconcile_conference_media(conn, room_id, [], now=time.time())
    assert outcome["subscription_expired"] is True
    room = conn.execute("SELECT state,media_state FROM voip_conferences WHERE conference_id=?", (room_id,)).fetchone()
    assert tuple(room) == ("ended", "closing")
    member = conn.execute("SELECT member_state,left_reason FROM voip_conference_members WHERE conference_id=? AND wallet_id=?",
                          (room_id, ids["listener"]["wallet"])).fetchone()
    assert tuple(member) == ("left", "owner_subscription_expired")
    assert tuple(conn.execute("SELECT operation,state FROM voip_conference_media_outbox WHERE conference_id=?", (room_id,)).fetchone()) == ("delete_room", "pending")

    deleted = []
    class FakeSFU:
        def __init__(self):
            self.cfg = SimpleNamespace(api_secret="k" * 48)
        def delete_room(self, room):
            deleted.append(room)
    monkeypatch.setattr(ness_voice_sfu, "LiveKitSFU", FakeSFU)
    first = process_media_outbox(conn, now=time.time() + 1)
    second = process_media_outbox(conn, now=time.time() + 2)
    assert first["processed"] == 1 and second["processed"] == 0
    assert deleted == ["opaque-room"]
    assert conn.execute("SELECT state FROM voip_conference_media_outbox WHERE conference_id=?", (room_id,)).fetchone()[0] == "done"
    wallet = conn.execute("SELECT balance_seconds,reserved_seconds FROM voip_wallets WHERE wallet_id=?", (owner_wallet,)).fetchone()
    assert tuple(wallet) == (1, 19)

def test_sfu_snapshot_reconciles_unknown_identity_and_publish_rights(conference_env, monkeypatch):
    import ness_voice_sfu
    from voip_conferences import _reconcile_sfu_snapshot
    _configure_livekit(monkeypatch)
    conn, _, _, ids = conference_env
    room_id, _ = _create(conference_env)
    invite, status = _call(conference_env, "owner", "/invites/create", {
        "conference_id": room_id, "max_uses": 2, "ttl_seconds": 600,
    })
    assert status == 200, result
    invite_token = invite["invite"]["token"]
    assert _join(conference_env, "listener", room_id, invite_token)[1] == 202
    assert _moderate(conference_env, "owner", room_id, "admit", "listener")[1] == 200
    assert _join(conference_env, "speaker", room_id, invite_token)[1] == 202
    assert _moderate(conference_env, "owner", room_id, "admit", "speaker")[1] == 200
    conn.execute("UPDATE voip_conference_members SET role='speaker',is_muted=0 WHERE conference_id=? AND wallet_id=?",
                 (room_id, ids["speaker"]["wallet"]))
    _grant_group_subscription(conn, ids["owner"]["wallet"])
    conn.execute("UPDATE voip_conferences SET state='live',media_provider='sfu',media_state='ready',sfu_room_name='opaque-room' WHERE conference_id=?",
                 (room_id,))
    conn.commit()
    speaker_id = ness_voice_sfu.participant_identity(room_id, ids["speaker"]["wallet"])
    listener_id = ness_voice_sfu.participant_identity(room_id, ids["listener"]["wallet"])
    calls = {"removed": [], "permissions": []}

    class FakeSFU:
        def remove_participant(self, room, identity):
            calls["removed"].append((room, identity))
        def set_can_publish(self, room, identity, allowed):
            calls["permissions"].append((room, identity, allowed, True))
        def set_permissions(self, room, identity, *, can_publish, can_subscribe):
            calls["permissions"].append((room, identity, can_publish, can_subscribe))

    snapshot = [
        {"identity": speaker_id, "permission": {"canPublish": False, "canSubscribe": False, "canPublishData": False, "canPublishSources": []}},
        {"identity": listener_id, "permission": {"canPublish": False, "canSubscribe": False, "canPublishData": False, "canPublishSources": []}},
        {"identity": "nessp_unrecognized_stale_identity", "permission": {"canPublish": True}},
    ]
    outcome = _reconcile_sfu_snapshot(conn, room_id, "opaque-room", FakeSFU(), snapshot)
    assert outcome == {"removed_unknown": 1, "permission_updates": 2, "present": 3, "authorized": 3,
                       "expired_members_excluded": 0, "subscription_expired": False, "room_closed": False}
    assert calls["removed"] == [("opaque-room", "nessp_unrecognized_stale_identity")]
    assert set(calls["permissions"]) == {
        ("opaque-room", speaker_id, True, True),
        ("opaque-room", listener_id, False, True),
    }


def test_sfu_snapshot_applies_independent_revocations_in_parallel(conference_env, monkeypatch):
    import threading
    import ness_voice_sfu
    from voip_conferences import _reconcile_sfu_snapshot
    _configure_livekit(monkeypatch)
    conn, _, _, ids = conference_env
    room_id, _ = _create(conference_env)
    _grant_group_subscription(conn, ids["owner"]["wallet"])
    conn.execute("UPDATE voip_conferences SET state='live',media_provider='sfu',media_state='ready',sfu_room_name='opaque-room' WHERE conference_id=?",
                 (room_id,))
    conn.commit()
    barrier = threading.Barrier(3)
    removed = []

    class FakeSFU:
        def remove_participant(self, room, identity):
            barrier.wait(timeout=2.0)
            removed.append((room, identity))
        def set_permissions(self, room, identity, *, can_publish, can_subscribe):
            raise AssertionError("Unknown participants must be removed, not granted permissions")

    snapshot = [{"identity": f"unknown-{index}", "permission": {"canPublish": True}}
                for index in range(3)]
    outcome = _reconcile_sfu_snapshot(conn, room_id, "opaque-room", FakeSFU(), snapshot)
    assert outcome["removed_unknown"] == 3
    assert outcome["permission_updates"] == 0
    assert len(removed) == 3


def test_sfu_snapshot_removes_participant_with_expired_member_lease(conference_env, monkeypatch):
    import ness_voice_sfu
    from voip_conferences import _reconcile_sfu_snapshot
    _configure_livekit(monkeypatch)
    conn, _, _, ids = conference_env
    room_id, invite_token = _create(conference_env)
    assert _join(conference_env, "listener", room_id, invite_token)[1] == 202
    assert _moderate(conference_env, "owner", room_id, "admit", "listener")[1] == 200
    _grant_group_subscription(conn, ids["owner"]["wallet"])
    conn.execute("UPDATE voip_conferences SET state='live',media_provider='sfu',media_state='ready',sfu_room_name='opaque-room' WHERE conference_id=?",
                 (room_id,))
    conn.execute("UPDATE voip_conference_members SET last_seen_at=? WHERE conference_id=? AND wallet_id=?",
                 (time.time() - 1000, room_id, ids["listener"]["wallet"]))
    conn.commit()
    listener_id = ness_voice_sfu.participant_identity(room_id, ids["listener"]["wallet"])
    calls = {"removed": [], "permissions": []}

    class FakeSFU:
        def remove_participant(self, room, identity):
            calls["removed"].append((room, identity))
        def set_permissions(self, room, identity, *, can_publish, can_subscribe):
            calls["permissions"].append((identity, can_publish, can_subscribe))

    result = _reconcile_sfu_snapshot(conn, room_id, "opaque-room", FakeSFU(), [
        {"identity": listener_id,
         "permission": {"canPublish": True, "canSubscribe": True, "canPublishData": False}}
    ])
    assert calls["removed"] == [("opaque-room", listener_id)]
    assert calls["permissions"] == []
    assert result["expired_members_excluded"] == 1
    assert result["authorized"] == 1  # Only the fresh room owner remains eligible.


def test_sfu_snapshot_closes_room_when_owner_subscription_expires(conference_env, monkeypatch):
    import ness_voice_sfu
    from voip_conferences import _reconcile_sfu_snapshot
    _configure_livekit(monkeypatch)
    conn, _, _, ids = conference_env
    room_id, invite_token = _create(conference_env)
    assert _join(conference_env, "listener", room_id, invite_token)[1] == 202
    assert _moderate(conference_env, "owner", room_id, "admit", "listener")[1] == 200
    _grant_group_subscription(conn, ids["owner"]["wallet"], expires_at=time.time() - 1)
    conn.execute("UPDATE voip_conferences SET state='live',media_provider='sfu',media_state='ready',sfu_room_name='opaque-room' WHERE conference_id=?",
                 (room_id,))
    conn.commit()
    identities = [ness_voice_sfu.participant_identity(room_id, ids[name]["wallet"])
                  for name in ("owner", "listener")]
    removed = []

    class FakeSFU:
        def remove_participant(self, room, identity):
            removed.append((room, identity))
        def set_permissions(self, room, identity, *, can_publish, can_subscribe):
            raise AssertionError("No permissions may be granted after subscription expiry")

    result = _reconcile_sfu_snapshot(conn, room_id, "opaque-room", FakeSFU(),
        [{"identity": identity, "permission": {"canPublish": True, "canSubscribe": True,
                                                    "canPublishData": False}}
         for identity in identities])
    room = conn.execute("SELECT state,media_state FROM voip_conferences WHERE conference_id=?", (room_id,)).fetchone()
    assert tuple(room) == ("ended", "closing")
    assert result["subscription_expired"] is True and result["room_closed"] is True
    assert result["authorized"] == 0 and result["removed_unknown"] == 2
    assert {identity for _, identity in removed} == set(identities)
    assert conn.execute("SELECT COUNT(*) FROM voip_conference_media_outbox WHERE conference_id=? AND operation='delete_room' AND state='pending'",
                        (room_id,)).fetchone()[0] == 1


def test_grant_reconciliation_does_not_replay_stale_speaker_authority(conference_env, monkeypatch):
    from types import SimpleNamespace
    import ness_voice_sfu
    _configure_livekit(monkeypatch)
    conn, _, _, ids = conference_env
    _grant_group_subscription(conn, ids["owner"]["wallet"])
    room_id, invite_token = _create(conference_env)
    state = {"race": False, "permission_updates": []}

    class FakeSFU:
        def __init__(self):
            self.cfg = SimpleNamespace(api_secret="k" * 48, api_key="NESS_TEST_KEY",
                                       ws_url="wss://media.example.test", token_ttl=60)
            self.room = ""
            self.participants = []
        def create_room(self, room, capacity, ttl):
            self.room = room
        def list_participants(self, room):
            assert room == self.room
            # Simulate a newer moderator revoke landing after the grant DB commit
            # but before the old request starts its SFU reconciliation.
            if state["race"]:
                state["race"] = False
                conn.execute("UPDATE voip_conference_members SET role='listener',is_muted=1 "
                             "WHERE conference_id=? AND wallet_id=?",
                             (room_id, ids["listener"]["wallet"]))
                conn.commit()
            return [dict(item) for item in self.participants]
        def set_permissions(self, room, identity, *, can_publish, can_subscribe):
            state["permission_updates"].append((identity, can_publish, can_subscribe))
            for item in self.participants:
                if item["identity"] == identity:
                    item["permission"] = {"canPublish": can_publish,
                                          "canSubscribe": can_subscribe,
                                          "canPublishData": False,
                                          "canPublishSources": ["MICROPHONE"] if can_publish else []}
        def set_can_publish(self, room, identity, allowed):
            self.set_permissions(room, identity, can_publish=allowed, can_subscribe=True)
        def remove_participant(self, room, identity):
            self.participants = [item for item in self.participants if item["identity"] != identity]
        def delete_room(self, room):
            self.participants = []

    fake = FakeSFU()
    monkeypatch.setattr(ness_voice_sfu, "LiveKitSFU", lambda: fake)
    started, status = _call(conference_env, "owner", f"/{room_id}/start")
    assert status == 200 and started["state"] == "live"
    invite, status = _call(conference_env, "owner", "/invites/create", {
        "conference_id": room_id, "max_uses": 1, "ttl_seconds": 600,
    })
    assert status == 200, result
    assert _join(conference_env, "listener", room_id, invite["invite"]["token"])[1] == 202
    assert _moderate(conference_env, "owner", room_id, "admit", "listener")[1] == 200
    identity = ness_voice_sfu.participant_identity(room_id, ids["listener"]["wallet"], fake.cfg)
    fake.participants.append({"identity": identity, "permission": {
        "canPublish": False, "canSubscribe": True, "canPublishData": False,
        "canPublishSources": []}})
    state["race"] = True
    result, status = _moderate(conference_env, "owner", room_id, "grant_speaker", "listener")
    assert status == 200 and result["success"] is True
    latest = conn.execute("SELECT role,is_muted FROM voip_conference_members WHERE conference_id=? AND wallet_id=?",
                          (room_id, ids["listener"]["wallet"])).fetchone()
    assert tuple(latest) == ("listener", 1)
    assert all(not can_publish for _, can_publish, _ in state["permission_updates"])
    assert fake.participants[0]["permission"]["canPublish"] is False


def test_media_authorization_opens_subscribe_only_after_livekit_join_is_verified(conference_env, monkeypatch):
    from types import SimpleNamespace
    import ness_voice_sfu
    sfu_module = _configure_livekit(monkeypatch)
    conn, _, _, ids = conference_env
    _grant_group_subscription(conn, ids["owner"]["wallet"])
    room_id, invite_token = _create(conference_env)

    class FakeSFU:
        def __init__(self):
            self.cfg = SimpleNamespace(api_secret="k" * 48, api_key="NESS_TEST_KEY",
                                       ws_url="wss://media.example.test", token_ttl=60)
            self.participants = []
            self.permission_updates = []
        def create_room(self, room, capacity, ttl):
            self.room = room
        def list_participants(self, room):
            assert room == self.room
            return [dict(item) for item in self.participants]
        def set_permissions(self, room, identity, *, can_publish, can_subscribe):
            self.permission_updates.append((identity, can_publish, can_subscribe))
            for participant in self.participants:
                if participant["identity"] == identity:
                    participant["permission"] = {
                        "canPublish": can_publish,
                        "canSubscribe": can_subscribe,
                        "canPublishData": False,
                        "canPublishSources": ["MICROPHONE"] if can_publish else [],
                    }
        def set_can_publish(self, room, identity, allowed):
            self.set_permissions(room, identity, can_publish=allowed, can_subscribe=True)

    fake = FakeSFU()
    monkeypatch.setattr(sfu_module, "LiveKitSFU", lambda: fake)
    started, status = _call(conference_env, "owner", f"/{room_id}/start")
    assert status == 200 and started["media_provider"] == "livekit"

    invite, status = _call(conference_env, "owner", "/invites/create", {
        "conference_id": room_id, "max_uses": 1, "ttl_seconds": 600,
    })
    assert status == 200, result
    assert _join(conference_env, "listener", room_id, invite["invite"]["token"])[1] == 202
    assert _moderate(conference_env, "owner", room_id, "admit", "listener")[1] == 200

    identity = ness_voice_sfu.participant_identity(room_id, ids["listener"]["wallet"], fake.cfg)
    fake.participants.append({
        "identity": identity,
        "permission": {"canPublish": False, "canSubscribe": False, "canPublishData": False,
                       "canPublishSources": []},
    })
    result, status = _call(conference_env, "listener", f"/{room_id}/media/authorize")
    assert status == 200 and result["authorized"] is True
    assert result["permissions"] == {
        "can_publish": False, "can_subscribe": True, "can_publish_data": False,
        "can_publish_sources": [],
    }
    assert fake.permission_updates == [(identity, False, True)]


def test_media_authorization_grants_speaker_microphone_source_only(conference_env, monkeypatch):
    from types import SimpleNamespace
    import ness_voice_sfu
    sfu_module = _configure_livekit(monkeypatch)
    conn, _, _, ids = conference_env
    _grant_group_subscription(conn, ids["owner"]["wallet"])
    room_id, _ = _create(conference_env)

    class FakeSFU:
        def __init__(self):
            self.cfg = SimpleNamespace(api_secret="k" * 48, api_key="NESS_TEST_KEY",
                                       ws_url="wss://media.example.test", token_ttl=60)
            self.participants = []
            self.room = None
        def create_room(self, room, capacity, ttl):
            self.room = room
        def list_participants(self, room):
            assert room == self.room
            return [dict(item) for item in self.participants]
        def set_permissions(self, room, identity, *, can_publish, can_subscribe):
            assert room == self.room
            for participant in self.participants:
                if participant["identity"] == identity:
                    participant["permission"] = {
                        "canPublish": can_publish,
                        "canSubscribe": can_subscribe,
                        "canPublishData": False,
                        "canPublishSources": ["MICROPHONE"] if can_publish else [],
                    }

    fake = FakeSFU()
    monkeypatch.setattr(sfu_module, "LiveKitSFU", lambda: fake)
    started, status = _call(conference_env, "owner", f"/{room_id}/start")
    assert status == 200 and started["state"] == "live"
    identity = ness_voice_sfu.participant_identity(room_id, ids["owner"]["wallet"], fake.cfg)
    fake.participants.append({"identity": identity, "permission": {
        "canPublish": False, "canSubscribe": False, "canPublishData": False,
        "canPublishSources": [],
    }})

    result, status = _call(conference_env, "owner", f"/{room_id}/media/authorize")
    assert status == 200 and result["authorized"] is True
    assert result["permissions"] == {
        "can_publish": True,
        "can_subscribe": True,
        "can_publish_data": False,
        "can_publish_sources": ["microphone"],
    }
    assert fake.participants[0]["permission"]["canPublishSources"] == ["MICROPHONE"]


def test_media_authorization_rejects_identity_not_connected_to_livekit(conference_env, monkeypatch):
    from types import SimpleNamespace
    import ness_voice_sfu
    sfu_module = _configure_livekit(monkeypatch)
    conn, _, _, ids = conference_env
    _grant_group_subscription(conn, ids["owner"]["wallet"])
    room_id, invite_token = _create(conference_env)

    class FakeSFU:
        def __init__(self):
            self.cfg = SimpleNamespace(api_secret="k" * 48, api_key="NESS_TEST_KEY",
                                       ws_url="wss://media.example.test", token_ttl=60)
        def create_room(self, room, capacity, ttl): pass
        def list_participants(self, room): return []

    monkeypatch.setattr(sfu_module, "LiveKitSFU", FakeSFU)
    assert _call(conference_env, "owner", f"/{room_id}/start")[1] == 200
    invite, status = _call(conference_env, "owner", "/invites/create", {
        "conference_id": room_id, "max_uses": 1, "ttl_seconds": 600,
    })
    assert status == 200, result
    assert _join(conference_env, "listener", room_id, invite["invite"]["token"])[1] == 202
    assert _moderate(conference_env, "owner", room_id, "admit", "listener")[1] == 200
    result, status = _call(conference_env, "listener", f"/{room_id}/media/authorize")
    assert status == 409
    assert result["error_code"] == "SFU_PARTICIPANT_NOT_CONNECTED"


def test_pwa_group_start_does_not_require_android_native_host_attestation(conference_env, monkeypatch):
    from types import SimpleNamespace
    sfu_module = _configure_livekit(monkeypatch)
    monkeypatch.setenv("NESS_VOIP_SFU_ANDROID_HOST_ATTESTED", "0")
    conn, _, _, ids = conference_env
    _grant_group_subscription(conn, ids["owner"]["wallet"])

    class FakeSFU:
        def __init__(self):
            self.cfg = SimpleNamespace(api_secret="k" * 48, api_key="NESS_TEST_KEY",
                                       ws_url="wss://media.example.test", token_ttl=60)
        def create_room(self, room, capacity, ttl): pass
        def list_participants(self, room): return []

    monkeypatch.setattr(sfu_module, "LiveKitSFU", FakeSFU)
    room_id, _ = _create(conference_env)
    result, status = _call(conference_env, "owner", f"/{room_id}/start")
    assert status == 200, result
    assert result["media_provider"] == "livekit"
    assert conference_env[0].execute(
        "SELECT state FROM voip_conferences WHERE conference_id=?", (room_id,)
    ).fetchone()[0] == "live"


@pytest.mark.parametrize("fail_room_provisioning", [False, True])
def test_cleanup_fences_expired_member_jwts_by_rotating_live_sfu_room(
        conference_env, monkeypatch, fail_room_provisioning):
    from types import SimpleNamespace
    import ness_voice_sfu
    import voip_conferences

    _configure_livekit(monkeypatch)
    conn, _, _, ids = conference_env
    room_id, invite_token = _create(conference_env)
    assert _join(conference_env, "listener", room_id, invite_token)[1] == 202
    assert _moderate(conference_env, "owner", room_id, "admit", "listener")[1] == 200
    subscription_id = _grant_group_subscription(conn, ids["owner"]["wallet"])
    now = time.time()
    conn.execute(
        "UPDATE voip_conferences SET state='live',media_provider='sfu',media_state='ready',"
        "sfu_room_name='stale-live-room',owner_subscription_id=?,expires_at=? WHERE conference_id=?",
        (subscription_id, now + 3600, room_id),
    )
    conn.execute("UPDATE voip_conference_members SET last_seen_at=? WHERE conference_id=? AND wallet_id=?",
                 (now, room_id, ids["owner"]["wallet"]))
    conn.execute("UPDATE voip_conference_members SET last_seen_at=? WHERE conference_id=? AND wallet_id=?",
                 (now - voip_conferences._MEMBER_LEASE_SEC - 5, room_id, ids["listener"]["wallet"]))
    conn.commit()

    state = {"created": [], "deleted": [], "removed": []}

    class FakeSFU:
        def __init__(self):
            self.cfg = SimpleNamespace(api_secret="k" * 48, api_key="NESS_TEST_KEY",
                                       ws_url="wss://media.example.test", token_ttl=60)

        def create_room(self, room, capacity, ttl):
            if fail_room_provisioning:
                raise RuntimeError("simulated SFU create outage")
            state["created"].append((room, capacity, ttl))

        def delete_room(self, room):
            state["deleted"].append(room)

        def list_participants(self, room):
            return []

        def remove_participant(self, room, identity):
            state["removed"].append((room, identity))

    monkeypatch.setattr(ness_voice_sfu, "LiveKitSFU", FakeSFU)
    result = voip_conferences.cleanup(conn, now=now)

    member = conn.execute(
        "SELECT member_state,left_reason FROM voip_conference_members WHERE conference_id=? AND wallet_id=?",
        (room_id, ids["listener"]["wallet"]),
    ).fetchone()
    conference = conn.execute(
        "SELECT state,media_state,media_generation,sfu_room_name FROM voip_conferences WHERE conference_id=?",
        (room_id,),
    ).fetchone()
    assert tuple(member) == ("left", "lease_expired")
    assert result["stale_members_released"] == 1
    assert "stale-live-room" in state["deleted"]
    if fail_room_provisioning:
        assert result["lease_epoch_rotations"] == 0
        assert result["lease_epoch_rotation_failures"] == 1
        assert conference["media_generation"] == 1
        assert conference["sfu_room_name"] == "stale-live-room"
        assert conference["media_state"] == "degraded"
    else:
        assert result["lease_epoch_rotations"] == 1
        assert result["lease_epoch_rotation_failures"] == 0
        assert conference["media_generation"] == 2
        assert conference["sfu_room_name"] != "stale-live-room"
        assert conference["media_state"] == "ready"
        assert len(state["created"]) == 1
