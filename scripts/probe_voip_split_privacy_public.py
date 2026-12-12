#!/usr/bin/env python3
"""Read-only public DNS/TLS probe for one crossed NESS Voice TURN endpoint.

This verifies that a TURN TLS hostname resolves exactly to the expected public
L4 ingress address(es), and that a trusted TLS 1.2+ certificate for that
hostname is presented through the ingress. It does NOT authenticate a TURN
allocation, prove UDP relay reachability, inspect provider firewalls, or qualify
a two-device call.
"""
from __future__ import annotations

import argparse
import ipaddress
import re
import socket
import ssl
import sys
from dataclasses import dataclass
from urllib.parse import urlsplit


@dataclass(frozen=True)
class Endpoint:
    hostname: str
    port: int


def parse_endpoint(raw: str) -> Endpoint:
    if not isinstance(raw, str) or not raw.lower().startswith("turns:"):
        raise ValueError("Endpoint must be a turns: URL with a hostname.")
    # TURN server URLs commonly use the opaque URI form `turns:host:port`,
    # not the authority form `turns://host:port` expected by urlsplit.
    value = urlsplit("//" + raw[6:])
    if not value.hostname:
        raise ValueError("Endpoint must be a turns: URL with a hostname.")
    if value.username or value.password or value.fragment or value.path not in ("", "/"):
        raise ValueError("TURN endpoint must not contain credentials, a path or a fragment.")
    try:
        port = value.port or 5349
    except ValueError as exc:
        raise ValueError("TURN endpoint port is invalid.") from exc
    if port != 5349:
        raise ValueError("Crossed TURN TLS ingress must use TCP port 5349.")
    if value.query.lower() != "transport=tcp":
        raise ValueError("Crossed TURN TLS endpoint must specify only transport=tcp.")
    hostname = value.hostname.rstrip(".").lower()
    labels = hostname.split(".")
    if (len(hostname) > 253 or len(labels) < 2
            or any(len(label) > 63 or not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", label)
                   for label in labels)):
        raise ValueError("TURN endpoint hostname must be a valid fully qualified DNS name.")
    return Endpoint(hostname, port)


def parse_expected_ips(raw_values: list[str]) -> set[str]:
    if not raw_values:
        raise ValueError("At least one --expected-ingress-ip is required.")
    result: set[str] = set()
    for raw in raw_values:
        try:
            address = ipaddress.ip_address(raw.strip())
        except ValueError as exc:
            raise ValueError("Expected ingress addresses must be IP literals.") from exc
        if not address.is_global:
            raise ValueError("Expected ingress addresses must be globally routable.")
        if address.compressed in result:
            raise ValueError("Expected ingress addresses must be unique.")
        result.add(address.compressed)
    return result


def resolve_addresses(hostname: str, port: int) -> set[str]:
    rows = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    values: set[str] = set()
    for row in rows:
        raw = row[4][0]
        try:
            values.add(ipaddress.ip_address(raw.split("%", 1)[0]).compressed)
        except ValueError:
            raise RuntimeError("DNS returned an invalid address family result.")
    if not values:
        raise RuntimeError("TURN hostname has no A/AAAA records.")
    return values


def probe_endpoint(endpoint: Endpoint, expected_ips: set[str], timeout: float) -> None:
    resolved = resolve_addresses(endpoint.hostname, endpoint.port)
    if resolved != expected_ips:
        raise RuntimeError("DNS A/AAAA set does not exactly match the expected ingress IP set.")

    context = ssl.create_default_context(purpose=ssl.Purpose.SERVER_AUTH)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.check_hostname = True
    context.verify_mode = ssl.CERT_REQUIRED

    # Connect to the already-verified numeric targets, retaining the owner DNS
    # name for SNI and certificate hostname verification (avoids a second DNS
    # lookup and a DNS-rebinding gap between resolution and connect).
    for address in sorted(resolved):
        raw_sock = socket.create_connection((address, endpoint.port), timeout=timeout)
        try:
            with context.wrap_socket(raw_sock, server_hostname=endpoint.hostname) as tls_sock:
                if tls_sock.version() not in ("TLSv1.2", "TLSv1.3"):
                    raise RuntimeError("TURN ingress negotiated an unsupported TLS version.")
        except Exception:
            raw_sock.close()
            raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--endpoint", action="append", required=True,
                        help="turns:hostname:5349?transport=tcp (repeat for both directions)")
    parser.add_argument("--expected-ingress-ip", action="append", required=True,
                        help="Expected public L4 ingress IP literal (repeat for A/AAAA).")
    parser.add_argument("--timeout", type=float, default=5.0)
    args = parser.parse_args(argv)
    if not 1.0 <= args.timeout <= 30.0:
        parser.error("--timeout must be in [1, 30] seconds.")
    try:
        expected = parse_expected_ips(args.expected_ingress_ip)
        endpoints = [parse_endpoint(value) for value in args.endpoint]
        if len({endpoint.hostname for endpoint in endpoints}) != len(endpoints):
            raise ValueError("TURN endpoint hostnames must be unique.")
        for endpoint in endpoints:
            probe_endpoint(endpoint, expected, args.timeout)
            print(f"PASS {endpoint.hostname}: DNS exact match; trusted TLS 1.2+ reached through public ingress.")
    except (ValueError, OSError, RuntimeError, ssl.SSLError) as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 2
    print("NOTE: this probe does not perform TURN Allocate/Permission tests or qualify UDP media and two-device ICE.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
