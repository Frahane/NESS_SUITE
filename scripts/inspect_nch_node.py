#!/usr/bin/env python3
"""Inspect a configured Skycoin/Fiber node and print its chain identity.

This read-only tool never touches a wallet, xPub, seed, key, or payment. It
queries only the public node health endpoint and sequence-0 block endpoint.
"""
from __future__ import annotations

import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

import config


def _get_json(url: str) -> dict:
    req = urllib.request.Request(
        url,
        headers={"Accept": "application/json", "User-Agent": "NESS-Suite-Node-Inspector/1.0"},
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=max(3, int(config.EXPLORER_TIMEOUT_SEC))) as response:
        if response.status != 200:
            raise RuntimeError(f"Node returned HTTP {response.status}")
        payload = json.loads(response.read().decode("utf-8"))
    if not isinstance(payload, dict):
        raise RuntimeError("Node returned a non-object JSON response")
    return payload


def inspect() -> dict:
    base = str(config.NCH_NODE_URL or "").strip()
    if not base:
        raise RuntimeError(
            "NCH_NODE_URL is empty. No local daemon is required; "
            "use `python scripts/inspect_nch_chain.py --write-dotenv` "
            "to inspect the public PrivateNess Explorer API instead."
        )
    health = _get_json(base + "/api/v1/health")
    fiber = health.get("fiber") if isinstance(health.get("fiber"), dict) else {}
    block = _get_json(base + "/api/v1/block?" + urllib.parse.urlencode({"seq": 0, "verbose": 1}))
    header = block.get("header")
    if not isinstance(header, dict):
        raise RuntimeError("Node response is missing the genesis block header")
    seq = header.get("seq")
    genesis = str(header.get("block_hash") or "").strip().lower()
    if seq not in (0, "0") or not re.fullmatch(r"[0-9a-f]{64}", genesis):
        raise RuntimeError("Node did not return a valid sequence-0 genesis block hash")
    version_data = health.get("version")
    if isinstance(version_data, dict):
        node_version = str(version_data.get("version") or "")
    else:
        node_version = str(version_data or "")
    return {
        "node_url": base,
        "coin_name": str(fiber.get("name") or fiber.get("display_name") or health.get("coin") or "").strip().lower(),
        "display_name": str(fiber.get("display_name") or ""),
        "ticker": str(fiber.get("ticker") or ""),
        "coin_hours_ticker": str(fiber.get("coin_hours_ticker") or ""),
        "genesis_seq": 0,
        "genesis_hash": genesis,
        "node_version": node_version,
    }


if __name__ == "__main__":
    try:
        print(json.dumps(inspect(), indent=2, sort_keys=True))
    except (OSError, urllib.error.URLError, json.JSONDecodeError, RuntimeError, ValueError) as exc:
        print(f"NODE_INSPECTION_FAILED: {type(exc).__name__}: {exc}", file=sys.stderr)
        raise SystemExit(2)
