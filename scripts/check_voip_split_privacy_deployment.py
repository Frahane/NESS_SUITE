#!/usr/bin/env python3
"""Read-only static audit of both sides of NESS Voice crossed IP Privacy.

This checks the private application environment, two ingress/egress bridge
pairs, public certificate metadata, Coturn configs and reciprocal route/secret/IP
bindings. Private keys are never read or copied into this audit workspace; each
local bridge validates its own key pair and file permissions at startup. This
static audit does not contact VPSs, inspect firewalls or prove operator
independence. Never prints secrets, private-key contents or IP values.
"""
from __future__ import annotations

import argparse
import datetime as dt
import ipaddress
import json
import os
import re
import shlex
import ssl
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse


def parse_env(path: Path) -> dict[str, str]:
    """Parse simple KEY=value relay env files (no shell expansion)."""
    values: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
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
                pieces = shlex.split(value, comments=False, posix=True)
                value = pieces[0] if pieces else ""
            except ValueError:
                value = ""
        else:
            value = re.split(r"\s+#", value, maxsplit=1)[0].strip()
        values[key] = value
    return values


def parse_turn_conf(path: Path) -> dict[str, list[str]]:
    values: dict[str, list[str]] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        if "=" in line:
            key, value = line.split("=", 1)
            values.setdefault(key.strip(), []).append(value.strip())
        else:
            values.setdefault(line, []).append("")
    return values


def last(conf: dict[str, list[str]], key: str, default: str = "") -> str:
    values = conf.get(key, [])
    return values[-1] if values else default


def has_flag(conf: dict[str, list[str]], key: str) -> bool:
    values = conf.get(key, [])
    return bool(values and values[-1].strip().lower() in ("", "1", "true", "yes", "on"))


def enabled(env: dict[str, str], key: str) -> bool:
    return env.get(key, "0").strip().lower() in ("1", "true", "yes", "on")


def _resolve_file(raw: str, base_dir: Path) -> Path | None:
    if not raw:
        return None
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        candidate = base_dir / candidate
    if candidate.is_symlink():
        return None
    try:
        return candidate.resolve(strict=True)
    except OSError:
        return None


def _cert_info(path: Path) -> dict:
    decoded = ssl._ssl._test_decode_cert(str(path))  # type: ignore[attr-defined]
    before = dt.datetime.strptime(decoded["notBefore"], "%b %d %H:%M:%S %Y %Z").replace(tzinfo=dt.timezone.utc)
    after = dt.datetime.strptime(decoded["notAfter"], "%b %d %H:%M:%S %Y %Z").replace(tzinfo=dt.timezone.utc)
    common_names = [value for group in decoded.get("subject", ()) for key, value in group if key == "commonName"]
    dns_names = {value.lower() for kind, value in decoded.get("subjectAltName", ()) if kind == "DNS"}
    return {"cn": common_names[0] if common_names else "", "dns": dns_names, "before": before, "after": after}


def _check_cert_and_key(cert_raw: str, key_raw: str, base: Path, errors: list[str], label: str) -> Path | None:
    """Validate the public certificate here; never copy/read partner private keys.

    The corresponding bridge/Coturn process validates its own key pair and
    permissions at startup on its operator host. This audit workspace needs
    only public leaf certificates and public CA certificates.
    """
    cert = _resolve_file(cert_raw, base)
    if cert is None:
        errors.append(f"{label}: public certificate file is not readable in the audit workspace.")
        return None
    if not key_raw.strip():
        errors.append(f"{label}: private-key path is not configured on its operator host.")
    try:
        info = _cert_info(cert)
        now = dt.datetime.now(dt.timezone.utc)
        if not (info["before"] <= now < info["after"]):
            errors.append(f"{label}: certificate is not currently valid.")
    except (OSError, ssl.SSLError, ValueError, KeyError):
        errors.append(f"{label}: public certificate could not be parsed.")
    return cert


def _verify_chain(cert: Path, ca: Path, purpose: str) -> bool:
    openssl = shutil_which("openssl")
    if not openssl:
        return False
    result = subprocess.run(
        [openssl, "verify", "-purpose", purpose, "-CAfile", str(ca), str(cert)],
        capture_output=True, text=True, timeout=10, check=False,
    )
    return result.returncode == 0


