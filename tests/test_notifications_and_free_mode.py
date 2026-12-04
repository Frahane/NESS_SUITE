import sqlite3

import notifications
import voip


def make_outbox_db():
    db = sqlite3.connect(":memory:")
    db.execute("""
        CREATE TABLE ness_push_subscriptions (
            subscription_id TEXT PRIMARY KEY,
            device_id TEXT NOT NULL,
            services_json TEXT NOT NULL,
            revoked_at REAL
        )
    """)
    db.execute("""
        CREATE TABLE ness_notification_outbox (
            event_id TEXT PRIMARY KEY,
            dedupe_key TEXT NOT NULL UNIQUE,
            device_id TEXT NOT NULL,
            service TEXT NOT NULL,
            event_type TEXT NOT NULL,
            expires_at REAL NOT NULL,
            state TEXT NOT NULL DEFAULT 'pending',
            attempts INTEGER NOT NULL DEFAULT 0,
            next_attempt_at REAL NOT NULL,
            lease_until REAL,
            created_at REAL NOT NULL,
            last_error TEXT
        )
    """)
    return db


def test_notification_outbox_rejects_invalid_device_and_event(monkeypatch):
    monkeypatch.setattr(notifications, "_push_configured", lambda: True)
    db = make_outbox_db()
    db.execute("INSERT INTO ness_push_subscriptions VALUES('sub','A' || printf('%031d',0),'[\"tempmail\"]',NULL)")
    assert notifications.enqueue_notification(db, "short", "tempmail", "new_message") is False
    assert notifications.enqueue_notification(db, "A" * 32, "unknown", "new_message") is False
    assert notifications.enqueue_notification(db, "A" * 32, "pay", "payment_pending") is False
    assert db.execute("SELECT COUNT(*) FROM ness_notification_outbox").fetchone()[0] == 0


def test_notification_outbox_is_idempotent_by_business_event(monkeypatch):
    monkeypatch.setattr(notifications, "_push_configured", lambda: True)
    db = make_outbox_db()
    device = "A" * 32
    db.execute("INSERT INTO ness_push_subscriptions VALUES(?,?,?,NULL)", ("sub", device, '["pay"]'))
    assert notifications.enqueue_notification(
        db, device, "pay", "payment_received", dedupe_key="pay:invoice-paid:42:tx"
    ) is True
    assert notifications.enqueue_notification(
        db, device, "pay", "payment_received", dedupe_key="pay:invoice-paid:42:tx"
    ) is False
    row = db.execute(
        "SELECT device_id,service,event_type,state FROM ness_notification_outbox"
    ).fetchone()
    assert row == (device, "pay", "payment_received", "pending")


def test_notification_endpoint_allowlist_rejects_untrusted_targets():
    assert notifications._endpoint_allowed("https://updates.push.services.mozilla.com/x")
    assert notifications._endpoint_allowed("https://fcm.googleapis.com/x")
    assert not notifications._endpoint_allowed("http://fcm.googleapis.com/x")
    assert not notifications._endpoint_allowed("https://127.0.0.1/x")
    assert not notifications._endpoint_allowed("https://attacker.example/x")
    assert not notifications._endpoint_allowed("https://fcm.googleapis.com.evil.example/x")


def test_voice_prepaid_is_off_by_default(monkeypatch):
    monkeypatch.delenv("NESS_VOIP_PREPAID_REQUIRED", raising=False)
    assert voip._voip_prepaid_required() is False


def test_voice_prepaid_switch_is_explicit(monkeypatch):
    for value in ("1", "true", "yes", "on"):
        monkeypatch.setenv("NESS_VOIP_PREPAID_REQUIRED", value)
        assert voip._voip_prepaid_required() is True
    for value in ("0", "false", "no", "off", "unexpected"):
        monkeypatch.setenv("NESS_VOIP_PREPAID_REQUIRED", value)
        assert voip._voip_prepaid_required() is False


def test_free_calling_tick_updates_marker_without_wallet_or_ledger(monkeypatch):
    """Free mode must not require, reserve, or touch any NCH wallet table."""
    monkeypatch.setenv("NESS_VOIP_PREPAID_REQUIRED", "0")
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE voip_calls(call_id TEXT PRIMARY KEY, last_billed_at REAL)")
    db.execute("INSERT INTO voip_calls(call_id,last_billed_at) VALUES('call-free',NULL)")
    voip._tick_billing(db, {"call_id": "call-free"}, 1234.5)
    assert db.execute("SELECT last_billed_at FROM voip_calls WHERE call_id='call-free'").fetchone()[0] == 1234.5
    # No ledger or wallet tables are created or queried in free mode.
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "voip_wallets" not in tables
    assert "voip_ledger" not in tables


def test_notification_outbox_accepts_only_documented_product_events(monkeypatch):
    monkeypatch.setattr(notifications, "_push_configured", lambda: True)
    db = make_outbox_db()
    device = "B" * 32
    db.execute("INSERT INTO ness_push_subscriptions VALUES(?,?,?,NULL)", ("sub", device, '["tempmail","burn","pay","ssh","storage","wormhole"]'))
    cases = [
        ("tempmail", "new_message"),
        ("burn", "drop_accessed"),
        ("pay", "payment_received"),
        ("ssh", "key_activated"),
        ("ssh", "license_activated"),
        ("storage", "object_created"),
        ("wormhole", "license_activated"),
    ]
    for index, (service, event_type) in enumerate(cases):
        assert notifications.enqueue_notification(
            db, device, service, event_type, dedupe_key=f"test:{index}"
        ) is True
    assert db.execute("SELECT COUNT(*) FROM ness_notification_outbox").fetchone()[0] == len(cases)


def test_notification_outbox_skips_devices_without_service_opt_in(monkeypatch):
    monkeypatch.setattr(notifications, "_push_configured", lambda: True)
    db = make_outbox_db()
    device = "C" * 32
    db.execute("INSERT INTO ness_push_subscriptions VALUES(?,?,?,NULL)", ("sub", device, '["burn"]'))
    assert notifications.enqueue_notification(db, device, "tempmail", "new_message") is False
    assert db.execute("SELECT COUNT(*) FROM ness_notification_outbox").fetchone()[0] == 0


def test_suite_notifications_do_not_unsubscribe_shared_browser_transport():
    runtime = (notifications.__file__.rsplit("/", 1)[0] + "/static/js/ness-suite-runtime.js")
    voice = (notifications.__file__.rsplit("/", 1)[0] + "/static/js/voip.js")
    with open(runtime, encoding="utf-8") as handle:
        runtime_source = handle.read()
    with open(voice, encoding="utf-8") as handle:
        voice_source = handle.read()
    # Product-level opt-out must revoke only its server association. The
    # browser PushSubscription is shared by Voice and suite event producers.
    assert "subscription.unsubscribe()" not in runtime_source
    assert "subscription.unsubscribe()" not in voice_source
    assert "never unsubscribe" in voice_source


def test_service_worker_does_not_navigate_unrelated_window_for_suite_event():
    from pathlib import Path
    sw = Path(notifications.__file__).resolve().parent / "static" / "service-worker.js"
    source = sw.read_text(encoding="utf-8")
    assert "Never navigate an unrelated existing app window" in source
    assert "matchesDestination(clientUrl.pathname)" in source
    assert "await self.clients.openWindow(APP_URL)" in source



def test_notification_preference_filter_handles_internal_test_event():
    assert notifications._service_preference_allows(["burn"], "system", "test")
    assert notifications._service_preference_allows(["tempmail", "pay"], "system", "test")
    assert not notifications._service_preference_allows([], "system", "test")
    assert not notifications._service_preference_allows(["burn"], "pay", "payment_received")
    assert notifications._service_preference_allows(["pay"], "pay", "payment_received")


