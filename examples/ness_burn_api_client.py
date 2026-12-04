#!/usr/bin/env python3
"""Minimal streaming NESS Burn API client (Python 3.10+).

Set NESS_BURN_API_KEY in the environment. This example encrypts a local file
before upload and keeps the link key out of the HTTP request and server logs.
Requires: cryptography
"""
from __future__ import annotations

import argparse
import base64
import http.client
import json
import os
import re
import secrets
import ssl
import sys
import tempfile
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

CHUNK_SIZE = 1024 * 1024


def b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def origin_parts(value: str):
    parsed = urlsplit(value)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
            or parsed.path not in ("", "/") or parsed.query or parsed.fragment):
        raise ValueError("--base-url must be an HTTPS origin only, e.g. https://burn.example.net")
    return parsed.hostname, parsed.port or 443


def encrypt_file(source: Path, destination: Path) -> tuple[dict, str]:
    """Stream AES-256-GCM encryption as IV || ciphertext || tag (Burn format)."""
    dek = secrets.token_bytes(32)
    file_iv = secrets.token_bytes(12)
    encryptor = Cipher(algorithms.AES(dek), modes.GCM(file_iv)).encryptor()
    with source.open("rb") as plain, destination.open("xb") as encrypted:
        encrypted.write(file_iv)
        while True:
            block = plain.read(CHUNK_SIZE)
            if not block:
                break
            encrypted.write(encryptor.update(block))
        encrypted.write(encryptor.finalize())
        encrypted.write(encryptor.tag)
        encrypted.flush()
        os.fsync(encrypted.fileno())

    # The DEK is wrapped by a random link key. Only the browser recipient link
    # fragment receives this key; it is never included in the API request.
    link_key = secrets.token_bytes(32)
    wrap_iv = secrets.token_bytes(12)
    wrapped_dek = AESGCM(link_key).encrypt(wrap_iv, dek, None)
    envelope = {
        "v": 1,
        "alg": "AES-GCM-256",
        "wrap": {"mode": "link", "iv": b64(wrap_iv), "ct": b64(wrapped_dek)},
    }
    return envelope, b64url(link_key)


def _send_file(host: str, port: int, api_key: str, encrypted_path: Path,
               envelope: dict, filename: str, idempotency_key: str) -> dict:
    boundary = "nessburn-" + secrets.token_hex(18)
    safe_name = re.sub(r"[^A-Za-z0-9._ ()-]", "_", Path(filename).name)[:160] or "encrypted.bin"
    fields = {
        "enc_meta": json.dumps(envelope, separators=(",", ":")),
        "allow_view": "1",
        "allow_download": "1",
        "burn_after": "0",
    }
    prefix = bytearray()
    for name, value in fields.items():
        prefix.extend((f"--{boundary}\r\n"
                       f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
                       f"{value}\r\n").encode("utf-8"))
    prefix.extend((f"--{boundary}\r\n"
                   f'Content-Disposition: form-data; name="files"; filename="{safe_name}"\r\n'
                   "Content-Type: application/octet-stream\r\n\r\n").encode("ascii"))
    suffix = f"\r\n--{boundary}--\r\n".encode("ascii")
    content_length = len(prefix) + encrypted_path.stat().st_size + len(suffix)
    last_error = None
    # A request may have committed even when a reverse proxy drops the response.
    # Retries reuse the exact ciphertext, envelope and Idempotency-Key.
    for attempt in range(3):
        conn = http.client.HTTPSConnection(host, port, context=ssl.create_default_context(), timeout=120)
        try:
            conn.putrequest("POST", "/api/v1/burn/drops")
            conn.putheader("Authorization", "Bearer " + api_key)
            conn.putheader("Idempotency-Key", idempotency_key)
            conn.putheader("Accept", "application/json")
            conn.putheader("Content-Type", "multipart/form-data; boundary=" + boundary)
            conn.putheader("Content-Length", str(content_length))
            conn.putheader("Connection", "close")
            conn.endheaders()
            conn.send(prefix)
            with encrypted_path.open("rb") as stream:
                while True:
                    chunk = stream.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    conn.send(chunk)
            conn.send(suffix)
            response = conn.getresponse()
            raw = response.read(2 * 1024 * 1024)
            try:
                data = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                if 500 <= response.status < 600 and attempt < 2:
                    last_error = RuntimeError(f"temporary upstream HTTP {response.status}")
                    time.sleep(0.25 * (attempt + 1))
                    continue
                raise RuntimeError(f"API returned HTTP {response.status} with a non-JSON response")
            if 500 <= response.status < 600 and attempt < 2:
                last_error = RuntimeError(f"temporary API HTTP {response.status}: {data.get('error', 'server_error')}")
                time.sleep(0.25 * (attempt + 1))
                continue
            if response.status < 200 or response.status >= 300 or not data.get("success"):
                raise RuntimeError(f"API rejected upload (HTTP {response.status}): {data.get('error', 'unknown_error')}")
            return data
        except (OSError, http.client.HTTPException) as exc:
            last_error = exc
            if attempt >= 2:
                raise RuntimeError(
                    "Upload outcome is uncertain after bounded retries. Check the license's drop list "
                    "before starting a new upload; do not blindly resend with a new idempotency key."
                ) from exc
            time.sleep(0.25 * (attempt + 1))
        finally:
            conn.close()
    raise RuntimeError("Upload failed after bounded retries") from last_error


def _json_call(host: str, port: int, api_key: str, method: str, path: str) -> dict:
    conn = http.client.HTTPSConnection(host, port, context=ssl.create_default_context(), timeout=30)
    try:
        conn.request(method, path, headers={"Authorization": "Bearer " + api_key, "Accept": "application/json"})
        response = conn.getresponse()
        raw = response.read(1024 * 1024)
        data = json.loads(raw.decode("utf-8"))
        if response.status < 200 or response.status >= 300 or not data.get("success"):
            raise RuntimeError(f"API request failed (HTTP {response.status}): {data.get('error', 'unknown_error')}")
        return data
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True, help="HTTPS origin only, without a path")
    sub = parser.add_subparsers(dest="command", required=True)
    upload = sub.add_parser("upload", help="Encrypt and publish one file as a Month drop")
    upload.add_argument("file", type=Path)
    sub.add_parser("status", help="Read API subscription usage")
    args = parser.parse_args()
    api_key = os.environ.get("NESS_BURN_API_KEY", "").strip()
    if not api_key:
        print("NESS_BURN_API_KEY is required in the environment; never pass the key on the command line.", file=sys.stderr)
        return 2
    try:
        host, port = origin_parts(args.base_url)
        if args.command == "status":
            result = _json_call(host, port, api_key, "GET", "/api/v1/burn/status")
            print(json.dumps(result, indent=2))
            return 0
        if not args.file.is_file() or args.file.is_symlink() or args.file.stat().st_size <= 0:
            raise ValueError("file must be a non-empty regular, non-symlink file")
        with tempfile.TemporaryDirectory(prefix="ness-burn-api-") as temporary:
            encrypted_path = Path(temporary) / "payload.bin"
            envelope, link_key = encrypt_file(args.file, encrypted_path)
            idempotency_key = uuid.uuid4().hex
            result = _send_file(host, port, api_key, encrypted_path, envelope, args.file.name, idempotency_key)
            share_url = args.base_url.rstrip("/") + result["share_path"] + "#k=" + link_key
            print("Drop created. Keep the share URL private; its fragment contains the decryption key:")
            print(share_url)
        return 0
    except (OSError, ValueError, RuntimeError, http.client.HTTPException) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
