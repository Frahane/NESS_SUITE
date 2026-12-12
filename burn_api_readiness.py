"""Single source of truth for NESS Burn Developer API sale readiness.

The public UI, checkout endpoint, local feature audit and production preflight
must agree on the exact same fail-closed prerequisites. Burn's two required HMAC
peppers are supplied by the merged project dotenv/process environment; this gate
does not depend on unrelated app-private Voice or Web Push secret loading.
This module is pure: it accepts settings and never reads or emits secret values.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Mapping
from urllib.parse import urlsplit

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


def _enabled(value: object, default: bool = False) -> bool:
    if value is None:
        return default
    return str(value).strip().lower() in _TRUE


def _integer(settings: Mapping[str, object], key: str, default: int) -> int | None:
    raw = settings.get(key, default)
    try:
        if isinstance(raw, bool):
            return None
        value = int(str(raw).strip())
        return value
    except (TypeError, ValueError, OverflowError):
        return None


def _positive_price(settings: Mapping[str, object]) -> bool:
    try:
        price = Decimal(str(settings.get("BURN_API_MONTH_PRICE_USDT", "0")).strip())
        return price.is_finite() and Decimal("0") < price <= Decimal("1000000")
    except (InvalidOperation, TypeError, ValueError, OverflowError):
        return False


def _https_origins(settings: Mapping[str, object]) -> bool:
    raw = str(settings.get("NESS_EXPLORER_URLS", "https://ness-explorer.magnetosphere.net") or "")
    values = [item.strip() for item in raw.split(",") if item.strip()]
    if not values:
        values = ["https://ness-explorer.magnetosphere.net"]
    for value in values:
        try:
            parsed = urlsplit(value)
            if (
                parsed.scheme.lower() != "https"
                or not parsed.hostname
                or parsed.username is not None
                or parsed.password is not None
                or parsed.port not in (None, 443)
                or parsed.path not in {"", "/"}
                or parsed.query
                or parsed.fragment
            ):
                return False
        except (TypeError, ValueError):
            return False
    return True


def evaluate_burn_api_readiness(
    settings: Mapping[str, object], *, month_plan_max_size_mb: int = 51200
) -> dict:
    """Return safe blocker codes and a boolean for paid API sales.

    ``BURN_API_ENABLED`` is the operator's explicit sales switch, not a bypass
    for secret, pricing, upload, wallet or chain-verification requirements.
    A disabled product reports only ``sales_disabled``; once requested, every
    remaining blocker is collected so an operator can fix them in one pass.
    """
    enabled = _enabled(settings.get("BURN_API_ENABLED"), False)
    if not enabled:
        return {"enabled": False, "ready": False, "blockers": ["sales_disabled"]}

    blockers: list[str] = []
    api_pepper = str(settings.get("BURN_API_KEY_PEPPER", "") or "").strip()
    rate_pepper = str(settings.get("BURN_API_RATE_LIMIT_PEPPER", "") or "").strip()
    sandbox_pepper = str(settings.get("BURN_API_SANDBOX_PEPPER", "") or "").strip()
    webhook_key = str(settings.get("BURN_API_WEBHOOK_ENCRYPTION_KEY", "") or "").strip()

    if len(api_pepper.encode("utf-8")) < 32:
        blockers.append("key_pepper_missing")
    rate_is_distinct = bool(rate_pepper) and all(
        not other or rate_pepper.casefold() != other.casefold()
        for other in (api_pepper, sandbox_pepper, webhook_key)
    )
    if len(rate_pepper.encode("utf-8")) < 32 or not rate_is_distinct:
        blockers.append("rate_limit_pepper_missing_or_reused")

    if not _positive_price(settings):
        blockers.append("price_not_positive")

    if not _enabled(settings.get("NESS_XBTS_ORACLE_ENABLED"), False):
        blockers.append("pricing_oracle_disabled")
    if not _enabled(settings.get("NESS_XBTS_PRICING_ACTIVATION_CONFIRMED"), False):
        blockers.append("pricing_activation_unconfirmed")

    term_days = _integer(settings, "BURN_API_MONTH_DAYS", 30)
    if term_days != 30:
        blockers.append("subscription_term_invalid")

    drop_cap = _integer(settings, "BURN_API_MAX_DROP_MB", 1984)
    monthly_cap = _integer(settings, "BURN_API_MONTHLY_BYTES_MB", 102400)
    request_cap = _integer(settings, "MAX_CONTENT_LENGTH_MB", 2048)
    if request_cap is None:
        request_cap = 0
    else:
        request_cap = max(64, request_cap)
    try:
        plan_cap = int(month_plan_max_size_mb)
    except (TypeError, ValueError, OverflowError):
        plan_cap = 0
    upload_ok = bool(
        drop_cap is not None
        and drop_cap >= 1
        and plan_cap >= 1
        and drop_cap <= plan_cap
        and request_cap >= 64
        and drop_cap + 1 <= request_cap
    )
    if not upload_ok:
        blockers.append("upload_limit_mismatch")
    if monthly_cap is None or drop_cap is None or monthly_cap < drop_cap:
        blockers.append("monthly_quota_below_drop_limit")

    xpub_enabled = _enabled(settings.get("NCH_XPUB_ENABLED"), True)
    if xpub_enabled:
        if not str(settings.get("NCH_ACCOUNT_XPUB", "") or "").strip():
            blockers.append("treasury_xpub_missing")
        if not str(settings.get("NCH_XPUB_WALLET_ID", "privateness-treasury") or "").strip():
            blockers.append("treasury_xpub_wallet_id_missing")
    elif not str(settings.get("NCH_PAYMENT_ADDRESS", "") or "").strip():
        blockers.append("treasury_address_missing")

    if not _https_origins(settings):
        blockers.append("chain_explorer_https_invalid")

    # Preserve order while protecting the public contract against duplicates.
    blockers = list(dict.fromkeys(blockers))
    return {"enabled": True, "ready": not blockers, "blockers": blockers}
