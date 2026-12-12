#!/usr/bin/env python3
"""Build dist/NESS_SUITE-<date>.zip: the suite with its start scripts.

Left out: secrets (.env, keys, certificates), runtime data (databases,
uploads, console state, pid and log files), caches, .venv, .git, .claude and
dist itself. The build stops if any file still looks like it holds a private
key or a Skywire secret key.

Inside the zip, *.sh are LF and executable, *.bat / *.cmd are CRLF.

  python scripts/package.py [-o path/to/out.zip]
"""
from __future__ import annotations

import argparse
import datetime as dt
import fnmatch
import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOP = "NESS_SUITE"

SKIP_DIRS = {
    ".git", ".venv", "venv", "env", "__pycache__", ".pytest_cache", ".mypy_cache",
    ".ruff_cache", ".claude", ".idea", ".vscode", "dist", "node_modules",
    "burn_data", "storage_data", "storage_data_dummy", "htmlcov",
}
SKIP_FILES = {
    ".env", "console_state.json", "burn_unlock_locks.json", "users.key.json",
    "ness-suite.pid", "nohup.out", ".coverage", "Thumbs.db", ".DS_Store",
    "google-services.json",
}
SKIP_GLOBS = [
    ".env.*", "*.db", "*.db-wal", "*.db-shm", "*.sqlite", "*.sqlite3", "*.pem",
    "*.key", "*.crt", "*.p8", "*.p12", "*.pfx", "*.jks", "*.keystore",
    "*.mobileprovision", "*service-account*.json", "*.log", "*.pid", "*.sock",
    "*.py[cod]", "*.zip", "*.bak",
    "*.bak_*", "*.old", "*.orig", "*.swp", "*~",
]
KEEP = {".env.example"}

SECRET = [
    re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----\r?\n[A-Za-z0-9+/=]{40,}"),
    re.compile(rb'"sk"\s*:\s*"[0-9a-fA-F]{64}"'),
    re.compile(rb"(?i)\b(?:xprv|tprv|yprv|zprv)[1-9A-HJ-NP-Za-km-z]{80,120}\b"),
    re.compile(rb"(?i)[\"']?(?:secret_key|private_key|seed_hex)[\"']?\s*[:=]\s*[\"']?[0-9a-f]{64}[\"']?"),
]


def skipped(rel: Path) -> bool:
    # Open Graph previews are deployment-local assets. Keep template metadata
    # references, but never redistribute the user's locally maintained images.
    if len(rel.parts) >= 2 and rel.parts[0] == "static" and rel.parts[1] == "og":
        return True
    if any(part in SKIP_DIRS for part in rel.parts[:-1]):
        return True
    # Exclude only generated backup directories, never legitimate source files
    # such as tests/test_backup_database.py or scripts/backup_offsite.py.
    if any(part.endswith("_backup") for part in rel.parts[:-1]):
        return True
    name = rel.name
    if name in KEEP:
        return False
    return name in SKIP_FILES or any(fnmatch.fnmatch(name, g) for g in SKIP_GLOBS)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("-o", "--out", type=Path,
                    default=ROOT / "dist" / f"{TOP}-{dt.date.today().isoformat()}.zip")
    out = ap.parse_args().out.resolve()

    symlinks = sorted(p.relative_to(ROOT).as_posix() for p in ROOT.rglob("*") if p.is_symlink())
    if symlinks:
        print("[package] refusing to follow symbolic links (possible secret exfiltration):", file=sys.stderr)
        for item in symlinks:
            print("  " + item, file=sys.stderr)
        return 1

    files = sorted(p for p in ROOT.rglob("*") if p.is_file() and not skipped(p.relative_to(ROOT)))
    flagged = []
    for p in files:
        data = p.read_bytes()
        if any(rx.search(data) for rx in SECRET):
            flagged.append(p.relative_to(ROOT).as_posix())
    if flagged:
        print("[package] refusing to build: these files look like they hold secrets:", file=sys.stderr)
        for f in flagged:
            print("  " + f, file=sys.stderr)
        return 1

    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".zip.part")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for p in files:
            rel = p.relative_to(ROOT).as_posix()
            data = p.read_bytes()
            mode = 0o644
            if p.suffix == ".sh":
                data = data.replace(b"\r\n", b"\n")
                mode = 0o755
            elif p.suffix in (".bat", ".cmd"):
                data = data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
            zi = zipfile.ZipInfo(f"{TOP}/{rel}", date_time=max(
                dt.datetime.fromtimestamp(p.stat().st_mtime).timetuple()[:6], (1980, 1, 1, 0, 0, 0)))
            zi.create_system = 3  # unix, so unzip keeps the mode bits
            zi.external_attr = (0o100000 | mode) << 16
            zi.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(zi, data)
    tmp.replace(out)
    size = out.stat().st_size / 1e6
    print(f"[package] {out}  ({len(files)} files, {size:.1f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
