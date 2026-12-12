"""Direct Fiber node routing and cross-chain settlement guards."""
from __future__ import annotations

import json

import pytest

import app as payment_app
import config

BASE = "https://node.privateness.example"
GENESIS = "a" * 64


@pytest.fixture(autouse=True)
def _legacy_chain_identity_contract(monkeypatch):
    # These historical cases explicitly exercise the opt-in strict policy.
    # Separate source-bound cases below cover the new default payment mode.
    monkeypatch.setattr(payment_app, "NCH_PAYMENT_CHAIN_IDENTITY_MODE", "strict-genesis")


class _Response:
    status = 200
    def __init__(self, payload, final_url=None): self.payload, self.final_url = payload, final_url
    def __enter__(self): return self
    def __exit__(self, *args): return False
    def read(self): return json.dumps(self.payload).encode()
    def geturl(self): return self.final_url or self.requested_url


def test_direct_node_mode_maps_explorer_contract_to_versioned_node_api(monkeypatch):
    seen = []
    monkeypatch.setattr(payment_app, "NCH_NODE_URL", BASE)
    monkeypatch.setattr(payment_app, "NESS_EXPLORER_URLS", ["https://old-mirror.example"])
    def fake_urlopen(req, timeout):
        seen.append(req.full_url)
        response = _Response({"ok": True})
        response.requested_url = req.full_url
        return response
    monkeypatch.setattr(payment_app.urllib.request, "urlopen", fake_urlopen)
    payment_app._explorer_get("/api/health")
    payment_app._explorer_get("/api/transaction", {"txid": "b" * 64})
    payment_app._explorer_get("/api/block", {"seq": 0})
    assert seen == [
        BASE + "/api/v1/health",
        BASE + "/api/v1/transaction?txid=" + "b" * 64,
        BASE + "/api/v1/block?seq=0",
    ]


def test_public_explorer_is_trusted_fallback_even_when_preferred_node_is_configured(monkeypatch):
    monkeypatch.setattr(payment_app, "NCH_NODE_URL", BASE)
    monkeypatch.setattr(payment_app, "NESS_EXPLORER_URLS", ["https://old-mirror.example"])
    monkeypatch.setattr(payment_app.urllib.request, "urlopen", lambda req, timeout: _Response(
        {"ok": True}, req.full_url
    ))
    payload, selected = payment_app._explorer_get("/api/health", base_url="https://old-mirror.example")
    assert payload == {"ok": True}
    assert selected == "https://old-mirror.example"


def test_preferred_private_node_falls_back_to_public_explorer_on_unavailability(monkeypatch):
    import urllib.error
    monkeypatch.setattr(payment_app, "NCH_NODE_URL", BASE)
    mirror = "https://public-explorer.example"
    monkeypatch.setattr(payment_app, "NESS_EXPLORER_URLS", [mirror])
    seen = []

    def fake_urlopen(req, timeout):
        seen.append(req.full_url)
        if req.full_url.startswith(BASE):
            raise urllib.error.HTTPError(req.full_url, 404, "not found", {}, None)
        response = _Response({"ok": True})
        response.requested_url = req.full_url
        return response

    monkeypatch.setattr(payment_app.urllib.request, "urlopen", fake_urlopen)
    payload, selected = payment_app._explorer_get("/api/health")
    assert payload == {"ok": True}
    assert selected == mirror
    assert seen == [BASE + "/api/v1/health", mirror + "/api/health"]


