import base64
import os
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from scripts.production_preflight import evaluate


def _base(tmp_path):
    data = tmp_path / "data"
    data.mkdir(mode=0o700)
    os.chmod(data, 0o700)
    burn = tmp_path / "burn_data"
    storage = tmp_path / "storage_data"
    burn.mkdir(mode=0o700)
    storage.mkdir(mode=0o700)
    backups = tmp_path.parent / f"{tmp_path.name}-off-volume-backups"
    backups.mkdir(mode=0o700, exist_ok=True)
    rclone_config = tmp_path / "rclone.conf"
    rclone_config.write_text("[ness-offsite]\ntype = s3\n", encoding="utf-8")
    os.chmod(rclone_config, 0o600)
    os.chmod(burn, 0o700)
    os.chmod(storage, 0o700)
    os.chmod(backups, 0o700)
    apns_key = ec.generate_private_key(ec.SECP256R1())
    vapid_key = ec.generate_private_key(ec.SECP256R1())
    vapid_path = tmp_path / "vapid-private.pem"
    vapid_path.write_bytes(vapid_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ))
    os.chmod(vapid_path, 0o600)
    public_numbers = vapid_key.public_key().public_numbers()
    vapid_public = b"\x04" + public_numbers.x.to_bytes(32, "big") + public_numbers.y.to_bytes(32, "big")
    apns_path = tmp_path / "AuthKey_TEST.p8"
    apns_path.write_bytes(apns_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ))
    os.chmod(apns_path, 0o600)
    google_path = tmp_path / "google-credentials.json"
    google_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    google_private = google_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode("ascii")
    google_path.write_text(__import__("json").dumps({
        "type": "service_account", "project_id": "ness-production",
        "private_key_id": "test-only-key-id", "private_key": google_private,
        "client_email": "ness-runtime@ness-production.iam.gserviceaccount.com",
        "token_uri": "https://oauth2.googleapis.com/token",
    }))
    os.chmod(google_path, 0o600)
    return {
        "NESS_ENV": "production",
        "FLASK_DEBUG": "0",
        "HTTP_HOST": "127.0.0.1",
        "HTTP_PORT": "5000",
        "NESS_PUBLIC_TLS_TERMINATED": "1",
        "TRUSTED_PROXIES": "127.0.0.1,::1",
        "PUBLIC_BASE_URL": "https://suite.example.net",
        "MAIL_DOMAIN": "mail.example.net",
        "SMTP_HOST": "0.0.0.0",
        "SMTP_PORT": "25",
        "SMTP_FALLBACK_PORT": "2525",
        "HSTS_ENABLED": "1",
        "HSTS_MAX_AGE": "63072000",
        "DB_PATH": str(data / "ness.sqlite3"),
        "BURN_STORAGE_DIR": str(burn),
        "STORAGE_DIR": str(storage),
        "BURN_UNLOCK_LOCK_PATH": str(data / "burn_unlock_locks.json"),
        "CONSOLE_STATE_PATH": str(data / "console_state.json"),
        "NESS_BACKUP_DIR": str(backups),
        "NESS_BACKUP_ENCRYPTION_KEY": base64.urlsafe_b64encode(b"B" * 32).decode().rstrip("="),
        "NESS_BACKUP_SCHEDULER_ENABLED": "1",
        "NESS_BACKUP_OFFSITE_REMOTE": "ness-offsite:ness-suite/production",
        "NESS_RCLONE_CONFIG": str(rclone_config),
        "NCH_XPUB_ENABLED": "1",
        "NCH_ACCOUNT_XPUB": "xpub-production-value",
        "NCH_NODE_URL": "https://node.privateness.example",
        "NCH_PAYMENT_CHAIN_IDENTITY_MODE": "source-bound",
        "NCH_CHAIN_GENESIS_HASH": "",
        "NCH_CHAIN_EXPECTED_COIN_NAME": "",
        "NCH_CHAIN_EXPECTED_TICKER": "",
        "NCH_CHAIN_EXPECTED_HOURS_TICKER": "",
        "NESS_EXPLORER_URLS": "https://ness-explorer.example.net,https://fiber-explorer.example.net",
        "NESS_VOIP_TURN_URLS": "turns:turn.example.net:5349?transport=tcp",
        "NESS_VOIP_TURN_SECRET": "T" * 48,
        "NESS_VOIP_TURN_RELAY_IPS": "1.1.1.1",
        "NESS_VOIP_TURN_TOPOLOGY": "crossed_split_tls_v2",
        "NESS_VOIP_PRIVACY_CROSS_RELAY_CONFIRMED": "1",
        "NESS_VOIP_PRIVACY_RELAY_ROUTES_JSON": __import__("json").dumps([
            {"operator_id": "operator-a", "ingress_urls": ["turns:turn-b-via-a.operator-b.example.net:5349?transport=tcp"],
             "egress_operator_id": "operator-b", "egress_relay_ips": ["1.1.1.1"], "turn_secret": "A" * 48},
            {"operator_id": "operator-b", "ingress_urls": ["turns:turn-a-via-b.operator-a.example.net:5349?transport=tcp"],
             "egress_operator_id": "operator-a", "egress_relay_ips": ["8.8.8.8"], "turn_secret": "B" * 48},
        ]),
        "NESS_VOIP_TURN_RELAY_GUARDRAILS_CONFIRMED": "1",
        "NESS_VOIP_TURN_CREDENTIAL_TTL_SEC": "3600",
        "NESS_VOIP_TURN_CREDENTIAL_RENEW_BEFORE_SEC": "180",
        "NESS_VOIP_IP_MASKING_ENABLED": "1",
        "NESS_VOIP_IP_MASKING_SUBSCRIPTION_PRICE_USDT": "1.50",
        "NESS_VOIP_IP_MASKING_SUBSCRIPTION_DAYS": "30",
        "NESS_VOIP_IP_MASKING_SUBSCRIPTION_SALES_ENABLED": "1",
        "NESS_VOIP_IP_MASKING_SUBSCRIPTION_PAYMENT_BINDING_CONFIRMED": "1",
        "NESS_VOIP_IP_MASKING_CREDIT_SECONDS_PER_MINUTE": "0",
        "NESS_XBTS_ORACLE_ENABLED": "1",
        "NESS_XBTS_PRICING_ACTIVATION_CONFIRMED": "1",
        "NESS_XBTS_LAUNCH_BOOTSTRAP_ENABLED": "1",
        "NESS_XBTS_LAUNCH_MAX_CATALOG_USDT": "20",
        "NESS_XBTS_LAUNCH_MAX_MAKER_SHARE_PERCENT": "100",
        "NESS_NATIVE_ANDROID_APP_IDS": "com.example.nesssuite",
        "NESS_FCM_PROJECT_ID": "ness-production",
        "GOOGLE_APPLICATION_CREDENTIALS": str(google_path),
        "NESS_NATIVE_SUITE_PUSH_STORAGE_KEY": base64.urlsafe_b64encode(b"N" * 32).decode().rstrip("="),
        "NESS_VOIP_VAPID_PRIVATE_KEY": str(vapid_path),
        "NESS_VOIP_VAPID_PUBLIC_KEY": base64.urlsafe_b64encode(vapid_public).decode().rstrip("="),
        "NESS_VOIP_VAPID_SUBJECT": "mailto:ops@example.net",
        "NESS_VOIP_PUSH_STORAGE_KEY": base64.urlsafe_b64encode(b"V" * 32).decode().rstrip("="),
        "NESS_NATIVE_IOS_APP_IDS": "com.example.nesssuite",
        "NESS_APNS_AUTH_KEY_PATH": str(apns_path),
        "NESS_APNS_KEY_ID": "ABCDEFGHIJ",
        "NESS_APNS_TEAM_ID": "ABCDEFGHIJ",
        "NESS_APNS_ALERT_TOPIC": "com.example.nesssuite",
        "BURN_API_ENABLED": "1",
        "BURN_API_KEY_PEPPER": "test-only-burn-api-pepper-that-is-at-least-32-bytes",
        "BURN_API_RATE_LIMIT_PEPPER": "test-only-independent-rate-limit-pepper",
        "BURN_API_MONTH_PRICE_USDT": "0.59",
        "NESS_XBTS_ORACLE_ENABLED": "1",
        "BURN_API_MONTH_DAYS": "30",
        "BURN_API_MAX_DROP_MB": "1984",
        "BURN_API_MONTHLY_BYTES_MB": "102400",
    }


