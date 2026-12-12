import logging

import app as payment_app


def test_infrastructure_verification_error_is_redacted_and_retryable(caplog):
    exc = payment_app.PaymentVerificationError(
        "Explorer returned incomplete block data at private-host.internal", http_status=503
    )
    with caplog.at_level(logging.ERROR, logger="ness.payments"):
        payload, status = payment_app._payment_verification_failure_response(exc)

    assert status == 503
    assert payload["success"] is False
    assert payload["error"] == "payment_verification_unavailable"
    assert payload["retryable"] is True
    assert payload["activation_status"] == "not_activated"
    assert "do not send another payment" in payload["message"].lower()
    assert "private-host.internal" not in str(payload)
    assert payload["reference"] in " ".join(r.getMessage() for r in caplog.records)


def test_business_rejection_returns_stable_code_and_customer_safe_message():
    exc = payment_app.PaymentVerificationError(
        "Transaction is not confirmed in a canonical block",
        http_status=402,
        code="transaction_unconfirmed",
    )
    payload, status = payment_app._payment_verification_failure_response(exc)
    assert status == 402
    assert payload["error"] == "transaction_unconfirmed"
    assert payload["code"] == "transaction_unconfirmed"
    assert "not confirmed yet" in payload["message"].lower()
    assert payload["retryable"] is True
    assert payload["payment_status"] == "unverified"
    assert payload["activation_status"] == "not_activated"
    assert payload["explorer_ok"] is True


def test_confirmation_depth_error_reports_current_and_required_depth_without_raw_explorer_detail():
    exc = payment_app.PaymentVerificationError(
        "Need at least 6 confirmations; current depth is 2.",
        http_status=402,
        code="confirmations_pending",
        details={"current_confirmations": 2, "required_confirmations": 6},
    )
    payload, status = payment_app._payment_verification_failure_response(exc)
    assert status == 402
    assert payload["current_confirmations"] == 2
    assert payload["required_confirmations"] == 6
    assert "2 of 6" in payload["message"]
    assert "do not send another payment" in payload["message"].lower()


def test_wrong_destination_rejection_is_not_marked_retryable():
    exc = payment_app.PaymentVerificationError(
        "No output pays the required payment address",
        http_status=402,
        code="payment_address_mismatch",
    )
    payload, status = payment_app._payment_verification_failure_response(exc)
    assert status == 402
    assert payload["code"] == "payment_address_mismatch"
    assert payload["retryable"] is False
    assert "address created for this order" in payload["message"].lower()


def test_explorer_outage_response_never_exposes_host_or_network_detail(caplog):
    exc = payment_app.ExplorerUnavailable("https://private-node.internal timed out", kind="explorer_down")
    with caplog.at_level(logging.ERROR, logger="ness.payments"):
        payload, status = payment_app._explorer_verification_unavailable_response(exc)
    assert status == 503
    assert payload["error"] == "payment_verification_unavailable"
    assert "private-node.internal" not in str(payload)
    assert "private-node.internal" not in " ".join(r.getMessage() for r in caplog.records)
