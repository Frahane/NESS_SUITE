"""Private server-side commercial catalog with live XBTS NCH settlement quotes.

Commercial price anchors are held in private server configuration.  They are
never sent to customer-facing pages.  Customer prices are represented only in
NCH, calculated from the current XBTS market.  A catalogue quote is indicative;
the payment intent independently captures a fresh, immutable NCH amount.
"""
from __future__ import annotations

import os
from decimal import Decimal, InvalidOperation
from typing import Any


class CatalogPricingError(RuntimeError):
    def __init__(self, message: str, *, code: str = "catalog_pricing_unavailable", details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.details = details or {}


def _decimal(value: Any, field: str) -> Decimal:
    try:
        out = Decimal(str(value).strip())
    except (InvalidOperation, TypeError, ValueError):
        raise CatalogPricingError(f"Invalid {field}", code="catalog_price_invalid")
    if not out.is_finite() or out < 0 or out > Decimal("1000000"):
        raise CatalogPricingError(f"Invalid {field}", code="catalog_price_invalid")
    return out


def catalog_price_usdt(product: str, plan: str) -> Decimal:
    """Resolve the configured USDT catalog anchor; never read legacy *_NCH."""
    import config

    product = str(product or "").strip().lower()
    plan = str(plan or "").strip().lower()
    if product == "mail":
        table = config.TIERS
    elif product == "burn":
        table = config.BURN_TIERS
    elif product == "storage":
        table = config.STORAGE_TIERS
    elif product == "ssh":
        table = config.SSH_TIERS
    elif product == "wormhole":
        if plan.startswith("wormhole:"):
            plan = plan.split(":", 1)[1]
        table = config.WORMHOLE_TOOLS
    elif product == "burn_api":
        if plan not in {"month", "api-month", "developer-month"}:
            raise CatalogPricingError("Unknown Burn API plan", code="catalog_plan_invalid")
        return _decimal(config.BURN_API_MONTH_PRICE_USDT, "Burn API USDT price")
    elif product == "voip":
        import json
        raw = os.environ.get("NESS_VOIP_PACKAGE_PRICES_USDT", "{}") or "{}"
        try:
            prices = json.loads(raw)
        except Exception as exc:
            raise CatalogPricingError("Invalid Voice package price map", code="catalog_price_invalid") from exc
        if not isinstance(prices, dict) or plan not in prices:
            raise CatalogPricingError("Unknown Voice package", code="catalog_plan_invalid")
        return _decimal(prices.get(plan), f"voip/{plan} USDT price")
    elif product == "ip_privacy":
        return _decimal(os.environ.get("NESS_VOIP_IP_MASKING_SUBSCRIPTION_PRICE_USDT", "1.50"),
                        "IP Privacy USDT price")
    elif product == "groups":
        return _decimal(os.environ.get("NESS_VOIP_GROUP_SUBSCRIPTION_PRICE_USDT", ""),
                        "Groups monthly USDT price")
    else:
        raise CatalogPricingError("Unknown catalog product", code="catalog_product_invalid")

    item = table.get(plan)
    if not isinstance(item, dict):
        raise CatalogPricingError("Unknown catalog plan", code="catalog_plan_invalid")
    return _decimal(item.get("price_usdt", "0"), f"{product}/{plan} USDT price")


def catalog_plan_ids(product: str) -> tuple[str, ...]:
    """Return the fixed public plan identifiers for a supported UI catalogue."""
    import config

    product = str(product or "").strip().lower()
    tables = {
        "mail": config.TIERS,
        "burn": config.BURN_TIERS,
        "storage": config.STORAGE_TIERS,
        "ssh": config.SSH_TIERS,
        "wormhole": config.WORMHOLE_TOOLS,
    }
    if product in tables:
        return tuple(str(key) for key in tables[product].keys())
    if product == "burn_api":
        return ("month",)
    if product == "voip":
        import json
        raw = os.environ.get("NESS_VOIP_PACKAGE_PRICES_USDT", "{}") or "{}"
        try:
            values = json.loads(raw)
        except Exception as exc:
            raise CatalogPricingError("Invalid Voice package catalogue", code="catalog_price_invalid") from exc
        if not isinstance(values, dict):
            raise CatalogPricingError("Invalid Voice package catalogue", code="catalog_price_invalid")
        return ("5m", "15m", "30m", "60m", "120m", "300m")
    if product in {"ip_privacy", "groups"}:
        return ("monthly",)
    raise CatalogPricingError("Unknown catalog product", code="catalog_product_invalid")


def quote_usdt_price(price_usdt: str | int | Decimal, *, asset: str = "NCH", force: bool = False) -> dict[str, Any]:
    """Produce a short-lived NCH price reference from XBTS bid data.

    The customer is paying with NCH already held on PrivateNess. Full market
    depth on XBTS is not a prerequisite for calculating a service price; the
    oracle keeps execution capacity as separate diagnostic metadata.
    """
    price = _decimal(price_usdt, "USDT catalog price")
    if price <= 0:
        raise CatalogPricingError("This catalog item is free", code="catalog_item_free")
    if os.environ.get("NESS_XBTS_ORACLE_ENABLED", "0").strip().lower() not in {"1", "true", "yes", "on"}:
        raise CatalogPricingError("Live market pricing is temporarily unavailable", code="xbts_oracle_disabled")
    try:
        from xbts_economic_oracle import get_settlement_quote
        buffer_bps = int(os.environ.get("NESS_XBTS_EXECUTION_BUFFER_BPS", "250"))
        premium_bps = 0
        quote = get_settlement_quote(
            str(asset or "NCH").upper(), price,
            buffer_bps=buffer_bps,
            premium_bps=premium_bps,
            force=force,
        )
    except Exception as exc:
        code = getattr(exc, "code", "xbts_market_unavailable")
        raise CatalogPricingError(
            "The current market cannot provide a valid NCH price reference. Please retry shortly.",
            code=str(code),
        ) from exc
    # Pricing and market execution qualification are separate decisions.
    # A customer may already hold NCH and settle directly on PrivateNess, so
    # XBTS depth, bootstrap caps and maker concentration must not erase a
    # quote when the oracle has a valid positive on-chain price reference.
    # The oracle keeps market_capacity_sufficient / production_eligible and
    # its risk diagnostics in the immutable internal payment snapshot.
    if quote.get("success") is not True or quote.get("pricing_available") is not True:
        raise CatalogPricingError(
            "The current market has no valid NCH price reference. Please retry shortly.",
            code="xbts_price_reference_unavailable",
            details={
                "market_capacity_sufficient": quote.get("market_capacity_sufficient"),
                "market_risk": quote.get("market_risk"),
                "pricing_policy": quote.get("pricing_policy"),
                "market_quality_reasons": quote.get("market_quality_reasons"),
                "launch_bootstrap_reasons": quote.get("launch_bootstrap_reasons"),
            },
        )
    amount = int(quote.get("amount_due_atomic_units") or 0)
    if amount <= 0:
        raise CatalogPricingError("The current market produced an invalid payment amount", code="xbts_quote_amount_invalid")
    # Keep the durable receipt compact and free of account identifiers/raw book rows.
    return {
        "catalog_price_usdt": str(quote.get("catalog_price_usdt") or price),
        "settlement_asset": str(quote.get("asset") or asset).upper(),
        "settlement_amount": amount,
        "execution_buffer_bps": int(quote.get("execution_buffer_bps") or 0),
        "target_usdt_with_buffer": quote.get("target_usdt_with_buffer"),
        "market_value_usdt": quote.get("market_value_usdt"),
        "effective_usdt_per_asset": quote.get("effective_usdt_per_asset"),
        "route": quote.get("route"),
        "route_is_atomic": bool(quote.get("route_is_atomic")),
        # Internal payment snapshot only: market depth is diagnostic, not a
        # condition for the user to pay NCH already held in their wallet.
        "market_capacity_sufficient": bool(quote.get("market_capacity_sufficient")),
        "pricing_reference": quote.get("pricing_reference"),
        "market_risk": quote.get("market_risk"),
        "pricing_policy": quote.get("pricing_policy"),
        "maker_count": int(quote.get("maker_count") or 0),
        "top_maker_share_percent": quote.get("top_maker_share_percent"),
        "chain_id": quote.get("chain_id"),
        "market_node": quote.get("node"),
        "head_block_number": int(quote.get("head_block_number") or 0),
        "head_block_time": quote.get("head_block_time"),
        "checked_at_utc": quote.get("checked_at_utc"),
        "quote_expires_at": quote.get("quote_expires_at"),
        "book_sha256": quote.get("book_sha256"),
        "usdt_asset": quote.get("usdt_asset", "XBTSX.USDT"),
        "usdt_asset_id": quote.get("usdt_asset_id", "1.3.5589"),
    }


def quote_catalog_item(product: str, plan: str, *, force: bool = False) -> dict[str, Any]:
    price = catalog_price_usdt(product, plan)
    if price <= 0:
        raise CatalogPricingError("This catalog item is free", code="catalog_item_free")
    result = quote_usdt_price(price, asset="NCH", force=force)
    result.update({"product": str(product).lower(), "plan": str(plan).lower()})
    return result


def quote_catalog_prices(product: str, *, force: bool = False) -> dict[str, Any]:
    """Create customer-safe NCH-only display quotes for every item in a catalogue.

    The values are short-lived estimates for the product cards.  They must not
    be used as payment authorization: payment-intent creation obtains its own
    quote and permanently binds the exact integer NCH amount to its xPub-derived
    receiving address.
    """
    product = str(product or "").strip().lower()
    quotes: dict[str, dict[str, Any]] = {}
    for plan in catalog_plan_ids(product):
        try:
            price = catalog_price_usdt(product, plan)
            if price <= 0:
                quotes[plan] = {"status": "free", "amount_nch": "0"}
                continue
            quote = quote_usdt_price(price, asset="NCH", force=force)
            quotes[plan] = {
                "status": "quoted",
                "amount_nch": str(int(quote["settlement_amount"])),
                "expires_at": quote.get("quote_expires_at"),
            }
        except CatalogPricingError as exc:
            quotes[plan] = {"status": "unavailable", "code": str(exc.code)}
        except Exception:
            # Do not turn a display failure into a fabricated price or disclose
            # private oracle/configuration details to the browser.
            quotes[plan] = {"status": "unavailable", "code": "pricing_unavailable"}
    return {"success": True, "product": product, "asset": "NCH", "quotes": quotes}

