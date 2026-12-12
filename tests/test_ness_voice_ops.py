from __future__ import annotations

import os
import sqlite3

import voip
from scripts import ness_voice_ops


def test_init_schema_creates_private_database_and_ops_doctor_status(tmp_path, capsys):
    db_path = tmp_path / "private" / "tempmail.db"
    voip.init_voip_schema(str(db_path))
    assert db_path.exists()
    assert (db_path.stat().st_mode & 0o777) == 0o600

    assert ness_voice_ops.cmd_doctor(str(db_path)) == 0
    doctor_output = capsys.readouterr().out
    assert "NESS VOICE DOCTOR | READ ONLY" in doctor_output
    assert "PASS | journal_mode | wal" in doctor_output
    assert 'GROUP SUBSCRIPTIONS | {"active": 0, "expired": 0, "revoked": 0}' in doctor_output

    assert ness_voice_ops.cmd_status(str(db_path)) == 0
    status_output = capsys.readouterr().out
    assert "NESS VOICE STATUS | READ ONLY" in status_output
    assert '"rooms": {}' in status_output
    assert '"group_subscriptions": {' in status_output


def test_ops_doctor_rejects_database_missing_conference_schema(tmp_path, capsys):
    db_path = tmp_path / "incomplete.db"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE unrelated(id INTEGER PRIMARY KEY)")
    conn.commit()
    conn.close()
    os.chmod(db_path, 0o600)
    assert ness_voice_ops.cmd_doctor(str(db_path)) == 2
    assert "Missing required tables" in capsys.readouterr().err


def test_ops_migrate_is_idempotent_and_cleanup_is_safe_on_empty_db(tmp_path, capsys):
    db_path = tmp_path / "ops.db"
    assert ness_voice_ops.cmd_migrate(str(db_path)) == 0
    capsys.readouterr()
    assert ness_voice_ops.cmd_migrate(str(db_path)) == 0
    migrate_output = capsys.readouterr().out
    assert "MIGRATION | PASS" in migrate_output
    assert ness_voice_ops.cmd_cleanup(str(db_path)) == 0
    cleanup_output = capsys.readouterr().out
    assert "CONFERENCE CLEANUP | PASS" in cleanup_output


def test_sfu_doctor_keeps_android_native_host_out_of_universal_pwa_release_gate(monkeypatch):
    import ness_voice_sfu

    for name in (
        "NESS_VOIP_GROUP_CALLS_ENABLED",
        "NESS_VOIP_SFU_GUARDRAILS_CONFIRMED",
        "NESS_VOIP_SFU_CLIENT_SDK_READY",
        "NESS_VOIP_SFU_TOKEN_REVOCATION_READY",
    ):
        monkeypatch.setenv(name, "1")
    monkeypatch.setenv("NESS_VOIP_SFU_ANDROID_HOST_ATTESTED", "0")
    monkeypatch.setattr(ness_voice_sfu, "client_sdk_artifact_ready", lambda: True)
    monkeypatch.setattr(ness_voice_sfu, "server_image_attested", lambda: True)
    monkeypatch.setattr(ness_voice_sfu, "release_ready", lambda: True)

    result = ness_voice_ops._sfu_readiness()
    assert result["release_ready"] is True
    assert "android_media_host_attested" not in result["gates"]
    assert result["optional_platforms"] == {"optional_android_native_host_attested": False}


def test_ops_export_audit_is_private_hashed_and_never_overwrites(tmp_path, capsys):
    from scripts.ness_voice_ops import cmd_export_audit
    db_path = tmp_path / "export.db"
    voip.init_voip_schema(str(db_path))
    conn = sqlite3.connect(db_path)
    conn.execute("INSERT INTO voip_identities(wallet_id,public_jwk,fingerprint,created_at,last_seen,status) VALUES(?,?,?,?,?,?)",
                 ("nv_" + "a" * 27, "{}", "fingerprint", "2026-12-08T00:00:00+00:00", "2026-12-08T00:00:00+00:00", "active"))
    conn.commit()
    conference_id = "C" * 24
    now = 1_796_700_000.0
    conn.execute("INSERT INTO voip_conferences(conference_id,owner_wallet_id,title,state,is_locked,max_participants,media_provider,created_at,updated_at,expires_at) VALUES(?,?,?,'ended',1,4,'none',?,?,?)",
                 (conference_id, "nv_" + "a" * 27, "Archived", now, now, now + 100))
    conn.execute("INSERT INTO voip_conference_audit(conference_id,actor_wallet_id,action,details_json,created_at) VALUES(?,?,?,?,?)",
                 (conference_id, "nv_" + "a" * 27, "conference_ended", '{"reason":"owner"}', now))
    conn.commit()
    conn.close()
    output = tmp_path / "private-export" / "audit.json"
    assert cmd_export_audit(str(db_path), conference_id, str(output)) == 0
    captured = capsys.readouterr().out
    assert "AUDIT EXPORT | PASS" in captured and "SHA256 |" in captured
    assert (output.stat().st_mode & 0o777) == 0o600
    assert '"event_count": 1' in output.read_text()
    assert cmd_export_audit(str(db_path), conference_id, str(output)) == 2
    assert "already exists" in capsys.readouterr().err