def test_transaction_proof_never_fails_over_after_source_is_selected(monkeypatch):
    import urllib.error
    monkeypatch.setattr(payment_app, "NCH_NODE_URL", BASE)
    mirror = "https://public-explorer.example"
    monkeypatch.setattr(payment_app, "NESS_EXPLORER_URLS", [mirror])
    seen = []

    def fake_urlopen(req, timeout):
        seen.append(req.full_url)
        raise urllib.error.URLError("offline")

    monkeypatch.setattr(payment_app.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(payment_app.ExplorerUnavailable):
        payment_app._explorer_get("/api/health", base_url=BASE)
    assert seen == [BASE + "/api/v1/health"]


def test_chain_identity_requires_exact_configured_genesis_and_metadata(monkeypatch):
    monkeypatch.setattr(payment_app, "NCH_CHAIN_GENESIS_HASH", GENESIS)
    monkeypatch.setattr(payment_app, "NCH_CHAIN_EXPECTED_COIN_NAME", "privateness")
    monkeypatch.setattr(payment_app, "NCH_CHAIN_EXPECTED_TICKER", "NESS")
    monkeypatch.setattr(payment_app, "NCH_CHAIN_EXPECTED_HOURS_TICKER", "NCH")
    health = {"fiber": {"name": "privateness", "ticker": "NESS", "coin_hours_ticker": "NCH"}}
    monkeypatch.setattr(payment_app, "_explorer_get", lambda path, query=None, *, base_url=None: (health, BASE))
    monkeypatch.setattr(payment_app, "fetch_block", lambda seq, base=None: ({
        "header": {"seq": 0, "block_hash": GENESIS}, "body": {"txns": []}
    }, BASE))
    result = payment_app.verify_nch_chain_identity(BASE, GENESIS)
    assert result == {
        "genesis_hash": GENESIS, "coin_name": "privateness", "ticker": "NESS",
        "hours_ticker": "NCH", "node_url": BASE,
        "chain_source_url": BASE, "chain_source_mode": "public-explorer", "identity_mode": "strict-genesis",
    }


def test_chain_identity_accepts_intent_snapshot_without_dotenv_genesis(monkeypatch):
    monkeypatch.setattr(payment_app, "NCH_CHAIN_GENESIS_HASH", "")
    monkeypatch.setattr(payment_app, "NCH_CHAIN_EXPECTED_COIN_NAME", "privateness")
    monkeypatch.setattr(payment_app, "NCH_CHAIN_EXPECTED_TICKER", "NESS")
    monkeypatch.setattr(payment_app, "NCH_CHAIN_EXPECTED_HOURS_TICKER", "NCH")
    health = {"fiber": {"display_name": "Privateness", "ticker": "NESS", "coin_hours_ticker": "NCH"}}
    monkeypatch.setattr(payment_app, "_explorer_get", lambda path, query=None, *, base_url=None: (health, BASE))
    monkeypatch.setattr(payment_app, "fetch_block", lambda seq, base=None: ({
        "header": {"seq": 0, "block_hash": GENESIS}, "body": {"txns": []}
    }, BASE))
    result = payment_app.verify_nch_chain_identity(BASE, GENESIS)
    assert result["genesis_hash"] == GENESIS
    assert result["chain_source_mode"] == "public-explorer"


def test_chain_identity_rejects_wrong_intent_network_before_node_lookup(monkeypatch):
    monkeypatch.setattr(payment_app, "NCH_CHAIN_GENESIS_HASH", GENESIS)
    monkeypatch.setattr(payment_app, "_explorer_get", lambda *a, **k: pytest.fail("node must not be queried"))
    with pytest.raises(payment_app.PaymentVerificationError, match="different blockchain"):
        payment_app.verify_nch_chain_identity(BASE, "b" * 64)


def test_chain_identity_rejects_wrong_genesis_and_wrong_coin_hours_ticker(monkeypatch):
    monkeypatch.setattr(payment_app, "NCH_CHAIN_GENESIS_HASH", GENESIS)
    monkeypatch.setattr(payment_app, "NCH_CHAIN_EXPECTED_COIN_NAME", "")
    monkeypatch.setattr(payment_app, "NCH_CHAIN_EXPECTED_TICKER", "")
    monkeypatch.setattr(payment_app, "NCH_CHAIN_EXPECTED_HOURS_TICKER", "NCH")
    monkeypatch.setattr(payment_app, "_explorer_get", lambda *a, **k: ({
        "fiber": {"name": "fibercoin", "ticker": "FBR", "coin_hours_ticker": "FCH"}
    }, BASE))
    with pytest.raises(payment_app.PaymentVerificationError, match="coin-hours ticker"):
        payment_app.verify_nch_chain_identity(BASE, GENESIS)

    monkeypatch.setattr(payment_app, "NCH_CHAIN_EXPECTED_HOURS_TICKER", "FCH")
    monkeypatch.setattr(payment_app, "fetch_block", lambda seq, base=None: ({
        "header": {"seq": 0, "block_hash": "c" * 64}
    }, BASE))
    with pytest.raises(payment_app.PaymentVerificationError, match="genesis hash"):
        payment_app.verify_nch_chain_identity(BASE, GENESIS)


def test_chain_identity_refuses_missing_genesis_pin(monkeypatch):
    monkeypatch.setattr(payment_app, "NCH_CHAIN_GENESIS_HASH", "")
    monkeypatch.setattr(payment_app, "_explorer_get", lambda *a, **k: pytest.fail("node must not be queried"))
    with pytest.raises(payment_app.PaymentVerificationError, match="NCH_CHAIN_GENESIS_HASH"):
        payment_app.verify_nch_chain_identity(BASE)


def test_node_origin_parser_rejects_credentials_and_non_origin_paths():
    assert config._normalise_node_origin("https://NODE.example:6660/") == "https://node.example:6660"
    assert config._normalise_node_origin("") == ""
    for invalid in ("ftp://node.example", "https://user:pass@node.example",
                    "https://node.example/api/v1", "https://node.example?x=1",
                    "https://node.example/#fragment"):
        with pytest.raises(ValueError):
            config._normalise_node_origin(invalid)


def test_chain_identity_rejects_legacy_intent_without_snapshot(monkeypatch):
    monkeypatch.setattr(payment_app, "NCH_CHAIN_GENESIS_HASH", GENESIS)
    monkeypatch.setattr(payment_app, "_explorer_get", lambda *a, **k: pytest.fail("legacy unbound intent must fail before node lookup"))
    with pytest.raises(payment_app.PaymentVerificationError, match="not bound to a valid blockchain genesis"):
        payment_app.verify_nch_chain_identity(BASE, None)


def test_direct_node_mode_rejects_cross_origin_redirect(monkeypatch):
    monkeypatch.setattr(payment_app, "NCH_NODE_URL", BASE)
    monkeypatch.setattr(payment_app.urllib.request, "urlopen", lambda req, timeout: _Response(
        {"fiber": {"name": "attacker"}}, "https://attacker.example/api/v1/health"
    ))
    with pytest.raises(payment_app.PaymentVerificationError, match="redirected outside"):
        payment_app._explorer_get("/api/health")


def test_direct_node_mode_rejects_same_origin_endpoint_rewrite(monkeypatch):
    monkeypatch.setattr(payment_app, "NCH_NODE_URL", BASE)
    monkeypatch.setattr(payment_app.urllib.request, "urlopen", lambda req, timeout: _Response(
        {"fiber": {"name": "privateness"}}, BASE + "/unexpected"
    ))
    with pytest.raises(payment_app.PaymentVerificationError, match="redirected outside"):
        payment_app._explorer_get("/api/health")


def test_chain_identity_accepts_fiber_health_display_name(monkeypatch):
    monkeypatch.setattr(payment_app, "NCH_CHAIN_GENESIS_HASH", GENESIS)
    monkeypatch.setattr(payment_app, "NCH_CHAIN_EXPECTED_COIN_NAME", "privateness")
    monkeypatch.setattr(payment_app, "NCH_CHAIN_EXPECTED_TICKER", "NESS")
    monkeypatch.setattr(payment_app, "NCH_CHAIN_EXPECTED_HOURS_TICKER", "NCH")
    health = {"fiber": {"display_name": "Privateness", "ticker": "NESS", "coin_hours_ticker": "NCH"}}
    monkeypatch.setattr(payment_app, "_explorer_get", lambda path, query=None, *, base_url=None: (health, BASE))
    monkeypatch.setattr(payment_app, "fetch_block", lambda seq, base=None: ({
        "header": {"seq": 0, "block_hash": GENESIS}
    }, BASE))
    result = payment_app.verify_nch_chain_identity(BASE, GENESIS)
    assert result["coin_name"] == "privateness"


def test_direct_node_mode_rejects_redirect_that_changes_query(monkeypatch):
    monkeypatch.setattr(payment_app, "NCH_NODE_URL", BASE)
    monkeypatch.setattr(payment_app.urllib.request, "urlopen", lambda req, timeout: _Response(
        {"ok": True}, BASE + "/api/v1/transaction?txid=" + "c" * 64
    ))
    with pytest.raises(payment_app.PaymentVerificationError, match="redirected outside"):
        payment_app._explorer_get("/api/transaction", {"txid": "b" * 64})


def test_source_bound_identity_is_selected_source_only_and_never_requires_health_or_genesis(monkeypatch):
    monkeypatch.setattr(payment_app, "NCH_PAYMENT_CHAIN_IDENTITY_MODE", "source-bound")
    monkeypatch.setattr(payment_app, "NCH_CHAIN_GENESIS_HASH", "a" * 64)
    monkeypatch.setattr(payment_app, "_explorer_get", lambda *a, **k: pytest.fail("source-bound identity must not make a health/genesis call"))
    result = payment_app.verify_nch_chain_identity(BASE, "b" * 64)
    assert result["identity_mode"] == "source-bound"
    assert result["genesis_hash"] == ""
    assert result["chain_source_url"] == BASE


def test_transaction_and_block_fetchers_use_compact_documented_payloads(monkeypatch):
    calls = []
    monkeypatch.setattr(payment_app, "NCH_NODE_URL", "")
    monkeypatch.setattr(payment_app, "NESS_EXPLORER_URLS", ["https://explorer.test"])

    def fake_get(path, query=None, *, base_url=None):
        calls.append((path, dict(query or {}), base_url))
        if path == "/api/transaction":
            return ({"status": {"confirmed": True, "unconfirmed": False, "unknown": False,
                               "height": 6, "block_seq": 100},
                     "txn": {"txid": "a" * 64, "outputs": []}}, "https://explorer.test")
        return ({"header": {"seq": 100}, "body": {"txns": []}}, "https://explorer.test")

    monkeypatch.setattr(payment_app, "_explorer_get", fake_get)
    payment_app.fetch_transaction("a" * 64)
    payment_app.fetch_block(100, "https://explorer.test")
    assert calls == [
        ("/api/transaction", {"txid": "a" * 64}, None),
        ("/api/block", {"seq": 100}, "https://explorer.test"),
    ]