def _deps():
    return {"flask": True, "waitress": True, "dotenv": True, "aiosmtpd": True, "cryptography": True,
            "bip_utils": True, "xpub_backend": True, "google.auth": True, "httpx": True, "pywebpush": True, "rclone": True}


def test_production_preflight_requires_exact_loopback_tls_mx_and_xpub(tmp_path):
    env = _base(tmp_path)
    report = evaluate(env, dependencies=_deps(), xpub_validator=lambda _env: (True, "TEST_VECTOR_MATCH"), backup_storage_validator=lambda *_: True, root=tmp_path)
    assert report["ready"] is True
    assert report["full_suite_ready"] is True
    assert report["status"] == "READY"



def test_production_preflight_requires_verified_offsite_backup_configuration(tmp_path):
    env = _base(tmp_path)
    env["NESS_BACKUP_OFFSITE_REMOTE"] = ""
    report = evaluate(env, dependencies=_deps(), xpub_validator=lambda _env: (True, "TEST_VECTOR_MATCH"), backup_storage_validator=lambda *_: True, root=tmp_path)
    blocked = {item["code"] for item in report["checks"] if item["status"] == "BLOCKED"}
    assert {"backup.offsite_target"} <= blocked

    second_case = tmp_path / "case-two"
    second_case.mkdir()
    env = _base(second_case)
    os.chmod(env["NESS_RCLONE_CONFIG"], 0o644)
    report = evaluate(env, dependencies=_deps(), xpub_validator=lambda _env: (True, "TEST_VECTOR_MATCH"), backup_storage_validator=lambda *_: True, root=tmp_path)
    blocked = {item["code"] for item in report["checks"] if item["status"] == "BLOCKED"}
    assert "backup.offsite_config" in blocked


