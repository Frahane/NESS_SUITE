#!/usr/bin/env python3
"""Fail-closed scan of a NESS SUITE source tree before deployment copying.

This complements .gitignore: it inspects the actual source tree, including
untracked and ignored files, so rsync or fallback-copy deployment cannot
silently ship obvious credentials or private key material.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import stat
import sys
from pathlib import Path

DENIED_DIRS = {
    ".git", ".venv", "venv", "node_modules", ".aws", ".azure", ".gcloud",
    ".kube", ".ssh", ".gnupg", ".secrets", ".credentials", ".firebase",
    ".terraform", ".direnv", "credentials", "secrets", "private_keys",
}
DENIED_NAMES = {
    ".env", ".netrc", ".pypirc", ".npmrc", ".git-credentials", "rclone.conf", ".rclone.conf",
    "google-services.json", "google-services-production.json",
    "google-services-debug.json", "google-services-release.json",
    "google-services-prod.json", "google-services-staging.json",
    "google-services-dev.json", "google-services-test.json",
    "GoogleService-Info.plist", "credentials.json", "token.json",
    "local.settings.json", "id_rsa", "id_ed25519", "id_ecdsa", "id_dsa",
}
DENIED_SUFFIXES = {
    ".pem", ".key", ".p8", ".p12", ".pfx", ".jks", ".keystore",
    ".mobileprovision", ".provisionprofile", ".cer", ".crt", ".der",
    ".csr", ".asc", ".gpg", ".kdb", ".truststore", ".tfstate", ".nessbak",
}
DENIED_PATTERNS = (
    re.compile(r"(?i).*service[-_]account.*\.json$"),
    re.compile(r"(?i)^firebase-adminsdk.*\.json$"),
    re.compile(r"(?i).*client[-_]secret.*\.json$"),
    re.compile(r"(?i).*token.*\.json$"),
    re.compile(r"(?i).*credentials.*\.json$"),
    re.compile(r"(?i)^\.env(?:\..*)?$"),
)
PRIVATE_KEY_MARKER = re.compile(
    rb"(?m)^-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----\s*$"
)
MAX_SCAN_BYTES = 16 * 1024 * 1024
SKIP_DIRS = {".pytest_cache", "__pycache__", ".mypy_cache", ".ruff_cache", "coverage", "htmlcov"}


def audit(root: Path) -> dict:
    root = root.resolve(strict=True)
    if not root.is_dir():
        raise ValueError("source root must be a directory")
    findings: list[dict] = []
    scanned = 0
    for current, dirs, files in os.walk(root, topdown=True, followlinks=False):
        current_path = Path(current)
        kept = []
        for name in dirs:
            candidate = current_path / name
            rel = candidate.relative_to(root).as_posix()
            if name in DENIED_DIRS:
                findings.append({"code": "sensitive_directory", "path": rel})
            elif candidate.is_symlink():
                findings.append({"code": "directory_symlink", "path": rel})
            elif name not in SKIP_DIRS:
                kept.append(name)
        dirs[:] = kept
        for name in files:
            candidate = current_path / name
            rel = candidate.relative_to(root).as_posix()
            lower = name.lower()
            if candidate.is_symlink():
                findings.append({"code": "file_symlink", "path": rel})
                continue
            if name in DENIED_NAMES or lower in {item.lower() for item in DENIED_NAMES}:
                if name == ".env.example" or name.endswith(".example"):
                    pass
                else:
                    findings.append({"code": "sensitive_filename", "path": rel})
                    continue
            if Path(name).suffix.lower() in DENIED_SUFFIXES:
                findings.append({"code": "private_credential_extension", "path": rel})
                continue
            if any(pattern.match(name) for pattern in DENIED_PATTERNS):
                if name not in {".env.example"} and not name.endswith(".example"):
                    findings.append({"code": "credential_filename_pattern", "path": rel})
                    continue
            try:
                info = candidate.stat()
                if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_SCAN_BYTES:
                    continue
                scanned += 1
                with candidate.open("rb") as stream:
                    sample = stream.read(MAX_SCAN_BYTES + 1)
                if PRIVATE_KEY_MARKER.search(sample):
                    findings.append({"code": "private_key_material", "path": rel})
                    continue
                if lower.endswith(".json") and len(sample) <= MAX_SCAN_BYTES:
                    # Detect JSON service-account files even if renamed.
                    try:
                        data = json.loads(sample.decode("utf-8"))
                        if (isinstance(data, dict) and data.get("type") == "service_account"
                                and isinstance(data.get("private_key"), str)
                                and "PRIVATE KEY" in data["private_key"]):
                            findings.append({"code": "service_account_private_key", "path": rel})
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        pass
            except OSError:
                findings.append({"code": "unreadable_source_file", "path": rel})
    return {
        "schema_version": 1,
        "status": "BLOCKED" if findings else "HEALTHY",
        "scanned_files": scanned,
        "finding_count": len(findings),
        "findings": findings,
        "scope": "Actual deployment source tree; not a historical Git object or remote secret scan.",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Fail-closed source tree credential audit")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        result = audit(args.root)
    except (OSError, ValueError) as exc:
        print(f"[NESS source audit] BLOCKED: {type(exc).__name__}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        print(f"NESS SUITE deployment source audit: {result['status']} ({result['scanned_files']} files)")
        for finding in result["findings"]:
            print(f"BLOCKED {finding['code']}: {finding['path']}")
    return 0 if result["status"] == "HEALTHY" else 2


if __name__ == "__main__":
    raise SystemExit(main())
