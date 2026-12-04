#!/usr/bin/env python3
"""Operator-only Web Push readiness check; never prints key material."""
from __future__ import annotations

import argparse
import importlib
import importlib.metadata
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _check_imports() -> int:
    try:
        module = importlib.import_module("pywebpush")
        sender = getattr(module, "webpush", None)
        if not callable(sender):
            print("pywebpush import succeeded, but the synchronous sender is unavailable.")
            return 1
        try:
            version = importlib.metadata.version("pywebpush")
        except importlib.metadata.PackageNotFoundError:
            version = "unknown"
        print(f"pywebpush: IMPORT OK ({version})")
        print("Synchronous Web Push sender and its import dependencies are available.")
        return 0
    except Exception as exc:
        missing = getattr(exc, "name", None)
        print("pywebpush: IMPORT FAILED")
        print("Missing dependency: " + str(missing or type(exc).__name__))
        return 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Check NESS Web Push runtime without revealing secrets.")
    parser.add_argument("--imports-only", action="store_true", help="verify pywebpush and import dependencies without reading VAPID configuration")
    args = parser.parse_args()
    if args.imports_only:
        return _check_imports()

    try:
        from private_env import load_application_environment
        load_application_environment(ROOT / ".env")
    except Exception:
        # Runtime checker reports the resulting readiness state without
        # exposing private values or preventing unrelated commands.
        pass

    try:
        from webpush_runtime import webpush_runtime_status
        status = webpush_runtime_status()
    except Exception as exc:
        print("Web Push runtime check failed: " + type(exc).__name__)
        return 2

    if not status.get("enabled"):
        print("Web Push: DISABLED (no background worker will be started).")
        return 0
    if status.get("ready"):
        print("Web Push: READY (sender package, VAPID pair and storage key validated).")
        policy = status.get("permission_policy")
        if policy == "android_app_private_sandbox":
            print("Private-key isolation: Android Termux app-private sandbox verified.")
        else:
            print("Private-key isolation: POSIX owner-only permissions verified.")
        print("VoIP call alerts can be dispatched when a browser subscription is registered.")
        return 0

    reason = str(status.get("reason") or "not_ready")
    print("Web Push: NOT READY.")
    if reason.startswith("dependency_missing:"):
        missing = reason.split(":", 1)[1]
        print("Missing runtime dependency: " + missing)
        print("Termux install profile: python -m pip install -r requirements-webpush-termux.txt")
    elif reason == "configuration_incomplete":
        print("Run the operator wizard: python scripts/setup_webpush.py --interactive")
        print("It generates protected VAPID/storage keys, updates .env and enables the shared transport.")
    elif reason == "private_env_invalid":
        print("The protected NESS secrets file is missing or not stored in a private directory.")
        print("Run: python scripts/setup_webpush.py --interactive")
    elif reason == "private_key_permissions_invalid":
        print("The VAPID key must be owner-only on POSIX, or stored inside Termux's private app home on Android.")
        print("Do not store the VAPID private key under /sdcard or /storage/emulated/0.")
        print("Rerun: python scripts/setup_webpush.py --interactive")
    else:
        print("Operator action required: review the VAPID keypair, file permissions and storage key.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
