from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_customer_checkout_never_displays_raw_payment_backend_errors():
    app = (ROOT / "static/js/app.js").read_text(encoding="utf-8")
    burn = (ROOT / "static/js/burn.js").read_text(encoding="utf-8")
    assert "We couldn't prepare your payment right now. Please try again shortly." in app
    assert "We couldn't prepare your payment right now. Please try again shortly." in burn
    assert "body.error.trim()" not in app
    assert "body.message.trim()" not in burn
    assert "NCH_PAYMENT_ADDRESS" not in burn[burn.find('url: "/api/payment/intent"'):burn.find('function payAndUpload')]


def test_payment_intent_backend_uses_generic_customer_payload_and_operator_only_log():
    source = (ROOT / "payment_intents.py").read_text(encoding="utf-8")
    assert '"error": "payment_unavailable"' in source
    assert '"message": _PAYMENT_USER_MESSAGE' in source
    assert '"payment_intent_failed reference=%s surface=%s code=%s exception=%s cause=%s"' in source
    assert '"code": exc.code' not in source


def test_burn_api_does_not_return_internal_payment_diagnostics_to_customers():
    source = (ROOT / "burn_public_api.py").read_text(encoding="utf-8")
    assert 'payment_intent_failure_response("burn_api_checkout", exc)' in source
    assert '"code": exc.code' not in source
    assert '"message": exc.public_message' not in source


def test_all_product_payment_routes_use_shared_safe_failure_response():
    for name in ("app.py", "ssh.py", "wormhole.py", "voip.py", "invoice.py"):
        source = (ROOT / name).read_text(encoding="utf-8")
        assert "payment_intent_failure_response" in source, name
        assert "payment intent creation refused: {exc}" not in source, name


def test_all_customer_payment_intent_surfaces_use_friendly_messages():
    checks = {
        "static/js/ssh.js": "We couldn't prepare your payment right now. Please try again shortly.",
        "static/js/storage.js": "We couldn't prepare your payment right now. Please try again shortly.",
        "static/js/wormhole-pay.js": "We couldn't prepare your payment right now. Please try again shortly.",
        "static/js/voip.js": "We couldn't prepare your payment right now. Please try again shortly.",
    }
    for relative, expected in checks.items():
        source = (ROOT / relative).read_text(encoding="utf-8")
        assert expected in source, relative


def test_invoice_creation_does_not_echo_server_or_browser_console_diagnostics():
    source = (ROOT / "static/js/invoice.js").read_text(encoding="utf-8")
    assert "We couldn't create your payment request right now. Please try again shortly." in source
    assert 'console.warn("[invoice create]", pack.status, pack.text)' not in source
