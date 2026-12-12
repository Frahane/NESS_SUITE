"""
NESS Suite — configuration (dotenv + environment).
TempMail · Burn · Pay · Storage share this module.

Public/deploy-specific values live in the project `.env`. Burn Developer API's two HMAC peppers are also read there for simple Termux/SmartIDE operation; other high-sensitivity values may be loaded from `NESS_PRIVATE_ENV_FILE`.
Python code imports from this module only — never hardcode production secrets.
"""

from __future__ import annotations

import os
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlsplit

# Project root (directory containing this file)
BASE_DIR = Path(__file__).resolve().parent

# Load ordinary project configuration, then optional protected secrets from
# NESS_PRIVATE_ENV_FILE. The project itself may remain on Android shared storage.
from private_env import load_application_environment
load_application_environment(BASE_DIR / ".env")


def _env(key: str, default: str | None = None) -> str | None:
    val = os.environ.get(key)
    if val is None or val == "":
        return default
    return val


def _env_int(key: str, default: int) -> int:
    raw = _env(key)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _env_float(key: str, default: float) -> float:
    raw = _env(key)
    if raw is None:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _env_price_usdt(key: str, default: str) -> str:
    """Read a positive USDT catalog price as a lossless decimal string.

    Zero is allowed only for free tiers. Invalid values fail closed rather than
    silently falling back to a legacy NCH amount.
    """
    raw = (_env(key, default) or default).strip()
    try:
        value = Decimal(raw)
    except (InvalidOperation, ValueError):
        raise ValueError(f"{key} must be a finite non-negative USDT decimal")
    if not value.is_finite() or value < 0 or value > Decimal("1000000"):
        raise ValueError(f"{key} must be between 0 and 1000000 USDT")
    return format(value.normalize(), "f") if value else "0"


def _env_bool(key: str, default: bool = False) -> bool:
    raw = _env(key)
    if raw is None:
        return default
    value = raw.strip().lower()
    if value in ("1", "true", "yes", "on"):
        return True
    if value in ("0", "false", "no", "off"):
        return False
    raise ValueError(f"{key} must be an explicit boolean value")


# ── Paths ────────────────────────────────────────────────────────────────
DB_PATH = _env("DB_PATH", str(BASE_DIR / "tempmail.db"))

# ── HTTP ─────────────────────────────────────────────────────────────────
HTTP_HOST = _env("HTTP_HOST", "0.0.0.0")
HTTP_PORT = _env_int("HTTP_PORT", 5000)

# ── SMTP ─────────────────────────────────────────────────────────────────
SMTP_HOST = _env("SMTP_HOST", "0.0.0.0")
# Port 25 needs root/CAP_NET_BIND_SERVICE. On Termux / non-root, use 2525.
SMTP_PORT = _env_int("SMTP_PORT", 25)
SMTP_FALLBACK_PORT = _env_int("SMTP_FALLBACK_PORT", 2525)
MAIL_DOMAIN = _env("MAIL_DOMAIN", "ourdomain.com")
# Alias used across the codebase
DOMAIN = MAIL_DOMAIN

CLEANUP_INTERVAL = _env_int("CLEANUP_INTERVAL", 60)

# ── Payments (PrivateNess / NCH) ─────────────────────────────────────────
# Legacy address is intentionally blank by default. It is used only when an
# operator explicitly sets NCH_XPUB_ENABLED=0 and configures this value.
NCH_PAYMENT_ADDRESS = (_env("NCH_PAYMENT_ADDRESS", "") or "").strip()

# Watch-only BIP44 receiving-address derivation. The xPub itself must be supplied
# through the deployment environment or .env; never commit it to the project.
NCH_XPUB_ENABLED = _env_bool("NCH_XPUB_ENABLED", True)
NCH_ACCOUNT_XPUB = (_env("NCH_ACCOUNT_XPUB", "") or "").strip()
NCH_XPUB_WALLET_ID = (_env("NCH_XPUB_WALLET_ID", "privateness-treasury") or "privateness-treasury").strip()

# Public site origin for absolute Open Graph URLs (optional).
# Example: https://suite.example.com — if empty, built from each request.
PUBLIC_BASE_URL = (_env("PUBLIC_BASE_URL", "") or "").strip().rstrip("/")

