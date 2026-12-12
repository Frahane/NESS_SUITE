"""
ness_oracle_math.py

Exact price maths for BitShares limit orders on the NCH / XBTSX.USDT market.

Pair (confirmed on ex.xbts.io/market/XBTSX.NCH_XBTSX.USDT):
    NCH         = 1.3.6181
    XBTSX.USDT  = 1.3.5589

Why this module exists:
    On-chain order amounts are RAW integers. NCH and USDT do not have the same
    precision (the XBTS screens show NCH with 3 decimals and USDT with 6), so
    raw_quote / raw_base is NOT the price: it is off by 10 ** (usdt_p - nch_p).
    Always read the precision from the asset objects (get_objects) and pass it in.

Price convention everywhere in this file: USDT per 1 NCH.

Usage:
    asks, bids = split_book(orders, nch_precision, usdt_precision)
    q = usdt_to_nch_by_bids(Decimal("20.99"), bids, 250, nch_precision)
    q = usdt_to_nch_at_price(Decimal("20.99"), Decimal("0.0000001"), 250, nch_precision)
    q = quote_nch_for_usdt(Decimal("20.99"), 250, nch_precision, "asks", asks=asks,
                           min_price=Decimal("0.0000001"), max_price=Decimal("0.000005"))
    log_line = book_diagnostics(asks, bids, nch_precision, usdt_precision)

Run `python ness_oracle_math.py` to execute the self-test.
"""

from dataclasses import dataclass
from decimal import Decimal, ROUND_CEILING, getcontext
from typing import Any, Dict, Iterable, List, Optional, Tuple

getcontext().prec = 60

NCH_ID = "1.3.6181"
USDT_ID = "1.3.5589"  # XBTSX.USDT


class OracleMathError(Exception):
    """Invalid or inconsistent order data."""


class InsufficientLiquidity(OracleMathError):
    """The order book cannot absorb the requested amount."""


class RateOutOfBounds(OracleMathError):
    """The computed USDT-per-NCH price is outside the configured safety bounds."""


@dataclass(frozen=True)
class Level:
    price: Decimal  # USDT per 1 NCH
    nch: Decimal    # NCH available at this price
    usdt: Decimal   # USDT value of that NCH at this price


@dataclass(frozen=True)
class Quote:
    nch_amount: Decimal       # amount of NCH to charge, rounded UP to NCH precision
    usdt_reference: Decimal   # USDT target including the safety buffer
    effective_price: Decimal  # USDT per NCH actually used (VWAP or reference)
    levels_used: int


def _dec(value: Any) -> Decimal:
    return Decimal(str(value))


def _scale(precision: int) -> Decimal:
    return Decimal(10) ** int(precision)


def parse_limit_order(
    order: Dict[str, Any],
    nch_precision: int,
    usdt_precision: int,
    nch_id: str = NCH_ID,
    usdt_id: str = USDT_ID,
) -> Optional[Tuple[str, Level]]:
    """
    Convert one raw `get_limit_orders` item to ("ask" | "bid", Level).
    Returns None when the order is not on the NCH / USDT market.

    ask = order selling NCH for USDT
    bid = order selling USDT for NCH
    """
    base = order["sell_price"]["base"]
    quote = order["sell_price"]["quote"]
    base_id, quote_id = base["asset_id"], quote["asset_id"]

    if {base_id, quote_id} != {nch_id, usdt_id}:
        return None

    precision = {nch_id: int(nch_precision), usdt_id: int(usdt_precision)}
    base_amount = _dec(base["amount"]) / _scale(precision[base_id])
    quote_amount = _dec(quote["amount"]) / _scale(precision[quote_id])
    if base_amount <= 0 or quote_amount <= 0:
        raise OracleMathError("order with a non-positive amount")

    for_sale = _dec(order["for_sale"]) / _scale(precision[base_id])

    if base_id == nch_id:
        price = quote_amount / base_amount
        return "ask", Level(price=price, nch=for_sale, usdt=for_sale * price)

    price = base_amount / quote_amount
    return "bid", Level(price=price, nch=for_sale / price, usdt=for_sale)


