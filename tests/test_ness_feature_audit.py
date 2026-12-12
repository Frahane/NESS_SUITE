from __future__ import annotations

import os
from pathlib import Path

from scripts.ness_feature_audit import audit


def _catalog():
    values = {}
    for tier, price in zip(("FLASH", "SESSION", "DAY", "WEEK", "MONTH"), ("0.01", "0.04", "0.11", "0.38", "1.05")):
        values[f"PRICE_{tier}_USDT"] = price
    for tier, price in zip(("SPARK", "FLASH", "DAY", "WEEK", "MONTH"), ("0", "0.01", "0.05", "0.19", "0.56")):
        values[f"STORAGE_PRICE_{tier}_USDT"] = price
    for tier, price in zip(("FLASH", "SESSION", "DAY", "WEEK", "MONTH"), ("0.01", "0.04", "0.12", "0.41", "1.17")):
        values[f"BURN_PRICE_{tier}_USDT"] = price
    for key in ("BURN_API_MONTH_PRICE_USDT", "WORMHOLE_DPO_PRICE_USDT", "WORMHOLE_OFFLINE_PRICE_USDT",
                "SSH_PRICE_FLASH_USDT", "SSH_PRICE_DAY_USDT", "SSH_PRICE_WEEK_USDT", "SSH_PRICE_MONTH_USDT",
                "NESS_VOIP_IP_MASKING_SUBSCRIPTION_PRICE_USDT", "NESS_VOIP_GROUP_SUBSCRIPTION_PRICE_USDT"):
        values[key] = "1.00"
    return values


def test_audit_separates_group_control_plane_from_missing_sfu_and_turn():
    env = _catalog() | {
        "NESS_XPUB_ENABLED": "0",
        "NESS_XBTS_ORACLE_ENABLED": "1",
        "NESS_XBTS_PRICING_ACTIVATION_CONFIRMED": "1",
        "NESS_XBTS_NODE_URLS": "wss://node.xbts.io/ws",
        "NESS_VOIP_CONFERENCES_ENABLED": "1",
        "NESS_VOIP_GROUP_CALLS_ENABLED": "1",
        "NESS_VOIP_GROUP_SUBSCRIPTION_SALES_ENABLED": "1",
        "NESS_VOIP_SFU_ENABLED": "1",
        "NESS_VOIP_IP_MASKING_ENABLED": "1",
        "NESS_VOIP_IP_MASKING_SUBSCRIPTION_SALES_ENABLED": "1",
        "NESS_VOIP_WEB_PUSH_ENABLED": "0",
        "NESS_EXPLORER_URLS": "https://explorer.example.invalid",
        "NCH_PAYMENT_CHAIN_IDENTITY_MODE": "source-bound",
        "NCH_NODE_URL": "",
        "NCH_CHAIN_GENESIS_HASH": "",
        "NESS_VOIP_TURN_URLS": "",
        "NESS_VOIP_TURN_RELAY_IPS": "",
        "NESS_VOIP_TURN_SECRET": "",
        "NESS_VOIP_TURN_RELAY_GUARDRAILS_CONFIRMED": "0",
    }
    before = dict(os.environ)
    report = audit(env)
    states = {item["feature"]: item["status"] for item in report["features"]}
    assert states["USDT commercial catalog"] == "READY"
    assert states["XBTS market oracle"] == "CONFIGURED"
    assert states["NCH on-chain payment verification"] == "CONFIGURED_WITH_EXPLORER_FALLBACK"
    assert states["Group room governance (create/join/invites/moderation)"] == "READY_FOR_DEVICE_QA"
    assert states["Group live audio and monthly sales"] == "WAITING_FOR_SFU"
    assert states["1:1 IP Privacy monthly subscription"] == "WAITING_FOR_TURN"
    assert dict(os.environ) == before
    assert "do-not-emit-this-test-secret-value" not in str(report)


def test_audit_does_not_print_xpub_or_provider_secret_values():
    secret = "do-not-emit-this-test-secret-value"
    env = _catalog() | {
        "NCH_XPUB_ENABLED": "0",
        "NESS_VOIP_WEB_PUSH_ENABLED": "0",
        "NESS_VOIP_VAPID_PRIVATE_KEY": secret,
        "NESS_VOIP_SFU_API_SECRET": secret,
        "NESS_VOIP_SFU_ENABLED": "0",
        "NESS_VOIP_CONFERENCES_ENABLED": "1",
        "NESS_XBTS_ORACLE_ENABLED": "0",
    }
    report = audit(env)
    assert secret not in str(report)
    assert report["schema"] == "ness.feature.readiness-audit.v1"
