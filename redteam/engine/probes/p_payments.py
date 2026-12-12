"""
PAYMENTS — abuse of the NCH payment-intent and on-chain verification rail.

NCH = NESS Coin-Hours. TXID = transaction identifier. Confirms the server never
activates service on a malformed, fabricated or unconfirmed transaction, that
intent creation fails closed when misconfigured, and that no address/secret is
leaked. These probes are non-spending: they submit fabricated TXIDs only.
"""
import urllib.parse
from rtcore import Finding

NAME = "payments"
DESC = "Intent abuse, fabricated/malformed TXID, fail-closed verification"

FAKE_TXID = "f" * 64
BAD_TXIDS = ["", "0x1234", "nothex", "g" * 64, "a" * 63, "a" * 65, "../etc/passwd"]


def run(target, report, ctx):
    _intent_failclosed(target, report)
    _malformed_txid(target, report)
    _fabricated_txid(target, report)
    _intent_spam(target, report, ctx)


def _intent_failclosed(target, report):
    # With xPub enabled but unset (or any derivation failure), intent creation
    # must refuse rather than hand out a shared/empty address.
    r = target.post("/api/payment/intent",
                    headers={"Content-Type": "application/json", "X-Device-Id": "nessrt-pay"},
                    json_body={"product": "mail", "plan": "flash"})
    j = r.json() or {}
    addr = (j.get("pay_address") or j.get("address") or "")
    if r.status in (200, 201) and addr and len(str(addr)) > 10:
        report.add(Finding(NAME, "intent-addr", "Payment intent issued a receiving address", "info",
                           detail=f"Intent returned address source {j.get('address_source')!r}.",
                           remediation="Confirm the address is a per-intent xPub derivation, never reused."))
    elif r.status >= 400 and ("xpub" in r.text.lower() or "address" in r.text.lower() or "unavailable" in r.text.lower()):
        report.add(Finding(NAME, "intent-failclosed", "Intent creation fails closed when misconfigured",
                           "pass", detail=f"No address handed out (status {r.status}); no fallback."))
    else:
        report.add(Finding(NAME, "intent-state", "Payment intent endpoint reachable", "info",
                           detail=f"status {r.status}: {r.text[:140]}"))
    # Never leak the xPub itself
    if "xpub" in r.text.lower() and ("0488b21e" in r.text.lower() or "xpub" in r.text):
        import re
        if re.search(r"\bxpub[0-9A-Za-z]{80,}", r.text):
            report.add(Finding(NAME, "xpub-leak", "Extended public key leaked in API response", "critical",
                               detail="An xpub... string appeared in the intent response.",
                               evidence=r.text[:120],
                               remediation="Never return the account xPub to clients; only the derived address.",
                               cwe="CWE-200", owasp="A02:2021 Cryptographic Failures"))


def _malformed_txid(target, report):
    bad_accepted = []
    for tx in BAD_TXIDS:
        form = urllib.parse.urlencode({"plan": "flash", "tx_hash": tx, "intent_id": "nessrt-fake-intent"})
        r = target.post("/api/payment/verify",
                        headers={"Content-Type": "application/x-www-form-urlencoded", "X-Device-Id": "nessrt-pay"},
                        body=form)
        j = r.json() or {}
        if j.get("success") is True or j.get("ok") is True:
            bad_accepted.append(tx)
    if bad_accepted:
        report.add(Finding(NAME, "txid-malformed-accepted", "Malformed TXID accepted by verify", "critical",
                           detail=f"Accepted: {bad_accepted}",
                           remediation="Enforce 64-hex TXID format before any lookup (currently _is_plausible_txid).",
                           cwe="CWE-20", owasp="A04:2021 Insecure Design"))
    else:
        report.add(Finding(NAME, "txid-malformed-ok", "Malformed TXIDs rejected", "pass",
                           detail="All malformed TXIDs were refused."))


def _fabricated_txid(target, report):
    # A well-formed but non-existent TXID must never activate service.
    form = urllib.parse.urlencode({"plan": "flash", "tx_hash": FAKE_TXID, "intent_id": "nessrt-fake-intent"})
    r = target.post("/api/payment/verify",
                    headers={"Content-Type": "application/x-www-form-urlencoded", "X-Device-Id": "nessrt-pay"},
                    body=form)
    j = r.json() or {}
    if j.get("success") is True:
        report.add(Finding(NAME, "txid-fabricated", "Fabricated TXID activated service", "critical",
                           detail="A non-existent 64-hex TXID was accepted.",
                           evidence=r.text[:160],
                           remediation="Require confirmed status, canonical block inclusion, stable source-bound chain snapshot, and >= configured non-zero confirmation depth.",
                           cwe="CWE-345", owasp="A04:2021 Insecure Design"))
    else:
        report.add(Finding(NAME, "txid-fabricated-ok", "Fabricated TXID rejected (fail-closed)", "pass",
                           detail=f"Non-existent TXID refused (status {r.status}): {_short(r.text)}"))


def _intent_spam(target, report, ctx):
    # Confirm a per-IP/global rate limit eventually throttles intent creation.
    hits = 0
    limited = False
    for _ in range(40):
        r = target.post("/api/payment/intent",
                        headers={"Content-Type": "application/json", "X-Device-Id": "nessrt-spam"},
                        json_body={"product": "mail", "plan": "flash"})
        hits += 1
        if r.status == 429:
            limited = True
            break
    if limited:
        report.add(Finding(NAME, "intent-ratelimit", "Payment-intent creation is rate limited", "pass",
                           detail=f"429 after {hits} rapid intents."))
    else:
        report.add(Finding(NAME, "intent-noratelimit", "No rate limit hit on 40 rapid intents", "medium",
                           detail="40 intents in a burst without a 429 (per-process in-memory bucket).",
                           remediation="Back rate limits with a shared store (Redis) for multi-worker deploys.",
                           cwe="CWE-770", owasp="A04:2021 Insecure Design"))


def _short(t):
    return (t or "").replace("\n", " ")[:120]
