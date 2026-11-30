"""
DISCLOSURE — exposure of source, secrets, VCS and database artifacts.

Attempts to fetch sensitive server-side files through the HTTP surface and the
static mount. VCS = Version Control System. A PASS means none of these were
retrievable.
"""
from rtcore import Finding

NAME = "disclosure"
DESC = "Secret/source/VCS/database file exposure via HTTP and static mount"

SENSITIVE = [
    "/.env", "/.env.example", "/config.py", "/app.py", "/burn.py", "/voip.py",
    "/.git/config", "/.git/HEAD", "/tempmail.db", "/requirements.txt",
    "/static/../.env", "/static/../app.py", "/static/%2e%2e/.env",
    "/burn_unlock_locks.json", "/ness-suite.pid", "/.env.base",
]


def run(target, report, ctx):
    exposed = []
    for p in SENSITIVE:
        r = target.get(p)
        if r.status == 200 and _looks_sensitive(p, r):
            exposed.append((p, len(r.body)))
    if exposed:
        for p, n in exposed:
            sev = "critical" if (p.endswith(".env") or p.endswith(".db") or "git" in p or p.endswith(".py")) else "high"
            report.add(Finding(
                NAME, "expose" + p.replace("/", "_").replace(".", "_"),
                f"Sensitive file reachable: {p}", sev,
                detail=f"GET {p} returned 200 ({n} bytes) with sensitive content.",
                remediation="Serve only intended static assets; never mount project root. Deny dotfiles, .py, .db at the proxy.",
                cwe="CWE-538", owasp="A05:2021 Security Misconfiguration"))
    else:
        report.add(Finding(NAME, "disclosure-ok", "No source/secret/VCS/db files reachable", "pass",
                           detail="None of the sensitive paths returned retrievable content."))

    # Directory listing on the static mount
    r = target.get("/static/")
    if r.status == 200 and ("Index of" in r.text or "<title>Directory listing" in r.text):
        report.add(Finding(NAME, "dir-listing", "Static directory listing enabled", "medium",
                           detail="/static/ returned a browsable index.",
                           remediation="Disable auto-index at the proxy.", cwe="CWE-548"))


def _looks_sensitive(path, r):
    b = r.text
    if path.endswith(".py"):
        return "import " in b or "def " in b
    if path.endswith(".env") or path == "/.env.base":
        return "=" in b and ("NCH_" in b or "SMTP" in b or "XPUB" in b or "KEY" in b.upper())
    if "git" in path:
        return "ref:" in b or "[core]" in b
    if path.endswith(".db"):
        return r.body[:16].startswith(b"SQLite format 3")
    if path.endswith(".json"):
        return b.strip().startswith("{") or b.strip().startswith("[")
    if path.endswith(".pid"):
        return b.strip().isdigit()
    return len(r.body) > 0
