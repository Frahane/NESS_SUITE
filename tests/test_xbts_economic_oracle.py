from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

import pytest

import xbts_economic_oracle as oracle


def _book(base_id: str, quote_id: str, bids=None, asks=None):
    return {
        "base": base_id,
        "quote": quote_id,
        "bids": list(bids or []),
        "asks": list(asks or []),
    }


def _level(base: str, quote: str, *, owner: str, price: str | None = None):
    base_d = Decimal(base)
    quote_d = Decimal(quote)
    if price is None:
        price = str(base_d / quote_d)
    return {
        "base": base,
        "quote": quote,
        "price": price,
        "owner_id": owner,
    }


def _snapshot(*, direct_bids=None, via_nch_bids=None, bts_usdt_bids=None):
    books = {
        "NCH/USDT": _book("1.3.6181", "1.3.5589", direct_bids),
        "NESS/USDT": _book("1.3.6041", "1.3.5589", []),
        "NCH/BTS": _book("1.3.6181", "1.3.0", via_nch_bids),
        "BTS/USDT": _book("1.3.0", "1.3.5589", bts_usdt_bids),
        "NESS/BTS": _book("1.3.6041", "1.3.0", []),
    }
    return {
        "schema": "ness.xbts.economic.snapshot.v1",
        "checked_at_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "chain_id": oracle.EXPECTED_CHAIN_ID,
        "node": "wss://node.xbts.io/ws",
        "head_block_number": 116820999,
        "head_block_time": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "books": books,
        "book_sha256": "a" * 64,
    }


def _diverse_direct_bids():
    # 3 independent buyer accounts; 3,000,000 NCH fully covered.
    # Price is base/quote, while effective proceeds are quote/base.
    return [
        _level("1000000", "10", owner="1.2.1"),
        _level("1000000", "10", owner="1.2.2"),
        _level("1000000", "10", owner="1.2.3"),
    ]


def test_walk_sell_book_uses_bids_and_computes_exact_quote_proceeds():
    book = _book("1.3.6181", "1.3.5589", [
        _level("1000000", "10", owner="1.2.1"),
        _level("500000", "10", owner="1.2.2"),
    ])
    quote = oracle._walk_sell_book(
        book,
        base_id="1.3.6181",
        quote_id="1.3.5589",
        amount_to_sell=Decimal("1500000"),
        base_precision=3,
        quote_precision=6,
    )
    assert quote["complete"] is True
    assert quote["amount_sold"] == "1500000"
    assert quote["quote_received"] == "20"
    assert Decimal(quote["vwap_quote_per_base"]) == Decimal(20) / Decimal(1500000)
    assert quote["makers_observed"] == 2


def test_walk_sell_book_fails_closed_on_wrong_asset_pair():
    with pytest.raises(oracle.XBTSOracleError) as exc:
        oracle._walk_sell_book(
            _book("1.3.6181", "1.3.1295", []),
            base_id="1.3.6181",
            quote_id="1.3.5589",
            amount_to_sell=Decimal("1000"),
            base_precision=3,
            quote_precision=6,
        )
    assert exc.value.code == "xbts_orderbook_pair_mismatch"


def test_walk_sell_book_rejects_price_amount_arithmetic_mismatch():
    book = _book("1.3.6181", "1.3.5589", [{
        "base": "1000000", "quote": "10", "price": "1", "owner_id": "1.2.1"
    }])
    with pytest.raises(oracle.XBTSOracleError) as exc:
        oracle._walk_sell_book(
            book,
            base_id="1.3.6181",
            quote_id="1.3.5589",
            amount_to_sell=Decimal("1000"),
            base_precision=3,
            quote_precision=6,
        )
    assert exc.value.code == "xbts_orderbook_arithmetic_invalid"


def test_full_direct_bid_depth_returns_dynamic_xbtsx_usdt_value(monkeypatch):
    monkeypatch.setenv("NESS_XBTS_MIN_MAKERS", "2")
    monkeypatch.setenv("NESS_XBTS_MAX_TOP_MAKER_SHARE_PERCENT", "70")
    snapshot = _snapshot(direct_bids=_diverse_direct_bids())
    quote = oracle.value_asset_in_usdt(snapshot, "NCH", "2500000")
    assert quote["success"] is True
    assert quote["usdt_asset"] == "XBTSX.USDT"
    assert quote["usdt_asset_id"] == "1.3.5589"
    assert quote["market_value_usdt"] == "25"
    assert quote["route"] == "direct"
    assert quote["production_eligible"] is True
    assert quote["market_quality_qualified"] is True
    assert quote["sell_side"] == "bids"


