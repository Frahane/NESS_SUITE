from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_voip_coturn_config.py"
SPEC = importlib.util.spec_from_file_location("check_voip_coturn_config", SCRIPT)
assert SPEC and SPEC.loader
AUDITOR = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(AUDITOR)


def valid_env():
    return {
        "NESS_VOIP_TURN_URLS": "turn:turn.example.net:3478?transport=udp",
        "NESS_VOIP_TURN_SECRET": "Q" * 48,
        "NESS_VOIP_TURN_RELAY_IPS": "1.1.1.1",
        "NESS_VOIP_TURN_CREDENTIAL_TTL_SEC": "3600",
        "NESS_VOIP_TURN_CREDENTIAL_RENEW_BEFORE_SEC": "180",
        "NESS_VOIP_IP_MASKING_ENABLED": "1",
        "NESS_VOIP_IP_MASKING_CREDIT_SECONDS_PER_MINUTE": "0",
        "NESS_VOIP_IP_MASKING_SUBSCRIPTION_PRICE_USDT": "1.50",
        "NESS_VOIP_IP_MASKING_SUBSCRIPTION_DAYS": "30",
        "NESS_VOIP_IP_MASKING_SUBSCRIPTION_SALES_ENABLED": "1",
        "NESS_VOIP_IP_MASKING_SUBSCRIPTION_PAYMENT_BINDING_CONFIRMED": "1",
        "NESS_VOIP_TURN_RELAY_GUARDRAILS_CONFIRMED": "1",
    }


def valid_conf():
    return {
        "listening-port": ["3478"],
        "realm": ["ness.voice"],
        "no-sslv3": [""],
        "no-tlsv1": [""],
        "no-tlsv1_1": [""],
        "relay-ip": ["1.1.1.1"],
        "use-auth-secret": [""],
        "static-auth-secret": ["Q" * 48],
        "fingerprint": [""],
        "no-loopback-peers": [""],
        "no-multicast-peers": [""],
        "denied-peer-ip": [
            "0.0.0.0-0.255.255.255",
            "10.0.0.0-10.255.255.255",
            "100.64.0.0-100.127.255.255",
            "169.254.0.0-169.254.255.255",
            "172.16.0.0-172.31.255.255",
            "192.0.0.0-192.0.0.255",
            "192.0.2.0-192.0.2.255",
            "192.88.99.0-192.88.99.255",
            "192.168.0.0-192.168.255.255",
            "198.18.0.0-198.19.255.255",
            "198.51.100.0-198.51.100.255",
            "203.0.113.0-203.0.113.255",
            "224.0.0.0-239.255.255.255",
            "240.0.0.0-255.255.255.255",
            "::ffff:0:0-::ffff:ffff:ffff",
            "64:ff9b::-64:ff9b::ffff:ffff",
            "64:ff9b:1::-64:ff9b:1:ffff:ffff:ffff:ffff:ffff",
            "2001::-2001:1ff:ffff:ffff:ffff:ffff:ffff:ffff",
            "2001:db8::-2001:db8:ffff:ffff:ffff:ffff:ffff:ffff",
            "2002::-2002:ffff:ffff:ffff:ffff:ffff:ffff:ffff",
            "3fff::-3fff:0fff:ffff:ffff:ffff:ffff:ffff:ffff",
            "fc00::-fdff:ffff:ffff:ffff:ffff:ffff:ffff:ffff",
            "fe80::-febf:ffff:ffff:ffff:ffff:ffff:ffff:ffff",
        ],
        "no-cli": [""],
        "min-port": ["49152"],
        "max-port": ["65535"],
        "user-quota": ["2"],
        "total-quota": ["250"],
        "max-bps": ["32000"],
        "bps-capacity": ["8000000"],
    }


def test_coturn_static_config_audit_passes_consistent_udp_deployment(tmp_path):
    errors, warnings = AUDITOR.audit(valid_env(), valid_conf(), base_dir=tmp_path)
    assert errors == []
    assert any("Static audit only" in warning for warning in warnings)


