"""Stable, customer-safe error contract for transient on-chain verification states."""

from __future__ import annotations


RETRYABLE_PAYMENT_CODES = frozenset({
    "transaction_not_found",
    "transaction_status_unavailable",
    "transaction_unconfirmed",
    "transaction_inclusion_pending",
    "confirmations_pending",
})

_PUBLIC_MESSAGES = {
    "transaction_not_found": (
        "Your transfer has not appeared on the network yet. Keep the same transaction ID; do not pay again."
    ),
    "transaction_status_unavailable": (
        "The network is still checking your transfer. Keep the same transaction ID; do not pay again."
    ),
    "transaction_unconfirmed": (
        "Your transfer has been found and is awaiting confirmation. Keep the same transaction ID; do not pay again."
    ),
    "transaction_inclusion_pending": (
        "Your transfer is being indexed by the network. Keep the same transaction ID; do not pay again."
    ),
    "confirmations_pending": (
        "Your transfer is awaiting the required confirmation depth. Keep the same transaction ID; do not pay again."
    ),
}


def public_payment_verification_error(exc: BaseException) -> dict[str, object]:
    """Return a stable API payload without exposing explorer/provider internals.

    Only the five explicit pre-settlement chain states can be auto-retried by
    the browser. All other failures remain non-retryable and are handled by
    the current manual recovery/support workflow.
    """
    code = str(getattr(exc, "code", "") or "").strip().lower()
    recovery_required = bool(getattr(exc, "recovery_required", False))
    retryable = code in RETRYABLE_PAYMENT_CODES and not recovery_required
    if retryable:
        message = _PUBLIC_MESSAGES[code]
    else:
        message = (
            "We could not verify this transfer for the current payment request. "
            "Keep the same transaction ID and do not send another payment."
        )
    return {
        "success": False,
        "error": message,
        "message": message,
        "error_code": code or None,
        "retryable": retryable,
        "recovery_required": recovery_required,
        "payment_status": "unverified",
        "activation_status": "not_activated",
    }
