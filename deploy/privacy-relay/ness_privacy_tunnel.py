#!/usr/bin/env python3
"""NESS Voice crossed-operator, end-to-end TURN TLS transport bridges.

The public ingress is a raw TCP L4 proxy. It NEVER terminates the browser's
TURN TLS session. It wraps the opaque browser TLS byte stream in an independent
mTLS connection to the partner operator's egress bridge. The egress bridge
unwraps only that outer mTLS transport and forwards the still-encrypted TURN
TLS stream to the local Coturn TLS listener.

Consequently, the ingress operator sees its own caller's network address but
cannot inspect TURN credentials, peer addresses, SDP or media. Coturn sees the
partner ingress address, not the original caller address. The partner peer is
represented to Coturn by the other operator's public relay allocation.
"""
from __future__ import annotations

import argparse
import asyncio
import ipaddress
import logging
import os
import re
import signal
import socket
import stat
import ssl
import sys
import time
from dataclasses import dataclass
from pathlib import Path

_COPY_BYTES = 64 * 1024
_LOG = logging.getLogger("ness.privacy_tunnel")


class TunnelConfigurationError(ValueError):
    """Raised when a relay bridge has an unsafe or incomplete configuration."""


def _required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise TunnelConfigurationError(f"Required setting is missing: {name}")
    return value


def _host(name: str) -> str:
    value = _required(name)
    if len(value) > 253 or any(ch.isspace() for ch in value) or any(ch in value for ch in "/\\@?#"):
        raise TunnelConfigurationError(f"{name} must be a DNS name or IP literal")
    if "%" in value:
        raise TunnelConfigurationError(f"{name} must not contain an IPv6 zone identifier")
    try:
        ipaddress.ip_address(value)
        return value
    except ValueError:
        labels = value.rstrip(".").split(".")
        if not labels or any(not label or len(label) > 63
                             or not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?", label)
                             for label in labels):
            raise TunnelConfigurationError(f"{name} must be a valid DNS name or IP literal")
        return value


def _bind_host(name: str, default: str) -> str:
    value = os.environ.get(name, default).strip()
    if value not in ("0.0.0.0", "::"):
        raise TunnelConfigurationError(f"{name} must bind to 0.0.0.0 or ::; use the host firewall for exposure control")
    return value


def _integer(name: str, default: int, minimum: int, maximum: int) -> int:
    raw = os.environ.get(name, str(default)).strip()
    try:
        value = int(raw, 10)
    except ValueError as exc:
        raise TunnelConfigurationError(f"{name} must be a decimal integer") from exc
    if not minimum <= value <= maximum:
        raise TunnelConfigurationError(f"{name} must be between {minimum} and {maximum}")
    return value


def _safe_path(name: str, *, private_key: bool = False) -> str:
    value = _required(name)
    path = Path(value)
    if not path.is_absolute():
        raise TunnelConfigurationError(f"{name} must be an absolute path")
    # Reject symlinks in every component: checking only the leaf still permits
    # an operator-controlled parent directory to redirect a credential path.
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current = current / part
        if current.is_symlink():
            raise TunnelConfigurationError(f"{name} must not traverse symlinks")
    try:
        info = path.stat(follow_symlinks=False)
    except OSError as exc:
        raise TunnelConfigurationError(f"{name} must name a readable regular file") from exc
    if not stat.S_ISREG(info.st_mode) or not os.access(path, os.R_OK):
        raise TunnelConfigurationError(f"{name} must name a readable regular file")
    if private_key:
        mode = stat.S_IMODE(info.st_mode)
        # Exact owner-only 0600 or service-group-readable 0640. Reject hard
        # links, execute bits, all access for 'other', and group write.
        if mode not in (0o600, 0o640) or info.st_nlink != 1:
            raise TunnelConfigurationError(f"{name} must be a single-link 0600 or 0640 regular file")
    return str(path)


def _loopback_host(name: str, default: str) -> str:
    value = os.environ.get(name, default).strip()
    try:
        address = ipaddress.ip_address(value)
    except ValueError as exc:
        raise TunnelConfigurationError(f"{name} must be a loopback IP literal") from exc
    if not address.is_loopback:
        raise TunnelConfigurationError(f"{name} must be a loopback IP literal")
    return address.compressed


