"""NESS Voice conference governance, LiveKit SFU control and owner subscriptions.

SQLite remains the authoritative NESS membership/permission/ledger store. LiveKit
is the media plane; every privileged media transition is applied server-side and
fails closed. The same code runs on Termux and Linux/VPS.
"""

from __future__ import annotations

from payment_verification_errors import public_payment_verification_error

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
import os
import re
import secrets
import sqlite3
import time
from typing import Any, Callable
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from payment_intents import (create_payment_intent as persist_payment_intent, PaymentIntentError,
                              payment_intent_failure_response)
from xbts_economic_oracle import (
    XBTSOracleError,
    InsufficientLiquidity,
    get_settlement_quote as get_xbts_settlement_quote,
    get_oracle_status as get_xbts_oracle_status,
)

_ROOM_ID_RE = re.compile(r"^[A-Za-z0-9_-]{20,64}$")
_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{32,96}$")
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{24,96}$")
_WALLET_RE = re.compile(r"^nv_[A-Za-z0-9_-]{27}$")
_ROOM_STATES = ("lobby", "live", "ended", "cancelled")
_MEMBER_STATES = ("waiting", "active", "left", "declined", "kicked", "banned")
_ROLES = ("owner", "moderator", "speaker", "listener")
_STALE_SESSION_SEC = 30
_DEFAULT_ROOM_TTL_SEC = 8 * 60 * 60
_MAX_ROOM_TTL_SEC = 24 * 60 * 60


def _env_int(name: str, default: int, minimum: int, maximum: int) -> int:
    """Read a bounded integer setting; malformed environment never crashes a request."""
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return default
    return min(maximum, max(minimum, value))


_MEMBER_LEASE_SEC = _env_int("NESS_VOIP_CONFERENCE_MEMBER_LEASE_SEC", 90, 45, 600)


def init_schema(conn: sqlite3.Connection) -> None:
    """Create additive, idempotent conference tables in the shared Voice DB."""
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS voip_conferences (
        conference_id TEXT PRIMARY KEY,
        owner_wallet_id TEXT NOT NULL REFERENCES voip_identities(wallet_id),
        title TEXT NOT NULL,
        state TEXT NOT NULL DEFAULT 'lobby' CHECK(state IN ('lobby','live','ended','cancelled')),
        is_locked INTEGER NOT NULL DEFAULT 0 CHECK(is_locked IN (0,1)),
        max_participants INTEGER NOT NULL CHECK(max_participants BETWEEN 3 AND 8),
        media_provider TEXT NOT NULL DEFAULT 'none' CHECK(media_provider IN ('none','sfu')),
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL,
        started_at REAL,
        ended_at REAL,
        expires_at REAL NOT NULL,
        version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1),
        create_request_id TEXT,
        create_device_id TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_voip_conference_owner_state
        ON voip_conferences(owner_wallet_id,state,updated_at DESC);
    CREATE INDEX IF NOT EXISTS idx_voip_conference_expiry
        ON voip_conferences(state,expires_at);

    CREATE TABLE IF NOT EXISTS voip_conference_members (
        conference_id TEXT NOT NULL REFERENCES voip_conferences(conference_id),
        wallet_id TEXT NOT NULL REFERENCES voip_identities(wallet_id),
        role TEXT NOT NULL CHECK(role IN ('owner','moderator','speaker','listener')),
        member_state TEXT NOT NULL CHECK(member_state IN ('waiting','active','left','declined','kicked','banned')),
        display_name TEXT NOT NULL DEFAULT '',
        device_id TEXT NOT NULL,
        tab_id TEXT NOT NULL,
        invited_by TEXT,
        joined_at REAL NOT NULL,
        admitted_at REAL,
        last_seen_at REAL NOT NULL,
        left_at REAL,
        left_reason TEXT NOT NULL DEFAULT '',
        lease_resume_state TEXT CHECK(lease_resume_state IS NULL OR lease_resume_state IN ('waiting','active')),
        hand_raised INTEGER NOT NULL DEFAULT 0 CHECK(hand_raised IN (0,1)),
        is_muted INTEGER NOT NULL DEFAULT 1 CHECK(is_muted IN (0,1)),
        updated_at REAL NOT NULL,
        PRIMARY KEY(conference_id,wallet_id)
    );
    CREATE INDEX IF NOT EXISTS idx_voip_conference_members_state
        ON voip_conference_members(conference_id,member_state,role);
    CREATE INDEX IF NOT EXISTS idx_voip_conference_member_lease
        ON voip_conference_members(member_state,last_seen_at);

    CREATE TABLE IF NOT EXISTS voip_conference_invites (
        invite_id TEXT PRIMARY KEY,
        conference_id TEXT NOT NULL REFERENCES voip_conferences(conference_id),
        token_hash TEXT NOT NULL UNIQUE,
        created_by TEXT NOT NULL REFERENCES voip_identities(wallet_id),
        max_uses INTEGER NOT NULL CHECK(max_uses BETWEEN 1 AND 24),
        uses_count INTEGER NOT NULL DEFAULT 0 CHECK(uses_count >= 0),
        created_at REAL NOT NULL,
        expires_at REAL NOT NULL,
        revoked_at REAL,
        request_id TEXT,
        CHECK(uses_count <= max_uses)
    );
    CREATE INDEX IF NOT EXISTS idx_voip_conference_invite_room
        ON voip_conference_invites(conference_id,revoked_at,expires_at);

    CREATE TABLE IF NOT EXISTS voip_conference_bans (
        conference_id TEXT NOT NULL REFERENCES voip_conferences(conference_id),
        wallet_id TEXT NOT NULL REFERENCES voip_identities(wallet_id),
        banned_by TEXT NOT NULL REFERENCES voip_identities(wallet_id),
        reason TEXT NOT NULL DEFAULT '',
        created_at REAL NOT NULL,
        expires_at REAL,
        PRIMARY KEY(conference_id,wallet_id)
    );

    CREATE TABLE IF NOT EXISTS voip_conference_reports (
        report_id TEXT PRIMARY KEY,
        conference_id TEXT NOT NULL REFERENCES voip_conferences(conference_id),
        reporter_wallet_id TEXT NOT NULL REFERENCES voip_identities(wallet_id),
        target_wallet_id TEXT NOT NULL REFERENCES voip_identities(wallet_id),
        category TEXT NOT NULL CHECK(category IN ('abuse','harassment','spam','impersonation','other')),
        details TEXT NOT NULL DEFAULT '',
        state TEXT NOT NULL DEFAULT 'open' CHECK(state IN ('open','reviewed','dismissed','actioned')),
        reviewed_by TEXT,
        reviewed_at REAL,
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL,
        UNIQUE(conference_id,reporter_wallet_id,target_wallet_id,state)
    );
    CREATE INDEX IF NOT EXISTS idx_voip_conference_reports_room
        ON voip_conference_reports(conference_id,state,created_at DESC);

    CREATE TABLE IF NOT EXISTS voip_conference_audit (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        conference_id TEXT NOT NULL REFERENCES voip_conferences(conference_id),
        actor_wallet_id TEXT,
        target_wallet_id TEXT,
        action TEXT NOT NULL,
        details_json TEXT NOT NULL DEFAULT '{}',
        created_at REAL NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_voip_conference_audit_room
        ON voip_conference_audit(conference_id,id);
    CREATE TRIGGER IF NOT EXISTS voip_conference_audit_no_update
        BEFORE UPDATE ON voip_conference_audit
        BEGIN SELECT RAISE(ABORT,'voip_conference_audit is append-only'); END;
    CREATE TRIGGER IF NOT EXISTS voip_conference_audit_no_delete
        BEFORE DELETE ON voip_conference_audit
        BEGIN SELECT RAISE(ABORT,'voip_conference_audit is append-only'); END;
    """)
    # Additive migration for installations created by an earlier control-plane build.
    member_columns = {row[1] for row in conn.execute("PRAGMA table_info(voip_conference_members)").fetchall()}
    if "left_reason" not in member_columns:
        conn.execute("ALTER TABLE voip_conference_members ADD COLUMN left_reason TEXT NOT NULL DEFAULT ''")
    if "lease_resume_state" not in member_columns:
        conn.execute("ALTER TABLE voip_conference_members ADD COLUMN lease_resume_state TEXT")
    conference_columns = {row[1] for row in conn.execute("PRAGMA table_info(voip_conferences)").fetchall()}
    if "create_request_id" not in conference_columns:
        conn.execute("ALTER TABLE voip_conferences ADD COLUMN create_request_id TEXT")
    if "create_device_id" not in conference_columns:
        conn.execute("ALTER TABLE voip_conferences ADD COLUMN create_device_id TEXT")
    invite_columns = {row[1] for row in conn.execute("PRAGMA table_info(voip_conference_invites)").fetchall()}
    if "request_id" not in invite_columns:
        conn.execute("ALTER TABLE voip_conference_invites ADD COLUMN request_id TEXT")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_voip_conference_create_request "
                 "ON voip_conferences(owner_wallet_id,create_request_id) WHERE create_request_id IS NOT NULL")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_voip_conference_invite_request "
                 "ON voip_conference_invites(conference_id,created_by,request_id,created_at DESC)")
    conference_columns = {row[1] for row in conn.execute("PRAGMA table_info(voip_conferences)").fetchall()}
    for column, definition in (
        ("sfu_room_name", "TEXT"),
        ("media_state", "TEXT NOT NULL DEFAULT 'not_configured'"),
        ("billing_rate", "INTEGER"),
        ("owner_subscription_id", "TEXT"),
        ("media_reconciled_at", "REAL"),
        ("media_generation", "INTEGER NOT NULL DEFAULT 1"),
    ):
        if column not in conference_columns:
            conn.execute(f"ALTER TABLE voip_conferences ADD COLUMN {column} {definition}")
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS voip_conference_billing (
        conference_id TEXT NOT NULL REFERENCES voip_conferences(conference_id),
        wallet_id TEXT NOT NULL REFERENCES voip_identities(wallet_id),
        last_billed_at REAL,
        rate_remainder INTEGER NOT NULL DEFAULT 0 CHECK(rate_remainder BETWEEN 0 AND 59),
        sequence_no INTEGER NOT NULL DEFAULT 0 CHECK(sequence_no >= 0),
        billed_wall_millis INTEGER NOT NULL DEFAULT 0 CHECK(billed_wall_millis >= 0),
        accrued_credit_millis INTEGER NOT NULL DEFAULT 0 CHECK(accrued_credit_millis >= 0),
        charged_seconds INTEGER NOT NULL DEFAULT 0 CHECK(charged_seconds >= 0),
        updated_at REAL NOT NULL,
        PRIMARY KEY(conference_id,wallet_id)
    );
    CREATE INDEX IF NOT EXISTS idx_voip_conference_billing_due
        ON voip_conference_billing(conference_id,last_billed_at);
    CREATE TABLE IF NOT EXISTS voip_conference_media_outbox (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        conference_id TEXT NOT NULL REFERENCES voip_conferences(conference_id),
        room_name TEXT NOT NULL,
        operation TEXT NOT NULL CHECK(operation IN ('remove_participant','delete_room')),
        participant_wallet_id TEXT NOT NULL DEFAULT '',
        idempotency_key TEXT NOT NULL UNIQUE,
        state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','done')),
        attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts >= 0),
        next_attempt_at REAL NOT NULL DEFAULT 0,
        last_error_code TEXT NOT NULL DEFAULT '',
        created_at REAL NOT NULL,
        completed_at REAL
    );
    CREATE INDEX IF NOT EXISTS idx_voip_conference_media_outbox_due
        ON voip_conference_media_outbox(state,next_attempt_at,id);
    CREATE TABLE IF NOT EXISTS voip_conference_billing_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        conference_id TEXT NOT NULL REFERENCES voip_conferences(conference_id),
        wallet_id TEXT NOT NULL REFERENCES voip_identities(wallet_id),
        sequence_no INTEGER NOT NULL,
        wall_millis INTEGER NOT NULL,
        credit_millis INTEGER NOT NULL,
        charged_seconds INTEGER NOT NULL,
        balance_after INTEGER NOT NULL,
        rate_seconds_per_minute INTEGER NOT NULL,
        idempotency_key TEXT NOT NULL UNIQUE,
        created_at REAL NOT NULL,
        UNIQUE(conference_id,wallet_id,sequence_no)
    );
    CREATE TRIGGER IF NOT EXISTS voip_conference_billing_events_no_update
        BEFORE UPDATE ON voip_conference_billing_events
        BEGIN SELECT RAISE(ABORT,'voip_conference_billing_events is append-only'); END;
    CREATE TRIGGER IF NOT EXISTS voip_conference_billing_events_no_delete
        BEFORE DELETE ON voip_conference_billing_events
        BEGIN SELECT RAISE(ABORT,'voip_conference_billing_events is append-only'); END;

    -- Monthly group-call entitlement belongs to the room initiator (owner).
    -- Invitees never have a billing row and are never charged for attendance.
    CREATE TABLE IF NOT EXISTS voip_group_subscription_payments (
        intent_id TEXT PRIMARY KEY,
        owner_wallet_id TEXT NOT NULL REFERENCES voip_identities(wallet_id),
        plan TEXT NOT NULL CHECK(plan='monthly'),
        amount_nch INTEGER NOT NULL CHECK(amount_nch > 0),
        state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','paid')),
        tx_hash TEXT UNIQUE,
        subscription_id TEXT,
        created_at TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        paid_at TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_voip_group_subscription_payment_owner
        ON voip_group_subscription_payments(owner_wallet_id,state,created_at DESC);

    CREATE TABLE IF NOT EXISTS voip_group_subscriptions (
        subscription_id TEXT PRIMARY KEY,
        owner_wallet_id TEXT NOT NULL REFERENCES voip_identities(wallet_id),
        intent_id TEXT NOT NULL UNIQUE REFERENCES voip_group_subscription_payments(intent_id),
        tx_hash TEXT NOT NULL UNIQUE,
        amount_nch INTEGER NOT NULL CHECK(amount_nch > 0),
        starts_at REAL NOT NULL,
        expires_at REAL NOT NULL CHECK(expires_at > starts_at),
        created_at REAL NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_voip_group_subscriptions_owner_expiry
        ON voip_group_subscriptions(owner_wallet_id,expires_at DESC);
    CREATE TRIGGER IF NOT EXISTS voip_group_subscriptions_no_update
        BEFORE UPDATE ON voip_group_subscriptions
        BEGIN SELECT RAISE(ABORT,'voip_group_subscriptions is append-only'); END;
    CREATE TRIGGER IF NOT EXISTS voip_group_subscriptions_no_delete
        BEFORE DELETE ON voip_group_subscriptions
        BEGIN SELECT RAISE(ABORT,'voip_group_subscriptions is append-only'); END;

    CREATE TABLE IF NOT EXISTS voip_group_subscription_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        subscription_id TEXT NOT NULL REFERENCES voip_group_subscriptions(subscription_id),
        owner_wallet_id TEXT NOT NULL REFERENCES voip_identities(wallet_id),
        action TEXT NOT NULL CHECK(action IN ('purchased','renewed','revoked')),
        previous_expiry REAL,
        resulting_expiry REAL NOT NULL,
        intent_id TEXT NOT NULL,
        tx_hash TEXT NOT NULL,
        details_json TEXT NOT NULL DEFAULT '{}',
        created_at REAL NOT NULL,
        UNIQUE(intent_id,action)
    );
    CREATE TRIGGER IF NOT EXISTS voip_group_subscription_events_no_update
        BEFORE UPDATE ON voip_group_subscription_events
        BEGIN SELECT RAISE(ABORT,'voip_group_subscription_events is append-only'); END;
    CREATE TRIGGER IF NOT EXISTS voip_group_subscription_events_no_delete
        BEFORE DELETE ON voip_group_subscription_events
        BEGIN SELECT RAISE(ABORT,'voip_group_subscription_events is append-only'); END;
    """)
    # Immutable market-reference snapshot captured when a new Group checkout is created.
    # Existing databases are upgraded additively; payment/settlement columns are untouched.
    group_payment_columns = {row[1] for row in conn.execute(
        "PRAGMA table_info(voip_group_subscription_payments)").fetchall()}
    for column, definition in (
        ("catalog_price_usdt", "TEXT"),
        ("target_usdt_with_buffer", "TEXT"),
        ("execution_buffer_bps", "INTEGER"),
        ("market_asset_id", "TEXT"),
        ("market_value_usdt", "TEXT"),
        ("market_rate_usdt_per_nch", "TEXT"),
        ("market_route", "TEXT"),
        ("market_block_number", "INTEGER"),
        ("market_block_time", "TEXT"),
        ("market_checked_at", "TEXT"),
        ("market_quote_expires_at", "TEXT"),
        ("market_book_sha256", "TEXT"),
        ("market_source", "TEXT"),
    ):
        if column not in group_payment_columns:
            conn.execute(f"ALTER TABLE voip_group_subscription_payments ADD COLUMN {column} {definition}")


def _clean_label(value: Any, maximum: int, fallback: str) -> str:
    if not isinstance(value, str):
        return fallback
    cleaned = " ".join("".join(ch for ch in value if ch.isprintable()).split())
    return cleaned[:maximum] or fallback