def test_test_notification_requires_exact_active_opted_in_endpoint(monkeypatch):
    monkeypatch.setattr(notifications, "_push_configured", lambda: True)
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE ness_push_subscriptions (
            subscription_id TEXT PRIMARY KEY, device_id TEXT NOT NULL,
            endpoint TEXT NOT NULL, services_json TEXT NOT NULL, revoked_at REAL
        );
        CREATE TABLE ness_notification_outbox (
            event_id TEXT PRIMARY KEY, dedupe_key TEXT NOT NULL UNIQUE,
            device_id TEXT NOT NULL, service TEXT NOT NULL, event_type TEXT NOT NULL,
            target_subscription_id TEXT, expires_at REAL NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
            attempts INTEGER NOT NULL DEFAULT 0, next_attempt_at REAL NOT NULL,
            lease_until REAL, created_at REAL NOT NULL, last_error TEXT
        );
    """)
    device = "D" * 32
    endpoint = "https://fcm.googleapis.com/fcm/send/device-token"
    db.execute("INSERT INTO ness_push_subscriptions VALUES(?,?,?,?,NULL)",
               ("sub-1", device, endpoint, '["tempmail","pay"]'))
    event_id = notifications.enqueue_test_notification(db, device, endpoint)
    assert isinstance(event_id, str) and len(event_id) >= 20
    assert notifications.enqueue_test_notification(db, "bad", endpoint) is None
    assert notifications.enqueue_test_notification(db, device, "https://attacker.example/push") is None
    assert notifications.enqueue_test_notification(db, device, "https://fcm.googleapis.com/fcm/send/not-registered") is None
    row = db.execute("SELECT service,event_type,target_subscription_id,expires_at,state FROM ness_notification_outbox").fetchone()
    assert row[0:2] == ("system", "test")
    assert row[2] == "sub-1"
    assert 0 < row[3] - __import__("time").time() <= 300
    assert row[4] == "pending"
    db.close()


def test_notification_schema_migrates_existing_outbox_for_subscription_scoped_test_events(monkeypatch, tmp_path):
    db_path = tmp_path / "legacy-push.sqlite3"
    monkeypatch.setattr(notifications, "DB_PATH", str(db_path))
    db = sqlite3.connect(str(db_path))
    db.executescript("""
        CREATE TABLE ness_push_subscriptions (
            subscription_id TEXT PRIMARY KEY, device_id TEXT NOT NULL, endpoint TEXT NOT NULL UNIQUE,
            p256dh TEXT NOT NULL, auth_secret TEXT NOT NULL, services_json TEXT NOT NULL,
            created_at REAL NOT NULL, updated_at REAL NOT NULL, last_success_at REAL, revoked_at REAL
        );
        CREATE TABLE ness_notification_outbox (
            event_id TEXT PRIMARY KEY, dedupe_key TEXT NOT NULL UNIQUE, device_id TEXT NOT NULL,
            service TEXT NOT NULL, event_type TEXT NOT NULL, expires_at REAL NOT NULL,
            state TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
            next_attempt_at REAL NOT NULL, lease_until REAL, created_at REAL NOT NULL, last_error TEXT
        );
    """)
    db.commit(); db.close()
    notifications.init_schema()
    db = sqlite3.connect(str(db_path))
    columns = {row[1] for row in db.execute("PRAGMA table_info(ness_notification_outbox)")}
    index_names = {row[1] for row in db.execute("PRAGMA index_list(ness_notification_outbox)")}
    client_receipt_columns = {row[1] for row in db.execute("PRAGMA table_info(ness_notification_client_receipts)")}
    receipt_columns = {row[1] for row in db.execute("PRAGMA table_info(ness_native_suite_notification_receipts)")}
    receipt_indexes = {row[1] for row in db.execute("PRAGMA index_list(ness_native_suite_notification_receipts)")}
    assert "target_subscription_id" in columns
    assert "idx_ness_notification_target" in index_names
    assert {"event_id", "stage", "created_at"}.issubset(client_receipt_columns)
    assert {"event_id", "device_id", "provider", "received_at", "opened_at", "updated_at"}.issubset(receipt_columns)
    assert "idx_ness_native_suite_receipt_device" in receipt_indexes
    db.close()


def test_test_alert_dispatch_is_scoped_to_the_exact_requesting_subscription(monkeypatch, tmp_path):
    import sys
    import types
    from types import SimpleNamespace

    db_path = tmp_path / "push-test-endpoint.sqlite3"
    monkeypatch.setattr(notifications, "DB_PATH", str(db_path))
    monkeypatch.setattr(notifications, "_push_configured", lambda: True)
    monkeypatch.setattr(notifications, "_decrypt_auth_secret", lambda _value: "a" * 22)
    monkeypatch.setenv("NESS_VOIP_VAPID_PRIVATE_KEY", "/unused/test-private.pem")
    monkeypatch.setenv("NESS_VOIP_VAPID_SUBJECT", "mailto:ops@example.org")
    endpoints = [
        "https://fcm.googleapis.com/fcm/send/test-a",
        "https://updates.push.services.mozilla.com/wpush/v2/test-b",
    ]
    calls = []
    def fake_webpush(**kwargs):
        calls.append(kwargs["subscription_info"]["endpoint"])
        return SimpleNamespace(status_code=201)
    monkeypatch.setitem(sys.modules, "pywebpush", types.SimpleNamespace(webpush=fake_webpush))
    notifications.init_schema()
    db = sqlite3.connect(str(db_path)); db.row_factory = sqlite3.Row
    device = "T" * 32; now = __import__("time").time()
    for sid, endpoint in zip(("sub-a", "sub-b"), endpoints):
        db.execute("""INSERT INTO ness_push_subscriptions
            (subscription_id,device_id,endpoint,p256dh,auth_secret,services_json,created_at,updated_at)
            VALUES(?,?,?,?,?,?,?,?)""",
            (sid, device, endpoint, "p256dh", "encrypted-auth", '["pay"]', now, now))
    test_event_id = notifications.enqueue_test_notification(db, device, endpoints[0])
    assert isinstance(test_event_id, str) and len(test_event_id) >= 20
    db.commit(); db.close()
    notifications._dispatch_once()
    assert calls == [endpoints[0]]
    db = sqlite3.connect(str(db_path))
    row = db.execute("SELECT state,target_subscription_id FROM ness_notification_outbox").fetchone()
    assert row == ("sent", "sub-a")
    db.close()


def test_push_dispatch_does_not_resend_to_already_successful_subscription(monkeypatch, tmp_path):
    import os
    import sys
    import types
    from types import SimpleNamespace

    db_path = tmp_path / "push.sqlite3"
    monkeypatch.setattr(notifications, "DB_PATH", str(db_path))
    monkeypatch.setattr(notifications, "_push_configured", lambda: True)
    monkeypatch.setattr(notifications, "_decrypt_auth_secret", lambda _value: "a" * 22)
    monkeypatch.setenv("NESS_VOIP_VAPID_PRIVATE_KEY", "/unused/test-private.pem")
    monkeypatch.setenv("NESS_VOIP_VAPID_SUBJECT", "mailto:ops@example.org")

    calls = []
    endpoint_a = "https://fcm.googleapis.com/fcm/send/device-a"
    endpoint_b = "https://updates.push.services.mozilla.com/wpush/v2/device-b"
    failed_once = {endpoint_b: False}

    def fake_webpush(**kwargs):
        endpoint = kwargs["subscription_info"]["endpoint"]
        assert kwargs["timeout"] == notifications._PUSH_HTTP_TIMEOUT_SECONDS
        calls.append(endpoint)
        if endpoint == endpoint_b and not failed_once[endpoint_b]:
            failed_once[endpoint_b] = True
            raise TimeoutError("simulated provider timeout")
        return SimpleNamespace(status_code=201)

    monkeypatch.setitem(sys.modules, "pywebpush", types.SimpleNamespace(webpush=fake_webpush))
    notifications.init_schema()
    db = sqlite3.connect(str(db_path))
    device = "E" * 32
    now = __import__("time").time()
    for sid, endpoint in (("sub-a", endpoint_a), ("sub-b", endpoint_b)):
        db.execute("""INSERT INTO ness_push_subscriptions
            (subscription_id,device_id,endpoint,p256dh,auth_secret,services_json,created_at,updated_at)
            VALUES(?,?,?,?,?,?,?,?)""",
            (sid, device, endpoint, "p256dh", "encrypted-auth", '["pay"]', now, now))
    db.execute("""INSERT INTO ness_notification_outbox
        (event_id,dedupe_key,device_id,service,event_type,expires_at,state,attempts,next_attempt_at,created_at)
        VALUES(?,?,?,?,?,?,'pending',0,?,?)""",
        ("event-test-001", "pay:test-retry-once", device, "pay", "payment_received", now + 3600, now, now))
    db.commit()
    db.close()

    notifications._dispatch_once()
    db = sqlite3.connect(str(db_path))
    state = db.execute("SELECT state FROM ness_notification_outbox WHERE event_id='event-test-001'").fetchone()[0]
    assert state == "pending"  # one subscription failed transiently
    db.execute("UPDATE ness_notification_outbox SET next_attempt_at=0 WHERE event_id='event-test-001'")
    db.commit()
    db.close()

    notifications._dispatch_once()
    db = sqlite3.connect(str(db_path))
    state = db.execute("SELECT state FROM ness_notification_outbox WHERE event_id='event-test-001'").fetchone()[0]
    outcomes = db.execute("SELECT subscription_id,outcome FROM ness_notification_attempts ORDER BY id").fetchall()
    db.close()

    assert state == "sent"
    assert calls.count(endpoint_a) == 1  # never duplicate the successful first send
    assert calls.count(endpoint_b) == 2  # retry only the failed endpoint
    assert [row[1] for row in outcomes].count("sent") == 2
    assert [row[1] for row in outcomes].count("failed") == 1


def test_notifications_are_integrated_only_on_documented_business_commit_paths():
    from pathlib import Path
    root = Path(notifications.__file__).resolve().parent
    checks = {
        "app.py": ('"tempmail", "new_message"', "messages"),
        "burn.py": ('"burn", "drop_accessed"', "download_count = download_count + 1"),
        "invoice.py": ('"pay", "payment_received"', "SET status = 'paid'"),
        "ssh.py": ('"ssh", event_type', '"key_activated"'),
    }
    sources = {name: (root / name).read_text(encoding="utf-8") for name in checks}
    assert all(a in sources[name] and b in sources[name] for name, (a, b) in checks.items())
    worker = (root / "static/service-worker.js").read_text(encoding="utf-8")
    for key in ("tempmail:new_message", "burn:drop_accessed", "pay:payment_received", "ssh:key_activated", "ssh:license_activated", "storage:object_created", "wormhole:license_activated", "system:test"):
        assert key in worker
    runtime = (root / "static/js/ness-suite-runtime.js").read_text(encoding="utf-8")
    assert "NativeShellContext" in runtime or "isNativeShellContext" in runtime
    assert "native_service_notifications" in (root / "notifications.py").read_text(encoding="utf-8")


def test_notification_test_api_queues_only_for_registered_selected_endpoint(monkeypatch):
    from types import SimpleNamespace

    class FakeApp:
        def __init__(self):
            self.routes = {}
        def route(self, path, methods=None):
            def register(func):
                self.routes[(path, tuple(methods or ("GET",)))] = func
                return func
            return register

    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE ness_push_subscriptions (
            subscription_id TEXT PRIMARY KEY, device_id TEXT NOT NULL,
            endpoint TEXT NOT NULL UNIQUE, p256dh TEXT NOT NULL,
            auth_secret TEXT NOT NULL, services_json TEXT NOT NULL,
            created_at REAL NOT NULL, updated_at REAL NOT NULL,
            last_success_at REAL, revoked_at REAL
        );
        CREATE TABLE ness_notification_outbox (
            event_id TEXT PRIMARY KEY, dedupe_key TEXT NOT NULL UNIQUE,
            device_id TEXT NOT NULL, service TEXT NOT NULL, event_type TEXT NOT NULL,
            target_subscription_id TEXT, expires_at REAL NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
            attempts INTEGER NOT NULL DEFAULT 0, next_attempt_at REAL NOT NULL,
            lease_until REAL, created_at REAL NOT NULL, last_error TEXT
        );
        CREATE TABLE ness_notification_client_receipts (
            event_id TEXT NOT NULL, stage TEXT NOT NULL,
            created_at REAL NOT NULL, PRIMARY KEY(event_id,stage)
        );
        CREATE TABLE ness_notification_attempts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_id TEXT NOT NULL,
            subscription_id TEXT NOT NULL,
            attempted_at REAL NOT NULL,
            outcome TEXT NOT NULL,
            http_status INTEGER
        );
    """)
    device = "F" * 32
    endpoint = "https://fcm.googleapis.com/fcm/send/test-device"
    db.execute("INSERT INTO ness_push_subscriptions VALUES(?,?,?,?,?,?,?,?,NULL,NULL)",
               ("sub-test", device, endpoint, "p256dh", "auth", '["pay"]', 1, 1))
    db.commit()
    app = FakeApp()
    request_body = {"endpoint": endpoint}
    request = SimpleNamespace(
        headers={"X-Device-Id": device},
        get_json=lambda silent=True: request_body,
    )
    deps = {
        "request": request,
        "jsonify": lambda value: value,
        "get_db": lambda: db,
        "_rate_ok": lambda *args, **kwargs: True,
        "_rate_global": lambda *args, **kwargs: True,
        "_rate_key": lambda action: action,
    }
    monkeypatch.setattr(notifications, "_deps", deps)
    monkeypatch.setattr(notifications, "_push_configured", lambda: True)
    notifications._mount_routes(app)
    handler = app.routes[("/api/notifications/test", ("POST",))]
    payload, status = handler()
    assert status == 202
    assert payload["success"] is True and payload["queued"] is True
    assert isinstance(payload["event_id"], str) and len(payload["event_id"]) >= 20
    assert tuple(db.execute("SELECT service,event_type FROM ness_notification_outbox").fetchone()) == ("system", "test")

    request_body.clear(); request_body.update({"event_id": payload["event_id"]})
    status_handler = app.routes[("/api/notifications/test/status", ("POST",))]
    status_payload = status_handler()
    assert status_payload["success"] is True and status_payload["state"] == "pending"

    receipt_handler = app.routes[("/api/notifications/test/receipt", ("POST",))]
    request_body["stage"] = "notification_posted"
    receipt_payload = receipt_handler()
    assert receipt_payload["success"] is True and receipt_payload["recorded"] is True
    status_payload = status_handler()
    assert status_payload["client_receipt"] == "notification_posted"

    request_body["stage"] = "untrusted_stage"
    rejected_receipt = receipt_handler()
    if isinstance(rejected_receipt, tuple):
        rejected_receipt = rejected_receipt[0]
    assert rejected_receipt["success"] is False
    db.close()


