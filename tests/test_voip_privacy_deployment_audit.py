from __future__ import annotations

import datetime as dt
import importlib.util
import sys
from pathlib import Path

import pytest

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_voip_split_privacy_deployment.py"
SPEC = importlib.util.spec_from_file_location("privacy_deployment_audit", SCRIPT)
assert SPEC and SPEC.loader
AUDIT = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = AUDIT
SPEC.loader.exec_module(AUDIT)


def _ca(tmp_path: Path, stem: str):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, stem)])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=2)).not_valid_after(now + dt.timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=True, path_length=1), critical=True)
        .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False,
            key_encipherment=False, data_encipherment=False, key_agreement=False,
            key_cert_sign=True, crl_sign=True, encipher_only=None, decipher_only=None), critical=True)
        .sign(key, hashes.SHA256()))
    path = tmp_path / f"{stem}.ca.pem"
    path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return key, cert, path


def _leaf(tmp_path: Path, stem: str, cn: str, ca_key, ca_cert, *, client=False, self_signed=False):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = dt.datetime.now(dt.timezone.utc)
    issuer = ca_cert.subject if ca_cert else x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
    builder = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)]))
        .issuer_name(issuer).public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=2)).not_valid_after(now + dt.timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([
            ExtendedKeyUsageOID.CLIENT_AUTH if client else ExtendedKeyUsageOID.SERVER_AUTH
        ]), critical=False))
    if not client:
        builder = builder.add_extension(x509.SubjectAlternativeName([x509.DNSName(cn)]), critical=False)
    cert = builder.sign(key if self_signed else ca_key, hashes.SHA256())
    cert_path, key_path = tmp_path / f"{stem}.crt", tmp_path / f"{stem}.key"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()))
    key_path.chmod(0o600)
    return cert_path, key_path


