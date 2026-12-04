import logging

from payment_intents import PaymentIntentError, payment_intent_failure_response


def test_customer_response_is_generic_while_operator_log_has_reference_and_code(caplog):
    exc = PaymentIntentError("private detail must not leak", code="treasury_xpub_invalid")
    with caplog.at_level(logging.ERROR, logger="ness.payments"):
        payload, status = payment_intent_failure_response("burn_api_checkout", exc)

    assert status == 503
    assert payload == {
        "success": False,
        "error": "payment_unavailable",
        "message": "We couldn't prepare your payment right now. Please try again shortly.",
    }
    rendered = "\n".join(record.getMessage() for record in caplog.records)
    assert "reference=" in rendered
    assert "code=treasury_xpub_invalid" in rendered
    assert "private detail must not leak" not in rendered
    assert "NCH_ACCOUNT_XPUB" not in str(payload)


def test_unexpected_storage_error_is_redacted_and_classified_in_operator_log(caplog):
    exc = OSError("/private/path/with/secrets unavailable")
    with caplog.at_level(logging.ERROR, logger="ness.payments"):
        payload, status = payment_intent_failure_response("tempmail_checkout", exc)
    assert status == 503
    assert payload["error"] == "payment_unavailable"
    assert "/private/path" not in str(payload)
    assert "/private/path" not in "\n".join(r.getMessage() for r in caplog.records)