def test_temp_mail_legacy_notification_binding_is_non_transferring_contract():
    from pathlib import Path
    root = Path(notifications.__file__).resolve().parent
    app_source = (root / "app.py").read_text(encoding="utf-8")
    client_source = (root / "static/js/app.js").read_text(encoding="utf-8")
    assert '@app.route("/api/mailbox/<token>/claim-device", methods=["POST"])' in app_source
    assert "WHERE id=? AND (device_id IS NULL OR device_id='')" in app_source
    assert "notification_binding" in app_source
    assert 'data.notification_binding === "legacy_unbound"' in client_source
    assert "mailbox access remains intact" in client_source


def test_home_device_settings_svg_has_explicit_non_distorted_geometry():
    from pathlib import Path
    root = Path(notifications.__file__).resolve().parent
    home = (root / "templates/suite.html").read_text(encoding="utf-8")
    css = (root / "static/css/suite-home.css").read_text(encoding="utf-8")
    assert 'class="suite-action-icon" viewBox="0 0 24 24"' in home
    assert 'preserveAspectRatio="xMidYMid meet"' in home
    assert "aspect-ratio: 1 / 1" in css
    assert "flex: 0 0 18px" in css


def test_notification_dispatch_uses_single_event_lease_and_bounded_parallel_fanout():
    assert notifications._PUSH_HTTP_TIMEOUT_SECONDS == 10
    assert notifications._PUSH_MAX_CONCURRENT_ENDPOINTS == 8
    assert notifications._PUSH_EVENT_LEASE_SECONDS >= 60
    import inspect
    source = inspect.getsource(notifications._dispatch_once)
    assert "ORDER BY created_at LIMIT 1" in source
    assert "ThreadPoolExecutor(max_workers=_PUSH_MAX_CONCURRENT_ENDPOINTS" in source
    assert "as_completed(future_map)" in source


def test_storage_and_wormhole_notification_producers_are_in_business_commit_paths():
    from pathlib import Path
    root = Path(notifications.__file__).resolve().parent
    storage = (root / "storage.py").read_text(encoding="utf-8")
    wormhole = (root / "wormhole.py").read_text(encoding="utf-8")
    app = (root / "app.py").read_text(encoding="utf-8")
    store_block = storage[storage.index("def _store("):storage.index('@app.route("/api/storage/create"', storage.index("def _store("))]
    assert '"storage", "object_created"' in store_block
    assert store_block.index('"storage", "object_created"') < store_block.index("db.commit()")
    verify_start = wormhole.index('@app.route("/api/wormhole/verify"')
    verify_block = wormhole[verify_start:wormhole.index('# Page routes', verify_start)]
    assert '"wormhole", "license_activated"' in verify_block
    assert verify_block.index('"wormhole", "license_activated"') < verify_block.index("db.commit()")
    dep_start = app.index("wormhole_product.register")
    dep_end = app.index("ssh_product.register", dep_start)
    assert '"_enqueue_notification": notifications_product.enqueue_notification' in app[dep_start:dep_end]


def test_notification_configuration_advertises_only_the_supported_six_service_sources():
    from pathlib import Path
    root = Path(notifications.__file__).resolve().parent
    source = (root / "notifications.py").read_text(encoding="utf-8")
    runtime = (root / "static/js/ness-suite-runtime.js").read_text(encoding="utf-8")
    for service in ("tempmail", "burn", "pay", "ssh", "storage", "wormhole"):
        assert service in notifications._ALLOWED_SERVICES
        assert f"id: '{service}'" in runtime
        assert f'"id": "{service}"' in source
    assert '"native_service_notifications": (' in source
    assert '"native_ios_service_notifications": _native_suite_transport_configured("apns")' in source


