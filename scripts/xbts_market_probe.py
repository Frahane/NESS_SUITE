#!/usr/bin/env python3
"""Read-only XBTS market probe for NESS/NCH pricing calibration.

No API key is required. This script NEVER places orders, moves funds, writes the
application database, or changes product prices. It only reads XBTS public
market endpoints and emits a diagnostic JSON report.

The XBTS v2 docs use API ticker names in quote_base order (e.g. USDT_BTC for
market BTC/USDT). Therefore:
  market XBTSX.NCH_USDT -> API ticker USDT_NCH
  market XBTSX.NESS_USDT -> API ticker USDT_NESS

The docs have historically shown both /v2 and /api/v2 path prefixes. We probe
both documented roots and select the first one whose /tickers response has the
expected schema. Override with --api-root when XBTS provides a definitive URL.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, getcontext
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

getcontext().prec = 40

DEFAULT_API_ROOTS = (
    "https://cmc.xbts.io/v2",
    "https://cmc.xbts.io/api/v2",
)
USER_AGENT = "NESS-SUITE-XBTS-Market-Probe/1.0 (+read-only; no trading)"
PAIR_SPECS = (
    {"asset": "NCH", "market": "XBTSX.NCH_USDT", "ticker": "USDT_NCH"},
    {"asset": "NESS", "market": "XBTSX.NESS_USDT", "ticker": "USDT_NESS"},
)
ZERO = Decimal("0")


class ProbeError(RuntimeError):
    pass


def _decimal(value: Any, *, field: str) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ProbeError(f"Invalid decimal in field {field}: {value!r}") from None
    if not result.is_finite():
        raise ProbeError(f"Non-finite decimal in field {field}")
    return result


def _request_json(url: str, *, timeout: float = 12.0, with_digest: bool = False) -> Any:
    request = Request(url, headers={"Accept": "application/json", "User-Agent": USER_AGENT})
    try:
        with urlopen(request, timeout=timeout) as response:
            status = getattr(response, "status", 200)
            if status != 200:
                raise ProbeError(f"HTTP {status} from {url}")
            raw = response.read(8 * 1024 * 1024 + 1)
            if len(raw) > 8 * 1024 * 1024:
                raise ProbeError(f"Response too large from {url}")
    except HTTPError as exc:
        raise ProbeError(f"HTTP {exc.code} from {url}") from None
    except URLError as exc:
        raise ProbeError(f"Network/TLS error from {url}: {exc.reason}") from None
    except TimeoutError:
        raise ProbeError(f"Timeout from {url}") from None
    digest = hashlib.sha256(raw).hexdigest()
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ProbeError(f"Non-JSON response from {url}") from None
    return (payload, digest) if with_digest else payload


def _normalise_ticker_payload(payload: Any) -> tuple[int | None, dict[str, dict[str, Any]]]:
    if not isinstance(payload, dict):
        raise ProbeError("Ticker endpoint did not return a JSON object")
    raw = payload.get("ticker", payload)
    if not isinstance(raw, dict):
        raise ProbeError("Ticker payload has no ticker object")
    timestamp = payload.get("timestamp")
    try:
        timestamp = int(timestamp) if timestamp is not None else None
    except (TypeError, ValueError):
        timestamp = None
    return timestamp, {str(k).upper(): v for k, v in raw.items() if isinstance(v, dict)}


def discover_api_root(api_roots: tuple[str, ...], timeout: float) -> tuple[str, dict[str, dict[str, Any]], int | None, list[dict[str, str]]]:
    errors: list[dict[str, str]] = []
    for root in api_roots:
        root = root.rstrip("/")
        try:
            payload = _request_json(root + "/tickers", timeout=timeout)
            timestamp, tickers = _normalise_ticker_payload(payload)
            if not tickers:
                raise ProbeError("Ticker endpoint returned no ticker records")
            return root, tickers, timestamp, errors
        except ProbeError as exc:
            errors.append({"root": root, "error": str(exc)})
    raise ProbeError("Could not find a working XBTS v2 API root: " + json.dumps(errors, ensure_ascii=False))


def _fetch_assets(root: str, timeout: float) -> dict[str, Any]:
    payload = _request_json(root + "/assets", timeout=timeout)
    if not isinstance(payload, dict):
        raise ProbeError("Assets endpoint did not return a JSON object")
    return {str(k).upper(): v for k, v in payload.items() if isinstance(v, dict)}


def _ticker_meta(ticker: dict[str, Any], api_pair: str) -> dict[str, Any]:
    # Do not guess pair direction from UI labels. Require explicit API metadata.
    base_symbol = str(ticker.get("base_symbol") or "").upper()
    quote_symbol = str(ticker.get("quote_symbol") or "").upper()
    if base_symbol and quote_symbol and (base_symbol, quote_symbol) not in {
        ("USDT", "NCH"), ("USDT", "NESS")
    }:
        raise ProbeError(f"Unexpected base/quote orientation for {api_pair}: {base_symbol}/{quote_symbol}")
    return {
        "base_symbol": base_symbol or None,
        "quote_symbol": quote_symbol or None,
        "last_usdt_per_asset": ticker.get("last"),
        "best_bid_usdt_per_asset": ticker.get("buy"),
        "best_ask_usdt_per_asset": ticker.get("sell"),
        "base_volume_24h": ticker.get("base_volume"),
        "quote_volume_24h": ticker.get("quote_volume"),
        "change_24h_percent": ticker.get("change"),
        "is_frozen": ticker.get("isFrozen"),
        "url": ticker.get("url"),
    }


def compute_bid_vwap(orderbook: dict[str, Any], target_usdt: Decimal) -> dict[str, Any]:
    """Walk API v2 bids to an exact USDT target and calculate executable VWAP.

    For API ticker USDT_NCH, `base` is USDT and `quote` is NCH. The API
    provides price in base units per quote unit (USDT per NCH). The final
    order level is proportionally consumed when it exceeds the target.
    """
    base = str(orderbook.get("base") or "").upper()
    quote = str(orderbook.get("quote") or "").upper()
    if base != "USDT" or quote not in {"NCH", "NESS"}:
        raise ProbeError(f"Unexpected orderbook orientation: base={base!r}, quote={quote!r}")
    bids = orderbook.get("bids")
    asks = orderbook.get("asks")
    if not isinstance(bids, list) or not isinstance(asks, list):
        raise ProbeError("Orderbook must contain bids and asks arrays")

    def parse_levels(levels: list, side: str) -> list[dict[str, Decimal]]:
        result = []
        for index, row in enumerate(levels):
            if not isinstance(row, dict):
                raise ProbeError(f"Malformed {side} level #{index}")
            price = _decimal(row.get("price"), field=f"{side}[{index}].price")
            quote_qty = _decimal(row.get("quote"), field=f"{side}[{index}].quote")
            base_notional = _decimal(row.get("base"), field=f"{side}[{index}].base")
            if price <= 0 or quote_qty < 0 or base_notional < 0:
                raise ProbeError(f"Non-positive/negative {side} level #{index}")
            if quote_qty == 0 or base_notional == 0:
                continue
            implied = price * quote_qty
            tolerance = max(Decimal("0.00000001"), abs(base_notional) * Decimal("0.0001"))
            if abs(implied - base_notional) > tolerance:
                raise ProbeError(
                    f"{side} level #{index} price*quote does not match base notional; "
                    "possible API schema/orientation change"
                )
            result.append({"price": price, "quote": quote_qty, "base": base_notional})
        return result

    parsed_bids = parse_levels(bids, "bids")
    parsed_asks = parse_levels(asks, "asks")
    if any(parsed_bids[i]["price"] < parsed_bids[i + 1]["price"] for i in range(len(parsed_bids) - 1)):
        raise ProbeError("XBTS bids are not sorted highest-to-lowest; refusing an unsafe VWAP")
    if any(parsed_asks[i]["price"] > parsed_asks[i + 1]["price"] for i in range(len(parsed_asks) - 1)):
        raise ProbeError("XBTS asks are not sorted lowest-to-highest; refusing a misleading spread")

    total_bid_usdt = sum((r["base"] for r in parsed_bids), ZERO)
    total_bid_asset = sum((r["quote"] for r in parsed_bids), ZERO)
    total_ask_usdt = sum((r["base"] for r in parsed_asks), ZERO)
    total_ask_asset = sum((r["quote"] for r in parsed_asks), ZERO)

    covered_usdt = ZERO
    asset_amount = ZERO
    for row in parsed_bids:
        remaining = target_usdt - covered_usdt
        if remaining <= ZERO:
            break
        take_usdt = min(row["base"], remaining)
        take_asset = take_usdt / row["price"]
        covered_usdt += take_usdt
        asset_amount += take_asset
        if covered_usdt >= target_usdt:
            break

    complete = covered_usdt >= target_usdt and asset_amount > ZERO
    vwap = target_usdt / asset_amount if complete else None
    best_bid = parsed_bids[0]["price"] if parsed_bids else None
    best_ask = parsed_asks[0]["price"] if parsed_asks else None
    spread_bps = None
    if best_bid and best_ask and best_ask >= best_bid:
        mid = (best_bid + best_ask) / Decimal(2)
        spread_bps = ((best_ask - best_bid) / mid * Decimal(10000)) if mid else None

    return {
        "base": base,
        "quote": quote,
        "timestamp": orderbook.get("timestamp"),
        "best_bid_usdt_per_asset": str(best_bid) if best_bid is not None else None,
        "best_ask_usdt_per_asset": str(best_ask) if best_ask is not None else None,
        "spread_bps": str(spread_bps) if spread_bps is not None else None,
        "total_bid_depth_usdt": str(total_bid_usdt),
        "total_bid_asset": str(total_bid_asset),
        "total_ask_depth_usdt": str(total_ask_usdt),
        "total_ask_asset": str(total_ask_asset),
        "target_usdt": str(target_usdt),
        "covered_usdt": str(covered_usdt),
        "asset_amount": str(asset_amount),
        "vwap_usdt_per_asset": str(vwap) if vwap is not None else None,
        "complete": complete,
        "bid_levels_count": len(parsed_bids),
        "ask_levels_count": len(parsed_asks),
    }


def _summarise_trades(trades: Any) -> dict[str, Any]:
    if not isinstance(trades, list):
        raise ProbeError("Trades endpoint did not return an array")
    rows = [row for row in trades if isinstance(row, dict)]
    newest = max((int(row.get("timestamp", 0) or 0) for row in rows), default=0)
    now = int(time.time())
    recent = [row for row in rows if int(row.get("timestamp", 0) or 0) >= now - 86400]
    base_volume = ZERO
    quote_volume = ZERO
    for row in recent:
        base_volume += _decimal(row.get("base_volume", 0), field="trades.base_volume")
        quote_volume += _decimal(row.get("quote_volume", 0), field="trades.quote_volume")
    return {
        "rows_returned": len(rows),
        "rows_last_24h": len(recent),
        "newest_trade_timestamp": newest or None,
        "newest_trade_age_seconds": max(0, now - newest) if newest else None,
        "sum_base_volume_last_24h": str(base_volume),
        "sum_quote_volume_last_24h": str(quote_volume),
        "note": "Trade volumes are summed from the returned sample only; not guaranteed full 24h if API caps history.",
    }


def probe_pair(root: str, pair: dict[str, str], ticker: dict[str, Any], timeout: float) -> dict[str, Any]:
    api_pair = pair["ticker"]
    meta = _ticker_meta(ticker, api_pair)
    orderbook_url = f"{root}/orderbook/{api_pair}?{urlencode({'depth': 100})}"
    trades_url = f"{root}/trades/{api_pair}?{urlencode({'limit': 100})}"
    orderbook, orderbook_sha256 = _request_json(orderbook_url, timeout=timeout, with_digest=True)
    trades, trades_sha256 = _request_json(trades_url, timeout=timeout, with_digest=True)
    book_50 = compute_bid_vwap(orderbook, Decimal("50"))
    book_100 = compute_bid_vwap(orderbook, Decimal("100"))
    book_report = {
        "base": book_50["base"],
        "quote": book_50["quote"],
        "timestamp": book_50["timestamp"],
        "best_bid_usdt_per_asset": book_50["best_bid_usdt_per_asset"],
        "best_ask_usdt_per_asset": book_50["best_ask_usdt_per_asset"],
        "spread_bps": book_50["spread_bps"],
        "total_bid_depth_usdt": book_50["total_bid_depth_usdt"],
        "total_bid_asset": book_50["total_bid_asset"],
        "total_ask_depth_usdt": book_50["total_ask_depth_usdt"],
        "total_ask_asset": book_50["total_ask_asset"],
        "bid_vwap_50_usdt": book_50,
        "bid_vwap_100_usdt": book_100,
        "bid_levels_count": book_50["bid_levels_count"],
        "ask_levels_count": book_50["ask_levels_count"],
    }
    return {
        "asset": pair["asset"],
        "market": pair["market"],
        "api_ticker": api_pair,
        "ticker": meta,
        "orderbook": book_report,
        "trades": _summarise_trades(trades),
        "source_response_sha256": {
            "orderbook": orderbook_sha256,
            "trades": trades_sha256,
        },
        "source_urls": {
            "ticker": f"{root}/tickers/{api_pair}",
            "orderbook": orderbook_url,
            "trades": trades_url,
        },
    }


def _fetch_specific_ticker(root: str, api_pair: str, all_tickers: dict[str, dict[str, Any]], timeout: float) -> dict[str, Any]:
    if api_pair in all_tickers:
        return all_tickers[api_pair]
    payload = _request_json(f"{root}/tickers/{api_pair}", timeout=timeout)
    if not isinstance(payload, dict):
        raise ProbeError(f"Ticker endpoint malformed for {api_pair}")
    value = payload.get(api_pair) or payload.get(api_pair.upper())
    if not isinstance(value, dict):
        raise ProbeError(f"Pair {api_pair} is absent from XBTS v2 ticker listing")
    return value


def build_report(api_roots: tuple[str, ...], *, timeout: float = 12.0) -> dict[str, Any]:
    root, tickers, ticker_timestamp, root_errors = discover_api_root(api_roots, timeout)
    assets = _fetch_assets(root, timeout)
    pairs = []
    for pair in PAIR_SPECS:
        ticker = _fetch_specific_ticker(root, pair["ticker"], tickers, timeout)
        pairs.append(probe_pair(root, pair, ticker, timeout))
    asset_report = {}
    for symbol in ("NCH", "NESS", "USDT"):
        asset = assets.get(symbol)
        asset_report[symbol] = asset if isinstance(asset, dict) else None
    checked_at = int(time.time())
    return {
        "schema": "ness.xbts.market-probe.v1",
        "mode": "read_only_shadow_probe",
        "checked_at": checked_at,
        "checked_at_utc": datetime.fromtimestamp(checked_at, timezone.utc).isoformat(),
        "api_root": root,
        "ticker_snapshot_timestamp": ticker_timestamp,
        "api_root_attempts_failed": root_errors,
        "assets": asset_report,
        "pairs": pairs,
        "pricing_decision": {
            "catalog_anchor": "USDT",
            "nch_settlement_market": "NCH/USDT",
            "ness_settlement_market": "NESS/USDT",
            "reference_liquidation_depth_usdt": [50, 100],
            "quote_lock_seconds": 600,
            "oracle_poll_seconds": 900,
            "no_prices_changed": True,
            "no_orders_placed": True,
            "observation_persistence": "append_only_sqlite_optional",
        },
    }


def persist_shadow_observations(db_path: str | Path, report: dict[str, Any]) -> int:
    """Append market snapshots to a private, separate SQLite WAL database.

    This database is deliberately independent from the NESS application DB.
    Existing observations cannot be updated or deleted through normal SQL.
    """
    path = Path(db_path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    old_umask = os.umask(0o077)
    try:
        conn = sqlite3.connect(str(path), timeout=10.0)
    finally:
        os.umask(old_umask)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=FULL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS xbts_market_observations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                checked_at INTEGER NOT NULL,
                checked_at_utc TEXT NOT NULL,
                api_root TEXT NOT NULL,
                market TEXT NOT NULL,
                api_ticker TEXT NOT NULL,
                base_symbol TEXT NOT NULL,
                quote_symbol TEXT NOT NULL,
                orderbook_timestamp INTEGER,
                best_bid_usdt TEXT,
                best_ask_usdt TEXT,
                spread_bps TEXT,
                bid_depth_usdt TEXT NOT NULL,
                bid_vwap_50_usdt TEXT,
                bid_vwap_100_usdt TEXT,
                newest_trade_age_seconds INTEGER,
                market_is_frozen INTEGER,
                orderbook_sha256 TEXT NOT NULL,
                trades_sha256 TEXT NOT NULL,
                snapshot_json TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_xbts_observations_market_time
                ON xbts_market_observations(market, checked_at);
            CREATE TRIGGER IF NOT EXISTS xbts_observations_no_update
            BEFORE UPDATE ON xbts_market_observations
            BEGIN SELECT RAISE(ABORT, 'XBTS observations are append-only'); END;
            CREATE TRIGGER IF NOT EXISTS xbts_observations_no_delete
            BEFORE DELETE ON xbts_market_observations
            BEGIN SELECT RAISE(ABORT, 'XBTS observations are append-only'); END;
            PRAGMA user_version=1;
            """
        )
        rows = []
        for pair in report["pairs"]:
            book = pair["orderbook"]
            ticker = pair["ticker"]
            hashes = pair["source_response_sha256"]
            v50 = book["bid_vwap_50_usdt"]
            v100 = book["bid_vwap_100_usdt"]
            frozen_raw = ticker.get("is_frozen")
            frozen = None if frozen_raw is None else int(bool(int(frozen_raw)))
            rows.append((
                int(report["checked_at"]),
                str(report["checked_at_utc"]),
                str(report["api_root"]),
                str(pair["market"]),
                str(pair["api_ticker"]),
                str(book["base"]),
                str(book["quote"]),
                int(book["timestamp"]) if book.get("timestamp") is not None else None,
                book.get("best_bid_usdt_per_asset"),
                book.get("best_ask_usdt_per_asset"),
                book.get("spread_bps"),
                str(book["total_bid_depth_usdt"]),
                v50.get("vwap_usdt_per_asset"),
                v100.get("vwap_usdt_per_asset"),
                pair["trades"].get("newest_trade_age_seconds"),
                frozen,
                str(hashes["orderbook"]),
                str(hashes["trades"]),
                json.dumps(pair, sort_keys=True, separators=(",", ":")),
            ))
        with conn:
            conn.executemany(
                """INSERT INTO xbts_market_observations (
                    checked_at, checked_at_utc, api_root, market, api_ticker,
                    base_symbol, quote_symbol, orderbook_timestamp, best_bid_usdt,
                    best_ask_usdt, spread_bps, bid_depth_usdt, bid_vwap_50_usdt,
                    bid_vwap_100_usdt, newest_trade_age_seconds, market_is_frozen,
                    orderbook_sha256, trades_sha256, snapshot_json
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                rows,
            )
        check = conn.execute("PRAGMA quick_check").fetchone()
        if not check or check[0] != "ok":
            raise ProbeError(f"XBTS shadow database integrity check failed: {check!r}")
        count = int(conn.execute("SELECT COUNT(*) FROM xbts_market_observations").fetchone()[0])
    finally:
        conn.close()
    try:
        os.chmod(path, 0o600)
        for suffix in ("-wal", "-shm"):
            sidecar = Path(str(path) + suffix)
            if sidecar.exists():
                os.chmod(sidecar, 0o600)
    except OSError as exc:
        raise ProbeError(f"Could not secure XBTS shadow database permissions: {exc}") from None
    return count


def _fmt(value: Any, places: int = 12) -> str:
    if value is None:
        return "n/a"
    try:
        return f"{Decimal(str(value)):.{places}g}"
    except (InvalidOperation, ValueError):
        return str(value)


def print_report(report: dict[str, Any]) -> None:
    print("XBTS PUBLIC MARKET PROBE — READ ONLY")
    print(f"Checked UTC: {report['checked_at_utc']}")
    print(f"API root: {report['api_root']}")
    if report["api_root_attempts_failed"]:
        print("Earlier API root attempts:")
        for item in report["api_root_attempts_failed"]:
            print(f"  - {item['root']}: {item['error']}")
    print("\nASSET STATUS (XBTS v2 /assets)")
    for symbol, asset in report.get("assets", {}).items():
        if asset is None:
            print(f"  {symbol}: NOT RETURNED")
        else:
            print(f"  {symbol}: active={asset.get('active')} can_deposit={asset.get('can_deposit')} can_withdraw={asset.get('can_withdraw')} maker_fee={asset.get('maker_fee')} taker_fee={asset.get('taker_fee')} precision={asset.get('precision')} decimals={asset.get('decimals')}")
    for pair in report["pairs"]:
        ticker = pair["ticker"]
        book = pair["orderbook"]
        trades = pair["trades"]
        print("\n" + "=" * 68)
        print(f"{pair['asset']} | Market {pair['market']} | API ticker {pair['api_ticker']}")
        print(f"API orientation: {book['base']}_{book['quote']} (price = USDT per {pair['asset']})")
        print(f"Last: {_fmt(ticker['last_usdt_per_asset'])} USDT")
        frozen = ticker.get("is_frozen")
        market_state = "UNKNOWN" if frozen is None else ("FROZEN" if str(frozen) not in {"0", "False", "false"} else "NOT FROZEN")
        print(f"Market freeze flag: {market_state} (isFrozen={frozen!r})")
        print(f"Best bid / ask: {_fmt(book['best_bid_usdt_per_asset'])} / {_fmt(book['best_ask_usdt_per_asset'])} USDT")
        print(f"Spread: {_fmt(book['spread_bps'], 8)} bps")
        print(f"24h reported base/quote volume: {ticker['base_volume_24h']} / {ticker['quote_volume_24h']}")
        print(f"Trades returned / <24h: {trades['rows_returned']} / {trades['rows_last_24h']}")
        print(f"Newest trade age: {trades['newest_trade_age_seconds']} seconds")
        for key in ("bid_vwap_50_usdt", "bid_vwap_100_usdt"):
            depth = book[key]
            state = "COVERED" if depth["complete"] else "INSUFFICIENT DEPTH"
            print(f"{key}: {state}; depth={depth['covered_usdt']} USDT; asset={depth['asset_amount']}; VWAP={depth['vwap_usdt_per_asset']}")
    print("\nREAD-ONLY: no order, transfer, payment, database write, or price activation was performed.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-root", action="append", help="Override API root; may be supplied more than once")
    parser.add_argument("--timeout", type=float, default=12.0)
    parser.add_argument("--json", dest="json_path", help="Write full JSON report to this path")
    parser.add_argument("--db", dest="db_path", help="Append observations to a separate SQLite WAL database")
    args = parser.parse_args(argv)
    roots = tuple(args.api_root) if args.api_root else DEFAULT_API_ROOTS
    try:
        report = build_report(roots, timeout=args.timeout)
        print_report(report)
        if args.db_path:
            observation_count = persist_shadow_observations(args.db_path, report)
            print(f"\nSQLite shadow observations: {args.db_path} (rows={observation_count})")
        if args.json_path:
            path = Path(args.json_path)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            print(f"\nJSON report saved: {path}")
        # A shallow orderbook is a valid diagnostic, but not a pricing-ready result.
        all_covered = all(
            item["orderbook"]["bid_vwap_50_usdt"]["complete"]
            for item in report["pairs"]
        )
        return 0 if all_covered else 3
    except ProbeError as exc:
        print(f"XBTS PROBE FAILED: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("Interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