def split_book(
    orders: Iterable[Dict[str, Any]],
    nch_precision: int,
    usdt_precision: int,
    nch_id: str = NCH_ID,
    usdt_id: str = USDT_ID,
) -> Tuple[List[Level], List[Level]]:
    """Return (asks, bids). Asks: cheapest first. Bids: highest price first."""
    asks: List[Level] = []
    bids: List[Level] = []
    for order in orders:
        parsed = parse_limit_order(order, nch_precision, usdt_precision, nch_id, usdt_id)
        if parsed is None:
            continue
        side, level = parsed
        (asks if side == "ask" else bids).append(level)
    asks.sort(key=lambda lvl: lvl.price)
    bids.sort(key=lambda lvl: lvl.price, reverse=True)
    return asks, bids


def _with_buffer(usdt_target: Decimal, buffer_bps: int) -> Decimal:
    if usdt_target <= 0:
        raise OracleMathError("usdt_target must be positive")
    if buffer_bps < 0:
        raise OracleMathError("buffer_bps must be >= 0")
    return usdt_target * (Decimal(10000 + int(buffer_bps)) / Decimal(10000))


def _round_up(amount: Decimal, precision: int) -> Decimal:
    return amount.quantize(Decimal(1).scaleb(-int(precision)), rounding=ROUND_CEILING)


def usdt_to_nch_by_bids(
    usdt_target: Decimal,
    bids: List[Level],
    buffer_bps: int,
    nch_precision: int,
) -> Quote:
    """
    NCH amount whose liquidation on the bid side yields at least
    usdt_target * (1 + buffer_bps / 10000) USDT.
    Raises InsufficientLiquidity when the bids cannot absorb that much.
    """
    reference = _with_buffer(_dec(usdt_target), buffer_bps)
    remaining = reference
    nch_total = Decimal(0)
    used = 0

    for level in bids:
        if remaining <= 0:
            break
        used += 1
        if remaining <= level.usdt:
            nch_total += remaining / level.price
            remaining = Decimal(0)
        else:
            nch_total += level.nch
            remaining -= level.usdt

    if remaining > 0:
        depth = sum((lvl.usdt for lvl in bids), Decimal(0))
        raise InsufficientLiquidity(
            "bids absorb only %s USDT, %s USDT needed" % (depth, reference)
        )

    nch_amount = _round_up(nch_total, nch_precision)
    return Quote(
        nch_amount=nch_amount,
        usdt_reference=reference,
        effective_price=reference / nch_total,
        levels_used=used,
    )


def usdt_to_nch_at_price(
    usdt_target: Decimal,
    price_usdt_per_nch: Decimal,
    buffer_bps: int,
    nch_precision: int,
) -> Quote:
    """NCH amount for a fixed reference price (USDT per 1 NCH), buffer included."""
    price = _dec(price_usdt_per_nch)
    if price <= 0:
        raise OracleMathError("price must be positive")
    reference = _with_buffer(_dec(usdt_target), buffer_bps)
    return Quote(
        nch_amount=_round_up(reference / price, nch_precision),
        usdt_reference=reference,
        effective_price=price,
        levels_used=0,
    )


def usdt_to_nch_by_asks(
    usdt_target: Decimal,
    asks: List[Level],
    buffer_bps: int,
    nch_precision: int,
) -> Quote:
    """
    NCH amount that a newcomer would obtain on XBTS by spending
    usdt_target * (1 + buffer_bps / 10000) USDT on the ask side
    (replacement cost of the NCH). Raises InsufficientLiquidity if the
    asks cannot absorb that much.
    """
    reference = _with_buffer(_dec(usdt_target), buffer_bps)
    remaining = reference
    nch_total = Decimal(0)
    used = 0

    for level in asks:
        if remaining <= 0:
            break
        used += 1
        if remaining <= level.usdt:
            nch_total += remaining / level.price
            remaining = Decimal(0)
        else:
            nch_total += level.nch
            remaining -= level.usdt

    if remaining > 0:
        depth = sum((lvl.usdt for lvl in asks), Decimal(0))
        raise InsufficientLiquidity(
            "asks absorb only %s USDT, %s USDT needed" % (depth, reference)
        )

    return Quote(
        nch_amount=_round_up(nch_total, nch_precision),
        usdt_reference=reference,
        effective_price=reference / nch_total,
        levels_used=used,
    )