def test_notification_owner_key_parser_extracts_only_matching_namespaced_device_ids():
    device = "A" * 32
    assert notifications.device_id_from_owner_key("burn:" + device, "burn") == device
    assert notifications.device_id_from_owner_key("inv:" + device, "inv") == device
    assert notifications.device_id_from_owner_key("ssh:" + device, "ssh") == device
    assert notifications.device_id_from_owner_key("stg:" + device, "stg") == device
    assert notifications.device_id_from_owner_key(device, "burn") == ""
    assert notifications.device_id_from_owner_key("invoice:" + device, "inv") == ""
    assert notifications.device_id_from_owner_key("burn:" + device + ":tail", "burn") == ""


def test_all_namespaced_notification_producers_use_the_strict_owner_key_parser():
    from pathlib import Path
    root = Path(notifications.__file__).resolve().parent
    expected = {
        "burn.py": ('"burn"', '"burn", "drop_accessed"'),
        "invoice.py": ('"inv"', '"pay", "payment_received"'),
        "ssh.py": ('"ssh"', '"ssh", event_type'),
        "storage.py": ('"stg"', '"storage", "object_created"'),
    }
    for filename, (namespace_call, event_contract) in expected.items():
        source = (root / filename).read_text(encoding="utf-8")
        assert "device_id_from_owner_key" in source, filename
        assert namespace_call in source, filename
        assert event_contract in source, filename
    # Each outbox insertion remains inside the corresponding business commit.
    burn = (root / "burn.py").read_text(encoding="utf-8")
    event = burn.index('"burn", "drop_accessed"')
    assert event < burn.index("db.commit()", event)
    invoice = (root / "invoice.py").read_text(encoding="utf-8")
    event = invoice.index('"pay", "payment_received"')
    assert event < invoice.index("db.commit()", event)


def test_native_suite_service_allowlist_is_sorted_and_rejects_duplicates():
    assert notifications._native_suite_services(["pay", "tempmail"]) == ["pay", "tempmail"]
    assert notifications._native_suite_services_hash(["pay", "tempmail"]) == notifications._native_suite_services_hash(["tempmail", "pay"])
    import pytest
    with pytest.raises(ValueError):
        notifications._native_suite_services(["pay", "pay"])
    with pytest.raises(ValueError):
        notifications._native_suite_services(["system"])
    with pytest.raises(ValueError):
        notifications._native_suite_services([])


def test_native_suite_token_envelope_is_separate_and_authenticated(monkeypatch):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    key = b"N" * 32
    monkeypatch.setattr(notifications, "AESGCM", AESGCM)
    monkeypatch.setattr(notifications, "_native_suite_storage_key", lambda: key)
    envelope = notifications._native_suite_encrypt_token("fcm-token-12345678", "nd_" + "A" * 27, "fcm")
    assert notifications._native_suite_decrypt_token(envelope, "nd_" + "A" * 27, "fcm") == "fcm-token-12345678"
    import pytest
    with pytest.raises(Exception):
        notifications._native_suite_decrypt_token(envelope, "nd_" + "B" * 27, "fcm")


def test_native_suite_outbox_queues_without_web_push_configuration(monkeypatch):
    monkeypatch.setattr(notifications, "_push_configured", lambda: False)
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE ness_push_subscriptions(subscription_id TEXT PRIMARY KEY,device_id TEXT,services_json TEXT,revoked_at REAL);
        CREATE TABLE voip_native_devices(device_id TEXT PRIMARY KEY,state TEXT NOT NULL);
        CREATE TABLE ness_native_suite_push_registrations(device_id TEXT PRIMARY KEY,services_json TEXT,state TEXT NOT NULL);
        CREATE TABLE ness_native_suite_notification_outbox(
            event_id TEXT PRIMARY KEY,dedupe_key TEXT NOT NULL,device_id TEXT NOT NULL,service TEXT NOT NULL,
            event_type TEXT NOT NULL,expires_at REAL NOT NULL,state TEXT NOT NULL DEFAULT 'pending',
            attempts INTEGER NOT NULL DEFAULT 0,next_attempt_at REAL NOT NULL,lease_until REAL,created_at REAL NOT NULL,
            last_error TEXT,UNIQUE(device_id,dedupe_key));
    """)
    device = "A" * 32
    db.execute("INSERT INTO voip_native_devices(device_id,state) VALUES(?, 'active')", (device,))
    db.execute("INSERT INTO ness_native_suite_push_registrations(device_id,services_json,state) VALUES(?,?, 'active')",
               (device, '["pay"]'))
    assert notifications.enqueue_notification(db, device, "pay", "payment_received", "pay:invoice:1") is True
    assert notifications.enqueue_notification(db, device, "pay", "payment_received", "pay:invoice:1") is False
    row = db.execute("SELECT device_id,service,event_type,state FROM ness_native_suite_notification_outbox").fetchone()
    assert tuple(row) == (device, "pay", "payment_received", "pending")
    # A service with no native consent must not create a native event.
    assert notifications.enqueue_notification(db, device, "tempmail", "new_message", "tempmail:message:2") is False


def _make_native_suite_dispatch_db(path):
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE voip_native_devices(
            device_id TEXT PRIMARY KEY, platform TEXT NOT NULL, app_id TEXT NOT NULL,
            state TEXT NOT NULL
        );
        CREATE TABLE ness_native_suite_push_registrations(
            registration_id TEXT PRIMARY KEY, device_id TEXT NOT NULL, wallet_id TEXT NOT NULL,
            platform TEXT NOT NULL, app_id TEXT NOT NULL, provider TEXT NOT NULL,
            token_ciphertext TEXT NOT NULL, token_hash TEXT NOT NULL, services_json TEXT NOT NULL,
            consent_version TEXT NOT NULL, consented_at REAL NOT NULL, created_at REAL NOT NULL,
            updated_at REAL NOT NULL, last_success_at REAL, state TEXT NOT NULL, revoked_at REAL
        );
        CREATE TABLE ness_native_suite_notification_outbox(
            event_id TEXT PRIMARY KEY, dedupe_key TEXT NOT NULL, device_id TEXT NOT NULL,
            service TEXT NOT NULL, event_type TEXT NOT NULL, expires_at REAL NOT NULL,
            state TEXT NOT NULL, attempts INTEGER NOT NULL, next_attempt_at REAL NOT NULL,
            lease_until REAL, lease_token TEXT, created_at REAL NOT NULL, last_error TEXT
        );
        CREATE TABLE ness_native_suite_notification_attempts(
            id INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT NOT NULL, device_id TEXT NOT NULL,
            provider TEXT NOT NULL, attempted_at REAL NOT NULL, outcome TEXT NOT NULL, http_status INTEGER
        );
        CREATE TABLE ness_native_suite_push_challenges(
            challenge_id TEXT PRIMARY KEY, expires_at REAL NOT NULL, consumed_at REAL
        );
        CREATE TABLE ness_native_suite_push_nonces(
            device_id TEXT NOT NULL, nonce_hash TEXT NOT NULL, created_at REAL NOT NULL,
            PRIMARY KEY(device_id,nonce_hash)
        );
    """)
    return db


def test_native_suite_dispatch_records_provider_acceptance_not_device_delivery(monkeypatch, tmp_path):
    import sys
    import time
    import types
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    path = tmp_path / "native-suite-dispatch.sqlite3"
    db = _make_native_suite_dispatch_db(path)
    device = "nd_" + "A" * 27
    now = time.time()
    db.execute("INSERT INTO voip_native_devices VALUES(?,?,?,'active')", (device, "android", "network.privateness.nesssuite"))
    db.execute(
        "INSERT INTO ness_native_suite_push_registrations VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("reg-1", device, "nv_" + "B" * 27, "android", "network.privateness.nesssuite", "fcm",
         "opaque", "a" * 64, '["pay"]', "suite-alerts-v1", now, now, now, None, "active", None),
    )
    db.execute(
        "INSERT INTO ness_native_suite_notification_outbox VALUES(?,?,?,?,?,?,'pending',0,?,NULL,NULL,?,NULL)",
        ("evt-1", "pay:invoice:1", device, "pay", "payment_received", now + 600, now - 1, now),
    )
    db.commit()
    db.close()

    monkeypatch.setattr(notifications, "DB_PATH", str(path))
    monkeypatch.setattr(notifications, "_native_suite_transport_configured", lambda provider: provider == "fcm")
    monkeypatch.setattr(notifications, "_native_suite_decrypt_token", lambda *_: "fcm-token-test-123")
    calls = []
    transport = types.ModuleType("native_suite_push_delivery")
    def send(provider, token, app_id, payload, ttl):
        calls.append((provider, token, app_id, payload, ttl))
        return "accepted", 200
    transport.send = send
    monkeypatch.setitem(sys.modules, "native_suite_push_delivery", transport)

    notifications._native_suite_dispatch_once()
    db = sqlite3.connect(path)
    state = db.execute("SELECT state FROM ness_native_suite_notification_outbox WHERE event_id='evt-1'").fetchone()[0]
    outcome, status = db.execute("SELECT outcome,http_status FROM ness_native_suite_notification_attempts WHERE event_id='evt-1'").fetchone()
    last_success = db.execute("SELECT last_success_at FROM ness_native_suite_push_registrations WHERE device_id=?", (device,)).fetchone()[0]
    db.close()
    assert len(calls) == 1
    assert calls[0][0:3] == ("fcm", "fcm-token-test-123", "network.privateness.nesssuite")
    assert calls[0][3] == {
        "type": "ness_suite_notification", "service": "pay", "event_type": "payment_received",
        "event_id": "evt-1", "expires_at": str(int(now + 600)),
    }
    assert state == "provider_accepted"
    assert (outcome, status) == ("accepted", 200)
    assert last_success is not None