def shutil_which(name: str) -> str | None:
    # Avoid a third-party dependency; PATH lookup is sufficient for OpenSSL.
    for directory in os.environ.get("PATH", "").split(os.pathsep):
        candidate = Path(directory) / name
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def _turn_url_hosts(raw_urls: object) -> set[str]:
    if not isinstance(raw_urls, list) or not raw_urls:
        return set()
    hosts: set[str] = set()
    for raw in raw_urls:
        if not isinstance(raw, str):
            return set()
        match = re.fullmatch(r"turns:(.+)", raw.strip(), re.IGNORECASE)
        if not match:
            return set()
        authority, sep, query = match.group(1).partition("?")
        if query.lower() != "transport=tcp" or not sep:
            return set()
        try:
            parsed = urlparse("//" + authority)
            if (not parsed.hostname or parsed.port != 5349 or parsed.username or parsed.password
                    or parsed.path or parsed.fragment):
                return set()
            hosts.add(parsed.hostname.lower())
        except ValueError:
            return set()
    return hosts


def _public_ips(raw_values: object) -> set[str]:
    if not isinstance(raw_values, list) or not raw_values:
        return set()
    result: set[str] = set()
    for raw in raw_values:
        if not isinstance(raw, str) or "%" in raw:
            return set()
        try:
            value = ipaddress.ip_address(raw.strip())
        except ValueError:
            return set()
        if not value.is_global:
            return set()
        result.add(value.compressed)
    return result if len(result) == len(raw_values) else set()


def _coturn_public_ips(conf: dict[str, list[str]]) -> set[str]:
    result: set[str] = set()
    for raw in conf.get("relay-ip", []):
        try:
            ip = ipaddress.ip_address(raw.strip())
        except ValueError:
            return set()
        if not ip.is_global:
            return set()
        result.add(ip.compressed)
    for raw in conf.get("external-ip", []):
        public = raw.split("/", 1)[0].strip()
        try:
            ip = ipaddress.ip_address(public)
        except ValueError:
            return set()
        if not ip.is_global:
            return set()
        result.add(ip.compressed)
    return result


def _coturn_exact_peer_ips(conf: dict[str, list[str]], key: str) -> set[str]:
    """Accept only exact public IP literals; no ranges, CIDRs or hostnames."""
    raw_values = conf.get(key, [])
    if not raw_values:
        return set()
    result: set[str] = set()
    for raw in raw_values:
        if not isinstance(raw, str) or not raw.strip() or "%" in raw:
            return set()
        try:
            value = ipaddress.ip_address(raw.strip())
        except ValueError:
            return set()
        if not value.is_global or value.compressed in result:
            return set()
        result.add(value.compressed)
    return result


def _coturn_has_full_family_deny(conf: dict[str, list[str]], version: int) -> bool:
    """Require a full-family IP-IP deny range, not a partial RFC1918 list."""
    for raw in conf.get("denied-peer-ip", []):
        if not isinstance(raw, str) or raw.count("-") != 1:
            continue
        first, last_ip = (part.strip() for part in raw.split("-", 1))
        try:
            start, end = ipaddress.ip_address(first), ipaddress.ip_address(last_ip)
        except ValueError:
            continue
        if (start.version == version == end.version
                and int(start) == 0
                and int(end) == (1 << (32 if version == 4 else 128)) - 1):
            return True
    return False


def _cn_for_cert(path: Path | None) -> str:
    if path is None:
        return ""
    try:
        return str(_cert_info(path)["cn"])
    except (OSError, ssl.SSLError, ValueError, KeyError):
        return ""