def _cidrs(name: str) -> tuple[str, ...]:
    raw = _required(name)
    values: list[str] = []
    for item in raw.split(","):
        try:
            network = ipaddress.ip_network(item.strip(), strict=False)
        except ValueError as exc:
            raise TunnelConfigurationError(f"{name} contains an invalid IP/CIDR") from exc
        if network.prefixlen != network.max_prefixlen or not network.network_address.is_global:
            raise TunnelConfigurationError(f"{name} must contain exact public /32 or /128 addresses only")
        normalized = network.with_prefixlen
        if normalized in values:
            raise TunnelConfigurationError(f"{name} contains a duplicate address")
        values.append(normalized)
    if not 1 <= len(values) <= 8:
        raise TunnelConfigurationError(f"{name} must contain between 1 and 8 allowlisted addresses")
    return tuple(values)


def _set_tls_minimum(context: ssl.SSLContext) -> None:
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.options |= getattr(ssl, "OP_NO_COMPRESSION", 0)
    context.options |= getattr(ssl, "OP_NO_RENEGOTIATION", 0)


def _peer_ip(peer: object) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        if isinstance(peer, tuple) and peer:
            address = ipaddress.ip_address(str(peer[0]).split("%", 1)[0])
            if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
                return address.ipv4_mapped
            return address
    except ValueError:
        return None
    return None


async def _close(writer: asyncio.StreamWriter | None) -> None:
    if writer is None:
        return
    writer.close()
    try:
        await asyncio.wait_for(writer.wait_closed(), timeout=2.0)
    except (asyncio.TimeoutError, OSError, ssl.SSLError):
        pass