def test_production_preflight_requires_exact_private_directory_modes(tmp_path):
    env = _base(tmp_path)
    os.chmod(Path(env["NESS_BACKUP_DIR"]), 0o750)
    report = evaluate(env, dependencies=_deps(), xpub_validator=lambda _env: (True, "TEST_VECTOR_MATCH"), backup_storage_validator=lambda *_: True, root=tmp_path)
    blocked = {item["code"] for item in report["checks"] if item["status"] == "BLOCKED"}
    assert "backup.directory" in blocked

def test_production_preflight_blocks_dev_server_public_bind_and_no_tls(tmp_path):
    env = _base(tmp_path)
    env["HTTP_HOST"] = "0.0.0.0"
    env["NESS_PUBLIC_TLS_TERMINATED"] = "0"
    report = evaluate(env, dependencies=_deps(), xpub_validator=lambda _env: (True, "TEST_VECTOR_MATCH"), backup_storage_validator=lambda *_: True, root=tmp_path)
    codes = {item["code"] for item in report["checks"] if item["status"] == "BLOCKED"}
    assert "network.loopback_bind" in codes
    assert "network.tls_termination_ack" in codes


def test_production_preflight_does_not_silently_accept_legacy_payment_mode(tmp_path):
    env = _base(tmp_path)
    env["NCH_XPUB_ENABLED"] = "0"
    env["NCH_ACCOUNT_XPUB"] = ""
    report = evaluate(env, dependencies=_deps(), xpub_validator=lambda _env: (False, "NCH_ACCOUNT_XPUB_REQUIRED"), backup_storage_validator=lambda *_: True, root=tmp_path)
    assert report["ready"] is False
    assert any(item["code"] == "payments.account_xpub" and item["status"] == "BLOCKED" for item in report["checks"])