def test_coturn_static_config_audit_rejects_secret_mismatch_and_unpinned_relay_ip(tmp_path):
    env = valid_env()
    env["NESS_VOIP_TURN_RELAY_IPS"] = "8.8.8.8"
    conf = valid_conf()
    conf["static-auth-secret"] = ["different-secret-value-that-is-long-enough"]
    errors, _ = AUDITOR.audit(env, conf, base_dir=tmp_path)
    assert any("static-auth-secret" in error for error in errors)
    assert any("absent from NESS_VOIP_TURN_RELAY_IPS" in error for error in errors)


def test_coturn_static_config_audit_rejects_unsafe_quota_and_bandwidth_settings(tmp_path):
    conf = valid_conf()
    conf["user-quota"] = ["0"]
    conf["total-quota"] = ["0"]
    conf["max-bps"] = ["0"]
    conf["bps-capacity"] = ["0"]
    conf["no-cli"] = ["0"]
    conf["use-auth-secret"] = ["0"]
    errors, _ = AUDITOR.audit(valid_env(), conf, base_dir=tmp_path)
    assert any("user-quota" in error for error in errors)
    assert any("total-quota" in error for error in errors)
    assert any("max-bps" in error for error in errors)
    assert any("bps-capacity" in error for error in errors)
    assert any("remote CLI" in error for error in errors)
    assert any("use-auth-secret" in error for error in errors)


def test_coturn_static_config_audit_respects_last_duplicate_flag_declaration(tmp_path):
    conf = valid_conf()
    conf["use-auth-secret"] = ["", "0"]
    errors, _ = AUDITOR.audit(valid_env(), conf, base_dir=tmp_path)
    assert any("use-auth-secret" in error for error in errors)


def test_coturn_static_config_audit_requires_private_network_denials(tmp_path):
    conf = valid_conf()
    conf["denied-peer-ip"] = ["10.0.0.0-10.255.255.255"]
    errors, _ = AUDITOR.audit(valid_env(), conf, base_dir=tmp_path)
    assert sum("private/internal network pivots" in error for error in errors) == 22


def test_coturn_static_config_audit_rejects_allowed_peer_overrides_and_missing_realm(tmp_path):
    conf = valid_conf()
    conf["allowed-peer-ip"] = ["0.0.0.0-255.255.255.255"]
    conf["realm"] = [""]
    errors, _ = AUDITOR.audit(valid_env(), conf, base_dir=tmp_path)
    assert any("allowed-peer-ip exceptions are forbidden" in error for error in errors)
    assert any("realm must be explicitly configured" in error for error in errors)


def test_coturn_static_config_audit_requires_legacy_tls_protocols_disabled(tmp_path):
    conf = valid_conf()
    conf.pop("no-tlsv1_1")
    errors, _ = AUDITOR.audit(valid_env(), conf, base_dir=tmp_path)
    assert any("TLS 1.1" in error for error in errors)


def test_coturn_static_config_audit_requires_tls_listener_for_turns(tmp_path):
    env = valid_env()
    env["NESS_VOIP_TURN_URLS"] = "turns:turn.example.net:5349?transport=tcp"
    conf = valid_conf()
    errors, _ = AUDITOR.audit(env, conf, base_dir=tmp_path)
    assert any("tls-listening-port" in error for error in errors)
    assert any("cert and pkey" in error for error in errors)


def test_coturn_audit_rejects_legacy_per_minute_masking_billing(tmp_path):
    env = valid_env()
    env["NESS_VOIP_IP_MASKING_CREDIT_SECONDS_PER_MINUTE"] = "90"
    errors, _ = AUDITOR.audit(env, valid_conf(), base_dir=tmp_path)
    assert any("must not consume per-minute Voice wallet credits" in error for error in errors)


def test_coturn_audit_requires_monthly_subscription_payment_gates(tmp_path):
    env = valid_env()
    env["NESS_VOIP_IP_MASKING_SUBSCRIPTION_PAYMENT_BINDING_CONFIRMED"] = "0"
    errors, _ = AUDITOR.audit(env, valid_conf(), base_dir=tmp_path)
    assert any("subscription-sales and payment-binding gates" in error for error in errors)
