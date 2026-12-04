"""Load sensitive dotenv values from an app-private file outside the project.

The project tree may live on Android shared storage. This module keeps only a
path pointer in the project .env; secret values are read from a protected file
inside Termux's private app home (or an owner-only directory on Linux/VPS).
"""
from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Mapping

SECRET_KEYS = frozenset({
    "NESS_VOIP_VAPID_PRIVATE_KEY",
    "NESS_VOIP_PUSH_STORAGE_KEY",
})
POINTER_KEY = "NESS_PRIVATE_ENV_FILE"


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
        from dotenv import dotenv_values
        values = {str(k): str(v) for k, v in dotenv_values(path).items()
                  if k in SECRET_KEYS and v is not None}
        return values
    except RuntimeError:
        raise
    except Exception as exc:
        raise RuntimeError("private_env_file_unreadable") from exc


def load_application_environment(project_env_path: Path, *, environ: dict[str, str] | None = None) -> None:
    """Load project .env first, then protected secrets; process env wins."""
    target_env = os.environ if environ is None else environ
    from dotenv import dotenv_values
    project_env_path = Path(project_env_path)
    project_values = {}
    if project_env_path.is_file() and not project_env_path.is_symlink():
        project_values = {str(k): str(v) for k, v in dotenv_values(project_env_path).items() if k and v is not None}
        for key, value in project_values.items():
            target_env.setdefault(key, value)
    pointer = str(target_env.get(POINTER_KEY, "") or project_values.get(POINTER_KEY, "") or "").strip()
    if not pointer:
        return
    try:
        values = read_private_env(pointer, environ=target_env)
        for key, value in values.items():
            target_env.setdefault(key, value)
        target_env.pop("NESS_PRIVATE_ENV_ERROR", None)
    except Exception as exc:
        # Degrade only Web Push; never prevent unrelated NESS services from booting.
        target_env["NESS_PRIVATE_ENV_ERROR"] = str(exc) if str(exc).startswith("private_env_") else "private_env_file_invalid"
