#!/usr/bin/env python3
"""Provision shared NESS Suite / NESS Voice browser Web Push in .env.

Safe, idempotent operator wizard. Generates VAPID material only when no
existing key material is configured; it never silently rotates credentials.
The private PEM is stored outside the project tree by default.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import secrets
import stat
import sys
import tempfile
from pathlib import Path
from typing import Mapping

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from private_env import read_private_env  # noqa: E402

MANAGED_KEYS = (
    "NESS_VOIP_WEB_PUSH_ENABLED",
    "NESS_VOIP_VAPID_PUBLIC_KEY",
    "NESS_VOIP_VAPID_PRIVATE_KEY",
    "NESS_VOIP_VAPID_SUBJECT",
    "NESS_VOIP_PUSH_STORAGE_KEY",
)
MATERIAL_KEYS = (
    "NESS_VOIP_VAPID_PUBLIC_KEY",
    "NESS_VOIP_VAPID_PRIVATE_KEY",
    "NESS_VOIP_PUSH_STORAGE_KEY",
)
_KEY_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=")


def _b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _validate_subject(value: str) -> str:
    subject = str(value or "").strip()
    if not subject.startswith("mailto:"):
        raise ValueError("Use a VAPID subject in mailto:address@example.com format.")
    address = subject[7:]
    if (not address or len(address) > 254 or "@" not in address or
            any(ch.isspace() for ch in address) or address.endswith(".invalid") or
            "\r" in subject or "\n" in subject):
        raise ValueError("The VAPID mailto contact must be a real operator email address.")
    return subject


def _read_dotenv(path: Path) -> tuple[str, dict[str, str]]:
    if path.is_symlink():
        raise RuntimeError("Refusing to modify a symbolic-link .env file.")
    if not path.is_file():
        raise RuntimeError(f"{path} does not exist. Copy .env.example to .env first.")
    try:
        from dotenv import dotenv_values
    except Exception as exc:
        raise RuntimeError("python-dotenv is required to safely read .env.") from exc
    text = path.read_text(encoding="utf-8")
    values = {key: str(value or "") for key, value in dotenv_values(path).items() if key}
    return text, values


def _dotenv_value(value: str) -> str:
    # JSON double-quoted strings use the same escapes dotenv understands.
    return json.dumps(str(value), ensure_ascii=False)


def _atomic_update_dotenv(path: Path, original: str, updates: Mapping[str, str],
                          remove_keys: set[str] | None = None) -> None:
    remove = set(remove_keys or ())
    lines = original.splitlines(keepends=True)
    seen: set[str] = set()
    out: list[str] = []
    for line in lines:
        match = _KEY_RE.match(line.rstrip("\r\n"))
        if match:
            key = match.group(1)
            if key in remove:
                continue
            if key in updates:
                if key not in seen:
                    ending = "\r\n" if line.endswith("\r\n") else "\n" if line.endswith("\n") else ""
                    out.append(f"{key}={_dotenv_value(updates[key])}{ending}")
                    seen.add(key)
                continue
        out.append(line)
    if out and not out[-1].endswith(("\n", "\r")):
        out[-1] += "\n"
    for key, value in updates.items():
        if key not in seen:
            out.append(f"{key}={_dotenv_value(value)}\n")

    _atomic_write_text(path, "".join(out), 0o600)


def _atomic_write_text(path: Path, content: str, mode: int = 0o600) -> None:
    parent = path.parent
    parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(parent, 0o700)
    except OSError:
        pass
    if path.is_symlink():
        raise RuntimeError(f"Refusing to write symbolic-link file: {path}")
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(parent))
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
        os.chmod(path, mode)
        try:
            dir_fd = os.open(parent, os.O_RDONLY)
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


def _environment_override_conflicts(updates: Mapping[str, str]) -> list[str]:
    conflicts = []
    for key, wanted in updates.items():
        inherited = os.environ.get(key)
        if inherited is not None and inherited != wanted:
            conflicts.append(key)
    return conflicts


def _write_private_key(path: Path, pem: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    if path.exists() or path.is_symlink():
        raise RuntimeError(f"Private key already exists at {path}; refusing to overwrite or rotate it.")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(path, flags, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(pem)
            handle.flush()
            os.fsync(handle.fileno())
    except Exception:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    os.chmod(path, 0o600)


def _existing_configuration(values: Mapping[str, str]) -> bool:
    return any(str(values.get(key, "") or "").strip() for key in MATERIAL_KEYS)


def _verify_vapid_pair(private_path: Path, public_value: str) -> None:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    try:
        public_raw = base64.urlsafe_b64decode(public_value + "=" * (-len(public_value) % 4))
    except Exception:
        public_raw = b""
    if len(public_raw) != 65 or public_raw[:1] != b"\x04":
        public_raw = None
    if not public_raw:
        raise RuntimeError("The configured VAPID public key is invalid.")
    if private_path.is_symlink() or not private_path.is_file():
        raise RuntimeError("The configured VAPID private-key file is missing or unsafe.")
    private = serialization.load_pem_private_key(private_path.read_bytes(), password=None)
    if not isinstance(private, ec.EllipticCurvePrivateKey) or not isinstance(private.curve, ec.SECP256R1):
        raise RuntimeError("The configured VAPID private key is not P-256.")
    numbers = private.public_key().public_numbers()
    derived = b"\x04" + numbers.x.to_bytes(32, "big") + numbers.y.to_bytes(32, "big")
    import hmac
    if not hmac.compare_digest(derived, public_raw):
        raise RuntimeError("The configured VAPID public/private keypair does not match.")


def configure(dotenv_path: Path, subject: str, private_dir: Path) -> dict[str, str]:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    original, values = _read_dotenv(dotenv_path)
    private_dir = private_dir.expanduser().absolute()
    secrets_file_value = str(values.get("NESS_PRIVATE_ENV_FILE", "") or "").strip()
    secrets_file = Path(secrets_file_value).expanduser() if secrets_file_value else private_dir / "ness-suite-secrets.env"
    if not secrets_file.is_absolute():
        raise RuntimeError("NESS_PRIVATE_ENV_FILE must be an absolute path outside the project tree.")
    if secrets_file.is_symlink():
        raise RuntimeError("Refusing to use a symbolic-link private secrets file.")
    secret_values: dict[str, str] = {}
    if secrets_file.exists():
        secret_values = read_private_env(str(secrets_file), environ=os.environ)

    # Backward compatibility: secrets may still be present in the project .env.
    old_private = str(values.get("NESS_VOIP_VAPID_PRIVATE_KEY", "") or "").strip()
    old_storage = str(values.get("NESS_VOIP_PUSH_STORAGE_KEY", "") or "").strip()
    existing_private = str(secret_values.get("NESS_VOIP_VAPID_PRIVATE_KEY") or old_private).strip()
    existing_storage = str(secret_values.get("NESS_VOIP_PUSH_STORAGE_KEY") or old_storage).strip()
    public = str(values.get("NESS_VOIP_VAPID_PUBLIC_KEY", "") or "").strip()
    effective_subject = subject or str(values.get("NESS_VOIP_VAPID_SUBJECT", "") or "").strip()
    if effective_subject:
        _validate_subject(effective_subject)

    # Fail before writing secrets if the sender stack is unavailable.
    import importlib
    sender_module = importlib.import_module("pywebpush")
    if not callable(getattr(sender_module, "webpush", None)):
        raise RuntimeError("pywebpush is installed but its synchronous sender is unavailable.")

    if any((public, existing_private, existing_storage)):
        if not all((public, existing_private, existing_storage, effective_subject)):
            raise RuntimeError("A partial Web Push key configuration already exists. Nothing was changed.")
        private_source = Path(existing_private).expanduser()
        if private_source.is_symlink() or not private_source.is_file():
            raise RuntimeError("The configured VAPID private-key file is missing or unsafe.")
        _verify_vapid_pair(private_source, public)
        # Keep the source project untouched; place only the sensitive PEM in
        # Termux app-private storage / VPS private data directory.
        private_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(private_dir, 0o700)
        except OSError:
            pass
        target_private = private_dir / "ness-voice-vapid-private.pem"
        if private_source.resolve() != target_private.resolve():
            if target_private.exists() or target_private.is_symlink():
                _verify_vapid_pair(target_private, public)
            else:
                _write_private_key(target_private, private_source.read_bytes())
        else:
            try:
                os.chmod(target_private.parent, 0o700)
                os.chmod(target_private, 0o600)
            except OSError:
                pass
        _verify_vapid_pair(target_private, public)
        private_path = target_private
        storage = existing_storage
    else:
        if not effective_subject:
            raise ValueError("A real operator mailto contact is required for first-time setup.")
        private_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(private_dir, 0o700)
        except OSError:
            pass
        private_path = private_dir / "ness-voice-vapid-private.pem"
        if private_path.exists() or private_path.is_symlink():
            raise RuntimeError(f"An unregistered private key already exists at {private_path}; refusing to overwrite it.")
        private = ec.generate_private_key(ec.SECP256R1())
        pem = private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
        numbers = private.public_key().public_numbers()
        public_raw = b"\x04" + numbers.x.to_bytes(32, "big") + numbers.y.to_bytes(32, "big")
        public = _b64u(public_raw)
        _write_private_key(private_path, pem)
        storage = _b64u(secrets.token_bytes(32))

    secrets_content = (
        f"NESS_VOIP_VAPID_PRIVATE_KEY={_dotenv_value(str(private_path))}\n"
        f"NESS_VOIP_PUSH_STORAGE_KEY={_dotenv_value(storage)}\n"
    )
    _atomic_write_text(secrets_file, secrets_content, 0o600)

    public_updates = {
        "NESS_PRIVATE_ENV_FILE": str(secrets_file),
        "NESS_VOIP_WEB_PUSH_ENABLED": "1",
        "NESS_VOIP_VAPID_PUBLIC_KEY": public,
        "NESS_VOIP_VAPID_SUBJECT": effective_subject,
    }
    conflicts = _environment_override_conflicts(public_updates)
    if conflicts:
        raise RuntimeError("Conflicting process-level overrides exist for: " + ", ".join(conflicts) + ". Remove or align them before configuring .env.")
    _atomic_update_dotenv(
        dotenv_path, original, public_updates,
        remove_keys={"NESS_VOIP_VAPID_PRIVATE_KEY", "NESS_VOIP_PUSH_STORAGE_KEY"},
    )

    # Runtime qualification uses the same merged values that the application
    # will load: shared project .env plus protected private secrets file.
    from webpush_runtime import webpush_runtime_status
    status_environment = dict(os.environ)
    status_environment.update(public_updates)
    status_environment.update({
        "NESS_VOIP_VAPID_PRIVATE_KEY": str(private_path),
        "NESS_VOIP_PUSH_STORAGE_KEY": storage,
        "HOME": os.environ.get("HOME", str(Path.home())),
    })
    status = webpush_runtime_status(status_environment)
    if not status.get("ready"):
        raise RuntimeError("Web Push configuration was written but runtime qualification failed: " + str(status.get("reason", "not_ready")))
    return {
        "dotenv": str(dotenv_path.resolve()),
        "private_env_file": str(secrets_file.resolve()),
        "private_key_path": str(private_path),
        "subject": effective_subject,
        "permission_policy": str(status.get("permission_policy", "posix_owner_only")),
        "state": "ready",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Safely configure shared NESS Suite and NESS Voice browser Web Push.")
    parser.add_argument("--dotenv", type=Path, default=ROOT / ".env", help="dotenv file to update (default: project .env)")
    parser.add_argument("--subject", default="", help="operator VAPID subject, e.g. mailto:ops@example.com")
    parser.add_argument("--interactive", action="store_true", help="prompt for operator contact when first provisioning")
    parser.add_argument("--private-key-dir", type=Path, default=Path.home() / ".config" / "ness-suite" / "secrets",
                        help="protected directory outside the project for the VAPID private key")
    args = parser.parse_args()

    subject = args.subject.strip()
    if args.interactive and not subject:
        try:
            if args.dotenv.is_file():
                _, existing = _read_dotenv(args.dotenv.expanduser().resolve())
                existing_subject = str(existing.get("NESS_VOIP_VAPID_SUBJECT", "") or "").strip()
            else:
                existing_subject = ""
            if existing_subject and not existing_subject.endswith(".invalid"):
                subject = existing_subject
            else:
                email = input("Operator contact email (used only as VAPID subject): ").strip()
                subject = "mailto:" + email if email else ""
        except (EOFError, KeyboardInterrupt):
            print("Setup cancelled. No changes were made.", file=sys.stderr)
            return 2
    try:
        result = configure(args.dotenv.expanduser().resolve(), subject, args.private_key_dir)
    except Exception as exc:
        print("Web Push setup not completed: " + str(exc), file=sys.stderr)
        return 1
    print("Web Push operator configuration: READY")
    print("Dotenv: " + result["dotenv"])
    print("Protected secrets file: " + result["private_env_file"])
    print("VAPID private key: " + result["private_key_path"])
    print("VAPID subject: " + result["subject"])
    if result["permission_policy"] == "android_app_private_sandbox":
        print("Private-key isolation: Android Termux app-private sandbox verified.")
    else:
        print("Private-key isolation: POSIX owner-only permissions verified.")
    print("Browser Web Push and NESS Voice call-alert transport are enabled in .env.")
    print("Restart the NESS Suite process so the running server loads the new environment.")
    print("Keep the protected secrets file, VAPID private key and database backed up securely; never include secret files in a project archive.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
