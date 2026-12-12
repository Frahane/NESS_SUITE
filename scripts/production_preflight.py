#!/usr/bin/env python3
"""Fail-closed production configuration preflight for NESS SUITE.

Checks local prerequisites only. It does not claim live DNS, provider, chain,
TLS, SMTP delivery, or physical-device qualification.
"""
from __future__ import annotations

import argparse
import importlib.util
import ipaddress
import json
import os
import re
import shutil
import stat
import sys
from pathlib import Path
from typing import Mapping
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]


def _present(module: str) -> bool:
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ModuleNotFoundError, ValueError):
        return False


def _bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _domain_ok(value: str) -> bool:
    value = (value or "").strip().rstrip(".")
    if not value or value.lower() in {"ourdomain.com", "example.com", "example.invalid", "localhost"}:
        return False
    if len(value) > 253 or "." not in value:
        return False
    labels = value.split(".")
    return all(1 <= len(part) <= 63 and bool(re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?", part)) for part in labels)


def _has_symlink_component(path: Path) -> bool:
    try:
        absolute = path.absolute()
        current = Path(absolute.anchor)
        for part in absolute.parts[1:]:
            current = current / part
            if current.is_symlink():
                return True
        return False
    except OSError:
        return True


def _https_origin_ok(value: str) -> bool:
    try:
        parsed = urlsplit(value)
        return (
            parsed.scheme == "https" and bool(parsed.hostname) and
            parsed.username is None and parsed.password is None and
            parsed.path in {"", "/"} and not parsed.query and not parsed.fragment and
            value == f"https://{parsed.netloc}"
        )
    except (TypeError, ValueError):
        return False


def _crossed_privacy_routes_ready(env: Mapping[str, str]) -> bool:
    """Validate the two reciprocal private TURN routes needed for paid IP Privacy."""
    if env.get("NESS_VOIP_TURN_TOPOLOGY", "").strip().lower() != "crossed_split_tls_v2":
        return False
    raw = env.get("NESS_VOIP_PRIVACY_RELAY_ROUTES_JSON", "").strip()
    if not raw or len(raw.encode("utf-8")) > 16_384:
        return False
    try:
        routes = json.loads(raw)
    except (TypeError, ValueError, json.JSONDecodeError):
        return False
    required = {"operator_id", "ingress_urls", "egress_operator_id", "egress_relay_ips", "turn_secret"}
    if not isinstance(routes, list) or len(routes) != 2:
        return False
    by_id: dict[str, dict] = {}
    all_hosts: set[str] = set()
    all_ips: set[str] = set()
    for route in routes:
        if not isinstance(route, dict) or set(route) != required:
            return False
        operator = route.get("operator_id")
        peer = route.get("egress_operator_id")
        secret = route.get("turn_secret")
        if (not isinstance(operator, str) or not re.fullmatch(r"[a-z0-9][a-z0-9._-]{2,63}", operator)
                or operator in by_id
                or not isinstance(peer, str) or not re.fullmatch(r"[a-z0-9][a-z0-9._-]{2,63}", peer)
                or not isinstance(secret, str) or not secret.isascii() or len(secret.encode("ascii")) < 32
                or "REPLACE" in secret.upper()):
            return False
        urls = route.get("ingress_urls")
        if not isinstance(urls, list) or not 1 <= len(urls) <= 4:
            return False
        for value in urls:
            if not isinstance(value, str) or len(value) > 300 or any(ch.isspace() for ch in value):
                return False
            match = re.fullmatch(r"turns:([^?]+)\?transport=tcp", value, re.IGNORECASE)
            if not match:
                return False
            parsed = urlsplit("//" + match.group(1))
            try:
                host = (parsed.hostname or "").lower().rstrip(".")
                port = parsed.port
            except (TypeError, ValueError, AttributeError):
                return False
            try:
                ipaddress.ip_address(host)
                host_is_ip = True
            except ValueError:
                host_is_ip = False
            if (not host or port != 5349 or parsed.username or parsed.password or parsed.path
                    or parsed.fragment or host_is_ip or "." not in host or host in all_hosts):
                return False
            all_hosts.add(host)
        ips = route.get("egress_relay_ips")
        if not isinstance(ips, list) or not 1 <= len(ips) <= 8:
            return False
        local_ips: set[str] = set()
        for value in ips:
            if not isinstance(value, str) or "%" in value:
                return False
            try:
                address = ipaddress.ip_address(value.strip())
            except ValueError:
                return False
            if not address.is_global or address.compressed in local_ips or address.compressed in all_ips:
                return False
            local_ips.add(address.compressed)
        if not local_ips:
            return False
        all_ips.update(local_ips)
        by_id[operator] = {**route, "egress_relay_ips": local_ips}
    if len(by_id) != 2:
        return False
    for operator, route in by_id.items():
        peer = route["egress_operator_id"]
        if peer == operator or peer not in by_id or by_id[peer]["egress_operator_id"] != operator:
            return False
    return True


def _xpub_status(env: Mapping[str, str], root: Path) -> tuple[bool, str]:
    account = env.get("NCH_ACCOUNT_XPUB", "").strip()
    if not _bool(env.get("NCH_XPUB_ENABLED"), True) or not account:
        return False, "NCH_ACCOUNT_XPUB_REQUIRED"
    try:
        if str(root) not in sys.path:
            sys.path.insert(0, str(root))
        from nch_xpub import validate_wallet_vectors
        from nch_xpub_vectors import get_wallet_receiving_addresses
        vectors, _vector_source = get_wallet_receiving_addresses(env)
        validate_wallet_vectors(account, vectors)
    except Exception as exc:
        return False, "NCH_XPUB_VALIDATION_FAILED_" + type(exc).__name__.upper()
    return True, "NCH_XPUB_VECTORS_MATCH"


def evaluate(env: Mapping[str, str] | None = None, *, dependencies: Mapping[str, bool] | None = None,
             xpub_validator=None, backup_storage_validator=None, root: Path = ROOT) -> dict:
    if env is None:
        env = dict(os.environ)  # explicitly exported process values have highest priority
        env_path = root / ".env"
        if str(root) not in sys.path:
            sys.path.insert(0, str(root))
        try:
            from private_env import load_application_environment
            load_application_environment(env_path, environ=env)
        except Exception:
            env["NESS_PRIVATE_ENV_ERROR"] = "private_env_invalid"
    else:
        env = dict(env)
        pointer = str(env.get("NESS_PRIVATE_ENV_FILE", "") or "").strip()
        if pointer:
            try:
                if str(root) not in sys.path:
                    sys.path.insert(0, str(root))
                from private_env import read_private_env
                protected = read_private_env(pointer, environ=env)
                for key, value in protected.items():
                    if not env.get(key):
                        env[key] = value
            except Exception:
                env["NESS_PRIVATE_ENV_ERROR"] = "private_env_invalid"
    deps = dict(dependencies or {})

    def dep(module: str) -> bool:
        if module in deps:
            return bool(deps[module])
        if module == "rclone":
            return shutil.which("rclone") is not None
        return _present(module)

    checks: list[dict] = []

    def _b64url_32(value: str) -> bool:
        import base64
        try:
            raw = str(value or "").strip()
            if not re.fullmatch(r"[A-Za-z0-9_-]{43}", raw):
                return False
            decoded = base64.urlsafe_b64decode(raw + "=")
            return len(decoded) == 32 and base64.urlsafe_b64encode(decoded).decode("ascii").rstrip("=") == raw
        except Exception:
            return False

    def add(code: str, ok: bool, severity: str, detail: str) -> None:
        checks.append({"code": code, "status": "PASS" if ok else severity, "detail": detail})

    add("runtime.environment", env.get("NESS_ENV", "").lower() == "production", "BLOCKED", "PRODUCTION_ENVIRONMENT_REQUIRED")
    add("runtime.flask", dep("flask"), "BLOCKED", "FLASK_REQUIRED")
    add("runtime.waitress", dep("waitress"), "BLOCKED", "WAITRESS_REQUIRED")
    add("runtime.dotenv", dep("dotenv"), "BLOCKED", "PYTHON_DOTENV_REQUIRED_FOR_PROTECTED_ENV_LOADING")
    add("runtime.smtp_dependency", dep("aiosmtpd"), "BLOCKED", "AIOSMTPD_REQUIRED_FOR_TEMPMAIL")
    add("runtime.crypto", dep("cryptography"), "BLOCKED", "CRYPTOGRAPHY_REQUIRED")
    xpub_enabled = env.get("NCH_XPUB_ENABLED", "1").strip().lower() not in {"0", "false", "no", "off"}
    if xpub_enabled:
        if dependencies is not None and "xpub_backend" in deps:
            xpub_ready = bool(deps.get("xpub_backend"))
        else:
            try:
                if str(root) not in sys.path:
                    sys.path.insert(0, str(root))
                from nch_xpub import xpub_backend_status
                xpub_ready = bool(xpub_backend_status().get("ready"))
            except Exception:
                xpub_ready = False
        add("runtime.xpub_dependency", xpub_ready, "BLOCKED", "BUILTIN_BIP32_SECP256K1_RUNTIME_REQUIRED_FOR_XPUB")
    else:
        checks.append({"code": "runtime.xpub_dependency", "status": "SKIPPED", "detail": "XPUB_MODE_DISABLED"})

    vapid_configured = any(env.get(key, "").strip() for key in (
        "NESS_VOIP_VAPID_PUBLIC_KEY", "NESS_VOIP_VAPID_PRIVATE_KEY", "NESS_VOIP_PUSH_STORAGE_KEY"
    ))
    push_flag = env.get("NESS_VOIP_WEB_PUSH_ENABLED")
    webpush_requested = (str(push_flag).strip().lower() in {"1", "true", "yes", "on"}
                         if push_flag is not None and str(push_flag).strip()
                         else vapid_configured)
    webpush_dep_ready = False
    if webpush_requested:
        if dependencies is not None:
            webpush_dep_ready = dep("pywebpush")
        else:
            try:
                if str(root) not in sys.path:
                    sys.path.insert(0, str(root))
                from webpush_runtime import webpush_ready
                webpush_dep_ready = webpush_ready(env)
            except Exception:
                webpush_dep_ready = False
        add("runtime.webpush_dependency", webpush_dep_ready, "DEGRADED", "PYWEBPUSH_RUNTIME_STACK_REQUIRED_FOR_ENABLED_BROWSER_PUSH")
    else:
        checks.append({"code": "runtime.webpush_dependency", "status": "SKIPPED", "detail": "BROWSER_WEB_PUSH_DISABLED"})

    debug_off = env.get("FLASK_DEBUG", "0").strip().lower() not in {"1", "true", "yes", "on"}
    add("security.debug_disabled", debug_off, "BLOCKED", "FLASK_DEBUG_MUST_BE_DISABLED")

    host = env.get("HTTP_HOST", "127.0.0.1").strip()
    try:
        host_loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        host_loopback = host.lower() == "localhost"
    add("network.loopback_bind", host_loopback, "BLOCKED", "WSGI_MUST_BIND_LOOPBACK_BEHIND_TLS_PROXY")
    try:
        http_port = int(env.get("HTTP_PORT", "5000"))
        http_port_ok = 1 <= http_port <= 65535
    except ValueError:
        http_port_ok = False
    add("network.http_port", http_port_ok, "BLOCKED", "VALID_HTTP_PORT_REQUIRED")
    add("network.tls_termination_ack", env.get("NESS_PUBLIC_TLS_TERMINATED") == "1", "BLOCKED", "EXPLICIT_PUBLIC_TLS_TERMINATION_ACK_REQUIRED")
    proxies = {item.strip() for item in env.get("TRUSTED_PROXIES", "").split(",") if item.strip()}
    add("network.trusted_proxy", bool(proxies & {"127.0.0.1", "::1"}), "BLOCKED", "LOOPBACK_REVERSE_PROXY_MUST_BE_TRUSTED")

    public_origin = env.get("PUBLIC_BASE_URL", "")
    add("network.public_https_origin", _https_origin_ok(public_origin), "BLOCKED", "CANONICAL_PUBLIC_HTTPS_ORIGIN_REQUIRED")
    add("network.mail_domain", _domain_ok(env.get("MAIL_DOMAIN", "")), "BLOCKED", "REAL_MAIL_DOMAIN_REQUIRED")
    try:
        smtp_port = int(env.get("SMTP_PORT", "25"))
        smtp_fallback = int(env.get("SMTP_FALLBACK_PORT", "2525"))
    except ValueError:
        smtp_port, smtp_fallback = 0, 0
    smtp_host = env.get("SMTP_HOST", "0.0.0.0").strip().lower()
    smtp_forwarded = env.get("NESS_SMTP_EXTERNAL_PORT_FORWARD") == "1"
    smtp_ingress_ok = (
        1 <= smtp_port <= 65535 and
        (smtp_port == 25 or (smtp_forwarded and smtp_port == smtp_fallback and smtp_port >= 1024)) and
        (smtp_host not in {"127.0.0.1", "::1", "localhost"} or smtp_forwarded)
    )
    add("network.smtp_public_ingress", smtp_ingress_ok, "BLOCKED", "PUBLIC_MX_PORT_25_OR_EXPLICIT_EXTERNAL_FORWARD_REQUIRED")
    env_file = root / ".env"
    env_file_ok = True
    if env_file.exists():
        try:
            env_file_ok = not env_file.is_symlink() and stat.S_IMODE(env_file.stat().st_mode) == 0o600
        except OSError:
            env_file_ok = False
    add("security.environment_file_permissions", env_file_ok, "BLOCKED", "PROJECT_ENV_FILE_MUST_BE_PRIVATE_MODE_0600")
    hsts = _bool(env.get("HSTS_ENABLED"), True)
    try:
        hsts_age = int(env.get("HSTS_MAX_AGE", "63072000"))
    except ValueError:
        hsts_age = 0
    add("security.hsts", hsts and hsts_age >= 31_536_000, "BLOCKED", "HSTS_MINIMUM_ONE_YEAR_REQUIRED")

    db_raw = env.get("DB_PATH", str(root / "tempmail.db"))
    db_path = Path(db_raw).expanduser()
    db_ok = db_raw not in {":memory:", ""} and db_path.is_absolute()
    add("storage.persistent_database", db_ok, "BLOCKED", "ABSOLUTE_PERSISTENT_DB_PATH_REQUIRED")
    if db_ok:
        try:
            parent_ok = (db_path.parent.exists() and db_path.parent.is_dir()
                         and not _has_symlink_component(db_path.parent)
                         and os.access(db_path.parent, os.W_OK | os.X_OK)
                         and stat.S_IMODE(db_path.parent.stat().st_mode) == 0o700)
        except OSError:
            parent_ok = False
        add("storage.database_directory", parent_ok, "BLOCKED", "DATABASE_DIRECTORY_MUST_EXIST_AND_BE_WRITABLE")
        file_ok = True
        if db_path.exists():
            try:
                file_ok = db_path.is_file() and not db_path.is_symlink() and stat.S_IMODE(db_path.stat().st_mode) == 0o600
            except OSError:
                file_ok = False
        add("storage.database_permissions", file_ok, "BLOCKED", "DATABASE_MUST_NOT_BE_GROUP_OR_WORLD_ACCESSIBLE")

        def _private_writable_dir(raw: str) -> bool:
            if not raw:
                return False
            candidate = Path(raw).expanduser()
            try:
                return (candidate.is_absolute() and candidate.is_dir() and not _has_symlink_component(candidate)
                        and os.access(candidate, os.W_OK | os.X_OK)
                        and stat.S_IMODE(candidate.stat().st_mode) == 0o700)
            except OSError:
                return False

        burn_dir_ok = _private_writable_dir(env.get("BURN_STORAGE_DIR", ""))
        storage_dir_ok = _private_writable_dir(env.get("STORAGE_DIR", ""))
        add("storage.burn_directory", burn_dir_ok, "BLOCKED", "BURN_STORAGE_DIR_MUST_BE_ABSOLUTE_PRIVATE_WRITABLE_DIRECTORY")
        add("storage.objects_directory", storage_dir_ok, "BLOCKED", "STORAGE_DIR_MUST_BE_ABSOLUTE_PRIVATE_WRITABLE_DIRECTORY")

        lock_raw = env.get("BURN_UNLOCK_LOCK_PATH", "")
        lock_path = Path(lock_raw).expanduser() if lock_raw else None
        lock_ok = bool(lock_path and lock_path.is_absolute() and not lock_path.is_symlink()
                       and lock_path.parent == db_path.parent)
        add("storage.burn_lock_state", lock_ok, "BLOCKED", "BURN_UNLOCK_LOCK_PATH_MUST_BE_PRIVATE_DB_DATA_VOLUME")
        console_raw = env.get("CONSOLE_STATE_PATH", "")
        console_path = Path(console_raw).expanduser() if console_raw else None
        console_ok = bool(console_path and console_path.is_absolute() and not console_path.is_symlink()
                          and console_path.parent == db_path.parent)
        add("storage.console_state", console_ok, "BLOCKED", "CONSOLE_STATE_PATH_MUST_BE_PRIVATE_DB_DATA_VOLUME")

        backup_raw = env.get("NESS_BACKUP_DIR", "").strip()
        backup_dir = Path(backup_raw).expanduser() if backup_raw else None
        backup_dir_ok = False
        backup_device_ok = False
        if backup_dir is not None:
            try:
                resolved_backup = backup_dir.resolve(strict=True)
                resolved_root = root.resolve(strict=True)
                backup_dir_ok = (
                    backup_dir.is_absolute() and backup_dir.is_dir() and not _has_symlink_component(backup_dir)
                    and os.access(backup_dir, os.W_OK | os.X_OK)
                    and stat.S_IMODE(backup_dir.stat().st_mode) == 0o700
                    and resolved_backup != db_path.parent.resolve(strict=True)
                    and resolved_root not in (resolved_backup, *resolved_backup.parents)
                )
                if backup_dir_ok:
                    backup_device_ok = (
                        bool(backup_storage_validator(db_path.parent, backup_dir))
                        if callable(backup_storage_validator)
                        else backup_dir.stat().st_dev != db_path.parent.stat().st_dev
                    )
            except (OSError, RuntimeError):
                backup_dir_ok = False
                backup_device_ok = False
        add("backup.directory", backup_dir_ok, "BLOCKED", "ABSOLUTE_PRIVATE_BACKUP_DIRECTORY_OUTSIDE_SOURCE_AND_DATABASE_VOLUME_REQUIRED")
        add("backup.separate_storage", backup_device_ok, "BLOCKED", "BACKUP_DIRECTORY_MUST_BE_ON_A_DISTINCT_MOUNT_OR_STORAGE_DEVICE")
        backup_key = env.get("NESS_BACKUP_ENCRYPTION_KEY", "").strip()
        backup_key_ok = _b64url_32(backup_key)
        add("backup.encryption_key", backup_key_ok, "BLOCKED", "EXTERNAL_32_BYTE_BASE64URL_BACKUP_ENCRYPTION_KEY_REQUIRED")
        add("backup.scheduler", env.get("NESS_BACKUP_SCHEDULER_ENABLED") == "1", "BLOCKED", "AUTOMATED_DAILY_BACKUP_SCHEDULER_REQUIRED")

        offsite_remote = env.get("NESS_BACKUP_OFFSITE_REMOTE", "").strip()
        remote_ok = bool(re.fullmatch(r"[A-Za-z0-9_-]+:[A-Za-z0-9._/-]{1,512}", offsite_remote))
        remote_ok = remote_ok and ".." not in offsite_remote.split(":", 1)[1].split("/") and "//" not in offsite_remote
        rclone_config_raw = env.get("NESS_RCLONE_CONFIG", "").strip()
        rclone_config = Path(rclone_config_raw).expanduser() if rclone_config_raw else None
        rclone_config_ok = False
        if rclone_config is not None:
            try:
                rclone_config_ok = (
                    rclone_config.is_absolute() and rclone_config.is_file()
                    and not _has_symlink_component(rclone_config)
                    and stat.S_ISREG(rclone_config.stat().st_mode)
                    and stat.S_IMODE(rclone_config.stat().st_mode) == 0o600
                    and os.access(rclone_config, os.R_OK)
                )
            except OSError:
                rclone_config_ok = False
        add("backup.offsite_target", remote_ok, "BLOCKED", "RCLONE_REMOTE_TARGET_REQUIRED")
        add("backup.offsite_config", rclone_config_ok, "BLOCKED", "RCLONE_CONFIG_MUST_BE_ABSOLUTE_REGULAR_NON_SYMLINK_MODE_0600")
        add("backup.offsite_tool", dep("rclone"), "BLOCKED", "RCLONE_BINARY_REQUIRED_FOR_VERIFIED_OFFSITE_BACKUP")

    # Paid NESS Burn Developer API must never be advertised as purchasable
    # without stable HMAC peppers from the merged project dotenv and coherent caps.
    burn_api_enabled = _bool(env.get("BURN_API_ENABLED"), False)
    burn_api_pepper = env.get("BURN_API_KEY_PEPPER", "").strip()
    rate_limit_pepper = env.get("BURN_API_RATE_LIMIT_PEPPER", "").strip()
    sandbox_pepper = env.get("BURN_API_SANDBOX_PEPPER", "").strip()
    webhook_key = env.get("BURN_API_WEBHOOK_ENCRYPTION_KEY", "").strip()
    webhooks_enabled = _bool(env.get("BURN_API_WEBHOOKS_ENABLED"), False)
    sandbox_enabled = _bool(env.get("BURN_API_SANDBOX_ENABLED"), False)
    rate_limit_pepper_distinct = bool(rate_limit_pepper) and all(
        not secret or rate_limit_pepper.lower() != secret.lower()
        for secret in (burn_api_pepper, sandbox_pepper, webhook_key)
    )
    rate_limit_pepper_ok = (
        len(rate_limit_pepper.encode("utf-8")) >= 32 and rate_limit_pepper_distinct
    )
    rate_limiter_needed = burn_api_enabled or webhooks_enabled or sandbox_enabled
    add("burn_api.rate_limit_pepper", (not rate_limiter_needed) or rate_limit_pepper_ok,
        "BLOCKED", "BURN_API_RATE_LIMIT_PEPPER_MUST_BE_AT_LEAST_32_BYTES_AND_DISTINCT_WHEN_ANY_API_FEATURE_IS_ENABLED")
    add("burn_api.pepper", (not burn_api_enabled) or len(burn_api_pepper.encode("utf-8")) >= 32,
        "BLOCKED", "BURN_API_KEY_PEPPER_MUST_BE_AT_LEAST_32_BYTES_WHEN_API_ENABLED")
    try:
        burn_api_price = Decimal(env.get("BURN_API_MONTH_PRICE_USDT", "0").strip())
        burn_api_days = int(env.get("BURN_API_MONTH_DAYS", "30"))
        burn_api_max_drop_mb = int(env.get("BURN_API_MAX_DROP_MB", "1984"))
        burn_api_monthly_mb = int(env.get("BURN_API_MONTHLY_BYTES_MB", "102400"))
        upload_ceiling_mb = max(64, int(env.get("MAX_CONTENT_LENGTH_MB", "2048")))
        burn_api_numeric_ok = (
            burn_api_price.is_finite() and burn_api_price > 0 and burn_api_days == 30 and
            1 <= burn_api_max_drop_mb <= 51200 and
            burn_api_max_drop_mb + 1 <= upload_ceiling_mb and
            burn_api_monthly_mb >= burn_api_max_drop_mb
        )
    except (TypeError, ValueError, OverflowError, InvalidOperation):
        burn_api_numeric_ok = False
    add("burn_api.commercial_limits", (not burn_api_enabled) or burn_api_numeric_ok,
        "BLOCKED", "POSITIVE_PRICE_VALID_TERM_AND_UPLOAD_QUOTAS_WITHIN_HTTP_LIMIT_REQUIRED")

    # Shared gate used by the live catalogue, checkout route and feature audit.
    # This catches static wallet/explorer prerequisites before the customer is
    # allowed to create a payable intent.
    try:
        if str(root) not in sys.path:
            sys.path.insert(0, str(root))
        from burn_api_readiness import evaluate_burn_api_readiness
        try:
            burn_month_max = int(env.get("BURN_MAX_MB_MONTH", "51200"))
        except (TypeError, ValueError, OverflowError):
            burn_month_max = 0
        burn_gate = evaluate_burn_api_readiness(env, month_plan_max_size_mb=burn_month_max)
        burn_gate_ok = (not burn_api_enabled) or bool(burn_gate.get("ready"))
        burn_gate_detail = "BURN_API_SALES_INTENTIONALLY_CLOSED" if not burn_api_enabled else (
            "BURN_API_SALE_READINESS_OK" if burn_gate_ok else
            "BURN_API_SALE_NOT_READY:" + ",".join(burn_gate.get("blockers", []))
        )
    except Exception as exc:
        burn_gate_ok = not burn_api_enabled
        burn_gate_detail = "BURN_API_SHARED_READINESS_CHECK_FAILED_" + type(exc).__name__.upper()
    add("burn_api.sale_readiness", burn_gate_ok, "BLOCKED", burn_gate_detail)

    webhook_key = env.get("BURN_API_WEBHOOK_ENCRYPTION_KEY", "").strip()
    allowed_webhook_hosts = [item.strip().lower().rstrip(".") for item in env.get("BURN_API_WEBHOOK_ALLOWED_HOSTS", "").split(",") if item.strip()]
    webhook_key_ok = bool(re.fullmatch(r"[0-9a-fA-F]{64}", webhook_key))
    def _webhook_dns_hostname(host: str) -> bool:
        try:
            ipaddress.ip_address(host)
            return False
        except ValueError:
            return "*" not in host and _domain_ok(host)
    webhook_hosts_ok = bool(allowed_webhook_hosts) and all(
        _webhook_dns_hostname(host) for host in allowed_webhook_hosts
    ) and len(set(allowed_webhook_hosts)) == len(allowed_webhook_hosts)
    webhook_distinct_ok = ((not webhook_key or webhook_key.lower() != burn_api_pepper.lower())
                           and (not sandbox_pepper or webhook_key.lower() != sandbox_pepper.lower())
                           and (not webhook_key or webhook_key.lower() != rate_limit_pepper.lower()))
    webhook_config_ok = (webhook_key_ok and webhook_hosts_ok and webhook_distinct_ok)
    add("burn_api.webhooks_configuration", (not webhooks_enabled) or webhook_config_ok,
        "BLOCKED", "WEBHOOKS_REQUIRE_A_SEPARATE_32_BYTE_HEX_KEY_AND_EXACT_PUBLIC_HOST_ALLOWLIST")

    sandbox_pepper_ok = len(sandbox_pepper.encode("utf-8")) >= 32
    sandbox_distinct_ok = (
        sandbox_pepper != burn_api_pepper and
        sandbox_pepper.lower() != webhook_key.lower() and
        sandbox_pepper.lower() != rate_limit_pepper.lower()
    )
    add("burn_api.sandbox_configuration", (not sandbox_enabled) or (sandbox_pepper_ok and sandbox_distinct_ok),
        "BLOCKED", "SANDBOX_REQUIRES_A_SEPARATE_PEPPER_OF_AT_LEAST_32_BYTES")

    xpub_ok, xpub_detail = xpub_validator(env) if callable(xpub_validator) else _xpub_status(env, root)
    add("payments.account_xpub", bool(xpub_ok), "BLOCKED", xpub_detail)

    node_url = env.get("NCH_NODE_URL", "").strip()
    explorers = [item.strip() for item in env.get("NESS_EXPLORER_URLS", "").split(",") if item.strip()]
    if node_url:
        chain_endpoint_ok = _https_origin_ok(node_url.rstrip("/"))
        chain_endpoint_detail = "HTTPS_DIRECT_FIBER_NODE_ORIGIN_REQUIRED"
    else:
        chain_endpoint_ok = bool(explorers) and all(_https_origin_ok(item.rstrip("/")) for item in explorers)
        chain_endpoint_detail = "HTTPS_EXPLORER_ORIGINS_REQUIRED_WHEN_NCH_NODE_URL_IS_EMPTY"
    add("payments.chain_endpoint_https", chain_endpoint_ok, "BLOCKED", chain_endpoint_detail)

    requested_identity_mode = env.get("NCH_PAYMENT_CHAIN_IDENTITY_MODE", "source-bound").strip().lower() or "source-bound"
    # Runtime policy is unconditionally source-bound. A historical strict-
    # genesis value in an old dotenv is reported as a migration notice, never
    # allowed to reinstate static identity rejection during payment checkout.
    add("payments.chain_identity_mode", True, "BLOCKED",
        "SOURCE_BOUND_ENFORCED" if requested_identity_mode == "source-bound" else "LEGACY_CHAIN_IDENTITY_OVERRIDE_IGNORED_SOURCE_BOUND_ENFORCED")
    add("payments.chain_source_bound_verification", chain_endpoint_ok,
        "BLOCKED", "SOURCE_BOUND_MODE_REQUIRES_CONFIGURED_FIBER_NODE_OR_PUBLIC_EXPLORER")

    # XBTS dynamic pricing is an application launch dependency, not an
    # institutional-market-liquidity gate. Bootstrap may permit one identified
    # buyer on a small catalogue item; a live probe must still prove current
    # block freshness and a complete direct bid walk before a payment intent.
    xbts_enabled = _bool(env.get("NESS_XBTS_ORACLE_ENABLED"), False)
    xbts_activation = _bool(env.get("NESS_XBTS_PRICING_ACTIVATION_CONFIRMED"), False)
    bootstrap_enabled = _bool(env.get("NESS_XBTS_LAUNCH_BOOTSTRAP_ENABLED"), False)
    try:
        bootstrap_cap = float(env.get("NESS_XBTS_LAUNCH_MAX_CATALOG_USDT", "20"))
        bootstrap_share = float(env.get("NESS_XBTS_LAUNCH_MAX_MAKER_SHARE_PERCENT", "100"))
        xbts_limits_ok = 0 < bootstrap_cap <= 20 and 0 < bootstrap_share <= 100
    except (TypeError, ValueError, OverflowError):
        xbts_limits_ok = False
    dynamic_pricing_ready = xbts_enabled and xbts_activation and bootstrap_enabled and xbts_limits_ok
    add("economy.xbts_dynamic_pricing", dynamic_pricing_ready, "DEGRADED",
        "ENABLE_XBTS_ORACLE_PRICING_ACTIVATION_AND_VALID_LAUNCH_BOOTSTRAP_LIMITS; LIVE_BOOK_PROBE_REQUIRED")

    # Paid IP Privacy must never qualify from the legacy single-Coturn URL
    # variables. It requires the reciprocal crossed topology and a separate
    # operator attestation after the static deployment audit and live checks.
    crossed_routes_ok = _crossed_privacy_routes_ready(env)
    cross_relay_attested = _bool(env.get("NESS_VOIP_PRIVACY_CROSS_RELAY_CONFIRMED"), False)
    turn_guardrails_attested = _bool(env.get("NESS_VOIP_TURN_RELAY_GUARDRAILS_CONFIRMED"), False)
    turn_ok = crossed_routes_ok and cross_relay_attested
    relay_ip_ok = crossed_routes_ok
    add("voip.turn_relay", turn_ok and turn_guardrails_attested, "DEGRADED",
        "RECIPROCAL_CROSSED_TURN_ROUTES_AND_LIVE_OPERATOR_GUARDRAIL_ATTESTATION_REQUIRED")

    ipmask_enabled = _bool(env.get("NESS_VOIP_IP_MASKING_ENABLED"), False)
    if ipmask_enabled:
        try:
            ipmask_price = float(env.get("NESS_VOIP_IP_MASKING_SUBSCRIPTION_PRICE_USDT", "1.50"))
            ipmask_duration_ok = env.get("NESS_VOIP_IP_MASKING_SUBSCRIPTION_DAYS", "30") == "30"
            ipmask_commercial_ok = (0 < ipmask_price <= 1000 and ipmask_duration_ok
                and _bool(env.get("NESS_VOIP_IP_MASKING_SUBSCRIPTION_SALES_ENABLED"), False)
                and _bool(env.get("NESS_VOIP_IP_MASKING_SUBSCRIPTION_PAYMENT_BINDING_CONFIRMED"), False)
                and env.get("NESS_VOIP_IP_MASKING_CREDIT_SECONDS_PER_MINUTE", "0") == "0")
        except (TypeError, ValueError, OverflowError):
            ipmask_commercial_ok = False
        try:
            turn_ttl = int(env.get("NESS_VOIP_TURN_CREDENTIAL_TTL_SEC", "3600"))
            turn_renew = int(env.get("NESS_VOIP_TURN_CREDENTIAL_RENEW_BEFORE_SEC", "180"))
            turn_credential_policy_ok = (
                600 <= turn_ttl <= 86400 and 30 <= turn_renew <= min(900, turn_ttl // 2)
            )
        except (TypeError, ValueError, OverflowError):
            turn_credential_policy_ok = False
        ipmask_ready = (ipmask_commercial_ok and turn_ok and relay_ip_ok
                        and turn_guardrails_attested and turn_credential_policy_ok
                        and dynamic_pricing_ready)
        add("voip.ip_masking_monthly_subscription", ipmask_ready, "DEGRADED",
            "NCH_CATALOG_PAYMENT_BINDING_XBTS_AND_TWO_OPERATOR_CROSSED_TURN_QUALIFICATION_REQUIRED")
    else:
        checks.append({"code": "voip.ip_masking_monthly_subscription", "status": "SKIPPED", "detail": "IP_MASKING_DISABLED"})

    group_enabled = _bool(env.get("NESS_VOIP_GROUP_CALLS_ENABLED"), False)
    group_sales = _bool(env.get("NESS_VOIP_GROUP_SUBSCRIPTION_SALES_ENABLED"), False)
    group_media_ready = False
    if group_enabled or group_sales:
        try:
            if str(root) not in sys.path:
                sys.path.insert(0, str(root))
            from ness_voice_sfu import release_ready
            group_media_ready = bool(release_ready())
        except Exception:
            group_media_ready = False
        group_gates = (group_enabled and group_sales
                       and _bool(env.get("NESS_VOIP_GROUP_SUBSCRIPTION_PAYMENT_BINDING_CONFIRMED"), False)
                       and group_media_ready and dynamic_pricing_ready)
        add("voip.group_calls_production", group_gates, "BLOCKED",
            "GROUP_MEDIA_REQUIRES_PINNED_SFU_IMAGE_LOCAL_SDK_TOKEN_REVOCATION_AND_PAYMENT_BINDING")
    else:
        checks.append({"code": "voip.group_calls_production", "status": "SKIPPED", "detail": "GROUP_CALL_MEDIA_AND_SALES_ARE_EXPLICITLY_DISABLED_PENDING_SFU_RELEASE_QUALIFICATION"})

    android_ids = [x.strip() for x in env.get("NESS_NATIVE_ANDROID_APP_IDS", "").split(",") if x.strip()]
    ios_ids = [x.strip() for x in env.get("NESS_NATIVE_IOS_APP_IDS", "").split(",") if x.strip()]

    native_token_key_ok = _b64url_32(env.get("NESS_NATIVE_SUITE_PUSH_STORAGE_KEY", ""))
    add("native_push.token_encryption_key", native_token_key_ok, "DEGRADED", "DEDICATED_32_BYTE_NATIVE_SUITE_TOKEN_KEY_REQUIRED")

    fcm_project = env.get("NESS_FCM_PROJECT_ID", "").strip()
    google_credential_path = env.get("GOOGLE_APPLICATION_CREDENTIALS", "").strip()
    google_credential_ok = False
    if google_credential_path:
        credential_file = Path(google_credential_path).expanduser()
        try:
            if (credential_file.is_absolute() and credential_file.is_file() and not credential_file.is_symlink()
                    and os.access(credential_file, os.R_OK) and (credential_file.stat().st_mode & 0o077) == 0):
                import json
                from cryptography.hazmat.primitives import serialization
                from cryptography.hazmat.primitives.asymmetric import rsa
                credential = json.loads(credential_file.read_text(encoding="utf-8"))
                if (isinstance(credential, dict) and credential.get("type") == "service_account"
                        and credential.get("project_id") == fcm_project
                        and str(credential.get("client_email", "")).endswith(".iam.gserviceaccount.com")
                        and str(credential.get("token_uri", "")).startswith("https://")):
                    private = serialization.load_pem_private_key(
                        str(credential.get("private_key", "")).encode("utf-8"), password=None
                    )
                    google_credential_ok = isinstance(private, rsa.RSAPrivateKey) and private.key_size >= 2048
        except Exception:
            google_credential_ok = False
    workload_identity = env.get("NESS_GCP_WORKLOAD_IDENTITY") == "1"
    valid_android_ids = bool(android_ids) and all(
        re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+", item) for item in android_ids
    )
    fcm_ok = bool(valid_android_ids and re.fullmatch(r"[a-z][a-z0-9-]{4,28}[a-z0-9]", fcm_project)
                  and dep("google.auth") and (google_credential_ok or workload_identity)
                  and native_token_key_ok)
    add("native_push.fcm", fcm_ok, "DEGRADED", "FCM_PROJECT_ADC_AND_NATIVE_TOKEN_KEY_REQUIRED" if android_ids else "ANDROID_NATIVE_PUSH_NOT_ENABLED")

    apns_key = Path(env.get("NESS_APNS_AUTH_KEY_PATH", "")).expanduser() if env.get("NESS_APNS_AUTH_KEY_PATH") else None
    apns_key_ok = False
    if apns_key is not None:
        try:
            apns_key_ok = (apns_key.is_absolute() and apns_key.is_file() and not apns_key.is_symlink()
                           and os.access(apns_key, os.R_OK) and (apns_key.stat().st_mode & 0o077) == 0)
            if apns_key_ok:
                from cryptography.hazmat.primitives import serialization
                from cryptography.hazmat.primitives.asymmetric import ec
                private = serialization.load_pem_private_key(apns_key.read_bytes(), password=None)
                apns_key_ok = isinstance(private, ec.EllipticCurvePrivateKey) and isinstance(private.curve, ec.SECP256R1)
        except Exception:
            apns_key_ok = False
    valid_ios_ids = bool(ios_ids) and all(
        re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*(?:\.[A-Za-z][A-Za-z0-9_-]*)+", item) for item in ios_ids
    )
    apns_ids_ok = valid_ios_ids and bool(env.get("NESS_APNS_ALERT_TOPIC")) and env.get("NESS_APNS_ALERT_TOPIC") in ios_ids
    key_id_ok = bool(re.fullmatch(r"[A-Za-z0-9]{10}", env.get("NESS_APNS_KEY_ID", "")))
    team_id_ok = bool(re.fullmatch(r"[A-Za-z0-9]{10}", env.get("NESS_APNS_TEAM_ID", "")))
    apns_ok = bool(ios_ids and apns_key_ok and key_id_ok and team_id_ok and apns_ids_ok and dep("httpx") and native_token_key_ok)
    add("native_push.apns", apns_ok, "DEGRADED", "APNS_P256_KEY_TEAM_TOPIC_HTTP2_AND_NATIVE_TOKEN_KEY_REQUIRED" if ios_ids else "IOS_NATIVE_PUSH_NOT_ENABLED")

    # Browser/Voice Web Push is a separate transport; never silently advertise it
    # as available when its VAPID pair or subscription-encryption key is absent.
    vapid_private_path = env.get("NESS_VOIP_VAPID_PRIVATE_KEY", "").strip()
    vapid_public = env.get("NESS_VOIP_VAPID_PUBLIC_KEY", "").strip()
    vapid_subject = env.get("NESS_VOIP_VAPID_SUBJECT", "").strip()
    vapid_material_present = any((vapid_private_path, vapid_public, env.get("NESS_VOIP_PUSH_STORAGE_KEY", "").strip()))
    vapid_configured = webpush_requested and vapid_material_present
    vapid_ok = False
    if (vapid_private_path and vapid_public and vapid_subject.startswith("mailto:")
            and "@" in vapid_subject[7:] and not vapid_subject.endswith(".invalid")):
        private_path = Path(vapid_private_path).expanduser()
        try:
            if (private_path.is_absolute() and private_path.is_file() and not private_path.is_symlink()
                    and os.access(private_path, os.R_OK) and (private_path.stat().st_mode & 0o077) == 0):
                import base64
                from cryptography.hazmat.primitives import serialization
                from cryptography.hazmat.primitives.asymmetric import ec
                encoded = vapid_public.strip()
                public_raw = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
                private = serialization.load_pem_private_key(private_path.read_bytes(), password=None)
                if isinstance(private, ec.EllipticCurvePrivateKey) and isinstance(private.curve, ec.SECP256R1):
                    numbers = private.public_key().public_numbers()
                    expected = b"\x04" + numbers.x.to_bytes(32, "big") + numbers.y.to_bytes(32, "big")
                    vapid_ok = public_raw == expected and _b64url_32(env.get("NESS_VOIP_PUSH_STORAGE_KEY", "")) and webpush_dep_ready
        except Exception:
            vapid_ok = False
    if vapid_configured:
        add("push.vapid", vapid_ok, "DEGRADED", "MATCHING_VAPID_P256_PAIR_SUBSCRIPTION_KEY_AND_PYWEBPUSH_REQUIRED")
    else:
        checks.append({"code": "push.vapid", "status": "SKIPPED", "detail": "BROWSER_WEB_PUSH_DISABLED_OR_NOT_CONFIGURED"})

    blockers = [c for c in checks if c["status"] == "BLOCKED"]
    degraded = [c for c in checks if c["status"] == "DEGRADED"]
    return {
        "schema_version": 1,
        "project": "NESS SUITE",
        "profile": "production",
        "status": "BLOCKED" if blockers else "DEGRADED" if degraded else "READY",
        "ready": not blockers,
        "full_suite_ready": not blockers and not degraded,
        "blocker_count": len(blockers),
        "degraded_count": len(degraded),
        "checks": checks,
        "scope": "Local configuration and dependency preflight only; no live DNS, TLS, chain, SMTP delivery, provider send, or physical native-device qualification is asserted.",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Fail-closed NESS SUITE production preflight")
    parser.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    args = parser.parse_args()
    report = evaluate()
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(f"NESS SUITE production preflight: {report['status']}")
        for item in report["checks"]:
            print(f"{item['status']:8} {item['code']}: {item['detail']}")
        print(f"Blockers: {report['blocker_count']} | Degraded features: {report['degraded_count']}")
    return 0 if report["ready"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