def test_production_preflight_requires_explicit_forwarding_for_nonstandard_smtp_port(tmp_path):
    env = _base(tmp_path)
    env["SMTP_PORT"] = "2525"
    env["SMTP_HOST"] = "127.0.0.1"
    report = evaluate(env, dependencies=_deps(), xpub_validator=lambda _env: (True, "TEST_VECTOR_MATCH"), backup_storage_validator=lambda *_: True, root=tmp_path)
    assert any(item["code"] == "network.smtp_public_ingress" and item["status"] == "BLOCKED" for item in report["checks"])
    env["NESS_SMTP_EXTERNAL_PORT_FORWARD"] = "1"
    report = evaluate(env, dependencies=_deps(), xpub_validator=lambda _env: (True, "TEST_VECTOR_MATCH"), backup_storage_validator=lambda *_: True, root=tmp_path)
    assert not any(item["code"] == "network.smtp_public_ingress" and item["status"] == "BLOCKED" for item in report["checks"])


def test_native_provider_gaps_are_degraded_not_falsely_green(tmp_path):
    env = _base(tmp_path)
    env.pop("NESS_FCM_PROJECT_ID")
    env.pop("GOOGLE_APPLICATION_CREDENTIALS")
    env.pop("NESS_APNS_AUTH_KEY_PATH")
    env.pop("NESS_NATIVE_SUITE_PUSH_STORAGE_KEY")
    report = evaluate(env, dependencies=_deps(), xpub_validator=lambda _env: (True, "TEST_VECTOR_MATCH"), backup_storage_validator=lambda *_: True, root=tmp_path)
    assert report["ready"] is True
    assert report["full_suite_ready"] is False
    assert report["degraded_count"] >= 2


def test_preflight_blocks_runtime_state_outside_private_writable_volumes(tmp_path):
    env = _base(tmp_path)
    env["BURN_UNLOCK_LOCK_PATH"] = str(tmp_path / "burn_unlock_locks.json")
    report = evaluate(env, dependencies=_deps(), xpub_validator=lambda _env: (True, "TEST_VECTOR_MATCH"), backup_storage_validator=lambda *_: True, root=tmp_path)
    blocked = {item["code"] for item in report["checks"] if item["status"] == "BLOCKED"}
    assert "storage.burn_lock_state" in blocked


def test_preflight_rejects_group_readable_apns_private_key(tmp_path):
    env = _base(tmp_path)
    os.chmod(env["NESS_APNS_AUTH_KEY_PATH"], 0o644)
    report = evaluate(env, dependencies=_deps(), xpub_validator=lambda _env: (True, "TEST_VECTOR_MATCH"), backup_storage_validator=lambda *_: True, root=tmp_path)
    apns = next(item for item in report["checks"] if item["code"] == "native_push.apns")
    assert apns["status"] == "DEGRADED"


