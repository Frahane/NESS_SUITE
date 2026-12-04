#!/usr/bin/env python3
"""Minimal standard-library client for the isolated NESS Burn API sandbox.

Sandbox drops are synthetic metadata records. This client does not upload files,
create paid Month drops, or submit/verify NCH payments.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request

BASE_URL = os.environ.get("NESS_BURN_API_BASE_URL", "https://ness.example.com").rstrip("/")
SANDBOX_KEY = os.environ.get("NESS_BURN_SANDBOX_KEY", "").strip()


def call(path: str, *, method: str = "GET", payload: dict | None = None, key: str | None = None) -> dict:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Accept": "application/json"}
    credential = key or SANDBOX_KEY
    if credential:
        headers["Authorization"] = "Bearer " + credential
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(BASE_URL + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            result = json.loads(response.read(1024 * 1024).decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read(64 * 1024)
        raise RuntimeError(f"Sandbox API returned HTTP {exc.code}: {raw.decode('utf-8', 'replace')}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError("Unable to reach NESS Burn sandbox") from exc
    if not isinstance(result, dict):
        raise RuntimeError("Invalid sandbox response")
    return result


def main() -> None:
    global SANDBOX_KEY
    if len(sys.argv) > 1 and sys.argv[1] == "new-session":
        session = call("/api/v1/burn/sandbox/session", method="POST", payload={})
        SANDBOX_KEY = session["api_key"]
        print("Sandbox key (shown once):", SANDBOX_KEY)
        print("Expires:", session["expires_at"])
        print("Store this key in a secret manager; never commit it.")
        return
    if not SANDBOX_KEY:
        raise SystemExit("Set NESS_BURN_SANDBOX_KEY or run: python examples/ness_burn_sandbox_client.py new-session")
    if len(sys.argv) > 1 and sys.argv[1] == "revoke":
        result = call("/api/v1/burn/sandbox/session", method="DELETE")
        SANDBOX_KEY = ""
        print("Sandbox key revoked; synthetic drops invalidated.")
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return
    if len(sys.argv) > 1 and sys.argv[1] == "create-drop":
        result = call("/api/v1/burn/sandbox/drops", method="POST", payload={
            "filename": "integration-test.txt",
            "size_bytes": 1024,
            "content_type": "text/plain",
        })
    elif len(sys.argv) > 1 and sys.argv[1] == "status":
        result = call("/api/v1/burn/sandbox/status")
    else:
        result = call("/api/v1/burn/sandbox/drops")
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
