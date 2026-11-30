#!/usr/bin/env python3
"""
NESS RED TEAM — orchestrator.

Loads every probe module and runs it against a LIVE NESS Suite target over HTTP.
No mocks, no simulated target: if the target does not answer /api/status, the run
aborts loudly. Emits a JSON report and a self-contained HTML console.

Usage:
  python run.py --target http://127.0.0.1:5000 [--aggressive] [--out DIR]
"""
from __future__ import annotations

import argparse
import importlib
import os
import sys
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from rtcore import Target, Report, Finding, score_posture  # noqa: E402
import report_html  # noqa: E402

PROBE_MODULES = [
    "probes.p_recon",
    "probes.p_headers",
    "probes.p_browser",   # before probes that consume rate-limit budgets
    "probes.p_disclosure",
    "probes.p_injection",
    "probes.p_authz",
    "probes.p_payments",
    "probes.p_tokens",
    "probes.p_dos",
]

C = {"critical": "\033[1;91m", "high": "\033[91m", "medium": "\033[93m",
     "low": "\033[94m", "info": "\033[90m", "pass": "\033[92m", "r": "\033[0m", "b": "\033[1m"}


def main():
    ap = argparse.ArgumentParser(description="NESS Suite self-pentest console")
    ap.add_argument("--target", default="http://127.0.0.1:5000", help="Base URL of a running NESS Suite")
    ap.add_argument("--out", default=os.path.join(os.path.dirname(__file__), "..", "out"))
    ap.add_argument("--aggressive", action="store_true", help="Enable intrusive tests (oversized body, heavier bursts)")
    ap.add_argument("--no-color", action="store_true")
    ap.add_argument("--insecure", action="store_true", help="Do not verify TLS certificate")
    args = ap.parse_args()
    if args.no_color:
        for k in C:
            C[k] = ""

    target = Target(args.target, verify_tls=not args.insecure)
    print(f"{C['b']}NESS RED TEAM{C['r']} → target {args.target}")
    if not target.alive():
        print(f"{C['critical']}ABORT{C['r']}: target did not answer GET /api/status with JSON. "
              f"Start the suite first (this console never fakes a target).")
        sys.exit(2)
    print("Target is live. Running probes (real HTTP, no mocks)...\n")

    report = Report(args.target)
    ctx = {"aggressive": args.aggressive}
    report.meta["aggressive"] = args.aggressive

    for modname in PROBE_MODULES:
        try:
            mod = importlib.import_module(modname)
        except Exception as e:
            report.add(Finding(modname, "load-error", f"Probe failed to load: {e}", "info",
                               detail=traceback.format_exc()[-400:]))
            continue
        name = getattr(mod, "NAME", modname)
        before = len(report.findings)
        try:
            mod.run(target, report, ctx)
        except Exception as e:
            report.add(Finding(name, "probe-error", f"Probe raised: {e}", "info",
                               detail=traceback.format_exc()[-600:]))
        added = report.findings[before:]
        worst = _worst(added)
        print(f"  {C.get(worst,'')}[{worst.upper():8}]{C['r']} {name:11} "
              f"— {len(added)} findings ({DESC(mod)})")

    # Console summary
    score, grade, counts = score_posture(report.findings)
    bypass = counts.get("critical", 0) + counts.get("high", 0)
    print("\n" + "=" * 64)
    print(f"{C['b']}POSTURE{C['r']}  score {score}/100   grade {C['b']}{grade}/10{C['r']}  "
          f"(external HTTP hardening view)")
    verdict = (f"{C['pass']}no critical/high exploitable bypass found{C['r']}" if bypass == 0
               else f"{C['high']}{bypass} critical/high issue(s) need attention{C['r']}")
    print(f"{C['b']}VERDICT {C['r']} {verdict}")
    order = ["critical", "high", "medium", "low", "info", "pass"]
    print("  " + "   ".join(f"{C.get(s,'')}{s}:{counts.get(s,0)}{C['r']}" for s in order))
    print("=" * 64)
    for sev in ("critical", "high", "medium"):
        for f in report.findings:
            if f.severity == sev:
                print(f"{C.get(sev,'')}● {sev.upper():8}{C['r']} [{f.probe}] {f.title}")
                print(f"           {f.detail}")

    # Write artifacts
    outdir = os.path.abspath(args.out)
    os.makedirs(outdir, exist_ok=True)
    import json
    data = report.to_json()
    with open(os.path.join(outdir, "report.json"), "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
    html = report_html.render(data)
    with open(os.path.join(outdir, "report.html"), "w", encoding="utf-8") as fh:
        fh.write(html)
    print(f"\nReport: {os.path.join(outdir, 'report.html')}")
    print(f"JSON  : {os.path.join(outdir, 'report.json')}")

    # Exit non-zero if any high/critical — useful in CI (Continuous Integration).
    sys.exit(1 if (counts.get("critical") or counts.get("high")) else 0)


def DESC(mod):
    return getattr(mod, "DESC", "")


def _worst(findings):
    for s in ("critical", "high", "medium", "low", "info", "pass"):
        if any(f.severity == s for f in findings):
            return s
    return "info"


if __name__ == "__main__":
    main()
