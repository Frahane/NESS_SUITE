#!/usr/bin/env python3
"""Read-only NESS Voice / Coturn deployment configuration audit.

This checks static configuration consistency only. It does not connect to a TURN
server, verify the public firewall/NAT, or prove that a live Coturn process has
loaded the inspected file.
"""
from __future__ import annotations

import argparse
import ipaddress
import os
import re
import shlex
import sys
from pathlib import Path
from urllib.parse import urlparse


def parse_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        raise FileNotFoundError(f"Environment file not found: {path}")
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            continue
        value = value.strip()
        if value.startswith(("'", '"')):
            try:
                parsed = shlex.split(value, comments=False, posix=True)
                value = parsed[0] if parsed else ""
            except ValueError as exc:
                raise ValueError(f"Malformed quoted value at {path}:{number}") from exc
        else:
            value = re.split(r"\s+#", value, maxsplit=1)[0].strip()
        values[key] = value
    return values


def parse_turn_conf(path: Path) -> dict[str, list[str]]:
    if not path.is_file():
        raise FileNotFoundError(f"Coturn configuration not found: {path}")
    values: dict[str, list[str]] = {}
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "#" in line:
            line = line.split("#", 1)[0].strip()
        if not line:
            continue
        if "=" in line:
            key, value = line.split("=", 1)
            values.setdefault(key.strip(), []).append(value.strip())
        else:
            values.setdefault(line, []).append("")
    return values


def _single(conf: dict[str, list[str]], key: str) -> str:
    values = conf.get(key, [])
    return values[-1].strip() if values else ""


def _flag_enabled(conf: dict[str, list[str]], key: str) -> bool:
    # Coturn options may be repeated in a file or through included snippets.
    # Match the effective last declaration rather than accepting an earlier
    # enabled flag when the operator explicitly disables it later.
    values = conf.get(key, [])
    if not values:
        return False
    return values[-1].strip().lower() in ("", "1", "true", "yes", "on")


def _parse_int(value: str, default: int = 0) -> int:
    try:
        return int(value, 10)
    except (TypeError, ValueError):
        return default


def _turn_urls(raw: str) -> tuple[list[str], bool]:
    valid: list[str] = []
    requires_tls = False
    for item in raw.split(","):
        value = item.strip()
        match = re.match(r"^(turn|turns):(.+)$", value, re.IGNORECASE)
        if not match:
            continue
        authority_query = match.group(2).split("?", 1)
        authority = authority_query[0]
        query = authority_query[1].lower() if len(authority_query) > 1 else ""
        try:
            parsed = urlparse("//" + authority)
            if (not parsed.hostname or parsed.port is None or not 1 <= parsed.port <= 65535
                    or parsed.username or parsed.password or parsed.path or parsed.fragment):
                continue
        except ValueError:
            continue
        scheme = match.group(1).lower()
        if query and query not in ("transport=udp", "transport=tcp"):
            continue
        if scheme == "turns" and query == "transport=udp":
            continue
        if value not in valid:
            valid.append(value)
        requires_tls = requires_tls or scheme == "turns"
    return valid[:4], requires_tls


