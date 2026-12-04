#!/usr/bin/env python3
"""Production WSGI entry point for NESS SUITE.

The Flask development server and stdlib fallback are intentionally rejected.
Waitress runs as one process so process-local SQLite workers and SMTP do not
multiply across workers. Scale out only after moving schedulers to a singleton.
"""
from __future__ import annotations

import os
import signal
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class _ShutdownRequested(Exception):
    pass


def main() -> int:
    if os.environ.get("NESS_ENV", "").strip().lower() != "production":
        print("[NESS production] BLOCKED: set NESS_ENV=production in the protected environment.", file=sys.stderr)
        return 2

    from production_preflight import evaluate
    report = evaluate()
    if not report["ready"]:
        print(f"[NESS production] BLOCKED: {report['blocker_count']} prerequisite(s) missing.", file=sys.stderr)
        for check in report["checks"]:
            if check["status"] == "BLOCKED":
                print(f"  - {check['code']}: {check['detail']}", file=sys.stderr)
        print("[NESS production] No HTTP or SMTP listener was started.", file=sys.stderr)
        return 2

    if not report["full_suite_ready"]:
        print(f"[NESS production] DEGRADED: {report['degraded_count']} feature(s) are not production-qualified.", file=sys.stderr)
        for check in report["checks"]:
            if check["status"] == "DEGRADED":
                print(f"  - {check['code']}: {check['detail']}", file=sys.stderr)
        if os.environ.get("NESS_PRODUCTION_ALLOW_DEGRADED") != "1":
            print("[NESS production] Refusing full-suite startup. Set NESS_PRODUCTION_ALLOW_DEGRADED=1 only for an explicitly approved limited rollout.", file=sys.stderr)
            return 2

    try:
        from waitress import serve
    except ImportError:
        print("[NESS production] BLOCKED: Waitress is missing. Install requirements.txt.", file=sys.stderr)
        return 2

    import app as suite
    if not suite.HAS_FLASK or suite.app is None or not hasattr(suite.app, "wsgi_app"):
        print("[NESS production] BLOCKED: Flask WSGI application is unavailable; stdlib fallback is forbidden.", file=sys.stderr)
        return 2

    try:
        suite.start_runtime_services(require_smtp=True)
    except Exception as exc:
        print(f"[NESS production] BLOCKED: runtime service startup failed ({type(exc).__name__}).", file=sys.stderr)
        suite.stop_smtp_server()
        return 2

    host = os.environ.get("HTTP_HOST", "127.0.0.1")
    try:
        port = int(os.environ.get("HTTP_PORT", "5000"))
        threads = max(4, min(64, int(os.environ.get("NESS_HTTP_THREADS", "16"))))
    except ValueError:
        suite.stop_smtp_server()
        print("[NESS production] BLOCKED: HTTP_PORT and NESS_HTTP_THREADS must be integers.", file=sys.stderr)
        return 2

    def request_shutdown(_signum, _frame):
        raise _ShutdownRequested()

    signal.signal(signal.SIGTERM, request_shutdown)
    if hasattr(signal, "SIGINT"):
        signal.signal(signal.SIGINT, request_shutdown)

    print(f"[NESS production] Waitress listening on {host}:{port} with {threads} threads.", flush=True)
    print(f"[NESS production] SMTP bound: {suite._smtp_bound_port}.", flush=True)
    try:
        serve(
            suite.app,
            host=host,
            port=port,
            threads=threads,
            connection_limit=512,
            channel_timeout=120,
            cleanup_interval=30,
            max_request_header_size=65536,
            max_request_body_size=int(suite.app.config.get("MAX_CONTENT_LENGTH", 2 * 1024 * 1024 * 1024)),
            ident="NESS-SUITE",
        )
    except _ShutdownRequested:
        print("[NESS production] Shutdown requested.", flush=True)
    finally:
        suite.stop_smtp_server()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