def test_native_suite_dispatch_retries_transient_provider_failure(monkeypatch, tmp_path):
    import sys
    import time
    import types
    path = tmp_path / "native-suite-retry.sqlite3"
    db = _make_native_suite_dispatch_db(path)
    device = "nd_" + "C" * 27
    now = time.time()
    db.execute("INSERT INTO voip_native_devices VALUES(?,?,?,'active')", (device, "android", "network.privateness.nesssuite"))
    db.execute(
        "INSERT INTO ness_native_suite_push_registrations VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("reg-2", device, "nv_" + "D" * 27, "android", "network.privateness.nesssuite", "fcm",
         "opaque", "b" * 64, '["tempmail"]', "suite-alerts-v1", now, now, now, None, "active", None),
    )
    db.execute(
        "INSERT INTO ness_native_suite_notification_outbox VALUES(?,?,?,?,?,?,'pending',0,?,NULL,NULL,?,NULL)",
        ("evt-2", "tempmail:message:2", device, "tempmail", "new_message", now + 600, now - 1, now),
    )
    db.commit()
    db.close()
    monkeypatch.setattr(notifications, "DB_PATH", str(path))
    monkeypatch.setattr(notifications, "_native_suite_transport_configured", lambda provider: True)
    monkeypatch.setattr(notifications, "_native_suite_decrypt_token", lambda *_: "fcm-token-test-456")
    transport = types.ModuleType("native_suite_push_delivery")
    transport.send = lambda *_: ("retry", 503)
    monkeypatch.setitem(sys.modules, "native_suite_push_delivery", transport)

    notifications._native_suite_dispatch_once()
    db = sqlite3.connect(path)
    state, attempts, next_attempt = db.execute(
        "SELECT state,attempts,next_attempt_at FROM ness_native_suite_notification_outbox WHERE event_id='evt-2'"
    ).fetchone()
    db.close()
    assert state == "pending"
    assert attempts == 1
    assert next_attempt > now


def test_native_suite_dispatch_suppresses_if_service_consent_was_removed(monkeypatch, tmp_path):
    import time
    path = tmp_path / "native-suite-consent.sqlite3"
    db = _make_native_suite_dispatch_db(path)
    device = "nd_" + "E" * 27
    now = time.time()
    db.execute("INSERT INTO voip_native_devices VALUES(?,?,?,'active')", (device, "android", "network.privateness.nesssuite"))
    db.execute(
        "INSERT INTO ness_native_suite_push_registrations VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("reg-3", device, "nv_" + "F" * 27, "android", "network.privateness.nesssuite", "fcm",
         "opaque", "c" * 64, '["tempmail"]', "suite-alerts-v1", now, now, now, None, "active", None),
    )
    db.execute(
        "INSERT INTO ness_native_suite_notification_outbox VALUES(?,?,?,?,?,?,'pending',0,?,NULL,NULL,?,NULL)",
        ("evt-3", "pay:invoice:3", device, "pay", "payment_received", now + 600, now - 1, now),
    )
    db.commit()
    db.close()
    monkeypatch.setattr(notifications, "DB_PATH", str(path))
    monkeypatch.setattr(notifications, "_native_suite_transport_configured", lambda provider: True)
    notifications._native_suite_dispatch_once()
    db = sqlite3.connect(path)
    state = db.execute("SELECT state FROM ness_native_suite_notification_outbox WHERE event_id='evt-3'").fetchone()[0]
    outcome = db.execute("SELECT outcome FROM ness_native_suite_notification_attempts WHERE event_id='evt-3'").fetchone()[0]
    db.close()
    assert state == "suppressed"
    assert outcome == "suppressed"


def test_revoking_native_device_also_revokes_suite_token_and_suppresses_queued_alerts():
    db = sqlite3.connect(":memory:")
    db.executescript("""
        CREATE TABLE ness_native_suite_push_registrations(
            device_id TEXT PRIMARY KEY, state TEXT NOT NULL, revoked_at REAL, updated_at REAL
        );
        CREATE TABLE ness_native_suite_notification_outbox(
            event_id TEXT PRIMARY KEY, device_id TEXT NOT NULL, state TEXT NOT NULL,
            lease_until REAL, lease_token TEXT
        );
        INSERT INTO ness_native_suite_push_registrations VALUES('nd_test','active',NULL,1);
        INSERT INTO ness_native_suite_notification_outbox VALUES('event-1','nd_test','pending',NULL,NULL);
        INSERT INTO ness_native_suite_notification_outbox VALUES('event-2','nd_test','sending',99,'old-claim');
        INSERT INTO ness_native_suite_notification_outbox VALUES('event-3','nd_test','provider_accepted',NULL,NULL);
    """)
    voip._revoke_native_suite_push_registration(db, "nd_test", 1234.0)
    registration = db.execute("SELECT state,revoked_at,updated_at FROM ness_native_suite_push_registrations").fetchone()
    states = dict(db.execute("SELECT event_id,state FROM ness_native_suite_notification_outbox").fetchall())
    assert registration == ("revoked", 1234.0, 1234.0)
    assert states == {"event-1": "suppressed", "event-2": "suppressed", "event-3": "provider_accepted"}


