"""
BROWSER — real headless-Chromium runtime check (optional; needs Playwright).

Loads every page in a real browser and records what static scanners cannot see:
CSP (Content-Security-Policy) violations, uncaught JavaScript errors, console
errors, and every third-party host the page contacts (a privacy leak: each one
learns the visitor's IP address). It also clicks the TempMail "create" action to
prove event wiring works under the policy. If Playwright/Chromium is not
installed the probe says so and skips — it never fakes a browser result.
"""
from urllib.parse import urlparse
from rtcore import Finding

NAME = "browser"
DESC = "Real Chromium: CSP violations, JS errors, third-party leaks, UI wiring"

PAGES = ["/", "/suite", "/burn", "/invoice", "/storage", "/ssh-access", "/voip",
         "/wormhole", "/wormhole/dpo", "/wormhole/offline", "/console"]

HOOK = """
window.__nessCsp = [];
document.addEventListener('securitypolicyviolation', function (e) {
  window.__nessCsp.push((e.violatedDirective || e.effectiveDirective) + ' <- ' + (e.blockedURI || 'inline') +
    (e.lineNumber ? (' @' + (e.sourceFile || '') + ':' + e.lineNumber) : ''));
});
"""


def run(target, report, ctx):
    try:
        from playwright.sync_api import sync_playwright
    except Exception:
        report.add(Finding(NAME, "browser-skip", "Playwright not installed — runtime browser checks skipped",
                           "info", detail="pip install playwright && python -m playwright install chromium",
                           remediation="Install Playwright to enable real-browser CSP/JS/privacy checks."))
        return
    origin = urlparse(target.base).netloc
    results = {}
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            for path in PAGES:
                ctx_b = browser.new_context()
                page = ctx_b.new_page()
                page.add_init_script(HOOK)
                errs, cons, ext = [], [], set()
                page.on("pageerror", lambda e, errs=errs: errs.append(str(e)[:200]))
                page.on("console", lambda m, cons=cons: cons.append(m.text[:200]) if m.type == "error" else None)
                page.on("request", lambda r, ext=ext: ext.add(urlparse(r.url).netloc)
                        if urlparse(r.url).scheme in ("http", "https") and urlparse(r.url).netloc != origin else None)
                try:
                    page.goto(target.url(path), wait_until="networkidle", timeout=20000)
                except Exception as e:
                    errs.append("navigation: " + str(e)[:160])
                csp = []
                try:
                    csp = page.evaluate("window.__nessCsp || []")
                except Exception:
                    pass
                results[path] = {"csp": csp, "errors": errs, "console": cons, "ext": sorted(ext), "page": page,
                                 "ctx": ctx_b}
            _index_wiring(results.get("/"), report)
            for r in results.values():
                r["ctx"].close()
            browser.close()
    except Exception as e:
        report.add(Finding(NAME, "browser-error", "Headless browser could not run", "info",
                           detail=str(e)[:300], remediation="Check the Playwright Chromium install."))
        return

    csp_pages = {p: r["csp"] for p, r in results.items() if r["csp"]}
    err_pages = {p: r["errors"] for p, r in results.items() if r["errors"]}
    ext_hosts = sorted({h for r in results.values() for h in r["ext"]})
    if csp_pages:
        detail = "; ".join(f"{p}: {len(v)} ({v[0]})" for p, v in csp_pages.items())
        report.add(Finding(NAME, "csp-violations", "CSP blocked page resources at runtime", "medium",
                           detail=detail[:900],
                           remediation="Move blocked inline code/handlers to external files or self-host the blocked origin.",
                           cwe="CWE-1021"))
    else:
        report.add(Finding(NAME, "csp-clean", "No CSP violations on any page in a real browser", "pass",
                           detail=f"{len(results)} pages loaded in Chromium with zero policy violations."))
    if err_pages:
        detail = "; ".join(f"{p}: {v[0]}" for p, v in err_pages.items())
        report.add(Finding(NAME, "js-errors", "Uncaught JavaScript errors on page load", "low",
                           detail=detail[:900], remediation="Fix the listed runtime errors."))
    else:
        report.add(Finding(NAME, "js-clean", "No uncaught JavaScript errors on page load", "pass",
                           detail=f"{len(results)} pages loaded without uncaught exceptions."))
    if ext_hosts:
        report.add(Finding(NAME, "third-party-hosts", "Pages contact third-party hosts", "low",
                           detail="Hosts contacted: " + ", ".join(ext_hosts) +
                                  ". Each learns visitor IP addresses and timing.",
                           remediation="Self-host fonts and assets so a privacy suite makes no third-party requests.",
                           cwe="CWE-359"))
    else:
        report.add(Finding(NAME, "first-party-only", "Pages make first-party requests only", "pass",
                           detail="No third-party host was contacted by any page."))
    ctx["browser_results"] = {p: {k: v for k, v in r.items() if k not in ("page", "ctx")} for p, r in results.items()}


def _index_wiring(res, report):
    """Click the real 'create free mailbox' control and confirm an address appears."""
    if not res:
        return
    page = res["page"]
    statuses = []
    page.on("response", lambda r: statuses.append(r.status) if r.url.endswith("/api/mailbox") else None)
    try:
        btn = page.locator("#btn-create, [data-action='createMailbox'], button:has-text('Create')").first
        btn.click(timeout=5000)
        page.wait_for_function(
            "() => { const t = (document.querySelector('#email-address') || {}).textContent || '';"
            " return t.includes('@'); }", timeout=10000)
        addr = page.evaluate("(document.querySelector('#email-address') || {}).textContent || ''")
        report.add(Finding(NAME, "ui-wiring-ok", "TempMail create button works in a real browser", "pass",
                           detail=f"Clicked create; mailbox address rendered ({addr.strip()[:6]}…@…)."))
    except Exception as e:
        if 429 in statuses:
            report.add(Finding(NAME, "ui-wiring-ratelimited", "Create click reached the server but was rate limited",
                               "info", detail="POST /api/mailbox returned 429 — wiring works; the IP budget was spent."))
            return
        report.add(Finding(NAME, "ui-wiring-broken", "TempMail create button did not produce a mailbox", "medium",
                           detail=str(e)[:240],
                           remediation="Check that click handlers are bound (CSP blocks inline onclick)."))