async def _pipe_bidirectional(
    left_reader: asyncio.StreamReader,
    left_writer: asyncio.StreamWriter,
    right_reader: asyncio.StreamReader,
    right_writer: asyncio.StreamWriter,
    *,
    idle_timeout: int,
) -> None:
    """Full-duplex bounded TCP forwarding with back-pressure and idle expiry."""
    async def pump(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        while True:
            chunk = await asyncio.wait_for(reader.read(_COPY_BYTES), timeout=idle_timeout)
            if not chunk:
                return
            writer.write(chunk)
            await writer.drain()

    tasks = [
        asyncio.create_task(pump(left_reader, right_writer)),
        asyncio.create_task(pump(right_reader, left_writer)),
    ]
    try:
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            exception = task.exception()
            if exception and not isinstance(
                exception, (ConnectionError, BrokenPipeError, ssl.SSLError, asyncio.TimeoutError)
            ):
                raise exception
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def _read_tls_client_hello(reader: asyncio.StreamReader, timeout: int) -> bytes:
    """Read one complete initial TLS record; inspect only its first handshake byte."""
    header = await asyncio.wait_for(reader.readexactly(5), timeout=timeout)
    content_type, major, minor = header[0], header[1], header[2]
    record_length = int.from_bytes(header[3:5], "big")
    if content_type != 0x16 or major != 0x03 or minor not in (0x01, 0x02, 0x03, 0x04):
        raise ssl.SSLError("public ingress requires an initial TLS handshake record")
    if not 4 <= record_length <= 18_432:
        raise ssl.SSLError("invalid initial TLS record length")
    record_payload = await asyncio.wait_for(reader.readexactly(record_length), timeout=timeout)
    if record_payload[:1] != b"\x01":
        raise ssl.SSLError("public ingress requires a TLS ClientHello")
    # The full record is forwarded unchanged. No ClientHello extension, SNI,
    # cipher, TURN credential or application byte is parsed or retained.
    return header + record_payload


class _ConnectionLimits:
    """Bound concurrent sessions and new-connection rate per source IP."""

    def __init__(self, max_total: int, max_per_ip: int,
                 new_per_minute: int, burst: int):
        self.max_total = max_total
        self.max_per_ip = max_per_ip
        self.new_per_minute = new_per_minute
        self.burst = burst
        self.active_total = 0
        self.active_by_ip: dict[str, int] = {}
        self.rate_state: dict[str, tuple[float, float]] = {}

    def acquire(self, peer: object) -> str | None:
        ip = _peer_ip(peer)
        key = ip.compressed if ip else "unknown"
        if self.active_total >= self.max_total or self.active_by_ip.get(key, 0) >= self.max_per_ip:
            return None
        now = time.monotonic()
        state = self.rate_state.get(key)
        if state is None:
            if len(self.rate_state) >= 8192:
                stale_before = now - 300.0
                self.rate_state = {k: v for k, v in self.rate_state.items() if v[1] >= stale_before}
                if len(self.rate_state) >= 8192:
                    return None
            tokens = float(self.burst)
            updated = now
        else:
            previous, updated = state
            tokens = min(float(self.burst), previous + max(0.0, now - updated) * self.new_per_minute / 60.0)
        if tokens < 1.0:
            self.rate_state[key] = (tokens, now)
            return None
        self.rate_state[key] = (tokens - 1.0, now)
        self.active_total += 1
        self.active_by_ip[key] = self.active_by_ip.get(key, 0) + 1
        return key

    def release(self, key: str) -> None:
        self.active_total = max(0, self.active_total - 1)
        count = self.active_by_ip.get(key, 0) - 1
        if count > 0:
            self.active_by_ip[key] = count
        else:
            self.active_by_ip.pop(key, None)


@dataclass(frozen=True)
class IngressSettings:
    bind_host: str
    bind_port: int
    egress_host: str
    egress_port: int
    egress_server_name: str
    egress_ca: str
    client_cert: str
    client_key: str
    max_connections: int
    max_connections_per_ip: int
    new_connections_per_ip_per_minute: int
    connection_burst: int
    handshake_timeout: int
    connect_timeout: int
    idle_timeout: int

    @classmethod
    def from_environment(cls) -> "IngressSettings":
        return cls(
            bind_host=_bind_host("NESS_PRIVACY_INGRESS_BIND", "0.0.0.0"),
            bind_port=_integer("NESS_PRIVACY_INGRESS_PORT", 5349, 1, 65535),
            egress_host=_host("NESS_PRIVACY_INGRESS_EGRESS_HOST"),
            egress_port=_integer("NESS_PRIVACY_INGRESS_EGRESS_PORT", 7443, 1, 65535),
            egress_server_name=_host("NESS_PRIVACY_INGRESS_EGRESS_SERVER_NAME"),
            egress_ca=_safe_path("NESS_PRIVACY_INGRESS_EGRESS_CA"),
            client_cert=_safe_path("NESS_PRIVACY_INGRESS_CLIENT_CERT"),
            client_key=_safe_path("NESS_PRIVACY_INGRESS_CLIENT_KEY", private_key=True),
            max_connections=_integer("NESS_PRIVACY_MAX_CONNECTIONS", 4096, 1, 100_000),
            max_connections_per_ip=_integer("NESS_PRIVACY_MAX_CONNECTIONS_PER_IP", 32, 1, 512),
            new_connections_per_ip_per_minute=_integer("NESS_PRIVACY_MAX_NEW_CONNECTIONS_PER_IP_PER_MINUTE", 120, 1, 100_000),
            connection_burst=_integer("NESS_PRIVACY_CONNECTION_BURST", 24, 1, 2_000),
            handshake_timeout=_integer("NESS_PRIVACY_HANDSHAKE_TIMEOUT_SEC", 10, 3, 60),
            connect_timeout=_integer("NESS_PRIVACY_CONNECT_TIMEOUT_SEC", 8, 2, 60),
            idle_timeout=_integer("NESS_PRIVACY_IDLE_TIMEOUT_SEC", 900, 60, 3600),
        )


@dataclass(frozen=True)
class EgressSettings:
    bind_host: str
    bind_port: int
    server_cert: str
    server_key: str
    client_ca: str
    expected_client_cn: str
    coturn_host: str
    coturn_port: int
    max_connections: int
    max_connections_per_ip: int
    new_connections_per_ip_per_minute: int
    connection_burst: int
    allowed_ingress_cidrs: tuple[str, ...]
    handshake_timeout: int
    connect_timeout: int
    idle_timeout: int

    @classmethod
    def from_environment(cls) -> "EgressSettings":
        return cls(
            bind_host=_bind_host("NESS_PRIVACY_EGRESS_BIND", "0.0.0.0"),
            bind_port=_integer("NESS_PRIVACY_EGRESS_PORT", 7443, 1, 65535),
            server_cert=_safe_path("NESS_PRIVACY_EGRESS_SERVER_CERT"),
            server_key=_safe_path("NESS_PRIVACY_EGRESS_SERVER_KEY", private_key=True),
            client_ca=_safe_path("NESS_PRIVACY_EGRESS_CLIENT_CA"),
            expected_client_cn=_host("NESS_PRIVACY_EGRESS_EXPECTED_CLIENT_CN"),
            coturn_host=_loopback_host("NESS_PRIVACY_EGRESS_COTURN_HOST", "127.0.0.1"),
            coturn_port=_integer("NESS_PRIVACY_EGRESS_COTURN_PORT", 5350, 1, 65535),
            max_connections=_integer("NESS_PRIVACY_MAX_CONNECTIONS", 4096, 1, 100_000),
            max_connections_per_ip=_integer("NESS_PRIVACY_MAX_CONNECTIONS_PER_IP", 512, 1, 2048),
            new_connections_per_ip_per_minute=_integer("NESS_PRIVACY_MAX_NEW_CONNECTIONS_PER_IP_PER_MINUTE", 3000, 1, 100_000),
            connection_burst=_integer("NESS_PRIVACY_CONNECTION_BURST", 256, 1, 2_000),
            allowed_ingress_cidrs=_cidrs("NESS_PRIVACY_EGRESS_ALLOWED_INGRESS_CIDRS"),
            handshake_timeout=_integer("NESS_PRIVACY_HANDSHAKE_TIMEOUT_SEC", 10, 3, 60),
            connect_timeout=_integer("NESS_PRIVACY_CONNECT_TIMEOUT_SEC", 8, 2, 60),
            idle_timeout=_integer("NESS_PRIVACY_IDLE_TIMEOUT_SEC", 900, 60, 3600),
        )


class IngressRelay:
    """Public raw TCP L4 proxy; TURN's inner TLS is never terminated here."""

    def __init__(self, settings: IngressSettings):
        self.settings = settings
        self.limits = _ConnectionLimits(
            settings.max_connections, settings.max_connections_per_ip,
            settings.new_connections_per_ip_per_minute, settings.connection_burst,
        )
        self.server: asyncio.AbstractServer | None = None
        context = ssl.create_default_context(ssl.Purpose.SERVER_AUTH, cafile=settings.egress_ca)
        context.check_hostname = True
        context.verify_mode = ssl.CERT_REQUIRED
        context.load_cert_chain(settings.client_cert, settings.client_key)
        _set_tls_minimum(context)
        self.tunnel_tls_context = context

    async def start(self) -> asyncio.AbstractServer:
        self.server = await asyncio.start_server(
            self.handle_client, self.settings.bind_host, self.settings.bind_port,
            limit=64 * 1024, backlog=512,
        )
        return self.server

    async def handle_client(self, client_reader: asyncio.StreamReader,
                            client_writer: asyncio.StreamWriter) -> None:
        key = self.limits.acquire(client_writer.get_extra_info("peername"))
        if key is None:
            _LOG.warning("ingress_session_rejected reason=capacity")
            await _close(client_writer)
            return
        tunnel_writer: asyncio.StreamWriter | None = None
        try:
            client_preface = await _read_tls_client_hello(client_reader, self.settings.handshake_timeout)
            tunnel_reader, tunnel_writer = await asyncio.wait_for(
                asyncio.open_connection(
                    self.settings.egress_host, self.settings.egress_port,
                    ssl=self.tunnel_tls_context,
                    server_hostname=self.settings.egress_server_name,
                    ssl_handshake_timeout=self.settings.handshake_timeout,
                    limit=64 * 1024,
                ),
                timeout=self.settings.connect_timeout,
            )
            tunnel_ssl = tunnel_writer.get_extra_info("ssl_object")
            if not tunnel_ssl or tunnel_ssl.version() not in ("TLSv1.2", "TLSv1.3"):
                raise ssl.SSLError("unsupported inter-operator mTLS version")
            # The first bytes are replayed unchanged; neither bridge parses the
            # browser's TLS ClientHello beyond its fixed framing/type bytes.
            tunnel_writer.write(client_preface)
            await tunnel_writer.drain()
            await _pipe_bidirectional(
                client_reader, client_writer, tunnel_reader, tunnel_writer,
                idle_timeout=self.settings.idle_timeout,
            )
        except (OSError, ssl.SSLError, asyncio.TimeoutError, ConnectionError, EOFError) as exc:
            # Deliberately omit IP, TURN payload, credentials and call metadata.
            _LOG.warning("ingress_session_closed reason=%s", type(exc).__name__)
        finally:
            await _close(tunnel_writer)
            await _close(client_writer)
            self.limits.release(key)

    async def close(self) -> None:
        if self.server:
            self.server.close()
            await self.server.wait_closed()


class EgressBridge:
    """mTLS-authenticated L4 bridge to the local Coturn TLS listener."""

    def __init__(self, settings: EgressSettings):
        self.settings = settings
        self.limits = _ConnectionLimits(
            settings.max_connections, settings.max_connections_per_ip,
            settings.new_connections_per_ip_per_minute, settings.connection_burst,
        )
        self.server: asyncio.AbstractServer | None = None
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(settings.server_cert, settings.server_key)
        context.load_verify_locations(cafile=settings.client_ca)
        context.verify_mode = ssl.CERT_REQUIRED
        _set_tls_minimum(context)
        self.tunnel_tls_context = context

    async def start(self) -> asyncio.AbstractServer:
        self.server = await asyncio.start_server(
            self.handle_tunnel, self.settings.bind_host, self.settings.bind_port,
            ssl=self.tunnel_tls_context,
            ssl_handshake_timeout=self.settings.handshake_timeout,
            limit=64 * 1024, backlog=512,
        )
        return self.server

    def _source_allowed(self, peer: object) -> bool:
        address = _peer_ip(peer)
        if address is None:
            return False
        return any(address in ipaddress.ip_network(cidr, strict=True)
                   for cidr in self.settings.allowed_ingress_cidrs)

    @staticmethod
    def _peer_common_name(writer: asyncio.StreamWriter) -> str:
        ssl_object = writer.get_extra_info("ssl_object")
        cert = ssl_object.getpeercert() if ssl_object else None
        subject = (cert or {}).get("subject", ())
        for group in subject:
            for key, value in group:
                if key == "commonName":
                    return str(value)
        return ""

    async def handle_tunnel(self, tunnel_reader: asyncio.StreamReader,
                            tunnel_writer: asyncio.StreamWriter) -> None:
        peer = tunnel_writer.get_extra_info("peername")
        if not self._source_allowed(peer):
            _LOG.warning("egress_tunnel_rejected reason=source_not_allowlisted")
            await _close(tunnel_writer)
            return
        key = self.limits.acquire(peer)
        if key is None:
            _LOG.warning("egress_tunnel_rejected reason=capacity")
            await _close(tunnel_writer)
            return
        coturn_writer: asyncio.StreamWriter | None = None
        try:
            if self._peer_common_name(tunnel_writer) != self.settings.expected_client_cn:
                raise ssl.SSLError("untrusted partner ingress identity")
            coturn_reader, coturn_writer = await asyncio.wait_for(
                asyncio.open_connection(self.settings.coturn_host, self.settings.coturn_port, limit=64 * 1024),
                timeout=self.settings.connect_timeout,
            )
            await _pipe_bidirectional(
                tunnel_reader, tunnel_writer, coturn_reader, coturn_writer,
                idle_timeout=self.settings.idle_timeout,
            )
        except (OSError, ssl.SSLError, asyncio.TimeoutError, ConnectionError) as exc:
            _LOG.warning("egress_tunnel_closed reason=%s", type(exc).__name__)
        finally:
            await _close(coturn_writer)
            await _close(tunnel_writer)
            self.limits.release(key)

    async def close(self) -> None:
        if self.server:
            self.server.close()
            await self.server.wait_closed()


async def _serve(bridge: IngressRelay | EgressBridge) -> None:
    server = await bridge.start()
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError):
            pass
    sockets = server.sockets or []
    if sockets:
        _LOG.info("privacy_bridge_started role=%s bind=%s", bridge.__class__.__name__, sockets[0].getsockname())
    async with server:
        await stop.wait()
    await bridge.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="NESS Voice crossed-operator TURN TLS transport bridge")
    parser.add_argument("role", choices=("ingress", "egress"))
    parser.add_argument("--check-config", action="store_true",
                        help="validate local credentials and settings without opening a listener")
    args = parser.parse_args(argv)
    logging.basicConfig(level=os.environ.get("NESS_PRIVACY_LOG_LEVEL", "INFO").upper(),
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    try:
        bridge = IngressRelay(IngressSettings.from_environment()) if args.role == "ingress" else EgressBridge(EgressSettings.from_environment())
        if args.check_config:
            print(f"PASS | {args.role} configuration, local key-pair and path policy validated; no listener started")
            return 0
        asyncio.run(_serve(bridge))
        return 0
    except (TunnelConfigurationError, OSError, ssl.SSLError) as exc:
        _LOG.error("privacy_bridge_start_failed role=%s reason=%s", args.role, type(exc).__name__)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
