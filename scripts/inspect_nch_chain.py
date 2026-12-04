#!/usr/bin/env python3
"""Inspect the configured NESS chain source without requiring a local daemon.

Default deployment mode: public explorer JSON API via NESS_EXPLORER_URLS.
Optional preferred PrivateNess Fiber API: NCH_NODE_URL; public explorers are
used as fallback when that API is unavailable or incompatible.
The script reads /api/health + sequence-0 block, checks chain identity and can
atomically write the discovered genesis hash into the private .env file.
It never reads wallet files or xPub/seed/private-key material.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import stat
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import config  # noqa: E402 - load dotenv before reading chain configuration


class ChainInspectionError(RuntimeError):
    pass


class ChainIdentityMismatch(ChainInspectionError):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _validate_origin(value: str, *, allow_local_http: bool = False) -> str:
    raw = str(value or "").strip().rstrip("/")
    try:
        parsed = urllib.parse.urlsplit(raw)
        if parsed.scheme.lower() not in {"https", "http"} or not parsed.hostname:
            raise ValueError
        if parsed.username is not None or parsed.password is not None:
            raise ValueError
        if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
            raise ValueError
        if parsed.scheme.lower() != "https":
            host = parsed.hostname.lower()
            is_loopback = host in {"127.0.0.1", "::1", "localhost"}
            if not (allow_local_http and is_loopback):
                raise ValueError
        port = parsed.port
        host = parsed.hostname.lower()
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        netloc = f"{host}:{port}" if port is not None else host
        return f"{parsed.scheme.lower()}://{netloc}"
    except (TypeError, ValueError) as exc:
        raise ChainInspectionError(
            "Chain source must be an HTTPS origin (or loopback HTTP for a local development node), without path/query/credentials"
        ) from exc


def _same_endpoint(expected: str, actual: str) -> bool:
    try:
        a = urllib.parse.urlsplit(expected)
        b = urllib.parse.urlsplit(actual)
        return (
            a.scheme.lower(), a.netloc.lower(), a.path or "/", a.query
        ) == (
            b.scheme.lower(), b.netloc.lower(), b.path or "/", b.query
        )
    except Exception:
        return False


def _get_json(url: str, timeout: int) -> dict[str, Any]:
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": "NESS-Suite-Chain-Inspector/1.0",
        },
        method="GET",
    )
    opener = urllib.request.build_opener(_NoRedirect())
    try:
        response = opener.open(request, timeout=max(3, int(timeout)))
    except urllib.error.HTTPError as exc:
        if 300 <= exc.code < 400:
            raise ChainInspectionError("Explorer/node redirected the request; redirects are not followed") from exc
        raise ChainInspectionError(f"Chain API returned HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ChainInspectionError(f"Chain API is unreachable: {type(exc).__name__}") from exc

    with response:
        if getattr(response, "status", 200) != 200:
            raise ChainInspectionError(f"Chain API returned HTTP {response.status}")
        final_url = response.geturl() if callable(getattr(response, "geturl", None)) else url
        if not _same_endpoint(url, final_url):
            raise ChainInspectionError("Chain API response URL differs from the requested endpoint")
        content_type = ""
        try:
            content_type = response.headers.get_content_type().lower()
        except Exception:
            pass
        if content_type and content_type not in {"application/json", "text/json"} and not content_type.endswith("+json"):
            raise ChainInspectionError(f"Endpoint is not a JSON API (Content-Type: {content_type})")
        try:
            payload = json.loads(response.read().decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ChainInspectionError("Endpoint did not return valid JSON") from exc
    if not isinstance(payload, dict):
        raise ChainInspectionError("Chain API response must be a JSON object")
    return payload


def _positive_or_zero_int(value: Any, label: str) -> int:
    if isinstance(value, bool):
        raise ChainInspectionError(f"Invalid {label}")
    if isinstance(value, int) and value >= 0:
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]+", value.strip()):
        return int(value.strip())
    raise ChainInspectionError(f"Invalid {label}")


def _inspect_source(base: str, *, direct_node: bool) -> dict[str, Any]:
    base = _validate_origin(base, allow_local_http=direct_node)
    health_path = "/api/v1/health" if direct_node else "/api/health"
    block_path = "/api/v1/block" if direct_node else "/api/block"
    health = _get_json(base + health_path, config.EXPLORER_TIMEOUT_SEC)

    fiber = health.get("fiber") if isinstance(health.get("fiber"), dict) else {}
    coin_name = str(
        fiber.get("name") or fiber.get("display_name") or health.get("coin") or ""
    ).strip().lower()
    ticker = str(fiber.get("ticker") or "").strip().upper()
    hours_ticker = str(fiber.get("coin_hours_ticker") or "").strip().upper()
    if not coin_name or not ticker or not hours_ticker:
        raise ChainInspectionError("Health response lacks Fiber coin name, ticker or coin-hours ticker")

    expected_name = str(config.NCH_CHAIN_EXPECTED_COIN_NAME or "").strip().lower()
    expected_ticker = str(config.NCH_CHAIN_EXPECTED_TICKER or "").strip().upper()
    expected_hours = str(config.NCH_CHAIN_EXPECTED_HOURS_TICKER or "").strip().upper()
    mismatches = []
    if expected_name and coin_name != expected_name:
        mismatches.append("coin name")
    if expected_ticker and ticker != expected_ticker:
        mismatches.append("coin ticker")
    if expected_hours and hours_ticker != expected_hours:
        mismatches.append("coin-hours ticker")
    if mismatches:
        raise ChainIdentityMismatch("Configured chain identity mismatch: " + ", ".join(mismatches))

    blockchain = health.get("blockchain") if isinstance(health.get("blockchain"), dict) else {}
    head = blockchain.get("head") if isinstance(blockchain.get("head"), dict) else {}
    head_seq = _positive_or_zero_int(head.get("seq"), "head sequence")
    head_hash = str(head.get("block_hash") or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", head_hash):
        raise ChainInspectionError("Health response lacks a valid canonical head hash")

    block_url = base + block_path + "?" + urllib.parse.urlencode({"seq": 0, "verbose": 1})
    genesis_payload = _get_json(block_url, config.EXPLORER_TIMEOUT_SEC)
    header = genesis_payload.get("header")
    if not isinstance(header, dict) and isinstance(genesis_payload.get("block"), dict):
        header = genesis_payload["block"].get("header")
    if not isinstance(header, dict):
        raise ChainInspectionError("Sequence-0 response is missing its block header")
    genesis_seq = _positive_or_zero_int(header.get("seq"), "genesis sequence")
    genesis_hash = str(header.get("block_hash") or "").strip().lower()
    if genesis_seq != 0 or not re.fullmatch(r"[0-9a-f]{64}", genesis_hash):
        raise ChainInspectionError("Source did not return a valid sequence-0 block hash")

    configured_hash = str(config.NCH_CHAIN_GENESIS_HASH or "").strip().lower()
    if configured_hash and configured_hash != genesis_hash:
        raise ChainIdentityMismatch(
            "Live sequence-0 genesis hash differs from NCH_CHAIN_GENESIS_HASH; do not overwrite it automatically"
        )

    return {
        "source_url": base,
        "source_mode": "direct-node" if direct_node else "public-explorer",
        "coin_name": coin_name,
        "ticker": ticker,
        "coin_hours_ticker": hours_ticker,
        "head_sequence": head_seq,
        "head_hash": head_hash,
        "genesis_sequence": 0,
        "genesis_hash": genesis_hash,
    }


def _dotenv_duplicate_keys(path: Path) -> list[str]:
    if not path.exists():
        return []
    if path.is_symlink():
        raise ChainInspectionError("Refusing to inspect a symlinked .env file")
    seen: set[str] = set()
    duplicates: set[str] = set()
    pattern = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=")
    for line in path.read_text(encoding="utf-8").splitlines():
        match = pattern.match(line)
        if not match:
            continue
        key = match.group(1)
        if key in seen:
            duplicates.add(key)
        seen.add(key)
    return sorted(duplicates)


def write_genesis_to_dotenv(path: Path, genesis_hash: str) -> None:
    """Atomically set exactly one NCH_CHAIN_GENESIS_HASH entry; preserve all else."""
    if path.is_symlink():
        raise ChainInspectionError("Refusing to write through a symlinked .env file")
    if not re.fullmatch(r"[0-9a-f]{64}", genesis_hash):
        raise ChainInspectionError("Refusing to persist a malformed genesis hash")
    content = path.read_text(encoding="utf-8") if path.exists() else ""
    lines = content.splitlines()
    matches = [i for i, line in enumerate(lines) if re.match(r"^\s*NCH_CHAIN_GENESIS_HASH\s*=", line)]
    if len(matches) > 1:
        raise ChainInspectionError(".env contains duplicate NCH_CHAIN_GENESIS_HASH entries; deduplicate them first")
    new_line = f"NCH_CHAIN_GENESIS_HASH={genesis_hash}"
    if matches:
        lines[matches[0]] = new_line
    else:
        if lines and lines[-1].strip():
            lines.append("")
        lines.append(new_line)
    updated = "\n".join(lines) + "\n"

    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=".env.nch.", suffix=".tmp", dir=str(path.parent))
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(updated)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
        os.chmod(path, 0o600)
        try:
            dir_fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass
    except Exception:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise


def inspect() -> dict[str, Any]:
    """Inspect the preferred PrivateNess node, then public explorers as fallback.

    A configured NCH_NODE_URL may point to a remote PrivateNess API; it never
    implies that the operator must host a local daemon. If that API is down or
    does not expose the direct Fiber endpoint contract, configured public
    Explorer JSON APIs are inspected. A responding endpoint that identifies as
    another coin/genesis is a hard security failure and never triggers fallback.
    """
    failures: list[str] = []
    node_url = str(config.NCH_NODE_URL or "").strip()
    if node_url:
        try:
            return _inspect_source(node_url, direct_node=True)
        except ChainIdentityMismatch:
            raise
        except ChainInspectionError as exc:
            failures.append(f"preferred PrivateNess node {node_url}: {exc}")

    explorer_urls = list(config.NESS_EXPLORER_URLS or [])
    if not explorer_urls:
        detail = "; ".join(failures[:2])
        raise ChainInspectionError(
            "No public Explorer fallback is configured" + (": " + detail if detail else "")
        )

    results: list[dict[str, Any]] = []
    for candidate in explorer_urls:
        try:
            result = _inspect_source(candidate, direct_node=False)
            results.append(result)
        except ChainIdentityMismatch:
            # A responding endpoint that identifies as another chain is not a
            # harmless outage. Stop rather than silently accepting another mirror.
            raise
        except ChainInspectionError as exc:
            failures.append(f"{candidate}: {exc}")

    if not results:
        detail = "; ".join(failures[:4]) or "no valid JSON API explorer found"
        raise ChainInspectionError("No configured PrivateNess chain source passed inspection: " + detail)

    identities = {(r["coin_name"], r["ticker"], r["coin_hours_ticker"], r["genesis_hash"]) for r in results}
    if len(identities) != 1:
        raise ChainIdentityMismatch("Configured public explorer mirrors disagree on coin identity or genesis hash")

    selected = dict(results[0])
    selected["compatible_mirrors"] = [r["source_url"] for r in results]
    selected["unavailable_or_incompatible_mirrors"] = failures
    selected["preferred_node_failed_over"] = bool(node_url)
    return selected


def inspect_configured_chain() -> dict[str, Any]:
    """Public runtime entry point for discovering the configured chain identity.

    This deliberately uses the same strict inspection logic as the operator CLI:
    exact JSON API endpoints, expected coin metadata, sequence-0 genesis and
    agreement between configured public mirrors. A local daemon is never required.
    Critical duplicate .env entries are rejected instead of depending on
    python-dotenv's duplicate-key precedence rules.
    """
    dotenv_path = Path(config.BASE_DIR) / ".env"
    critical = sorted(set(_dotenv_duplicate_keys(dotenv_path)) & {
        "NCH_NODE_URL", "NESS_EXPLORER_URLS", "NCH_CHAIN_GENESIS_HASH",
        "NCH_CHAIN_EXPECTED_COIN_NAME", "NCH_CHAIN_EXPECTED_TICKER",
        "NCH_CHAIN_EXPECTED_HOURS_TICKER",
    })
    if critical:
        raise ChainInspectionError("Duplicate critical .env settings: " + ", ".join(critical))
    return inspect()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--write-dotenv", action="store_true",
        help="atomically write the verified sequence-0 genesis hash to project .env",
    )
    parser.add_argument(
        "--dotenv-path", default=str(config.BASE_DIR / ".env"),
        help="target dotenv path (default: project .env)",
    )
    args = parser.parse_args(argv)

    env_path = Path(args.dotenv_path).expanduser()
    duplicates = _dotenv_duplicate_keys(env_path)
    critical = sorted(set(duplicates) & {
        "NCH_NODE_URL", "NESS_EXPLORER_URLS", "NCH_CHAIN_GENESIS_HASH",
        "NCH_CHAIN_EXPECTED_COIN_NAME", "NCH_CHAIN_EXPECTED_TICKER",
        "NCH_CHAIN_EXPECTED_HOURS_TICKER",
    })
    if critical:
        print("FAIL CLOSED: duplicate chain configuration keys in .env: " + ", ".join(critical), file=sys.stderr)
        return 2

    try:
        result = inspect()
        if args.write_dotenv:
            write_genesis_to_dotenv(env_path, result["genesis_hash"])
            result["dotenv_updated"] = str(env_path)
        print(json.dumps(result, indent=2, sort_keys=True))
        if not args.write_dotenv:
            print("\nNo .env value was changed. Re-run with --write-dotenv to persist the verified genesis hash.")
        return 0
    except (ChainInspectionError, OSError, ValueError) as exc:
        print(f"CHAIN_INSPECTION_FAILED: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
