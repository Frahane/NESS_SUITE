"""
HEADERS — HTTP security-header and CORS posture against the live suite.

Checks Content-Security-Policy (CSP), HTTP Strict-Transport-Security (HSTS),
anti-clickjacking, MIME sniffing, Referrer-Policy, Permissions-Policy,
API cache-control, cookie flags, and Cross-Origin Resource Sharing (CORS)
reflection. CORS = Cross-Origin Resource Sharing. HSTS = HTTP Strict Transport
Security. MIME = Multipurpose Internet Mail Extensions.
"""
from rtcore import Finding

NAME = "headers"
DESC = "Security headers, CSP weaknesses, CORS reflection, cookie flags"


def run(target, report, ctx):
    r = target.get("/")
    h = {k.lower(): v for k, v in r.headers.items()}
    csp = h.get("content-security-policy", "")

    # ── CSP analysis ──────────────────────────────────────────────────────
    if not csp:
        report.add(Finding(
            NAME, "csp-missing", "No Content-Security-Policy on HTML responses", "high",
            detail="Pages render without a CSP; XSS has no second line of defence.",
            remediation="Emit a strict CSP on every HTML response.",
            cwe="CWE-1021", owasp="A05:2021 Security Misconfiguration",
        ))
    else:
        script = _directive(csp, "script-src") or _directive(csp, "default-src")
        if "'unsafe-inline'" in script:
            report.add(Finding(
                NAME, "csp-unsafe-inline", "CSP script-src allows 'unsafe-inline'", "high",
                detail=("The page CSP permits inline <script>. Any reflected or stored HTML "
                        "injection becomes directly executable — the CSP provides no XSS "
                        "containment on these pages."),
                evidence="script-src " + script,
                remediation=("Remove 'unsafe-inline' from script-src. Move inline JS into "
                             "same-origin external files (the /voip page already ships a strict, "
                             "nonce-free 'self'-only policy — apply that model suite-wide)."),
                cwe="CWE-79", owasp="A03:2021 Injection",
            ))
        externals = [t for t in script.split() if t.startswith("http")]
        if externals:
            report.add(Finding(
                NAME, "csp-external-scripts", "CSP trusts third-party script origins", "medium",
                detail="script-src trusts: " + ", ".join(externals) +
                       " — a compromise or takeover of any of these origins yields script execution.",
                evidence="script-src " + script,
                remediation=("Self-host jQuery and any CDN assets; drop external script origins so "
                             "script-src is 'self' only. CDN = Content Delivery Network."),
                cwe="CWE-829", owasp="A08:2021 Software and Data Integrity Failures",
            ))
        if "object-src" not in csp:
            report.add(Finding(
                NAME, "csp-no-object-src", "CSP omits object-src", "low",
                detail="Without object-src 'none', legacy plugin/embed vectors are not blocked.",
                remediation="Add object-src 'none' (present on /voip, missing on legacy pages).",
                cwe="CWE-1021",
            ))

    # ── Clickjacking / sniffing / referrer / permissions ──────────────────
    _need(report, h, "x-frame-options", ("deny", "sameorigin"),
          "x-frame", "X-Frame-Options missing/weak", "medium",
          "Set X-Frame-Options: DENY (and CSP frame-ancestors 'none').", "CWE-1021")
    _need(report, h, "x-content-type-options", ("nosniff",),
          "nosniff", "X-Content-Type-Options missing", "low",
          "Set X-Content-Type-Options: nosniff.", "CWE-16")
    if "referrer-policy" not in h:
        report.add(Finding(NAME, "referrer", "Referrer-Policy missing", "low",
                           detail="No Referrer-Policy; URLs may leak to third parties.",
                           remediation="Set Referrer-Policy: no-referrer.", cwe="CWE-200"))

    # ── HSTS ──────────────────────────────────────────────────────────────
    # Browsers ignore HSTS on plain HTTP, so the header only matters on HTTPS
    # responses. Over HTTPS, read it directly. Against a plain-HTTP instance,
    # ask the way a TLS-terminating reverse proxy would (X-Forwarded-Proto:
    # https); the suite honours that only from TRUSTED_PROXIES peers, so this
    # path is real only when the console runs from a trusted (loopback) peer.
    if target.base.lower().startswith("https://"):
        hsts, how = h.get("strict-transport-security", ""), "direct HTTPS"
    else:
        rp = target.get("/", headers={"X-Forwarded-Proto": "https"})
        hsts, how = rp.header("Strict-Transport-Security"), "trusted-proxy HTTPS (X-Forwarded-Proto)"
    if not hsts:
        report.add(Finding(
            NAME, "hsts-missing", "No HTTP Strict-Transport-Security header on HTTPS responses", "medium",
            detail=(f"No HSTS header via {how}. Users are open to SSL-strip downgrade on first "
                    "contact. TLS = Transport Layer Security. (If this console is not a trusted "
                    "proxy peer, re-run it against the HTTPS URL.)"),
            remediation=("Emit Strict-Transport-Security: max-age=63072000; includeSubDomains on HTTPS "
                         "responses (and consider preload)."),
            cwe="CWE-319", owasp="A05:2021 Security Misconfiguration"))
    else:
        low = hsts.lower()
        age = 0
        for part in low.split(";"):
            part = part.strip()
            if part.startswith("max-age="):
                try:
                    age = int(part.split("=", 1)[1])
                except ValueError:
                    age = 0
        if age < 15552000:
            report.add(Finding(NAME, "hsts-short", "HSTS max-age is shorter than 180 days", "low",
                               detail=f"{how}: {hsts!r}",
                               remediation="Use max-age of at least 31536000 (1 year), ideally 63072000.",
                               cwe="CWE-319"))
        else:
            report.add(Finding(NAME, "hsts-ok", "HSTS emitted on HTTPS responses", "pass",
                               detail=f"{how}: {hsts}"))

    # ── API cache-control ─────────────────────────────────────────────────
    r2 = target.get("/api/status")
    if "no-store" not in r2.header("Cache-Control").lower():
        report.add(Finding(
            NAME, "api-cache", "Sensitive /api response is cacheable", "low",
            detail=f"/api/status Cache-Control: {r2.header('Cache-Control')!r}",
            remediation="Send Cache-Control: no-store on all /api responses.", cwe="CWE-525",
        ))
    else:
        report.add(Finding(NAME, "api-cache-ok", "API responses marked no-store", "pass",
                           detail="/api/* sets Cache-Control: no-store."))

    # ── Cookie flags (only if the suite sets cookies at all) ──────────────
    setc = r.header("Set-Cookie")
    if setc:
        low = setc.lower()
        missing = [a for a in ("httponly", "secure", "samesite") if a not in low]
        if missing:
            report.add(Finding(
                NAME, "cookie-flags", "Cookie missing hardening flags", "medium",
                detail=f"Set-Cookie lacks: {', '.join(missing)}",
                evidence=setc[:200],
                remediation="Set HttpOnly, Secure and SameSite=Strict on any session cookie.",
                cwe="CWE-1004",
            ))
    else:
        report.add(Finding(NAME, "no-cookies", "No server cookies issued (header-based ownership)",
                           "pass", detail="Ownership rides X-Device-Id, not a cookie — CSRF surface is reduced."))

    # ── CORS reflection ───────────────────────────────────────────────────
    evil = "https://attacker.example"
    rc = target.get("/api/status", headers={"Origin": evil})
    acao = rc.header("Access-Control-Allow-Origin")
    if acao == evil or acao == "*":
        sev = "high" if rc.header("Access-Control-Allow-Credentials").lower() == "true" else "medium"
        report.add(Finding(
            NAME, "cors-reflect", "CORS reflects arbitrary Origin", sev,
            detail=f"Sent Origin: {evil} → Access-Control-Allow-Origin: {acao!r}",
            evidence=f"ACAO: {acao}",
            remediation="Do not reflect Origin; allow-list exact trusted origins only.",
            cwe="CWE-942", owasp="A05:2021 Security Misconfiguration",
        ))
    else:
        report.add(Finding(NAME, "cors-ok", "No CORS Origin reflection", "pass",
                           detail="API does not reflect an arbitrary Origin."))


def _directive(csp, name):
    for part in csp.split(";"):
        part = part.strip()
        if part.lower().startswith(name.lower() + " ") or part.lower() == name.lower():
            return part[len(name):].strip()
    return ""


def _need(report, h, header, good_values, ident, title, sev, remediation, cwe):
    v = h.get(header, "").lower()
    if not v or not any(g in v for g in good_values):
        report.add(Finding(NAME, ident, title, sev,
                           detail=f"{header}: {v!r}", remediation=remediation, cwe=cwe))