def check_price_bounds(
    quote: Quote,
    min_price: Optional[Decimal],
    max_price: Optional[Decimal],
) -> Quote:
    """
    Tripwire against a manipulated or broken book: refuse the quote when its
    effective price (USDT per NCH) is outside [min_price, max_price].
    Bounds come from your .env and are reviewed by hand.
    """
    if min_price is not None and quote.effective_price < _dec(min_price):
        raise RateOutOfBounds(
            "price %s below minimum %s" % (quote.effective_price, min_price)
        )
    if max_price is not None and quote.effective_price > _dec(max_price):
        raise RateOutOfBounds(
            "price %s above maximum %s" % (quote.effective_price, max_price)
        )
    return quote


def quote_nch_for_usdt(
    usdt_target: Decimal,
    buffer_bps: int,
    nch_precision: int,
    mode: str,
    asks: Optional[List[Level]] = None,
    manual_price: Optional[Decimal] = None,
    min_price: Optional[Decimal] = None,
    max_price: Optional[Decimal] = None,
) -> Quote:
    """
    mode "asks":   replacement cost on the ask side, with bounds check.
    mode "manual": fixed USDT-per-NCH price chosen by hand (explicit mode,
                   never a silent fallback).
    Any other mode raises OracleMathError.
    """
    if mode == "asks":
        if asks is None:
            raise OracleMathError("asks required in mode 'asks'")
        quote = usdt_to_nch_by_asks(usdt_target, asks, buffer_bps, nch_precision)
        return check_price_bounds(quote, min_price, max_price)
    if mode == "manual":
        if manual_price is None:
            raise OracleMathError("manual_price required in mode 'manual'")
        return usdt_to_nch_at_price(usdt_target, manual_price, buffer_bps, nch_precision)
    raise OracleMathError("unknown pricing mode: %r" % (mode,))


def book_diagnostics(
    asks: List[Level],
    bids: List[Level],
    nch_precision: int,
    usdt_precision: int,
    nch_id: str = NCH_ID,
    usdt_id: str = USDT_ID,
) -> Dict[str, Any]:
    """Dict to log on every price computation (asset ids, precisions, top of book)."""
    best_ask = asks[0].price if asks else None
    best_bid = bids[0].price if bids else None
    spread_ratio = (best_ask / best_bid) if (best_ask and best_bid) else None
    return {
        "nch_asset_id": nch_id,
        "usdt_asset_id": usdt_id,
        "nch_precision": int(nch_precision),
        "usdt_precision": int(usdt_precision),
        "best_ask": str(best_ask) if best_ask is not None else None,
        "best_bid": str(best_bid) if best_bid is not None else None,
        "ask_over_bid": str(spread_ratio) if spread_ratio is not None else None,
        "bid_depth_usdt": str(sum((b.usdt for b in bids), Decimal(0))),
        "ask_depth_nch": str(sum((a.nch for a in asks), Decimal(0))),
        "ask_levels": len(asks),
        "bid_levels": len(bids),
    }


