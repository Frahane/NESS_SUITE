#!/usr/bin/env python3
"""Read-only NESS SUITE feature/readiness audit for Termux and VPS.

The report never prints secret values, private keys, xPubs, payment addresses,
provider credentials, or transaction identifiers. It audits local configuration
and on-disk artifacts only; it does not contact providers or claim device-level
qualification.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Mapping

ROOT = Path(__file__).resolve().parents[1]
TRUE = {"1", "true", "yes", "on"}


def _flag(env: Mapping[str, str], name: str, default: bool = False) -> bool:
    raw = env.get(name)
    return default if raw is None else str(raw).strip().lower() in TRUE


def _positive_decimal(env: Mapping[str, str], name: str) -> bool:
    try:
        value = Decimal(str(env.get(name, "")).strip())
        return value.is_finite() and value >= 0
    except (InvalidOperation, TypeError, ValueError):
        return False


def _entry(feature: str, status: str, detail: str, *, requested: bool | None = None) -> dict:
    result = {"feature": feature, "status": status, "detail": detail}
    if requested is not None:
        result["requested"] = bool(requested)
    return result


def _load_env(path: Path) -> dict[str, str]:
    env = dict(os.environ)
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from private_env import load_application_environment
    load_application_environment(path, environ=env)
    return env


def audit(env: Mapping[str, str], *, root: Path = ROOT) -> dict:
    values = {str(k): str(v) for k, v in env.items()}
    items: list[dict] = []

    # Commercial catalogue: all configurable prices are USDT anchors.
    catalog_keys = {
        "TempMail": [f"PRICE_{tier}_USDT" for tier in ("FLASH", "SESSION", "DAY", "WEEK", "MONTH")],
        "Storage": [f"STORAGE_PRICE_{tier}_USDT" for tier in ("SPARK", "FLASH", "DAY", "WEEK", "MONTH")],
        "Burn": [f"BURN_PRICE_{tier}_USDT" for tier in ("FLASH", "SESSION", "DAY", "WEEK", "MONTH")],
        "Burn Developer API": ["BURN_API_MONTH_PRICE_USDT"],
        "Wormhole": ["WORMHOLE_DPO_PRICE_USDT", "WORMHOLE_OFFLINE_PRICE_USDT"],
        "EmerSSH": [f"SSH_PRICE_{tier}_USDT" for tier in ("FLASH", "DAY", "WEEK", "MONTH")],
        "IP Privacy": ["NESS_VOIP_IP_MASKING_SUBSCRIPTION_PRICE_USDT"],
        "Groups": ["NESS_VOIP_GROUP_SUBSCRIPTION_PRICE_USDT"],
    }
    missing = []
    invalid = []
    for product, keys in catalog_keys.items():
        for key in keys:
            if key not in values:
                missing.append(key)
            elif not _positive_decimal(values, key):
                invalid.append(key)
    if not missing and not invalid:
        items.append(_entry("USDT commercial catalog", "READY", "All known service prices are configured as non-negative USDT values."))
    else:
        detail = []
        if missing:
            detail.append("missing " + ", ".join(missing))
        if invalid:
            detail.append("invalid " + ", ".join(invalid))
        items.append(_entry("USDT commercial catalog", "BLOCKED", "; ".join(detail)))

    # XBTS: configuration only; quote freshness and book depth require a live probe.
    xbts_enabled = _flag(values, "NESS_XBTS_ORACLE_ENABLED")
    nodes = [x.strip() for x in values.get("NESS_XBTS_NODE_URLS", "").split(",") if x.strip()]
    xbts_static_ok = xbts_enabled and bool(nodes) and _flag(values, "NESS_XBTS_PRICING_ACTIVATION_CONFIRMED")
    items.append(_entry(
        "XBTS market oracle", "CONFIGURED" if xbts_static_ok else ("DISABLED" if not xbts_enabled else "BLOCKED"),
        "Read-only market configuration is present; run xbts_economic_probe.py to verify current node, block and buyer depth." if xbts_static_ok else "Enable the oracle and configure at least one XBTS WebSocket node.",
        requested=xbts_enabled,
    ))

    # NCH receiving-wallet derivation. Only a boolean is emitted; never expose xPub/address values.
    xpub_requested = _flag(values, "NCH_XPUB_ENABLED", True)
    xpub_ok = False
    xpub_detail = "xPub mode is disabled."
    if xpub_requested:
        try:
            if str(root) not in sys.path:
                sys.path.insert(0, str(root))
            from nch_xpub import validate_wallet_vectors
            from nch_xpub_vectors import get_wallet_receiving_addresses
            account = values.get("NCH_ACCOUNT_XPUB", "").strip()
            vectors, _ = get_wallet_receiving_addresses(values)
            validate_wallet_vectors(account, vectors)
            xpub_ok = bool(account and len(vectors) >= 3)
            xpub_detail = "Account xPub and configured reference vectors validate."
        except Exception as exc:
            xpub_detail = "xPub validation failed: " + type(exc).__name__
    items.append(_entry("NCH xPub payment allocation", "READY" if xpub_ok else "BLOCKED", xpub_detail, requested=xpub_requested))

    # Payment verifier must know the PrivateNess chain identity and public data sources.
    fiber_node_ok = bool(values.get("NCH_NODE_URL", "").strip())
    explorer_urls = [x.strip() for x in values.get("NESS_EXPLORER_URLS", "").split(",") if x.strip()]
    source_bound = values.get("NCH_PAYMENT_CHAIN_IDENTITY_MODE", "source-bound").strip().lower() == "source-bound"
    payment_ok = bool(explorer_urls and source_bound) or (fiber_node_ok and bool(values.get("NCH_CHAIN_GENESIS_HASH", "").strip()) and bool(explorer_urls))
    items.append(_entry(
        "NCH on-chain payment verification", "CONFIGURED_WITH_EXPLORER_FALLBACK" if payment_ok else "BLOCKED",
        "Source-bound verification has an explorer fallback; verify a real transaction before production." if payment_ok else "Configure a supported PrivateNess Fiber API endpoint or the supported source-bound explorer fallback.",
    ))

    # Runtime helpers read os.environ, so temporarily evaluate them against the
    # exact merged dotenv + protected-secret view, then restore the process.
    original_environment = dict(os.environ)
    os.environ.update(values)

    # Web Push runtime readiness checks both dependency material and actual key shape.
    push_requested = _flag(values, "NESS_VOIP_WEB_PUSH_ENABLED")
    push_ready = False
    push_detail = "Browser Web Push is disabled."
    if push_requested:
        try:
            if str(root) not in sys.path:
                sys.path.insert(0, str(root))
            from webpush_runtime import webpush_runtime_status
            push_status = webpush_runtime_status(values)
            push_ready = bool(push_status.get("ready"))
            push_reason = str(push_status.get("reason") or "not_ready")
            if push_ready:
                push_detail = "VAPID keys, protected subscription storage key and runtime dependencies are ready."
            elif push_reason == "private_env_invalid":
                push_detail = "The protected Termux/VPS secrets file could not be inspected in this runtime. Run this audit on the actual host to verify Web Push."
            else:
                push_detail = "Web Push is requested but not ready: " + push_reason
        except Exception as exc:
            push_detail = "Web Push readiness check failed: " + type(exc).__name__
    push_result_status = "READY" if push_ready else ("UNVERIFIED_PRIVATE_ENV" if "could not be inspected" in push_detail else ("BLOCKED" if push_requested else "DISABLED"))
    items.append(_entry("PWA Web Push", push_result_status, push_detail, requested=push_requested))

    # Call 1:1 stays free; paid relay is only ready with complete public TURN setup.
    ip_requested = _flag(values, "NESS_VOIP_IP_MASKING_ENABLED")
    turn_urls = [x.strip() for x in values.get("NESS_VOIP_TURN_URLS", "").split(",") if x.strip().startswith(("turn:", "turns:"))]
    relay_ips = [x.strip() for x in values.get("NESS_VOIP_TURN_RELAY_IPS", "").split(",") if x.strip()]
    turn_secret_ok = len(values.get("NESS_VOIP_TURN_SECRET", "").encode("utf-8")) >= 32
    turn_ready = bool(turn_urls and relay_ips and turn_secret_ok and _flag(values, "NESS_VOIP_TURN_RELAY_GUARDRAILS_CONFIRMED"))
    ip_sales_requested = _flag(values, "NESS_VOIP_IP_MASKING_SUBSCRIPTION_SALES_ENABLED")
    items.append(_entry(
        "1:1 IP Privacy monthly subscription", "READY" if (ip_requested and turn_ready and ip_sales_requested) else ("WAITING_FOR_TURN" if ip_requested else "DISABLED"),
        "Monthly privacy is configured and TURN is ready." if (ip_requested and turn_ready and ip_sales_requested) else "The option can be displayed in the app, but paid relay requires public TURN URLs, pinned public relay IPs, a strong shared secret, confirmed relay guardrails and a two-network relay test.",
        requested=ip_sales_requested,
    ))

    # Group governance and media are deliberately different readiness layers.
    conferences_requested = _flag(values, "NESS_VOIP_CONFERENCES_ENABLED", True)
    group_requested = _flag(values, "NESS_VOIP_GROUP_CALLS_ENABLED")
    group_sales_requested = _flag(values, "NESS_VOIP_GROUP_SUBSCRIPTION_SALES_ENABLED")
    sdk_path = root / "static/vendor/livekit-client-2.26.2.umd.js"
    sdk_present = sdk_path.is_file() and sdk_path.stat().st_size >= 100_000
    try:
        if str(root) not in sys.path:
            sys.path.insert(0, str(root))
        from ness_voice_sfu import release_ready
        sfu_ready = bool(release_ready())
    except Exception:
        sfu_ready = False
    media_requested = group_requested
    items.append(_entry(
        "Group room governance (create/join/invites/moderation)", "READY_FOR_DEVICE_QA" if conferences_requested else "DISABLED",
        "Control plane can be tested across authenticated devices independently of live audio." if conferences_requested else "Set NESS_VOIP_CONFERENCES_ENABLED=1.",
        requested=conferences_requested,
    ))
    items.append(_entry(
        "Group live audio and monthly sales", "READY" if sfu_ready and group_sales_requested else ("WAITING_FOR_SFU" if media_requested or group_sales_requested else "DISABLED"),
        "Self-hosted SFU release gates, browser SDK artifact and token-revocation controls are all qualified." if sfu_ready and group_sales_requested else (f"Group options can be tested now; live audio remains closed. Browser SDK present: {sdk_present}. A verified SFU image, public endpoint, API credentials and revocation test are still required." if conferences_requested else "Enable conference governance first."),
        requested=media_requested or group_sales_requested,
    ))

    # Burn Developer API uses the exact same fail-closed sale gate as the
    # public catalog and checkout route. Older audits checked only secret
    # length and could report READY while the live UI correctly said PAUSED.
    burn_enabled = _flag(values, "BURN_API_ENABLED")
    try:
        from burn_api_readiness import evaluate_burn_api_readiness
        try:
            burn_month_max = int(values.get("BURN_MAX_MB_MONTH", "51200"))
        except (TypeError, ValueError, OverflowError):
            burn_month_max = 0
        burn_readiness = evaluate_burn_api_readiness(values, month_plan_max_size_mb=burn_month_max)
        burn_blockers = list(burn_readiness["blockers"])
        burn_ready = bool(burn_readiness["ready"])
        if not burn_enabled:
            burn_status = "DISABLED"
            burn_detail = "Developer API sales are intentionally disabled by the operator."
        elif burn_ready:
            burn_status = "READY"
            burn_detail = "All static checkout prerequisites pass. A live XBTS price and real payment still require runtime verification."
        else:
            burn_status = "BLOCKED"
            burn_detail = "Checkout is blocked by: " + ", ".join(burn_blockers) + "."
        burn_item = _entry("Burn Developer API", burn_status, burn_detail, requested=burn_enabled)
        burn_item["availability_reasons"] = burn_blockers
        items.append(burn_item)
    except Exception as exc:
        items.append(_entry("Burn Developer API", "BLOCKED" if burn_enabled else "DISABLED",
                            "Shared sale-readiness evaluation failed: " + type(exc).__name__, requested=burn_enabled))

    native_android = bool(values.get("NESS_FCM_PROJECT_ID", "").strip() and values.get("GOOGLE_APPLICATION_CREDENTIALS", "").strip())
    native_ios = all(values.get(k, "").strip() for k in ("NESS_APNS_AUTH_KEY_PATH", "NESS_APNS_KEY_ID", "NESS_APNS_TEAM_ID", "NESS_APNS_VOIP_TOPIC"))
    items.append(_entry("Native push providers (optional for PWA)", "READY" if native_android and native_ios else "OPTIONAL_CONFIG_REQUIRED", "Android FCM and iOS VoIP APNs are configured." if native_android and native_ios else "PWA Web Push can be tested independently; native Android/iOS push requires provider credentials and signing configuration."))

    # Restore the caller's environment before returning (also matters to tests).
    os.environ.clear()
    os.environ.update(original_environment)

    # Do not include environment values, keys, addresses, or path strings in this report.
    blocking = [item for item in items if item["status"] in {"BLOCKED", "WAITING_FOR_TURN", "WAITING_FOR_SFU"}]
    qa_ready = bool(conferences_requested and xpub_ok and xbts_static_ok)
    return {
        "schema": "ness.feature.readiness-audit.v1",
        "mode": "read_only_local_configuration_and_artifact_audit",
        "summary": {
            "cross_device_qa_ready": qa_ready,
            "ready_or_testable": sum(item["status"] in {"READY", "CONFIGURED", "READY_FOR_DEVICE_QA"} for item in items),
            "waiting_or_blocked": len(blocking),
            "note": "No network connectivity, payment, public DNS, relay path, physical device or production deployment is claimed by this local audit.",
        },
        "features": items,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", default=str(ROOT / ".env"), help="Project dotenv path (default: .env)")
    parser.add_argument("--json", dest="json_path", help="Write JSON report to this path")
    args = parser.parse_args()
    env_path = Path(args.env_file).expanduser()
    try:
        env = _load_env(env_path)
        report = audit(env)
    except Exception as exc:
        print(f"AUDIT | ERROR | {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    rendered = json.dumps(report, indent=2, sort_keys=True)
    if args.json_path:
        target = Path(args.json_path).expanduser()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return 0 if report["summary"]["cross_device_qa_ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