def _fixture(tmp_path: Path):
    # Independent CA chains: bridge server identity and ingress client identity
    # are intentionally separate for each operator and direction.
    a_server_key, a_server_ca, a_server_ca_path = _ca(tmp_path, "operator-a-server-ca")
    b_server_key, b_server_ca, b_server_ca_path = _ca(tmp_path, "operator-b-server-ca")
    a_client_key, a_client_ca, a_client_ca_path = _ca(tmp_path, "operator-a-client-ca")
    b_client_key, b_client_ca, b_client_ca_path = _ca(tmp_path, "operator-b-client-ca")

    a_server_cert, a_server_key_path = _leaf(tmp_path, "bridge-a", "bridge-a.test", a_server_key, a_server_ca)
    b_server_cert, b_server_key_path = _leaf(tmp_path, "bridge-b", "bridge-b.test", b_server_key, b_server_ca)
    a_client_cert, a_client_key_path = _leaf(tmp_path, "ingress-a", "operator-a-ingress", a_client_key, a_client_ca, client=True)
    b_client_cert, b_client_key_path = _leaf(tmp_path, "ingress-b", "operator-b-ingress", b_client_key, b_client_ca, client=True)
    a_turn_cert, a_turn_key = _leaf(tmp_path, "turn-a", "turn-a-via-b.operator-a.test", None, None, self_signed=True)
    b_turn_cert, b_turn_key = _leaf(tmp_path, "turn-b", "turn-b-via-a.operator-b.test", None, None, self_signed=True)

    ingress = {
        "A": {
            "NESS_PRIVACY_INGRESS_PUBLIC_HOSTNAME": "turn-b-via-a.operator-b.test",
            "NESS_PRIVACY_INGRESS_TURN_TLS_DOMAIN_OWNER": "alpha-operator",
            "NESS_PRIVACY_INGRESS_PUBLIC_IP": "1.1.1.1",
            "NESS_PRIVACY_INGRESS_PORT": "5349",
            "NESS_PRIVACY_INGRESS_EGRESS_HOST": "bridge-b.test",
            "NESS_PRIVACY_INGRESS_EGRESS_PORT": "7443",
            "NESS_PRIVACY_INGRESS_EGRESS_SERVER_NAME": "bridge-b.test",
            "NESS_PRIVACY_INGRESS_EGRESS_CA": str(b_server_ca_path),
            "NESS_PRIVACY_INGRESS_CLIENT_CERT": str(a_client_cert),
            "NESS_PRIVACY_INGRESS_CLIENT_KEY": str(a_client_key_path),
        },
        "B": {
            "NESS_PRIVACY_INGRESS_PUBLIC_HOSTNAME": "turn-a-via-b.operator-a.test",
            "NESS_PRIVACY_INGRESS_TURN_TLS_DOMAIN_OWNER": "zeta-operator",
            "NESS_PRIVACY_INGRESS_PUBLIC_IP": "8.8.8.8",
            "NESS_PRIVACY_INGRESS_PORT": "5349",
            "NESS_PRIVACY_INGRESS_EGRESS_HOST": "bridge-a.test",
            "NESS_PRIVACY_INGRESS_EGRESS_PORT": "7443",
            "NESS_PRIVACY_INGRESS_EGRESS_SERVER_NAME": "bridge-a.test",
            "NESS_PRIVACY_INGRESS_EGRESS_CA": str(a_server_ca_path),
            "NESS_PRIVACY_INGRESS_CLIENT_CERT": str(b_client_cert),
            "NESS_PRIVACY_INGRESS_CLIENT_KEY": str(b_client_key_path),
        },
    }
    egress = {
        "A": {
            "NESS_PRIVACY_EGRESS_PUBLIC_HOST": "bridge-a.test",
            "NESS_PRIVACY_EGRESS_PORT": "7443",
            "NESS_PRIVACY_EGRESS_SERVER_CERT": str(a_server_cert),
            "NESS_PRIVACY_EGRESS_SERVER_KEY": str(a_server_key_path),
            "NESS_PRIVACY_EGRESS_CLIENT_CA": str(b_client_ca_path),
            "NESS_PRIVACY_EGRESS_EXPECTED_CLIENT_CN": "operator-b-ingress",
            "NESS_PRIVACY_EGRESS_COTURN_HOST": "127.0.0.1",
            "NESS_PRIVACY_EGRESS_COTURN_PORT": "5350",
            "NESS_PRIVACY_EGRESS_ALLOWED_INGRESS_CIDRS": "8.8.8.8/32",
        },
        "B": {
            "NESS_PRIVACY_EGRESS_PUBLIC_HOST": "bridge-b.test",
            "NESS_PRIVACY_EGRESS_PORT": "7443",
            "NESS_PRIVACY_EGRESS_SERVER_CERT": str(b_server_cert),
            "NESS_PRIVACY_EGRESS_SERVER_KEY": str(b_server_key_path),
            "NESS_PRIVACY_EGRESS_CLIENT_CA": str(a_client_ca_path),
            "NESS_PRIVACY_EGRESS_EXPECTED_CLIENT_CN": "operator-a-ingress",
            "NESS_PRIVACY_EGRESS_COTURN_HOST": "127.0.0.1",
            "NESS_PRIVACY_EGRESS_COTURN_PORT": "5350",
            "NESS_PRIVACY_EGRESS_ALLOWED_INGRESS_CIDRS": "1.1.1.1/32",
        },
    }

    secret_a, secret_b = "a" * 48, "b" * 48
    route_a = {"operator_id": "zeta-operator", "ingress_urls": ["turns:turn-b-via-a.operator-b.test:5349?transport=tcp"],
        "egress_operator_id": "alpha-operator", "egress_relay_ips": ["4.2.2.2"], "turn_secret": secret_b}
    route_b = {"operator_id": "alpha-operator", "ingress_urls": ["turns:turn-a-via-b.operator-a.test:5349?transport=tcp"],
        "egress_operator_id": "zeta-operator", "egress_relay_ips": ["9.9.9.9"], "turn_secret": secret_a}
    app = {
        "NESS_VOIP_TURN_TOPOLOGY": "crossed_split_tls_v2",
        "NESS_VOIP_PRIVACY_RELAY_ROUTES_JSON": __import__("json").dumps([route_a, route_b]),
        "NESS_VOIP_TURN_CREDENTIAL_TTL_SEC": "3600",
        "NESS_VOIP_TURN_CREDENTIAL_RENEW_BEFORE_SEC": "180",
        "NESS_VOIP_IP_MASKING_ENABLED": "0",
        "NESS_VOIP_PRIVACY_CROSS_RELAY_CONFIRMED": "0",
        "NESS_VOIP_TURN_RELAY_GUARDRAILS_CONFIRMED": "0",
    }

    def coturn(cert, key, server_name, secret, relay_ip):
        return {
            "listening-ip": ["127.0.0.1"], "tls-listening-port": ["5350"],
            "cert": [str(cert)], "pkey": [str(key)], "server-name": [server_name],
            "static-auth-secret": [secret], "realm": ["ness.voice"],
            "relay-ip": [relay_ip], "min-port": ["49152"], "max-port": ["65535"],
            "user-quota": ["2"], "total-quota": ["250"], "max-bps": ["32000"],
            "bps-capacity": ["8000000"], "no-udp": [""], "no-tcp": [""],
            "no-dtls": [""], "no-stun": [""], "no-tcp-relay": [""],
            "no-cli": [""], "fingerprint": [""],
            "use-auth-secret": [""], "no-sslv3": [""], "no-tlsv1": [""],
            "no-tlsv1_1": [""], "no-loopback-peers": [""], "no-multicast-peers": [""],
            "denied-peer-ip": [
                "0.0.0.0-255.255.255.255",
                "::-ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff",
                "10.0.0.0-10.255.255.255",
            ],
            "allowed-peer-ip": ["4.2.2.2" if relay_ip == "9.9.9.9" else "9.9.9.9"],
            "log-file": ["/var/log/turnserver/turn.log"],
        }

    turn = {
        "A": coturn(a_turn_cert, a_turn_key, "turn-a-via-b.operator-a.test", secret_a, "9.9.9.9"),
        "B": coturn(b_turn_cert, b_turn_key, "turn-b-via-a.operator-b.test", secret_b, "4.2.2.2"),
    }
    bases = {label: {"ingress": tmp_path, "egress": tmp_path, "turn": tmp_path,
                     "turn_conf": tmp_path / f"{label}.turnserver.conf"} for label in ("A", "B")}
    return app, ingress, egress, turn, bases