def _normalise_node_origin(value: str | None) -> str:
    """Accept a node origin only; never allow userinfo, paths, queries or fragments."""
    raw = (value or "").strip()
    if not raw:
        return ""
    try:
        parsed = urlsplit(raw)
        if (
            parsed.scheme.lower() not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError
        # Accessing .port validates malformed / out-of-range ports.
        port = parsed.port
        host = parsed.hostname.lower()
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        netloc = f"{host}:{port}" if port is not None else host
        return f"{parsed.scheme.lower()}://{netloc}"
    except (TypeError, ValueError) as exc:
        raise ValueError("NCH_NODE_URL must be an http(s) origin without credentials, path, query or fragment") from exc


# Optional preferred PrivateNess Fiber API (remote or local). If unavailable,
# runtime requests fall back to the configured public Explorer JSON APIs.
# No local daemon is required when NCH_NODE_URL is blank or unreachable.
NCH_NODE_URL = _normalise_node_origin(_env("NCH_NODE_URL", ""))
# Legacy genesis-pin compatibility fields. The enforced source-bound runtime
# intentionally does not require or persist a static genesis hash on intents;
# TX, canonical block and head evidence are pinned to one selected source.
NCH_CHAIN_GENESIS_HASH = (_env("NCH_CHAIN_GENESIS_HASH", "") or "").strip().lower()
NCH_CHAIN_EXPECTED_COIN_NAME = (_env("NCH_CHAIN_EXPECTED_COIN_NAME", "") or "").strip().lower()
NCH_CHAIN_EXPECTED_TICKER = (_env("NCH_CHAIN_EXPECTED_TICKER", "") or "").strip().upper()
NCH_CHAIN_EXPECTED_HOURS_TICKER = (_env("NCH_CHAIN_EXPECTED_HOURS_TICKER", "NCH") or "NCH").strip().upper()
# Fiber payment identity is source-bound, not metadata-bound. The configured
# endpoint is authoritative for TX lookup, canonical block inclusion, chain
# head and confirmations. Legacy strict-genesis overrides are deliberately
# ignored: wallet portability must not depend on a static coin name/ticker or
# a genesis hash copied from another Fiber node.
_requested_chain_identity_mode = (_env("NCH_PAYMENT_CHAIN_IDENTITY_MODE", "source-bound") or "source-bound").strip().lower()
if _requested_chain_identity_mode not in {"", "source-bound", "strict-genesis"}:
    print("[PAYMENTS] Unsupported legacy chain-identity override ignored; source-bound Fiber verification is enforced.")
elif _requested_chain_identity_mode == "strict-genesis":
    print("[PAYMENTS] Legacy strict-genesis mode is retired; source-bound Fiber verification is enforced.")
NCH_PAYMENT_CHAIN_IDENTITY_MODE = "source-bound"

# Comma-separated HTTPS Explorer JSON API origins; standard payment source when no node is configured.
_explorer_raw = _env(
    "NESS_EXPLORER_URLS",
    "https://ness-explorer.magnetosphere.net",
) or ""
NESS_EXPLORER_URLS = [u.strip().rstrip("/") for u in _explorer_raw.split(",") if u.strip()]
if not NESS_EXPLORER_URLS:
    NESS_EXPLORER_URLS = ["https://ness-explorer.magnetosphere.net"]

PAYMENT_TX_MAX_AGE_SEC = _env_int("PAYMENT_TX_MAX_AGE_SEC", 30 * 60)  # Normal window; only database-approved xPub late-recovery may bypass
EXPLORER_TIMEOUT_SEC = _env_int("EXPLORER_TIMEOUT_SEC", 12)
# PrivateNess NCH runs on the Skycoin/Fiber Obelisk chain. Settlement requires
# at least one confirmed transaction block, then app.py independently proves
# the TXID is in that canonical block, re-reads the block and chain head, and
# rejects inconsistent or changing chain snapshots. Zero-confirmation / mempool
# settlement is forbidden. Operators may raise the depth for higher-risk use.
PAYMENT_MIN_CONFIRMATIONS = max(1, _env_int("PAYMENT_MIN_CONFIRMATIONS", 1))

# ── HTTP Strict Transport Security (HSTS) ───────────────────────────────
# Emit only for HTTPS, directly or through an explicitly trusted proxy.
HSTS_ENABLED = _env_bool("HSTS_ENABLED", True)
HSTS_MAX_AGE = max(0, _env_int("HSTS_MAX_AGE", 63072000))  # 2 years
HSTS_INCLUDE_SUBDOMAINS = _env_bool("HSTS_INCLUDE_SUBDOMAINS", False)
# Preload is an irreversible operational commitment; opt in explicitly.
HSTS_PRELOAD = _env_bool("HSTS_PRELOAD", False)

# Comma-separated peers allowed to set X-Forwarded-For
_proxies = _env("TRUSTED_PROXIES", "127.0.0.1,::1") or ""
TRUSTED_PROXIES = {p.strip() for p in _proxies.split(",") if p.strip()}

# ── Commercial tiers: USDT catalog anchors, dynamic NCH settlement at checkout ──
TIERS = {
    "free": {
        "id": "free",
        "label": "Discovery",
        "ttl_minutes": 5,
        "max_messages": 3,
        "custom_address": False,
        "custom_mode": None,
        "attachments": False,
        "max_attachment_mb": 0,
        "priority": False,
        "api_access": False,
        "ads": True,
        "price_usdt": "0",
        "price_nch": 0,
        "badge_class": "plan-free",
        "tagline": "Try it. No commitment.",
    },
    "flash": {
        "id": "flash",
        "label": "Flash",
        "ttl_minutes": 30,
        "max_messages": 12,
        "custom_address": False,
        "custom_mode": None,
        "attachments": False,
        "max_attachment_mb": 0,
        "priority": False,
        "api_access": False,
        "ads": False,
        "price_usdt": _env_price_usdt("PRICE_FLASH_USDT", "0.01"),
        "price_nch": 0,
        "badge_class": "plan-flash",
        "tagline": "30 minutes. No ads. More capacity.",
    },
    "session": {
        "id": "session",
        "label": "Session",
        "ttl_minutes": 300,
        "max_messages": 50,
        "custom_address": True,
        "custom_mode": "prefix",
        "attachments": True,
        "max_attachment_mb": 2,
        "priority": False,
        "api_access": False,
        "ads": False,
        "price_usdt": _env_price_usdt("PRICE_SESSION_USDT", "0.04"),
        "price_nch": 0,
        "badge_class": "plan-session",
        "tagline": "5 hours. Prefix personalization. Attachments.",
    },
    "day": {
        "id": "day",
        "label": "Day",
        "ttl_minutes": 1440,
        "max_messages": 150,
        "custom_address": True,
        "custom_mode": "full",
        "attachments": True,
        "max_attachment_mb": 10,
        "priority": False,
        "api_access": False,
        "ads": False,
        "price_usdt": _env_price_usdt("PRICE_DAY_USDT", "0.11"),
        "price_nch": 0,
        "badge_class": "plan-day",
        "tagline": "24 hours. Full custom local-part.",
    },
    "week": {
        "id": "week",
        "label": "Week",
        "ttl_minutes": 10080,
        "max_messages": 750,
        "custom_address": True,
        "custom_mode": "full",
        "attachments": True,
        "max_attachment_mb": 25,
        "priority": True,
        "api_access": False,
        "ads": False,
        "price_usdt": _env_price_usdt("PRICE_WEEK_USDT", "0.38"),
        "price_nch": 0,
        "badge_class": "plan-week",
        "tagline": "7 days. Priority handling.",
    },
    "month": {
        "id": "month",
        "label": "Month",
        "ttl_minutes": 43200,
        "max_messages": 3000,
        "custom_address": True,
        "custom_mode": "full",
        "attachments": True,
        "max_attachment_mb": 50,
        "priority": True,
        "api_access": False,
        "ads": False,
        "price_usdt": _env_price_usdt("PRICE_MONTH_USDT", "1.05"),
        "price_nch": 0,
        "badge_class": "plan-month",
        "tagline": "30 days. Full power.",
    },
}

PAID_PLAN_IDS = [k for k, v in TIERS.items() if Decimal(str(v["price_usdt"])) > 0]

# ── NESS Burn (ephemeral file drops): independent USDT catalog, shared NCH settlement rail ──
BURN_STORAGE_DIR = _env("BURN_STORAGE_DIR", str(BASE_DIR / "burn_data"))
# Persistent brute-force lockout state must live in a writable private data volume.
BURN_UNLOCK_LOCK_PATH = _env("BURN_UNLOCK_LOCK_PATH", str(BASE_DIR / "burn_unlock_locks.json"))

# NESS Burn Public API — separate monthly developer license. The API license
# provides REST access to create/manage Month drops; it is not included in a
# one-off Burn Month drop purchase. A dedicated pepper is mandatory in any
# environment that enables API issuance/authentication.
BURN_API_ENABLED = _env_bool("BURN_API_ENABLED", False)
BURN_API_MONTH_PRICE_USDT = _env_price_usdt("BURN_API_MONTH_PRICE_USDT", "0.59")
# Legacy field retained for old status schemas only; never used for charging.
BURN_API_MONTH_PRICE_NCH = 0
BURN_API_MONTH_DAYS = 30  # Product Month is a fixed 30-day entitlement.
BURN_API_KEY_PEPPER = (_env("BURN_API_KEY_PEPPER", "") or "").strip()
# Dedicated HMAC key for pseudonymous, cross-process API rate-limit buckets.
BURN_API_RATE_LIMIT_PEPPER = (_env("BURN_API_RATE_LIMIT_PEPPER", "") or "").strip()
BURN_API_REQUESTS_PER_MINUTE = max(1, min(600, _env_int("BURN_API_REQUESTS_PER_MINUTE", 60)))
BURN_API_MONTHLY_REQUESTS = max(100, _env_int("BURN_API_MONTHLY_REQUESTS", 30000))
BURN_API_MONTHLY_DROPS = max(1, _env_int("BURN_API_MONTHLY_DROPS", 100))
BURN_API_MONTHLY_BYTES_MB = max(1, _env_int("BURN_API_MONTHLY_BYTES_MB", 102400))
BURN_API_MAX_KEYS = max(1, min(20, _env_int("BURN_API_MAX_KEYS", 5)))
BURN_API_MAX_FILES_PER_DROP = max(1, min(128, _env_int("BURN_API_MAX_FILES_PER_DROP", 64)))
BURN_API_MAX_DROP_MB = max(1, min(51200, _env_int("BURN_API_MAX_DROP_MB", 1984)))

# Paid API platform controls. All optional capabilities are closed by default.
BURN_API_WEBHOOKS_ENABLED = _env_bool("BURN_API_WEBHOOKS_ENABLED", False)
BURN_API_WEBHOOK_ENCRYPTION_KEY = (_env("BURN_API_WEBHOOK_ENCRYPTION_KEY", "") or "").strip()
BURN_API_WEBHOOK_ALLOWED_HOSTS = {
    host.strip().lower().rstrip(".")
    for host in (_env("BURN_API_WEBHOOK_ALLOWED_HOSTS", "") or "").split(",")
    if host.strip()
}
BURN_API_MAX_WEBHOOKS = max(1, min(20, _env_int("BURN_API_MAX_WEBHOOKS", 10)))
BURN_API_WEBHOOK_TIMEOUT_SEC = max(2, min(15, _env_int("BURN_API_WEBHOOK_TIMEOUT_SEC", 5)))
BURN_API_WEBHOOK_MAX_ATTEMPTS = max(1, min(12, _env_int("BURN_API_WEBHOOK_MAX_ATTEMPTS", 8)))
BURN_API_SANDBOX_ENABLED = _env_bool("BURN_API_SANDBOX_ENABLED", False)
BURN_API_SANDBOX_PEPPER = (_env("BURN_API_SANDBOX_PEPPER", "") or "").strip()
BURN_API_SANDBOX_REQUESTS_PER_MINUTE = max(1, min(120, _env_int("BURN_API_SANDBOX_REQUESTS_PER_MINUTE", 20)))
BURN_API_SANDBOX_DROPS_PER_DAY = max(1, min(100, _env_int("BURN_API_SANDBOX_DROPS_PER_DAY", 10)))
BURN_API_SANDBOX_TTL_HOURS = max(1, min(72, _env_int("BURN_API_SANDBOX_TTL_HOURS", 24)))

# Burn pricing is intentionally independent from TempMail.
# All commercial price anchors are USDT; NCH is calculated from XBTS per checkout.
BURN_TIERS = {
    "free": {
        "id": "free",
        "label": "Spark",
        "ttl_minutes": _env_int("BURN_TTL_FREE_MIN", 15),
        "max_files": _env_int("BURN_MAX_FILES_FREE", 2),
        "max_size_mb": _env_int("BURN_MAX_MB_FREE", 20),
        "max_downloads": _env_int("BURN_MAX_DL_FREE", 1),
        "max_audio_seconds": _env_int("BURN_MAX_AUDIO_FREE", 60),
        "max_note_chars": _env_int("BURN_MAX_NOTE_FREE", 1500),
        "burn_after_download": True,
        "password": False,
        "voice_anonymize": True,
        "price_usdt": "0",
        "price_nch": 0,
        "badge_class": "plan-free",
        "tagline": "15 min. Real PDF or photo test.",
    },
    "flash": {
        "id": "flash",
        "label": "Flash",
        "ttl_minutes": _env_int("BURN_TTL_FLASH_MIN", 60),
        "max_files": _env_int("BURN_MAX_FILES_FLASH", 5),
        "max_size_mb": _env_int("BURN_MAX_MB_FLASH", 100),
        "max_downloads": _env_int("BURN_MAX_DL_FLASH", 3),
        "max_audio_seconds": _env_int("BURN_MAX_AUDIO_FLASH", 180),
        "max_note_chars": _env_int("BURN_MAX_NOTE_FLASH", 4000),
        "burn_after_download": False,
        "password": True,
        "voice_anonymize": True,
        "price_usdt": _env_price_usdt("BURN_PRICE_FLASH_USDT", "0.01"),
        "price_nch": 0,
        "badge_class": "plan-flash",
        "tagline": "1 hour. Small confidential pack.",
    },
    "session": {
        "id": "session",
        "label": "Session",
        "ttl_minutes": _env_int("BURN_TTL_SESSION_MIN", 360),
        "max_files": _env_int("BURN_MAX_FILES_SESSION", 0),  # 0 = unlimited
        "max_size_mb": _env_int("BURN_MAX_MB_SESSION", 500),
        "max_downloads": _env_int("BURN_MAX_DL_SESSION", 15),
        "max_audio_seconds": _env_int("BURN_MAX_AUDIO_SESSION", 600),
        "max_note_chars": _env_int("BURN_MAX_NOTE_SESSION", 12000),
        "burn_after_download": False,
        "password": True,
        "voice_anonymize": True,
        "price_usdt": _env_price_usdt("BURN_PRICE_SESSION_USDT", "0.04"),
        "price_nch": 0,
        "badge_class": "plan-session",
        "tagline": "6 hours. Moderate leak session.",
    },
    "day": {
        "id": "day",
        "label": "Day",
        "ttl_minutes": _env_int("BURN_TTL_DAY_MIN", 1440),
        "max_files": _env_int("BURN_MAX_FILES_DAY", 0),
        "max_size_mb": _env_int("BURN_MAX_MB_DAY", 2048),
        "max_downloads": _env_int("BURN_MAX_DL_DAY", 50),
        "max_audio_seconds": _env_int("BURN_MAX_AUDIO_DAY", 1800),
        "max_note_chars": _env_int("BURN_MAX_NOTE_DAY", 40000),
        "burn_after_download": False,
        "password": True,
        "voice_anonymize": True,
        "price_usdt": _env_price_usdt("BURN_PRICE_DAY_USDT", "0.12"),
        "price_nch": 0,
        "badge_class": "plan-day",
        "tagline": "24 hours. Whistleblowing volume.",
    },
    "week": {
        "id": "week",
        "label": "Week",
        "ttl_minutes": _env_int("BURN_TTL_WEEK_MIN", 10080),
        "max_files": _env_int("BURN_MAX_FILES_WEEK", 0),
        "max_size_mb": _env_int("BURN_MAX_MB_WEEK", 10240),
        "max_downloads": _env_int("BURN_MAX_DL_WEEK", 200),
        "max_audio_seconds": _env_int("BURN_MAX_AUDIO_WEEK", 3600),
        "max_note_chars": _env_int("BURN_MAX_NOTE_WEEK", 80000),
        "burn_after_download": False,
        "password": True,
        "voice_anonymize": True,
        "price_usdt": _env_price_usdt("BURN_PRICE_WEEK_USDT", "0.41"),
        "price_nch": 0,
        "badge_class": "plan-week",
        "tagline": "7 days. Long-form investigation.",
    },
    "month": {
        "id": "month",
        "label": "Month",
        "ttl_minutes": _env_int("BURN_TTL_MONTH_MIN", 43200),
        "max_files": _env_int("BURN_MAX_FILES_MONTH", 0),
        "max_size_mb": _env_int("BURN_MAX_MB_MONTH", 51200),
        "max_downloads": _env_int("BURN_MAX_DL_MONTH", 1000),
        "max_audio_seconds": _env_int("BURN_MAX_AUDIO_MONTH", 7200),
        "max_note_chars": _env_int("BURN_MAX_NOTE_MONTH", 120000),
        "burn_after_download": False,
        "password": True,
        "voice_anonymize": True,
        "price_usdt": _env_price_usdt("BURN_PRICE_MONTH_USDT", "1.17"),
        "price_nch": 0,
        "badge_class": "plan-month",
        "tagline": "30 days. Collective drop box.",
    },
}

# ── NESS Storage (private objects, local encrypted blobs; IPFS backend later) ──
STORAGE_DIR = _env("STORAGE_DIR", str(BASE_DIR / "storage_data"))
STORAGE_TIERS = {
    # max_objects: 0 = unlimited (quota is max_size_mb only)
    "spark": {
        "id": "spark",
        "label": "Spark",
        "ttl_minutes": _env_int("STORAGE_TTL_SPARK_MIN", 1440),  # 24h starter
        "max_objects": _env_int("STORAGE_MAX_OBJECTS_SPARK", 0),
        "max_size_mb": _env_int("STORAGE_MAX_MB_SPARK", 100),
        "max_downloads": 0,
        "password": False,
        "price_usdt": _env_price_usdt("STORAGE_PRICE_SPARK_USDT", "0"),
        "price_nch": 0,
        "badge_class": "plan-free",
        "tagline": "24 hours · 100 MB starter vault.",
    },
    "flash": {
        "id": "flash",
        "label": "Flash",
        "ttl_minutes": _env_int("STORAGE_TTL_FLASH_MIN", 10080),  # 7 days
        "max_objects": _env_int("STORAGE_MAX_OBJECTS_FLASH", 0),
        "max_size_mb": _env_int("STORAGE_MAX_MB_FLASH", 5120),  # 5 GB
        "max_downloads": 0,
        "password": False,
        "price_usdt": _env_price_usdt("STORAGE_PRICE_FLASH_USDT", "0.01"),
        "price_nch": 0,
        "badge_class": "plan-flash",
        "tagline": "7 days · 5 GB travel vault.",
    },
    "day": {
        "id": "day",
        "label": "Short",
        "ttl_minutes": _env_int("STORAGE_TTL_DAY_MIN", 43200),  # 30 days
        "max_objects": _env_int("STORAGE_MAX_OBJECTS_DAY", 0),
        "max_size_mb": _env_int("STORAGE_MAX_MB_DAY", 20480),  # 20 GB
        "max_downloads": 0,
        "password": False,
        "price_usdt": _env_price_usdt("STORAGE_PRICE_DAY_USDT", "0.05"),
        "price_nch": 0,
        "badge_class": "plan-day",
        "tagline": "30 days · 20 GB project backup.",
    },
    "week": {
        "id": "week",
        "label": "Medium",
        "ttl_minutes": _env_int("STORAGE_TTL_WEEK_MIN", 129600),  # 90 days
        "max_objects": _env_int("STORAGE_MAX_OBJECTS_WEEK", 0),
        "max_size_mb": _env_int("STORAGE_MAX_MB_WEEK", 102400),  # 100 GB
        "max_downloads": 0,
        "password": False,
        "price_usdt": _env_price_usdt("STORAGE_PRICE_WEEK_USDT", "0.19"),
        "price_nch": 0,
        "badge_class": "plan-week",
        "tagline": "90 days · 100 GB personal vault.",
    },
    "month": {
        "id": "month",
        "label": "Long",
        "ttl_minutes": _env_int("STORAGE_TTL_MONTH_MIN", 525600),  # 365 days
        "max_objects": _env_int("STORAGE_MAX_OBJECTS_MONTH", 0),
        "max_size_mb": _env_int("STORAGE_MAX_MB_MONTH", 512000),  # 500 GB
        "max_downloads": 0,
        "password": False,
        "price_usdt": _env_price_usdt("STORAGE_PRICE_MONTH_USDT", "0.56"),
        "price_nch": 0,
        "badge_class": "plan-month",
        "tagline": "1 year · 500 GB annual vault.",
    },
}

# Storage backend: "local" (default) or "ipfs" (HTTP API to Kubo / PrivateNess gateway)
STORAGE_BACKEND = _env("STORAGE_BACKEND", "local").strip().lower()
STORAGE_IPFS_API = _env("STORAGE_IPFS_API", "").rstrip("/")  # e.g. http://127.0.0.1:5001
STORAGE_IPFS_GATEWAY = _env("STORAGE_IPFS_GATEWAY", "").rstrip("/")  # e.g. http://127.0.0.1:8080
STORAGE_IPFS_TIMEOUT = _env_int("STORAGE_IPFS_TIMEOUT", 30)


# ── NESS Wormhole (client-side tools, paid access license) ──────────────
# Price 0 = free (no NCH). TTL is access window after successful payment.
WORMHOLE_TOOLS = {
    "dpo": {
        "id": "dpo",
        "label": "EmerDPO possession",
        "price_usdt": _env_price_usdt("WORMHOLE_DPO_PRICE_USDT", "0.16"),
        "price_nch": 0,
        "ttl_minutes": _env_int("WORMHOLE_DPO_TTL_MIN", 10080),  # 7 days
        "tagline": "Issue QR lots · claim gates · command text only",
    },
    "offline": {
        "id": "offline",
        "label": "Offline sealed pair",
        "price_usdt": _env_price_usdt("WORMHOLE_OFFLINE_PRICE_USDT", "0.16"),
        "price_nch": 0,
        "ttl_minutes": _env_int("WORMHOLE_OFFLINE_TTL_MIN", 10080),
        "tagline": "AES-256-GCM · two carriers · fully offline",
    },
}


# ── EmerSSH / Emercoin NVS (optional — SSH Access product) ───────────────
# When unset, activation stays local-pending and UI shows "RPC not configured".
EMERCOIN_RPC_URL = (_env("EMERCOIN_RPC_URL", "") or "").strip()
EMERCOIN_RPC_USER = (_env("EMERCOIN_RPC_USER", "") or "").strip()
EMERCOIN_RPC_PASS = (_env("EMERCOIN_RPC_PASS", "") or "").strip()
EMERCOIN_NVS_DAYS = _env_int("EMERCOIN_NVS_DAYS", 365)
SSH_ALLOW_LOCAL_ACTIVATE = (_env("SSH_ALLOW_LOCAL_ACTIVATE", "0") or "0").strip() in ("1", "true", "yes")

# ── EmerSSH commercial tiers (USDT catalog; live NCH checkout) ──────────
# Free: always available, capped keys. Paid: license TTL + higher key caps.
SSH_TIERS = {
    "free": {
        "id": "free",
        "label": "Spark",
        "price_usdt": "0",
        "price_nch": 0,
        "max_keys": _env_int("SSH_MAX_KEYS_FREE", 1),
        "ttl_minutes": 0,
        "hint": "1 key · free forever",
    },
    "flash": {
        "id": "flash",
        "label": "Flash",
        "price_usdt": _env_price_usdt("SSH_PRICE_FLASH_USDT", "0.01"),
        "price_nch": 0,
        "max_keys": _env_int("SSH_MAX_KEYS_FLASH", 3),
        "ttl_minutes": _env_int("SSH_TTL_FLASH_MIN", 10080),  # 7 days
        "hint": "3 keys · 7 days",
    },
    "day": {
        "id": "day",
        "label": "Day",
        "price_usdt": _env_price_usdt("SSH_PRICE_DAY_USDT", "0.02"),
        "price_nch": 0,
        "max_keys": _env_int("SSH_MAX_KEYS_DAY", 8),
        "ttl_minutes": _env_int("SSH_TTL_DAY_MIN", 43200),  # 30 days
        "hint": "8 keys · 30 days",
    },
    "week": {
        "id": "week",
        "label": "Week",
        "price_usdt": _env_price_usdt("SSH_PRICE_WEEK_USDT", "0.06"),
        "price_nch": 0,
        "max_keys": _env_int("SSH_MAX_KEYS_WEEK", 20),
        "ttl_minutes": _env_int("SSH_TTL_WEEK_MIN", 129600),  # 90 days
        "hint": "20 keys · 90 days",
    },
    "month": {
        "id": "month",
        "label": "Month",
        "price_usdt": _env_price_usdt("SSH_PRICE_MONTH_USDT", "0.14"),
        "price_nch": 0,
        "max_keys": _env_int("SSH_MAX_KEYS_MONTH", 50),
        "ttl_minutes": _env_int("SSH_TTL_MONTH_MIN", 525600),  # 365 days
        "hint": "50 keys · 1 year",
    },
}
# Legacy single-cap still honored as absolute ceiling across tiers
SSH_MAX_KEYS_PER_DEVICE = _env_int("SSH_MAX_KEYS_PER_DEVICE", 50)
