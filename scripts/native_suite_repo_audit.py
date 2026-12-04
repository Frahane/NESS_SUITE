#!/usr/bin/env python3
"""Audit the current Git index for accidentally tracked secrets and build output.

This is intentionally non-mutating. It cannot remove a secret from Git history;
rotate exposed credentials and rewrite history separately if a leak is found.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path, PurePosixPath
import re
import subprocess

SENSITIVE_SUFFIXES = {
    ".pem", ".key", ".p8", ".p12", ".pfx", ".jks", ".keystore",
    ".mobileprovision", ".provisionprofile", ".cer", ".crt", ".der", ".csr",
    ".truststore",
}
SENSITIVE_NAMES = {
    ".env", ".npmrc", ".pypirc", ".netrc", ".git-credentials",
    "google-services.json", "google-services-debug.json", "google-services-prod.json",
    "google-services-release.json", "google-services-staging.json",
    "google-service-info.plist", "googleservice-info.plist", "credentials.json", "token.json",
    "local.settings.json", ".vault-token",
}
SENSITIVE_NAME_PARTS = (
    "service-account", "service_account", "client_secret", "firebase-adminsdk",
    "authkey_", "private-key", "private_key", "credentials.local",
)
# Only treat a PEM boundary that occupies a complete physical line as key
# material. Source code, examples and documentation often contain the marker
# as a string literal; those are not private-key payloads.
PRIVATE_KEY_MARKER = re.compile(
    rb"^[ \t]*-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----[ \t]*$|"
    rb"^[ \t]*-----BEGIN ENCRYPTED PRIVATE KEY-----[ \t]*$",
    re.MULTILINE,
)


def _is_sensitive_path(relative: str) -> bool:
    path = PurePosixPath(relative)
    name = path.name.lower()
    if name in {item.lower() for item in SENSITIVE_NAMES}:
        return True
    if path.suffix.lower() in SENSITIVE_SUFFIXES:
        return True
    if name.startswith(".env.") and not name.endswith(".example"):
        return True
    if any(marker in name for marker in SENSITIVE_NAME_PARTS):
        return True
    if any(part.lower() in {".aws", ".azure", ".gcloud", ".kube", ".ssh", ".terraform"}
           for part in path.parts):
        return True
    return False


def audit_repository(root: Path) -> dict:
    root = root.resolve()
    try:
        subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=root,
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.CalledProcessError):
        return {
            "schema_version": 1,
            "status": "unavailable",
            "reason": "git_repository_not_found",
            "tracked_files_checked": 0,
            "findings": [],
            "history_scanned": False,
        }

    raw = subprocess.check_output(["git", "ls-files", "-z"], cwd=root)
    tracked = [item.decode("utf-8", "surrogateescape") for item in raw.split(b"\0") if item]
    status_raw = subprocess.check_output(
        ["git", "status", "--porcelain=v1", "--untracked-files=all"], cwd=root
    )
    changed_entries = [line for line in status_raw.splitlines() if line.strip()]
    working_tree_clean = len(changed_entries) == 0
    findings = []
    scanned_content = 0
    for relative in tracked:
        path = root / relative
        if _is_sensitive_path(relative):
            findings.append({"code": "sensitive_path_tracked", "path": relative})
        try:
            if not path.is_file() or path.stat().st_size > 2 * 1024 * 1024:
                continue
            data = path.read_bytes()
        except OSError:
            continue
        scanned_content += 1
        if PRIVATE_KEY_MARKER.search(data):
            findings.append({"code": "private_key_material_tracked", "path": relative})

    ignored_candidates = [
        ".env", ".env.production", ".npmrc", ".pypirc", ".netrc", ".git-credentials",
        ".aws/credentials", ".ssh/id_ed25519", "secrets/AuthKey_ABC123.p8",
        "native/android/app/google-services.json", "native/ios/GoogleService-Info.plist",
        "native/android/app/build/outputs/apk/debug/app-debug.apk",
        "native/ios/DerivedData/Build/Products/App.app/Info.plist",
        "native/ios/Config/Native.xcconfig", "node_modules/example/index.js",
        "__pycache__/module.cpython-313.pyc", "instance/ness.sqlite3",
        "coverage/lcov.info", "build/generated/generated.txt",
    ]
    preserved_candidates = [
        ".env.example", "native/.env.example", "requirements.txt", "README.md",
        "native/android/app/src/main/AndroidManifest.xml",
        "native/ios/NESS_SUITE.xcodeproj/project.pbxproj",
        "tests/test_native_push_delivery.py", "docs/README.md",
    ]

    def check_ignore(candidate: str) -> bool:
        result = subprocess.run(
            ["git", "check-ignore", "-q", "--no-index", "--", candidate],
            cwd=root, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        return result.returncode == 0

    ignored_results = {item: check_ignore(item) for item in ignored_candidates}
    preserved_results = {item: check_ignore(item) for item in preserved_candidates}
    for candidate, ignored in ignored_results.items():
        if not ignored:
            findings.append({"code": "gitignore_missing_sensitive_path", "path": candidate})
    for candidate, ignored in preserved_results.items():
        if ignored:
            findings.append({"code": "gitignore_hides_required_source", "path": candidate})

    return {
        "schema_version": 1,
        "status": "critical" if findings else "healthy" if working_tree_clean else "dirty",
        "tracked_files_checked": len(tracked),
        "tracked_text_files_scanned": scanned_content,
        "ignored_path_checks": len(ignored_results),
        "preserved_source_checks": len(preserved_results),
        "working_tree_clean": working_tree_clean,
        "changed_path_count": len(changed_entries),
        "findings": findings,
        "history_scanned": False,
        "scope_warning": "Current Git index and working-tree cleanliness only; this does not scan prior commits or remove historical secrets.",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit tracked NESS SUITE paths and gitignore behavior")
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="Project Git working tree")
    args = parser.parse_args()
    try:
        report = audit_repository(args.root)
        print(json.dumps(report, indent=2, sort_keys=True))
        return 2 if report["status"] == "critical" else 0
    except Exception as exc:
        print(json.dumps({"status": "error", "error": type(exc).__name__}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