# --------------------------------------------------------------------------
# Self-test. Fixtures come from the ex.xbts.io screenshot of 2026-12-12 07:57
# (NCH shown with 3 decimals, USDT with 6; read the real precisions on-chain).
# --------------------------------------------------------------------------
def run_self_test() -> None:
    nch_p, usdt_p = 3, 6

    def raw(nch: str, usdt: str) -> Tuple[int, int]:
        return int(Decimal(nch) * 10 ** nch_p), int(Decimal(usdt) * 10 ** usdt_p)

    def ask(nch: str, usdt: str) -> Dict[str, Any]:
        n, u = raw(nch, usdt)
        return {
            "for_sale": n,
            "sell_price": {
                "base": {"amount": n, "asset_id": NCH_ID},
                "quote": {"amount": u, "asset_id": USDT_ID},
            },
        }

    def bid(nch: str, usdt: str) -> Dict[str, Any]:
        n, u = raw(nch, usdt)
        return {
            "for_sale": u,
            "sell_price": {
                "base": {"amount": u, "asset_id": USDT_ID},
                "quote": {"amount": n, "asset_id": NCH_ID},
            },
        }

    orders = [
        ask("5000000", "0.5"),            # 1e-7
        ask("5000000", "1.5"),            # 3e-7
        ask("13022014.561", "9.766511"),  # about 7.5e-7
        ask("1000000", "1.0"),            # 1e-6
        ask("75940483.5", "101.253978"),  # about 1.3333e-6
        bid("4390022500", "8.780045"),    # 2e-9
        {  # foreign market: must be ignored
            "for_sale": 1,
            "sell_price": {
                "base": {"amount": 1, "asset_id": "1.3.0"},
                "quote": {"amount": 1, "asset_id": USDT_ID},
            },
        },
    ]

    asks, bids = split_book(orders, nch_p, usdt_p)
    assert len(asks) == 5 and len(bids) == 1

    assert asks[0].price == Decimal("0.0000001"), asks[0].price
    assert asks[0].nch == Decimal("5000000")
    assert bids[0].price == Decimal("0.000000002"), bids[0].price
    assert bids[0].usdt == Decimal("8.780045")

    # The precision trap: raw ratio of the best ask is 1000x the real price.
    raw_ratio = Decimal(500000) / Decimal(5000000000)
    assert raw_ratio == Decimal("0.0001")
    assert raw_ratio / asks[0].price == Decimal(1000)

    # Fixed reference price: 20.99 USDT + 250 bps at 1e-7 -> 215,147,500 NCH
    q = usdt_to_nch_at_price(Decimal("20.99"), Decimal("0.0000001"), 250, nch_p)
    assert q.nch_amount == Decimal("215147500.000"), q.nch_amount
    assert q.usdt_reference == Decimal("21.51475")

    # Bids: 5 USDT fits in the single bid at 2e-9 -> 2.5 billion NCH
    q = usdt_to_nch_by_bids(Decimal("5"), bids, 0, nch_p)
    assert q.nch_amount == Decimal("2500000000.000"), q.nch_amount

    # Bids: 20.99 USDT (+ buffer) exceeds the 8.78 USDT of bid depth -> refuse
    try:
        usdt_to_nch_by_bids(Decimal("20.99"), bids, 250, nch_p)
    except InsufficientLiquidity:
        pass
    else:
        raise AssertionError("expected InsufficientLiquidity")

    # Asks: replacement cost of 20.99 USDT + 250 bps (21.51475 USDT) on this book
    q = usdt_to_nch_by_asks(Decimal("20.99"), asks, 250, nch_p)
    assert Decimal("30500000") < q.nch_amount < Decimal("30700000"), q.nch_amount
    assert Decimal("0.0000006") < q.effective_price < Decimal("0.0000008")
    assert q.usdt_reference == Decimal("21.51475")

    # Asks: more than the whole ask depth -> refuse
    try:
        usdt_to_nch_by_asks(Decimal("500"), asks, 0, nch_p)
    except InsufficientLiquidity:
        pass
    else:
        raise AssertionError("expected InsufficientLiquidity")

    # Bounds: tripwire accepts the normal price, rejects a manipulated one
    check_price_bounds(q, Decimal("0.0000001"), Decimal("0.000005"))
    try:
        check_price_bounds(q, Decimal("0.000001"), Decimal("0.000005"))
    except RateOutOfBounds:
        pass
    else:
        raise AssertionError("expected RateOutOfBounds")

    # High-level entry point, both explicit modes + unknown mode
    qa = quote_nch_for_usdt(Decimal("20.99"), 250, nch_p, "asks", asks=asks,
                            min_price=Decimal("0.0000001"), max_price=Decimal("0.000005"))
    assert qa.nch_amount == q.nch_amount
    qm = quote_nch_for_usdt(Decimal("20.99"), 250, nch_p, "manual",
                            manual_price=Decimal("0.0000007"))
    assert qm.nch_amount == Decimal("30735357.143"), qm.nch_amount
    try:
        quote_nch_for_usdt(Decimal("20.99"), 250, nch_p, "bids")
    except OracleMathError:
        pass
    else:
        raise AssertionError("expected OracleMathError")

    diag = book_diagnostics(asks, bids, nch_p, usdt_p)
    assert diag["nch_asset_id"] == "1.3.6181" and diag["usdt_asset_id"] == "1.3.5589"
    assert Decimal(diag["ask_over_bid"]) == Decimal(50)

    print("self-test OK")
    print(diag)


if __name__ == "__main__":
    run_self_test()
