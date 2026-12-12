from decimal import Decimal

import pytest

from scripts.xbts_market_probe import ProbeError, compute_bid_vwap, _normalise_ticker_payload


def test_ticker_payload_accepts_v2_envelope():
    timestamp, tickers = _normalise_ticker_payload({
        "timestamp": 123,
        "ticker": {"USDT_NCH": {"base_symbol": "USDT", "quote_symbol": "NCH"}},
    })
    assert timestamp == 123
    assert tickers["USDT_NCH"]["quote_symbol"] == "NCH"


def _book():
    return {
        "base": "USDT",
        "quote": "NCH",
        "bids": [
            {"price": "0.000002", "quote": "10000000", "base": "20"},
            {"price": "0.000001", "quote": "30000000", "base": "30"},
        ],
        "asks": [],
    }


def test_bid_vwap_consumes_exact_usdt_depth_and_returns_usdt_per_asset():
    result = compute_bid_vwap(_book(), Decimal("50"))
    # 20 USDT / 10M NCH + 30 USDT / 30M NCH = 50 USDT / 40M NCH.
    assert result["complete"] is True
    assert Decimal(result["vwap_usdt_per_asset"]) == Decimal("0.00000125")
    assert Decimal(result["asset_amount"]) == Decimal("40000000")


def test_partial_final_order_is_walked_exactly():
    result = compute_bid_vwap(_book(), Decimal("25"))
    # 20 USDT at 2e-6 and 5 USDT at 1e-6 => 15M NCH.
    assert result["complete"] is True
    assert Decimal(result["covered_usdt"]) == Decimal("25")
    assert Decimal(result["asset_amount"]) == Decimal("15000000")
    assert Decimal(result["vwap_usdt_per_asset"]) == Decimal("0.000001666666666666666666666666666666666666667")


def test_reports_insufficient_depth_without_inventing_rate():
    result = compute_bid_vwap(_book(), Decimal("100"))
    assert result["complete"] is False
    assert result["vwap_usdt_per_asset"] is None
    assert Decimal(result["covered_usdt"]) == Decimal("50")


def test_rejects_wrong_market_orientation():
    with pytest.raises(ProbeError, match="Unexpected orderbook orientation"):
        compute_bid_vwap({"base": "NCH", "quote": "USDT", "bids": [], "asks": []}, Decimal("50"))


def test_rejects_schema_mismatch_between_price_and_amount():
    book = {
        "base": "USDT",
        "quote": "NCH",
        "bids": [{"price": "0.000002", "quote": "10000000", "base": "15"}],
        "asks": [],
    }
    with pytest.raises(ProbeError, match="does not match base notional"):
        compute_bid_vwap(book, Decimal("50"))


def _sample_report():
    from scripts.xbts_market_probe import PAIR_SPECS

    pairs = []
    for spec in PAIR_SPECS:
        asset = spec["asset"]
        book = _book() if asset == "NCH" else {
            "base": "USDT",
            "quote": "NESS",
            "bids": [{"price": "0.0002", "quote": "250000", "base": "50"}],
            "asks": [{"price": "0.00021", "quote": "100000", "base": "21"}],
        }
        from scripts.xbts_market_probe import compute_bid_vwap
        v50 = compute_bid_vwap(book, Decimal("50"))
        v100 = compute_bid_vwap(book, Decimal("100"))
        pairs.append({
            "asset": asset,
            "market": spec["market"],
            "api_ticker": spec["ticker"],
            "ticker": {"is_frozen": 0},
            "orderbook": {
                "base": book["base"],
                "quote": book["quote"],
                "timestamp": 1234567890,
                "best_bid_usdt_per_asset": "0.000002" if asset == "NCH" else "0.0002",
                "best_ask_usdt_per_asset": "0.000003" if asset == "NCH" else "0.00021",
                "spread_bps": "1000",
                "total_bid_depth_usdt": "50",
                "bid_vwap_50_usdt": v50,
                "bid_vwap_100_usdt": v100,
            },
            "trades": {"newest_trade_age_seconds": 30},
            "source_response_sha256": {
                "orderbook": "a" * 64,
                "trades": "b" * 64,
            },
        })
    return {
        "checked_at": 1234567890,
        "checked_at_utc": "2009-02-13T23:31:30+00:00",
        "api_root": "https://cmc.xbts.io/v2",
        "pairs": pairs,
    }


def test_shadow_database_appends_one_row_per_market_and_checks_integrity(tmp_path):
    import sqlite3
    from scripts.xbts_market_probe import persist_shadow_observations

    db_path = tmp_path / "private" / "xbts-shadow.sqlite3"
    count = persist_shadow_observations(db_path, _sample_report())
    assert count == 2
    with sqlite3.connect(db_path) as conn:
        rows = conn.execute(
            "SELECT market, bid_vwap_50_usdt, orderbook_sha256 FROM xbts_market_observations ORDER BY market"
        ).fetchall()
        assert [row[0] for row in rows] == ["XBTSX.NCH_USDT", "XBTSX.NESS_USDT"]
        assert all(row[1] is not None for row in rows)
        assert all(row[2] == "a" * 64 for row in rows)
        assert conn.execute("PRAGMA quick_check").fetchone()[0] == "ok"


def test_shadow_database_is_append_only(tmp_path):
    import sqlite3
    from scripts.xbts_market_probe import persist_shadow_observations

    db_path = tmp_path / "xbts-shadow.sqlite3"
    persist_shadow_observations(db_path, _sample_report())
    with sqlite3.connect(db_path) as conn:
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("UPDATE xbts_market_observations SET bid_depth_usdt='0' WHERE id=1")
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("DELETE FROM xbts_market_observations WHERE id=1")


def test_shadow_database_appends_subsequent_snapshots(tmp_path):
    from scripts.xbts_market_probe import persist_shadow_observations

    db_path = tmp_path / "xbts-shadow.sqlite3"
    report = _sample_report()
    assert persist_shadow_observations(db_path, report) == 2
    report["checked_at"] += 900
    assert persist_shadow_observations(db_path, report) == 4
