"""Shared fail-closed helpers for payment-intent lifecycle validation."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping


def _parse_utc(value: Any) -> datetime:
    """Parse an ISO-8601 timestamp; legacy naive values are interpreted as UTC."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("missing timestamp")
    parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def payment_intent_is_live(intent: Mapping[str, Any] | None, *, now: datetime | None = None) -> bool:
    """Return True only for a structurally valid, unexpired payment intent.

    Missing or malformed timestamps are invalid. Expiration must be strictly
    later than creation and strictly later than the supplied/current UTC time.
    This helper deliberately fails closed rather than treating parse errors as
    a reason to continue payment processing.
    """
    if intent is None:
        return False
    try:
        created = _parse_utc(intent["created_at"])
        expires = _parse_utc(intent["expires_at"])
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        current = current.astimezone(timezone.utc)
    except (KeyError, TypeError, ValueError, OverflowError):
        return False
    return expires > created and expires > current
