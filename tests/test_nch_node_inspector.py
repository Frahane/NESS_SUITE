"""Read-only Fiber node inspector contract tests."""
import json

import pytest

import config
from scripts import inspect_nch_node


class _Response:
    status = 200
    def __init__(self, payload): self.payload = payload
    def __enter__(self): return self
    def __exit__(self, *args): return False
    def read(self): return json.dumps(self.payload).encode("utf-8")


def test_inspector_reports_genesis_and_coin_metadata_without_wallet_access(monkeypatch):
    base = "https://privateness-node.example"
    monkeypatch.setattr(config, "NCH_NODE_URL", base)
    requested = []
    def fake_urlopen(request, timeout):
        requested.append((request.full_url, timeout))
        if request.full_url.endswith("/api/v1/health"):
            return _Response({"fiber": {"display_name": "Privateness",
                                           "ticker": "NESS", "coin_hours_ticker": "NCH"},
                              "version": {"version": "test-node"}})
        return _Response({"header": {"seq": 0, "block_hash": "a" * 64}})
    monkeypatch.setattr(inspect_nch_node.urllib.request, "urlopen", fake_urlopen)
    result = inspect_nch_node.inspect()
    assert result["genesis_hash"] == "a" * 64
    assert result["coin_name"] == "privateness"
    assert result["ticker"] == "NESS"
    assert result["coin_hours_ticker"] == "NCH"
    assert result["node_version"] == "test-node"
    assert requested[0][0] == base + "/api/v1/health"
    assert requested[1][0].startswith(base + "/api/v1/block?")


def test_inspector_fails_when_genesis_hash_is_missing_or_malformed(monkeypatch):
    monkeypatch.setattr(config, "NCH_NODE_URL", "https://privateness-node.example")
    monkeypatch.setattr(inspect_nch_node.urllib.request, "urlopen", lambda request, timeout: (
        _Response({"fiber": {"name": "privateness"}})
        if request.full_url.endswith("/api/v1/health")
        else _Response({"header": {"seq": 0, "block_hash": "not-a-genesis-hash"}})
    ))
    with pytest.raises(RuntimeError, match="valid sequence-0 genesis"):
        inspect_nch_node.inspect()


def test_inspector_requires_configured_node_origin(monkeypatch):
    monkeypatch.setattr(config, "NCH_NODE_URL", "")
    with pytest.raises(RuntimeError, match="NCH_NODE_URL is empty"):
        inspect_nch_node.inspect()