def _invite_hash(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def _audit(db, conference_id: str, actor: str | None, action: str,
           target: str | None = None, details: dict | None = None) -> None:
    db.execute(
        "INSERT INTO voip_conference_audit(conference_id,actor_wallet_id,target_wallet_id,action,details_json,created_at) "
        "VALUES(?,?,?,?,?,?)",
        (conference_id, actor, target, action, json.dumps(details or {}, sort_keys=True, separators=(",", ":")), time.time()),
    )
    db.execute("UPDATE voip_conferences SET updated_at=?,version=version+1 WHERE conference_id=?",
               (time.time(), conference_id))


def _has_audit_action(db, conference_id: str, actor: str | None, action: str,
                      target: str | None = None, details: dict | None = None) -> bool:
    """Return whether the exact prior transition is present in the append-only audit."""
    rows = db.execute(
        "SELECT actor_wallet_id,target_wallet_id,action,details_json FROM voip_conference_audit "
        "WHERE conference_id=? AND action=? AND actor_wallet_id IS ? AND target_wallet_id IS ? "
        "ORDER BY id DESC LIMIT 20",
        (conference_id, action, actor, target),
    ).fetchall()
    for row in rows:
        try:
            recorded = json.loads(row["details_json"] or "{}")
        except (TypeError, ValueError):
            continue
        if details is None or recorded == details:
            return True
    return False


def _parse_ban_duration(value: Any) -> tuple[int | None, str | None]:
    """Validate a ban duration without accepting booleans or lossy numeric coercion."""
    if value in (None, ""):
        return 0, None  # permanent ban is the default
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return None, "Ban duration must be an integer number of seconds."
    if isinstance(value, str) and not re.fullmatch(r"[0-9]{1,8}", value.strip()):
        return None, "Ban duration must be an integer number of seconds."
    try:
        duration = int(value)
    except (TypeError, ValueError):
        return None, "Ban duration must be an integer number of seconds."
    if duration != 0 and not 60 <= duration <= 90 * 24 * 60 * 60:
        return None, "Temporary bans must last between 60 seconds and 90 days."
    return duration, None


def _room(db, conference_id: str):
    return db.execute("SELECT * FROM voip_conferences WHERE conference_id=?", (conference_id,)).fetchone()


def _member(db, conference_id: str, wallet_id: str):
    return db.execute(
        "SELECT * FROM voip_conference_members WHERE conference_id=? AND wallet_id=?",
        (conference_id, wallet_id),
    ).fetchone()


def _validate_session(data: dict, core: dict) -> tuple[str | None, str | None]:
    device_id = core["device_for_request"](data)
    tab_id = core["tab_for_request"](data)
    return device_id, tab_id


def _member_session_ok(member, wallet_id: str, device_id: str | None, tab_id: str | None,
                       *, states: tuple[str, ...] = ("active", "waiting")) -> bool:
    if not member or member["wallet_id"] != wallet_id or member["member_state"] not in states:
        return False
    if not device_id or not tab_id:
        return False
    return secrets.compare_digest(str(member["device_id"]), device_id) and secrets.compare_digest(str(member["tab_id"]), tab_id)


def _moderator(member) -> bool:
    return bool(member and member["member_state"] == "active" and member["role"] in ("owner", "moderator"))


def _actor(db, conference_id: str, wallet_id: str, data: dict, core: dict,
           *, allow_waiting: bool = False):
    device_id, tab_id = _validate_session(data, core)
    member = _member(db, conference_id, wallet_id)
    states = ("active", "waiting") if allow_waiting else ("active",)
    if not _member_session_ok(member, wallet_id, device_id, tab_id, states=states):
        return None
    return member


def _blocked_with_room_member(db, conference_id: str, wallet_id: str) -> bool:
    return bool(db.execute(
        "SELECT 1 FROM voip_conference_members m JOIN voip_blocks b "
        "ON (b.owner_id=? AND b.blocked_id=m.wallet_id) OR (b.owner_id=m.wallet_id AND b.blocked_id=?) "
        "WHERE m.conference_id=? AND m.member_state IN ('active','waiting') LIMIT 1",
        (wallet_id, wallet_id, conference_id),
    ).fetchone())


def _rate(deps: dict, key: str, limit: int, window: int = 60) -> bool:
    rate_ok = deps.get("_rate_ok")
    return True if not callable(rate_ok) else bool(rate_ok(key, limit=limit, window=window))


def _group_subscription_price_usdt() -> Decimal | None:
    """Commercial monthly anchor in USDT; settlement NCH is never configured statically."""
    raw = str(os.environ.get("NESS_VOIP_GROUP_SUBSCRIPTION_PRICE_USDT", "")).strip()
    if not raw or len(raw) > 32:
        return None
    try:
        value = Decimal(raw)
    except (InvalidOperation, ValueError):
        return None
    if not value.is_finite() or value <= 0 or value > Decimal("100000"):
        return None
    return value.quantize(Decimal("0.000001"))


def _xbts_execution_buffer_bps() -> int:
    return _env_int("NESS_XBTS_EXECUTION_BUFFER_BPS", 250, 0, 5000)


def _xbts_ness_premium_bps() -> int:
    return _env_int("NESS_XBTS_NESS_PREMIUM_BPS", 1500, 0, 5000)


def _group_subscription_days() -> int:
    # The commercial contract is a calendar-like fixed 30-day month. Keeping
    # this fixed avoids accidental divergence between the advertised SKU and DB.
    raw = str(os.environ.get("NESS_VOIP_GROUP_SUBSCRIPTION_DAYS", "30")).strip()
    try:
        days = int(raw)
    except (TypeError, ValueError):
        return 30
    return 30 if days != 30 else days


def _active_group_subscription(db: sqlite3.Connection, owner_wallet_id: str,
                               now: float | None = None):
    current = time.time() if now is None else float(now)
    return db.execute(
        "SELECT s.* FROM voip_group_subscriptions s "
        "WHERE s.owner_wallet_id=? AND s.starts_at<=? AND s.expires_at>? "
        "AND NOT EXISTS (SELECT 1 FROM voip_group_subscription_events e "
        "WHERE e.subscription_id=s.subscription_id AND e.action='revoked') "
        "ORDER BY s.expires_at DESC,s.created_at DESC LIMIT 1",
        (owner_wallet_id, current, current),
    ).fetchone()


def _group_sfu_policy() -> tuple[bool, str | None, str]:
    """Require a configured USDT catalogue anchor and a qualified SFU."""
    price_usdt = _group_subscription_price_usdt()
    price_text = format(price_usdt.normalize(), "f") if price_usdt is not None else None
    if price_usdt is None:
        return False, None, "group_monthly_usdt_price_not_configured"
    if os.environ.get("NESS_VOIP_GROUP_CALLS_ENABLED", "0").strip().lower() not in {"1", "true", "yes", "on"}:
        return False, price_text, "group_calls_disabled"
    try:
        from ness_voice_sfu import config, release_ready, server_image_attested
        config()
        if os.environ.get("NESS_VOIP_SFU_GUARDRAILS_CONFIRMED", "0").strip().lower() not in {"1", "true", "yes", "on"}:
            return False, price_text, "sfu_guardrails_not_attested"
        if not server_image_attested():
            return False, price_text, "sfu_server_image_not_qualified"
        from ness_voice_sfu import client_sdk_artifact_ready
        if (os.environ.get("NESS_VOIP_SFU_CLIENT_SDK_READY", "0").strip().lower() not in {"1", "true", "yes", "on"}
                or not client_sdk_artifact_ready()):
            return False, price_text, "sfu_client_sdk_not_qualified"
        if os.environ.get("NESS_VOIP_SFU_TOKEN_REVOCATION_READY", "0").strip().lower() not in {"1", "true", "yes", "on"}:
            return False, price_text, "sfu_token_revocation_not_qualified"
        if not release_ready():
            return False, price_text, "sfu_not_release_enabled"
    except Exception:
        return False, price_text, "sfu_adapter_unavailable"
    return True, price_text, "ready"


def _sfu_identity(conference_id: str, wallet_id: str, cfg=None) -> str:
    from ness_voice_sfu import participant_identity
    return participant_identity(conference_id, wallet_id, cfg)


def _sfu_room_for(conference) -> str | None:
    try:
        value = conference["sfu_room_name"]
    except (KeyError, IndexError, TypeError):
        value = None
    return str(value) if value else None


def _sfu_list_or_fail(room_name: str):
    from ness_voice_sfu import LiveKitSFU
    sfu = LiveKitSFU()
    return sfu, sfu.list_participants(room_name)


def _sfu_set_permission_if_present(sfu, room_name: str, identity: str, can_publish: bool,
                                   participant_ids: set[str] | None = None) -> None:
    ids = participant_ids
    if ids is None:
        participants = sfu.list_participants(room_name)
        ids = {str(p.get("identity")) for p in participants}
    if identity in ids:
        sfu.set_can_publish(room_name, identity, can_publish)


def _sfu_remove_if_present(sfu, room_name: str, identity: str,
                           participant_ids: set[str] | None = None) -> None:
    ids = participant_ids
    if ids is None:
        participants = sfu.list_participants(room_name)
        ids = {str(p.get("identity")) for p in participants}
    if identity in ids:
        sfu.remove_participant(room_name, identity)


def _reconcile_sfu_snapshot(db: sqlite3.Connection, conference_id: str, room_name: str,
                             sfu, participants: list[dict]) -> dict:
    """Converge connected media identities to the latest NESS authorization.

    A bootstrap JWT has no media grants. This is the only general grant path.
    SQLite's write reservation is held across the SFU updates so a concurrent
    moderation, lease renewal, owner transfer, or subscription transition cannot
    be overtaken by an older heartbeat snapshot. The lock is intentionally
    bounded by the SFU control timeout and the supported deployment is one host
    with one SQLite authority; this is not a multi-host/NFS coordination scheme.

    Expired member leases are not treated as active merely because cleanup has
    not yet rewritten their membership rows. A room that is terminal or whose
    owner's entitlement has expired has no eligible media members.
    """
    current = time.time()
    lease_cutoff = current - _MEMBER_LEASE_SEC
    db.execute("BEGIN IMMEDIATE")
    try:
        room = _room(db, conference_id)
        room_active = bool(room and room["state"] == "live"
                           and room["media_provider"] == "sfu"
                           and str(room["sfu_room_name"] or "") == str(room_name))
        subscription_expired = False
        room_closed = False
        if room_active and not _active_group_subscription(db, str(room["owner_wallet_id"]), current):
            subscription_expired = True
            room_closed = _close_room_for_subscription_expiry(db, room, current)
            room_active = False

        rows = db.execute(
            "SELECT wallet_id,role,is_muted,last_seen_at FROM voip_conference_members "
            "WHERE conference_id=? AND member_state='active'", (conference_id,)
        ).fetchall() if room_active else []
        fresh_rows = [row for row in rows if float(row["last_seen_at"] or 0) >= lease_cutoff]
        expired_member_count = len(rows) - len(fresh_rows)
        expected = {
            _sfu_identity(conference_id, str(row["wallet_id"])): {
                "canPublish": bool(row["role"] in ("owner", "moderator", "speaker") and not row["is_muted"]),
                "canSubscribe": True,
                "canPublishSources": (["MICROPHONE"] if row["role"] in ("owner", "moderator", "speaker") and not row["is_muted"] else []),
            }
            for row in fresh_rows
        }
        present_ids = set()
        mutations: list[tuple[Callable[..., Any], tuple, dict]] = []
        removed = 0
        permission_updates = 0
        for participant in participants:
            identity = str(participant.get("identity") or "")
            if not identity:
                continue
            present_ids.add(identity)
            if identity not in expected:
                mutations.append((sfu.remove_participant, (room_name, identity), {}))
                removed += 1
                continue
            permission = participant.get("permission")
            if not isinstance(permission, dict):
                permission = participant.get("permissions")
            actual = permission if isinstance(permission, dict) else {}
            required = expected[identity]
            # LiveKit defaults omitted grant fields permissively. Treat every missing
            # field as drift and explicitly write all four dimensions, including the audio-only source allowlist.
            actual_sources = actual.get("canPublishSources")
            if not isinstance(actual_sources, list):
                actual_sources = []
            normalized_sources = sorted(str(source).upper() for source in actual_sources)
            if (actual.get("canPublish") is None
                    or bool(actual.get("canPublish")) != required["canPublish"]
                    or actual.get("canSubscribe") is None
                    or bool(actual.get("canSubscribe")) != required["canSubscribe"]
                    or actual.get("canPublishData") is None
                    or bool(actual.get("canPublishData"))
                    or normalized_sources != required["canPublishSources"]):
                setter = getattr(sfu, "set_permissions", None)
                if callable(setter):
                    mutations.append((setter, (room_name, identity), {
                        "can_publish": required["canPublish"],
                        "can_subscribe": required["canSubscribe"],
                    }))
                else:
                    # Compatibility fallback for older deterministic test doubles.
                    mutations.append((sfu.set_can_publish, (room_name, identity,
                                                              required["canPublish"]), {}))
                permission_updates += 1

        # A room is capped at eight participants. Execute independent participant
        # mutations concurrently so a slow SFU control path cannot multiply its
        # per-request timeout by the participant count while SQLite is write-locked.
        # The transaction remains open until every operation has completed, keeping
        # this batch linearizable against concurrent NESS moderation transitions.
        if mutations:
            workers = min(8, len(mutations))
            with ThreadPoolExecutor(max_workers=workers,
                                    thread_name_prefix="ness-sfu-reconcile") as executor:
                futures = [executor.submit(operation, *args, **kwargs)
                           for operation, args, kwargs in mutations]
                for future in futures:
                    future.result()
        db.commit()
        return {"removed_unknown": removed, "permission_updates": permission_updates,
                "present": len(present_ids), "authorized": len(expected),
                "expired_members_excluded": expired_member_count,
                "subscription_expired": subscription_expired,
                "room_closed": room_closed}
    except Exception:
        db.rollback()
        raise


def _reconcile_sfu_current(db: sqlite3.Connection, conference_id: str, room_name: str):
    """Fetch a fresh transport snapshot and apply the latest DB authority.

    Callers must never pass a cached grant decision into the SFU. The member
    role, mute bit, member lease, room lifecycle and payer entitlement are all
    re-read inside _reconcile_sfu_snapshot immediately before rights are applied.
    """
    from ness_voice_sfu import LiveKitSFU
    sfu = LiveKitSFU()
    participants = sfu.list_participants(room_name)
    outcome = _reconcile_sfu_snapshot(db, conference_id, room_name, sfu, participants)
    if outcome["subscription_expired"]:
        process_media_outbox(db)
    return sfu, outcome


def _close_room_for_subscription_expiry(db: sqlite3.Connection, room, now: float) -> bool:
    """Close a live room when its paying initiator's monthly entitlement expires."""
    conference_id = str(room["conference_id"])
    if room["state"] != "live" or room["media_provider"] != "sfu" or not room["sfu_room_name"]:
        return False
    if _active_group_subscription(db, str(room["owner_wallet_id"]), now):
        return False
    changed = db.execute(
        "UPDATE voip_conferences SET state='ended',is_locked=1,ended_at=?,updated_at=?,"
        "media_state='closing',version=version+1 WHERE conference_id=? AND state='live'",
        (now, now, conference_id),
    ).rowcount
    if not changed:
        return False
    db.execute(
        "UPDATE voip_conference_members SET member_state='left',left_at=?,left_reason='owner_subscription_expired',"
        "lease_resume_state=NULL,is_muted=1,hand_raised=0,updated_at=? "
        "WHERE conference_id=? AND member_state IN ('active','waiting')",
        (now, now, conference_id),
    )
    db.execute("UPDATE voip_conference_invites SET revoked_at=? WHERE conference_id=? AND revoked_at IS NULL",
               (now, conference_id))
    _audit(db, conference_id, None, "conference_closed_owner_subscription_expired",
           details={"billing_payer": "initiator_only"})
    _queue_media_outbox(db, conference_id, str(room["sfu_room_name"]), "delete_room",
                        idempotency_key=f"subscription-expiry-close:{conference_id}:{int(now)}", now=now)
    return True


def _reconcile_conference_media(db: sqlite3.Connection, conference_id: str,
                                participants: list[dict], now: float | None = None) -> dict:
    """Reconcile SFU membership without participant-level billing.

    Group access is funded by the room initiator's monthly subscription. The
    connected member list is used only for security reconciliation; guests'
    Voice wallets and prepaid seconds are never read or debited here.
    """
    current = time.time() if now is None else float(now)
    present = {str(p.get("identity")) for p in participants if p.get("identity")}
    db.execute("BEGIN IMMEDIATE")
    room = _room(db, conference_id)
    if not room or room["state"] != "live" or room["media_provider"] != "sfu" or not room["sfu_room_name"]:
        db.rollback()
        return {"checked": 0, "removed": [], "subscription_expired": False}
    last_reconcile = room["media_reconciled_at"]
    if last_reconcile is not None and current - float(last_reconcile) < 3.0:
        db.rollback()
        return {"checked": 0, "removed": [], "subscription_expired": False}
    if _close_room_for_subscription_expiry(db, room, current):
        db.commit()
        return {"checked": 0, "removed": [], "subscription_expired": True}
    db.execute("UPDATE voip_conferences SET media_reconciled_at=? WHERE conference_id=?",
               (current, conference_id))
    # The authoritative SFU snapshot is also checked by _reconcile_sfu_snapshot,
    # which removes unknown participants and repairs stale publish permissions.
    # This function deliberately performs no wallet reads or participant billing.
    db.commit()
    return {"checked": len(present), "removed": [], "subscription_expired": False}


def _queue_media_outbox(db: sqlite3.Connection, conference_id: str, room_name: str,
                        operation: str, *, wallet_id: str = "", idempotency_key: str,
                        now: float | None = None) -> None:
    """Persist a retryable media-plane revocation/close in the same DB transaction."""
    if operation not in {"remove_participant", "delete_room"}:
        raise ValueError("unsupported conference media outbox operation")
    db.execute(
        "INSERT OR IGNORE INTO voip_conference_media_outbox(conference_id,room_name,operation,"
        "participant_wallet_id,idempotency_key,created_at) VALUES(?,?,?,?,?,?)",
        (conference_id, room_name, operation, wallet_id, idempotency_key,
         time.time() if now is None else float(now)),
    )


def _rotate_sfu_room_for_revocation(db: sqlite3.Connection, room, *, reason: str,
                                    now: float | None = None) -> dict:
    """Fence self-hosted JWTs by moving survivors to a fresh SFU room epoch.

    LiveKit self-hosted does not provide Cloud token revocation. Removing one
    connected participant is insufficient when a previously refreshed JWT can
    reconnect with historical grants. Restrictive changes therefore rotate the
    room: a new room is provisioned first, the old room is durably queued for
    deletion, and all media tokens remain blocked until deletion is confirmed.

    Caller must hold BEGIN IMMEDIATE so room generation and the restrictive
    NESS state transition commit atomically. The newly-created room contains no
    participants and grants nobody; bootstrap tokens remain non-publishing.
    """
    if not room or room["state"] != "live" or room["media_provider"] != "sfu" or not room["sfu_room_name"]:
        return {"rotated": False, "generation": int((room["media_generation"] if room else 1) or 1)}
    from ness_voice_sfu import LiveKitSFU, room_name as make_room_name
    current = time.time() if now is None else float(now)
    old_name = str(room["sfu_room_name"])
    generation = int(room["media_generation"] or 1) + 1
    if generation > 2**31 - 1:
        raise RuntimeError("SFU room generation exhausted")
    sfu = LiveKitSFU()
    new_name = make_room_name(str(room["conference_id"]), sfu.cfg, generation=generation)
    remaining_ttl = max(60, int(float(room["expires_at"]) - current))
    # Provision first. On failure, the caller rolls back moderation and does not
    # report success. The old room remains authoritative and active.
    sfu.create_room(new_name, int(room["max_participants"]), remaining_ttl)
    db.execute("UPDATE voip_conferences SET sfu_room_name=?,media_generation=?,media_state='degraded',"
               "media_reconciled_at=NULL,updated_at=?,version=version+1 WHERE conference_id=? AND state='live'",
               (new_name, generation, current, str(room["conference_id"])))
    _queue_media_outbox(db, str(room["conference_id"]), old_name, "delete_room",
                        idempotency_key=f"room-epoch:{room['conference_id']}:{generation}:{hashlib.sha256(old_name.encode()).hexdigest()[:16]}",
                        now=current)
    return {"rotated": True, "generation": generation, "pending_old_room_deletion": True}


def process_media_outbox(db: sqlite3.Connection, now: float | None = None, limit: int = 100) -> dict:
    """Retry durable media revocations and room closes after transient SFU outages.

    This is deliberately safe to run from the web maintenance loop, Termux CLI or
    a VPS systemd timer. Every operation is idempotent and never grants permission.
    """
    current = time.time() if now is None else float(now)
    rows = db.execute(
        "SELECT * FROM voip_conference_media_outbox WHERE state='pending' AND next_attempt_at<=? "
        "ORDER BY id LIMIT ?", (current, max(1, min(500, int(limit))))
    ).fetchall()
    if not rows:
        pending = int(db.execute("SELECT COUNT(*) FROM voip_conference_media_outbox WHERE state='pending'").fetchone()[0])
        return {"processed": 0, "failed": 0, "pending": pending}
    processed = failed = 0
    sfu = None
    participant_cache: dict[str, set[str]] = {}
    for item in rows:
        try:
            if sfu is None:
                from ness_voice_sfu import LiveKitSFU, participant_identity
                sfu = LiveKitSFU()
            room_name = str(item["room_name"])
            if item["operation"] == "delete_room":
                sfu.delete_room(room_name)
            elif item["operation"] == "remove_participant":
                identity = participant_identity(str(item["conference_id"]),
                                                str(item["participant_wallet_id"]), sfu.cfg)
                present = participant_cache.get(room_name)
                if present is None:
                    present = {str(p.get("identity")) for p in sfu.list_participants(room_name)}
                    participant_cache[room_name] = present
                if identity in present:
                    sfu.remove_participant(room_name, identity)
                    present.discard(identity)
            db.execute("UPDATE voip_conference_media_outbox SET state='done',completed_at=?,last_error_code='' WHERE id=? AND state='pending'",
                       (current, item["id"]))
            if item["operation"] == "delete_room":
                remaining = int(db.execute("SELECT COUNT(*) FROM voip_conference_media_outbox WHERE conference_id=? AND operation='delete_room' AND state='pending'",
                                            (item["conference_id"],)).fetchone()[0])
                if remaining == 0:
                    db.execute("UPDATE voip_conferences SET media_state='closed',updated_at=? WHERE conference_id=? AND state IN ('ended','cancelled')",
                               (current, item["conference_id"]))
                    # For a live conference this delete may be an old-room epoch
                    # fence. The current room was provisioned before queueing it;
                    # it becomes eligible for fresh bootstrap tokens only after
                    # every old room deletion is confirmed.
                    db.execute("UPDATE voip_conferences SET media_state='ready',updated_at=? "
                               "WHERE conference_id=? AND state='live' AND media_provider='sfu' "
                               "AND media_state='degraded' AND sfu_room_name<>? "
                               "AND NOT EXISTS (SELECT 1 FROM voip_conference_media_outbox x "
                               "WHERE x.conference_id=? AND x.state='pending')",
                               (current, item["conference_id"], room_name, item["conference_id"]))
            processed += 1
        except Exception as exc:
            attempts = int(item["attempts"]) + 1
            delay = min(300, 2 ** min(attempts, 8))
            code = str(getattr(exc, "code", "SFU_UNAVAILABLE"))[:64]
            db.execute("UPDATE voip_conference_media_outbox SET attempts=?,next_attempt_at=?,last_error_code=? WHERE id=? AND state='pending'",
                       (attempts, current + delay, code, item["id"]))
            db.execute("UPDATE voip_conferences SET media_state='degraded',updated_at=?,version=version+1 WHERE conference_id=?",
                       (current, item["conference_id"]))
            failed += 1
    db.commit()
    pending = int(db.execute("SELECT COUNT(*) FROM voip_conference_media_outbox WHERE state='pending'").fetchone()[0])
    return {"processed": processed, "failed": failed, "pending": pending}


def register_routes(app, deps: dict, core: dict) -> None:
    """Mount signed conference control-plane routes on the existing Flask app."""
    request = deps["request"]
    jsonify = deps["jsonify"]
    auth = core["auth"]

    def feature_enabled() -> bool:
        raw = os.environ.get("NESS_VOIP_CONFERENCES_ENABLED", "1").strip().lower()
        return raw not in {"0", "false", "no", "off", "disabled"}

    def body() -> dict:
        value = request.get_json(silent=True) if getattr(request, "is_json", False) else None
        return value if isinstance(value, dict) else {}

    def reply(payload: dict, status: int = 200):
        if not feature_enabled():
            payload = {"success": False, "error_code": "CONFERENCES_DISABLED",
                       "error": "NESS Voice conference governance is disabled by the operator."}
            status = 503
        return jsonify(payload), status

    def authenticate(data: dict):
        db = deps["get_db"]()
        if not feature_enabled():
            return db, None
        wallet_id = auth(db, data)
        return db, wallet_id

    def require_moderator(db, conference_id: str, wallet_id: str, data: dict):
        member = _actor(db, conference_id, wallet_id, data, core)
        if not _moderator(member):
            return None, None
        return member, _room(db, conference_id)

    def subscription_payment_safeguards_ready() -> bool:
        """Non-market safeguards needed to create or settle a Group subscription."""
        required = ("_claim_tx", "_tx_already_used", "verify_nch_payment_on_chain",
                    "_payment_intent_verification_policy", "_payment_intent_snapshot_unchanged",
                    "_persist_verified_payment_address_credit", "_record_payment_address_credit",
                    "_normalize_txid", "_is_plausible_txid", "ExplorerUnavailable",
                    "PaymentVerificationError")
        media_ready, _, _ = _group_sfu_policy()
        return (
            media_ready
            and _group_subscription_price_usdt() is not None
            and os.environ.get("NESS_VOIP_GROUP_SUBSCRIPTION_SALES_ENABLED", "0").strip().lower() in {"1", "true", "yes", "on"}
            and os.environ.get("NESS_VOIP_GROUP_SUBSCRIPTION_PAYMENT_BINDING_CONFIRMED", "0").strip().lower() in {"1", "true", "yes", "on"}
            and all(callable(deps.get(name)) for name in required)
        )

    def group_market_valuation(*, force: bool = False) -> dict:
        """Quote the payer-facing NCH amount for the USDT monthly catalogue price."""
        catalog_price = _group_subscription_price_usdt()
        oracle_status = get_xbts_oracle_status()
        result = {
            "available": False,
            "asset": "NCH",
            "catalog_price_usdt": format(catalog_price.normalize(), "f") if catalog_price is not None else None,
            "usdt_asset": "XBTSX.USDT",
            "oracle_enabled": bool(oracle_status.get("enabled")),
            "pricing_activation_confirmed": bool(oracle_status.get("pricing_activation_confirmed")),
            "quote_ttl_seconds": int(oracle_status.get("quote_ttl_seconds") or 600),
            "status": "catalog_price_not_configured" if catalog_price is None else "oracle_disabled",
        }
        if catalog_price is None or not oracle_status.get("enabled"):
            return result
        try:
            quote = get_xbts_settlement_quote(
                "NCH", catalog_price, buffer_bps=_xbts_execution_buffer_bps(), force=force,
            )
        except InsufficientLiquidity as exc:
            result.update({"status": "insufficient_bid_liquidity", "error_code": exc.code})
            return result
        except XBTSOracleError as exc:
            result.update({"status": exc.code, "error_code": exc.code})
            return result
        except Exception:
            result.update({"status": "xbts_quote_internal_error", "error_code": "xbts_quote_internal_error"})
            return result
        result.update(quote)
        result["available"] = True
        result["pricing_activation_confirmed"] = bool(oracle_status.get("pricing_activation_confirmed"))
        # NCH checkout is a direct PrivateNess settlement. A qualified positive
        # on-chain price reference is sufficient to calculate the payer amount;
        # XBTS execution depth and maker concentration remain separate diagnostics.
        result["sales_eligible"] = (quote.get("pricing_available") is True
                                    and result["pricing_activation_confirmed"])
        result["status"] = "qualified" if result["sales_eligible"] else (
            "operator_qualification_required" if not result["pricing_activation_confirmed"]
            else "price_reference_unavailable"
        )
        return result

    def subscription_sales_ready(market_valuation: dict | None = None) -> bool:
        valuation = market_valuation if isinstance(market_valuation, dict) else {}
        return (
            subscription_payment_safeguards_ready()
            and bool(valuation.get("available"))
            and bool(valuation.get("sales_eligible"))
            and valuation.get("route") == "direct"
            and valuation.get("usdt_asset_id") == "1.3.5589"
            and int(valuation.get("amount_due_atomic_units") or 0) > 0
        )

    @app.route("/api/economics/market-value", methods=["GET"])
    def economics_market_value():
        """Keep reverse USDT market diagnostics private to the server process."""
        return jsonify({"success": False, "error_code": "NOT_FOUND"}), 404

    @app.route("/api/economics/settlement-quote", methods=["GET"])
    def economics_settlement_quote():
        """Never expose private USDT catalogue anchors through a public endpoint."""
        return jsonify({"success": False, "error_code": "NOT_FOUND"}), 404

    @app.route("/api/voip/group-subscription/status", methods=["POST"])
    def group_subscription_status():
        data = body(); db, wallet_id = authenticate(data)
        if not wallet_id:
            return reply({"success": False, "error": "Authentication failed"}, 401)
        current = time.time()
        subscription = _active_group_subscription(db, wallet_id, current)
        latest = db.execute(
            "SELECT expires_at FROM voip_group_subscriptions s WHERE owner_wallet_id=? "
            "AND NOT EXISTS (SELECT 1 FROM voip_group_subscription_events e "
            "WHERE e.subscription_id=s.subscription_id AND e.action='revoked') "
            "ORDER BY expires_at DESC LIMIT 1", (wallet_id,),
        ).fetchone()
        ready, _, release_reason = _group_sfu_policy()
        market_valuation = group_market_valuation()
        return reply({"success": True,
            "subscription": {"active": bool(subscription),
                "expires_at": float(subscription["expires_at"]) if subscription else (float(latest["expires_at"]) if latest else None),
                "plan": "monthly" if subscription else None,
                "price_nch": market_valuation.get("token_amount_due") if market_valuation.get("available") else None,
                "duration_days": _group_subscription_days(),
                # Room governance is independently useful for multi-device QA:
                # create/join/invitations/admission/moderation do not require a
                # media room. Audio and paid subscriptions remain separately gated.
                "control_plane_available": feature_enabled(),
                "group_calls_requested": os.environ.get("NESS_VOIP_GROUP_CALLS_ENABLED", "0").strip().lower() in {"1", "true", "yes", "on"},
                "group_sales_requested": os.environ.get("NESS_VOIP_GROUP_SUBSCRIPTION_SALES_ENABLED", "0").strip().lower() in {"1", "true", "yes", "on"},
                "sales_available": subscription_sales_ready(market_valuation),
                "media_release_ready": ready,
                "media_release_reason": release_reason},
            "billing": {"payer": "initiator_only", "invitees_pay": False}})

    @app.route("/api/voip/group-subscription/intent", methods=["POST"])
    def group_subscription_intent():
        data = body(); db, wallet_id = authenticate(data)
        if not wallet_id:
            return reply({"success": False, "error": "Authentication failed"}, 401)
        checkout_key = str(data.get("checkout_key") or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", checkout_key):
            return reply({"success": False, "error_code": "CHECKOUT_KEY_REQUIRED",
                          "error": "A persistent checkout id is required."}, 400)
        if not _rate(deps, f"voip_group_subscription_intent:{wallet_id}", 5, 300):
            return reply({"success": False, "error": "Too many subscription checkout attempts."}, 429)
        now = datetime.now(timezone.utc)
        catalog_price_usdt = _group_subscription_price_usdt()
        checkout_owner = f"voip_group:{wallet_id}"
        checkout_key_hash = hashlib.sha256(checkout_key.encode("ascii")).hexdigest()

        # Recover an existing idempotent checkout before requiring a new market
        # observation. A temporary oracle outage must not hide an address already
        # reserved for this exact owner/key/amount.
        mapped = None
        try:
            mapped = db.execute(
                "SELECT intent_id,plan,amount_nch FROM payment_checkout_keys "
                "WHERE product='voip_group' AND checkout_owner=? AND checkout_key_hash=?",
                (checkout_owner, checkout_key_hash),
            ).fetchone()
        except sqlite3.OperationalError as exc:
            if "no such table" not in str(exc).lower():
                return reply({"success": False, "error_code": "PAYMENT_CHECKOUT_LOOKUP_FAILED"}, 503)

        market_valuation: dict = {}
        if mapped:
            # The durable payment core will revalidate this mapping and return
            # the original immutable payment intent below. Resume must retain
            # the amount originally bound to the key even if the live catalogue
            # configuration was later disabled or changed.
            try:
                mapped_amount = int(mapped["amount_nch"])
            except (TypeError, ValueError):
                mapped_amount = 0
            if mapped["plan"] != "monthly" or mapped_amount <= 0:
                return reply({"success": False, "error_code": "CHECKOUT_BINDING_CONFLICT"}, 409)
            price = mapped_amount
            expires = now + timedelta(minutes=10)
        else:
            market_valuation = group_market_valuation(force=True)
            if not subscription_sales_ready(market_valuation):
                return reply({"success": False, "error_code": "GROUP_SUBSCRIPTION_SALES_NOT_READY",
                              "error": "The current NCH price or payment infrastructure is not ready. Please retry later."}, 503)
            try:
                price = int(market_valuation["amount_due_atomic_units"])
                if price <= 0 or price > 2_000_000_000:
                    raise ValueError("dynamic NCH amount outside payment-intent bounds")
                quote_expiry = datetime.fromisoformat(str(market_valuation["quote_expires_at"]).replace("Z", "+00:00"))
                expires = min(now + timedelta(minutes=10), quote_expiry)
            except (KeyError, TypeError, ValueError):
                return reply({"success": False, "error_code": "XBTS_SETTLEMENT_QUOTE_INVALID",
                              "error": "The XBTS NCH settlement amount or quote expiry is invalid."}, 503)
            if expires <= now:
                return reply({"success": False, "error_code": "XBTS_QUOTE_EXPIRED",
                              "error": "The XBTS market quote expired before checkout creation."}, 503)

        intent_id = secrets.token_urlsafe(24)
        try:
            created = persist_payment_intent(
                db, intent_id=intent_id, product="voip_group", plan="monthly",
                amount_nch=price, created_at=now.isoformat(), expires_at=expires.isoformat(),
                commit=False, checkout_key=checkout_key,
                checkout_owner=checkout_owner,
            )
            intent_id = str(created["intent_id"])
            prior = db.execute("SELECT * FROM voip_group_subscription_payments WHERE intent_id=?", (intent_id,)).fetchone()
            if created.get("resumed"):
                if (not prior or prior["owner_wallet_id"] != wallet_id or prior["plan"] != "monthly"
                        or int(prior["amount_nch"]) != int(created["amount_nch"])):
                    db.rollback()
                    return reply({"success": False, "error_code": "CHECKOUT_BINDING_CONFLICT",
                                  "error": "The saved subscription checkout does not match this identity or plan."}, 409)
            else:
                # A race may have created the mapping after the lookup above;
                # never create a payment row without a fresh qualified snapshot.
                if not market_valuation.get("sales_eligible") or market_valuation.get("route") != "direct":
                    db.rollback()
                    return reply({"success": False, "error_code": "XBTS_MARKET_REQUALIFICATION_REQUIRED"}, 503)
                db.execute("INSERT INTO voip_group_subscription_payments"
                    "(intent_id,owner_wallet_id,plan,amount_nch,state,created_at,expires_at,"
                    "catalog_price_usdt,target_usdt_with_buffer,execution_buffer_bps,"
                    "market_asset_id,market_value_usdt,market_rate_usdt_per_nch,market_route,"
                    "market_block_number,market_block_time,market_checked_at,market_quote_expires_at,"
                    "market_book_sha256,market_source) "
                    "VALUES(?,?, 'monthly',?,'pending',?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (intent_id, wallet_id, price, now.isoformat(), expires.isoformat(),
                     market_valuation.get("catalog_price_usdt"), market_valuation.get("target_usdt_with_buffer"),
                     market_valuation.get("execution_buffer_bps"),
                     market_valuation.get("usdt_asset_id"), market_valuation.get("market_value_usdt"),
                     market_valuation.get("effective_usdt_per_asset"), market_valuation.get("route"),
                     market_valuation.get("head_block_number"), market_valuation.get("head_block_time"),
                     market_valuation.get("checked_at_utc"), market_valuation.get("quote_expires_at"),
                     market_valuation.get("book_sha256"), market_valuation.get("source")))
            db.commit()
        except Exception as exc:
            db.rollback()
            payload, status = payment_intent_failure_response("voip_group_subscription_checkout", exc)
            return reply(payload, status)
        persisted_market = db.execute(
            "SELECT catalog_price_usdt,target_usdt_with_buffer,execution_buffer_bps,"
            "market_asset_id,market_value_usdt,market_rate_usdt_per_nch,market_route,"
            "market_block_number,market_block_time,market_checked_at,market_quote_expires_at,"
            "market_book_sha256,market_source FROM voip_group_subscription_payments WHERE intent_id=?",
            (intent_id,),
        ).fetchone()
        market_snapshot = dict(persisted_market) if persisted_market else {}
        return reply({"success": True, "intent_id": intent_id,
            "product": "voip_group", "plan": "monthly", "amount_nch": int(created["amount_nch"]),
            "pay_address": created["pay_address"], "expires_at": created["expires_at"],
            "address_source": created.get("address_source", "unknown"),
            "recoverable_after_expiry": created.get("address_source") == "xpub",
            "status": created.get("status", "pending"), "resumed": bool(created.get("resumed")),
            "billing": {"payer": "initiator_only", "invitees_pay": False}})

    @app.route("/api/voip/group-subscription/verify", methods=["POST"])
    def group_subscription_verify():
        data = body(); db, wallet_id = authenticate(data)
        if not wallet_id:
            return reply({"success": False, "error": "Authentication failed"}, 401)
        if not subscription_payment_safeguards_ready():
            return reply({"success": False, "error_code": "GROUP_SUBSCRIPTION_SALES_NOT_READY"}, 503)
        intent_id = str(data.get("intent_id") or "").strip()
        try:
            tx_hash = deps["_normalize_txid"](str(data.get("tx_hash") or ""))
        except Exception:
            tx_hash = ""
        if not intent_id or len(intent_id) > 160 or not deps["_is_plausible_txid"](tx_hash):
            return reply({"success": False, "error": "Invalid payment verification request."}, 400)
        payment = db.execute("""SELECT g.*,p.status AS core_status,p.expires_at AS core_expires,
            p.plan AS core_plan,p.amount_nch AS core_amount,p.pay_address AS core_address,
            p.tx_hash AS core_tx_hash,p.created_at AS core_created,p.wallet_id AS core_wallet_id,
            p.derivation_branch AS core_branch,p.derivation_index AS core_index,
            p.address_source AS core_source,p.chain_genesis_hash AS core_genesis
            FROM voip_group_subscription_payments g JOIN payment_intents p ON p.intent_id=g.intent_id
            WHERE g.intent_id=? AND g.owner_wallet_id=? AND p.product='voip_group'""",
            (intent_id, wallet_id)).fetchone()
        if not payment:
            return reply({"success": False, "error": "Group subscription payment intent not found."}, 404)
        if payment["state"] == "paid":
            if str(payment["tx_hash"] or "").lower() != tx_hash.lower():
                return reply({"success": False, "error_code": "PAYMENT_TXID_CONFLICT",
                              "error": "This subscription has already been settled by a different transaction."}, 409)
            sub = db.execute("SELECT * FROM voip_group_subscriptions WHERE subscription_id=? AND intent_id=? AND tx_hash=?",
                             (payment["subscription_id"], intent_id, tx_hash)).fetchone()
            if not sub:
                return reply({"success": False, "error_code": "SUBSCRIPTION_FULFILLMENT_RECOVERY_REQUIRED",
                              "recovery_required": True, "error": "The verified payment receipt exists but the exact subscription record needs recovery. Do not pay again."}, 503)
            return reply({"success": True, "already_paid": True,
                          "subscription": {"subscription_id": sub["subscription_id"],
                              "starts_at": sub["starts_at"], "expires_at": sub["expires_at"],
                              "active": float(sub["expires_at"]) > time.time()},
                          "billing": {"payer": "initiator_only", "invitees_pay": False}})
        suite_intent = {"intent_id": intent_id, "product": "voip_group", "plan": payment["core_plan"],
            "amount_nch": payment["core_amount"], "pay_address": payment["core_address"],
            "status": payment["core_status"], "tx_hash": payment["core_tx_hash"],
            "created_at": payment["core_created"], "expires_at": payment["core_expires"],
            "wallet_id": payment["core_wallet_id"], "derivation_branch": payment["core_branch"],
            "derivation_index": payment["core_index"], "address_source": payment["core_source"],
            "chain_genesis_hash": payment["core_genesis"]}
        if (suite_intent["plan"] != "monthly" or int(suite_intent["amount_nch"] or 0) != int(payment["amount_nch"])):
            return reply({"success": False, "error_code": "PAYMENT_INTENT_SNAPSHOT_MISMATCH"}, 409)
        allowed, late_xpub = deps["_payment_intent_verification_policy"](db, suite_intent, product="voip_group")
        if payment["core_status"] not in ("pending", "expired") or not allowed:
            return reply({"success": False, "error_code": "PAYMENT_INTENT_NOT_RECOVERABLE"}, 410)
        if deps["_tx_already_used"](db, tx_hash, product="voip_group", intent_id=intent_id):
            return reply({"success": False, "error_code": "PAYMENT_TXID_ALREADY_USED"}, 409)
        try:
            chain = deps["verify_nch_payment_on_chain"](
                tx_hash, expected_address=payment["core_address"],
                min_hours=int(payment["amount_nch"]), exact_amount=True,
                not_before=payment["core_created"],
                expected_chain_genesis_hash=payment["core_genesis"],
                allow_late_xpub_recovery=late_xpub)
        except deps["ExplorerUnavailable"] as exc:
            payload = deps.get("_explorer_unavailable_payload")
            return (jsonify(payload(exc)), 503) if callable(payload) else reply({"success": False, "error": "Payment explorer unavailable."}, 503)
        except deps["PaymentVerificationError"] as exc:
            return reply(public_payment_verification_error(exc), getattr(exc, "http_status", 400) or 400)
        except Exception:
            return reply({"success": False, "error": "Payment verification failed."}, 500)
        try:
            deps["_persist_verified_payment_address_credit"](
                db, intent=suite_intent, tx_hash=tx_hash, chain=chain,
                product="voip_group", plan="monthly", fulfillment_reference=wallet_id)
        except Exception:
            db.rollback()
            return reply({"success": False, "error_code": "PAYMENT_RECEIPT_RECOVERY_REQUIRED",
                          "recovery_required": True, "txid": tx_hash,
                          "error": "Payment proof was obtained but its permanent receipt could not be committed. Retry with the same TXID; do not pay again."}, 503)
        try:
            db.execute("BEGIN IMMEDIATE")
            current_payment = db.execute("SELECT * FROM voip_group_subscription_payments WHERE intent_id=?", (intent_id,)).fetchone()
            current_intent = db.execute("SELECT * FROM payment_intents WHERE intent_id=? AND product='voip_group'", (intent_id,)).fetchone()
            if (not current_payment or current_payment["state"] != "pending" or current_payment["owner_wallet_id"] != wallet_id
                    or not current_intent or current_intent["status"] not in ("pending", "expired")):
                db.rollback()
                # A concurrent verifier may have committed the exact same payment.
                return group_subscription_verify_replay(db, wallet_id, intent_id, tx_hash, reply)
            if not deps["_payment_intent_snapshot_unchanged"](dict(current_intent), suite_intent):
                raise RuntimeError("Group subscription payment snapshot changed")
            allowed_now, late_now = deps["_payment_intent_verification_policy"](db, dict(current_intent), product="voip_group")
            if not allowed_now or (bool(chain.get("late_xpub_recovery")) and not late_now):
                raise PermissionError("Group subscription payment is no longer recoverable")
            if not deps["_claim_tx"](db, tx_hash, "voip_group", amount_nch=int(chain["hours_received"]),
                                      ref_id=None, intent_id=intent_id, block_seq=chain.get("block_seq"),
                                      block_hash=chain.get("block_hash"), confirmations=chain.get("confirmations")):
                raise FileExistsError("Payment transaction already used")
            deps["_record_payment_address_credit"](db, intent=dict(current_intent), tx_hash=tx_hash,
                chain=chain, product="voip_group", plan="monthly", fulfillment_reference=wallet_id)
            now_epoch = time.time()
            previous = _active_group_subscription(db, wallet_id, now_epoch)
            starts_at = max(now_epoch, float(previous["expires_at"])) if previous else now_epoch
            expires_at = starts_at + _group_subscription_days() * 86400
            subscription_id = secrets.token_urlsafe(18)
            db.execute("INSERT INTO voip_group_subscriptions(subscription_id,owner_wallet_id,intent_id,tx_hash,amount_nch,starts_at,expires_at,created_at) VALUES(?,?,?,?,?,?,?,?)",
                (subscription_id, wallet_id, intent_id, tx_hash, int(payment["amount_nch"]), starts_at, expires_at, now_epoch))
            action = "renewed" if previous else "purchased"
            db.execute("INSERT INTO voip_group_subscription_events(subscription_id,owner_wallet_id,action,previous_expiry,resulting_expiry,intent_id,tx_hash,details_json,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (subscription_id, wallet_id, action, float(previous["expires_at"]) if previous else None,
                 expires_at, intent_id, tx_hash, json.dumps({"plan": "monthly", "days": _group_subscription_days()}, sort_keys=True), now_epoch))
            db.execute("UPDATE voip_group_subscription_payments SET state='paid',tx_hash=?,subscription_id=?,paid_at=? WHERE intent_id=? AND state='pending'",
                       (tx_hash, subscription_id, datetime.now(timezone.utc).isoformat(), intent_id))
            db.execute("UPDATE payment_intents SET status='paid',tx_hash=?,verified_at=? WHERE intent_id=? AND product='voip_group' AND status IN ('pending','expired')",
                       (tx_hash, datetime.now(timezone.utc).isoformat(), intent_id))
            if db.execute("SELECT changes()").fetchone()[0] != 1:
                raise RuntimeError("Group subscription suite payment intent state changed")
            db.commit()
            return reply({"success": True, "already_paid": False,
                "subscription": {"subscription_id": subscription_id, "starts_at": starts_at,
                    "expires_at": expires_at, "active": True, "plan": "monthly"},
                "billing": {"payer": "initiator_only", "invitees_pay": False}})
        except (PermissionError, FileExistsError, sqlite3.Error, RuntimeError, KeyError, ValueError):
            db.rollback()
            return reply({"success": False, "error_code": "SUBSCRIPTION_FULFILLMENT_CONFLICT",
                          "recovery_required": True, "txid": tx_hash,
                          "error": "The payment receipt is preserved, but subscription activation requires an exact same-intent retry or operator reconciliation. Do not pay again."}, 503)

    def group_subscription_verify_replay(db, wallet_id: str, intent_id: str, tx_hash: str, reply_fn):
        row = db.execute("SELECT * FROM voip_group_subscription_payments WHERE intent_id=? AND owner_wallet_id=? AND state='paid'",
                         (intent_id, wallet_id)).fetchone()
        if not row or str(row["tx_hash"] or "").lower() != tx_hash.lower():
            return reply_fn({"success": False, "error_code": "SUBSCRIPTION_FULFILLMENT_CONFLICT"}, 409)
        sub = db.execute("SELECT * FROM voip_group_subscriptions WHERE subscription_id=? AND intent_id=? AND tx_hash=?",
                         (row["subscription_id"], intent_id, tx_hash)).fetchone()
        if not sub:
            return reply_fn({"success": False, "error_code": "SUBSCRIPTION_FULFILLMENT_RECOVERY_REQUIRED",
                             "recovery_required": True, "error": "Subscription receipt recovery is required."}, 503)
        return reply_fn({"success": True, "already_paid": True,
            "subscription": {"subscription_id": sub["subscription_id"], "starts_at": sub["starts_at"],
                "expires_at": sub["expires_at"], "active": float(sub["expires_at"]) > time.time()},
            "billing": {"payer": "initiator_only", "invitees_pay": False}})

    @app.route("/api/voip/conferences/create", methods=["POST"])
    def conference_create():
        data = body(); db, wallet_id = authenticate(data)
        if not wallet_id:
            return reply({"success": False, "error": "Authentication failed"}, 401)
        device_id, tab_id = _validate_session(data, core)
        if not device_id or not tab_id:
            return reply({"success": False, "error": "A registered device and tab session are required."}, 400)
        request_id = str(data.get("request_id") or "")
        if not _REQUEST_ID_RE.fullmatch(request_id):
            return reply({"success": False, "error_code": "IDEMPOTENCY_KEY_REQUIRED", "error": "A stable request_id is required for safe room creation."}, 400)
        if not _rate(deps, f"voip_conference_create:{wallet_id}", 5, 3600):
            return reply({"success": False, "error": "Conference creation limit reached."}, 429)
        title = _clean_label(data.get("title"), 80, "NESS Voice conference")
        try:
            maximum = int(data.get("max_participants", os.environ.get("NESS_VOIP_GROUP_CALL_MAX_PARTICIPANTS", "4")))
        except (TypeError, ValueError):
            return reply({"success": False, "error": "Invalid participant limit."}, 400)
        if not 3 <= maximum <= 8:
            return reply({"success": False, "error": "Conference limit must be between 3 and 8 participants."}, 400)
        # One room link is shared with all invitees. The owner already occupies
        # one slot, so its bounded use count equals the remaining room capacity.
        initial_invite_uses = maximum - 1
        now = time.time()
        ttl = _env_int("NESS_VOIP_CONFERENCE_TTL_SEC", _DEFAULT_ROOM_TTL_SEC, 900, _MAX_ROOM_TTL_SEC)
        max_owned_rooms = _env_int("NESS_VOIP_CONFERENCE_MAX_ACTIVE_ROOMS_PER_OWNER", 3, 1, 10)
        try:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT * FROM voip_conferences WHERE owner_wallet_id=? AND create_request_id=?",
                (wallet_id, request_id),
            ).fetchone()
            if existing:
                if existing["title"] != title or int(existing["max_participants"]) != maximum:
                    db.rollback()
                    return reply({"success": False, "error_code": "IDEMPOTENCY_CONFLICT", "error": "This request_id was already used with different room parameters."}, 409)
                if existing["state"] != "lobby" or existing["expires_at"] <= now:
                    db.rollback()
                    return reply({"success": False, "error_code": "ROOM_CREATE_ALREADY_TERMINAL", "error": "This idempotent room creation already completed and its lobby is no longer available."}, 409)
                invite_token = secrets.token_urlsafe(32)
                invite_id = secrets.token_urlsafe(18)
                db.execute("UPDATE voip_conference_invites SET revoked_at=? WHERE conference_id=? AND request_id=? AND revoked_at IS NULL",
                           (now, existing["conference_id"], request_id))
                db.execute(
                    "INSERT INTO voip_conference_invites(invite_id,conference_id,token_hash,created_by,max_uses,uses_count,created_at,expires_at,request_id) "
                    "VALUES(?,?,?,?,?,0,?,?,?)",
                    (invite_id, existing["conference_id"], _invite_hash(invite_token), wallet_id, initial_invite_uses, now, min(now + ttl, now + 86400), request_id),
                )
                _audit(db, existing["conference_id"], wallet_id, "conference_create_replayed", details={"request_id": request_id, "replacement_invite_id": invite_id})
                db.commit()
                return reply({"success": True, "replayed": True,
                    "conference": {"conference_id": existing["conference_id"], "title": existing["title"],
                        "state": "lobby", "is_locked": bool(existing["is_locked"]), "role": "owner", "member_state": "active",
                        "max_participants": maximum, "media_available": False, "media_state": "not_configured"},
                    "invite": {"invite_id": invite_id, "token": invite_token, "max_uses": initial_invite_uses,
                               "expires_at": min(now + ttl, now + 86400)},
                    "warning": "The existing room was recovered; its previous request invitation was revoked and replaced."}, 200)

            active_rooms = int(db.execute(
                "SELECT COUNT(*) FROM voip_conferences WHERE owner_wallet_id=? AND state IN ('lobby','live')",
                (wallet_id,),
            ).fetchone()[0])
            if active_rooms >= max_owned_rooms:
                db.rollback()
                return reply({"success": False, "error": "This identity already owns the maximum number of active conference rooms."}, 409)
            conference_id = secrets.token_urlsafe(24)
            invite_token = secrets.token_urlsafe(32)
            invite_id = secrets.token_urlsafe(18)
            db.execute(
                "INSERT INTO voip_conferences(conference_id,owner_wallet_id,title,state,is_locked,max_participants,media_provider,created_at,updated_at,expires_at,create_request_id,create_device_id) "
                "VALUES(?,?,?,'lobby',0,?,'none',?,?,?,?,?)",
                (conference_id, wallet_id, title, maximum, now, now, now + ttl, request_id, device_id),
            )
            db.execute(
                "INSERT INTO voip_conference_members(conference_id,wallet_id,role,member_state,display_name,device_id,tab_id," 
                "invited_by,joined_at,admitted_at,last_seen_at,left_at,hand_raised,is_muted,updated_at) "
                "VALUES(?,?,'owner','active',?,?,?,?,?,?,?,NULL,0,0,?)",
                (conference_id, wallet_id, _clean_label(data.get("display_name"), 32, "Host"), device_id, tab_id,
                 wallet_id, now, now, now, now),
            )
            db.execute(
                "INSERT INTO voip_conference_invites(invite_id,conference_id,token_hash,created_by,max_uses,uses_count,created_at,expires_at,request_id) "
                "VALUES(?,?,?,?,?,0,?,?,?)",
                (invite_id, conference_id, _invite_hash(invite_token), wallet_id, initial_invite_uses, now, min(now + ttl, now + 86400), request_id),
            )
            _audit(db, conference_id, wallet_id, "conference_created", details={"max_participants": maximum, "media_state": "control_only"})
            db.commit()
        except sqlite3.Error:
            db.rollback()
            return reply({"success": False, "error": "Conference could not be created."}, 500)
        return reply({"success": True, "replayed": False, "conference": {"conference_id": conference_id, "title": title,
            "state": "lobby", "is_locked": False, "role": "owner", "member_state": "active",
            "max_participants": maximum, "media_available": False, "media_state": "not_configured"},
            "invite": {"invite_id": invite_id, "token": invite_token, "max_uses": initial_invite_uses,
                       "expires_at": now + min(ttl, 86400)},
            "warning": "Room governance is ready. Group audio remains unavailable until a server-enforcing SFU is configured and release-qualified."}, 201)

    @app.route("/api/voip/conferences/invites/create", methods=["POST"])
    def conference_invite_create():
        data = body(); db, wallet_id = authenticate(data)
        if not wallet_id:
            return reply({"success": False, "error": "Authentication failed"}, 401)
        conference_id = str(data.get("conference_id") or "")
        request_id = str(data.get("request_id") or "")
        if not _ROOM_ID_RE.fullmatch(conference_id):
            return reply({"success": False, "error": "Invalid conference identifier."}, 400)
        if not _REQUEST_ID_RE.fullmatch(request_id):
            return reply({"success": False, "error_code": "IDEMPOTENCY_KEY_REQUIRED", "error": "A stable request_id is required for safe invitation creation."}, 400)
        try:
            max_uses = int(data.get("max_uses", 1)); ttl = int(data.get("ttl_seconds", 3600))
        except (TypeError, ValueError):
            return reply({"success": False, "error": "Invalid invitation limits."}, 400)
        if not 1 <= max_uses <= 24 or not 300 <= ttl <= 86400:
            return reply({"success": False, "error": "Invitation use count or lifetime is outside allowed limits."}, 400)
        if not _rate(deps, f"voip_conference_invite:{conference_id}:{wallet_id}", 20, 3600):
            return reply({"success": False, "error": "Invitation creation limit reached."}, 429)
        token = secrets.token_urlsafe(32); invite_id = secrets.token_urlsafe(18); now = time.time()
        db.execute("BEGIN IMMEDIATE")
        actor, room = require_moderator(db, conference_id, wallet_id, data)
        if not actor or not room or room["state"] not in ("lobby", "live"):
            db.rollback()
            return reply({"success": False, "error": "Only an active room owner or moderator can invite participants to an open conference."}, 403)
        if room["is_locked"]:
            db.rollback()
            return reply({"success": False, "error": "Unlock the conference before creating invitations."}, 409)
        prior = db.execute(
            "SELECT max_uses,expires_at,created_at FROM voip_conference_invites "
            "WHERE conference_id=? AND created_by=? AND request_id=? ORDER BY created_at DESC LIMIT 1",
            (conference_id, wallet_id, request_id),
        ).fetchone()
        if prior and (int(prior["max_uses"]) != max_uses or abs((float(prior["expires_at"]) - float(prior["created_at"])) - ttl) > 2):
            db.rollback()
            return reply({"success": False, "error_code": "IDEMPOTENCY_CONFLICT", "error": "This request_id was already used with different invitation limits."}, 409)
        try:
            if prior:
                db.execute("UPDATE voip_conference_invites SET revoked_at=? WHERE conference_id=? AND created_by=? AND request_id=? AND revoked_at IS NULL",
                           (now, conference_id, wallet_id, request_id))
            db.execute(
                "INSERT INTO voip_conference_invites(invite_id,conference_id,token_hash,created_by,max_uses,uses_count,created_at,expires_at,request_id) "
                "VALUES(?,?,?,?,?,0,?,?,?)",
                (invite_id, conference_id, _invite_hash(token), wallet_id, max_uses, now, now + ttl, request_id),
            )
            _audit(db, conference_id, wallet_id, "invite_recovered" if prior else "invite_created",
                   details={"invite_id": invite_id, "max_uses": max_uses, "ttl_seconds": ttl, "request_id": request_id})
            db.commit()
        except sqlite3.Error:
            db.rollback()
            return reply({"success": False, "error": "Invitation could not be created."}, 500)
        return reply({"success": True, "replayed": bool(prior),
                      "invite": {"invite_id": invite_id, "token": token, "max_uses": max_uses, "expires_at": now + ttl}})

    @app.route("/api/voip/conferences/join", methods=["POST"])
    def conference_join():
        data = body(); db, wallet_id = authenticate(data)
        if not wallet_id:
            return reply({"success": False, "error": "Authentication failed"}, 401)
        conference_id = str(data.get("conference_id") or ""); token = str(data.get("invite_token") or "")
        device_id, tab_id = _validate_session(data, core)
        if not _ROOM_ID_RE.fullmatch(conference_id) or (token and not _TOKEN_RE.fullmatch(token)) or not device_id or not tab_id:
            return reply({"success": False, "error": "A valid conference identifier and registered device/tab are required."}, 400)
        display_name = _clean_label(data.get("display_name"), 32, "Guest")
        if not _rate(deps, f"voip_conference_join:{wallet_id}", 12, 300):
            return reply({"success": False, "error": "Conference join rate limit reached."}, 429)
        now = time.time()
        db.execute("BEGIN IMMEDIATE")
        try:
            room = _room(db, conference_id)
            if not room or room["state"] not in ("lobby", "live") or room["expires_at"] <= now:
                db.rollback(); return reply({"success": False, "error": "Conference is unavailable."}, 404)
            db.execute("DELETE FROM voip_conference_bans WHERE conference_id=? AND expires_at IS NOT NULL AND expires_at<=?", (conference_id, now))
            if db.execute("SELECT 1 FROM voip_conference_bans WHERE conference_id=? AND wallet_id=?", (conference_id, wallet_id)).fetchone():
                db.rollback(); return reply({"success": False, "error": "You are banned from this conference."}, 403)
            if room["is_locked"]:
                db.rollback(); return reply({"success": False, "error": "Conference is locked."}, 423)
            if _blocked_with_room_member(db, conference_id, wallet_id):
                db.rollback(); return reply({"success": False, "error": "A blocked identity is already in this conference."}, 403)
            existing = _member(db, conference_id, wallet_id)
            if existing and existing["role"] == "owner" and room["owner_wallet_id"] == wallet_id and existing["member_state"] == "left":
                occupied = int(db.execute("SELECT COUNT(*) FROM voip_conference_members WHERE conference_id=? AND member_state IN ('active','waiting')",
                                          (conference_id,)).fetchone()[0])
                if occupied >= int(room["max_participants"]):
                    db.rollback(); return reply({"success": False, "error": "Conference is full; the owner session cannot be reclaimed yet."}, 409)
                db.execute("UPDATE voip_conference_members SET member_state='active',device_id=?,tab_id=?,last_seen_at=?,left_at=NULL,left_reason='',lease_resume_state=NULL,updated_at=? WHERE conference_id=? AND wallet_id=?",
                           (device_id, tab_id, now, now, conference_id, wallet_id))
                _audit(db, conference_id, wallet_id, "owner_session_reclaimed")
                db.commit()
                return reply({"success": True, "conference_id": conference_id, "member_state": "active", "role": "owner", "session_reclaimed": True})
            if (existing and existing["member_state"] == "left" and existing["left_reason"] == "lease_expired"
                    and existing["device_id"] == device_id and existing["lease_resume_state"] in ("active", "waiting")):
                occupied = int(db.execute("SELECT COUNT(*) FROM voip_conference_members WHERE conference_id=? AND member_state IN ('active','waiting')",
                                          (conference_id,)).fetchone()[0])
                if occupied >= int(room["max_participants"]):
                    db.rollback(); return reply({"success": False, "error": "Conference is full; this session cannot be resumed yet."}, 409)
                restored_state = existing["lease_resume_state"]
                db.execute(
                    "UPDATE voip_conference_members SET member_state=?,device_id=?,tab_id=?,last_seen_at=?,left_at=NULL,"
                    "left_reason='',lease_resume_state=NULL,is_muted=1,hand_raised=0,updated_at=? WHERE conference_id=? AND wallet_id=?",
                    (restored_state, device_id, tab_id, now, now, conference_id, wallet_id),
                )
                _audit(db, conference_id, wallet_id, "member_session_resumed_after_lease_expiry",
                       details={"restored_state": restored_state, "audio_muted_until_server_grant": True})
                db.commit()
                return reply({"success": True, "conference_id": conference_id, "member_state": restored_state,
                              "role": existing["role"], "session_resumed": True, "is_muted": True})
            if existing and existing["member_state"] in ("active", "waiting"):
                same_session = _member_session_ok(existing, wallet_id, device_id, tab_id)
                stale_same_device = (existing["device_id"] == device_id and now - float(existing["last_seen_at"]) > _STALE_SESSION_SEC)
                if same_session:
                    if now - float(existing["last_seen_at"]) > _STALE_SESSION_SEC:
                        db.execute("UPDATE voip_conference_members SET last_seen_at=?,is_muted=1,hand_raised=0,updated_at=? "
                                   "WHERE conference_id=? AND wallet_id=? AND member_state IN ('active','waiting')",
                                   (now, now, conference_id, wallet_id))
                        _audit(db, conference_id, wallet_id, "member_session_reactivated_muted",
                               details={"same_device_tab": True, "audio_muted_until_floor_grant": True})
                        db.commit()
                        return reply({"success": True, "conference_id": conference_id,
                                      "member_state": existing["member_state"], "role": existing["role"],
                                      "is_muted": True, "session_reactivated": True})
                    db.rollback(); return reply({"success": True, "conference_id": conference_id, "member_state": existing["member_state"], "role": existing["role"], "deduplicated": True})
                if not stale_same_device:
                    db.rollback(); return reply({"success": False, "error": "This identity already has an active conference session on another tab or device."}, 409)
                db.execute("UPDATE voip_conference_members SET device_id=?,tab_id=?,last_seen_at=?,is_muted=1,hand_raised=0,updated_at=? WHERE conference_id=? AND wallet_id=?",
                           (device_id, tab_id, now, now, conference_id, wallet_id))
                _audit(db, conference_id, wallet_id, "member_session_rebound",
                       details={"reason": "stale_same_device_session", "audio_muted_until_explicit_moderation": True})
                db.commit()
                return reply({"success": True, "conference_id": conference_id, "member_state": existing["member_state"], "role": existing["role"], "is_muted": True, "session_rebound": True})
            if not token or not _TOKEN_RE.fullmatch(token):
                db.rollback(); return reply({"success": False, "error": "A valid invitation is required for a new conference membership."}, 403)
            invite = db.execute(
                "SELECT * FROM voip_conference_invites WHERE conference_id=? AND token_hash=? AND revoked_at IS NULL AND expires_at>? AND uses_count<max_uses",
                (conference_id, _invite_hash(token), now),
            ).fetchone()
            if not invite:
                db.rollback(); return reply({"success": False, "error": "Invitation is invalid, expired, revoked or exhausted."}, 403)
            current = int(db.execute("SELECT COUNT(*) FROM voip_conference_members WHERE conference_id=? AND member_state IN ('waiting','active')", (conference_id,)).fetchone()[0])
            if current >= int(room["max_participants"]):
                db.rollback(); return reply({"success": False, "error": "Conference is full."}, 409)
            used = db.execute("UPDATE voip_conference_invites SET uses_count=uses_count+1 WHERE invite_id=? AND uses_count<max_uses AND revoked_at IS NULL",
                              (invite["invite_id"],)).rowcount
            if used != 1:
                db.rollback(); return reply({"success": False, "error": "Invitation was consumed concurrently."}, 409)
            if existing:
                db.execute("UPDATE voip_conference_members SET role='listener',member_state='waiting',display_name=?,device_id=?,tab_id=?,invited_by=?,joined_at=?,admitted_at=NULL,last_seen_at=?,left_at=NULL,left_reason='',lease_resume_state=NULL,hand_raised=0,is_muted=1,updated_at=? WHERE conference_id=? AND wallet_id=?",
                           (display_name, device_id, tab_id, invite["created_by"], now, now, now, conference_id, wallet_id))
            else:
                db.execute("INSERT INTO voip_conference_members(conference_id,wallet_id,role,member_state,display_name,device_id,tab_id,invited_by,joined_at,last_seen_at,is_muted,updated_at) "
                           "VALUES(?,?,'listener','waiting',?,?,?,?,?,?,1,?)",
                           (conference_id, wallet_id, display_name, device_id, tab_id, invite["created_by"], now, now, now))
            _audit(db, conference_id, wallet_id, "member_join_requested", details={"invite_id": invite["invite_id"]})
            db.commit()
        except sqlite3.Error:
            db.rollback(); return reply({"success": False, "error": "Could not join conference."}, 500)
        return reply({"success": True, "conference_id": conference_id, "member_state": "waiting", "role": "listener", "media_available": False,
                      "message": "Your admission request is pending moderator approval. Media credentials are issued only after server admission."}, 202)

    @app.route("/api/voip/conferences/list", methods=["POST"])
    def conference_list():
        data = body(); db, wallet_id = authenticate(data)
        if not wallet_id:
            return reply({"success": False, "error": "Authentication failed"}, 401)
        rows = db.execute(
            "SELECT c.conference_id,c.title,c.state,c.is_locked,c.max_participants,c.owner_wallet_id,c.created_at,c.updated_at,"
            "c.media_provider,c.media_state,m.role,m.member_state,"
            "CASE WHEN c.state IN ('ended','cancelled') THEN 1 ELSE 0 END AS is_archive "
            "FROM voip_conferences c JOIN voip_conference_members m ON m.conference_id=c.conference_id "
            "WHERE (m.wallet_id=? AND m.member_state IN ('active','waiting')) "
            "OR (c.owner_wallet_id=? AND c.state IN ('ended','cancelled')) "
            "ORDER BY CASE WHEN c.state IN ('lobby','live') THEN 0 ELSE 1 END,c.updated_at DESC LIMIT 30",
            (wallet_id, wallet_id),
        ).fetchall()
        conferences = [dict(r) for r in rows]
        for item in conferences:
            item["media_available"] = bool(item["state"] == "live" and item["media_provider"] == "sfu"
                                            and item["media_state"] == "ready" and _group_sfu_policy()[0])
        return reply({"success": True, "conferences": conferences})

    @app.route("/api/voip/conferences/<conference_id>/state", methods=["POST"])
    def conference_state(conference_id):
        data = body(); db, wallet_id = authenticate(data)
        if not wallet_id:
            return reply({"success": False, "error": "Authentication failed"}, 401)
        if not _ROOM_ID_RE.fullmatch(conference_id):
            return reply({"success": False, "error": "Invalid conference identifier."}, 400)
        room = _room(db, conference_id)
        actor = _actor(db, conference_id, wallet_id, data, core, allow_waiting=True)
        archived_owner = False
        if room and not actor and room["state"] in ("ended", "cancelled") and room["owner_wallet_id"] == wallet_id:
            archived_member = _member(db, conference_id, wallet_id)
            # The request is still signed by the owner's cryptographic identity.
            # Archive access is read-only, so it may survive a tab/device rotation.
            if archived_member and archived_member["role"] == "owner" and archived_member["member_state"] == "left":
                actor = archived_member
                archived_owner = True
        if not room or not actor:
            return reply({"success": False, "error": "Conference membership or session is not active."}, 403)
        is_mod = _moderator(actor) or archived_owner
        if actor["member_state"] == "waiting":
            return reply({"success": True, "conference": {"conference_id": conference_id, "title": room["title"], "state": room["state"], "is_locked": bool(room["is_locked"])},
                          "member": {"role": actor["role"], "member_state": "waiting"}, "participants": [], "waiting_count": 0,
                          "media_available": False})
        if archived_owner:
            rows = db.execute(
                "SELECT wallet_id,role,member_state,display_name,hand_raised,is_muted,joined_at,last_seen_at "
                "FROM voip_conference_members WHERE conference_id=? "
                "ORDER BY CASE role WHEN 'owner' THEN 0 WHEN 'moderator' THEN 1 WHEN 'speaker' THEN 2 ELSE 3 END,joined_at ASC",
                (conference_id,),
            ).fetchall()
        else:
            rows = db.execute(
                "SELECT wallet_id,role,member_state,display_name,hand_raised,is_muted,joined_at,last_seen_at "
                "FROM voip_conference_members WHERE conference_id=? AND member_state IN ('active','waiting') "
                "AND (member_state='active' OR ?=1) ORDER BY CASE role WHEN 'owner' THEN 0 WHEN 'moderator' THEN 1 WHEN 'speaker' THEN 2 ELSE 3 END,hand_raised DESC,joined_at ASC",
                (conference_id, 1 if is_mod else 0),
            ).fetchall()
        return reply({"success": True, "conference": {"conference_id": conference_id, "title": room["title"], "state": room["state"],
            "is_locked": bool(room["is_locked"]), "max_participants": room["max_participants"], "expires_at": room["expires_at"], "version": room["version"],
            "media_provider": "livekit" if room["media_provider"] == "sfu" else None,
            "media_state": room["media_state"],
            "media_generation": int(room["media_generation"] or 1),
            "billing": {"model": "monthly_owner_subscription", "payer": "initiator_only",
                        "invitees_pay": False}},
            "member": {"wallet_id": wallet_id, "role": actor["role"], "member_state": actor["member_state"], "hand_raised": bool(actor["hand_raised"]), "is_muted": bool(actor["is_muted"])},
            "participants": [dict(r) for r in rows],
            "waiting_count": sum(1 for r in rows if r["member_state"] == "waiting") if is_mod else 0,
            "media_available": bool(room["state"] == "live" and room["media_provider"] == "sfu" and room["media_state"] == "ready" and _group_sfu_policy()[0]),
            "media_reason": None if room["media_state"] == "ready" else room["media_state"],
            "archive_read_only": archived_owner})

    @app.route("/api/voip/conferences/<conference_id>/heartbeat", methods=["POST"])
    def conference_heartbeat(conference_id):
        data = body(); db, wallet_id = authenticate(data)
        if not wallet_id:
            return reply({"success": False, "error": "Authentication failed"}, 401)
        if not _rate(deps, f"voip_conference_heartbeat:{conference_id}:{wallet_id}", 20, 60):
            return reply({"success": False, "error": "Conference heartbeat rate limit reached."}, 429)
        now = time.time(); db.execute("BEGIN IMMEDIATE")
        actor = _actor(db, conference_id, wallet_id, data, core, allow_waiting=True)
        if not actor:
            db.rollback(); return reply({"success": False, "error": "Conference session is not owned by this device/tab."}, 409)
        lease_was_stale = now - float(actor["last_seen_at"]) > _MEMBER_LEASE_SEC
        db.execute("UPDATE voip_conference_members SET last_seen_at=?,is_muted=CASE WHEN ? THEN 1 ELSE is_muted END,"
                   "hand_raised=CASE WHEN ? THEN 0 ELSE hand_raised END,updated_at=? WHERE conference_id=? AND wallet_id=?",
                   (now, 1 if lease_was_stale else 0, 1 if lease_was_stale else 0, now, conference_id, wallet_id))
        if lease_was_stale:
            _audit(db, conference_id, wallet_id, "member_lease_reactivated_muted",
                   details={"audio_muted_until_floor_grant": True})
        db.commit()
        room = _room(db, conference_id)
        if lease_was_stale and room and room["state"] == "live" and room["media_provider"] == "sfu" and room["sfu_room_name"]:
            try:
                sfu, media_participants = _sfu_list_or_fail(str(room["sfu_room_name"]))
                _sfu_set_permission_if_present(sfu, str(room["sfu_room_name"]),
                    _sfu_identity(conference_id, wallet_id), False,
                    {str(item.get("identity")) for item in media_participants})
            except Exception:
                db.execute("UPDATE voip_conferences SET media_state='degraded',updated_at=?,version=version+1 WHERE conference_id=? AND state='live'",
                           (now, conference_id)); db.commit()
                return reply({"success": False, "error_code": "SFU_ENFORCEMENT_FAILED",
                              "error": "The resumed session was muted in NESS, but the SFU did not confirm media revocation."}, 503)
        media = {"available": False, "connected": False, "media_state": "not_configured"}
        if room and room["state"] == "live" and room["media_provider"] == "sfu" and room["sfu_room_name"]:
            try:
                sfu, participants = _sfu_list_or_fail(str(room["sfu_room_name"]))
                outcome = _reconcile_conference_media(db, conference_id, participants, now)
                # Heartbeats are also a recovery worker for durable room-epoch
                # fences and media revocations. Drain due operations on every
                # pulse, then always fetch a fresh snapshot before enabling media.
                outbox = process_media_outbox(db, now=now)
                if outbox["failed"]:
                    raise RuntimeError("SFU media outbox could not apply one or more revocations")
                if outcome.get("subscription_expired"):
                    # The durable delete_room operation has already closed the SFU
                    # room. Do not issue ListParticipants against a room that was
                    # intentionally deleted; return the final lifecycle state.
                    closed_room = _room(db, conference_id)
                    media = {"available": False, "connected": False,
                             "media_state": str(closed_room["media_state"] if closed_room else "closed"),
                             "subscription_expired": True,
                             "pending_media_operations": int(outbox["pending"]),
                             "billing": {"model": "monthly_owner_subscription",
                                         "payer": "initiator_only", "participants_charged": False}}
                    return reply({"success": True, "last_seen_at": now,
                                  "member_state": "left", "media": media,
                                  "error_code": "GROUP_SUBSCRIPTION_EXPIRED",
                                  "message": "The owner's group subscription expired; the conference has been closed."})
                # Re-read after subscription/outbox changes. Never trust an earlier
                # SFU snapshot after the membership ledger may have changed.
                participants = sfu.list_participants(str(room["sfu_room_name"]))
                convergence = _reconcile_sfu_snapshot(db, conference_id, str(room["sfu_room_name"]), sfu, participants)
                if convergence["subscription_expired"]:
                    outbox = process_media_outbox(db, now=now)
                    closed_room = _room(db, conference_id)
                    media = {"available": False, "connected": False,
                             "media_state": str(closed_room["media_state"] if closed_room else "closed"),
                             "subscription_expired": True,
                             "pending_media_operations": int(outbox["pending"]),
                             "billing": {"model": "monthly_owner_subscription",
                                         "payer": "initiator_only", "participants_charged": False}}
                    return reply({"success": True, "last_seen_at": now,
                                  "member_state": "left", "media": media,
                                  "error_code": "GROUP_SUBSCRIPTION_EXPIRED",
                                  "message": "The owner's group subscription expired; the conference has been closed."})
                if convergence["removed_unknown"] or convergence["permission_updates"]:
                    participants = sfu.list_participants(str(room["sfu_room_name"]))
                pending = int(db.execute(
                    "SELECT COUNT(*) FROM voip_conference_media_outbox WHERE conference_id=? AND state='pending'",
                    (conference_id,)).fetchone()[0])
                if pending == 0 and bool(_group_sfu_policy()[0]):
                    db.execute("UPDATE voip_conferences SET media_state='ready',updated_at=? "
                               "WHERE conference_id=? AND state='live' AND media_provider='sfu'",
                               (now, conference_id)); db.commit()
                else:
                    db.execute("UPDATE voip_conferences SET media_state='degraded',updated_at=? "
                               "WHERE conference_id=? AND state='live' AND media_provider='sfu'",
                               (now, conference_id)); db.commit()
                connected_ids = {str(item.get("identity")) for item in participants}
                media_room = _room(db, conference_id)
                is_ready = bool(media_room and media_room["media_state"] == "ready" and pending == 0)
                media = {"available": is_ready,
                         "connected": _sfu_identity(conference_id, wallet_id) in connected_ids,
                         "media_state": "ready" if is_ready else "degraded",
                         "removed_unknown_participants": convergence["removed_unknown"],
                         "permission_repairs": convergence["permission_updates"],
                         "pending_media_operations": pending,
                         "billing": {"model": "monthly_owner_subscription", "payer": "initiator_only",
                                     "participants_charged": False}}
            except Exception:
                try:
                    db.execute("UPDATE voip_conferences SET media_state='degraded',updated_at=?,version=version+1 WHERE conference_id=? AND state='live'",
                               (now, conference_id)); db.commit()
                except sqlite3.Error:
                    db.rollback()
                media = {"available": False, "connected": False, "media_state": "degraded"}
                return reply({"success": False, "error_code": "SFU_RECONCILIATION_FAILED",
                              "error": "The media control plane could not verify conference participants. New media tokens are disabled until recovery.",
                              "media": media}, 503)
        return reply({"success": True, "last_seen_at": now, "member_state": actor["member_state"], "media": media})

    @app.route("/api/voip/conferences/<conference_id>/leave", methods=["POST"])
    def conference_leave(conference_id):
        data = body(); db, wallet_id = authenticate(data)
        if not wallet_id:
            return reply({"success": False, "error": "Authentication failed"}, 401)
        db.execute("BEGIN IMMEDIATE")
        actor = _actor(db, conference_id, wallet_id, data, core)
        if not actor:
            existing = _member(db, conference_id, wallet_id)
            device_id, tab_id = _validate_session(data, core)
            if (existing and existing["member_state"] == "left" and existing["left_reason"] == "voluntary_leave"
                    and device_id and tab_id and existing["device_id"] == device_id and existing["tab_id"] == tab_id
                    and _has_audit_action(db, conference_id, wallet_id, "member_left")):
                db.rollback(); return reply({"success": True, "member_state": "left", "deduplicated": True})
            db.rollback(); return reply({"success": False, "error": "Active conference membership is required."}, 403)
        if actor["role"] == "owner":
            db.rollback(); return reply({"success": False, "error": "The owner must transfer ownership or end the room before leaving."}, 409)
        now = time.time()
        db.execute("UPDATE voip_conference_members SET member_state='left',left_at=?,left_reason='voluntary_leave',lease_resume_state=NULL,hand_raised=0,is_muted=1,updated_at=? WHERE conference_id=? AND wallet_id=?",
                   (now, now, conference_id, wallet_id))
        _audit(db, conference_id, wallet_id, "member_left")
        room = _room(db, conference_id)
        if room and room["state"] == "live" and room["media_provider"] == "sfu" and room["sfu_room_name"]:
            try:
                from ness_voice_sfu import LiveKitSFU
                sfu = LiveKitSFU()
                _sfu_remove_if_present(sfu, str(room["sfu_room_name"]), _sfu_identity(conference_id, wallet_id))
            except Exception:
                db.rollback()
                return reply({"success": False, "error_code": "SFU_ENFORCEMENT_FAILED",
                              "error": "The SFU did not confirm participant removal; the leave transition was not committed."}, 503)
        epoch_result = {"rotated": False}
        if room and room["state"] == "live" and room["media_provider"] == "sfu":
            try:
                epoch_result = _rotate_sfu_room_for_revocation(db, room, reason="member_leave", now=now)
            except Exception:
                db.rollback()
                return reply({"success": False, "error_code": "SFU_EPOCH_ROTATION_FAILED",
                              "error": "A fresh room epoch could not be provisioned; leave was not committed."}, 503)
        db.commit()
        if epoch_result.get("rotated"):
            process_media_outbox(db, now=now)
        return reply({"success": True, "member_state": "left",
                      "media_room_rotated": bool(epoch_result.get("rotated")),
                      "media_generation": epoch_result.get("generation")})

    @app.route("/api/voip/conferences/<conference_id>/heartbeat/raise-hand", methods=["POST"])
    def conference_raise_hand(conference_id):
        data = body(); db, wallet_id = authenticate(data)
        if not wallet_id:
            return reply({"success": False, "error": "Authentication failed"}, 401)
        if not _rate(deps, f"voip_conference_floor:{conference_id}:{wallet_id}", 30, 60):
            return reply({"success": False, "error": "Floor-control rate limit reached."}, 429)
        raised = bool(data.get("raised", True)); now = time.time()
        db.execute("BEGIN IMMEDIATE")
        actor = _actor(db, conference_id, wallet_id, data, core)
        if not actor:
            db.rollback(); return reply({"success": False, "error": "Active conference membership is required."}, 403)
        if actor["role"] in ("owner", "moderator"):
            db.rollback(); return reply({"success": False, "error": "Moderators do not need to request the floor."}, 409)
        audit_action = "hand_raised" if raised else "hand_lowered"
        if bool(actor["hand_raised"]) == raised and _has_audit_action(db, conference_id, wallet_id, audit_action):
            db.rollback(); return reply({"success": True, "hand_raised": raised, "deduplicated": True})
        db.execute("UPDATE voip_conference_members SET hand_raised=?,updated_at=? WHERE conference_id=? AND wallet_id=?",
                   (1 if raised else 0, now, conference_id, wallet_id))
        _audit(db, conference_id, wallet_id, "hand_raised" if raised else "hand_lowered")
        db.commit()
        return reply({"success": True, "hand_raised": raised})

    @app.route("/api/voip/conferences/<conference_id>/moderate", methods=["POST"])
    def conference_moderate(conference_id):
        data = body(); db, wallet_id = authenticate(data)
        if not wallet_id:
            return reply({"success": False, "error": "Authentication failed"}, 401)
        if not _rate(deps, f"voip_conference_moderation:{conference_id}:{wallet_id}", 120, 60):
            return reply({"success": False, "error": "Moderation request rate limit reached."}, 429)
        action = str(data.get("action") or "").strip().lower()
        target_id = str(data.get("target_wallet_id") or "")
        reason = _clean_label(data.get("reason"), 240, "")
        valid_actions = {"admit","deny","promote_moderator","demote_moderator","grant_speaker","revoke_speaker",
                         "mute","unmute","mute_all","kick","ban","lower_hand","lock","unlock","transfer_owner","end","cancel"}
        if action not in valid_actions:
            return reply({"success": False, "error": "Unsupported moderation action."}, 400)
        ban_duration = None
        if action == "ban":
            ban_duration, duration_error = _parse_ban_duration(data.get("ban_duration_seconds"))
            if duration_error:
                return reply({"success": False, "error": duration_error}, 400)
        db.execute("BEGIN IMMEDIATE")
        actor = _actor(db, conference_id, wallet_id, data, core)
        room = _room(db, conference_id)
        if action in ("end", "cancel") and room and room["state"] in ("ended", "cancelled") and room["owner_wallet_id"] == wallet_id:
            archived_member = _member(db, conference_id, wallet_id)
            if archived_member and archived_member["role"] == "owner" and archived_member["member_state"] == "left":
                db.rollback()
                return reply({"success": True, "state": room["state"], "deduplicated": True})
        if not room or not _moderator(actor):
            db.rollback(); return reply({"success": False, "error": "Only active room moderators can moderate this conference."}, 403)
        actor_role = actor["role"]
        now = time.time()
        # The old owner becomes a moderator after transfer. Allow an exact network retry
        # only when the room state and append-only audit prove that same transfer.
        if (action == "transfer_owner" and actor_role == "moderator"
                and room["owner_wallet_id"] == target_id
                and _has_audit_action(db, conference_id, wallet_id, "ownership_transferred", target_id)):
            db.rollback()
            return reply({"success": True, "owner_wallet_id": target_id, "deduplicated": True})
        if room["state"] in ("ended", "cancelled"):
            db.rollback(); return reply({"success": False, "error": "A closed conference is read-only."}, 409)
        if action in ("lock","unlock"):
            if action == "lock" and room["is_locked"] or action == "unlock" and not room["is_locked"]:
                db.rollback(); return reply({"success": True, "is_locked": bool(room["is_locked"]), "deduplicated": True})
            db.execute("UPDATE voip_conferences SET is_locked=?,updated_at=?,version=version+1 WHERE conference_id=?",
                       (1 if action == "lock" else 0, now, conference_id))
            _audit(db, conference_id, wallet_id, f"conference_{action}")
            db.commit(); return reply({"success": True, "is_locked": action == "lock"})
        if action in ("end", "cancel"):
            if actor_role != "owner":
                db.rollback(); return reply({"success": False, "error": "Only the room owner can end or cancel the conference."}, 403)
            if action == "cancel" and room["state"] != "lobby":
                db.rollback(); return reply({"success": False, "error": "A conference can only be cancelled before it starts."}, 409)
            terminal_state = "cancelled" if action == "cancel" else "ended"
            terminal_reason = "conference_cancelled" if action == "cancel" else "conference_ended"
            if room["media_provider"] == "sfu" and room["sfu_room_name"]:
                try:
                    from ness_voice_sfu import LiveKitSFU
                    LiveKitSFU().delete_room(str(room["sfu_room_name"]))
                except Exception:
                    db.rollback()
                    return reply({"success": False, "error_code": "SFU_ENFORCEMENT_FAILED",
                                  "error": "The SFU did not confirm room closure; the conference remains active."}, 503)
            db.execute("UPDATE voip_conferences SET state=?,is_locked=1,ended_at=?,updated_at=?,version=version+1,media_state='closed' WHERE conference_id=?",
                       (terminal_state, now, now, conference_id))
            db.execute("UPDATE voip_conference_members SET member_state='left',left_at=?,left_reason=?,lease_resume_state=NULL,hand_raised=0,is_muted=1,updated_at=? WHERE conference_id=? AND member_state IN ('active','waiting')",
                       (now, terminal_reason, now, conference_id))
            db.execute("UPDATE voip_conference_invites SET revoked_at=? WHERE conference_id=? AND revoked_at IS NULL", (now, conference_id))
            _audit(db, conference_id, wallet_id, terminal_reason)
            db.commit(); return reply({"success": True, "state": terminal_state})
        if action == "transfer_owner":
            if actor_role != "owner" or not _WALLET_RE.fullmatch(target_id) or target_id == wallet_id:
                db.rollback(); return reply({"success": False, "error": "Only the owner can transfer ownership to another active moderator."}, 403)
            target = _member(db, conference_id, target_id)
            if not target or target["member_state"] != "active" or target["role"] != "moderator":
                db.rollback(); return reply({"success": False, "error": "Ownership can only be transferred to an active moderator."}, 409)
            db.execute("UPDATE voip_conference_members SET role='moderator',updated_at=? WHERE conference_id=? AND wallet_id=?", (now, conference_id, wallet_id))
            db.execute("UPDATE voip_conference_members SET role='owner',updated_at=? WHERE conference_id=? AND wallet_id=?", (now, conference_id, target_id))
            db.execute("UPDATE voip_conferences SET owner_wallet_id=?,updated_at=?,version=version+1 WHERE conference_id=?", (target_id, now, conference_id))
            _audit(db, conference_id, wallet_id, "ownership_transferred", target_id)
            db.commit(); return reply({"success": True, "owner_wallet_id": target_id})

        if action == "mute_all":
            if not target_id:
                already_muted = db.execute(
                    "SELECT 1 FROM voip_conference_members WHERE conference_id=? AND member_state='active' "
                    "AND role IN ('speaker','listener') AND is_muted=0 LIMIT 1", (conference_id,)
                ).fetchone()
                if not already_muted and _has_audit_action(db, conference_id, wallet_id, "mute_all"):
                    db.rollback()
                    return reply({"success": True, "muted_count": 0, "moderators_exempt": True, "deduplicated": True})
                count = db.execute("UPDATE voip_conference_members SET is_muted=1,hand_raised=0,updated_at=? "
                                   "WHERE conference_id=? AND member_state='active' AND role IN ('speaker','listener')",
                                   (now, conference_id)).rowcount
                if room["state"] == "live" and room["media_provider"] == "sfu" and room["sfu_room_name"]:
                    try:
                        from ness_voice_sfu import LiveKitSFU
                        sfu, media_participants = _sfu_list_or_fail(str(room["sfu_room_name"]))
                        live_ids = {str(item.get("identity")) for item in media_participants}
                        affected = db.execute("SELECT wallet_id FROM voip_conference_members WHERE conference_id=? "
                                              "AND member_state='active' AND role IN ('speaker','listener')",
                                              (conference_id,)).fetchall()
                        for item in affected:
                            _sfu_set_permission_if_present(sfu, str(room["sfu_room_name"]),
                                _sfu_identity(conference_id, str(item["wallet_id"])), False, live_ids)
                    except Exception:
                        db.rollback()
                        return reply({"success": False, "error_code": "SFU_ENFORCEMENT_FAILED",
                                      "error": "The SFU did not confirm mute-all; no moderation success was recorded."}, 503)
                epoch_result = _rotate_sfu_room_for_revocation(db, room, reason="mute_all", now=now) if room["state"] == "live" and room["media_provider"] == "sfu" else {"rotated": False}
                _audit(db, conference_id, wallet_id, "mute_all", details={"muted_count": count,
                    "media_room_rotated": bool(epoch_result.get("rotated")),
                    "media_generation": epoch_result.get("generation")})
                db.commit()
                if epoch_result.get("rotated"):
                    process_media_outbox(db, now=now)
                return reply({"success": True, "muted_count": count, "moderators_exempt": True,
                              "media_enforced": bool(room["state"] == "live" and room["media_provider"] == "sfu"),
                              "media_room_rotated": bool(epoch_result.get("rotated")),
                              "media_generation": epoch_result.get("generation")})
        if not _WALLET_RE.fullmatch(target_id) or target_id == wallet_id:
            db.rollback(); return reply({"success": False, "error": "A valid different target participant is required."}, 400)
        target = _member(db, conference_id, target_id)
        if not target:
            db.rollback(); return reply({"success": False, "error": "Target participant not found."}, 404)
        if actor_role == "moderator" and target["role"] in ("owner","moderator"):
            db.rollback(); return reply({"success": False, "error": "A moderator cannot moderate the owner or another moderator."}, 403)
        if target["role"] == "owner":
            db.rollback(); return reply({"success": False, "error": "The room owner cannot be moderated."}, 403)
        if action in ("mute", "unmute", "grant_speaker", "revoke_speaker", "lower_hand") and target["member_state"] != "active":
            db.rollback(); return reply({"success": False, "error": "This moderation action requires an admitted active participant."}, 409)
        if action == "admit":
            if (target["member_state"] == "active"
                    and _has_audit_action(db, conference_id, wallet_id, "admit", target_id)):
                db.rollback(); return reply({"success": True, "action": action, "target_wallet_id": target_id,
                    "member": dict(target), "deduplicated": True})
            if target["member_state"] != "waiting":
                db.rollback(); return reply({"success": False, "error": "Target is not waiting for admission."}, 409)
            db.execute("UPDATE voip_conference_members SET member_state='active',role='listener',is_muted=1,admitted_at=?,last_seen_at=?,hand_raised=0,updated_at=? WHERE conference_id=? AND wallet_id=?",
                       (now, now, now, conference_id, target_id))
        elif action == "deny":
            if (target["member_state"] == "declined" and target["left_reason"] == "denied"
                    and _has_audit_action(db, conference_id, wallet_id, "deny", target_id)):
                db.rollback(); return reply({"success": True, "action": action, "target_wallet_id": target_id,
                    "member": dict(target), "deduplicated": True})
            if target["member_state"] != "waiting":
                db.rollback(); return reply({"success": False, "error": "Only a waiting participant can be denied."}, 409)
            db.execute("UPDATE voip_conference_members SET member_state='declined',left_at=?,left_reason='denied',lease_resume_state=NULL,updated_at=? WHERE conference_id=? AND wallet_id=?", (now, now, conference_id, target_id))
        elif action == "promote_moderator":
            if (actor_role == "owner" and target["member_state"] == "active" and target["role"] == "moderator"
                    and _has_audit_action(db, conference_id, wallet_id, "promote_moderator", target_id)):
                db.rollback()
                if room["state"] == "live" and room["media_provider"] == "sfu" and room["sfu_room_name"]:
                    try:
                        _reconcile_sfu_current(db, conference_id, str(room["sfu_room_name"]))
                    except Exception:
                        db.execute("UPDATE voip_conferences SET media_state='degraded',updated_at=?,version=version+1 WHERE conference_id=?", (time.time(), conference_id)); db.commit()
                        return reply({"success": False, "error_code": "SFU_GRANT_PENDING", "persisted": True}, 503)
                return reply({"success": True, "action": action, "target_wallet_id": target_id,
                    "member": dict(target), "deduplicated": True})
            if actor_role != "owner" or target["member_state"] != "active" or target["role"] not in ("speaker","listener"):
                db.rollback(); return reply({"success": False, "error": "Only the owner can promote an active speaker or listener."}, 403)
            db.execute("UPDATE voip_conference_members SET role='moderator',is_muted=0,hand_raised=0,updated_at=? WHERE conference_id=? AND wallet_id=?", (now, conference_id, target_id))
        elif action == "demote_moderator":
            if (actor_role == "owner" and target["member_state"] == "active" and target["role"] == "listener" and target["is_muted"]
                    and _has_audit_action(db, conference_id, wallet_id, "demote_moderator", target_id)):
                db.rollback(); return reply({"success": True, "action": action, "target_wallet_id": target_id,
                    "member": dict(target), "deduplicated": True})
            if actor_role != "owner" or target["role"] != "moderator":
                db.rollback(); return reply({"success": False, "error": "Only the owner can demote a moderator."}, 403)
            db.execute("UPDATE voip_conference_members SET role='listener',is_muted=1,hand_raised=0,updated_at=? WHERE conference_id=? AND wallet_id=?", (now, conference_id, target_id))
        elif action == "grant_speaker":
            if (target["member_state"] == "active" and target["role"] == "speaker" and not target["is_muted"]
                    and _has_audit_action(db, conference_id, wallet_id, "grant_speaker", target_id)):
                db.rollback()
                if room["state"] == "live" and room["media_provider"] == "sfu" and room["sfu_room_name"]:
                    try:
                        _reconcile_sfu_current(db, conference_id, str(room["sfu_room_name"]))
                    except Exception:
                        db.execute("UPDATE voip_conferences SET media_state='degraded',updated_at=?,version=version+1 WHERE conference_id=?", (time.time(), conference_id)); db.commit()
                        return reply({"success": False, "error_code": "SFU_GRANT_PENDING", "persisted": True}, 503)
                return reply({"success": True, "action": action, "target_wallet_id": target_id,
                    "member": dict(target), "deduplicated": True})
            if target["member_state"] != "active" or target["role"] not in ("listener","speaker"):
                db.rollback(); return reply({"success": False, "error": "Only an admitted participant can receive the floor."}, 409)
            db.execute("UPDATE voip_conference_members SET role='speaker',is_muted=0,hand_raised=0,updated_at=? WHERE conference_id=? AND wallet_id=?", (now, conference_id, target_id))
        elif action == "revoke_speaker":
            if (target["member_state"] == "active" and target["role"] == "listener" and target["is_muted"]
                    and _has_audit_action(db, conference_id, wallet_id, "revoke_speaker", target_id)):
                db.rollback(); return reply({"success": True, "action": action, "target_wallet_id": target_id,
                    "member": dict(target), "deduplicated": True})
            if target["member_state"] != "active" or target["role"] != "speaker":
                db.rollback(); return reply({"success": False, "error": "Target is not an active speaker."}, 409)
            db.execute("UPDATE voip_conference_members SET role='listener',is_muted=1,hand_raised=0,updated_at=? WHERE conference_id=? AND wallet_id=?", (now, conference_id, target_id))
        elif action == "mute":
            if target["member_state"] == "active" and target["is_muted"] and _has_audit_action(db, conference_id, wallet_id, "mute", target_id):
                db.rollback(); return reply({"success": True, "action": action, "target_wallet_id": target_id,
                    "member": dict(target), "deduplicated": True})
            db.execute("UPDATE voip_conference_members SET is_muted=1,updated_at=? WHERE conference_id=? AND wallet_id=? AND member_state='active'", (now, conference_id, target_id))
        elif action == "unmute":
            if (target["member_state"] == "active" and target["role"] in ("speaker","moderator") and not target["is_muted"]
                    and _has_audit_action(db, conference_id, wallet_id, "unmute", target_id)):
                db.rollback()
                if room["state"] == "live" and room["media_provider"] == "sfu" and room["sfu_room_name"]:
                    try:
                        _reconcile_sfu_current(db, conference_id, str(room["sfu_room_name"]))
                    except Exception:
                        db.execute("UPDATE voip_conferences SET media_state='degraded',updated_at=?,version=version+1 WHERE conference_id=?", (time.time(), conference_id)); db.commit()
                        return reply({"success": False, "error_code": "SFU_GRANT_PENDING", "persisted": True}, 503)
                return reply({"success": True, "action": action, "target_wallet_id": target_id,
                    "member": dict(target), "deduplicated": True})
            if target["role"] not in ("speaker","moderator") or target["member_state"] != "active":
                db.rollback(); return reply({"success": False, "error": "Grant the floor before unmuting a listener."}, 409)
            db.execute("UPDATE voip_conference_members SET is_muted=0,updated_at=? WHERE conference_id=? AND wallet_id=?", (now, conference_id, target_id))
        elif action == "lower_hand":
            if not target["hand_raised"] and _has_audit_action(db, conference_id, wallet_id, "lower_hand", target_id):
                db.rollback(); return reply({"success": True, "action": action, "target_wallet_id": target_id,
                    "member": dict(target), "deduplicated": True})
            db.execute("UPDATE voip_conference_members SET hand_raised=0,updated_at=? WHERE conference_id=? AND wallet_id=?", (now, conference_id, target_id))
        elif action in ("kick","ban"):
            if action == "kick" and target["member_state"] == "kicked" and target["left_reason"] == "kick" and _has_audit_action(db, conference_id, wallet_id, "kick", target_id, {"reason": reason} if reason else None):
                db.rollback(); return reply({"success": True, "action": action, "target_wallet_id": target_id,
                    "member": dict(target), "deduplicated": True})
            if action == "ban" and target["member_state"] == "banned":
                prior_ban = db.execute("SELECT banned_by,reason,created_at,expires_at FROM voip_conference_bans WHERE conference_id=? AND wallet_id=?",
                                       (conference_id, target_id)).fetchone()
                expected_expiry = None if ban_duration == 0 else (prior_ban["created_at"] + ban_duration if prior_ban else None)
                same_expiry = bool(prior_ban and ((ban_duration == 0 and prior_ban["expires_at"] is None) or
                    (ban_duration != 0 and prior_ban["expires_at"] is not None and abs(prior_ban["expires_at"] - expected_expiry) <= 1.0)))
                if (prior_ban and prior_ban["banned_by"] == wallet_id and prior_ban["reason"] == reason and same_expiry
                        and _has_audit_action(db, conference_id, wallet_id, "ban", target_id, {"reason": reason} if reason else None)):
                    db.rollback(); return reply({"success": True, "action": action, "target_wallet_id": target_id,
                        "member": dict(target), "deduplicated": True})
            if target["member_state"] not in ("active","waiting"):
                db.rollback(); return reply({"success": False, "error": "Target is not an active or waiting member."}, 409)
            new_state = "banned" if action == "ban" else "kicked"
            db.execute("UPDATE voip_conference_members SET member_state=?,left_at=?,left_reason=?,lease_resume_state=NULL,is_muted=1,hand_raised=0,updated_at=? WHERE conference_id=? AND wallet_id=?",
                       (new_state, now, action, now, conference_id, target_id))
            if action == "ban":
                ban_expires_at = None if ban_duration == 0 else now + ban_duration
                db.execute("INSERT INTO voip_conference_bans(conference_id,wallet_id,banned_by,reason,created_at,expires_at) VALUES(?,?,?,?,?,?) "
                           "ON CONFLICT(conference_id,wallet_id) DO UPDATE SET banned_by=excluded.banned_by,reason=excluded.reason,created_at=excluded.created_at,expires_at=excluded.expires_at",
                           (conference_id, target_id, wallet_id, reason, now, ban_expires_at))
        else:
            db.rollback(); return reply({"success": False, "error": "Unsupported target moderation action."}, 400)
        media_live = bool(room["state"] == "live" and room["media_provider"] == "sfu" and room["sfu_room_name"])
        grant_actions = {"unmute", "grant_speaker", "promote_moderator"}
        if media_live and action not in grant_actions:
            try:
                from ness_voice_sfu import LiveKitSFU
                sfu, media_participants = _sfu_list_or_fail(str(room["sfu_room_name"]))
                live_ids = {str(item.get("identity")) for item in media_participants}
                media_identity = _sfu_identity(conference_id, target_id)
                if action in ("kick", "ban"):
                    _sfu_remove_if_present(sfu, str(room["sfu_room_name"]), media_identity, live_ids)
                elif action in ("mute", "revoke_speaker", "demote_moderator"):
                    _sfu_set_permission_if_present(sfu, str(room["sfu_room_name"]), media_identity, False, live_ids)
            except Exception:
                db.rollback()
                return reply({"success": False, "error_code": "SFU_ENFORCEMENT_FAILED",
                              "error": "The SFU did not confirm the restrictive media change; the moderation transition was rolled back."}, 503)
        epoch_result = {"rotated": False}
        if (media_live and target["member_state"] == "active"
                and action in {"mute", "revoke_speaker", "demote_moderator", "kick", "ban"}):
            try:
                epoch_result = _rotate_sfu_room_for_revocation(db, room, reason=action, now=now)
            except Exception:
                db.rollback()
                return reply({"success": False, "error_code": "SFU_EPOCH_ROTATION_FAILED",
                              "error": "A fresh media room could not be provisioned; the restrictive moderation transition was rolled back."}, 503)
        audit_details = ({"reason": reason} if reason else {})
        if epoch_result.get("rotated"):
            audit_details.update({"media_room_rotated": True,
                                  "media_generation": epoch_result.get("generation")})
        _audit(db, conference_id, wallet_id, action, target_id, audit_details)
        db.commit()
        if epoch_result.get("rotated"):
            process_media_outbox(db, now=now)
        # Grants happen only after the NESS authorization is durable. A failed grant
        # leaves the participant muted and closes media-token issuance until recovery.
        if media_live and action in grant_actions:
            try:
                # Do not replay the action's stale `True` decision. A concurrent
                # revoke may have committed after the action commit but before this
                # network call. Re-read the current authority under the serialized
                # DB→SFU convergence transaction and apply that state instead.
                _reconcile_sfu_current(db, conference_id, str(room["sfu_room_name"]))
            except Exception:
                db.execute("UPDATE voip_conferences SET media_state='degraded',updated_at=?,version=version+1 WHERE conference_id=? AND state='live'",
                           (time.time(), conference_id)); db.commit()
                return reply({"success": False, "error_code": "SFU_GRANT_PENDING",
                              "persisted": True,
                              "error": "NESS authorization is recorded, but the SFU did not confirm the media grant. Tokens remain disabled until media recovery."}, 503)
        return reply({"success": True, "action": action, "target_wallet_id": target_id,
                      "member": dict(_member(db, conference_id, target_id))})

    @app.route("/api/voip/conferences/<conference_id>/invites/list", methods=["POST"])
    def conference_invite_list(conference_id):
        data = body(); db, wallet_id = authenticate(data)
        if not wallet_id:
            return reply({"success": False, "error": "Authentication failed"}, 401)
        actor, room = require_moderator(db, conference_id, wallet_id, data)
        if not actor or not room:
            return reply({"success": False, "error": "Moderator access required."}, 403)
        rows = db.execute(
            "SELECT invite_id,created_by,max_uses,uses_count,created_at,expires_at,revoked_at "
            "FROM voip_conference_invites WHERE conference_id=? ORDER BY created_at DESC LIMIT 100",
            (conference_id,),
        ).fetchall()
        now = time.time()
        invites = []
        for row in rows:
            item = dict(row)
            item["status"] = "revoked" if item["revoked_at"] is not None else ("expired" if item["expires_at"] <= now else ("exhausted" if item["uses_count"] >= item["max_uses"] else "active"))
            invites.append(item)
        return reply({"success": True, "invites": invites})

    @app.route("/api/voip/conferences/<conference_id>/invites/revoke", methods=["POST"])
    def conference_invite_revoke(conference_id):
        data = body(); db, wallet_id = authenticate(data)
        if not wallet_id:
            return reply({"success": False, "error": "Authentication failed"}, 401)
        invite_id = str(data.get("invite_id") or "")
        db.execute("BEGIN IMMEDIATE")
        actor, room = require_moderator(db, conference_id, wallet_id, data)
        if not actor or not room:
            db.rollback(); return reply({"success": False, "error": "Moderator access required."}, 403)
        now = time.time()
        invite = db.execute("SELECT revoked_at FROM voip_conference_invites WHERE conference_id=? AND invite_id=?",
                            (conference_id, invite_id)).fetchone()
        if invite and invite["revoked_at"] is not None and _has_audit_action(
                db, conference_id, wallet_id, "invite_revoked", details={"invite_id": invite_id}):
            db.rollback(); return reply({"success": True, "revoked": True, "deduplicated": True})
        changed = db.execute("UPDATE voip_conference_invites SET revoked_at=? WHERE conference_id=? AND invite_id=? AND revoked_at IS NULL",
                             (now, conference_id, invite_id)).rowcount
        if changed:
            _audit(db, conference_id, wallet_id, "invite_revoked", details={"invite_id": invite_id})
        db.commit()
        return reply({"success": True, "revoked": bool(changed)})

    @app.route("/api/voip/conferences/<conference_id>/bans/list", methods=["POST"])
    def conference_ban_list(conference_id):
        data = body(); db, wallet_id = authenticate(data)
        if not wallet_id:
            return reply({"success": False, "error": "Authentication failed"}, 401)
        actor, room = require_moderator(db, conference_id, wallet_id, data)
        if not actor or not room or actor["role"] != "owner":
            return reply({"success": False, "error": "Only the room owner can inspect and manage the ban registry."}, 403)
        now = time.time()
        rows = db.execute(
            "SELECT b.wallet_id,b.banned_by,b.reason,b.created_at,b.expires_at,m.display_name "
            "FROM voip_conference_bans b LEFT JOIN voip_conference_members m "
            "ON m.conference_id=b.conference_id AND m.wallet_id=b.wallet_id "
            "WHERE b.conference_id=? AND (b.expires_at IS NULL OR b.expires_at>?) "
            "ORDER BY b.created_at DESC LIMIT 200",
            (conference_id, now),
        ).fetchall()
        return reply({"success": True, "bans": [dict(row) for row in rows]})

    @app.route("/api/voip/conferences/<conference_id>/unban", methods=["POST"])
    def conference_unban(conference_id):
        data = body(); db, wallet_id = authenticate(data)
        if not wallet_id:
            return reply({"success": False, "error": "Authentication failed"}, 401)
        target_id = str(data.get("target_wallet_id") or "")
        if not _WALLET_RE.fullmatch(target_id):
            return reply({"success": False, "error": "Invalid participant identity."}, 400)
        db.execute("BEGIN IMMEDIATE")
        actor, room = require_moderator(db, conference_id, wallet_id, data)
        if not actor or not room or actor["role"] != "owner":
            db.rollback(); return reply({"success": False, "error": "Only the owner can revoke a participant ban."}, 403)
        if room["state"] in ("ended", "cancelled"):
            db.rollback(); return reply({"success": False, "error": "A closed conference is read-only."}, 409)
        deleted = db.execute("DELETE FROM voip_conference_bans WHERE conference_id=? AND wallet_id=?", (conference_id, target_id)).rowcount
        if deleted:
            _audit(db, conference_id, wallet_id, "participant_unbanned", target_id)
            db.execute("UPDATE voip_conference_members SET member_state='left',left_reason='ban_revoked',updated_at=? WHERE conference_id=? AND wallet_id=? AND member_state='banned'", (time.time(), conference_id, target_id))
        else:
            prior_member = _member(db, conference_id, target_id)
            if (prior_member and prior_member["left_reason"] == "ban_revoked"
                    and _has_audit_action(db, conference_id, wallet_id, "participant_unbanned", target_id)):
                db.rollback(); return reply({"success": True, "unbanned": True, "deduplicated": True})
        db.commit()
        return reply({"success": True, "unbanned": bool(deleted)})

    @app.route("/api/voip/conferences/<conference_id>/reports/create", methods=["POST"])
    def conference_report_create(conference_id):
        data = body(); db, wallet_id = authenticate(data)
        if not wallet_id:
            return reply({"success": False, "error": "Authentication failed"}, 401)
        target_id = str(data.get("target_wallet_id") or ""); category = str(data.get("category") or "other")
        details = _clean_label(data.get("details"), 1000, "")
        if not _WALLET_RE.fullmatch(target_id) or target_id == wallet_id or category not in ("abuse","harassment","spam","impersonation","other"):
            return reply({"success": False, "error": "Invalid report target or category."}, 400)
        db.execute("BEGIN IMMEDIATE")
        reporter = _actor(db, conference_id, wallet_id, data, core)
        target = _member(db, conference_id, target_id)
        if not reporter or not target or target["member_state"] not in ("active","waiting"):
            db.rollback(); return reply({"success": False, "error": "Both reporter and target must belong to this active conference."}, 403)
        if not _rate(deps, f"voip_conference_report:{wallet_id}", 5, 3600):
            db.rollback(); return reply({"success": False, "error": "Report limit reached."}, 429)
        existing_report = db.execute("SELECT report_id,category,details FROM voip_conference_reports "
                                     "WHERE conference_id=? AND reporter_wallet_id=? AND target_wallet_id=? AND state='open'",
                                     (conference_id, wallet_id, target_id)).fetchone()
        if existing_report:
            if existing_report["category"] == category and existing_report["details"] == details:
                db.rollback(); return reply({"success": True, "report_id": existing_report["report_id"], "state": "open", "deduplicated": True}, 200)
            db.rollback(); return reply({"success": False, "error": "An open report already exists for this target with different details."}, 409)
        report_id = secrets.token_urlsafe(18); now = time.time()
        try:
            db.execute("INSERT INTO voip_conference_reports(report_id,conference_id,reporter_wallet_id,target_wallet_id,category,details,state,created_at,updated_at) "
                       "VALUES(?,?,?,?,?,?,'open',?,?)",
                       (report_id, conference_id, wallet_id, target_id, category, details, now, now))
        except sqlite3.IntegrityError:
            db.rollback(); return reply({"success": False, "error": "An open report already exists for this target in this conference."}, 409)
        _audit(db, conference_id, wallet_id, "participant_reported", target_id, {"report_id": report_id, "category": category})
        db.commit()
        return reply({"success": True, "report_id": report_id, "state": "open"}, 201)

    @app.route("/api/voip/conferences/<conference_id>/reports/list", methods=["POST"])
    def conference_report_list(conference_id):
        data = body(); db, wallet_id = authenticate(data)
        if not wallet_id:
            return reply({"success": False, "error": "Authentication failed"}, 401)
        actor, room = require_moderator(db, conference_id, wallet_id, data)
        if not actor or not room:
            return reply({"success": False, "error": "Moderator access required."}, 403)
        rows = db.execute("SELECT report_id,reporter_wallet_id,target_wallet_id,category,details,state,created_at,updated_at "
                          "FROM voip_conference_reports WHERE conference_id=? ORDER BY created_at DESC LIMIT 100", (conference_id,)).fetchall()
        return reply({"success": True, "reports": [dict(r) for r in rows]})

    @app.route("/api/voip/conferences/<conference_id>/reports/review", methods=["POST"])
    def conference_report_review(conference_id):
        data = body(); db, wallet_id = authenticate(data)
        if not wallet_id:
            return reply({"success": False, "error": "Authentication failed"}, 401)
        report_id = str(data.get("report_id") or ""); state = str(data.get("state") or "")
        if state not in ("reviewed","dismissed","actioned"):
            return reply({"success": False, "error": "Invalid report resolution."}, 400)
        db.execute("BEGIN IMMEDIATE")
        actor, room = require_moderator(db, conference_id, wallet_id, data)
        if not actor or not room:
            db.rollback(); return reply({"success": False, "error": "Moderator access required."}, 403)
        now = time.time()
        report = db.execute("SELECT target_wallet_id,state,reviewed_by FROM voip_conference_reports WHERE report_id=? AND conference_id=?",
                            (report_id, conference_id)).fetchone()
        if report and report["state"] == state and report["reviewed_by"] == wallet_id and _has_audit_action(
                db, conference_id, wallet_id, "report_resolved", details={"report_id": report_id, "resolution": state}):
            db.rollback(); return reply({"success": True, "report_id": report_id, "state": state, "deduplicated": True})
        if not report or report["state"] != "open":
            db.rollback(); return reply({"success": False, "error": "Report is missing or already resolved."}, 409)
        if state == "actioned":
            target = _member(db, conference_id, report["target_wallet_id"])
            if not target or target["member_state"] not in ("kicked", "banned"):
                db.rollback(); return reply({"success": False, "error": "A report can be marked actioned only after a kick or ban has been applied."}, 409)
        changed = db.execute("UPDATE voip_conference_reports SET state=?,reviewed_by=?,reviewed_at=?,updated_at=? "
                             "WHERE report_id=? AND conference_id=? AND state='open'",
                             (state, wallet_id, now, now, report_id, conference_id)).rowcount
        if changed != 1:
            db.rollback(); return reply({"success": False, "error": "Report is missing or already resolved."}, 409)
        _audit(db, conference_id, wallet_id, "report_resolved", details={"report_id": report_id, "resolution": state})
        db.commit()
        return reply({"success": True, "report_id": report_id, "state": state})

    @app.route("/api/voip/conferences/<conference_id>/audit", methods=["POST"])
    def conference_audit(conference_id):
        data = body(); db, wallet_id = authenticate(data)
        if not wallet_id:
            return reply({"success": False, "error": "Authentication failed"}, 401)
        if not _rate(deps, f"voip_conference_audit:{conference_id}:{wallet_id}", 30, 60):
            return reply({"success": False, "error": "Audit read rate limit reached."}, 429)
        actor, room = require_moderator(db, conference_id, wallet_id, data)
        archived_owner = False
        if (not actor or not room):
            room = _room(db, conference_id)
            archived_member = _member(db, conference_id, wallet_id) if room else None
            if (room and room["state"] in ("ended", "cancelled") and room["owner_wallet_id"] == wallet_id
                    and archived_member and archived_member["role"] == "owner" and archived_member["member_state"] == "left"):
                archived_owner = True
            else:
                return reply({"success": False, "error": "Audit access requires an active owner/moderator session or the closed room owner session."}, 403)
        try:
            before_raw = data.get("before")
            before = max(1, int(before_raw)) if before_raw not in (None, "") else None
            limit = max(1, min(200, int(data.get("limit", 100))))
        except (TypeError, ValueError):
            return reply({"success": False, "error": "Invalid audit cursor."}, 400)
        if before is None:
            rows = db.execute(
                "SELECT id,actor_wallet_id,target_wallet_id,action,details_json,created_at FROM voip_conference_audit "
                "WHERE conference_id=? ORDER BY id DESC LIMIT ?", (conference_id, limit + 1)
            ).fetchall()
        else:
            rows = db.execute(
                "SELECT id,actor_wallet_id,target_wallet_id,action,details_json,created_at FROM voip_conference_audit "
                "WHERE conference_id=? AND id<? ORDER BY id DESC LIMIT ?", (conference_id, before, limit + 1)
            ).fetchall()
        has_more = len(rows) > limit
        rows = rows[:limit]
        events = []
        for row in rows:
            item = dict(row)
            try: item["details"] = json.loads(item.pop("details_json"))
            except Exception: item["details"] = {}; item.pop("details_json", None)
            events.append(item)
        return reply({"success": True, "events": events, "has_more": has_more,
                      "next_cursor": events[-1]["id"] if events else before})

    @app.route("/api/voip/conferences/<conference_id>/start", methods=["POST"])
    def conference_start(conference_id):
        data = body(); db, wallet_id = authenticate(data)
        if not wallet_id:
            return reply({"success": False, "error": "Authentication failed"}, 401)
        db.execute("BEGIN IMMEDIATE")
        actor = _actor(db, conference_id, wallet_id, data, core)
        room = _room(db, conference_id)
        if not _moderator(actor) or not room:
            db.rollback(); return reply({"success": False, "error": "Moderator access required."}, 403)
        if room["state"] == "live" and room["media_provider"] == "sfu" and room["media_state"] == "ready":
            db.rollback()
            return reply({"success": True, "state": "live", "media_available": True,
                          "media_provider": "livekit", "deduplicated": True})
        if room["state"] != "lobby" or room["expires_at"] <= time.time():
            db.rollback(); return reply({"success": False, "error": "Only an unexpired lobby can be started."}, 409)
        ready, monthly_price, reason = _group_sfu_policy()
        if not ready:
            db.rollback()
            return reply({"success": False, "error_code": "GROUP_MEDIA_NOT_READY", "reason": reason,
                          "error": "The monthly group-call plan and fully qualified LiveKit/PWA/native media stack must be ready before starting audio."}, 503)
        subscription = _active_group_subscription(db, str(room["owner_wallet_id"]))
        if not subscription:
            db.rollback(); return reply({"success": False, "error_code": "GROUP_SUBSCRIPTION_REQUIRED",
                                          "billing_payer": "initiator_only",
                                          "error": "The conference initiator needs an active monthly NESS Voice Group subscription. Invited participants do not pay."}, 402)
        try:
            from ness_voice_sfu import LiveKitSFU, room_name as make_room_name
            sfu = LiveKitSFU()
            media_generation = 1
            media_room = make_room_name(conference_id, sfu.cfg, generation=media_generation)
            sfu.create_room(media_room, int(room["max_participants"]), int(room["expires_at"] - time.time()))
            changed = db.execute("UPDATE voip_conferences SET state='live',media_provider='sfu',media_state='ready',"
                                 "sfu_room_name=?,media_generation=?,billing_rate=NULL,owner_subscription_id=?,started_at=?,updated_at=?,version=version+1 "
                                 "WHERE conference_id=? AND state='lobby'",
                                 (media_room, media_generation, str(subscription["subscription_id"]), time.time(), time.time(), conference_id)).rowcount
            if changed != 1:
                sfu.delete_room(media_room)
                db.rollback(); return reply({"success": False, "error": "Conference state changed during SFU provisioning."}, 409)
            _audit(db, conference_id, wallet_id, "conference_media_started",
                   details={"provider": "livekit", "billing_model": "monthly_owner_subscription",
                            "subscription_id": str(subscription["subscription_id"]),
                            "subscription_term_days": _group_subscription_days(), "capacity": int(room["max_participants"])})
            db.commit()
            return reply({"success": True, "state": "live", "media_available": True,
                          "media_provider": "livekit", "media_state": "ready",
                          "billing": {"model": "monthly_owner_subscription", "payer": "initiator_only",
                                      "invitees_pay": False, "subscription_expires_at": subscription["expires_at"]}})
        except Exception as exc:
            db.rollback()
            code = getattr(exc, "code", "SFU_UNAVAILABLE")
            return reply({"success": False, "error_code": "SFU_PROVISIONING_FAILED", "reason": code,
                          "error": "The conference media room could not be provisioned. The lobby remains unchanged."}, 503)

    @app.route("/api/voip/conferences/<conference_id>/media/authorize", methods=["POST"])
    def conference_media_authorize(conference_id):
        """Grant media only after LiveKit confirms this active NESS identity joined.

        Bootstrap tokens have no publish or subscribe rights. The client calls this
        endpoint after Room.connect(); NESS then reconciles the connected identity
        against current membership, role, mute, lease and owner subscription state.
        """
        data = body(); db, wallet_id = authenticate(data)
        if not wallet_id:
            return reply({"success": False, "error": "Authentication failed"}, 401)
        if not _rate(deps, f"voip_conference_media_authorize:{conference_id}:{wallet_id}", 20, 60):
            return reply({"success": False, "error": "Media authorization rate limit reached."}, 429)
        actor = _actor(db, conference_id, wallet_id, data, core)
        room = _room(db, conference_id)
        now = time.time()
        if not actor or not room or actor["member_state"] != "active":
            return reply({"success": False, "error": "An active signed conference membership is required."}, 403)
        if now - float(actor["last_seen_at"]) > _MEMBER_LEASE_SEC:
            return reply({"success": False, "error_code": "CONFERENCE_LEASE_EXPIRED"}, 409)
        if (room["state"] != "live" or room["media_provider"] != "sfu"
                or room["media_state"] not in ("ready", "degraded") or not room["sfu_room_name"]):
            return reply({"success": False, "error_code": "SFU_NOT_READY"}, 503)
        ready, _, reason = _group_sfu_policy()
        if not ready:
            return reply({"success": False, "error_code": "GROUP_MEDIA_NOT_READY", "reason": reason}, 503)
        if db.execute(
            "SELECT 1 FROM voip_conference_bans WHERE conference_id=? AND wallet_id=? "
            "AND (expires_at IS NULL OR expires_at>?)", (conference_id, wallet_id, now)
        ).fetchone():
            return reply({"success": False, "error": "Banned participants cannot receive media authorization."}, 403)
        if not _active_group_subscription(db, str(room["owner_wallet_id"]), now):
            db.execute("BEGIN IMMEDIATE")
            latest_room = _room(db, conference_id)
            if latest_room:
                _close_room_for_subscription_expiry(db, latest_room, now)
            db.commit()
            process_media_outbox(db, now=now)
            return reply({"success": False, "error_code": "GROUP_SUBSCRIPTION_EXPIRED"}, 402)
        try:
            from ness_voice_sfu import LiveKitSFU
            sfu = LiveKitSFU()
            room_name = str(room["sfu_room_name"])
            identity = _sfu_identity(conference_id, wallet_id, sfu.cfg)
            participants = sfu.list_participants(room_name)
            connected_ids = {str(item.get("identity")) for item in participants}
            if identity not in connected_ids:
                return reply({"success": False, "error_code": "SFU_PARTICIPANT_NOT_CONNECTED",
                              "error": "Connect to the assigned LiveKit room before requesting media authorization."}, 409)
            convergence = _reconcile_sfu_snapshot(db, conference_id, room_name, sfu, participants)
            if convergence["subscription_expired"]:
                process_media_outbox(db)
                return reply({"success": False, "error_code": "GROUP_SUBSCRIPTION_EXPIRED",
                              "billing_payer": "initiator_only"}, 402)
            # Read back the provider state. A successful UpdateParticipant response
            # alone is not accepted as proof that every requested grant is active.
            verified = sfu.list_participants(room_name)
            current = next((item for item in verified if item.get("identity") == identity), None)
            if not current:
                return reply({"success": False, "error_code": "SFU_PARTICIPANT_REMOVED"}, 409)
            permission = current.get("permission")
            if not isinstance(permission, dict):
                permission = current.get("permissions")
            if not isinstance(permission, dict):
                raise RuntimeError("SFU participant permissions were not returned for verification")
            # Re-read the NESS member only after SFU application, to avoid reporting
            # success for an identity whose membership changed during the round-trip.
            # Final authorization is serialized with kick/ban/mute/role transitions.
            # The permission comparison and ready-state commit are one NESS write epoch.
            db.execute("BEGIN IMMEDIATE")
            fresh_actor = _actor(db, conference_id, wallet_id, data, core)
            fresh_room = _room(db, conference_id)
            if (not fresh_actor or not fresh_room or fresh_room["state"] != "live"
                    or fresh_room["media_provider"] != "sfu"
                    or fresh_room["media_state"] not in ("ready", "degraded")
                    or time.time() - float(fresh_actor["last_seen_at"]) > _MEMBER_LEASE_SEC
                    or not _active_group_subscription(db, str(fresh_room["owner_wallet_id"]))):
                db.rollback()
                return reply({"success": False, "error_code": "NESS_MEDIA_AUTHORIZATION_CHANGED"}, 409)
            expected_publish = bool(fresh_actor["role"] in ("owner", "moderator", "speaker")
                                    and not fresh_actor["is_muted"])
            expected_subscribe = True
            actual_sources = permission.get("canPublishSources")
            if not isinstance(actual_sources, list):
                actual_sources = []
            normalized_sources = sorted(str(source).upper() for source in actual_sources)
            expected_sources = ["MICROPHONE"] if expected_publish else []
            if (permission.get("canPublish") is None
                    or bool(permission.get("canPublish")) != expected_publish
                    or permission.get("canSubscribe") is None
                    or bool(permission.get("canSubscribe")) != expected_subscribe
                    or permission.get("canPublishData") is None
                    or bool(permission.get("canPublishData"))
                    or normalized_sources != expected_sources):
                db.rollback()
                raise RuntimeError("LiveKit permission read-back differs from current NESS authorization")
            pending = int(db.execute(
                "SELECT COUNT(*) FROM voip_conference_media_outbox WHERE conference_id=? AND state='pending'",
                (conference_id,)).fetchone()[0])
            if pending:
                db.rollback()
                return reply({"success": False, "error_code": "SFU_REVOCATIONS_PENDING"}, 503)
            db.execute("UPDATE voip_conferences SET media_state='ready',updated_at=? "
                       "WHERE conference_id=? AND state='live' AND media_provider='sfu'",
                       (time.time(), conference_id))
            db.commit()
            return reply({"success": True, "authorized": True,
                          "permissions": {"can_publish": expected_publish,
                                          "can_subscribe": expected_subscribe,
                                          "can_publish_data": False,
                                          "can_publish_sources": ["microphone"] if expected_publish else []},
                          "removed_unknown_participants": convergence["removed_unknown"],
                          "permission_repairs": convergence["permission_updates"]})
        except Exception as exc:
            if db.in_transaction:
                db.rollback()
            try:
                db.execute("UPDATE voip_conferences SET media_state='degraded',updated_at=?,version=version+1 "
                           "WHERE conference_id=? AND state='live'", (time.time(), conference_id))
                db.commit()
            except sqlite3.Error:
                db.rollback()
            return reply({"success": False, "error_code": "SFU_AUTHORIZATION_UNVERIFIED",
                          "reason": getattr(exc, "code", "SFU_UNAVAILABLE"),
                          "error": "The SFU did not confirm the current NESS media permissions. Audio remains unavailable."}, 503)

    @app.route("/api/voip/conferences/<conference_id>/media/token", methods=["POST"])
    def conference_media_token(conference_id):
        data = body(); db, wallet_id = authenticate(data)
        if not wallet_id:
            return reply({"success": False, "error": "Authentication failed"}, 401)
        if not _rate(deps, f"voip_conference_media_token:{conference_id}:{wallet_id}", 30, 60):
            return reply({"success": False, "error": "Media-token rate limit reached."}, 429)
        actor = _actor(db, conference_id, wallet_id, data, core)
        room = _room(db, conference_id)
        if not actor or not room or actor["member_state"] != "active":
            return reply({"success": False, "error": "An active signed conference membership is required."}, 403)
        if time.time() - float(actor["last_seen_at"]) > _MEMBER_LEASE_SEC:
            return reply({"success": False, "error_code": "CONFERENCE_LEASE_EXPIRED",
                          "error": "Send an authenticated conference heartbeat or resume the room session before requesting media credentials."}, 409)
        if room["state"] != "live" or room["media_provider"] != "sfu" or room["media_state"] != "ready" or not room["sfu_room_name"]:
            return reply({"success": False, "error_code": "SFU_NOT_READY", "error": "Conference media is not available."}, 503)
        ready, _, reason = _group_sfu_policy()
        if not ready:
            return reply({"success": False, "error_code": "GROUP_MEDIA_NOT_READY", "reason": reason}, 503)
        if db.execute("SELECT 1 FROM voip_conference_bans WHERE conference_id=? AND wallet_id=? AND (expires_at IS NULL OR expires_at>?)",
                      (conference_id, wallet_id, time.time())).fetchone():
            return reply({"success": False, "error": "Banned participants cannot obtain media credentials."}, 403)
        owner_subscription = _active_group_subscription(db, str(room["owner_wallet_id"]))
        if not owner_subscription:
            db.execute("BEGIN IMMEDIATE")
            latest_room = _room(db, conference_id)
            if latest_room:
                _close_room_for_subscription_expiry(db, latest_room, time.time())
            db.commit()
            process_media_outbox(db)
            return reply({"success": False, "error_code": "GROUP_SUBSCRIPTION_EXPIRED",
                          "billing_payer": "initiator_only",
                          "error": "The initiator's monthly group-call subscription has expired. Participants are not charged."}, 402)
        try:
            from ness_voice_sfu import LiveKitSFU
            sfu = LiveKitSFU()
            identity = _sfu_identity(conference_id, wallet_id, sfu.cfg)
            token, expires = sfu.participant_token(room=str(room["sfu_room_name"]), identity=identity,
                display_name=_clean_label(actor["display_name"], 32, "Participant"),
                role=str(actor["role"]))
            return reply({"success": True, "provider": "livekit", "url": sfu.cfg.ws_url,
                          "room": str(room["sfu_room_name"]), "identity": identity,
                          "media_generation": int(room["media_generation"] or 1),
                          "token": token, "expires_at": expires, "token_ttl_seconds": sfu.cfg.token_ttl,
                          # Bootstrap JWTs intentionally have no media rights. The
                          # heartbeat reconciliation grants rights only after the
                          # participant is visible in LiveKit and still authorized.
                          "permissions": {"can_publish": False, "can_subscribe": False,
                                          "can_publish_data": False},
                          "server_authorization_pending": True,
                          "billing": {"model": "monthly_owner_subscription", "payer": "initiator_only",
                                      "participant_charged": False}})
        except Exception as exc:
            return reply({"success": False, "error_code": "SFU_TOKEN_ISSUE_FAILED",
                          "reason": getattr(exc, "code", "SFU_UNAVAILABLE"),
                          "error": "A short-lived media token could not be issued."}, 503)


