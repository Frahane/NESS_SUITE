from decimal import Decimal

import config
from catalog_pricing import catalog_price_usdt


def test_every_paid_product_catalog_is_usdt_denominated():
    expected = {
        ("mail", "flash"): Decimal("0.01"),
        ("storage", "flash"): Decimal("0.01"),
        ("burn", "flash"): Decimal("0.01"),
        ("ssh", "flash"): Decimal("0.01"),
        ("wormhole", "dpo"): Decimal("0.16"),
        ("burn_api", "month"): Decimal("0.59"),
    }
    for (product, plan), price in expected.items():
        assert catalog_price_usdt(product, plan) == price


def test_catalog_pricing_never_uses_legacy_nch_price_fields(monkeypatch):
    # The compatibility field can exist for old read-only schemas, but pricing
    # must exclusively resolve from price_usdt.
    tier = dict(config.TIERS["flash"])
    tier["price_nch"] = 987654321
    tier["price_usdt"] = "0.123"
    monkeypatch.setitem(config.TIERS, "flash", tier)
    assert catalog_price_usdt("mail", "flash") == Decimal("0.123")


def test_voice_package_catalog_accepts_usdt_json_only(monkeypatch):
    monkeypatch.setenv("NESS_VOIP_PACKAGE_PRICES_USDT", '{"5m":"0.03","30m":"0.12"}')
    assert catalog_price_usdt("voip", "5m") == Decimal("0.03")
    assert catalog_price_usdt("voip", "30m") == Decimal("0.12")


def test_voice_package_rejects_legacy_nch_only_configuration(monkeypatch):
    monkeypatch.delenv("NESS_VOIP_PACKAGE_PRICES_USDT", raising=False)
    monkeypatch.setenv("NESS_VOIP_PACKAGE_PRICES_NCH", '{"5m":1}')
    from catalog_pricing import CatalogPricingError
    try:
        catalog_price_usdt("voip", "5m")
    except CatalogPricingError as exc:
        assert exc.code == "catalog_plan_invalid"
    else:
        raise AssertionError("Legacy NCH package prices must not be accepted")


def test_customer_catalog_quotes_expose_only_short_lived_nch_amounts(monkeypatch):
    import catalog_pricing

    def quote(price, *, asset="NCH", force=False):
        return {"settlement_amount": 1500000, "pricing_available": True, "production_eligible": True,
                "quote_expires_at": "2026-12-11T12:00:00Z"}

    monkeypatch.setattr(catalog_pricing, "quote_usdt_price", quote)
    result = catalog_pricing.quote_catalog_prices("mail")
    assert result["asset"] == "NCH"
    assert result["success"] is True
    assert result["quotes"]["flash"] == {
        "status": "quoted", "amount_nch": "1500000", "expires_at": "2026-12-11T12:00:00Z"
    }
    assert all("usdt" not in key.lower() and key not in {"catalog_price_usdt", "pricing_snapshot"}
               for key in result.keys())
    assert "catalog_price_usdt" not in result["quotes"]["flash"]


def test_partial_xbts_depth_does_not_mark_catalogue_price_unavailable(monkeypatch):
    import catalog_pricing

    monkeypatch.setenv("NESS_XBTS_ORACLE_ENABLED", "1")

    def partial_depth_quote(asset, price, *, buffer_bps, premium_bps, force):
        return {
            "success": True,
            "pricing_available": True,
            "market_capacity_sufficient": False,
            "production_eligible": True,
            "asset": "NCH",
            "amount_due_atomic_units": 512500,
            "token_amount_due": "512500",
            "execution_buffer_bps": buffer_bps,
            "catalog_price_usdt": str(price),
            "quote_expires_at": "2026-12-11T14:00:00Z",
            "pricing_reference": "visible_book_vwap_insufficient_depth",
        }

    import xbts_economic_oracle
    monkeypatch.setattr(xbts_economic_oracle, "get_settlement_quote", partial_depth_quote)
    quote = catalog_pricing.quote_usdt_price("5.00")
    assert quote["settlement_amount"] == 512500
    assert quote["market_capacity_sufficient"] is False
    assert quote["pricing_reference"] == "visible_book_vwap_insufficient_depth"


def test_nch_catalog_quote_remains_available_at_20_usdt_when_execution_is_unqualified(monkeypatch):
    import catalog_pricing
    import xbts_economic_oracle

    monkeypatch.setenv("NESS_XBTS_ORACLE_ENABLED", "1")

    def partial_or_unqualified_quote(asset, price, *, buffer_bps, premium_bps, force):
        assert Decimal(str(price)) == Decimal("20")
        return {
            "success": True,
            "pricing_available": True,
            "production_eligible": False,
            "market_quality_qualified": False,
            "market_capacity_sufficient": False,
            "asset": asset,
            "amount_due_atomic_units": 2050000,
            "token_amount_due": "2050000",
            "execution_buffer_bps": buffer_bps,
            "catalog_price_usdt": str(price),
            "pricing_reference": "visible_book_vwap_insufficient_depth",
            "market_risk": "unqualified",
            "pricing_policy": "unqualified",
            "quote_expires_at": "2026-12-11T19:00:00Z",
        }

    monkeypatch.setattr(xbts_economic_oracle, "get_settlement_quote", partial_or_unqualified_quote)
    quote = catalog_pricing.quote_usdt_price("20")
    assert quote["settlement_amount"] == 2050000
    assert quote["market_capacity_sufficient"] is False
    assert quote["market_risk"] == "unqualified"