def test_crossed_privacy_deployment_audit_accepts_reciprocal_opaque_tls_topology(tmp_path):
    app, ingress, egress, turn, bases = _fixture(tmp_path)
    errors = AUDIT.audit(app, ingress, egress, turn, bases)
    assert errors == []


def test_crossed_privacy_deployment_audit_rejects_wrong_coturn_secret_and_missing_key_path(tmp_path):
    app, ingress, egress, turn, bases = _fixture(tmp_path)
    turn["B"]["static-auth-secret"] = ["x" * 48]
    ingress["A"]["NESS_PRIVACY_INGRESS_CLIENT_KEY"] = ""
    errors = AUDIT.audit(app, ingress, egress, turn, bases)
    assert any("TURN secret" in error for error in errors)
    assert any("private-key path" in error for error in errors)


def test_crossed_privacy_deployment_audit_requires_remote_owned_turn_tls_hostname(tmp_path):
    app, ingress, egress, turn, bases = _fixture(tmp_path)
    ingress["A"]["NESS_PRIVACY_INGRESS_TURN_TLS_DOMAIN_OWNER"] = "zeta-operator"
    errors = AUDIT.audit(app, ingress, egress, turn, bases)
    assert any("TURN TLS hostname must be owned by the remote Coturn operator" in error for error in errors)


def test_deployment_audit_does_not_require_partner_private_keys_in_audit_workspace(tmp_path):
    app, ingress, egress, turn, bases = _fixture(tmp_path)
    private_paths = []
    for config in (ingress["A"], ingress["B"]):
        private_paths.append(Path(config["NESS_PRIVACY_INGRESS_CLIENT_KEY"]))
        config["NESS_PRIVACY_INGRESS_CLIENT_KEY"] = "/operator-local/private/ingress-client.key"
    for label in ("A", "B"):
        private_paths.append(Path(egress[label]["NESS_PRIVACY_EGRESS_SERVER_KEY"]))
        egress[label]["NESS_PRIVACY_EGRESS_SERVER_KEY"] = "/operator-local/private/bridge-server.key"
        private_paths.append(Path(turn[label]["pkey"][0]))
        turn[label]["pkey"] = ["/operator-local/private/coturn.key"]
    for path in private_paths:
        path.unlink(missing_ok=True)
    assert AUDIT.audit(app, ingress, egress, turn, bases) == []


def test_coturn_audit_requires_full_ipv4_and_ipv6_destination_denies(tmp_path):
    app, ingress, egress, turn, bases = _fixture(tmp_path)
    turn["A"]["denied-peer-ip"] = ["10.0.0.0-10.255.255.255"]
    errors = AUDIT.audit(app, ingress, egress, turn, bases)
    assert any("deny all IPv4 and IPv6 peer destinations" in error for error in errors)


def test_coturn_audit_allows_only_the_reciprocal_partner_relay_ips(tmp_path):
    app, ingress, egress, turn, bases = _fixture(tmp_path)
    turn["A"]["allowed-peer-ip"] = ["4.2.2.2", "8.8.4.4"]
    errors = AUDIT.audit(app, ingress, egress, turn, bases)
    assert any("allowed-peer-ip must exactly match the partner Coturn relay IP set" in error for error in errors)


def test_coturn_audit_rejects_cidr_and_range_peer_exceptions(tmp_path):
    app, ingress, egress, turn, bases = _fixture(tmp_path)
    turn["B"]["allowed-peer-ip"] = ["9.9.9.0/24"]
    errors = AUDIT.audit(app, ingress, egress, turn, bases)
    assert any("allowed-peer-ip must exactly match the partner Coturn relay IP set" in error for error in errors)


@pytest.mark.parametrize("missing_option", ["no-stun", "no-tcp-relay"])
def test_coturn_audit_requires_turn_only_udp_media_profile(tmp_path, missing_option):
    app, ingress, egress, turn, bases = _fixture(tmp_path)
    turn["A"].pop(missing_option, None)
    errors = AUDIT.audit(app, ingress, egress, turn, bases)
    assert any(f"Coturn must enable {missing_option}" in error for error in errors)