def test_native_suite_registration_challenge_replay_and_revocation_end_to_end(monkeypatch, tmp_path):
    import base64
    import time
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    path = tmp_path / "native-suite-registration.sqlite3"
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE voip_native_devices(
            device_id TEXT PRIMARY KEY, wallet_id TEXT NOT NULL, platform TEXT NOT NULL,
            app_id TEXT NOT NULL, public_jwk TEXT NOT NULL, state TEXT NOT NULL
        );
        CREATE TABLE ness_native_suite_push_registrations(
            registration_id TEXT PRIMARY KEY, device_id TEXT NOT NULL UNIQUE, wallet_id TEXT NOT NULL,
            platform TEXT NOT NULL, app_id TEXT NOT NULL, provider TEXT NOT NULL,
            token_ciphertext TEXT NOT NULL, token_hash TEXT NOT NULL, services_json TEXT NOT NULL,
            consent_version TEXT NOT NULL, consented_at REAL NOT NULL, created_at REAL NOT NULL,
            updated_at REAL NOT NULL, last_success_at REAL, state TEXT NOT NULL, revoked_at REAL
        );
        CREATE UNIQUE INDEX idx_native_token ON ness_native_suite_push_registrations(provider,token_hash) WHERE state='active';
        CREATE TABLE ness_native_suite_push_challenges(
            challenge_id TEXT PRIMARY KEY, wallet_id TEXT NOT NULL, device_id TEXT NOT NULL, provider TEXT NOT NULL,
            token_hash TEXT NOT NULL, services_hash TEXT NOT NULL, consent_version TEXT NOT NULL,
            challenge_hash TEXT NOT NULL, created_at REAL NOT NULL, expires_at REAL NOT NULL, consumed_at REAL
        );
        CREATE TABLE ness_native_suite_push_nonces(
            device_id TEXT NOT NULL, nonce_hash TEXT NOT NULL, created_at REAL NOT NULL,
            PRIMARY KEY(device_id,nonce_hash)
        );
        CREATE TABLE ness_native_suite_notification_outbox(
                event_id TEXT PRIMARY KEY, device_id TEXT NOT NULL, state TEXT NOT NULL,
                lease_until REAL, lease_token TEXT, service TEXT, event_type TEXT, last_error TEXT
        );
        INSERT INTO voip_native_devices VALUES(
            'nd_AAAAAAAAAAAAAAAAAAAAAAAAAAA','nv_BBBBBBBBBBBBBBBBBBBBBBBBBBB','android',
            'network.privateness.nesssuite','{"kty":"EC","crv":"P-256"}','active'
        );
    """)
    # Existing grant deliberately includes Burn, which the next signed
    # registration will withdraw. The pre-existing Burn event must remain
    # suppressed even if the service is enabled again later.
    old_token_hash = __import__("hashlib").sha256(b"old-fcm-token-1234567890").hexdigest()
    stamp = time.time()
    db.execute(
        "INSERT INTO ness_native_suite_push_registrations VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("old-registration", "nd_" + "A" * 27, "nv_" + "B" * 27, "android",
         "network.privateness.nesssuite", "fcm", "old-ciphertext", old_token_hash,
         '["burn","tempmail"]', "suite-alerts-v1", stamp, stamp, stamp, None, "active", None),
    )
    db.execute(
        "INSERT INTO ness_native_suite_notification_outbox "
        "(event_id,device_id,state,lease_until,lease_token,service,event_type,last_error) "
        "VALUES('old-burn-event',?,'pending',NULL,NULL,'burn','drop_accessed',NULL)",
        ("nd_" + "A" * 27,),
    )
    db.execute(
        "INSERT INTO ness_native_suite_notification_outbox "
        "(event_id,device_id,state,lease_until,lease_token,service,event_type,last_error) "
        "VALUES('old-mail-event',?,'pending',NULL,NULL,'tempmail','new_message',NULL)",
        ("nd_" + "A" * 27,),
    )
    db.commit(); db.close()

    class RequestStub:
        body = None
        def get_json(self, silent=False): return self.body
    request_stub = RequestStub()
    class AppStub:
        def __init__(self): self.handlers = {}
        def route(self, path, methods):
            def decorate(fn):
                self.handlers[(path, tuple(methods))] = fn
                return fn
            return decorate
    app = AppStub()
    def get_db():
        conn = sqlite3.connect(path, timeout=3)
        conn.row_factory = sqlite3.Row
        return conn
    deps = {
        "request": request_stub,
        "jsonify": lambda payload: payload,
        "get_db": get_db,
        "_native_verify_signature": lambda _jwk, _message, _signature: True,
        "_rate_ok": lambda *_args, **_kwargs: True,
        "_rate_key": lambda value: value,
        "_rate_global": lambda *_args, **_kwargs: True,
    }
    monkeypatch.setattr(notifications, "_deps", deps)
    monkeypatch.setattr(notifications, "_native_suite_transport_configured", lambda provider: provider == "fcm")
    monkeypatch.setattr(notifications, "AESGCM", AESGCM)
    monkeypatch.setattr(notifications, "_native_suite_storage_key", lambda: b"S" * 32)
    notifications._mount_routes(app)
    challenge_route = app.handlers[("/api/notifications/native/challenge", ("POST",))]
    register_route = app.handlers[("/api/notifications/native/register", ("POST",))]
    revoke_route = app.handlers[("/api/notifications/native/revoke", ("POST",))]

    device_id = "nd_" + "A" * 27
    token = "fcm-token-end-to-end-123456"
    services = ["pay", "tempmail"]
    token_hash = notifications._native_suite_token_hash(token)
    services_hash = notifications._native_suite_services_hash(services)
    nonce = base64.urlsafe_b64encode(b"N" * 24).rstrip(b"=").decode("ascii")
    now = int(time.time())
    request_stub.body = {
        "device_id": device_id, "provider": "fcm", "token_hash": token_hash,
        "services": services, "consent_version": "suite-alerts-v1", "nonce": nonce,
        "device_timestamp": now, "device_signature": "device-proof",
    }
    challenge_response = challenge_route()
    assert challenge_response["success"] is True

    registration_body = {
        "device_id": device_id, "challenge_id": challenge_response["challenge_id"],
        "challenge": challenge_response["challenge"], "expires_at": challenge_response["expires_at"],
        "provider": "fcm", "token": token, "services": services,
        "consent_version": "suite-alerts-v1", "device_signature": "device-proof",
    }
    request_stub.body = registration_body
    registration_response = register_route()
    assert registration_response["success"] is True
    assert registration_response["registered"] is True
    assert registration_response["services"] == ["pay", "tempmail"]
    assert registration_response["suppressed_withdrawn_service_events"] == 1
    db = get_db()
    assert db.execute("SELECT state FROM ness_native_suite_notification_outbox WHERE event_id='old-burn-event'").fetchone()[0] == "suppressed"
    assert db.execute("SELECT state FROM ness_native_suite_notification_outbox WHERE event_id='old-mail-event'").fetchone()[0] == "pending"
    stored = db.execute("SELECT token_ciphertext,token_hash,state FROM ness_native_suite_push_registrations WHERE device_id=?", (device_id,)).fetchone()
    assert stored[0] != token and stored[1] == token_hash and stored[2] == "active"
    assert notifications._native_suite_decrypt_token(stored[0], device_id, "fcm") == token
    db.close()


    request_stub.body = registration_body
    replay_response, replay_status = register_route()
    assert replay_status == 409
    assert replay_response["success"] is False

    db = get_db()
    db.execute("INSERT INTO ness_native_suite_notification_outbox "
               "(event_id,device_id,state,lease_until,lease_token,service,event_type,last_error) "
               "VALUES('queued-event',?,'pending',NULL,NULL,'pay','payment_received',NULL)", (device_id,))
    db.commit(); db.close()
    revoke_nonce = base64.urlsafe_b64encode(b"R" * 24).rstrip(b"=").decode("ascii")
    request_stub.body = {
        "device_id": device_id, "nonce": revoke_nonce,
        "device_timestamp": int(time.time()), "device_signature": "device-proof",
    }
    revoke_response = revoke_route()
    assert revoke_response["success"] is True and revoke_response["revoked"] is True
    replay_revoke, revoke_status = revoke_route()
    assert revoke_status == 409 and replay_revoke["success"] is False
    db = get_db()
    assert db.execute("SELECT state FROM ness_native_suite_push_registrations WHERE device_id=?", (device_id,)).fetchone()[0] == "revoked"
    assert db.execute("SELECT state FROM ness_native_suite_notification_outbox WHERE event_id='queued-event'").fetchone()[0] == "suppressed"
    db.close()

def test_native_suite_signed_device_acknowledgement_records_receipt_and_open(monkeypatch, tmp_path):
    import base64
    import time

    path = tmp_path / "native-suite-ack.sqlite3"
    device_id = "nd_" + "A" * 27
    wallet_id = "nv_" + "B" * 27
    event_id = "event_abcdefghijklmnop1234"
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE voip_native_devices(
            device_id TEXT PRIMARY KEY, wallet_id TEXT NOT NULL, platform TEXT NOT NULL,
            app_id TEXT NOT NULL, public_jwk TEXT NOT NULL, state TEXT NOT NULL
        );
        CREATE TABLE ness_native_suite_push_registrations(
            registration_id TEXT PRIMARY KEY, device_id TEXT NOT NULL UNIQUE, wallet_id TEXT NOT NULL,
            platform TEXT NOT NULL, app_id TEXT NOT NULL, provider TEXT NOT NULL,
            token_ciphertext TEXT NOT NULL, token_hash TEXT NOT NULL, services_json TEXT NOT NULL,
            consent_version TEXT NOT NULL, consented_at REAL NOT NULL, created_at REAL NOT NULL,
            updated_at REAL NOT NULL, last_success_at REAL, state TEXT NOT NULL, revoked_at REAL
        );
        CREATE TABLE ness_native_suite_push_nonces(
            device_id TEXT NOT NULL, nonce_hash TEXT NOT NULL, created_at REAL NOT NULL,
            PRIMARY KEY(device_id,nonce_hash)
        );
        CREATE TABLE ness_native_suite_notification_outbox(
            event_id TEXT PRIMARY KEY, device_id TEXT NOT NULL, service TEXT NOT NULL,
            event_type TEXT NOT NULL, state TEXT NOT NULL, expires_at REAL NOT NULL
        );
        CREATE TABLE ness_native_suite_notification_receipts(
            event_id TEXT NOT NULL, device_id TEXT NOT NULL, provider TEXT NOT NULL,
            received_at REAL, opened_at REAL, updated_at REAL NOT NULL,
            PRIMARY KEY(event_id,device_id,provider)
        );
    """)
    now = time.time()
    db.execute("INSERT INTO voip_native_devices VALUES(?,?,?,?,?,?)", (
        device_id, wallet_id, "android", "network.privateness.nesssuite", '{"kty":"EC","crv":"P-256"}', "active"
    ))
    db.execute("INSERT INTO ness_native_suite_push_registrations VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
        "reg-1", device_id, wallet_id, "android", "network.privateness.nesssuite", "fcm",
        "ciphertext", "a" * 64, '["burn"]', "suite-alerts-v1", now, now, now, now, "active", None
    ))
    db.execute("INSERT INTO ness_native_suite_notification_outbox VALUES(?,?,?,?,?,?)", (
        event_id, device_id, "burn", "drop_accessed", "sending", now + 3600
    ))
    db.commit(); db.close()

    class RequestStub:
        body = None
        def get_json(self, silent=False): return self.body
    class AppStub:
        def __init__(self): self.handlers = {}
        def route(self, path, methods):
            def decorate(fn):
                self.handlers[(path, tuple(methods))] = fn
                return fn
            return decorate
    request_stub = RequestStub()
    app = AppStub()
    def get_db():
        conn = sqlite3.connect(path, timeout=3)
        conn.row_factory = sqlite3.Row
        return conn
    verified_messages = []
    deps = {
        "request": request_stub, "jsonify": lambda payload: payload, "get_db": get_db,
        "_native_verify_signature": lambda _jwk, message, _signature: verified_messages.append(message) or True,
        "_rate_ok": lambda *_args, **_kwargs: True,
        "_rate_key": lambda value: value,
        "_rate_global": lambda *_args, **_kwargs: True,
    }
    monkeypatch.setattr(notifications, "_deps", deps)
    notifications._mount_routes(app)
    route = app.handlers[("/api/notifications/native/acknowledge", ("POST",))]

    def body(ack_type, nonce_bytes):
        nonce = base64.urlsafe_b64encode(nonce_bytes).rstrip(b"=").decode("ascii")
        request_stub.body = {
            "device_id": device_id, "event_id": event_id, "provider": "fcm",
            "ack_type": ack_type, "nonce": nonce,
            "device_timestamp": int(time.time()), "device_signature": "signed-device-proof",
        }
        return nonce

    nonce_received = body("received", b"R" * 24)
    response = route()
    assert response["success"] is True and response["acknowledged"] is True
    assert response["semantics"] == "application_callback_only"
    assert verified_messages[-1].startswith(b"NESS-SUITE-NATIVE-PUSH-ACK-v1\n")

    body("opened", b"O" * 24)
    opened_response = route()
    assert opened_response["ack_type"] == "opened"
    db = get_db()
    receipt = db.execute(
        "SELECT received_at,opened_at FROM ness_native_suite_notification_receipts WHERE event_id=? AND device_id=?",
        (event_id, device_id)
    ).fetchone()
    assert receipt["received_at"] is not None and receipt["opened_at"] is not None
    # A device callback is telemetry only: it must never rewrite provider delivery
    # state into a fabricated presentation/delivery state.
    outbox_state = db.execute(
        "SELECT state FROM ness_native_suite_notification_outbox WHERE event_id=?", (event_id,)
    ).fetchone()[0]
    assert outbox_state == "sending"
    db.close()

    body("opened", b"O" * 24)
    replay_response, replay_status = route()
    assert replay_status == 409 and replay_response["success"] is False

    # Platform/provider binding and acknowledgement vocabulary are strict.
    body("received", b"P" * 24)
    request_stub.body["provider"] = "apns"
    provider_mismatch, provider_status = route()
    assert provider_status == 409 and provider_mismatch["success"] is False
    body("presented", b"V" * 24)
    invalid_ack, invalid_ack_status = route()
    assert invalid_ack_status == 400 and invalid_ack["success"] is False

    # A signed callback cannot revive an event that has left the sendable states.
    db = get_db()
    db.execute("UPDATE ness_native_suite_notification_outbox SET state='pending' WHERE event_id=?", (event_id,))
    db.commit(); db.close()
    body("received", b"N" * 24)
    stale_event, stale_status = route()
    assert stale_status == 409 and stale_event["success"] is False

    # A valid device signature is not enough after the service consent is removed.
    db = get_db()
    db.execute("UPDATE ness_native_suite_push_registrations SET services_json='[]' WHERE device_id=?", (device_id,))
    db.commit(); db.close()
    body("received", b"X" * 24)
    denied_response, denied_status = route()
    assert denied_status == 409 and denied_response["success"] is False



