import json
import os
from pathlib import Path

import pytest

from scripts import inspect_nch_chain as inspector

GENESIS = "a" * 64
HEAD = "b" * 64


def health_payload(name="privateness", ticker="NESS", hours="NCH"):
    return {
        "coin": "ness",
        "fiber": {"name": name, "ticker": ticker, "coin_hours_ticker": hours},
        "blockchain": {"head": {"seq": 123, "block_hash": HEAD}},
    }


def genesis_payload(genesis=GENESIS):
    return {"header": {"seq": 0, "block_hash": genesis}}


def configure_explorer(monkeypatch, urls=None, current_hash=""):
    monkeypatch.setattr(inspector.config, "NCH_NODE_URL", "")
    monkeypatch.setattr(
        inspector.config,
        "NESS_EXPLORER_URLS",
        urls or ["https://ness-explorer.test"],
    )
    monkeypatch.setattr(inspector.config, "NCH_CHAIN_GENESIS_HASH", current_hash)
    monkeypatch.setattr(inspector.config, "NCH_CHAIN_EXPECTED_COIN_NAME", "privateness")
    monkeypatch.setattr(inspector.config, "NCH_CHAIN_EXPECTED_TICKER", "NESS")
    monkeypatch.setattr(inspector.config, "NCH_CHAIN_EXPECTED_HOURS_TICKER", "NCH")


def test_inspector_uses_public_explorer_without_any_local_node(monkeypatch):
    configure_explorer(monkeypatch)
    calls = []

    def fake_get_json(url, timeout):
        calls.append(url)
        if url.endswith("/api/health"):
            return health_payload()
        assert "/api/block?" in url and "seq=0" in url
        return genesis_payload()

    monkeypatch.setattr(inspector, "_get_json", fake_get_json)
    result = inspector.inspect()
    assert result["source_mode"] == "public-explorer"
    assert result["source_url"] == "https://ness-explorer.test"
    assert result["genesis_hash"] == GENESIS
    assert len(calls) == 2


def test_inspector_prefers_direct_node_only_when_explicitly_configured(monkeypatch):
    configure_explorer(monkeypatch)
    monkeypatch.setattr(inspector.config, "NCH_NODE_URL", "http://127.0.0.1:6660")
    calls = []

    def fake_get_json(url, timeout):
        calls.append(url)
        if url.endswith("/api/v1/health"):
            return health_payload()
        return genesis_payload()

    monkeypatch.setattr(inspector, "_get_json", fake_get_json)
    result = inspector.inspect()
    assert result["source_mode"] == "direct-node"
    assert result["source_url"] == "http://127.0.0.1:6660"
    assert all("/api/v1/" in url for url in calls)



def test_inspector_falls_back_to_public_explorer_when_preferred_remote_node_is_unavailable(monkeypatch):
    configure_explorer(monkeypatch, ["https://ness-explorer.test"])
    monkeypatch.setattr(inspector.config, "NCH_NODE_URL", "https://remote-node.privateness.test")
    calls = []

    def fake_get_json(url, timeout):
        calls.append(url)
        if "remote-node" in url:
            raise inspector.ChainInspectionError("Chain API is unreachable: URLError")
        return health_payload() if url.endswith("/api/health") else genesis_payload()

    monkeypatch.setattr(inspector, "_get_json", fake_get_json)
    result = inspector.inspect()
    assert result["source_mode"] == "public-explorer"
    assert result["source_url"] == "https://ness-explorer.test"
    assert result["preferred_node_failed_over"] is True
    assert any("/api/v1/health" in url for url in calls)
    assert any("/api/health" in url for url in calls)

def test_html_or_incompatible_explorer_is_skipped_for_a_valid_json_mirror(monkeypatch):
    configure_explorer(monkeypatch, [
        "https://explorer-frontend.test",
        "https://ness-explorer.test",
    ])

    def fake_get_json(url, timeout):
        if "explorer-frontend" in url:
            raise inspector.ChainInspectionError("Endpoint is not a JSON API")
        return health_payload() if url.endswith("/api/health") else genesis_payload()

    monkeypatch.setattr(inspector, "_get_json", fake_get_json)
    result = inspector.inspect()
    assert result["source_url"] == "https://ness-explorer.test"
    assert len(result["compatible_mirrors"]) == 1
    assert "not a JSON API" in result["unavailable_or_incompatible_mirrors"][0]


def test_identity_mismatch_is_not_hidden_by_failing_over(monkeypatch):
    configure_explorer(monkeypatch, ["https://wrong-network.test", "https://ness-explorer.test"])

    def fake_get_json(url, timeout):
        if url.endswith("/api/health"):
            return health_payload(ticker="OTHER")
        return genesis_payload()

    monkeypatch.setattr(inspector, "_get_json", fake_get_json)
    with pytest.raises(inspector.ChainIdentityMismatch, match="coin ticker"):
        inspector.inspect()


