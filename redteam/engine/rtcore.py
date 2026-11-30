"""
NESS RED TEAM — core engine (stdlib only, no third-party deps, no mocks).

This module provides the HTTP client, finding model, scoring and reporting used
by every probe. It attacks a REAL running NESS Suite instance over HTTP; it never
simulates, stubs or fakes a target. If no live target answers, probes fail loudly
rather than inventing results.

Acronyms used in this file:
  HTTP  — HyperText Transfer Protocol
  URL   — Uniform Resource Locator
  JSON  — JavaScript Object Notation
  CSP   — Content-Security-Policy (an HTTP response header)
  CWE   — Common Weakness Enumeration (weakness classification)
  OWASP — Open Worldwide Application Security Project
"""
from __future__ import annotations

import json
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field, asdict

# ── Severity model ────────────────────────────────────────────────────────
# Ordered worst → best. Weights feed the posture score (see score_posture).
SEVERITY_ORDER = ["critical", "high", "medium", "low", "info", "pass"]
SEVERITY_WEIGHT = {"critical": 35, "high": 15, "medium": 6, "low": 2, "info": 0, "pass": 0}


@dataclass
class Finding:
    probe: str                 # module that produced it, e.g. "headers"
    ident: str                 # stable short id, e.g. "csp-unsafe-inline"
    title: str
    severity: str              # one of SEVERITY_ORDER
    detail: str                # what was observed (evidence, in words)
    evidence: str = ""         # raw request/response snippet
    remediation: str = ""      # how to fix it
    cwe: str = ""              # e.g. "CWE-79"
    owasp: str = ""           # e.g. "A05:2021 Security Misconfiguration"

    def as_dict(self):
        return asdict(self)


@dataclass
class Response:
    status: int
    headers: dict
    body: bytes
    url: str
    elapsed_ms: int
    error: str = ""

    @property
    def text(self) -> str:
        try:
            return self.body.decode("utf-8", "replace")
        except Exception:
            return ""

    def json(self):
        try:
            return json.loads(self.body.decode("utf-8", "replace"))
        except Exception:
            return None

    def header(self, name: str, default="") -> str:
        for k, v in self.headers.items():
            if k.lower() == name.lower():
                return v
        return default


class Target:
    """A live NESS Suite endpoint under test. Thin urllib wrapper — no deps."""

    def __init__(self, base_url: str, timeout: float = 15.0, verify_tls: bool = True):
        self.base = base_url.rstrip("/")
        self.timeout = timeout
        self._ctx = None
        if base_url.lower().startswith("https"):
            self._ctx = ssl.create_default_context()
            if not verify_tls:
                self._ctx.check_hostname = False
                self._ctx.verify_mode = ssl.CERT_NONE

    def url(self, path: str) -> str:
        if path.startswith("http://") or path.startswith("https://"):
            return path
        if not path.startswith("/"):
            path = "/" + path
        return self.base + path

    def request(self, method: str, path: str, *, headers=None, body=None,
                json_body=None, allow_redirects=False, raw_path=False) -> Response:
        url = path if raw_path else self.url(path)
        hdrs = {"User-Agent": "NESS-RedTeam/1.0 (+self-pentest)"}
        if headers:
            hdrs.update(headers)
        data = None
        if json_body is not None:
            data = json.dumps(json_body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        elif body is not None:
            data = body.encode("utf-8") if isinstance(body, str) else body
        req = urllib.request.Request(url, data=data, method=method.upper(), headers=hdrs)
        start = time.time()
        opener_args = {"timeout": self.timeout}
        if self._ctx is not None:
            opener_args["context"] = self._ctx
        try:
            if not allow_redirects:
                opener = urllib.request.build_opener(_NoRedirect)
                with opener.open(req, **opener_args) as resp:
                    raw = resp.read()
                    return Response(resp.status, dict(resp.headers), raw, url,
                                    int((time.time() - start) * 1000))
            with urllib.request.urlopen(req, **opener_args) as resp:
                raw = resp.read()
                return Response(resp.status, dict(resp.headers), raw, url,
                                int((time.time() - start) * 1000))
        except urllib.error.HTTPError as e:
            raw = b""
            try:
                raw = e.read()
            except Exception:
                pass
            return Response(e.code, dict(e.headers or {}), raw, url,
                            int((time.time() - start) * 1000))
        except (urllib.error.URLError, TimeoutError, socket.timeout, OSError) as e:
            return Response(0, {}, b"", url, int((time.time() - start) * 1000),
                            error=str(getattr(e, "reason", e)))

    # convenience verbs
    def get(self, path, **kw):    return self.request("GET", path, **kw)
    def post(self, path, **kw):   return self.request("POST", path, **kw)
    def delete(self, path, **kw): return self.request("DELETE", path, **kw)
    def options(self, path, **kw):return self.request("OPTIONS", path, **kw)
    def head(self, path, **kw):   return self.request("HEAD", path, **kw)

    def alive(self) -> bool:
        r = self.get("/api/status")
        return r.status == 200 and isinstance(r.json(), dict)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # surface 3xx instead of following


# ── Scoring ───────────────────────────────────────────────────────────────
def score_posture(findings):
    """Return (score_0_100, grade_0_10, counts). Starts at 100, subtracts weights."""
    counts = {s: 0 for s in SEVERITY_ORDER}
    penalty = 0
    for f in findings:
        counts[f.severity] = counts.get(f.severity, 0) + 1
        penalty += SEVERITY_WEIGHT.get(f.severity, 0)
    score = max(0, 100 - penalty)
    grade = round(score / 10.0, 1)
    return score, grade, counts


class Report:
    def __init__(self, target_url: str):
        self.target_url = target_url
        self.findings: list[Finding] = []
        self.started = time.time()
        self.meta = {}

    def add(self, f: Finding):
        self.findings.append(f)
        return f

    def extend(self, fs):
        for f in fs:
            self.add(f)

    def by_severity(self):
        out = {s: [] for s in SEVERITY_ORDER}
        for f in self.findings:
            out.setdefault(f.severity, []).append(f)
        return out

    def to_json(self):
        score, grade, counts = score_posture(self.findings)
        return {
            "target": self.target_url,
            "generated": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime()),
            "duration_sec": round(time.time() - self.started, 1),
            "score": score,
            "grade": grade,
            "counts": counts,
            "meta": self.meta,
            "findings": [f.as_dict() for f in self.findings],
        }


# ── Multipart helper (stdlib only) ────────────────────────────────────────
def multipart(fields: dict, files: list) -> tuple[bytes, str]:
    """Build a multipart/form-data body. files = [(field, filename, bytes, mime)]."""
    import os as _os
    boundary = "----nessrt" + _os.urandom(12).hex()
    out = bytearray()
    for k, v in (fields or {}).items():
        out += f"--{boundary}\r\n".encode()
        out += f'Content-Disposition: form-data; name="{k}"\r\n\r\n'.encode()
        out += (str(v)).encode() + b"\r\n"
    for field, fname, data, mime in (files or []):
        out += f"--{boundary}\r\n".encode()
        out += f'Content-Disposition: form-data; name="{field}"; filename="{fname}"\r\n'.encode()
        out += f"Content-Type: {mime}\r\n\r\n".encode()
        out += (data if isinstance(data, bytes) else str(data).encode()) + b"\r\n"
    out += f"--{boundary}--\r\n".encode()
    return bytes(out), f"multipart/form-data; boundary={boundary}"
