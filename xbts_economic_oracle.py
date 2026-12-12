"""Read-only XBTS on-chain order-book valuation for NESS SUITE.

The oracle values an existing NCH/NESS token amount in XBTSX.USDT by walking
actual BitShares bid levels (the side that buys the asset being sold). It never
uses a last trade, ticker midpoint, unprefixed USDT, or a synthetic price floor.

The optional BTS route is reported separately because a two-market conversion
is not atomic. It is not production eligible unless explicitly enabled by the
operator after market-risk qualification.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_DOWN, ROUND_UP, localcontext
from typing import Any


EXPECTED_CHAIN_ID = "4018d7844c78f6a6c41c6a552b898022310fc5dec06da467ee7905a8dad512c8"

# Never resolve "USDT" by ticker. XBTS has more than one Graphene asset with
# that symbol; NESS SUITE prices against the XBTS gateway asset only.
ASSETS: dict[str, dict[str, Any]] = {
    "NCH": {"id": "1.3.6181", "symbol": "XBTSX.NCH", "precision": 3},
    "NESS": {"id": "1.3.6041", "symbol": "XBTSX.NESS", "precision": 6},
    "BTS": {"id": "1.3.0", "symbol": "BTS", "precision": 5},
    "USDT": {"id": "1.3.5589", "symbol": "XBTSX.USDT", "precision": 6},
}

MARKETS: tuple[tuple[str, str], ...] = (
    ("NCH", "USDT"),
    ("NESS", "USDT"),
    ("NCH", "BTS"),
    ("BTS", "USDT"),
    ("NESS", "BTS"),
)

DEFAULT_NODES = (
    "wss://node.xbts.io/ws",
    "wss://public.xbts.io/ws",
    "wss://cloud.xbts.io/ws",
)


class XBTSOracleError(RuntimeError):
    """An unavailable or untrustworthy market snapshot."""

    def __init__(self, message: str, *, code: str = "xbts_oracle_unavailable") -> None:
        super().__init__(message)
        self.code = code


class InsufficientLiquidity(XBTSOracleError):
    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message, code="xbts_insufficient_bid_liquidity")
        self.details = details or {}


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int, minimum: int, maximum: int) -> int:
    try:
        value = int(os.environ.get(name, str(default)).strip())
    except (TypeError, ValueError):
        return default
    return min(maximum, max(minimum, value))


def _decimal(value: Any, field: str) -> Decimal:
    if isinstance(value, bool) or value is None:
        raise XBTSOracleError(f"Invalid {field} in XBTS order book", code="xbts_orderbook_schema_invalid")
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise XBTSOracleError(f"Invalid {field} in XBTS order book", code="xbts_orderbook_schema_invalid")
    if not parsed.is_finite():
        raise XBTSOracleError(f"Non-finite {field} in XBTS order book", code="xbts_orderbook_schema_invalid")
    return parsed


def _decimal_text(value: Decimal | None) -> str | None:
    if value is None:
        return None
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _quantum(precision: int) -> Decimal:
    return Decimal(1).scaleb(-precision)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_chain_time(value: Any) -> datetime:
    raw = str(value or "").strip()
    if not raw:
        raise XBTSOracleError("XBTS node returned no head-block timestamp", code="xbts_block_timestamp_missing")
    try:
        if raw.endswith("Z"):
            parsed = datetime.fromisoformat(raw[:-1] + "+00:00")
        else:
            parsed = datetime.fromisoformat(raw)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except ValueError as exc:
        raise XBTSOracleError("XBTS node returned a malformed head-block timestamp", code="xbts_block_timestamp_invalid") from exc


def _canonical_digest(value: Any) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _rpc_session(node_urls: tuple[str, ...], timeout: float) -> tuple[Any, Any, str, dict[str, Any], dict[str, Any], str]:
    """Connect to one XBTS node, pin chain/assets, fetch all required order books."""
    try:
        from websockets.sync.client import connect
    except Exception as exc:  # optional dependency: keep the rest of the suite importable
        raise XBTSOracleError(
            "Install the optional XBTS oracle dependency with requirements-xbts-oracle.txt",
            code="xbts_oracle_dependency_missing",
        ) from exc

    last_error: Exception | None = None
    for node_url in node_urls:
        ws = None
        try:
            ws = connect(
                node_url,
                open_timeout=timeout,
                close_timeout=2,
                ping_interval=20,
                ping_timeout=10,
                max_size=8 * 1024 * 1024,
                compression=None,
            )
            sequence = 0

            def rpc(api_id: int, method: str, params: list[Any], *, call_timeout: float | None = None) -> Any:
                nonlocal sequence
                sequence += 1
                request_id = sequence
                deadline = time.monotonic() + (call_timeout or timeout)
                ws.send(json.dumps({"id": request_id, "method": "call", "params": [api_id, method, params]}))
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError(f"XBTS RPC timeout: {method}")
                    raw = ws.recv(timeout=remaining)
                    message = json.loads(raw)
                    if not isinstance(message, dict) or message.get("id") != request_id:
                        # Notifications and unrelated RPC responses are ignored.
                        continue
                    if message.get("error"):
                        raise XBTSOracleError(
                            f"XBTS RPC {method} failed: {json.dumps(message['error'], ensure_ascii=True)[:500]}",
                            code="xbts_rpc_error",
                        )
                    return message.get("result")

            login = rpc(1, "login", ["", ""])
            if login is not True:
                raise XBTSOracleError("XBTS node rejected the public API login", code="xbts_rpc_login_failed")
            database_api_id = rpc(1, "database", [])
            if not isinstance(database_api_id, int) or database_api_id < 0:
                raise XBTSOracleError("XBTS node returned an invalid database API id", code="xbts_rpc_api_invalid")

            chain_id = str(rpc(database_api_id, "get_chain_id", []) or "").lower()
            if chain_id != EXPECTED_CHAIN_ID:
                raise XBTSOracleError("Connected node is not the pinned XBTS chain", code="xbts_chain_identity_mismatch")

            dynamic = rpc(database_api_id, "get_dynamic_global_properties", [])
            if not isinstance(dynamic, dict):
                raise XBTSOracleError("XBTS node returned malformed dynamic global properties", code="xbts_head_block_invalid")
            head_block_num = int(dynamic.get("head_block_number") or 0)
            head_block_time = _parse_chain_time(dynamic.get("time"))
            now = _utc_now()
            age_seconds = (now - head_block_time).total_seconds()
            max_age = _env_int("NESS_XBTS_MAX_BLOCK_AGE_SECONDS", 90, 15, 600)
            if head_block_num <= 0 or age_seconds > max_age or age_seconds < -15:
                raise XBTSOracleError(
                    f"XBTS head block is outside the freshness window ({age_seconds:.1f}s)",
                    code="xbts_stale_head_block",
                )

            ids = [ASSETS[name]["id"] for name in ("NCH", "NESS", "BTS", "USDT")]
            asset_rows = rpc(database_api_id, "get_objects", [ids])
            if not isinstance(asset_rows, list) or len(asset_rows) != len(ids):
                raise XBTSOracleError("XBTS asset identity response is incomplete", code="xbts_asset_identity_invalid")
            assets: dict[str, dict[str, Any]] = {}
            for name, row in zip(("NCH", "NESS", "BTS", "USDT"), asset_rows):
                expected = ASSETS[name]
                if not isinstance(row, dict) or str(row.get("id")) != expected["id"]:
                    raise XBTSOracleError(f"XBTS asset {name} does not match the pinned asset id", code="xbts_asset_identity_invalid")
                if str(row.get("symbol") or "") != expected["symbol"] or int(row.get("precision", -1)) != expected["precision"]:
                    raise XBTSOracleError(f"XBTS asset {name} symbol/precision mismatch", code="xbts_asset_identity_invalid")
                assets[name] = {"id": row["id"], "symbol": row["symbol"], "precision": int(row["precision"])}

            books: dict[str, dict[str, Any]] = {}
            for base_name, quote_name in MARKETS:
                base_id = ASSETS[base_name]["id"]
                quote_id = ASSETS[quote_name]["id"]
                book = rpc(database_api_id, "get_order_book", [base_id, quote_id, 50], call_timeout=max(timeout, 10.0))
                if not isinstance(book, dict):
                    raise XBTSOracleError(f"XBTS returned a malformed {base_name}/{quote_name} order book", code="xbts_orderbook_schema_invalid")
                if str(book.get("base")) != base_id or str(book.get("quote")) != quote_id:
                    raise XBTSOracleError(
                        f"XBTS returned the wrong asset pair for {base_name}/{quote_name}",
                        code="xbts_orderbook_pair_mismatch",
                    )
                if not isinstance(book.get("bids"), list) or not isinstance(book.get("asks"), list):
                    raise XBTSOracleError(f"XBTS returned incomplete {base_name}/{quote_name} sides", code="xbts_orderbook_schema_invalid")
                books[f"{base_name}/{quote_name}"] = book

            try:
                ws.close(code=1000, reason="read-only XBTS market snapshot complete")
            except Exception:
                pass
            return None, None, node_url, assets, {
                "head_block_number": head_block_num,
                "head_block_time": head_block_time.isoformat().replace("+00:00", "Z"),
                "age_seconds": round(age_seconds, 3),
                "books": books,
            }, chain_id
        except Exception as exc:
            last_error = exc
            if ws is not None:
                try:
                    ws.close()
                except Exception:
                    pass
            continue

    raise XBTSOracleError(
        f"All configured XBTS WebSocket nodes failed: {type(last_error).__name__ if last_error else 'unknown error'}",
        code=getattr(last_error, "code", "xbts_nodes_unavailable"),
    ) from last_error


def _walk_sell_book(
    book: dict[str, Any],
    *,
    base_id: str,
    quote_id: str,
    amount_to_sell: Decimal,
    base_precision: int,
    quote_precision: int,
) -> dict[str, Any]:
    """Sell a precise base-asset amount into bids and return quote proceeds.

    BitShares bid orders sell `base` and buy `quote`. The order object exposes
    the exact amount offered as `base` and amount received as `quote`. We sort
    by quote/base descending ourselves; this avoids assuming a UI price
    orientation or server ordering when an asset pair is reversed.
    """
    if str(book.get("base")) != base_id or str(book.get("quote")) != quote_id:
        raise XBTSOracleError("Order-book asset IDs do not match the requested route", code="xbts_orderbook_pair_mismatch")
    if amount_to_sell <= 0:
        raise XBTSOracleError("Amount to value must be positive", code="xbts_amount_invalid")

    base_quantum = _quantum(base_precision)
    quote_quantum = _quantum(quote_precision)
    target = amount_to_sell.quantize(base_quantum, rounding=ROUND_DOWN)
    if target != amount_to_sell:
        raise XBTSOracleError("Amount exceeds the asset's on-chain precision", code="xbts_amount_precision_invalid")

    parsed: list[dict[str, Any]] = []
    total_bid_base = Decimal(0)
    total_bid_quote = Decimal(0)
    for index, row in enumerate(book.get("bids") or []):
        if not isinstance(row, dict):
            raise XBTSOracleError(f"Malformed bid level #{index}", code="xbts_orderbook_schema_invalid")
        base_size = _decimal(row.get("base"), f"bids[{index}].base")
        quote_size = _decimal(row.get("quote"), f"bids[{index}].quote")
        reported_price = _decimal(row.get("price"), f"bids[{index}].price")
        if base_size <= 0 or quote_size <= 0 or reported_price <= 0:
            continue
        # BitShares order objects express this price in the inverted display
        # orientation for these asset arguments: price * quote ~= base.
        implied_base = reported_price * quote_size
        tolerance = max(base_quantum, abs(base_size) * Decimal("0.000001"))
        if abs(implied_base - base_size) > tolerance:
            raise XBTSOracleError(
                f"Bid level #{index} arithmetic does not match its base/quote amounts",
                code="xbts_orderbook_arithmetic_invalid",
            )
        parsed.append({
            "base": base_size,
            "quote": quote_size,
            "rate": quote_size / base_size,
            "owner": str(row.get("owner_id") or ""),
        })
        total_bid_base += base_size
        total_bid_quote += quote_size

    # Highest quote proceeds per unit of sold token is the most favorable bid.
    parsed.sort(key=lambda level: level["rate"], reverse=True)
    remaining = target
    sold = Decimal(0)
    proceeds = Decimal(0)
    owner_fills: dict[str, Decimal] = {}
    levels_used = 0
    with localcontext() as ctx:
        ctx.prec = 50
        for level in parsed:
            if remaining <= 0:
                break
            take_base = min(level["base"], remaining).quantize(base_quantum, rounding=ROUND_DOWN)
            if take_base <= 0:
                continue
            if take_base == level["base"]:
                take_quote = level["quote"]
            else:
                take_quote = (take_base * level["rate"]).quantize(quote_quantum, rounding=ROUND_DOWN)
            if take_quote <= 0:
                continue
            sold += take_base
            proceeds += take_quote
            remaining -= take_base
            levels_used += 1
            if level["owner"]:
                owner_fills[level["owner"]] = owner_fills.get(level["owner"], Decimal(0)) + take_base

    complete = sold == target and remaining == 0 and proceeds > 0
    max_owner_share = None
    if owner_fills and sold > 0:
        max_owner_share = max(owner_fills.values()) / sold * Decimal(100)
    return {
        "complete": complete,
        "amount_requested": _decimal_text(target),
        "amount_sold": _decimal_text(sold),
        "amount_unfilled": _decimal_text(remaining),
        "quote_received": _decimal_text(proceeds),
        "vwap_quote_per_base": _decimal_text(proceeds / sold) if sold > 0 else None,
        "best_bid_quote_per_base": _decimal_text(parsed[0]["rate"]) if parsed else None,
        "total_bid_base_depth": _decimal_text(total_bid_base),
        "total_bid_quote_depth": _decimal_text(total_bid_quote),
        "levels_available": len(parsed),
        "levels_used": levels_used,
        "makers_observed": len(owner_fills),
        "maker_identity_complete": bool(owner_fills),
        "top_maker_share_percent": _decimal_text(max_owner_share),
    }


def _quote_one_route(snapshot: dict[str, Any], asset: str, amount: Decimal, route: str) -> dict[str, Any]:
    books = snapshot["books"]
    asset_meta = ASSETS[asset]
    bts_meta = ASSETS["BTS"]
    usdt_meta = ASSETS["USDT"]
    if route == "direct":
        first = _walk_sell_book(
            books[f"{asset}/USDT"], base_id=asset_meta["id"], quote_id=usdt_meta["id"],
            amount_to_sell=amount, base_precision=asset_meta["precision"], quote_precision=usdt_meta["precision"],
        )
        return {
            "route": "direct",
            "complete": first["complete"],
            "asset_amount": _decimal_text(amount),
            "usdt_value": first["quote_received"] if first["complete"] else None,
            "effective_usdt_per_asset": first["vwap_quote_per_base"] if first["complete"] else None,
            "market": f"{asset}/XBTSX.USDT",
            "legs": [first],
            "non_atomic_route": False,
        }

    first = _walk_sell_book(
        books[f"{asset}/BTS"], base_id=asset_meta["id"], quote_id=bts_meta["id"],
        amount_to_sell=amount, base_precision=asset_meta["precision"], quote_precision=bts_meta["precision"],
    )
    if not first["complete"]:
        return {
            "route": "via_bts", "complete": False, "asset_amount": _decimal_text(amount),
            "usdt_value": None, "effective_usdt_per_asset": None,
            "market": f"{asset}/BTS -> BTS/XBTSX.USDT", "legs": [first], "non_atomic_route": True,
        }
    bts_to_sell = _decimal(first["quote_received"], "BTS proceeds")
    second = _walk_sell_book(
        books["BTS/USDT"], base_id=bts_meta["id"], quote_id=usdt_meta["id"],
        amount_to_sell=bts_to_sell, base_precision=bts_meta["precision"], quote_precision=usdt_meta["precision"],
    )
    return {
        "route": "via_bts",
        "complete": bool(second["complete"]),
        "asset_amount": _decimal_text(amount),
        "usdt_value": second["quote_received"] if second["complete"] else None,
        "effective_usdt_per_asset": (
            _decimal_text(Decimal(second["quote_received"]) / amount) if second["complete"] else None
        ),
        "market": f"{asset}/BTS -> BTS/XBTSX.USDT",
        "legs": [first, second],
        "non_atomic_route": True,
    }


def _walk_bid_book_for_quote_target(
    book: dict[str, Any],
    *,
    base_id: str,
    quote_id: str,
    target_quote: Decimal,
    base_precision: int,
    quote_precision: int,
) -> dict[str, Any]:
    """Find the smallest base-token amount whose bid fills reach target quote.

    This is the inverse of _walk_sell_book: a catalogue price is denominated in
    USDT, and the payer's NCH/NESS amount is rounded UP to the token's on-chain
    precision so that the simulated sale to real buyers covers that target.
    """
    if str(book.get("base")) != base_id or str(book.get("quote")) != quote_id:
        raise XBTSOracleError("Order-book asset IDs do not match the requested route", code="xbts_orderbook_pair_mismatch")
    if target_quote <= 0:
        raise XBTSOracleError("USDT catalogue price must be positive", code="xbts_amount_invalid")

    base_quantum = _quantum(base_precision)
    quote_quantum = _quantum(quote_precision)
    target = target_quote.quantize(quote_quantum, rounding=ROUND_UP)
    parsed: list[dict[str, Any]] = []
    total_bid_base = Decimal(0)
    total_bid_quote = Decimal(0)
    for index, row in enumerate(book.get("bids") or []):
        if not isinstance(row, dict):
            raise XBTSOracleError(f"Malformed bid level #{index}", code="xbts_orderbook_schema_invalid")
        base_size = _decimal(row.get("base"), f"bids[{index}].base")
        quote_size = _decimal(row.get("quote"), f"bids[{index}].quote")
        reported_price = _decimal(row.get("price"), f"bids[{index}].price")
        if base_size <= 0 or quote_size <= 0 or reported_price <= 0:
            continue
        implied_base = reported_price * quote_size
        tolerance = max(base_quantum, abs(base_size) * Decimal("0.000001"))
        if abs(implied_base - base_size) > tolerance:
            raise XBTSOracleError(
                f"Bid level #{index} arithmetic does not match its base/quote amounts",
                code="xbts_orderbook_arithmetic_invalid",
            )
        parsed.append({
            "base": base_size,
            "quote": quote_size,
            "rate": quote_size / base_size,
            "owner": str(row.get("owner_id") or ""),
        })
        total_bid_base += base_size
        total_bid_quote += quote_size

    parsed.sort(key=lambda level: level["rate"], reverse=True)
    remaining = target
    token_due = Decimal(0)
    proceeds = Decimal(0)
    owner_fills: dict[str, Decimal] = {}
    levels_used = 0
    with localcontext() as ctx:
        ctx.prec = 60
        for level in parsed:
            if remaining <= 0:
                break
            if level["quote"] <= remaining:
                take_base = level["base"]
                take_quote = level["quote"]
            else:
                required = (remaining / level["rate"]).quantize(base_quantum, rounding=ROUND_UP)
                if required >= level["base"]:
                    take_base = level["base"]
                    take_quote = level["quote"]
                else:
                    take_base = required
                    take_quote = (take_base * level["rate"]).quantize(quote_quantum, rounding=ROUND_DOWN)
                    # Conservative atomic-unit correction: do not undercharge due
                    # to quote precision truncation at the last partially-used bid.
                    while take_quote < remaining and take_base + base_quantum <= level["base"]:
                        take_base += base_quantum
                        take_quote = (take_base * level["rate"]).quantize(quote_quantum, rounding=ROUND_DOWN)
                    if take_quote < remaining:
                        take_base = level["base"]
                        take_quote = level["quote"]
            if take_base <= 0 or take_quote <= 0:
                continue
            token_due += take_base
            proceeds += take_quote
            remaining = max(Decimal(0), target - proceeds)
            levels_used += 1
            if level["owner"]:
                owner_fills[level["owner"]] = owner_fills.get(level["owner"], Decimal(0)) + take_base

    complete = remaining <= 0 and token_due > 0 and proceeds >= target
    max_owner_share = max(owner_fills.values()) / token_due * Decimal(100) if owner_fills and token_due > 0 else None
    return {
        "complete": complete,
        "target_quote": _decimal_text(target),
        "quote_received": _decimal_text(proceeds) if complete else None,
        "token_amount_due": _decimal_text(token_due) if complete else None,
        "quote_unfilled": _decimal_text(remaining),
        "vwap_quote_per_base": _decimal_text(proceeds / token_due) if complete else None,
        "best_bid_quote_per_base": _decimal_text(parsed[0]["rate"]) if parsed else None,
        "total_bid_base_depth": _decimal_text(total_bid_base),
        "total_bid_quote_depth": _decimal_text(total_bid_quote),
        # A market-reference VWAP exists even when visible depth cannot cover
        # the full catalogue target. This is valuation only, never an executable
        # order or a guarantee of buying the whole quantity on XBTS.
        "book_vwap_quote_per_base": _decimal_text(total_bid_quote / total_bid_base) if total_bid_base > 0 else None,
        "marginal_bid_quote_per_base": _decimal_text(parsed[-1]["rate"]) if parsed else None,
        "levels_available": len(parsed),
        "levels_used": levels_used,
        "makers_observed": len(owner_fills),
        "maker_identity_complete": bool(owner_fills),
        "top_maker_share_percent": _decimal_text(max_owner_share),
    }


def quote_token_amount_for_usdt(
    snapshot: dict[str, Any], asset: str, catalog_price_usdt: str | int | Decimal, *,
    buffer_bps: int = 250, premium_bps: int = 0,
) -> dict[str, Any]:
    """Calculate the NCH/NESS payment amount from the observed XBTS bid price.

    Catalogue pricing is a valuation operation, not an XBTS market order. If
    the visible bid book has a valid reference price but insufficient aggregate
    depth to cover the catalogue target, use the VWAP of all observed bid depth
    to calculate an indicative payer amount and mark market capacity separately.
    Customers may already hold NCH and pay directly on PrivateNess; lack of
    counterparties on XBTS must not make the service price disappear.
    """
    symbol = str(asset or "").strip().upper()
    if symbol not in {"NCH", "NESS"}:
        raise XBTSOracleError("Only NCH and NESS can be used for the settlement quote", code="xbts_asset_unsupported")
    price = _decimal(catalog_price_usdt, "USDT catalogue price")
    if price <= 0 or price > Decimal("1000000"):
        raise XBTSOracleError("USDT catalogue price is outside supported bounds", code="xbts_catalog_price_invalid")
    if isinstance(buffer_bps, bool) or not isinstance(buffer_bps, int) or not 0 <= buffer_bps <= 5000:
        raise XBTSOracleError("Execution buffer must be between 0 and 5000 basis points", code="xbts_buffer_invalid")
    if isinstance(premium_bps, bool) or not isinstance(premium_bps, int) or not 0 <= premium_bps <= 5000:
        raise XBTSOracleError("Asset premium must be between 0 and 5000 basis points", code="xbts_premium_invalid")

    asset_meta = ASSETS[symbol]
    usdt_meta = ASSETS["USDT"]
    # Fiber's current NCH payment rail settles whole coin-hours. XBTSX.NCH has
    # three decimal places, so payment amounts are conservatively rounded up.
    settlement_precision = 0 if symbol == "NCH" else asset_meta["precision"]
    settlement_quantum = _quantum(settlement_precision)
    buffer_multiplier = Decimal(1) + Decimal(buffer_bps) / Decimal(10000)
    premium_multiplier = Decimal(1) + Decimal(premium_bps) / Decimal(10000)
    target = price * premium_multiplier * buffer_multiplier
    target = target.quantize(_quantum(usdt_meta["precision"]), rounding=ROUND_UP)
    book = snapshot.get("books", {}).get(f"{symbol}/USDT")
    if not isinstance(book, dict):
        raise XBTSOracleError(f"XBTS {symbol}/XBTSX.USDT order book is missing", code="xbts_orderbook_missing")

    walk = _walk_bid_book_for_quote_target(
        book,
        base_id=asset_meta["id"],
        quote_id=usdt_meta["id"],
        target_quote=target,
        base_precision=asset_meta["precision"],
        quote_precision=usdt_meta["precision"],
    )
    market_capacity_sufficient = bool(walk.get("complete"))
    if market_capacity_sufficient:
        reference_rate = _decimal(walk.get("vwap_quote_per_base"), "target bid VWAP")
        pricing_reference = "target_bid_vwap"
    else:
        # Use the weighted-average rate of all observed bids. The incomplete
        # amount is not treated as executable depth; this only produces the
        # NCH quantity owed for a service bought with already-held NCH.
        raw_reference_rate = walk.get("book_vwap_quote_per_base")
        if not raw_reference_rate:
            raise InsufficientLiquidity(
                f"XBTS has no valid {symbol}/XBTSX.USDT bid price reference",
                details={"direct": walk, "catalog_price_usdt": _decimal_text(price),
                         "target_usdt_with_buffer": _decimal_text(target),
                         "market_capacity_sufficient": False},
            )
        reference_rate = _decimal(raw_reference_rate, "visible-book VWAP")
        pricing_reference = "visible_book_vwap_insufficient_depth"
    if reference_rate <= 0:
        raise XBTSOracleError("XBTS returned a non-positive bid reference", code="xbts_quote_rate_invalid")

    due = (target / reference_rate).quantize(settlement_quantum, rounding=ROUND_UP)
    if due <= 0:
        raise XBTSOracleError("The market reference produced an invalid payment amount", code="xbts_quote_amount_invalid")
    final_walk = _walk_sell_book(
        book, base_id=asset_meta["id"], quote_id=usdt_meta["id"],
        amount_to_sell=due, base_precision=asset_meta["precision"],
        quote_precision=usdt_meta["precision"],
    )
    market_capacity_sufficient = bool(final_walk.get("complete"))

    # When the final integer Fiber amount is covered, use its exact simulated
    # proceeds. Otherwise report a conservative estimate from the observed
    # book-wide rate, and explicitly retain the independent capacity flag.
    if market_capacity_sufficient:
        market_value = _decimal(final_walk["quote_received"], "USDT simulated proceeds")
        quality_walk = final_walk
    else:
        market_value = (due * reference_rate).quantize(_quantum(usdt_meta["precision"]), rounding=ROUND_UP)
        quality_walk = walk

    min_makers = _env_int("NESS_XBTS_MIN_MAKERS", 2, 1, 20)
    max_share = _decimal(os.environ.get("NESS_XBTS_MAX_TOP_MAKER_SHARE_PERCENT", "70"), "maker concentration threshold")
    if max_share < 0 or max_share > 100:
        raise XBTSOracleError("Maker concentration threshold must be between 0 and 100 percent", code="xbts_market_quality_config_invalid")
    makers = int(quality_walk.get("makers_observed") or 0)
    share = Decimal(str(quality_walk["top_maker_share_percent"])) if quality_walk.get("top_maker_share_percent") is not None else None
    reasons: list[str] = []
    if not quality_walk.get("maker_identity_complete") or makers < min_makers:
        reasons.append("maker_diversity_below_minimum")
    if share is None or share > max_share:
        reasons.append("top_maker_concentration_above_limit")
    market_quality = not reasons

    bootstrap_enabled = _env_bool("NESS_XBTS_LAUNCH_BOOTSTRAP_ENABLED", False)
    bootstrap_cap = _decimal(
        os.environ.get("NESS_XBTS_LAUNCH_MAX_CATALOG_USDT", "20"),
        "launch bootstrap catalogue cap",
    )
    bootstrap_share_cap = _decimal(
        os.environ.get("NESS_XBTS_LAUNCH_MAX_MAKER_SHARE_PERCENT", "100"),
        "launch bootstrap maker concentration cap",
    )
    if bootstrap_cap <= 0 or bootstrap_share_cap < 0 or bootstrap_share_cap > 100:
        raise XBTSOracleError("Launch bootstrap limits are invalid", code="xbts_market_bootstrap_config_invalid")
    bootstrap_reasons: list[str] = []
    if not quality_walk.get("maker_identity_complete") or makers < 1:
        bootstrap_reasons.append("identified_buyer_required")
    if share is None or share > bootstrap_share_cap:
        bootstrap_reasons.append("launch_maker_concentration_limit_exceeded")
    if price > bootstrap_cap:
        bootstrap_reasons.append("catalogue_price_exceeds_launch_cap")
    bootstrap_eligible = bootstrap_enabled and not bootstrap_reasons
    production_eligible = market_quality or bootstrap_eligible
    pricing_policy = (
        "strict_multi_maker" if market_quality else
        "launch_bootstrap_single_maker" if bootstrap_eligible else
        "unqualified"
    )
    market_risk = "standard" if market_quality else ("concentrated" if bootstrap_eligible else "unqualified")

    checked_at = str(snapshot["checked_at_utc"])
    quote_ttl = _env_int("NESS_XBTS_QUOTE_TTL_SECONDS", 600, 60, 3600)
    expiry = int(_parse_chain_time(checked_at).timestamp()) + quote_ttl
    with localcontext() as ctx:
        ctx.prec = 60
        effective_rate = market_value / due

    return {
        "success": True,
        "pricing_available": True,
        "asset": symbol,
        "token_amount_due": _decimal_text(due),
        "amount_due_atomic_units": int(due / settlement_quantum),
        "settlement_precision": settlement_precision,
        "market_token_precision": asset_meta["precision"],
        "catalog_price_usdt": _decimal_text(price),
        "execution_buffer_bps": buffer_bps,
        "asset_premium_bps": premium_bps,
        "target_usdt_with_buffer": _decimal_text(target),
        "market_value_usdt": _decimal_text(market_value),
        "effective_usdt_per_asset": _decimal_text(effective_rate),
        "usdt_asset": "XBTSX.USDT",
        "usdt_asset_id": usdt_meta["id"],
        "route": "direct",
        "route_is_atomic": True,
        "market_capacity_sufficient": market_capacity_sufficient,
        "pricing_reference": pricing_reference,
        "production_eligible": production_eligible,
        "market_quality_qualified": market_quality,
        "market_quality_reasons": reasons,
        "launch_bootstrap_enabled": bootstrap_enabled,
        "launch_bootstrap_eligible": bootstrap_eligible,
        "launch_bootstrap_reasons": bootstrap_reasons,
        "launch_bootstrap_max_catalog_usdt": _decimal_text(bootstrap_cap),
        "launch_bootstrap_max_maker_share_percent": _decimal_text(bootstrap_share_cap),
        "pricing_policy": pricing_policy,
        "market_risk": market_risk,
        "minimum_distinct_makers": min_makers,
        "maximum_top_maker_share_percent": _decimal_text(max_share),
        "maker_count": makers,
        "top_maker_share_percent": _decimal_text(share),
        "available_bid_depth_base": walk.get("total_bid_base_depth"),
        "available_bid_depth_usdt": walk.get("total_bid_quote_depth"),
        "source": "XBTS_BITSHARES_ONCHAIN_ORDERBOOK",
        "sell_side": "bids",
        "chain_id": snapshot["chain_id"],
        "node": snapshot["node"],
        "head_block_number": snapshot["head_block_number"],
        "head_block_time": snapshot["head_block_time"],
        "checked_at_utc": checked_at,
        "quote_expires_at": datetime.fromtimestamp(expiry, timezone.utc).isoformat().replace("+00:00", "Z"),
        "book_sha256": snapshot["book_sha256"],
        "bid_walk": final_walk,
        "disclaimer": "NCH amount is a service-price valuation from XBTS bid references. Market depth is reported separately; no XBTS order was placed.",
    }


def value_asset_in_usdt(
    snapshot: dict[str, Any], asset: str, amount: str | int | Decimal, *,
    allow_bts_route: bool | None = None,
) -> dict[str, Any]:
    """Return a market-derived gross USDT value for a token amount.

    Only completed bids-side walks produce a numeric USDT value. A via-BTS
    route is visible for diagnostics but cannot support production sales unless
    NESS_XBTS_ALLOW_BTS_ROUTE=1 is explicitly set after its risk review.
    """
    symbol = str(asset or "").strip().upper()
    if symbol not in {"NCH", "NESS"}:
        raise XBTSOracleError("Only NCH and NESS are supported by this valuation endpoint", code="xbts_asset_unsupported")
    value = _decimal(amount, "asset amount")
    if value <= 0:
        raise XBTSOracleError("Amount to value must be positive", code="xbts_amount_invalid")
    precision = ASSETS[symbol]["precision"]
    if value != value.quantize(_quantum(precision), rounding=ROUND_DOWN):
        raise XBTSOracleError("Amount exceeds the asset's on-chain precision", code="xbts_amount_precision_invalid")

    direct = _quote_one_route(snapshot, symbol, value, "direct")
    via_bts = _quote_one_route(snapshot, symbol, value, "via_bts")
    complete_routes = [route for route in (direct, via_bts) if route["complete"]]
    if not complete_routes:
        raise InsufficientLiquidity(
            f"XBTS bids do not cover the requested {symbol} amount through a complete USDT route",
            details={"direct": direct, "via_bts": via_bts},
        )
    # Prefer a complete direct route. A better-looking synthetic BTS price is
    # not allowed to displace a directly executable market: the two legs are
    # separate transactions and cannot be treated as an atomic conversion.
    chosen = direct if direct["complete"] else via_bts
    allow_synthetic = _env_bool("NESS_XBTS_ALLOW_BTS_ROUTE", False) if allow_bts_route is None else bool(allow_bts_route)
    is_direct = chosen["route"] == "direct"
    min_makers = _env_int("NESS_XBTS_MIN_MAKERS", 2, 1, 20)
    max_maker_share = _decimal(os.environ.get("NESS_XBTS_MAX_TOP_MAKER_SHARE_PERCENT", "70"), "maker concentration threshold")
    if max_maker_share < 0 or max_maker_share > 100:
        raise XBTSOracleError("Maker concentration threshold must be between 0 and 100 percent", code="xbts_market_quality_config_invalid")
    concentration_reasons: list[str] = []
    for leg_index, leg in enumerate(chosen.get("legs") or []):
        makers = int(leg.get("makers_observed") or 0)
        share_raw = leg.get("top_maker_share_percent")
        share = Decimal(str(share_raw)) if share_raw is not None else None
        if not leg.get("maker_identity_complete") or makers < min_makers:
            concentration_reasons.append(f"leg_{leg_index + 1}_maker_diversity_below_minimum")
        if share is None or share > max_maker_share:
            concentration_reasons.append(f"leg_{leg_index + 1}_top_maker_concentration_above_limit")
    concentration_qualified = not concentration_reasons
    production_eligible = (is_direct or allow_synthetic) and concentration_qualified

    block_time = str(snapshot["head_block_time"])
    checked_at = str(snapshot["checked_at_utc"])
    quote_ttl = _env_int("NESS_XBTS_QUOTE_TTL_SECONDS", 600, 60, 3600)
    checked_dt = _parse_chain_time(checked_at)
    expiry = int(checked_dt.timestamp()) + quote_ttl
    with localcontext() as ctx:
        ctx.prec = 50
        rate = Decimal(str(chosen["usdt_value"])) / value

    return {
        "success": True,
        "asset": symbol,
        "asset_amount": _decimal_text(value),
        "usdt_asset": "XBTSX.USDT",
        "usdt_asset_id": ASSETS["USDT"]["id"],
        "market_value_usdt": chosen["usdt_value"],
        "effective_usdt_per_asset": _decimal_text(rate),
        "route": chosen["route"],
        "production_eligible": production_eligible,
        "market_quality_qualified": concentration_qualified,
        "market_quality_reasons": concentration_reasons,
        "minimum_distinct_makers": min_makers,
        "maximum_top_maker_share_percent": _decimal_text(max_maker_share),
        "route_is_atomic": is_direct,
        "direct_route": direct,
        "via_bts_route": via_bts,
        "maker_count": max((leg.get("makers_observed", 0) for leg in chosen["legs"]), default=0),
        "top_maker_share_percent": max(
            (Decimal(str(leg["top_maker_share_percent"])) for leg in chosen["legs"] if leg.get("top_maker_share_percent") is not None),
            default=Decimal(0),
        ).to_eng_string() if any(leg.get("top_maker_share_percent") is not None for leg in chosen["legs"]) else None,
        "source": "XBTS_BITSHARES_ONCHAIN_ORDERBOOK",
        "sell_side": "bids",
        "chain_id": snapshot["chain_id"],
        "node": snapshot["node"],
        "head_block_number": snapshot["head_block_number"],
        "head_block_time": block_time,
        "checked_at_utc": checked_at,
        "quote_expires_at": datetime.fromtimestamp(expiry, timezone.utc).isoformat().replace("+00:00", "Z"),
        "book_sha256": snapshot["book_sha256"],
        "disclaimer": "Gross order-book valuation; no order was placed. Network, bridge, withdrawal and issuer fees are not deducted.",
    }


class XBTSEconomicOracle:
    """Thread-safe short-cache wrapper around the read-only on-chain client."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._snapshot: dict[str, Any] | None = None
        self._fetched_monotonic = 0.0

    @staticmethod
    def enabled() -> bool:
        return _env_bool("NESS_XBTS_ORACLE_ENABLED", False)

    @staticmethod
    def pricing_qualified() -> bool:
        return _env_bool("NESS_XBTS_PRICING_ACTIVATION_CONFIRMED", False)

    def fetch_snapshot(self, *, force: bool = False) -> dict[str, Any]:
        if not self.enabled():
            raise XBTSOracleError("XBTS economic oracle is disabled by the operator", code="xbts_oracle_disabled")
        cache_seconds = _env_int("NESS_XBTS_MARKET_CACHE_SECONDS", 15, 0, 120)
        with self._lock:
            now_mono = time.monotonic()
            if not force and self._snapshot is not None and now_mono - self._fetched_monotonic <= cache_seconds:
                cached_head_time = _parse_chain_time(self._snapshot.get("head_block_time"))
                cached_age = (_utc_now() - cached_head_time).total_seconds()
                max_age = _env_int("NESS_XBTS_MAX_BLOCK_AGE_SECONDS", 90, 15, 600)
                if -15 <= cached_age <= max_age:
                    return self._snapshot
                # Never let a recently-fetched but already stale head block
                # survive merely because the short process cache has not expired.
            raw_nodes = os.environ.get("NESS_XBTS_NODE_URLS", "").strip()
            nodes = tuple(item.strip() for item in raw_nodes.split(",") if item.strip()) if raw_nodes else DEFAULT_NODES
            if not nodes or any(not item.startswith("wss://") for item in nodes):
                raise XBTSOracleError("XBTS node URLs must be comma-separated wss:// URLs", code="xbts_node_configuration_invalid")
            timeout = _env_int("NESS_XBTS_RPC_TIMEOUT_SECONDS", 8, 3, 30)
            _, _, node, assets, dynamic, chain_id = _rpc_session(nodes, timeout)
            books = dynamic.pop("books")
            checked_at = _utc_now().isoformat().replace("+00:00", "Z")
            digest_material = {pair: book for pair, book in sorted(books.items())}
            snapshot = {
                "schema": "ness.xbts.economic.snapshot.v1",
                "checked_at_utc": checked_at,
                "chain_id": chain_id,
                "node": node,
                "assets": assets,
                "head_block_number": dynamic["head_block_number"],
                "head_block_time": dynamic["head_block_time"],
                "head_block_age_seconds": dynamic["age_seconds"],
                "books": books,
                "book_sha256": _canonical_digest(digest_material),
            }
            self._snapshot = snapshot
            self._fetched_monotonic = time.monotonic()
            return snapshot

    def value_in_usdt(self, asset: str, amount: str | int | Decimal, *, force: bool = False) -> dict[str, Any]:
        snapshot = self.fetch_snapshot(force=force)
        return value_asset_in_usdt(snapshot, asset, amount)

    def quote_amount_for_usdt(self, asset: str, catalog_price_usdt: str | int | Decimal, *,
                              buffer_bps: int = 250, premium_bps: int = 0,
                              force: bool = False) -> dict[str, Any]:
        snapshot = self.fetch_snapshot(force=force)
        return quote_token_amount_for_usdt(snapshot, asset, catalog_price_usdt,
                                           buffer_bps=buffer_bps, premium_bps=premium_bps)


