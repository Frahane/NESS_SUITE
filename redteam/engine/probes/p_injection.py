"""
INJECTION — reflected/stored XSS, path traversal, SQLi markers, SSTI, host-header.

Exercises the real create and file-serving endpoints. XSS = Cross-Site
Scripting. SQLi = SQL Injection. SSTI = Server-Side Template Injection.
CRLF = Carriage Return Line Feed. A PASS finding means the payload was
correctly rejected or neutralised by the live server.
"""
from rtcore import Finding, multipart
import burn_client

NAME = "injection"
DESC = "XSS, path traversal, SQLi markers, SSTI, host-header injection"

XSS = "<script>alert(1)</script><img src=x onerror=alert(2)>"
DEV = "nessrt-dev-" + "a1b2c3d4e5"


def run(target, report, ctx):
    _mailbox_customlocal(target, report)
    _burn_note_stored_xss(target, report)
    _path_traversal(target, report)
    _sqli_markers(target, report)
    _ssti(target, report)
    _host_header(target, report)


def _mailbox_customlocal(target, report):
    # custom_local feeds the generated address; a paid-only field on free plan
    # should be refused, and metacharacters must never reflect unescaped.
    r = target.post("/api/mailbox", headers={
        "Content-Type": "application/x-www-form-urlencoded", "X-Device-Id": DEV},
        body="plan=free&custom_local=" + "ab%3Cscript%3E")
    txt = r.text
    if "<script>" in txt:
        report.add(Finding(
            NAME, "xss-mailbox-local", "Mailbox custom_local reflects raw HTML", "high",
            detail="A <script> metacharacter survived into the response body.",
            evidence=txt[:200],
            remediation="Validate custom local-part against ^[a-z0-9._-]+$ and reject on mismatch.",
            cwe="CWE-79", owasp="A03:2021 Injection"))
    else:
        report.add(Finding(NAME, "xss-mailbox-ok", "Mailbox custom_local rejects/escapes metachars",
                           "pass", detail="No raw HTML reflected from custom_local."))


def _burn_note_stored_xss(target, report):
    # Burn content is end-to-end encrypted: the server stores an opaque ciphertext
    # + envelope and never sees the note plaintext. So there is no SERVER-side note
    # sanitisation point. Create a real E2E drop to confirm the server stores only
    # ciphertext, then flag the residual CLIENT-side rendering risk.
    if not burn_client.have_real_crypto():
        report.add(Finding(NAME, "burn-note-skip", "cryptography module unavailable for E2E drop",
                           "info", detail="Install 'cryptography' to exercise the real Burn envelope."))
        return
    token, r = burn_client.create_drop(target, DEV, filename="note.bin")
    if not token:
        report.add(Finding(NAME, "burn-note-skip", "Could not create E2E Burn drop", "info",
                           detail=f"create status {r.status}: {r.text[:140]}"))
        return
    rv = target.get("/api/burn/" + token)
    served = rv.text
    plaintext_leaked = "redteam-plaintext-probe" in served or XSS in served
    if plaintext_leaked:
        report.add(Finding(
            NAME, "burn-note-plaintext", "Burn server exposed decrypted content", "critical",
            detail="The server returned note/file plaintext — E2E confidentiality is broken.",
            evidence=served[:200],
            remediation="Never decrypt server-side; store and serve only the ciphertext envelope.",
            cwe="CWE-311", owasp="A02:2021 Cryptographic Failures"))
    else:
        report.add(Finding(NAME, "burn-e2e-ok", "Burn stores opaque ciphertext (server is zero-knowledge of notes)",
                           "pass", detail="Server returned only the encrypted envelope; no plaintext/script leaked."))
        csp = target.get("/burn").header("Content-Security-Policy")
        script = ""
        for part in csp.split(";"):
            part = part.strip()
            if part.startswith("script-src"):
                script = part
        if not csp or "'unsafe-inline'" in script:
            report.add(Finding(
                NAME, "burn-note-client-render", "Burn notes rendered as HTML under a permissive CSP", "medium",
                detail=("Notes are E2E-encrypted, so sanitisation happens only in the browser (burn.js "
                        "sanitizeNoteHtml, a denylist DOMParser filter) AFTER decryption, and the live /burn "
                        f"CSP ({script or 'none'}) lets a sanitiser bypass execute script."),
                remediation=("Set script-src 'self' on /burn (no 'unsafe-inline'), move to an allowlist "
                             "sanitiser, and use textContent where rich formatting is not required."),
                cwe="CWE-79", owasp="A03:2021 Injection"))
        else:
            report.add(Finding(
                NAME, "burn-note-sanitiser", "Burn note sanitiser is a denylist (contained by strict CSP)", "low",
                detail=("Decrypted notes are rendered as HTML through a denylist DOMParser filter. The live "
                        f"/burn CSP ({script}) blocks script execution, so a bypass is limited to HTML/CSS "
                        "injection (layout spoofing, styled phishing text) rather than XSS."),
                remediation="Switch sanitizeNoteHtml to an allowlist of tags/attributes for defence in depth.",
                cwe="CWE-79", owasp="A03:2021 Injection"))


