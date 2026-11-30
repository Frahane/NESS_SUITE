"""Behavioral tests for the NESS Voice pre-authentication request ceiling."""
import voip


class FakeRequest:
    method = "POST"
    path = "/api/voip/wallet"
    content_length = 12
    headers = {"X-Device-Id": "attacker-controlled-device-value"}


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload
        self.status_code = 200
        self.headers = {}


class FakeApp:
    def __init__(self):
        self.routes = {}
        self.before_hooks = []

    def route(self, path, methods=None):
        def decorator(function):
            self.routes[path] = function
            return function
        return decorator

    def before_request(self, function):
        self.before_hooks.append(function)
        return function


def test_pre_auth_rate_guard_is_ip_scoped_and_precedes_route_execution(monkeypatch):
    monkeypatch.setattr(voip, "init_voip_schema", lambda: None)
    monkeypatch.setattr(voip, "_start_push_dispatcher", lambda: None)
    request = FakeRequest()
    app = FakeApp()
    events = []
    ip_allowed = True

    def rate_global(action, limit=100, window=60):
        events.append(("global", action, limit, window))
        return True

    def rate_ok(key, limit=10, window=60):
        events.append(("ip", key, limit, window))
        return ip_allowed

    def rate_key(action):
        # This mirrors the application contract: action + trusted client IP only.
        return f"{action}:203.0.113.10"

    voip.register(app, {
        "request": request,
        "jsonify": FakeResponse,
        "get_db": lambda: None,
        "_rate_ok": rate_ok,
        "_rate_key": rate_key,
        "_rate_global": rate_global,
        "HAS_FLASK": False,
        "render_template": None,
    })

    assert len(app.before_hooks) == 1
    guard = app.before_hooks[0]
    assert guard() is None
    assert events == [
        ("global", "voip_pre_auth", 12000, 60),
        ("ip", "voip_pre_auth:203.0.113.10", 600, 60),
    ]
    # A caller-supplied X-Device-Id never appears in the limiter key.
    assert all("attacker-controlled" not in str(event) for event in events)

    events.clear()
    ip_allowed = False
    result = guard()
    assert isinstance(result, FakeResponse)
    assert result.status_code == 429
    assert result.headers["Retry-After"] == "60"
    assert result.payload["success"] is False
