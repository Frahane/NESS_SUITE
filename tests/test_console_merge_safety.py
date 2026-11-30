import os
from types import SimpleNamespace
import console


def request(remote="127.0.0.1", host="127.0.0.1:5000", headers=None):
    return SimpleNamespace(remote_addr=remote, host=host, headers=headers or {})


def test_console_controls_default_closed(monkeypatch):
    monkeypatch.delenv("CONSOLE_CONTROL", raising=False)
    assert console._control_allowed(request()) is False


def test_console_control_rejects_forwarded_loopback(monkeypatch):
    monkeypatch.setenv("CONSOLE_CONTROL", "1")
    assert console._control_allowed(request(headers={"X-Forwarded-For": "127.0.0.1"})) is False


def test_console_control_requires_loopback_host(monkeypatch):
    monkeypatch.setenv("CONSOLE_CONTROL", "1")
    assert console._control_allowed(request(host="evil.example:5000")) is False


def test_console_control_requires_loopback_peer(monkeypatch):
    monkeypatch.setenv("CONSOLE_CONTROL", "1")
    assert console._control_allowed(request(remote="192.168.1.2")) is False


def test_local_probe_requires_loopback_host_not_just_loopback_peer():
    # DNS rebinding: the TCP peer is loopback, but the Host is attacker-controlled.
    assert console._is_local_request(request(remote="127.0.0.1", host="rebind.attacker.example:5000")) is False
    assert console._is_local_request(request(remote="127.0.0.1", host="127.0.0.1:5000")) is True


def test_local_probe_accepts_ipv6_loopback_host():
    assert console._is_local_request(request(remote="::1", host="[::1]:5000")) is True


def test_console_control_unknown_value_is_fail_closed(monkeypatch):
    monkeypatch.setenv("CONSOLE_CONTROL", "enabled-ish")
    assert console._control_allowed(request()) is False


def test_console_control_requires_explicit_true_value(monkeypatch):
    monkeypatch.setenv("CONSOLE_CONTROL", "1")
    assert console._control_allowed(request()) is True


def test_smtp_stop_is_not_advertised_until_lifecycle_exists():
    controls = console._controls({"smtp_available": True})
    assert controls["tempmail"]["start"] is True
    assert controls["tempmail"]["stop"] is False


class _FakeResponse(dict):
    def __init__(self, payload):
        super().__init__(payload)
        self.headers = {}

    @property
    def payload(self):
        return dict(self)


class _FakeApp:
    def __init__(self):
        self.routes = {}
        self.before = None

    def before_request(self, fn):
        self.before = fn
        return fn

    def route(self, path, methods=None):
        def decorator(fn):
            self.routes[path] = fn
            return fn
        return decorator


class _MutableRequest:
    def __init__(self):
        self.remote_addr = "127.0.0.1"
        self.host = "rebind.attacker.example:5000"
        self.headers = {}
        self.args = {}
        self.path = "/api/console/status"

    def get_json(self, silent=False):
        return {}


def test_status_endpoint_does_not_probe_on_dns_rebinding(monkeypatch):
    req = _MutableRequest()
    app = _FakeApp()
    monkeypatch.setattr(console, "_install_tee", lambda: None)
    monkeypatch.setattr(console, "_detect", lambda _deps: (_ for _ in ()).throw(AssertionError("probe executed")))
    console._cache["data"] = None
    console.register(app, {
        "jsonify": _FakeResponse,
        "request": req,
        "_rate_ok": lambda *args, **kwargs: True,
        "_rate_key": lambda name: name,
        "smtp_available": False,
    })

    response = app.routes["/api/console/status"]()
    assert response.payload["probes"] is False
    assert response.payload["components"] == {}
    assert response.headers["Cache-Control"].startswith("no-store")