def test_mirrors_with_conflicting_genesis_are_rejected(monkeypatch):
    configure_explorer(monkeypatch, ["https://one.test", "https://two.test"])

    def fake_get_json(url, timeout):
        if url.endswith("/api/health"):
            return health_payload()
        return genesis_payload(GENESIS if "one.test" in url else "c" * 64)

    monkeypatch.setattr(inspector, "_get_json", fake_get_json)
    with pytest.raises(inspector.ChainIdentityMismatch, match="disagree"):
        inspector.inspect()


def test_configured_genesis_mismatch_is_not_overwritten(monkeypatch):
    configure_explorer(monkeypatch, current_hash="d" * 64)

    def fake_get_json(url, timeout):
        return health_payload() if url.endswith("/api/health") else genesis_payload()

    monkeypatch.setattr(inspector, "_get_json", fake_get_json)
    with pytest.raises(inspector.ChainIdentityMismatch, match="differs"):
        inspector.inspect()


def test_write_genesis_updates_dotenv_atomically_and_preserves_other_settings(tmp_path):
    path = tmp_path / ".env"
    path.write_text("NCH_NODE_URL=\nNCH_ACCOUNT_XPUB=keep-me\nNCH_CHAIN_GENESIS_HASH=old\n", encoding="utf-8")
    inspector.write_genesis_to_dotenv(path, GENESIS)
    content = path.read_text(encoding="utf-8")
    assert "NCH_NODE_URL=\n" in content
    assert "NCH_ACCOUNT_XPUB=keep-me\n" in content
    assert f"NCH_CHAIN_GENESIS_HASH={GENESIS}\n" in content
    assert content.count("NCH_CHAIN_GENESIS_HASH=") == 1
    assert path.stat().st_mode & 0o777 == 0o600


def test_write_genesis_refuses_duplicate_keys(tmp_path):
    path = tmp_path / ".env"
    path.write_text("NCH_CHAIN_GENESIS_HASH=old\nNCH_CHAIN_GENESIS_HASH=older\n", encoding="utf-8")
    with pytest.raises(inspector.ChainInspectionError, match="duplicate"):
        inspector.write_genesis_to_dotenv(path, GENESIS)


def test_duplicate_chain_settings_are_detected(tmp_path):
    path = tmp_path / ".env"
    path.write_text("NCH_NODE_URL=\nNCH_NODE_URL=http://127.0.0.1:6660\n", encoding="utf-8")
    assert inspector._dotenv_duplicate_keys(path) == ["NCH_NODE_URL"]


def test_explorer_origin_must_be_https_and_have_no_path_or_credentials():
    assert inspector._validate_origin("https://ness-explorer.test/") == "https://ness-explorer.test"
    with pytest.raises(inspector.ChainInspectionError):
        inspector._validate_origin("http://ness-explorer.test")
    with pytest.raises(inspector.ChainInspectionError):
        inspector._validate_origin("https://user:pass@ness-explorer.test")
    with pytest.raises(inspector.ChainInspectionError):
        inspector._validate_origin("https://ness-explorer.test/api")


def test_node_origin_allows_loopback_http_but_not_remote_http():
    assert inspector._validate_origin("http://127.0.0.1:6660", allow_local_http=True) == "http://127.0.0.1:6660"
    with pytest.raises(inspector.ChainInspectionError):
        inspector._validate_origin("http://node.example:6660", allow_local_http=True)


def test_get_json_refuses_redirects_without_following_them(monkeypatch):
    import urllib.error

    class FakeOpener:
        def open(self, request, timeout):
            raise urllib.error.HTTPError(request.full_url, 302, "redirect", {}, None)

    monkeypatch.setattr(inspector.urllib.request, "build_opener", lambda *_handlers: FakeOpener())
    with pytest.raises(inspector.ChainInspectionError, match="redirected"):
        inspector._get_json("https://ness-explorer.test/api/health", 8)


def test_json_inspector_rejects_html_content_type(monkeypatch):
    class Headers:
        def get_content_type(self):
            return "text/html"

    class Response:
        status = 200
        headers = Headers()

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def geturl(self):
            return "https://ness-explorer.test/api/health"

        def read(self):
            return b"{\"ok\":true}"

    class FakeOpener:
        def open(self, request, timeout):
            return Response()

    monkeypatch.setattr(inspector.urllib.request, "build_opener", lambda *_handlers: FakeOpener())
    with pytest.raises(inspector.ChainInspectionError, match="not a JSON API"):
        inspector._get_json("https://ness-explorer.test/api/health", 8)


def test_runtime_chain_discovery_rejects_duplicate_critical_dotenv_keys(monkeypatch, tmp_path):
    configure_explorer(monkeypatch)
    monkeypatch.setattr(inspector.config, "BASE_DIR", tmp_path)
    (tmp_path / ".env").write_text(
        "NCH_NODE_URL=\nNCH_NODE_URL=https://another-node.example\n",
        encoding="utf-8",
    )
    with pytest.raises(inspector.ChainInspectionError, match="Duplicate critical .env settings"):
        inspector.inspect_configured_chain()