_ORACLE = XBTSEconomicOracle()


def get_oracle_status() -> dict[str, Any]:
    return {
        "enabled": _ORACLE.enabled(),
        "pricing_activation_confirmed": _ORACLE.pricing_qualified(),
        "chain_id_expected": EXPECTED_CHAIN_ID,
        "asset_ids": {key: value["id"] for key, value in ASSETS.items()},
        "usdt_symbol": ASSETS["USDT"]["symbol"],
        "quote_ttl_seconds": _env_int("NESS_XBTS_QUOTE_TTL_SECONDS", 600, 60, 3600),
        "market_cache_seconds": _env_int("NESS_XBTS_MARKET_CACHE_SECONDS", 15, 0, 120),
        "bts_route_allowed": _env_bool("NESS_XBTS_ALLOW_BTS_ROUTE", False),
        "minimum_distinct_makers": _env_int("NESS_XBTS_MIN_MAKERS", 2, 1, 20),
        "maximum_top_maker_share_percent": os.environ.get("NESS_XBTS_MAX_TOP_MAKER_SHARE_PERCENT", "70"),
        "launch_bootstrap_enabled": _env_bool("NESS_XBTS_LAUNCH_BOOTSTRAP_ENABLED", False),
        "launch_bootstrap_max_catalog_usdt": os.environ.get("NESS_XBTS_LAUNCH_MAX_CATALOG_USDT", "20"),
        "launch_bootstrap_max_maker_share_percent": os.environ.get("NESS_XBTS_LAUNCH_MAX_MAKER_SHARE_PERCENT", "100"),
    }


def get_market_value(asset: str, amount: str | int | Decimal, *, force: bool = False) -> dict[str, Any]:
    return _ORACLE.value_in_usdt(asset, amount, force=force)


def get_settlement_quote(asset: str, catalog_price_usdt: str | int | Decimal, *,
                         buffer_bps: int = 250, premium_bps: int = 0,
                         force: bool = False) -> dict[str, Any]:
    return _ORACLE.quote_amount_for_usdt(asset, catalog_price_usdt,
                                         buffer_bps=buffer_bps, premium_bps=premium_bps, force=force)


def get_market_snapshot(*, force: bool = False) -> dict[str, Any]:
    return _ORACLE.fetch_snapshot(force=force)
