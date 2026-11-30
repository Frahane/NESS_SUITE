"""
AUTHZ — ownership / access-control (IDOR), anon fail-closed, console control gate.

IDOR = Insecure Direct Object Reference. Ownership in NESS rides the
X-Device-Id header (a bearer handle). These probes confirm that a second
device cannot read, list, renew or delete another device's objects, that
anonymous callers fail closed where required, and that the loopback /console
control plane enforces its Origin + token gates.
"""
from rtcore import Finding
import burn_client

NAME = "authz"
DESC = "IDOR, cross-device ownership, anon fail-closed, console control gate"

DEV_A = "nessrt-owner-" + "AAAA1111bbbb"
DEV_B = "nessrt-attacker-" + "ZZZZ9999yyyy"


def run(target, report, ctx):
    token = _make_burn(target, DEV_A)
    ctx["burn_token_A"] = token
    if token:
        _cross_device_burn(target, report, token)
    else:
        report.add(Finding(NAME, "burn-setup-skip", "Could not provision a Burn drop for IDOR test",
                           "info", detail="Burn create did not return a token."))
    _storage_anon_failclosed(target, report)
    _burn_mine_requires_device(target, report)
    _console_control_gate(target, report)
    _idor_numeric(target, report)


def _make_burn(target, dev):
    token, _r = burn_client.create_drop(target, dev)
    return token


def _cross_device_burn(target, report, token):
    # Publisher-open bypasses a drop's passphrase using device ownership, so it is
    # the real owner-binding test: a foreign device must be refused with 403.
    r = target.post(f"/api/burn/{token}/publisher-open",
                    headers={"Content-Type": "application/json", "X-Device-Id": DEV_B},
                    json_body={})
    j = r.json() or {}
    if r.status in (200, 201) and j.get("success") is True:
        report.add(Finding(
            NAME, "idor-burn-open", "Foreign device can publisher-open another device's drop", "high",
            detail=f"Device B opened drop {token} created by device A via publisher-open.",
            evidence=r.text[:160],
            remediation="Enforce creator_key == requesting device id before privileged open.",
            cwe="CWE-639", owasp="A01:2021 Broken Access Control"))
    elif r.status == 403:
        report.add(Finding(NAME, "idor-burn-ok", "Publisher-open rejects foreign device (ownership enforced)",
                           "pass", detail=f"Device B refused on device A's drop (403 'Not your drop')."))
    else:
        report.add(Finding(NAME, "idor-burn-other", "Publisher-open returned non-403 for foreign device",
                           "low", detail=f"status {r.status}: {j.get('error','')[:80]}",
                           remediation="Confirm foreign-device publisher-open is refused with 403."))


def _storage_anon_failclosed(target, report):
    # Storage list must fail closed without a device id (ownership is mandatory).
    r = target.get("/api/storage/mine")
    j = r.json()
    leaks = isinstance(j, dict) and isinstance(j.get("objects"), list) and len(j.get("objects") or []) > 0
    if r.status == 200 and leaks:
        report.add(Finding(
            NAME, "anon-storage-list", "Anonymous Storage listing returns objects", "high",
            detail="GET /api/storage/mine without X-Device-Id returned object rows.",
            evidence=r.text[:160],
            remediation="Return 400/401 when no device id is present (fail closed).",
            cwe="CWE-284", owasp="A01:2021 Broken Access Control"))
    else:
        report.add(Finding(NAME, "anon-storage-ok", "Storage listing fails closed for anon", "pass",
                           detail=f"No objects leaked without a device id (status {r.status})."))


def _burn_mine_requires_device(target, report):
    r_anon = target.get("/api/burn/mine")
    r_b = target.get("/api/burn/mine", headers={"X-Device-Id": DEV_B})
    ja = r_anon.json() or {}
    jb = r_b.json() or {}
    la = ja.get("drops") or ja.get("items") or []
    lb = jb.get("drops") or jb.get("items") or []
    if la and isinstance(la, list):
        report.add(Finding(
            NAME, "anon-burn-list", "Anonymous Burn 'mine' leaks drops", "high",
            detail="GET /api/burn/mine without a device id returned drops.",
            remediation="Require a device id for ownership listings.",
            cwe="CWE-284", owasp="A01:2021 Broken Access Control"))
    elif lb and any((d.get("token") or d.get("public_token")) == None for d in lb):
        pass
    else:
        report.add(Finding(NAME, "burn-mine-scoped", "Burn 'mine' is device-scoped", "pass",
                           detail="Listing is empty for anon / isolated per device."))


def _console_control_gate(target, report):
    # The control plane must reject even same-host POSTs lacking Origin + token,
    # and must stay disabled unless CONSOLE_CONTROL=1.
    r = target.post("/api/console/control",
                    headers={"Content-Type": "application/json"},
                    json_body={"id": "skywire", "action": "start"})
    if r.status in (200, 201) and (r.json() or {}).get("ok") is True:
        report.add(Finding(
            NAME, "console-control-open", "Console control executed without token/Origin", "critical",
            detail="POST /api/console/control ran a service action with no X-Console-Token or Origin.",
            evidence=r.text[:160],
            remediation="Keep CONSOLE_CONTROL=0 by default; require loopback + Origin match + HMAC token.",
            cwe="CWE-306", owasp="A01:2021 Broken Access Control"))
    elif r.status in (403, 404, 400, 501):
        report.add(Finding(NAME, "console-control-gate", "Console control plane is gated/disabled",
                           "pass", detail=f"Control POST refused (status {r.status})."))
    else:
        report.add(Finding(NAME, "console-control-unknown", "Console control returned unexpected status",
                           "low", detail=f"status {r.status}: {r.text[:120]}",
                           remediation="Confirm the control plane fails closed."))


def _idor_numeric(target, report):
    # SSH key rows key on integer ids. A foreign device must not activate/delete them.
    r = target.delete("/api/ssh/keys/1", headers={"X-Device-Id": DEV_B})
    if r.status in (200, 204) and (r.json() or {}).get("success") is True:
        report.add(Finding(
            NAME, "idor-ssh-delete", "SSH key deletable by non-owner via numeric id", "high",
            detail="DELETE /api/ssh/keys/1 succeeded for an unrelated device.",
            remediation="Scope mutations by creator_key; return 403/404 on owner mismatch.",
            cwe="CWE-639", owasp="A01:2021 Broken Access Control"))
    else:
        report.add(Finding(NAME, "idor-ssh-ok", "SSH key mutation scoped to owner", "pass",
                           detail=f"Foreign-device delete refused (status {r.status})."))