def test_incomplete_bid_depth_returns_no_price(monkeypatch):
    monkeypatch.setenv("NESS_XBTS_MIN_MAKERS", "2")
    monkeypatch.setenv("NESS_XBTS_MAX_TOP_MAKER_SHARE_PERCENT", "70")
    snapshot = _snapshot(direct_bids=[_level("1000", "0.01", owner="1.2.1")])
    with pytest.raises(oracle.InsufficientLiquidity):
        oracle.value_asset_in_usdt(snapshot, "NCH", "5000000")


def test_concentrated_direct_book_has_indicative_value_but_is_not_production_eligible(monkeypatch):
    monkeypatch.setenv("NESS_XBTS_MIN_MAKERS", "2")
    monkeypatch.setenv("NESS_XBTS_MAX_TOP_MAKER_SHARE_PERCENT", "70")
    snapshot = _snapshot(direct_bids=[
        _level("1000000", "10", owner="1.2.1"),
        _level("1000000", "10", owner="1.2.1"),
    ])
    quote = oracle.value_asset_in_usdt(snapshot, "NCH", "1500000")
    assert quote["market_value_usdt"] == "15"
    assert quote["production_eligible"] is False
    assert "maker_diversity_below_minimum" in quote["market_quality_reasons"][0]


def test_two_leg_bts_route_is_never_atomic_and_requires_explicit_opt_in(monkeypatch):
    monkeypatch.setenv("NESS_XBTS_MIN_MAKERS", "2")
    monkeypatch.setenv("NESS_XBTS_MAX_TOP_MAKER_SHARE_PERCENT", "70")
    snapshot = _snapshot(
        direct_bids=[],
        via_nch_bids=[
            _level("1000000", "2", owner="1.2.1"),
            _level("1000000", "2", owner="1.2.2"),
            _level("1000000", "2", owner="1.2.3"),
        ],
        bts_usdt_bids=[
            _level("2", "0.5", owner="1.2.4"),
            _level("2", "0.5", owner="1.2.5"),
            _level("2", "0.5", owner="1.2.6"),
        ],
    )
    quote = oracle.value_asset_in_usdt(snapshot, "NCH", "1000000", allow_bts_route=False)
    assert quote["route"] == "via_bts"
    assert quote["route_is_atomic"] is False
    assert quote["production_eligible"] is False
    assert quote["market_value_usdt"] == "0.5"


def test_wrong_oracle_asset_ids_are_pinned_not_symbol_resolved():
    assert oracle.ASSETS["USDT"] == {
        "id": "1.3.5589", "symbol": "XBTSX.USDT", "precision": 6
    }


def test_usdt_catalog_price_is_converted_to_dynamic_integer_nch_from_bids(monkeypatch):
    monkeypatch.setenv("NESS_XBTS_MIN_MAKERS", "2")
    monkeypatch.setenv("NESS_XBTS_MAX_TOP_MAKER_SHARE_PERCENT", "70")
    bids = [
        _level("200000", "2", owner="1.2.1"),
        _level("200000", "2", owner="1.2.2"),
        _level("200000", "2", owner="1.2.3"),
    ]
    snapshot = _snapshot(direct_bids=bids)
    quote = oracle.quote_token_amount_for_usdt(snapshot, "NCH", "5.00", buffer_bps=250)
    assert quote["catalog_price_usdt"] == "5"
    assert quote["target_usdt_with_buffer"] == "5.125"
    assert quote["token_amount_due"] == "512500"
    assert quote["amount_due_atomic_units"] == 512500
    assert quote["settlement_precision"] == 0  # Fiber Coin-Hours are whole NCH
    assert quote["market_value_usdt"] == "5.125"
    assert quote["production_eligible"] is True
    assert quote["maker_count"] == 3
    assert quote["pricing_available"] is True
    assert quote["market_capacity_sufficient"] is True


def test_usdt_catalog_quote_rounds_payer_amount_up_to_whole_nch(monkeypatch):
    snapshot = _snapshot(direct_bids=[_level("1000000", "10", owner="1.2.1")])
    quote = oracle.quote_token_amount_for_usdt(snapshot, "NCH", "5.123456", buffer_bps=0)
    assert quote["token_amount_due"] == "512346"
    assert quote["amount_due_atomic_units"] == 512346
    assert Decimal(quote["market_value_usdt"]) >= Decimal("5.123456")