def cleanup(db: sqlite3.Connection, now: float | None = None) -> dict:
    """Expire membership and persist corresponding SFU removals before returning.

    Media revocations are written to a durable outbox in the same SQLite
    transaction as the membership transition, then retried against LiveKit.
    """
    current = time.time() if now is None else float(now)
    db.execute("UPDATE voip_conference_invites SET revoked_at=? WHERE revoked_at IS NULL AND expires_at<=?", (current, current))
    stale_rows = db.execute(
        "SELECT m.conference_id,m.wallet_id,m.role,m.member_state,c.state AS room_state,"
        "c.media_provider,c.sfu_room_name FROM voip_conference_members m "
        "JOIN voip_conferences c ON c.conference_id=m.conference_id "
        "WHERE m.member_state IN ('waiting','active') AND m.last_seen_at<?",
        (current - _MEMBER_LEASE_SEC,),
    ).fetchall()
    stale = 0
    stale_live_conferences: set[str] = set()
    for member in stale_rows:
        changed = db.execute("UPDATE voip_conference_members SET member_state='left',left_at=?,left_reason='lease_expired',lease_resume_state=member_state,is_muted=1,hand_raised=0,updated_at=? "
                             "WHERE conference_id=? AND wallet_id=? AND member_state IN ('waiting','active') AND last_seen_at<?",
                             (current, current, member["conference_id"], member["wallet_id"], current - _MEMBER_LEASE_SEC)).rowcount
        if changed:
            stale += 1
            _audit(db, member["conference_id"], None, "member_lease_expired", member["wallet_id"],
                   {"prior_state": member["member_state"], "role": member["role"]})
            if (member["member_state"] == "active" and member["room_state"] == "live"
                    and member["media_provider"] == "sfu" and member["sfu_room_name"]):
                stale_live_conferences.add(str(member["conference_id"]))
                _queue_media_outbox(db, str(member["conference_id"]), str(member["sfu_room_name"]),
                    "remove_participant", wallet_id=str(member["wallet_id"]),
                    idempotency_key=f"lease-remove:{member['conference_id']}:{member['wallet_id']}:{int(current * 1000)}",
                    now=current)

    expired_bans = db.execute("SELECT conference_id,wallet_id FROM voip_conference_bans WHERE expires_at IS NOT NULL AND expires_at<=?", (current,)).fetchall()
    removed_bans = 0
    for ban in expired_bans:
        changed = db.execute("DELETE FROM voip_conference_bans WHERE conference_id=? AND wallet_id=? AND expires_at IS NOT NULL AND expires_at<=?",
                             (ban["conference_id"], ban["wallet_id"], current)).rowcount
        if changed:
            removed_bans += 1
            _audit(db, ban["conference_id"], None, "participant_ban_expired", ban["wallet_id"])
            db.execute("UPDATE voip_conference_members SET member_state='left',left_at=?,left_reason='ban_expired',lease_resume_state=NULL,is_muted=1,hand_raised=0,updated_at=? "
                       "WHERE conference_id=? AND wallet_id=? AND member_state='banned'",
                       (current, current, ban["conference_id"], ban["wallet_id"]))

    # A live group room is an entitlement of its initiator. Expiry closes the
    # whole room; guests are not converted into payers and are never charged.
    subscription_rooms = db.execute(
        "SELECT * FROM voip_conferences WHERE state='live' AND media_provider='sfu' "
        "AND sfu_room_name IS NOT NULL"
    ).fetchall()
    subscription_closed = 0
    for room in subscription_rooms:
        if _close_room_for_subscription_expiry(db, room, current):
            subscription_closed += 1

    # A stale active member may possess a still-valid self-hosted JWT. Merely
    # removing the participant is not enough: rotate the room epoch so the old
    # credential is fenced. If provisioning the replacement room fails, queue a
    # delete of the old room and leave the conference media-degraded (never ready).
    lease_epoch_rotations = 0
    lease_epoch_rotation_failures = 0
    for conference_id in sorted(stale_live_conferences):
        room = _room(db, conference_id)
        if (not room or room["state"] != "live" or room["media_provider"] != "sfu"
                or not room["sfu_room_name"] or float(room["expires_at"]) <= current):
            continue
        try:
            rotated = _rotate_sfu_room_for_revocation(db, room, reason="member_lease_expired", now=current)
            if rotated.get("rotated"):
                lease_epoch_rotations += 1
        except Exception:
            lease_epoch_rotation_failures += 1
            old_room_name = str(room["sfu_room_name"])
            db.execute("UPDATE voip_conferences SET media_state='degraded',media_reconciled_at=NULL,"
                       "updated_at=?,version=version+1 WHERE conference_id=? AND state='live'",
                       (current, conference_id))
            _queue_media_outbox(db, conference_id, old_room_name, "delete_room",
                idempotency_key=f"lease-epoch-fail-closed:{conference_id}:{int(current * 1000)}", now=current)
            _audit(db, conference_id, None, "member_lease_epoch_rotation_failed",
                   details={"media_fail_closed": True})

    expired_rooms = db.execute("SELECT conference_id,state,media_provider,sfu_room_name FROM voip_conferences "
                               "WHERE state IN ('lobby','live') AND expires_at<=?", (current,)).fetchall()
    closed_rooms = 0
    for item in expired_rooms:
        conference_id = str(item["conference_id"])
        changed = db.execute("UPDATE voip_conferences SET state='ended',is_locked=1,ended_at=?,updated_at=?,version=version+1,"
                             "media_state=CASE WHEN media_provider='sfu' THEN 'closing' ELSE 'closed' END "
                             "WHERE conference_id=? AND state IN ('lobby','live') AND expires_at<=?",
                             (current, current, conference_id, current)).rowcount
        if not changed:
            continue
        closed_rooms += 1
        db.execute("UPDATE voip_conference_members SET member_state='left',left_at=?,left_reason='conference_expired',lease_resume_state=NULL,hand_raised=0,is_muted=1,updated_at=? "
                   "WHERE conference_id=? AND member_state IN ('active','waiting')",
                   (current, current, conference_id))
        db.execute("UPDATE voip_conference_invites SET revoked_at=? WHERE conference_id=? AND revoked_at IS NULL", (current, conference_id))
        if item["media_provider"] == "sfu" and item["sfu_room_name"]:
            _queue_media_outbox(db, conference_id, str(item["sfu_room_name"]), "delete_room",
                idempotency_key=f"expire-room:{conference_id}:{item['sfu_room_name']}", now=current)
        else:
            db.execute("UPDATE voip_conferences SET media_state='closed' WHERE conference_id=?", (conference_id,))
        _audit(db, conference_id, None, "conference_expired", details={"previous_state": item["state"]})
    db.commit()
    media_result = process_media_outbox(db, now=current)
    pending = int(db.execute("SELECT COUNT(*) FROM voip_conference_media_outbox WHERE state='pending'").fetchone()[0])
    return {"stale_members_released": stale, "expired_bans_removed": removed_bans,
            "expired_rooms_closed": closed_rooms, "subscription_expired_rooms_closed": subscription_closed,
            "lease_epoch_rotations": lease_epoch_rotations,
            "lease_epoch_rotation_failures": lease_epoch_rotation_failures,
            "media_operations_processed": media_result["processed"],
            "media_operations_failed": media_result["failed"], "media_operations_pending": pending}

