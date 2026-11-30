"""
DOS — rate-limit enforcement and resource-exhaustion resistance.

DoS = Denial of Service. Confirms sensitive endpoints throttle bursts and that
the body-size limit is sane. The oversized-body test is only run with
--aggressive because it intentionally pushes a large upload.
"""
import time
from rtcore import Finding

NAME = "dos"
DESC = "Rate-limit onset, body-size ceiling, burst resistance"


def run(target, report, ctx):
    _ratelimit_onset(target, report)
    _body_ceiling(target, report, ctx)


def _ratelimit_onset(target, report):
    # Mailbox create is documented at 8/60s per IP. A burst must hit 429.
    hits, limited, first429 = 0, False, 0
    for i in range(25):
        r = target.post("/api/mailbox", headers={
            "Content-Type": "application/x-www-form-urlencoded", "X-Device-Id": "nessrt-dos"},
            body="plan=free")
        hits += 1
        if r.status == 429:
            limited, first429 = True, i + 1
            break
    if limited:
        report.add(Finding(NAME, "ratelimit-mailbox", "Mailbox creation throttles bursts", "pass",
                           detail=f"429 after {first429} rapid requests."))
    else:
        report.add(Finding(NAME, "ratelimit-missing", "No 429 across 25 rapid mailbox creates", "medium",
                           detail="Burst was not throttled (in-memory bucket may be per-process).",
                           remediation="Enforce rate limits in a shared store so multi-worker deploys share counters.",
                           cwe="CWE-770", owasp="A04:2021 Insecure Design"))


def _body_ceiling(target, report, ctx):
    if not ctx.get("aggressive"):
        report.add(Finding(NAME, "body-ceiling-skip", "Oversized-body test skipped (safe mode)", "info",
                           detail="Run with --aggressive to probe the request body ceiling.",
                           remediation="MAX_CONTENT_LENGTH_MB defaults to 2048 MB — lower it to the largest real tier."))
        return
    # Send a body larger than any free tier but well under the 2 GB Flask ceiling
    # to confirm the server rejects before buffering unboundedly. 24 MB > 20 MB free.
    payload = b"A" * (24 * 1024 * 1024)
    t0 = time.time()
    r = target.post("/api/burn/create",
                    headers={"Content-Type": "application/octet-stream", "X-Device-Id": "nessrt-dos"},
                    body=payload)
    dt = int((time.time() - t0) * 1000)
    if r.status in (413, 400):
        report.add(Finding(NAME, "body-ceiling", "Oversized body rejected", "pass",
                           detail=f"24 MB body refused with {r.status} in {dt} ms."))
    elif r.status == 0:
        report.add(Finding(NAME, "body-ceiling-drop", "Server dropped the oversized upload", "info",
                           detail=f"Connection error after {dt} ms (possible hard cap)."))
    else:
        report.add(Finding(NAME, "body-ceiling-high", "Large body buffered without early rejection", "medium",
                           detail=f"24 MB body returned {r.status} in {dt} ms; Flask ceiling is 2 GB by default.",
                           remediation="Set MAX_CONTENT_LENGTH_MB to the largest legitimate tier and reject early at the proxy.",
                           cwe="CWE-400", owasp="A04:2021 Insecure Design"))
