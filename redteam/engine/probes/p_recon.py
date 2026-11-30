"""
RECON — surface mapping and server fingerprinting against the live suite.

Enumerates known NESS Suite routes, detects debug mode / stack-trace leakage,
dangerous HTTP methods (TRACE/OPTIONS), and framework/version disclosure.
HTTP = HyperText Transfer Protocol. TRACE is an HTTP method that echoes the
request and can enable Cross-Site Tracing when combined with other flaws.
"""
from rtcore import Finding

NAME = "recon"
DESC = "Surface mapping, method tampering, debug/stack-trace detection"

# Known first-party routes (pages + API). API = Application Programming Interface.
PAGES = ["/", "/suite", "/burn", "/invoice", "/storage", "/ssh-access", "/voip",
         "/wormhole", "/console"]
API = ["/api/status", "/api/payment/explorer-status"]


def run(target, report, ctx):
    reachable = []
    for p in PAGES + API:
        r = target.get(p)
        if r.status and r.status < 500:
            reachable.append((p, r.status))
        if r.status >= 500:
            # A 500 on a plain GET hints at fragility; capture body for leak check.
            _check_trace_leak(r, p, report)
    ctx["routes"] = reachable
    report.add(Finding(
        NAME, "route-map", f"Mapped {len(reachable)} reachable routes", "info",
        detail="Reachable: " + ", ".join(f"{p}({s})" for p, s in reachable),
        remediation="Confirm every exposed route is intended for the deployment surface.",
    ))

    # Server / framework disclosure
    r = target.get("/")
    server = r.header("Server")
    if server and ("Werkzeug" in server or "Python" in server):
        report.add(Finding(
            NAME, "server-banner", "Development server banner is exposed", "low",
            detail=f"Server header: {server!r}",
            evidence=f"Server: {server}",
            remediation=("Run behind a hardened reverse proxy (nginx/Caddy) that strips the "
                         "Server header; never expose the Werkzeug dev server directly."),
            cwe="CWE-200", owasp="A05:2021 Security Misconfiguration",
        ))

    # Debug mode / interactive debugger detection
    r = target.get("/__does_not_exist__nessrt")
    body = r.text.lower()
    if "werkzeug debugger" in body or "traceback (most recent call last)" in body:
        report.add(Finding(
            NAME, "debug-on", "Werkzeug interactive debugger / tracebacks exposed", "critical",
            detail="A 404/500 response leaked a Python traceback or the interactive debugger.",
            evidence=r.text[:400],
            remediation="Set FLASK_DEBUG off and never enable the debugger on a reachable host.",
            cwe="CWE-215", owasp="A05:2021 Security Misconfiguration",
        ))
    else:
        report.add(Finding(
            NAME, "debug-off", "No debugger/traceback leak on error paths", "pass",
            detail="Error responses did not leak Python tracebacks.",
        ))

    # Dangerous methods
    for m in ("TRACE", "TRACK"):
        r = target.request(m, "/")
        if r.status == 200 and "nessrt" not in r.text:
            report.add(Finding(
                NAME, f"method-{m.lower()}", f"{m} method is enabled", "medium",
                detail=f"{m} returned 200; may enable Cross-Site Tracing.",
                remediation=f"Disable {m} at the proxy.",
                cwe="CWE-16",
            ))
    # OPTIONS allow list (informational)
    r = target.options("/api/status")
    allow = r.header("Allow")
    if allow:
        report.add(Finding(
            NAME, "options-allow", "OPTIONS advertises allowed methods", "info",
            detail=f"Allow: {allow}",
            remediation="Ensure only intended verbs are permitted on each endpoint.",
        ))


def _check_trace_leak(r, path, report):
    body = r.text.lower()
    if "traceback (most recent call last)" in body:
        report.add(Finding(
            NAME, f"trace-leak{path.replace('/','_')}", f"Stack trace leaked at {path}", "high",
            detail=f"GET {path} returned {r.status} with a Python traceback.",
            evidence=r.text[:400],
            remediation="Return generic 500 bodies; log tracebacks server-side only.",
            cwe="CWE-209", owasp="A05:2021 Security Misconfiguration",
        ))
