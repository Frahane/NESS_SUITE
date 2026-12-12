from __future__ import annotations

from payment_verification_errors import (
    RETRYABLE_PAYMENT_CODES,
    public_payment_verification_error,
)


class PaymentFailure(Exception):
    def __init__(self, code: str, *, recovery_required: bool = False):
        super().__init__("internal explorer detail must not be surfaced")
        self.code = code
        self.recovery_required = recovery_required


def test_only_explicit_pre_settlement_chain_states_are_retryable():
    assert len(RETRYABLE_PAYMENT_CODES) == 5
    for code in RETRYABLE_PAYMENT_CODES:
        payload = public_payment_verification_error(PaymentFailure(code))
        assert payload["success"] is False
        assert payload["error_code"] == code
        assert payload["retryable"] is True
        assert payload["recovery_required"] is False
        assert "internal explorer detail" not in payload["error"]
        assert "same transaction ID" in payload["message"]


def test_business_and_integrity_errors_are_not_retryable():
    for code in ("payment_amount_mismatch", "payment_address_mismatch", "transaction_already_used", ""):
        payload = public_payment_verification_error(PaymentFailure(code))
        assert payload["retryable"] is False
        assert payload["activation_status"] == "not_activated"


def test_recovery_required_is_never_labeled_retryable():
    payload = public_payment_verification_error(PaymentFailure("transaction_not_found", recovery_required=True))
    assert payload["retryable"] is False
    assert payload["recovery_required"] is True
