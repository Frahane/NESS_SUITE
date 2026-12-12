"""Load project settings and selected secrets with explicit source boundaries.

Most sensitive values are restricted to an app-private dotenv file. The two
NESS Burn Developer API HMAC peppers are a documented exception and may be
read directly from the project's existing .env for Termux/SmartIDE simplicity.
Other Voice, Web Push and backup keys are never accepted from shared storage.
"""
from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Mapping

SECRET_KEYS = frozenset({
    "NESS_VOIP_VAPID_PRIVATE_KEY",
    "NESS_VOIP_PUSH_STORAGE_KEY",
    "NESS_VOIP_TURN_SECRET",
    # Contains the reciprocal operator TURN REST secrets; must only be read
    # from the app-private environment file, never from shared project storage.
    "NESS_VOIP_PRIVACY_RELAY_ROUTES_JSON",
    "NESS_VOIP_SFU_API_KEY",
    "NESS_VOIP_SFU_API_SECRET",
    "NESS_VOIP_NATIVE_PUSH_STORAGE_KEY",
    "NESS_NATIVE_SUITE_PUSH_STORAGE_KEY",
    "NESS_BACKUP_ENCRYPTION_KEY",
    "BURN_API_KEY_PEPPER",
    "BURN_API_RATE_LIMIT_PEPPER",
    "BURN_API_WEBHOOK_ENCRYPTION_KEY",
    "BURN_API_SANDBOX_PEPPER",
})
POINTER_KEY = "NESS_PRIVATE_ENV_FILE"

# NESS Burn Developer API can be configured entirely from the project dotenv.
# These two long-lived values are the only secret exceptions: they are read
# directly from the operator's existing .env because the user explicitly
# manages this service from Termux/SmartIDE without a second secrets file.
# Other secrets (TURN, Web Push, backup, webhook and sandbox keys) remain
# restricted to the app-private file or non-empty process environment.
PROJECT_DOTENV_SECRET_KEYS = frozenset({
    "BURN_API_KEY_PEPPER",
    "BURN_API_RATE_LIMIT_PEPPER",
})


def _dotenv_values(path: Path) -> dict[str, str | None]:
    """Read a dotenv file with an actionable error when its dependency is absent."""
    try:
        from dotenv import dotenv_values
    except ModuleNotFoundError as exc:
        if exc.name == "dotenv":
            raise RuntimeError(
                "python_dotenv_missing: install with `python -m pip install -r requirements-xbts-oracle.txt` "
                "or `python -m pip install python-dotenv`"
            ) from exc
        raise
    return dict(dotenv_values(path))


def _termux_env(env: Mapping[str, str]) -> bool:
    return bool(env.get("ANDROID_ROOT") or env.get("ANDROID_DATA") or env.get("TERMUX_VERSION")
                or "/com.termux/" in str(env.get("PREFIX", "")))


def _termux_private_path(path: Path, env: Mapping[str, str]) -> bool:
    try:
        home = Path(str(env.get("HOME") or Path.home())).expanduser().resolve(strict=True)
        target = path.resolve(strict=True)
        target.relative_to(home)
        parts = home.parts
        package_root = None
        for i in range(len(parts) - 2):
            if parts[i:i + 2] == ("data", "data") and i + 2 < len(parts):
                package_root = Path(*parts[:i + 3])
                break
            if parts[i:i + 3] == ("data", "user", "0") and i + 3 < len(parts):
                package_root = Path(*parts[:i + 4])
                break
        if package_root is None:
            return False
        expected = package_root / "files" / "home"
        if home != expected.resolve(strict=True):
            return False
        root_stat = package_root.stat()
        if hasattr(os, "getuid") and root_stat.st_uid != os.getuid():
            return False
        if stat.S_IMODE(root_stat.st_mode) & 0o077:
            return False
        return True
    except (OSError, RuntimeError, ValueError):
        return False