def test_preflight_loads_protected_dotenv_but_process_environment_wins(tmp_path, monkeypatch):
    env = _base(tmp_path)
    private_env = tmp_path / ".ness-private.env"
    secret_keys = {
        "NESS_BACKUP_ENCRYPTION_KEY", "BURN_API_KEY_PEPPER", "BURN_API_RATE_LIMIT_PEPPER",
        "NESS_VOIP_PRIVACY_RELAY_ROUTES_JSON",
    }
    private_env.write_text("\n".join(f"{key}={env[key]}" for key in sorted(secret_keys)), encoding="utf-8")
    os.chmod(private_env, 0o600)
    env["NESS_PRIVATE_ENV_FILE"] = str(private_env)
    root_env = tmp_path / ".env"
    # Burn's two explicitly supported peppers may come from the project .env;
    # other secrets must still be obtained from the app-private file.
    root_env.write_text("\n".join(f"{key}={value}" for key, value in env.items()), encoding="utf-8")
    os.chmod(root_env, 0o600)
    monkeypatch.delenv("NESS_ENV", raising=False)
    report = evaluate(dependencies=_deps(), xpub_validator=lambda _env: (True, "TEST_VECTOR_MATCH"), backup_storage_validator=lambda *_: True, root=tmp_path)
    assert report["ready"] is True
    assert report["status"] == "DEGRADED"  # unrelated push providers remain intentionally unqualified
    by_code = {item["code"]: item for item in report["checks"]}
    assert by_code["voip.turn_relay"]["status"] == "PASS"
    assert by_code["voip.ip_masking_monthly_subscription"]["status"] == "PASS"

    monkeypatch.setenv("NESS_ENV", "development")
    report = evaluate(dependencies=_deps(), xpub_validator=lambda _env: (True, "TEST_VECTOR_MATCH"), backup_storage_validator=lambda *_: True, root=tmp_path)
    assert any(item["code"] == "runtime.environment" and item["status"] == "BLOCKED" for item in report["checks"])


def test_production_preflight_requires_independent_burn_api_rate_limit_pepper(tmp_path):
    env = _base(tmp_path)
    env["BURN_API_RATE_LIMIT_PEPPER"] = "too-short"
    report = evaluate(env, dependencies=_deps(), xpub_validator=lambda _env: (True, "TEST_VECTOR_MATCH"), backup_storage_validator=lambda *_: True, root=tmp_path)
    blocked = {item["code"] for item in report["checks"] if item["status"] == "BLOCKED"}
    assert "burn_api.rate_limit_pepper" in blocked

    env["BURN_API_RATE_LIMIT_PEPPER"] = env["BURN_API_KEY_PEPPER"]
    report = evaluate(env, dependencies=_deps(), xpub_validator=lambda _env: (True, "TEST_VECTOR_MATCH"), backup_storage_validator=lambda *_: True, root=tmp_path)
    blocked = {item["code"] for item in report["checks"] if item["status"] == "BLOCKED"}
    assert "burn_api.rate_limit_pepper" in blocked

    env["BURN_API_RATE_LIMIT_PEPPER"] = "independent-rate-limit-secret-value-123456"
    report = evaluate(env, dependencies=_deps(), xpub_validator=lambda _env: (True, "TEST_VECTOR_MATCH"), backup_storage_validator=lambda *_: True, root=tmp_path)
    checks = {item["code"]: item for item in report["checks"]}
    assert checks["burn_api.rate_limit_pepper"]["status"] == "PASS"


def test_production_preflight_requires_stable_burn_api_pepper_and_upload_headroom(tmp_path):
    env = _base(tmp_path)
    env["BURN_API_KEY_PEPPER"] = "too-short"
    report = evaluate(env, dependencies=_deps(), xpub_validator=lambda _env: (True, "TEST_VECTOR_MATCH"), backup_storage_validator=lambda *_: True, root=tmp_path)
    blocked = {item["code"] for item in report["checks"] if item["status"] == "BLOCKED"}
    assert "burn_api.pepper" in blocked

    second = tmp_path / "case-burn-api-upload-cap"
    second.mkdir()
    env = _base(second)
    env["BURN_API_MAX_DROP_MB"] = "2048"
    env["MAX_CONTENT_LENGTH_MB"] = "2048"
    report = evaluate(env, dependencies=_deps(), xpub_validator=lambda _env: (True, "TEST_VECTOR_MATCH"), backup_storage_validator=lambda *_: True, root=second)
    blocked = {item["code"] for item in report["checks"] if item["status"] == "BLOCKED"}
    assert "burn_api.commercial_limits" in blocked