def test_apns_native_suite_readiness_requires_a_real_p256_key_and_http2(monkeypatch, tmp_path):
    import base64
    import os
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    key_path = tmp_path / "AuthKey_TEST.p8"
    key_path.write_bytes(key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ))
    monkeypatch.setenv("NESS_NATIVE_SUITE_PUSH_STORAGE_KEY", base64.urlsafe_b64encode(os.urandom(32)).decode().rstrip("="))
    monkeypatch.setenv("NESS_APNS_AUTH_KEY_PATH", str(key_path))
    monkeypatch.setenv("NESS_APNS_KEY_ID", "A1B2C3D4E5")
    monkeypatch.setenv("NESS_APNS_TEAM_ID", "F1E2D3C4B5")
    monkeypatch.setenv("NESS_APNS_USE_SANDBOX", "1")
    monkeypatch.setenv("NESS_APNS_ALERT_TOPIC", "network.privateness.nesssuite")
    assert notifications._native_suite_transport_configured("apns") is True

    key_path.write_text("not an Apple P-256 private key", encoding="utf-8")
    assert notifications._native_suite_transport_configured("apns") is False


def test_ordinary_apns_delivery_uses_alert_not_pushkit_and_generic_copy(monkeypatch):
    import native_suite_push_delivery as delivery
    import httpx

    captured = {}

    class FakeClient:
        def __init__(self, *, http2, timeout):
            captured["http2"] = http2
            captured["timeout"] = timeout
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def post(self, url, *, headers, json):
            captured["url"] = url
            captured["headers"] = headers
            captured["json"] = json
            return type("Response", (), {"status_code": 200})()

    monkeypatch.setattr(httpx, "Client", FakeClient)
    monkeypatch.setattr(delivery, "_apns_jwt", lambda: "test-jwt")
    monkeypatch.setattr(delivery.time, "time", lambda: 1_893_456_000)
    monkeypatch.setenv("NESS_APNS_USE_SANDBOX", "1")
    monkeypatch.setenv("NESS_APNS_ALERT_TOPIC", "network.privateness.nesssuite")
    outcome, status = delivery._apns_send(
        "ab" * 32, "network.privateness.nesssuite",
        {"type": "ness_suite_notification", "service": "burn", "event_type": "drop_accessed",
         "event_id": "EVENT_123456789012", "expires_at": "1893456003"}, 3,
    )
    assert (outcome, status) == ("accepted", 200)
    assert captured["http2"] is True
    assert captured["headers"]["apns-push-type"] == "alert"
    assert captured["headers"]["apns-priority"] == "10"
    assert captured["headers"]["apns-topic"] == "network.privateness.nesssuite"
    assert captured["headers"]["apns-collapse-id"] == "EVENT_123456789012"
    assert captured["headers"]["apns-expiration"] == "1893456003", \
        "APNs expiration must preserve a short business TTL instead of clamping it to 60 seconds"
    assert captured["url"].startswith("https://api.sandbox.push.apple.com/3/device/")
    assert captured["json"]["aps"]["alert"] == {
        "title": "NESS SUITE", "body": "You have a new service alert."
    }
    assert captured["json"]["ness"]["service"] == "burn"
    assert "voip" not in captured["headers"]["apns-push-type"]


def test_apns_topic_override_is_exact_and_provider_scoped(monkeypatch):
    monkeypatch.setenv("NESS_APNS_ALERT_TOPIC", "com.example.ness")
    assert notifications._native_suite_topic_matches("apns", "com.example.ness") is True
    assert notifications._native_suite_topic_matches("apns", "com.example.other") is False
    assert notifications._native_suite_topic_matches("fcm", "com.example.other") is True


def test_apns_topic_mismatch_is_retried_not_misclassified_as_device_revocation():
    source = open("notifications.py", encoding="utf-8").read()
    assert "elif not _native_suite_topic_matches(provider, str(live[\"app_id\"] or \"\")):" in source
    assert "outcome = \"retry\"" in source
    # Provider topic configuration is deliberately excluded from the device
    # identity predicate, so a corrected operator setting can recover delivery.
    start = source.index("registration_matches_device = (")
    end = source.index("                )", start) + len("                )")
    predicate = source[start:end]
    assert "_native_suite_topic_matches" not in predicate