def audit(env: dict[str, str], conf: dict[str, list[str]], *, base_dir: Path) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []

    def require(condition: bool, message: str) -> None:
        if not condition:
            errors.append(message)

    urls, needs_tls = _turn_urls(env.get("NESS_VOIP_TURN_URLS", ""))
    require(bool(urls), "NESS_VOIP_TURN_URLS must contain at least one valid turn:/turns: URL.")
    require(len(env.get("NESS_VOIP_TURN_SECRET", "").encode("utf-8")) >= 32,
            "NESS_VOIP_TURN_SECRET must contain at least 32 UTF-8 bytes.")
    relay_ip_values = env.get("NESS_VOIP_TURN_RELAY_IPS", "")
    relay_ips: set[str] = set()
    if not relay_ip_values or len(relay_ip_values) > 2048:
        errors.append("NESS_VOIP_TURN_RELAY_IPS must pin 1-16 public relay IP literals.")
    else:
        for item in relay_ip_values.split(","):
            try:
                address = ipaddress.ip_address(item.strip())
            except ValueError:
                errors.append(f"Invalid relay IP literal in NESS_VOIP_TURN_RELAY_IPS: {item.strip()!r}")
                continue
            if not address.is_global:
                errors.append(f"Relay IP is not globally routable: {address.compressed}")
            relay_ips.add(address.compressed)
        require(1 <= len(relay_ips) <= 16, "NESS_VOIP_TURN_RELAY_IPS must contain 1-16 unique public IPs.")

    try:
        ttl = int(env.get("NESS_VOIP_TURN_CREDENTIAL_TTL_SEC", "3600"))
        renew = int(env.get("NESS_VOIP_TURN_CREDENTIAL_RENEW_BEFORE_SEC", "180"))
        require(600 <= ttl <= 86400, "TURN credential TTL must be in [600, 86400] seconds.")
        require(30 <= renew <= min(900, ttl // 2), "TURN renewal window must be 30..min(900, TTL/2) seconds.")
    except ValueError:
        errors.append("TURN credential TTL and renewal window must be decimal integers.")

    enabled = env.get("NESS_VOIP_IP_MASKING_ENABLED", "0").strip().lower() in ("1", "true", "yes", "on")
    subscription_sales = env.get("NESS_VOIP_IP_MASKING_SUBSCRIPTION_SALES_ENABLED", "0").strip().lower() in ("1", "true", "yes", "on")
    payment_binding = env.get("NESS_VOIP_IP_MASKING_SUBSCRIPTION_PAYMENT_BINDING_CONFIRMED", "0").strip().lower() in ("1", "true", "yes", "on")
    if enabled:
        try:
            monthly_price = float(env.get("NESS_VOIP_IP_MASKING_SUBSCRIPTION_PRICE_USDT", "1.50"))
        except (TypeError, ValueError):
            monthly_price = 0.0
        require(0 < monthly_price <= 1000,
                "Enabled IP masking requires a valid positive monthly USDT catalogue price.")
        require(env.get("NESS_VOIP_IP_MASKING_SUBSCRIPTION_DAYS", "30").strip() == "30",
                "IP-masking subscription duration must be exactly 30 days in this release.")
        require(env.get("NESS_VOIP_TURN_RELAY_GUARDRAILS_CONFIRMED", "0").strip().lower() in ("1", "true", "yes", "on"),
                "Paid IP masking is enabled but TURN relay guardrails are not operator-confirmed.")
        require(subscription_sales and payment_binding,
                "Monthly IP-masking sales require the subscription-sales and payment-binding gates.")
        if _parse_int(env.get("NESS_VOIP_IP_MASKING_CREDIT_SECONDS_PER_MINUTE", "0")) != 0:
            errors.append("Monthly IP masking must not consume per-minute Voice wallet credits; set NESS_VOIP_IP_MASKING_CREDIT_SECONDS_PER_MINUTE=0.")

    secret = _single(conf, "static-auth-secret")
    require(bool(_single(conf, "realm")), "Coturn realm must be explicitly configured for TURN REST authentication.")
    require(not conf.get("allowed-peer-ip"), "Coturn allowed-peer-ip exceptions are forbidden in the NESS public relay profile because they can override denied-peer-ip rules.")
    require(_flag_enabled(conf, "no-sslv3"), "Coturn must disable SSLv3.")
    require(_flag_enabled(conf, "no-tlsv1"), "Coturn must disable TLS 1.0.")
    require(_flag_enabled(conf, "no-tlsv1_1"), "Coturn must disable TLS 1.1.")
    require(_flag_enabled(conf, "use-auth-secret"), "Coturn must enable use-auth-secret.")
    require(bool(secret) and secret == env.get("NESS_VOIP_TURN_SECRET", ""),
            "Coturn static-auth-secret must exactly match NESS_VOIP_TURN_SECRET.")
    require(_flag_enabled(conf, "fingerprint"), "Coturn fingerprint must be enabled.")
    require(_flag_enabled(conf, "no-loopback-peers"), "Coturn must reject loopback peer destinations.")
    require(_flag_enabled(conf, "no-multicast-peers"), "Coturn must reject multicast peer destinations.")
    require(_flag_enabled(conf, "no-cli"), "Coturn remote CLI must be disabled.")
    denied_ranges = {value.replace(" ", "") for value in conf.get("denied-peer-ip", [])}
    required_denied_ranges = {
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
    }
    for denied_range in sorted(required_denied_ranges - denied_ranges):
        errors.append(f"Coturn must deny peer range {denied_range} to block private/internal network pivots.")

    min_port = _parse_int(_single(conf, "min-port"))
    max_port = _parse_int(_single(conf, "max-port"))
    require(49152 <= min_port <= max_port <= 65535,
            "Coturn relay port range must be bounded within 49152..65535.")
    require(_parse_int(_single(conf, "user-quota")) >= 2,
            "Coturn user-quota must allow at least two allocations for ICE restart overlap.")
    require(_parse_int(_single(conf, "total-quota")) >= 2,
            "Coturn total-quota must allow at least both peers in one 1:1 call.")
    require(_parse_int(_single(conf, "max-bps")) >= 16000,
            "Coturn max-bps must be at least 16000 bytes/second for the configured audio policy.")
    require(_parse_int(_single(conf, "bps-capacity")) >= max(16000, _parse_int(_single(conf, "max-bps"))),
            "Coturn bps-capacity must be >= 16000 and >= max-bps.")

    external_values = conf.get("external-ip", [])
    relay_values = conf.get("relay-ip", [])
    if external_values:
        for mapping in external_values:
            for entry in mapping.split(","):
                public_part = entry.split("/", 1)[0].strip()
                try:
                    public_ip = ipaddress.ip_address(public_part)
                except ValueError:
                    errors.append(f"Coturn external-ip contains an invalid public IP: {public_part!r}")
                    continue
                require(public_ip.is_global, f"Coturn external-ip is not public: {public_part}")
                require(public_ip.compressed in relay_ips,
                        f"Coturn external-ip {public_ip.compressed} is absent from NESS_VOIP_TURN_RELAY_IPS.")
    else:
        require(bool(relay_values), "Coturn relay-ip must be explicitly configured.")
        for relay_value in relay_values:
            for entry in relay_value.split(","):
                try:
                    relay_ip = ipaddress.ip_address(entry.strip())
                except ValueError:
                    errors.append(f"Coturn relay-ip must be an IP literal: {entry.strip()!r}")
                    continue
                require(relay_ip.is_global, "Without external-ip/NAT mapping, Coturn relay-ip must be public.")
                require(relay_ip.compressed in relay_ips,
                        f"Coturn relay-ip {relay_ip.compressed} is absent from NESS_VOIP_TURN_RELAY_IPS.")

    if needs_tls:
        tls_port = _parse_int(_single(conf, "tls-listening-port"))
        cert_path = Path(_single(conf, "cert"))
        key_path = Path(_single(conf, "pkey"))
        require(1 <= tls_port <= 65535, "A turns: URL is configured but Coturn tls-listening-port is absent/invalid.")
        require(bool(_single(conf, "cert")) and bool(_single(conf, "pkey")),
                "A turns: URL requires Coturn cert and pkey settings.")
        if _single(conf, "cert"):
            require((base_dir / cert_path).exists() if not cert_path.is_absolute() else cert_path.exists(),
                    "Coturn TLS certificate path does not exist on this machine.")
        if _single(conf, "pkey"):
            require((base_dir / key_path).exists() if not key_path.is_absolute() else key_path.exists(),
                    "Coturn TLS private-key path does not exist on this machine.")

    if "listening-port" in conf:
        require(1 <= _parse_int(_single(conf, "listening-port")) <= 65535,
                "Coturn listening-port is invalid.")
    else:
        errors.append("Coturn listening-port is not configured.")

    if not enabled:
        warnings.append("NESS_VOIP_IP_MASKING_ENABLED is off; this is safe for staging but paid relay calls will not be available.")
    if needs_tls is False:
        warnings.append("No turns: URL is configured. TURN UDP/TCP may work, but browser-to-TURN transport is not TLS-protected.")
    warnings.append("Static audit only: it does not test live DNS, NAT mapping, UDP reachability, TLS handshake, Coturn runtime flags, quotas, or real candidate-pair selection.")
    return errors, warnings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", default=".env", help="NESS SUITE dotenv file (default: .env)")
    parser.add_argument("--turnserver-conf", default="/etc/turnserver.conf", help="Coturn config file")
    args = parser.parse_args(argv)
    env_path = Path(args.env_file).expanduser().resolve()
    conf_path = Path(args.turnserver_conf).expanduser().resolve()
    try:
        # Match the application config path: dotenv first, exported process
        # environment wins, protected secrets can fill/replace blank dotenv values.
        from private_env import load_application_environment
        env = dict(os.environ)
        load_application_environment(env_path, environ=env)
        conf = parse_turn_conf(conf_path)
        errors, warnings = audit(env, conf, base_dir=conf_path.parent)
    except (OSError, ValueError) as exc:
        print(f"FATAL | {exc}")
        return 2
    print("MODE | READ ONLY — no network calls, no file writes, no service restart")
    print(f"ENV | {env_path}")
    print(f"COTURN | {conf_path}")
    print(f"TURN URLS | {len(_turn_urls(env.get('NESS_VOIP_TURN_URLS', ''))[0])} valid")
    try:
        relay_count = len({ipaddress.ip_address(item.strip()).compressed for item in env.get("NESS_VOIP_TURN_RELAY_IPS", "").split(",") if item.strip()})
    except ValueError:
        relay_count = 0
    print(f"RELAY IP ALLOWLIST | {relay_count} configured (values hidden)")
    print(f"CREDENTIAL SECRET | {'configured' if len(env.get('NESS_VOIP_TURN_SECRET', '').encode()) >= 32 else 'missing/too short'} (value hidden)")
    for warning in warnings:
        print(f"WARN | {warning}")
    for error in errors:
        print(f"FAIL | {error}")
    if errors:
        print(f"SUMMARY | BLOCKED | failed_checks={len(errors)}")
        return 1
    print("SUMMARY | STATIC CONFIGURATION PASS — live TURN tests are still required")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