def read_private_env(path_value: str, *, environ: Mapping[str, str] | None = None) -> dict[str, str]:
    env = os.environ if environ is None else environ
    raw = str(path_value or "").strip()
    if not raw:
        return {}
    path = Path(raw).expanduser()
    if not path.is_absolute() or path.is_symlink() or not path.is_file():
        raise RuntimeError("private_env_file_invalid")
    try:
        st = path.stat()
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise RuntimeError("private_env_file_invalid")
        if _termux_env(env):
            if not _termux_private_path(path, env):
                raise RuntimeError("private_env_permissions_invalid")
            if hasattr(os, "getuid") and st.st_uid != os.getuid():
                raise RuntimeError("private_env_permissions_invalid")
        else:
            if hasattr(os, "getuid") and st.st_uid != os.getuid():
                raise RuntimeError("private_env_permissions_invalid")
            if stat.S_IMODE(st.st_mode) & 0o077:
                raise RuntimeError("private_env_permissions_invalid")
            parent_stat = path.parent.stat()
            if (hasattr(os, "getuid") and parent_stat.st_uid != os.getuid()) or (stat.S_IMODE(parent_stat.st_mode) & 0o077):
                raise RuntimeError("private_env_permissions_invalid")
        values = {str(k): str(v) for k, v in _dotenv_values(path).items()
                  if k in SECRET_KEYS and v is not None}
        return values
    except RuntimeError:
        raise
    except Exception as exc:
        raise RuntimeError("private_env_file_unreadable") from exc


def load_application_environment(project_env_path: Path, *, environ: dict[str, str] | None = None) -> None:
    """Load project dotenv, then optional protected secrets, preserving precedence.

    Precedence is:
      1. non-empty process environment (explicit operator override);
      2. project .env for normal settings and the two Burn API peppers;
      3. app-private dotenv for all other secret keys and as a legacy fallback
         for Burn peppers not present in the project .env.

    This lets Burn Developer API use the project's existing .env on Termux,
    without making unrelated Web Push/Voice secrets eligible for shared storage.
    """
    target_env = os.environ if environ is None else environ
    process_keys = {
        str(key) for key, value in target_env.items()
        if value is not None and str(value).strip() != ""
    }

    # NESS_PRIVATE_ENV_ERROR is derived by this loader, never operator input.
    target_env.pop("NESS_PRIVATE_ENV_ERROR", None)

    project_env_path = Path(project_env_path)
    project_values: dict[str, str] = {}
    project_burn_secrets: dict[str, str] = {}
    if project_env_path.is_file() and not project_env_path.is_symlink():
        raw_values = _dotenv_values(project_env_path)
        for key, value in raw_values.items():
            name = str(key or "")
            if not name or value is None:
                continue
            normalized = str(value).strip()
            if not normalized:
                continue
            if name in PROJECT_DOTENV_SECRET_KEYS:
                project_burn_secrets[name] = normalized
            elif name not in SECRET_KEYS:
                project_values[name] = normalized

        # A blank exported placeholder must not shadow a valid dotenv value.
        for key, value in project_values.items():
            if key not in process_keys:
                target_env[key] = value
        for key, value in project_burn_secrets.items():
            if key not in process_keys:
                target_env[key] = value

    pointer = str(target_env.get(POINTER_KEY, "") or project_values.get(POINTER_KEY, "") or "").strip()
    if not pointer:
        return

    try:
        values = read_private_env(pointer, environ=target_env)
        for key, value in values.items():
            if key in process_keys:
                continue
            # A non-empty project .env Burn pepper is authoritative. The private
            # file remains a backwards-compatible fallback, never a requirement.
            if key in project_burn_secrets:
                continue
            target_env[key] = value
    except Exception as exc:
        # This error is consumed by the affected Web Push/Voice diagnostics.
        # Burn API sale readiness checks its own two loaded peppers directly and
        # must not be coupled to an unrelated private-secret subsystem.
        target_env["NESS_PRIVATE_ENV_ERROR"] = (
            str(exc) if str(exc).startswith("private_env_") else "private_env_file_invalid"
        )
