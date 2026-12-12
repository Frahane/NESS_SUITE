#!/usr/bin/env python3
"""Read-only XBTS on-chain market valuation probe for NESS SUITE.

The output contains only derived market summaries and block metadata. Raw order
rows, account names, account IDs and the application database are never written.
No order, transfer, wallet operation or price mutation is performed.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Match the application configuration path. Standalone probes previously skipped
# .env loading, which made launch-bootstrap and other policy switches appear OFF
# even when they were correctly configured for the running application.
from private_env import load_application_environment  # noqa: E402


def load_probe_environment(project_root: Path = ROOT, *, environ: dict[str, str] | None = None) -> None:
    """Load the same project/private environment used by the application.

    Existing exported process variables win over dotenv values. A custom mapping
    is accepted for deterministic tests and never mutates the caller's mapping.
    """
    target = Path(project_root).resolve() / ".env"
    if environ is None:
        load_application_environment(target)
    else:
        load_application_environment(target, environ=environ)


load_probe_environment()

import xbts_economic_oracle as oracle  # noqa: E402


def _positive_amount(raw: str) -> str:
    try:
        value = Decimal(raw)
    except (InvalidOperation, TypeError, ValueError):
        raise argparse.ArgumentTypeError("amount must be a positive decimal") from None
    if not value.is_finite() or value <= 0:
        raise argparse.ArgumentTypeError("amount must be a positive decimal")
    return format(value, "f")


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _safe_quote(quote: dict[str, Any]) -> dict[str, Any]:
    """Keep the report to public aggregate fields; never include raw order rows."""
    allowed = (
        "success", "asset", "asset_amount", "token_amount_due", "amount_due_atomic_units",
        "settlement_precision", "catalog_price_usdt", "execution_buffer_bps", "asset_premium_bps",
        "target_usdt_with_buffer", "usdt_asset", "usdt_asset_id",
        "market_value_usdt", "effective_usdt_per_asset", "route",
        "production_eligible", "market_quality_qualified", "market_quality_reasons",
        "minimum_distinct_makers", "maximum_top_maker_share_percent", "route_is_atomic",
        "launch_bootstrap_enabled", "launch_bootstrap_eligible", "launch_bootstrap_reasons",
        "launch_bootstrap_max_catalog_usdt", "launch_bootstrap_max_maker_share_percent",
        "pricing_policy", "market_risk", "maker_count", "top_maker_share_percent", "source", "sell_side", "chain_id",
        "node", "head_block_number", "head_block_time", "checked_at_utc",
        "quote_expires_at", "book_sha256", "disclaimer",
    )
    return {key: quote.get(key) for key in allowed if key in quote}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--asset", choices=("NCH", "NESS"), default="NCH")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--price-usdt", type=_positive_amount, default="5.00",
                      help="USDT catalogue price; calculate the dynamic token amount due (default: 5.00)")
    mode.add_argument("--amount", type=_positive_amount,
                      help="diagnostic only: calculate gross USDT proceeds for an exact token amount")
    parser.add_argument("--buffer-bps", type=int, default=250,
                        help="execution buffer basis points for USDT-to-token settlement quotes (default: 250)")
    parser.add_argument("--premium-bps", type=int, default=0,
                        help="optional product premium basis points (NESS catalogues may use 1500)")
    parser.add_argument("--node-urls", default="",
                        help="comma-separated wss:// nodes; defaults to the configured XBTS nodes")
    parser.add_argument("--timeout", type=int, default=8)
    parser.add_argument("--allow-bts-route", action="store_true",
                        help="allow two-leg BTS route for diagnostics; it remains marked non-atomic")
    parser.add_argument("--json", dest="json_path", default="",
                        help="optional JSON report output path")
    parser.add_argument("--shadow-jsonl", default="",
                        help="optional append-only JSONL path for 72-hour shadow observations")
    args = parser.parse_args()

    # This tool is explicitly a read-only diagnostic. Its local process can
    # perform the connection even while the application's production switch is off.
    os.environ["NESS_XBTS_ORACLE_ENABLED"] = "1"
    os.environ["NESS_XBTS_RPC_TIMEOUT_SECONDS"] = str(max(3, min(30, args.timeout)))
    if args.node_urls:
        os.environ["NESS_XBTS_NODE_URLS"] = args.node_urls

    observed_at = _utc_now()
    try:
        client = oracle.XBTSEconomicOracle()
        snapshot = client.fetch_snapshot(force=True)
        if args.amount is not None:
            quote = oracle.value_asset_in_usdt(
                snapshot, args.asset, args.amount,
                allow_bts_route=True if args.allow_bts_route else False,
            )
            quote_mode = "token_amount_to_usdt_diagnostic"
        else:
            quote = oracle.quote_token_amount_for_usdt(
                snapshot, args.asset, args.price_usdt,
                buffer_bps=args.buffer_bps, premium_bps=args.premium_bps,
            )
            quote_mode = "usdt_catalog_to_dynamic_token_amount"
        record: dict[str, Any] = {
            "schema": "ness.xbts.economic.probe.v2",
            "observed_at_utc": observed_at,
            "quote_mode": quote_mode,
            "success": True,
            "snapshot": {
                "chain_id": snapshot["chain_id"],
                "node": snapshot["node"],
                "head_block_number": snapshot["head_block_number"],
                "head_block_time": snapshot["head_block_time"],
                "head_block_age_seconds": snapshot["head_block_age_seconds"],
                "checked_at_utc": snapshot["checked_at_utc"],
                "book_sha256": snapshot["book_sha256"],
            },
            "quote": _safe_quote(quote),
        }
        exit_code = 0
    except oracle.InsufficientLiquidity as exc:
        record = {
            "schema": "ness.xbts.economic.probe.v2",
            "observed_at_utc": observed_at,
            "quote_mode": "usdt_catalog_to_dynamic_token_amount" if args.amount is None else "token_amount_to_usdt_diagnostic",
            "success": False,
            "error_code": exc.code,
            "error": "No complete XBTS buyer depth for the requested token amount.",
            "liquidity": exc.details,
        }
        exit_code = 3
    except oracle.XBTSOracleError as exc:
        record = {
            "schema": "ness.xbts.economic.probe.v2",
            "observed_at_utc": observed_at,
            "quote_mode": "usdt_catalog_to_dynamic_token_amount" if args.amount is None else "token_amount_to_usdt_diagnostic",
            "success": False,
            "error_code": exc.code,
            "error": str(exc),
        }
        exit_code = 2
    except Exception as exc:  # defensive diagnostic boundary
        record = {
            "schema": "ness.xbts.economic.probe.v2",
            "observed_at_utc": observed_at,
            "quote_mode": "usdt_catalog_to_dynamic_token_amount" if args.amount is None else "token_amount_to_usdt_diagnostic",
            "success": False,
            "error_code": "probe_internal_error",
            "error": type(exc).__name__,
        }
        exit_code = 2

    rendered = json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True)
    if args.json_path:
        output = Path(args.json_path).expanduser()
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(rendered + "\n", encoding="utf-8")
    if args.shadow_jsonl:
        shadow = Path(args.shadow_jsonl).expanduser()
        shadow.parent.mkdir(parents=True, exist_ok=True)
        with shadow.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
    print(rendered)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