def test_operator_can_intentionally_disable_burn_public_api_without_pepper(tmp_path):
    env = _base(tmp_path)
    env["BURN_API_ENABLED"] = "0"
    env["BURN_API_KEY_PEPPER"] = ""
    report = evaluate(env, dependencies=_deps(), xpub_validator=lambda _env: (True, "TEST_VECTOR_MATCH"), backup_storage_validator=lambda *_: True, root=tmp_path)
    checks = {item["code"]: item for item in report["checks"]}
    assert checks["burn_api.pepper"]["status"] == "PASS"
    assert checks["burn_api.rate_limit_pepper"]["status"] == "PASS"
    assert checks["burn_api.commercial_limits"]["status"] == "PASS"


def test_production_preflight_requires_exact_webhook_allowlist_and_independent_key(tmp_path):
    env = _base(tmp_path)
    env["BURN_API_WEBHOOKS_ENABLED"] = "1"
    env["BURN_API_WEBHOOK_ENCRYPTION_KEY"] = env.get("BURN_API_KEY_PEPPER", "")
    env["BURN_API_WEBHOOK_ALLOWED_HOSTS"] = "*.mydomain.net"
    report = evaluate(env, dependencies=_deps(), xpub_validator=lambda _env: (True, "TEST_VECTOR_MATCH"), backup_storage_validator=lambda *_: True, root=tmp_path)
    checks = {item["code"]: item for item in report["checks"]}
    assert checks["burn_api.webhooks_configuration"]["status"] == "BLOCKED"

    env["BURN_API_WEBHOOK_ENCRYPTION_KEY"] = "ab" * 32
    env["BURN_API_WEBHOOK_ALLOWED_HOSTS"] = "hooks.mydomain.net,events.mydomain.net"
    report = evaluate(env, dependencies=_deps(), xpub_validator=lambda _env: (True, "TEST_VECTOR_MATCH"), backup_storage_validator=lambda *_: True, root=tmp_path)
    checks = {item["code"]: item for item in report["checks"]}
    assert checks["burn_api.webhooks_configuration"]["status"] == "PASS"


def test_production_preflight_requires_independent_sandbox_pepper(tmp_path):
    env = _base(tmp_path)
    env["BURN_API_SANDBOX_ENABLED"] = "1"
    env["BURN_API_SANDBOX_PEPPER"] = env.get("BURN_API_KEY_PEPPER", "")
    report = evaluate(env, dependencies=_deps(), xpub_validator=lambda _env: (True, "TEST_VECTOR_MATCH"), backup_storage_validator=lambda *_: True, root=tmp_path)
    checks = {item["code"]: item for item in report["checks"]}
    assert checks["burn_api.sandbox_configuration"]["status"] == "BLOCKED"

    env["BURN_API_SANDBOX_PEPPER"] = "sandbox-secret-material-distinct-from-prod"
    report = evaluate(env, dependencies=_deps(), xpub_validator=lambda _env: (True, "TEST_VECTOR_MATCH"), backup_storage_validator=lambda *_: True, root=tmp_path)
    checks = {item["code"]: item for item in report["checks"]}
    assert checks["burn_api.sandbox_configuration"]["status"] == "PASS"


def test_preflight_does_not_require_static_fiber_coin_name_ticker_or_genesis(tmp_path):
    env = _base(tmp_path)
    env["NCH_PAYMENT_CHAIN_IDENTITY_MODE"] = "strict-genesis"  # obsolete dotenv override
    env["NCH_CHAIN_GENESIS_HASH"] = ""
    env["NCH_CHAIN_EXPECTED_COIN_NAME"] = ""
    env["NCH_CHAIN_EXPECTED_TICKER"] = ""
    env["NCH_CHAIN_EXPECTED_HOURS_TICKER"] = ""
    report = evaluate(env, dependencies=_deps(), xpub_validator=lambda _env: (True, "TEST_VECTOR_MATCH"), backup_storage_validator=lambda *_: True, root=tmp_path)
    checks = {item["code"]: item for item in report["checks"]}
    assert checks["payments.chain_identity_mode"]["status"] == "PASS"
    assert checks["payments.chain_identity_mode"]["detail"] == "LEGACY_CHAIN_IDENTITY_OVERRIDE_IGNORED_SOURCE_BOUND_ENFORCED"
    assert checks["payments.chain_source_bound_verification"]["status"] == "PASS"
    assert "payments.chain_coin_identity" not in checks
    assert "payments.chain_ticker_identity" not in checks
    assert "payments.chain_genesis_pin" not in checks


