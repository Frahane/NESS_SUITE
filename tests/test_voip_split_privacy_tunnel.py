"""Integration tests for opaque crossed-operator TURN TLS tunnels.

The browser's inner TLS session must terminate at the fake Coturn backend,
not at the public ingress. A separate outer mTLS layer authenticates the
operator-to-operator transport.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import importlib.util
import socket
import ssl
import sys
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

ROOT = Path(__file__).resolve().parents[1]
TUNNEL_PATH = ROOT / "deploy" / "privacy-relay" / "ness_privacy_tunnel.py"
SPEC = importlib.util.spec_from_file_location("ness_privacy_tunnel", TUNNEL_PATH)
assert SPEC and SPEC.loader
TUNNEL = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = TUNNEL
SPEC.loader.exec_module(TUNNEL)
IngressRelay = TUNNEL.IngressRelay
IngressSettings = TUNNEL.IngressSettings
EgressBridge = TUNNEL.EgressBridge
EgressSettings = TUNNEL.EgressSettings
TunnelConfigurationError = TUNNEL.TunnelConfigurationError


def _make_ca(tmp_path: Path, stem: str, cn: str):
    now = dt.datetime.now(dt.timezone.utc)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now-dt.timedelta(minutes=2)).not_valid_after(now+dt.timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=True,path_length=1),critical=True)
        .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False,
            key_encipherment=False, data_encipherment=False, key_agreement=False,
            key_cert_sign=True, crl_sign=True, encipher_only=None, decipher_only=None),critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()),critical=False)
        .sign(key,hashes.SHA256()))
    path = tmp_path / f"{stem}.ca.pem"
    path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return key, cert, path


def _make_leaf(tmp_path: Path, stem: str, cn: str, ca_key, ca_cert, *, client: bool):
    now = dt.datetime.now(dt.timezone.utc)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    builder = (x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)]))
        .issuer_name(ca_cert.subject).public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now-dt.timedelta(minutes=2)).not_valid_after(now+dt.timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=False,path_length=None),critical=True)
        .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False,
            key_encipherment=True, data_encipherment=False, key_agreement=False,
            key_cert_sign=False, crl_sign=False, encipher_only=None, decipher_only=None),critical=True)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(
            ca_cert.extensions.get_extension_for_class(x509.SubjectKeyIdentifier).value), critical=False)
        .add_extension(x509.ExtendedKeyUsage([
            ExtendedKeyUsageOID.CLIENT_AUTH if client else ExtendedKeyUsageOID.SERVER_AUTH
        ]),critical=False))
    if not client:
        builder = builder.add_extension(x509.SubjectAlternativeName([x509.DNSName(cn)]),critical=False)
    cert = builder.sign(ca_key, hashes.SHA256())
    key_path = tmp_path / f"{stem}.key"
    cert_path = tmp_path / f"{stem}.crt"
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,serialization.NoEncryption()))
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.chmod(0o600)
    return cert, cert_path, key_path


def _make_pki(tmp_path: Path):
    outer_ca_key, outer_ca, outer_ca_path = _make_ca(tmp_path, "outer", "Operator B Bridge CA")
    outer_server, outer_server_cert, outer_server_key = _make_leaf(
        tmp_path, "bridge-b", "bridge-b.test", outer_ca_key, outer_ca, client=False)
    ingress_client, ingress_client_cert, ingress_client_key = _make_leaf(
        tmp_path, "ingress-a", "operator-a-ingress", outer_ca_key, outer_ca, client=True)
    wrong_client, wrong_client_cert, wrong_client_key = _make_leaf(
        tmp_path, "wrong-ingress", "operator-c-ingress", outer_ca_key, outer_ca, client=True)

    inner_ca_key, inner_ca, inner_ca_path = _make_ca(tmp_path, "inner", "Coturn TURN TLS CA")
    inner_server, inner_server_cert, inner_server_key = _make_leaf(
        tmp_path, "turn-ingress-a", "turn-ingress-a.test", inner_ca_key, inner_ca, client=False)
    return {
        "outer_ca": outer_ca_path,
        "outer_server": outer_server,
        "outer_server_cert": outer_server_cert,
        "outer_server_key": outer_server_key,
        "client": ingress_client,
        "client_cert": ingress_client_cert,
        "client_key": ingress_client_key,
        "wrong_client": wrong_client,
        "wrong_client_cert": wrong_client_cert,
        "wrong_client_key": wrong_client_key,
        "inner_ca": inner_ca_path,
        "inner_server": inner_server,
        "inner_server_cert": inner_server_cert,
        "inner_server_key": inner_server_key,
    }


def _free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def _settings(pki, ingress_port, bridge_port, coturn_port, *, wrong_client=False):
    return (
        IngressSettings(
            bind_host="127.0.0.1", bind_port=ingress_port,
            egress_host="127.0.0.1", egress_port=bridge_port,
            egress_server_name="bridge-b.test", egress_ca=str(pki["outer_ca"]),
            client_cert=str(pki["wrong_client_cert"] if wrong_client else pki["client_cert"]),
            client_key=str(pki["wrong_client_key"] if wrong_client else pki["client_key"]),
            max_connections=8, max_connections_per_ip=4,
            new_connections_per_ip_per_minute=120, connection_burst=8,
            handshake_timeout=5, connect_timeout=5, idle_timeout=10,
        ),
        EgressSettings(
            bind_host="127.0.0.1", bind_port=bridge_port,
            server_cert=str(pki["outer_server_cert"]), server_key=str(pki["outer_server_key"]),
            client_ca=str(pki["outer_ca"]), expected_client_cn="operator-a-ingress",
            coturn_host="127.0.0.1", coturn_port=coturn_port,
            max_connections=8, max_connections_per_ip=4,
            new_connections_per_ip_per_minute=120, connection_burst=8,
            allowed_ingress_cidrs=("127.0.0.1/32",),
            handshake_timeout=5, connect_timeout=5, idle_timeout=10,
        ),
    )


@pytest.mark.parametrize("wrong_client", [False, True])
def test_public_ingress_is_opaque_and_turn_tls_terminates_only_at_remote_coturn(tmp_path, wrong_client):
    pki = _make_pki(tmp_path)

    async def scenario():
        coturn_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        coturn_context.minimum_version = ssl.TLSVersion.TLSv1_2
        coturn_context.load_cert_chain(str(pki["inner_server_cert"]), str(pki["inner_server_key"]))
        received = []

        async def fake_coturn(reader, writer):
            try:
                ssl_object = writer.get_extra_info("ssl_object")
                assert ssl_object and ssl_object.version() in ("TLSv1.2", "TLSv1.3")
                payload = await reader.read(4096)
                received.append(payload)
                writer.write(payload)
                await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()

        coturn_port = _free_port()
        coturn_server = await asyncio.start_server(fake_coturn, "127.0.0.1", coturn_port, ssl=coturn_context)
        ingress_port, bridge_port = _free_port(), _free_port()
        ingress_settings, egress_settings = _settings(
            pki, ingress_port, bridge_port, coturn_port, wrong_client=wrong_client)
        egress = EgressBridge(egress_settings)
        ingress = IngressRelay(ingress_settings)
        await egress.start()
        await ingress.start()
        try:
            client_context = ssl.create_default_context(ssl.Purpose.SERVER_AUTH, cafile=str(pki["inner_ca"]))
            client_context.minimum_version = ssl.TLSVersion.TLSv1_2
            if wrong_client:
                with pytest.raises((ConnectionError, ssl.SSLError, asyncio.TimeoutError)):
                    await asyncio.open_connection(
                        "127.0.0.1", ingress_port, ssl=client_context,
                        server_hostname="turn-ingress-a.test", ssl_handshake_timeout=5,
                    )
                await asyncio.sleep(0.05)
                assert received == []
                return
            reader, writer = await asyncio.open_connection(
                "127.0.0.1", ingress_port, ssl=client_context,
                server_hostname="turn-ingress-a.test", ssl_handshake_timeout=5,
            )
            try:
                payload = b"opaque TURN TLS: credentials, peer address and payload remain encrypted at ingress"
                writer.write(payload)
                await writer.drain()
                returned = await asyncio.wait_for(reader.readexactly(len(payload)), timeout=5)
                assert returned == payload
                if wrong_client:
                    pytest.fail("An ingress certificate with an untrusted CN reached Coturn")
                assert received == [payload]
                # The browser sees Coturn's certificate, not an ingress proxy cert.
                peer_der = writer.get_extra_info("ssl_object").getpeercert(binary_form=True)
                observed = x509.load_der_x509_certificate(peer_der)
                expected = x509.load_pem_x509_certificate(pki["inner_server_cert"].read_bytes())
                assert observed.fingerprint(hashes.SHA256()) == expected.fingerprint(hashes.SHA256())
            except (asyncio.IncompleteReadError, ConnectionError, ssl.SSLError, asyncio.TimeoutError):
                if not wrong_client:
                    raise
                assert received == []
            finally:
                writer.close()
                await writer.wait_closed()
        finally:
            await ingress.close()
            await egress.close()
            coturn_server.close()
            await coturn_server.wait_closed()

    asyncio.run(scenario())


def test_ingress_configuration_rejects_weak_private_key_permissions(tmp_path, monkeypatch):
    secret = tmp_path / "private.key"
    secret.write_text("placeholder")
    secret.chmod(0o644)
    monkeypatch.setenv("NESS_PRIVACY_INGRESS_CLIENT_KEY", str(secret))
    with pytest.raises(TunnelConfigurationError):
        TUNNEL._safe_path("NESS_PRIVACY_INGRESS_CLIENT_KEY", private_key=True)


def test_egress_rejects_source_outside_partner_ingress_allowlist(tmp_path):
    pki = _make_pki(tmp_path)
    ingress_settings, egress_settings = _settings(pki, 12345, 12346, 12347)
    egress_settings = EgressSettings(
        **{**egress_settings.__dict__, "allowed_ingress_cidrs": ("8.8.8.8/32",)}
    )
    bridge = EgressBridge(egress_settings)
    assert bridge._source_allowed(("127.0.0.1", 40000)) is False
    assert bridge._source_allowed(("1.1.1.1", 40000)) is False
    assert bridge._source_allowed(("8.8.8.8", 40000)) is True


def test_connection_limits_rate_limit_new_sessions_per_source_ip(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(TUNNEL.time, "monotonic", lambda: now[0])
    limits = TUNNEL._ConnectionLimits(10, 10, new_per_minute=2, burst=2)
    first = limits.acquire(("8.8.8.8", 1000))
    assert first == "8.8.8.8"
    limits.release(first)
    second = limits.acquire(("8.8.8.8", 1001))
    assert second == "8.8.8.8"
    limits.release(second)
    assert limits.acquire(("8.8.8.8", 1002)) is None
    now[0] += 30.0
    third = limits.acquire(("8.8.8.8", 1003))
    assert third == "8.8.8.8"
    limits.release(third)


def test_public_ingress_rejects_non_tls_before_opening_partner_tunnel(tmp_path):
    pki = _make_pki(tmp_path)

    async def scenario():
        accepted = []

        async def dummy_bridge(reader, writer):
            accepted.append(True)
            writer.close()
            await writer.wait_closed()

        bridge_port = _free_port()
        dummy = await asyncio.start_server(dummy_bridge, "127.0.0.1", bridge_port)
        ingress_port = _free_port()
        ingress_settings = IngressSettings(
            bind_host="127.0.0.1", bind_port=ingress_port,
            egress_host="127.0.0.1", egress_port=bridge_port,
            egress_server_name="bridge-b.test", egress_ca=str(pki["outer_ca"]),
            client_cert=str(pki["client_cert"]), client_key=str(pki["client_key"]),
            max_connections=8, max_connections_per_ip=4,
            new_connections_per_ip_per_minute=120, connection_burst=8,
            handshake_timeout=2, connect_timeout=2, idle_timeout=5,
        )
        ingress = IngressRelay(ingress_settings)
        await ingress.start()
        try:
            for payload in (
                b"GET / HTTP/1.1\r\nHost: invalid\r\n\r\n",
                b"\x16\x03\x03\x00\x20\x01",  # truncated TLS ClientHello preface
            ):
                reader, writer = await asyncio.open_connection("127.0.0.1", ingress_port)
                writer.write(payload)
                await writer.drain()
                # A FIN on the truncated record must close the session immediately.
                writer.write_eof()
                await asyncio.wait_for(reader.read(), timeout=2)
                writer.close()
                await writer.wait_closed()
            await asyncio.sleep(0.05)
            assert accepted == []
        finally:
            await ingress.close()
            dummy.close()
            await dummy.wait_closed()

    asyncio.run(scenario())
