"""Static architecture guards for per-intent treasury address integration.

These tests do not replace route/chain integration tests. They prevent a future
refactor from silently reintroducing a global shared-address destination.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


SERVER_DESTINATION_BINDINGS = {
    "app.py": 'expected_address=intent["pay_address"]',
    "burn.py": 'expected_address=intent["pay_address"]',
    "storage.py": 'expected_address=intent["pay_address"]',
    "ssh.py": 'expected_address=intent["pay_address"]',
    "wormhole.py": 'expected_address=intent["pay_address"]',
    "voip.py": 'expected_address=intent["pay_address"]',
}


FRONTEND_INTENT_CLIENTS = (
    "static/js/app.js",
    "static/js/burn.js",
    "static/js/storage.js",
    "static/js/ssh.js",
    "static/js/wormhole-pay.js",
    "static/js/voip.js",
)


def test_each_paid_suite_verifier_uses_its_persisted_intent_destination():
    for relative_path, binding in SERVER_DESTINATION_BINDINGS.items():
        source = (ROOT / relative_path).read_text(encoding="utf-8")
        assert binding in source, f"{relative_path} must verify against its stored intent address"
        assert "NCH_PAYMENT_ADDRESS" not in source, (
            f"{relative_path} must not bypass intent binding with a process-wide address"
        )


def test_each_checkout_client_consumes_the_address_returned_by_its_intent():
    for relative_path in FRONTEND_INTENT_CLIENTS:
        source = (ROOT / relative_path).read_text(encoding="utf-8")
        assert "pay_address" in source, f"{relative_path} must consume the intent-specific address"
        assert "PAY_ADDRESS" not in source, (
            f"{relative_path} must not fall back to a page-global payment address"
        )


def test_merchant_invoices_remain_outside_the_suite_treasury_allocator():
    source = (ROOT / "invoice.py").read_text(encoding="utf-8")
    assert "pay_to_address" in source
    assert "persist_payment_intent" not in source
    assert "NCH_ACCOUNT_XPUB" not in source