def test_production_preflight_skips_disabled_optional_features_without_packages(tmp_path):
    env = _base(tmp_path)
    env["NCH_XPUB_ENABLED"] = "0"
    env["NCH_ACCOUNT_XPUB"] = ""
    env["NESS_VOIP_VAPID_PUBLIC_KEY"] = ""
    env["NESS_VOIP_VAPID_PRIVATE_KEY"] = ""
    env["NESS_VOIP_VAPID_SUBJECT"] = ""
    env["NESS_VOIP_PUSH_STORAGE_KEY"] = ""
    deps = {"flask": True, "waitress": True, "dotenv": True, "aiosmtpd": True,
            "cryptography": True, "bip_utils": False, "xpub_backend": False, "pywebpush": False,
            "google.auth": True, "httpx": True, "rclone": True}
    report = evaluate(env, dependencies=deps, backup_storage_validator=lambda *_: True, root=tmp_path)
    checks = {item["code"]: item["status"] for item in report["checks"]}
    assert checks["runtime.xpub_dependency"] == "SKIPPED"
    assert checks["runtime.webpush_dependency"] == "SKIPPED"
    assert checks["push.vapid"] == "SKIPPED"




def test_production_preflight_does_not_require_bip_utils_for_builtin_xpub(tmp_path):
    env = _base(tmp_path)
    deps = {"flask": True, "waitress": True, "dotenv": True, "aiosmtpd": True,
            "cryptography": True, "bip_utils": False, "xpub_backend": True, "pywebpush": False,
            "google.auth": True, "httpx": True, "rclone": True}
    report = evaluate(env, dependencies=deps, xpub_validator=lambda _env: (True, "OK"),
                      backup_storage_validator=lambda *_: True, root=tmp_path)
    checks = {item["code"]: item["status"] for item in report["checks"]}
    assert checks["runtime.xpub_dependency"] == "PASS"


def test_production_preflight_blocks_xpub_only_when_builtin_backend_is_unavailable(tmp_path):
    env = _base(tmp_path)
    deps = {"flask": True, "waitress": True, "dotenv": True, "aiosmtpd": True,
            "cryptography": True, "bip_utils": False, "xpub_backend": False, "pywebpush": True,
            "google.auth": True, "httpx": True, "rclone": True}
    report = evaluate(env, dependencies=deps, xpub_validator=lambda _env: (False, "BIP_UTILS_MISSING"),
                      backup_storage_validator=lambda *_: True, root=tmp_path)
    checks = {item["code"]: item["status"] for item in report["checks"]}
    assert checks["runtime.xpub_dependency"] == "BLOCKED"


def test_production_preflight_loads_webpush_secrets_from_private_env_file(tmp_path):
    env = _base(tmp_path)
    secret_dir = tmp_path / "private-secrets"
    secret_dir.mkdir(mode=0o700)
    os.chmod(secret_dir, 0o700)
    source_private = Path(env["NESS_VOIP_VAPID_PRIVATE_KEY"])
    target_private = secret_dir / "vapid-private.pem"
    target_private.write_bytes(source_private.read_bytes())
    os.chmod(target_private, 0o600)
    secret_file = secret_dir / "ness-suite-secrets.env"
    secret_file.write_text(
        f"NESS_VOIP_VAPID_PRIVATE_KEY={target_private}\n"
        f"NESS_VOIP_PUSH_STORAGE_KEY={env['NESS_VOIP_PUSH_STORAGE_KEY']}\n",
        encoding="utf-8",
    )
    os.chmod(secret_file, 0o600)
    env.pop("NESS_VOIP_VAPID_PRIVATE_KEY")
    env.pop("NESS_VOIP_PUSH_STORAGE_KEY")
    env["NESS_PRIVATE_ENV_FILE"] = str(secret_file)
    report = evaluate(env, dependencies=_deps(), xpub_validator=lambda _env: (True, "TEST_VECTOR_MATCH"),
                      backup_storage_validator=lambda *_: True, root=tmp_path)
    push = next(item for item in report["checks"] if item["code"] == "push.vapid")
    assert push["status"] == "PASS"