def _path_traversal(target, report):
    # File-serving endpoints key on an opaque token + integer index. Try to break
    # out with traversal in the token position and over/negative indices.
    probes = [
        "/api/storage/..%2f..%2f..%2fetc%2fpasswd/file/0",
        "/api/burn/..%2f..%2f..%2fetc%2fpasswd/file/0",
        "/api/storage/" + ("A" * 8) + "/file/999999",
        "/api/burn/%2e%2e%2f%2e%2e%2fconfig.py/file/0",
    ]
    hit = False
    for p in probes:
        r = target.get(p, headers={"X-Device-Id": DEV})
        b = r.text.lower()
        if "root:x:0:0" in b or ("import " in b and "def " in b and r.status == 200):
            hit = True
            report.add(Finding(
                NAME, "path-traversal", "Path traversal via file endpoint", "critical",
                detail=f"{p} returned host file contents.",
                evidence=r.text[:200],
                remediation="Resolve the final path and assert it stays within the object directory; "
                            "the token charset filter already helps — verify os.path.realpath containment.",
                cwe="CWE-22", owasp="A01:2021 Broken Access Control"))
    if not hit:
        report.add(Finding(NAME, "path-traversal-ok", "File endpoints resist path traversal", "pass",
                           detail="Traversal tokens/indices returned no host files (opaque-token + index design)."))


def _sqli_markers(target, report):
    # Token lookups are parameterised; a single quote must not raise a SQL error.
    for base in ("/api/burn/", "/api/invoice/", "/api/storage/", "/api/mailbox/"):
        r = target.get(base + "x%27%22%29%3B--", headers={"X-Device-Id": DEV})
        b = r.text.lower()
        if any(m in b for m in ("sqlite3.", "operationalerror", "unrecognized token",
                                "syntax error", "sql error")):
            report.add(Finding(
                NAME, "sqli-" + base.strip("/").replace("/", "_"),
                f"SQL error leaked from {base}", "high",
                detail="A quote/semicolon token produced a SQL error string.",
                evidence=r.text[:200],
                remediation="Use parameterised queries everywhere (the codebase already does for "
                            "most paths) and never surface raw DB errors.",
                cwe="CWE-89", owasp="A03:2021 Injection"))
            return
    report.add(Finding(NAME, "sqli-ok", "No SQL errors from quote/semicolon fuzzing", "pass",
                       detail="Token lookups appear parameterised; no SQL error leakage."))


def _ssti(target, report):
    r = target.post("/api/mailbox", headers={
        "Content-Type": "application/x-www-form-urlencoded", "X-Device-Id": DEV},
        body="plan=free&custom_local=" + "a%7B%7B7%2a7%7D%7D")  # a{{7*7}}
    if "49" in r.text and "a49" in r.text.replace(" ", ""):
        report.add(Finding(
            NAME, "ssti", "Template expression evaluated (SSTI)", "critical",
            detail="{{7*7}} rendered as 49 — server-side template injection.",
            evidence=r.text[:160],
            remediation="Never pass user input through a template renderer; use static templates + JSON.",
            cwe="CWE-1336", owasp="A03:2021 Injection"))
    else:
        report.add(Finding(NAME, "ssti-ok", "No server-side template evaluation of input", "pass",
                           detail="{{7*7}} was not evaluated."))


def _host_header(target, report):
    # Absolute Open Graph (OG) URLs must not be built from attacker-chosen host data.
    variants = [
        ({"Host": "evil.attacker.example"}, "evil.attacker.example"),
        ({"Host": "evil.localhost"}, "evil.localhost"),
        ({"Host": "localhost.evil.example"}, "localhost.evil.example"),
        ({"X-Forwarded-Host": "evil.attacker.example"}, "evil.attacker.example"),
    ]
    reflected = []
    for hdrs, marker in variants:
        for page in ("/burn", "/"):
            r = target.get(page, headers=hdrs)
            if marker in r.text:
                reflected.append(f"{list(hdrs)[0]}: {marker} on {page}")
                break
    if reflected:
        report.add(Finding(
            NAME, "host-header", "Reflected Host header in page/OG metadata", "medium",
            detail="Attacker host data appeared in the response (cache-poisoning / OG spoofing): "
                   + "; ".join(reflected),
            evidence=reflected[0],
            remediation="Set PUBLIC_BASE_URL and build absolute URLs only from it; never from Host/X-Forwarded-Host.",
            cwe="CWE-644", owasp="A05:2021 Security Misconfiguration"))
    else:
        report.add(Finding(NAME, "host-header-ok", "Host header not reflected into content", "pass",
                           detail=f"{len(variants)} forged Host/X-Forwarded-Host variants were not reflected."))