def audit(app: dict[str, str], ingress: dict[str, dict[str, str]],
          egress: dict[str, dict[str, str]], turn: dict[str, dict[str, list[str]]],
          bases: dict[str, dict[str, Path]]) -> list[str]:
    errors: list[str] = []

    def require(condition: bool, message: str) -> None:
        if not condition:
            errors.append(message)

    require(app.get("NESS_VOIP_TURN_TOPOLOGY", "").strip() == "crossed_split_tls_v2",
            "NESS_VOIP_TURN_TOPOLOGY must be crossed_split_tls_v2.")
    try:
        raw_routes = json.loads(app.get("NESS_VOIP_PRIVACY_RELAY_ROUTES_JSON", ""))
    except (ValueError, TypeError):
        raw_routes = None
    require(isinstance(raw_routes, list) and len(raw_routes) == 2,
            "Private application route JSON must contain exactly two reciprocal operators.")
    if not isinstance(raw_routes, list) or len(raw_routes) != 2:
        return errors

    routes: dict[str, dict] = {}
    all_urls: set[str] = set()
    all_ips: set[str] = set()
    for index, route in enumerate(raw_routes):
        label = "A" if index == 0 else "B"
        if not isinstance(route, dict) or set(route) != {
            "operator_id", "ingress_urls", "egress_operator_id", "egress_relay_ips", "turn_secret"
        }:
            errors.append(f"Route {label}: fields do not match the crossed-relay schema.")
            continue
        operator = route.get("operator_id")
        peer = route.get("egress_operator_id")
        secret = route.get("turn_secret")
        hosts = _turn_url_hosts(route.get("ingress_urls"))
        ips = _public_ips(route.get("egress_relay_ips"))
        require(isinstance(operator, str) and re.fullmatch(r"[a-z0-9][a-z0-9._-]{2,63}", operator) is not None,
                f"Route {label}: operator_id is invalid.")
        require(isinstance(peer, str) and re.fullmatch(r"[a-z0-9][a-z0-9._-]{2,63}", peer) is not None,
                f"Route {label}: egress_operator_id is invalid.")
        require(bool(hosts), f"Route {label}: ingress_urls must be turns: TLS/TCP endpoints on port 5349.")
        require(bool(ips), f"Route {label}: egress_relay_ips must be globally routable IP literals.")
        require(isinstance(secret, str) and len(secret.encode("ascii", "ignore")) >= 32
                and secret.isascii() and "REPLACE" not in secret.upper(),
                f"Route {label}: turn_secret must be a real random ASCII secret of at least 32 bytes.")
        require(not (hosts & all_urls), f"Route {label}: ingress hostnames must be unique.")
        require(not (ips & all_ips), f"Route {label}: Coturn relay IPs must be unique across operators.")
        if isinstance(operator, str):
            routes[operator] = {**route, "hosts": hosts, "ips": ips}
        all_urls |= hosts
        all_ips |= ips

    require(len(routes) == 2, "Operator IDs must be unique.")
    if len(routes) != 2:
        return errors
    ids = set(routes)
    for operator, route in routes.items():
        require(route.get("egress_operator_id") in ids - {operator},
                f"Route {operator}: egress_operator_id must identify the other operator.")
        if route.get("egress_operator_id") in routes:
            require(routes[route["egress_operator_id"]].get("egress_operator_id") == operator,
                    f"Route {operator}: the two route entries must be reciprocal.")

    # Match route IDs to the provided local operator files by their public
    # ingress DNS name. Do not assume IDs sort or JSON order defines A/B.
    ops: dict[str, str] = {}
    for label in ("A", "B"):
        host = ingress[label].get("NESS_PRIVACY_INGRESS_PUBLIC_HOSTNAME", "").strip().lower()
        matches = [operator for operator, route in routes.items() if host and host in route["hosts"]]
        require(len(matches) == 1,
                f"Operator {label}: public ingress hostname must identify exactly one app route.")
        if len(matches) == 1:
            ops[matches[0]] = label
    require(len(ops) == 2, "The two ingress files must map to the two distinct application routes.")
    if len(ops) != 2:
        return errors
    for op, label in ops.items():
        route = routes[op]
        ing, eg, tc = ingress[label], egress[label], turn[label]
        ibase, ebase, tbase = bases[label]["ingress"], bases[label]["egress"], bases[label]["turn"]
        ingress_host = ing.get("NESS_PRIVACY_INGRESS_PUBLIC_HOSTNAME", "").strip().lower()
        try:
            public_ip = ipaddress.ip_address(ing.get("NESS_PRIVACY_INGRESS_PUBLIC_IP", "").strip())
            require(public_ip.is_global, f"Operator {label}: ingress public IP must be globally routable.")
        except ValueError:
            public_ip = None
            errors.append(f"Operator {label}: ingress public IP must be a public IP literal.")
        require(route["hosts"] == {ingress_host},
                f"Operator {label}: the application route must contain only this verified public ingress hostname.")
        require(ing.get("NESS_PRIVACY_INGRESS_TURN_TLS_DOMAIN_OWNER", "").strip()
                == str(route.get("egress_operator_id", "")),
                f"Operator {label}: TURN TLS hostname must be owned by the remote Coturn operator, not copied from the ingress owner.")
        require(_int(ing.get("NESS_PRIVACY_INGRESS_PORT", "")) == 5349,
                f"Operator {label}: public ingress must listen on TCP 5349.")
        require(ing.get("NESS_PRIVACY_INGRESS_BIND", "0.0.0.0") in ("0.0.0.0", "::"),
                f"Operator {label}: ingress must bind on a public IPv4 or IPv6 interface.")

        # The route's TURN secret and relay IPs belong to its partner egress Coturn.
        partner_label = ops.get(route.get("egress_operator_id"), "")
        if not partner_label:
            continue
        partner_eg = egress[partner_label]
        partner_turn = turn[partner_label]
        partner_turn_conf = turn[partner_label]
        require(route.get("turn_secret") == last(partner_turn_conf, "static-auth-secret"),
                f"Route {label}: TURN secret must match the partner Coturn static-auth-secret.")
        require(route["ips"] == _coturn_public_ips(partner_turn_conf),
                f"Route {label}: egress_relay_ips must exactly match partner Coturn public relay IPs.")

        # Ingress A connects to partner B's mTLS bridge; no TURN secret is present here.
        partner_egress_host = partner_eg.get("NESS_PRIVACY_EGRESS_PUBLIC_HOST", "").strip().lower()
        require(ing.get("NESS_PRIVACY_INGRESS_EGRESS_HOST", "").strip().lower() == partner_egress_host,
                f"Operator {label}: ingress must connect to partner egress public host.")
        require(ing.get("NESS_PRIVACY_INGRESS_EGRESS_SERVER_NAME", "").strip().lower() == partner_egress_host,
                f"Operator {label}: mTLS server name must match partner egress certificate host.")
        require(_int(ing.get("NESS_PRIVACY_INGRESS_EGRESS_PORT", "")) == _int(partner_eg.get("NESS_PRIVACY_EGRESS_PORT", "")) == 7443,
                f"Operator {label}: ingress and partner egress must use TCP 7443.")
        require("NESS_VOIP_TURN_SECRET" not in ing and not ing.get("NESS_VOIP_TURN_SECRET"),
                f"Operator {label}: ingress must never contain the Coturn REST secret.")

        # mTLS peer identity and certificate/key bindings.
        ingress_client_cert = _resolve_file(ing.get("NESS_PRIVACY_INGRESS_CLIENT_CERT", ""), ibase)
        ingress_client_key_raw = ing.get("NESS_PRIVACY_INGRESS_CLIENT_KEY", "")
        ingress_ca = _resolve_file(ing.get("NESS_PRIVACY_INGRESS_EGRESS_CA", ""), ibase)
        egress_server_cert = _check_cert_and_key(
            partner_eg.get("NESS_PRIVACY_EGRESS_SERVER_CERT", ""),
            partner_eg.get("NESS_PRIVACY_EGRESS_SERVER_KEY", ""), ebase, errors,
            f"Operator {partner_label} egress mTLS server",
        )
        egress_client_ca = _resolve_file(partner_eg.get("NESS_PRIVACY_EGRESS_CLIENT_CA", ""), ebase)
        for path, name in ((ingress_client_cert, "ingress client certificate"),
                           (ingress_ca, "ingress egress-server CA"),
                           (egress_client_ca, "partner egress client CA")):
            require(path is not None and path.is_file(), f"Operator {label}: {name} is not readable.")
        if not ingress_client_key_raw.strip():
            errors.append(f"Operator {label}: ingress client private-key path is not configured.")
        client_cn = _cn_for_cert(ingress_client_cert)
        require(bool(client_cn) and partner_eg.get("NESS_PRIVACY_EGRESS_EXPECTED_CLIENT_CN", "") == client_cn,
                f"Operator {partner_label} egress must pin Operator {label}'s ingress client certificate CN.")
        if ingress_ca and egress_server_cert:
            try:
                partner_info = _cert_info(egress_server_cert)
                server_name = ing.get("NESS_PRIVACY_INGRESS_EGRESS_SERVER_NAME", "").lower()
                require(server_name in partner_info["dns"],
                        f"Operator {label}: partner egress server certificate SAN does not match its server name.")
                require(_verify_chain(egress_server_cert, ingress_ca, "sslserver"),
                        f"Operator {label}: partner egress server certificate is not signed by its configured CA.")
            except (OSError, ssl.SSLError, ValueError, KeyError):
                errors.append(f"Operator {label}: partner egress server certificate could not be read.")
        if egress_client_ca and ingress_client_cert:
            require(_verify_chain(ingress_client_cert, egress_client_ca, "sslclient"),
                    f"Operator {partner_label}: ingress client certificate is not signed by its configured client CA.")

        # Egress accepts only the partner ingress address and forwards to local Coturn.
        require(eg.get("NESS_PRIVACY_EGRESS_BIND", "0.0.0.0") in ("0.0.0.0", "::"),
                f"Operator {label}: egress bridge must bind on a public IPv4 or IPv6 interface.")
        require(_int(eg.get("NESS_PRIVACY_EGRESS_PORT", "")) == 7443,
                f"Operator {label}: egress bridge must listen on TCP 7443.")
        require(bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}",
                                  eg.get("NESS_PRIVACY_EGRESS_PUBLIC_HOST", "").strip())),
                f"Operator {label}: egress public host must be a valid DNS hostname.")
        require(eg.get("NESS_PRIVACY_EGRESS_COTURN_HOST", "127.0.0.1") in ("127.0.0.1", "::1"),
                f"Operator {label}: egress Coturn target must be loopback only.")
        require(_int(eg.get("NESS_PRIVACY_EGRESS_COTURN_PORT", "")) == 5350,
                f"Operator {label}: egress Coturn target must be TLS port 5350.")
        allowed = [x.strip() for x in eg.get("NESS_PRIVACY_EGRESS_ALLOWED_INGRESS_CIDRS", "").split(",") if x.strip()]
        require(len(allowed) == 1, f"Operator {label}: egress allowlist must contain only the single partner ingress address.")
        for value in allowed:
            try:
                network = ipaddress.ip_network(value, strict=False)
                require(network.prefixlen == network.max_prefixlen and network.network_address.is_global,
                        f"Operator {label}: egress allowlist must use one exact public /32 or /128 IP.")
            except ValueError:
                errors.append(f"Operator {label}: egress allowlist contains an invalid network.")
        partner_ingress_ip = ingress[partner_label].get("NESS_PRIVACY_INGRESS_PUBLIC_IP", "").strip()
        require(any(_cidr_contains(value, partner_ingress_ip) for value in allowed),
                f"Operator {label}: egress allowlist must include only the partner ingress public IP.")
        # Only public server certificates and public client-CA certificates are
        # inspected here. Private-key paths are required but private-key files
        # remain exclusively on their operator hosts and are validated there.
        require(_resolve_file(eg.get("NESS_PRIVACY_EGRESS_SERVER_CERT", ""), ebase) is not None,
                f"Operator {label}: public egress server certificate is not readable.")
        require(bool(eg.get("NESS_PRIVACY_EGRESS_SERVER_KEY", "").strip()),
                f"Operator {label}: egress server private-key path is not configured.")
        require(_resolve_file(eg.get("NESS_PRIVACY_EGRESS_CLIENT_CA", ""), ebase) is not None,
                f"Operator {label}: public egress client CA certificate is not readable.")

        # Local Coturn profile: loopback TLS client listener and public UDP relay only.
        listeners = tc.get("listening-ip", [])
        require(bool(listeners) and all(_is_loopback(x) for x in listeners),
                f"Operator {label}: Coturn client listener must bind to loopback only.")
        require(last(tc, "tls-listening-port") == "5350",
                f"Operator {label}: Coturn TLS listener must use TCP 5350.")
        for option in ("no-udp", "no-tcp", "no-dtls", "no-stun", "no-tcp-relay", "no-cli", "fingerprint", "use-auth-secret"):
            require(has_flag(tc, option), f"Operator {label}: Coturn must enable {option}.")
        require(not has_flag(tc, "no-tls") and not has_flag(tc, "no-udp-relay"),
                f"Operator {label}: Coturn must retain TLS client transport and UDP media relay.")
        require(not tc.get("CA-file"),
                f"Operator {label}: Coturn CA-file is forbidden for standard browser TURN TLS clients.")
        local_turn_route = routes[route.get("egress_operator_id", "")]
        require(last(tc, "static-auth-secret") == local_turn_route.get("turn_secret"),
                f"Operator {label}: local Coturn secret must match the route that enters this operator's egress.")
        require(last(tc, "server-name").lower() in local_turn_route["hosts"],
                f"Operator {label}: Coturn server-name must match the partner ingress hostname that reaches this Coturn.")
        coturn_cert = _check_cert_and_key(last(tc, "cert"), last(tc, "pkey"), tbase, errors,
                                          f"Operator {label} Coturn TURN TLS")
        if coturn_cert:
            try:
                cert_info = _cert_info(coturn_cert)
                require(bool(local_turn_route["hosts"] & cert_info["dns"]),
                        f"Operator {label}: Coturn public TLS certificate SAN must match partner ingress hostname.")
            except (OSError, ssl.SSLError, ValueError, KeyError):
                errors.append(f"Operator {label}: Coturn TURN certificate could not be parsed.")
        require(bool(_coturn_public_ips(tc)) and _coturn_public_ips(tc) == local_turn_route["ips"],
                f"Operator {label}: Coturn relay IPs do not match this operator's pinned egress IPs.")
        # Coturn permits an address with no rule by default. Deny both complete
        # address families, then re-allow only the remote operator's public
        # relay IPs. Coturn explicitly documents that allowed-peer-ip overrides
        # denied-peer-ip for the exact exception addresses.
        expected_partner_peers = route["ips"]
        configured_partner_peers = _coturn_exact_peer_ips(tc, "allowed-peer-ip")
        require(bool(configured_partner_peers) and configured_partner_peers == expected_partner_peers,
                f"Operator {label}: Coturn allowed-peer-ip must exactly match the partner Coturn relay IP set.")
        require(_coturn_has_full_family_deny(tc, 4) and _coturn_has_full_family_deny(tc, 6),
                f"Operator {label}: Coturn must deny all IPv4 and IPv6 peer destinations before partner-IP exceptions.")
        require(has_flag(tc, "no-loopback-peers") and has_flag(tc, "no-multicast-peers"),
                f"Operator {label}: Coturn loopback and multicast peer restrictions are incomplete.")
        try:
            minimum, maximum = _int(last(tc, "min-port")), _int(last(tc, "max-port"))
            require(49152 <= minimum < maximum <= 65535,
                    f"Operator {label}: UDP relay port range must be bounded inside 49152–65535.")
            quota, total_quota = _int(last(tc, "user-quota")), _int(last(tc, "total-quota"))
            require(1 <= quota <= 8 and 1 <= total_quota <= 10000,
                    f"Operator {label}: Coturn allocation quotas are missing or outside safety bounds.")
            require(_int(last(tc, "max-bps")) > 0 and _int(last(tc, "bps-capacity")) > 0,
                    f"Operator {label}: Coturn bandwidth caps must be positive.")
        except ValueError:
            errors.append(f"Operator {label}: Coturn numeric guardrail values are invalid.")

    ttl = _int(app.get("NESS_VOIP_TURN_CREDENTIAL_TTL_SEC", "3600"))
    renew = _int(app.get("NESS_VOIP_TURN_CREDENTIAL_RENEW_BEFORE_SEC", "180"))
    require(600 <= ttl <= 86400 and 30 <= renew <= min(900, ttl // 2),
            "Application TURN credential TTL/renewal window is outside supported bounds.")
    if enabled(app, "NESS_VOIP_IP_MASKING_SUBSCRIPTION_SALES_ENABLED"):
        require(enabled(app, "NESS_VOIP_IP_MASKING_ENABLED"),
                "IP Privacy subscription sales cannot be enabled while the feature is disabled.")
        require(enabled(app, "NESS_VOIP_PRIVACY_CROSS_RELAY_CONFIRMED"),
                "IP Privacy sales must remain closed before cross-relay qualification attestation.")
        require(enabled(app, "NESS_VOIP_TURN_RELAY_GUARDRAILS_CONFIRMED"),
                "IP Privacy sales must remain closed before Coturn guardrail qualification attestation.")
        require(enabled(app, "NESS_VOIP_IP_MASKING_SUBSCRIPTION_PAYMENT_BINDING_CONFIRMED"),
                "IP Privacy sales require the separate NCH payment-binding qualification.")
    return errors


def _int(value: str) -> int:
    try:
        return int(value, 10)
    except (TypeError, ValueError):
        return -1


def _is_loopback(value: str) -> bool:
    try:
        return ipaddress.ip_address(value.strip()).is_loopback
    except ValueError:
        return False


def _cidr_contains(cidr: str, address: str) -> bool:
    try:
        return ipaddress.ip_address(address) in ipaddress.ip_network(cidr, strict=False)
    except ValueError:
        return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", default=".env", help="Private NESS application environment file")
    for op in ("a", "b"):
        parser.add_argument(f"--operator-{op}-ingress-env", required=True)
        parser.add_argument(f"--operator-{op}-egress-env", required=True)
        parser.add_argument(f"--operator-{op}-coturn-conf", required=True)
    args = parser.parse_args(argv)
    try:
        from private_env import load_application_environment
        app = dict(os.environ)
        load_application_environment(Path(args.env_file).expanduser().resolve(), environ=app)
        ingress: dict[str, dict[str, str]] = {}
        egress: dict[str, dict[str, str]] = {}
        turn: dict[str, dict[str, list[str]]] = {}
        bases: dict[str, dict[str, Path]] = {}
        for label in ("A", "B"):
            i_path = Path(getattr(args, f"operator_{label.lower()}_ingress_env")).expanduser().resolve()
            e_path = Path(getattr(args, f"operator_{label.lower()}_egress_env")).expanduser().resolve()
            t_path = Path(getattr(args, f"operator_{label.lower()}_coturn_conf")).expanduser().resolve()
            ingress[label] = parse_env(i_path)
            egress[label] = parse_env(e_path)
            turn[label] = parse_turn_conf(t_path)
            bases[label] = {"ingress": i_path.parent, "egress": e_path.parent,
                            "turn": t_path.parent, "turn_conf": t_path}
        errors = audit(app, ingress, egress, turn, bases)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"FATAL | {type(exc).__name__}: {exc}")
        return 2
    print("MODE | READ ONLY — no network probes, writes, or restarts")
    print("SECRETS | Values are never printed")
    for error in errors:
        print(f"FAIL | {error}")
    if errors:
        print(f"SUMMARY | BLOCKED | failed_checks={len(errors)}")
        return 1
    print("SUMMARY | STATIC CROSS-OPERATOR CONFIGURATION PASS")
    if not (enabled(app, "NESS_VOIP_PRIVACY_CROSS_RELAY_CONFIRMED")
            and enabled(app, "NESS_VOIP_TURN_RELAY_GUARDRAILS_CONFIRMED")):
        print("SALES | CLOSED — live two-VPS/two-network qualification and operator attestations remain mandatory")
    else:
        print("SALES | Config attestations present; live external evidence is still required")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
