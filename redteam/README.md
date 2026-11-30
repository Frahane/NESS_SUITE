# NESS Red Team — self-pentest console

A self-contained adversarial test harness that attacks a **real, running** NESS
Suite over HTTP (HyperText Transfer Protocol) and scores its security posture.
It never mocks, stubs or simulates the target: if the suite is not answering,
the run aborts. Built to let you break the suite before an attacker does.

> Prime rule honoured: no mocks, no fakes, no placeholders. Every probe hits the
> live server; the Burn probes even build a **real** AES-GCM-256 (Advanced
> Encryption Standard, Galois/Counter Mode) end-to-end envelope, exactly like
> `burn.js`, so ownership and token tests run against genuine encrypted drops.

## Quick start

```bash
# From inside the suite directory (redteam/ lives here):
bash redteam/ness-redteam.sh                 # boot a clean throwaway instance and attack it
bash redteam/ness-redteam.sh --aggressive    # also run intrusive tests (large upload, heavier bursts)
bash redteam/ness-redteam.sh --target http://127.0.0.1:5000   # attack an already-running suite
```

On Windows use **Git Bash** (the script is POSIX bash — there is no PowerShell
dependency anywhere in this package).

Outputs land in `redteam/out/`:

- `report.html` — a dark, severity-graded console you open in a browser
- `report.json` — machine-readable findings (for CI — Continuous Integration)

Exit code is non-zero when any critical/high finding is present, so you can gate
a release pipeline on it.

## Options

| Flag | Meaning |
|------|---------|
| `--target URL` | Attack an already-running suite instead of booting one |
| `--port N` | Port for the booted instance (default 5190) |
| `--aggressive` | Enable intrusive tests (oversized body, heavier bursts) |
| `--keep` | Leave the booted instance running after the run |
| `--python P` | Explicit Python interpreter |
| `--suite DIR` | Suite directory (defaults to the parent of `redteam/`; or set `NESS_SUITE_DIR`) |

## How "boot mode" stays safe

Boot mode starts the **real** `app.py` with a throwaway SQLite database and
scratch Burn/Storage directories under a temp folder, on a loopback port, with
Simple Mail Transfer Protocol (SMTP) moved to a high port and paid checkout left
fail-closed (no xPub). Your real `tempmail.db` and data are never touched. The
instance is killed and the scratch dir removed on exit (unless `--keep`).

## What it probes

| Module | Attack surface |
|--------|----------------|
| `recon` | Route mapping, server/version banner, debug & stack-trace leakage, TRACE/TRACK methods |
| `headers` | CSP (Content-Security-Policy) weaknesses, HSTS (HTTP Strict Transport Security), clickjacking, MIME sniffing, API cache, cookie flags, CORS (Cross-Origin Resource Sharing) reflection |
| `disclosure` | Exposure of `.env`, source, `.git`, the SQLite DB and other secret/VCS artifacts |
| `injection` | Reflected/stored XSS (Cross-Site Scripting), path traversal, SQLi (SQL Injection) markers, SSTI (Server-Side Template Injection), Host-header injection |
| `authz` | IDOR (Insecure Direct Object Reference), cross-device ownership, anonymous fail-closed, loopback console-control gate |
| `payments` | Payment-intent abuse, fabricated/malformed TXID (transaction id) rejection, fail-closed verification, intent rate limiting |
| `tokens` | Opaque-token entropy, charset and collision sampling on live drops |
| `dos` | Rate-limit onset, request-body ceiling, burst resistance (DoS = Denial of Service) |
| `browser` | Real headless Chromium: CSP violations, uncaught JavaScript errors, every third-party host a page contacts, and a live click-through of the TempMail create flow (optional — needs Playwright) |

## Scoring

The headline is an **external HTTP hardening posture** (0–100 / 0–10) plus a
plain verdict (`no critical/high exploitable bypass found`, or the count that
needs attention). It reflects only what is observable over HTTP from outside —
it is deliberately strict about configuration hardening and is **not** a
substitute for a full code audit. A clean external grade with a thin CSP still
means: fix the CSP before launch.

## Requirements

- Python 3.8+ (standard library only for the engine).
- Optional: Playwright + Chromium for the `browser` probe:
  `pip install playwright && python -m playwright install chromium`.
  Without it the probe reports that it was skipped; it never fakes a browser result.
- Optional: `cryptography` (already a suite dependency) enables the real Burn
  E2E envelope used by the ownership/token probes. Without it, those probes
  announce that they degraded rather than silently faking crypto.

## Layout

```text
redteam/
  ness-redteam.sh        POSIX bash launcher (boot or attach)
  engine/
    run.py               orchestrator + console summary
    rtcore.py            HTTP client, finding model, scoring, report
    report_html.py       self-contained HTML console renderer
    burn_client.py       faithful NESS Burn E2E client (real AES-GCM-256)
    probes/
      p_recon.py  p_headers.py  p_disclosure.py  p_injection.py
      p_authz.py  p_payments.py p_tokens.py      p_dos.py
      p_browser.py
  out/                   generated report.html + report.json
```

## Extending

Add a file `engine/probes/p_yourprobe.py` exposing `NAME`, `DESC` and
`run(target, report, ctx)`, then list it in `PROBE_MODULES` in `run.py`. Append
`Finding(...)` objects to `report`. Keep it real: hit the live server, never
assert a result you did not observe.

**Powered by PrivateNess Network**