def _native_suite_dispatch_fixture(path, *, event_state="pending", attempts=0, lease_until=None, lease_token=None):
    """Create a minimal real SQLite schema for Native Suite dispatch fencing tests."""
    import time

    db = sqlite3.connect(path)
    db.execute("""
        CREATE TABLE voip_native_devices(
            device_id TEXT PRIMARY KEY, wallet_id TEXT NOT NULL, platform TEXT NOT NULL,
            app_id TEXT NOT NULL, public_jwk TEXT NOT NULL, state TEXT NOT NULL
        )
    """)
    db.commit()
    db.close()
    notifications.init_schema()

    now = time.time()
    device_id = "nd_" + "D" * 27
    wallet_id = "nv_" + "W" * 27
    db = sqlite3.connect(path)
    db.execute("INSERT INTO voip_native_devices VALUES(?,?,?,?,?,?)", (
        device_id, wallet_id, "android", "network.privateness.nesssuite",
        '{"kty":"EC","crv":"P-256"}', "active"
    ))
    db.execute("""
        INSERT INTO ness_native_suite_push_registrations(
            registration_id,device_id,wallet_id,platform,app_id,provider,token_ciphertext,
            token_hash,services_json,consent_version,consented_at,created_at,updated_at,
            last_success_at,state,revoked_at
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
    """, (
        "reg-fence", device_id, wallet_id, "android", "network.privateness.nesssuite", "fcm",
        "encrypted-token", "a" * 64, '["pay"]', "suite-alerts-v1", now, now, now,
        None, "active", None
    ))
    db.execute("""
        INSERT INTO ness_native_suite_notification_outbox(
            event_id,dedupe_key,device_id,service,event_type,expires_at,state,attempts,
            next_attempt_at,lease_until,lease_token,created_at,last_error
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
    """, (
        "event_fence_abcdefghijklmnop", "pay:fence-test", device_id, "pay", "payment_received",
        now + 3600, event_state, attempts, now - 1, lease_until, lease_token, now, None
    ))
    db.commit()
    db.close()
    return device_id


def _configure_native_suite_fake_transport(monkeypatch, send):
    import sys
    import types

    monkeypatch.setattr(notifications, "_native_suite_transport_configured", lambda _provider: True)
    monkeypatch.setattr(notifications, "_native_suite_topic_matches", lambda _provider, _app_id: True)
    monkeypatch.setattr(notifications, "_native_suite_decrypt_token", lambda *_args: "fcm-test-token")
    monkeypatch.setitem(sys.modules, "native_suite_push_delivery", types.SimpleNamespace(send=send))


def test_native_suite_dispatch_does_not_resurrect_event_after_revocation(monkeypatch, tmp_path):
    import time

    path = tmp_path / "native-suite-revoke-race.sqlite3"
    monkeypatch.setattr(notifications, "DB_PATH", str(path))
    device_id = _native_suite_dispatch_fixture(path)

    def send(_provider, _token, _app_id, _payload, _ttl):
        # Simulate the signed revoke transaction committing while the provider
        # request is in flight. The external request cannot be recalled, but the
        # late worker must never overwrite the durable suppressed state.
        db = sqlite3.connect(path, timeout=3)
        db.execute("BEGIN IMMEDIATE")
        stamp = time.time()
        db.execute(
            "UPDATE ness_native_suite_push_registrations SET state='revoked',revoked_at=?,updated_at=? WHERE device_id=?",
            (stamp, stamp, device_id),
        )
        db.execute(
            "UPDATE ness_native_suite_notification_outbox SET state='suppressed',lease_until=NULL,lease_token=NULL "
            "WHERE device_id=? AND state IN ('pending','sending')",
            (device_id,),
        )
        db.commit()
        db.close()
        return "accepted", 200

    _configure_native_suite_fake_transport(monkeypatch, send)
    notifications._native_suite_dispatch_once()

    db = sqlite3.connect(path)
    state = db.execute(
        "SELECT state,lease_token FROM ness_native_suite_notification_outbox WHERE event_id=?",
        ("event_fence_abcdefghijklmnop",),
    ).fetchone()
    registration = db.execute(
        "SELECT state,last_success_at FROM ness_native_suite_push_registrations WHERE device_id=?",
        (device_id,),
    ).fetchone()
    attempt = db.execute(
        "SELECT outcome FROM ness_native_suite_notification_attempts WHERE event_id=?",
        ("event_fence_abcdefghijklmnop",),
    ).fetchone()
    db.close()
    assert state == ("suppressed", None)
    assert registration == ("revoked", None)
    assert attempt == ("accepted_after_suppressed",)


def test_native_suite_dispatch_late_worker_cannot_complete_a_newer_lease(monkeypatch, tmp_path):
    import time

    path = tmp_path / "native-suite-lease-fence.sqlite3"
    monkeypatch.setattr(notifications, "DB_PATH", str(path))
    _native_suite_dispatch_fixture(path)

    def send(_provider, _token, _app_id, _payload, _ttl):
        # Model a lease expiry + reclaim by a different worker before this
        # provider call returns. A stale completion must be fenced by token.
        db = sqlite3.connect(path, timeout=3)
        db.execute(
            "UPDATE ness_native_suite_notification_outbox SET lease_token=?,lease_until=? WHERE event_id=? AND state='sending'",
            ("newer-worker-claim", time.time() + 120, "event_fence_abcdefghijklmnop"),
        )
        db.commit()
        db.close()
        return "accepted", 200

    _configure_native_suite_fake_transport(monkeypatch, send)
    notifications._native_suite_dispatch_once()

    db = sqlite3.connect(path)
    state = db.execute(
        "SELECT state,lease_token FROM ness_native_suite_notification_outbox WHERE event_id=?",
        ("event_fence_abcdefghijklmnop",),
    ).fetchone()
    last_success = db.execute(
        "SELECT last_success_at FROM ness_native_suite_push_registrations"
    ).fetchone()[0]
    attempt = db.execute(
        "SELECT outcome FROM ness_native_suite_notification_attempts WHERE event_id=?",
        ("event_fence_abcdefghijklmnop",),
    ).fetchone()
    db.close()
    assert state == ("sending", "newer-worker-claim")
    assert last_success is None
    assert attempt == ("accepted_after_lease_lost",)


def test_native_suite_expired_dispatch_lease_cannot_exceed_retry_budget(monkeypatch, tmp_path):
    import time

    path = tmp_path / "native-suite-expired-lease.sqlite3"
    monkeypatch.setattr(notifications, "DB_PATH", str(path))
    _native_suite_dispatch_fixture(
        path, event_state="sending", attempts=notifications._NATIVE_SUITE_MAX_ATTEMPTS,
        lease_until=time.time() - 10, lease_token="abandoned-worker-claim",
    )
    calls = []
    _configure_native_suite_fake_transport(
        monkeypatch, lambda *_args: calls.append(True) or ("accepted", 200)
    )

    notifications._native_suite_dispatch_once()

    db = sqlite3.connect(path)
    state = db.execute(
        "SELECT state,lease_until,lease_token,last_error FROM ness_native_suite_notification_outbox WHERE event_id=?",
        ("event_fence_abcdefghijklmnop",),
    ).fetchone()
    db.close()
    assert calls == []
    assert state[0:3] == ("dead", None, None)
    assert state[3] == "dispatcher lease retries exhausted"


def test_native_suite_outbox_migrates_existing_schema_with_fenced_lease(monkeypatch, tmp_path):
    path = tmp_path / "native-suite-additive-lease-migration.sqlite3"
    monkeypatch.setattr(notifications, "DB_PATH", str(path))
    db = sqlite3.connect(path)
    db.execute("""
        CREATE TABLE voip_native_devices(
            device_id TEXT PRIMARY KEY, wallet_id TEXT NOT NULL, platform TEXT NOT NULL,
            app_id TEXT NOT NULL, public_jwk TEXT NOT NULL, state TEXT NOT NULL
        )
    """)
    # Simulate the M5.3.1.4C outbox before the fencing column existed.
    db.execute("""
        CREATE TABLE ness_native_suite_notification_outbox(
            event_id TEXT PRIMARY KEY,dedupe_key TEXT NOT NULL,device_id TEXT NOT NULL,
            service TEXT NOT NULL,event_type TEXT NOT NULL,expires_at REAL NOT NULL,
            state TEXT NOT NULL DEFAULT 'pending',attempts INTEGER NOT NULL DEFAULT 0,
            next_attempt_at REAL NOT NULL,lease_until REAL,created_at REAL NOT NULL,
            last_error TEXT,UNIQUE(device_id,dedupe_key)
        )
    """)
    db.commit()
    db.close()

    notifications.init_schema()

    db = sqlite3.connect(path)
    columns = {row[1] for row in db.execute("PRAGMA table_info(ness_native_suite_notification_outbox)")}
    indexes = {row[1] for row in db.execute("PRAGMA index_list(ness_native_suite_notification_outbox)")}
    db.close()
    assert "lease_token" in columns
    assert "idx_ness_native_suite_notification_lease" in indexes


def test_suite_notification_test_surfaces_diagnostic_reason_not_generic_failure():
    from pathlib import Path

    runtime = Path(notifications.__file__).resolve().parent / "static/js/ness-suite-runtime.js"
    source = runtime.read_text(encoding="utf-8")

    # Keep the shared NESS SUITE notification tester diagnostically useful.
    # A failed provider call, stale subscription, rate limit and missing
    # service selection must not collapse into the old generic message.
    assert "async function notificationTestRequest(" in source
    assert "function describeNotificationProviderFailure(status)" in source
    assert "The alert test could not be completed. Please try again." in source
    assert "HTTP ' + response.status" not in source
    assert "setStatus(error && error.message ? error.message" in source
    assert "The test alert could not be sent. Please try again later." not in source
