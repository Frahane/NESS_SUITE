import json
import urllib.request
from datetime import datetime, timezone

UA = "NESS-SUITE-Market-Discovery/1.0"

def get(url):
    print(f"\nGET {url}")
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": UA
        }
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            raw = r.read(5_000_000)
            data = json.loads(raw)
            print("HTTP:", r.status, "BYTES:", len(raw))
            return data
    except Exception as e:
        print("ERROR:", type(e).__name__, str(e))
        return None

def pair_rows(data):
    if not isinstance(data, dict):
        return {}

    rows = data.get("ticker", data.get("tickers", data))
    if not isinstance(rows, dict):
        return {}

    return {
        str(k).upper(): v
        for k, v in rows.items()
        if isinstance(v, dict)
    }

print("=" * 65)
print("NESS SUITE — XBTS PAIR DISCOVERY")
print(datetime.now(timezone.utc).isoformat())
print("=" * 65)

# V2: Official market data
for root in (
    "https://cmc.xbts.io/v2",
    "https://cmc.xbts.io/api/v2"
):
    print("\n\n========== V2 ROOT:", root, "==========")

    data = get(root + "/tickers")
    rows = pair_rows(data)

    if not rows:
        data = get(root + "/summary")
        rows = pair_rows(data)

    if rows:
        print("TOTAL TICKERS:", len(rows))
        print("\nMATCHING MARKETS:")

        found = False
        for key, row in sorted(rows.items()):
            base = str(row.get("base_symbol", "")).upper()
            quote = str(row.get("quote_symbol", "")).upper()

            if any(x in (key, base, quote)
                   for x in ("NCH", "NESS")):
                found = True
                print(json.dumps({
                    "key": key,
                    "base": base,
                    "quote": quote,
                    "last": row.get("last"),
                    "buy": row.get("buy"),
                    "sell": row.get("sell"),
                    "base_volume": row.get("base_volume"),
                    "quote_volume": row.get("quote_volume"),
                    "isFrozen": row.get("isFrozen"),
                    "url": row.get("url")
                }, indent=2))

        if not found:
            print("NO NCH/NESS PAIRS IN THIS V2 LIST.")

# V2: Direct ticker and orderbook candidates
root = "https://cmc.xbts.io/v2"

for pair in (
    "USDT_NCH",
    "NCH_USDT",
    "USDT_NESS",
    "NESS_USDT"
):
    print("\n--- V2 DIRECT:", pair, "---")

    data = get(f"{root}/tickers/{pair}")
    if data is not None:
        print(json.dumps(data, indent=2)[:4000])

    book = get(f"{root}/orderbook/{pair}?depth=20")
    if isinstance(book, dict):
        print("ORDERBOOK:")
        print(json.dumps({
            "base": book.get("base"),
            "quote": book.get("quote"),
            "timestamp": book.get("timestamp"),
            "bids_count": len(book.get("bids", [])),
            "asks_count": len(book.get("asks", [])),
            "best_bid": (book.get("bids") or [None])[0],
            "best_ask": (book.get("asks") or [None])[0]
        }, indent=2))

# V2: Asset registry
assets = get(root + "/assets")

print("\n========== V2 ASSET REGISTRY ==========")

if isinstance(assets, dict):
    for symbol in ("NCH", "NESS", "USDT"):
        print(symbol, json.dumps(assets.get(symbol), indent=2))

# V1: Legacy market API
print("\n\n========== XBTS V1 ==========")

v1 = "https://api.xbts.io"

market24 = get(v1 + "/api/market24")

if isinstance(market24, dict):
    print("\nV1 MARKET24 MATCHES:")
    for key, value in market24.items():
        if isinstance(value, dict) and (
            "NCH" in key.upper()
            or "NESS" in key.upper()
            or "USDT" in key.upper()
        ):
            print(key, json.dumps(value))

pairs = (
    "nch_usdt,usdt_nch,"
    "ness_usdt,usdt_ness,"
    "nch_bts,bts_nch,"
    "ness_bts,bts_ness,"
    "usdt_bts,bts_usdt"
)

data = get(v1 + "/api/ticker/" + pairs)

print("\nV1 MULTI-TICKER RESULTS:")
if isinstance(data, dict):
    for key, value in data.items():
        print(key, json.dumps(value))
else:
    print(repr(data))

print("\nDISCOVERY COMPLETE")
print("READ ONLY — NO ORDERS OR TRANSFERS")