def test_launch_bootstrap_accepts_one_identified_bid_maker_for_small_usdt_catalog(monkeypatch):
    monkeypatch.setenv("NESS_XBTS_MIN_MAKERS", "2")
    monkeypatch.setenv("NESS_XBTS_MAX_TOP_MAKER_SHARE_PERCENT", "70")
    monkeypatch.setenv("NESS_XBTS_LAUNCH_BOOTSTRAP_ENABLED", "1")
    monkeypatch.setenv("NESS_XBTS_LAUNCH_MAX_CATALOG_USDT", "20")
    monkeypatch.setenv("NESS_XBTS_LAUNCH_MAX_MAKER_SHARE_PERCENT", "100")
    snapshot = _snapshot(direct_bids=[_level("1000000", "10", owner="1.2.900")])

    quote = oracle.quote_token_amount_for_usdt(snapshot, "NCH", "5.00", buffer_bps=250)

    assert quote["market_quality_qualified"] is False
    assert quote["production_eligible"] is True
    assert quote["launch_bootstrap_enabled"] is True
    assert quote["launch_bootstrap_eligible"] is True
    assert quote["pricing_policy"] == "launch_bootstrap_single_maker"
    assert quote["market_risk"] == "concentrated"
    assert quote["maker_count"] == 1
    assert Decimal(quote["top_maker_share_percent"]) == Decimal("100")
    assert quote["target_usdt_with_buffer"] == "5.125"
    assert Decimal(quote["market_value_usdt"]) >= Decimal("5.125")


def test_launch_bootstrap_keeps_price_when_visible_depth_is_too_small(monkeypatch):
    monkeypatch.setenv("NESS_XBTS_MIN_MAKERS", "2")
    monkeypatch.setenv("NESS_XBTS_MAX_TOP_MAKER_SHARE_PERCENT", "70")
    monkeypatch.setenv("NESS_XBTS_LAUNCH_BOOTSTRAP_ENABLED", "1")
    monkeypatch.setenv("NESS_XBTS_LAUNCH_MAX_CATALOG_USDT", "20")
    monkeypatch.setenv("NESS_XBTS_LAUNCH_MAX_MAKER_SHARE_PERCENT", "100")
    shallow = _snapshot(direct_bids=[_level("100000", "1", owner="1.2.900")])
    indicative = oracle.quote_token_amount_for_usdt(shallow, "NCH", "5.00", buffer_bps=250)
    assert indicative["pricing_available"] is True
    assert indicative["market_capacity_sufficient"] is False
    assert indicative["pricing_reference"] == "visible_book_vwap_insufficient_depth"
    assert indicative["amount_due_atomic_units"] > 0
    assert indicative["production_eligible"] is True

    sufficient = _snapshot(direct_bids=[_level("10000000", "100", owner="1.2.900")])
    over_cap = oracle.quote_token_amount_for_usdt(sufficient, "NCH", "25.00", buffer_bps=250)
    assert over_cap["production_eligible"] is False
    assert over_cap["launch_bootstrap_eligible"] is False
    assert "catalogue_price_exceeds_launch_cap" in over_cap["launch_bootstrap_reasons"]


def test_usdt_catalog_quote_returns_indicative_nch_amount_when_bid_depth_is_insufficient():
    snapshot = _snapshot(direct_bids=[_level("300000", "3", owner="1.2.1")])
    quote = oracle.quote_token_amount_for_usdt(snapshot, "NCH", "5.00", buffer_bps=250)
    assert quote["pricing_available"] is True
    assert quote["market_capacity_sufficient"] is False
    assert quote["amount_due_atomic_units"] == 512500
    assert Decimal(quote["market_value_usdt"]) >= Decimal("5.125")


def test_usdt_catalog_quote_rejects_bad_buffer_and_premium():
    snapshot = _snapshot(direct_bids=_diverse_direct_bids())
    with pytest.raises(oracle.XBTSOracleError) as exc:
        oracle.quote_token_amount_for_usdt(snapshot, "NCH", "5", buffer_bps=-1)
    assert exc.value.code == "xbts_buffer_invalid"
    with pytest.raises(oracle.XBTSOracleError) as exc:
        oracle.quote_token_amount_for_usdt(snapshot, "NCH", "5", premium_bps=10001)
    assert exc.value.code == "xbts_premium_invalid"


def test_20_usdt_catalog_price_exists_with_partial_depth_outside_launch_qualification(monkeypatch):
    monkeypatch.setenv("NESS_XBTS_MIN_MAKERS", "2")
    monkeypatch.setenv("NESS_XBTS_MAX_TOP_MAKER_SHARE_PERCENT", "70")
    monkeypatch.setenv("NESS_XBTS_LAUNCH_BOOTSTRAP_ENABLED", "0")
    monkeypatch.setenv("NESS_XBTS_LAUNCH_MAX_CATALOG_USDT", "5")
    shallow = _snapshot(direct_bids=[_level("100000", "1", owner="1.2.900")])

    quote = oracle.quote_token_amount_for_usdt(shallow, "NCH", "20.00", buffer_bps=250)

    assert quote["pricing_available"] is True
    assert quote["market_capacity_sufficient"] is False
    assert quote["production_eligible"] is False
    assert quote["catalog_price_usdt"] == "20"
    assert quote["token_amount_due"] == "2050000"
    assert quote["pricing_reference"] == "visible_book_vwap_insufficient_depth"
