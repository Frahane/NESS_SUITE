import io
import json
import urllib.error

import pytest

import app as payment_app


class _Response:
    status = 200

    def __init__(self, payload):
        self._payload = json.dumps(payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self._payload


def test_pinned_explorer_request_does_not_fall_through_to_another_mirror(monkeypatch):
    monkeypatch.setattr(payment_app, "NESS_EXPLORER_URLS", [
        "https://node-a.test", "https://node-b.test"
    ])
    called = []

    def fake_urlopen(request, timeout):
        called.append(request.full_url)
        return _Response({"block": "ok"})

    monkeypatch.setattr(payment_app.urllib.request, "urlopen", fake_urlopen)
    payload, base = payment_app._explorer_get(
        "/api/block", {"seq": 50}, base_url="https://node-a.test"
    )
    assert payload == {"block": "ok"}
    assert base == "https://node-a.test"
    assert called == ["https://node-a.test/api/block?seq=50"]


def test_untrusted_explorer_base_is_rejected_before_network_access(monkeypatch):
    monkeypatch.setattr(payment_app, "NESS_EXPLORER_URLS", ["https://node-a.test"])
    monkeypatch.setattr(
        payment_app.urllib.request,
        "urlopen",
        lambda *args, **kwargs: pytest.fail("network must not be called"),
    )
    with pytest.raises(payment_app.PaymentVerificationError, match="Untrusted explorer"):
        payment_app._explorer_get("/api/block", base_url="https://attacker.test")


def test_pinned_block_404_is_not_misreported_from_another_mirror(monkeypatch):
    monkeypatch.setattr(payment_app, "NESS_EXPLORER_URLS", [
        "https://node-a.test", "https://node-b.test"
    ])
    called = []

    def fake_urlopen(request, timeout):
        called.append(request.full_url)
        raise urllib.error.HTTPError(request.full_url, 404, "not found", {}, io.BytesIO())

    monkeypatch.setattr(payment_app.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(payment_app.PaymentVerificationError, match="Required explorer endpoint"):
        payment_app._explorer_get(
            "/api/block", {"seq": 50}, base_url="https://node-a.test"
        )
    assert called == ["https://node-a.test/api/block?seq=50"]
