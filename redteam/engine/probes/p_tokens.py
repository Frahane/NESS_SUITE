"""
TOKENS — entropy and predictability of public tokens / identifiers.

Samples opaque tokens issued by the live suite (Burn drops) and checks length,
character space and uniqueness. Weak or sequential tokens would allow
enumeration of other users' objects. URL = Uniform Resource Locator.
"""
import math
import time
from collections import Counter
from rtcore import Finding
import burn_client

NAME = "tokens"
DESC = "Opaque-token entropy, charset and collision sampling"


def run(target, report, ctx):
    toks = []
    i = 0
    attempts = 0
    while len(toks) < 8 and attempts < 30:
        attempts += 1
        t, r = burn_client.create_drop(target, f"nessrt-tok-{i}")
        i += 1
        if t:
            toks.append(t)
        elif r.status == 429:
            time.sleep(6.5)  # respect the real rate-limit window instead of faking samples
    if len(toks) < 4:
        report.add(Finding(NAME, "token-sample-skip", "Not enough tokens sampled", "info",
                           detail=f"Only {len(toks)} tokens collected (Burn may be disabled)."))
        return
    lengths = {len(t) for t in toks}
    minlen = min(lengths)
    uniq = len(set(toks)) == len(toks)
    ent = _shannon_bits(toks)
    if not uniq:
        report.add(Finding(NAME, "token-collision", "Duplicate tokens observed", "critical",
                           detail="Two drops received the same public token.",
                           remediation="Use secrets.token_urlsafe with >=16 bytes and a UNIQUE index.",
                           cwe="CWE-330"))
    elif minlen < 16 or ent < 3.5:
        report.add(Finding(NAME, "token-weak", "Public tokens have low length/entropy", "high",
                           detail=f"min length {minlen}, ~{ent:.2f} bits/char over {len(toks)} samples.",
                           remediation="secrets.token_urlsafe(18)+ (the code already does this — verify every product).",
                           cwe="CWE-330", owasp="A07:2021 Identification and Authentication Failures"))
    else:
        report.add(Finding(NAME, "token-strong", "Opaque tokens are high-entropy and unique", "pass",
                           detail=f"{len(toks)} samples, min length {minlen}, ~{ent:.2f} bits/char, no collisions."))

    # Sequential detection: consecutive tokens should share no long common prefix.
    toks_sorted = sorted(toks)
    pref = _common_prefix(toks_sorted[0], toks_sorted[-1])
    if len(pref) > max(4, minlen // 2):
        report.add(Finding(NAME, "token-sequential", "Tokens share a long common prefix", "high",
                           detail=f"Shared prefix {pref!r} across samples suggests structure/sequence.",
                           remediation="Ensure the whole token is random, not a timestamp/counter prefix.",
                           cwe="CWE-340"))


def _shannon_bits(toks):
    joined = "".join(toks)
    c = Counter(joined)
    n = len(joined)
    return -sum((v / n) * math.log2(v / n) for v in c.values()) if n else 0.0


def _common_prefix(a, b):
    out = []
    for x, y in zip(a, b):
        if x != y:
            break
        out.append(x)
    return "".join(out)
