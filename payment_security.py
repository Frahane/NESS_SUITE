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


def _mapping_value(intent: Mapping[str, Any], key: str, default: Any = None) -> Any:
    """Read both normal mappings and sqlite3.Row objects safely."""
    try:
        return intent[key]
    except (KeyError, IndexError, TypeError):
        return default


def payment_intent_can_be_verified(intent: Mapping[str, Any] | None, *, now: datetime | None = None) -> bool:
    """Allow live intents and exact late recovery for immutable xPub allocations.

    An expired xPub intent remains attributable to one permanent receiving
    address. A late verifier still has to prove the exact address, amount,
    minimum confirmations, intent creation bound and an unused TXID. This is
    deliberately unavailable for shared/static receiving addresses, where an
    expired payment could not be assigned safely from address ownership alone.
    """
    if intent is None:
        return False
    status = str(_mapping_value(intent, "status", "") or "").lower()
    if status not in {"pending", "expired"}:
        return False
    if status == "pending" and payment_intent_is_live(intent, now=now):
        return True
    try:
        created = _parse_utc(intent["created_at"])
        expires = _parse_utc(intent["expires_at"])
        source = str(_mapping_value(intent, "address_source", "") or "").lower()
        wallet_id = str(_mapping_value(intent, "wallet_id", "") or "").strip()
        branch = int(_mapping_value(intent, "derivation_branch"))
        index = int(_mapping_value(intent, "derivation_index"))
        if expires <= created or source != "xpub" or not wallet_id or branch != 0 or index < 0:
            return False
        return True
    except (KeyError, TypeError, ValueError, OverflowError):
        return False
