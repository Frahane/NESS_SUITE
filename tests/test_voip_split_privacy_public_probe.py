from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

MODULE_PATH = Path(__file__).resolve().parents[1] / "scripts" / "probe_voip_split_privacy_public.py"
SPEC = importlib.util.spec_from_file_location("ness_split_privacy_public_probe", MODULE_PATH)
PROBE = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
sys.modules[SPEC.name] = PROBE
SPEC.loader.exec_module(PROBE)


def test_public_probe_accepts_crossed_turns_tls_tcp_url():
    endpoint = PROBE.parse_endpoint("turns:turn-b-via-a.operator-b.example.net:5349?transport=tcp")
    assert endpoint.hostname == "turn-b-via-a.operator-b.example.net"
    assert endpoint.port == 5349


@pytest.mark.parametrize("url", [
    "turn:turn-b.operator-b.example.net:5349?transport=tcp",
    "turns:turn-b.operator-b.example.net:3478?transport=tcp",
    "turns:turn-b.operator-b.example.net:5349?transport=udp",
    "turns:user:pass@turn-b.operator-b.example.net:5349?transport=tcp",
    "https://turn-b.operator-b.example.net:5349?transport=tcp",
])
def test_public_probe_rejects_non_contract_endpoint_urls(url):
    with pytest.raises(ValueError):
        PROBE.parse_endpoint(url)


def test_public_probe_requires_unique_global_expected_ingress_ips():
    assert PROBE.parse_expected_ips(["1.1.1.1", "2606:4700:4700::1111"]) == {
        "1.1.1.1", "2606:4700:4700::1111"
    }
    with pytest.raises(ValueError):
        PROBE.parse_expected_ips(["10.0.0.1"])
    with pytest.raises(ValueError):
        PROBE.parse_expected_ips(["1.1.1.1", "1.1.1.1"])


def test_public_probe_rejects_cidr_and_empty_expected_ingress_ip_list():
    with pytest.raises(ValueError):
        PROBE.parse_expected_ips(["1.1.1.0/24"])
    with pytest.raises(ValueError):
        PROBE.parse_expected_ips([])
