"""Central, secret-safe readiness checks for browser Web Push transports.

No outbound request is made here. A transport is ready only when the optional
sender package imports successfully (including its runtime dependencies), the
operator explicitly enables it, the VAPID P-256 keypair matches, and the
subscription-encryption key is valid.
"""
from __future__ import annotations

import base64
import importlib
import os
import re
import stat
from pathlib import Path
import os
from typing import Mapping

_B64URL = re.compile(r"^[A-Za-z0-9_-]{43}$")
_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


def _decode_32(value: str) -> bytes | None:
    text = str(value or "").strip()
    if not _B64URL.fullmatch(text):
        return None
    try:
        raw = base64.urlsafe_b64decode(text + "=")
        if len(raw) != 32 or base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=") != text:
            return None
        return raw
    except Exception:
        return None


def _public_key_bytes(value: str) -> bytes | None:
    text = str(value or "").strip()
    if not text or not re.fullmatch(r"[A-Za-z0-9_-]+", text):
        return None
    try:
        raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
        if len(raw) == 65 and raw[0] == 4:
            return raw
    except Exception:
        pass
    return None


def _enabled(env: Mapping[str, str], material_present: bool) -> bool:
    raw = env.get("NESS_VOIP_WEB_PUSH_ENABLED")
    if raw is None or not str(raw).strip():
        # Backwards compatibility: a complete legacy VAPID configuration opts
        # in when the new switch has not been defined. An explicit 0 always wins.
        return material_present
    value = str(raw).strip().lower()
    if value in _TRUE:
        return True
    if value in _FALSE:
        return False
    return False



def _is_android_termux_environment(env: Mapping[str, str]) -> bool:
    return bool(
        env.get("ANDROID_ROOT")
        or env.get("ANDROID_DATA")
        or env.get("TERMUX_VERSION")
        or "/com.termux/" in str(env.get("PREFIX", ""))
    )


def _android_app_private_sandbox(path: Path, env: Mapping[str, str]) -> bool:
    """Return True only for a key beneath this Termux app's private home.

    Android app-private storage is protected by the package UID boundary. Some
    Android/FUSE layers report synthetic POSIX mode bits for descendants even
    when chmod(600) cannot be represented faithfully. In that case the package
    data directory itself must still be owned by the current UID and inaccessible
    to group/other, and the key must remain beneath $HOME. Shared storage never
    qualifies for this exception.
    """
    if not _is_android_termux_environment(env):
        return False
    home_value = str(env.get("HOME") or Path.home())
    try:
        home = Path(home_value).expanduser().resolve(strict=True)
        target = path.resolve(strict=True)
        target.relative_to(home)
    except (OSError, RuntimeError, ValueError):
        return False

    parts = home.parts
    package_root = None
    for index in range(len(parts) - 2):
        # /data/data/<package>/... or /data/user/0/<package>/...
        if parts[index:index + 2] == ("data", "data") and index + 2 < len(parts):
            package_root = Path(*parts[:index + 3])
            break
        if (parts[index:index + 3] == ("data", "user", "0")
                and index + 3 < len(parts)):
            package_root = Path(*parts[:index + 4])
            break
    if package_root is None:
        return False

    try:
        root_stat = package_root.stat()
        # Termux's package data directory is the actual security boundary.
        if hasattr(os, "getuid") and root_stat.st_uid != os.getuid():
            return False
        if stat.S_IMODE(root_stat.st_mode) & 0o077:
            return False
        # Require the canonical Termux app home, not an arbitrary path under
        # the package root (e.g. cache/shared/external storage mounts).
        expected_home = package_root / "files" / "home"
        if home != expected_home.resolve(strict=True):
            return False
        return True
    except (OSError, RuntimeError):
        return False

def webpush_runtime_status(environ: Mapping[str, str] | None = None) -> dict[str, object]:
    """Return a non-secret readiness structure suitable for operator diagnostics."""
    env: Mapping[str, str] = os.environ if environ is None else environ
    public = str(env.get("NESS_VOIP_VAPID_PUBLIC_KEY", "") or "").strip()
    private_path = str(env.get("NESS_VOIP_VAPID_PRIVATE_KEY", "") or "").strip()
    subject = str(env.get("NESS_VOIP_VAPID_SUBJECT", "") or "").strip()
    storage = str(env.get("NESS_VOIP_PUSH_STORAGE_KEY", "") or "").strip()
    material_present = bool(public or private_path or storage)
    enabled = _enabled(env, material_present)

    def result(ready: bool, reason: str) -> dict[str, object]:
        return {
            "enabled": enabled,
            "ready": ready,
            "reason": reason,
            "sender": "pywebpush" if ready else None,
        }

    if not enabled:
        return result(False, "disabled")
    if str(env.get("NESS_PRIVATE_ENV_ERROR", "") or "").strip():
        return result(False, "private_env_invalid")
    public_raw = _public_key_bytes(public)
    if not (public_raw and private_path and subject.startswith("mailto:")
            and "@" in subject[7:] and not subject.endswith(".invalid")
            and _decode_32(storage)):
        return result(False, "configuration_incomplete")

    try:
        module = importlib.import_module("pywebpush")
        sender = getattr(module, "webpush", None)
        if not callable(sender):
            return result(False, "sender_unavailable")
    except Exception as exc:
        missing = getattr(exc, "name", None)
        return result(False, "dependency_missing:" + (str(missing)[:80] if missing else type(exc).__name__))

    try:
        path = Path(private_path).expanduser()
        if not path.is_absolute() or path.is_symlink() or not path.is_file():
            return result(False, "private_key_file_invalid")
        key_stat = path.stat()
        if not stat.S_ISREG(key_stat.st_mode) or key_stat.st_nlink != 1:
            return result(False, "private_key_file_invalid")
        mode = stat.S_IMODE(key_stat.st_mode)
        permission_policy = "posix_owner_only"
        if _is_android_termux_environment(env):
            # On Android, require the app-private package sandbox regardless
            # of reported descendant mode bits. Shared/emulated storage is never
            # accepted, even when stat() happens to report 0600. The key itself
            # must also belong to the running Termux application UID.
            if (not _android_app_private_sandbox(path, env)
                    or (hasattr(os, "getuid") and key_stat.st_uid != os.getuid())):
                return result(False, "private_key_permissions_invalid")
            permission_policy = "android_app_private_sandbox"
        elif mode & 0o077:
            return result(False, "private_key_permissions_invalid")
        if key_stat.st_size > 16_384:
            return result(False, "private_key_file_too_large")
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        private = serialization.load_pem_private_key(path.read_bytes(), password=None)
        if not isinstance(private, ec.EllipticCurvePrivateKey) or not isinstance(private.curve, ec.SECP256R1):
            return result(False, "private_key_curve_invalid")
        numbers = private.public_key().public_numbers()
        derived_public = b"\x04" + numbers.x.to_bytes(32, "big") + numbers.y.to_bytes(32, "big")
        import hmac
        if not hmac.compare_digest(derived_public, public_raw):
            return result(False, "vapid_keypair_mismatch")
    except Exception as exc:
        return result(False, "private_key_invalid:" + type(exc).__name__)
    if _is_android_termux_environment(env) and not str(env.get("NESS_PRIVATE_ENV_FILE", "") or "").strip():
        return result(False, "private_env_invalid")
    ready = result(True, "ready")
    ready["permission_policy"] = permission_policy
    return ready


def webpush_ready(environ: Mapping[str, str] | None = None) -> bool:
    return bool(webpush_runtime_status(environ).get("ready"))