def test_production_preflight_reports_xbts_and_monthly_ipmask_gates_explicitly(tmp_path):
    env = _base(tmp_path)
    report = evaluate(env, dependencies=_deps(), xpub_validator=lambda _env: (True, "TEST_VECTOR_MATCH"), backup_storage_validator=lambda *_: True, root=tmp_path)
    by_code = {item["code"]: item for item in report["checks"]}
    assert by_code["economy.xbts_dynamic_pricing"]["status"] == "PASS"
    assert by_code["voip.ip_masking_monthly_subscription"]["status"] == "PASS"

    env["NESS_XBTS_LAUNCH_BOOTSTRAP_ENABLED"] = "0"
    report = evaluate(env, dependencies=_deps(), xpub_validator=lambda _env: (True, "TEST_VECTOR_MATCH"), backup_storage_validator=lambda *_: True, root=tmp_path)
    by_code = {item["code"]: item for item in report["checks"]}
    assert by_code["economy.xbts_dynamic_pricing"]["status"] == "DEGRADED"

    env["NESS_XBTS_LAUNCH_BOOTSTRAP_ENABLED"] = "1"
    env["NESS_VOIP_TURN_TOPOLOGY"] = "disabled"
    report = evaluate(env, dependencies=_deps(), xpub_validator=lambda _env: (True, "TEST_VECTOR_MATCH"), backup_storage_validator=lambda *_: True, root=tmp_path)
    by_code = {item["code"]: item for item in report["checks"]}
    assert by_code["voip.ip_masking_monthly_subscription"]["status"] == "DEGRADED"


def test_production_preflight_blocks_ip_privacy_with_invalid_turn_lease_window(tmp_path):
    env = _base(tmp_path)
    env["NESS_VOIP_TURN_CREDENTIAL_TTL_SEC"] = "500"
    report = evaluate(env, dependencies=_deps(), xpub_validator=lambda _env: (True, "TEST_VECTOR_MATCH"),
                      backup_storage_validator=lambda *_: True, root=tmp_path)
    by_code = {item["code"]: item for item in report["checks"]}
    assert by_code["voip.turn_relay"]["status"] == "PASS"
    assert by_code["voip.ip_masking_monthly_subscription"]["status"] == "DEGRADED"


def test_production_preflight_blocks_explicit_group_call_activation_without_sfu_release(tmp_path):
    env = _base(tmp_path)
    env.update({
        "NESS_VOIP_GROUP_CALLS_ENABLED": "1",
        "NESS_VOIP_GROUP_SUBSCRIPTION_SALES_ENABLED": "1",
        "NESS_VOIP_GROUP_SUBSCRIPTION_PAYMENT_BINDING_CONFIRMED": "1",
    })
    report = evaluate(env, dependencies=_deps(), xpub_validator=lambda _env: (True, "TEST_VECTOR_MATCH"), backup_storage_validator=lambda *_: True, root=tmp_path)
    by_code = {item["code"]: item for item in report["checks"]}
    assert by_code["voip.group_calls_production"]["status"] == "BLOCKED"
    assert by_code["voip.group_calls_production"]["detail"] == "GROUP_MEDIA_REQUIRES_PINNED_SFU_IMAGE_LOCAL_SDK_TOKEN_REVOCATION_AND_PAYMENT_BINDING"
