# NESS SUITE — Red Team merge and NESS Voice UX refinement

**Date:** 2026-11-28  
**Authoritative starting point:** M5.3.1.3 — Android Native WebRTC Runtime Gate  
**Release posture:** UX merge delivered; native media gate unchanged; fresh Red Team scan not certified.

## 1. Merge strategy and regression boundary

This delivery starts from the complete M5.3.1.3 archive. The supplied Jeff/Red Team archive was treated as a candidate branch, not as a replacement tree. Its `voip.py`, native host code and parts of the Voice UI were older than M5.3.1.3 and would have discarded newer native-device, push-delivery, call-media-authority and qualification work if copied wholesale.

The merge therefore cherry-picks only the Red Team harness, its historical reference report, the locally vendored QR generator, the supplied NESS logo, and narrow HTTP hardening changes. NESS Voice UX changes were applied to the M5.3.1.3 source. No source file from the authoritative base was deleted.

**Preservation accounting (generated artifacts excluded):** the M5.3.1.3 baseline contained 233 source/project files. All 233 remain present; 217 are byte-identical, 16 are intentionally modified, 24 are added, and 0 are removed. The resulting source tree contains 257 files. The test database and Python/pytest caches created by local verification are excluded from the release archive.

## 2. NESS Voice UX delivered

### Four focused workspace views

The former long stacked workspace is reorganized into four accessible tabs:

- **Voice:** cryptographic identity, call initiation and incoming-call controls.
- **Contacts:** identity import, trust review, search, status filters and contact details.
- **Activity:** private call history and removal controls.
- **Settings:** Voice wallet, minute packages, audio/network preferences and security disclosures.

The tablist uses `role=tablist`, `role=tab`, `aria-selected`, `aria-controls` and tabpanel relationships. Arrow Left/Right and Home/End navigation is supported. The active view is remembered for the current browser tab via `sessionStorage`. Opening a disclosure or contact details panel routes the user to the tab that owns it instead of silently leaving it hidden.

### QR-first identity sharing

The Share action no longer calls `navigator.share()` or delegates to an operating-system share sheet. This removes the reported path that surfaced Copilot / Windows Store on the affected Windows installation.

Instead, NESS Voice generates a branded QR locally using the vendored `qrcode@1.5.3` browser bundle and the supplied NESS mark. Error correction level H is used. The logo is composited into the center only after both the QR matrix and local logo image are available. If the logo or canvas fails, the branded QR is not marked ready and the Save QR action stays disabled; copying the invitation link remains available.

The dialog provides:

- A scan-ready NESS-branded QR code.
- Copy invitation link.
- Save QR as PNG.
- Copy complete public identity code.
- Explicit transfer instructions and verification steps.

The identity is placed in the URL **fragment**, not the query string. The receiving page captures the fragment locally, removes the identity fragment from the address bar where history replacement is available, and pre-fills the contact import field. It does not auto-save, auto-trust or auto-call the identity. The established full-fingerprint confirmation through a separate trusted channel remains mandatory.

### How the message is sent — disclosed explicitly

NESS Voice does **not** send SMS, chat messages or email as part of identity sharing. It creates the invitation locally. People may scan the QR in person, or copy the invitation URL / public identity code and paste it into a messaging channel they choose. There is no hidden message transport or automatic third-party upload in this feature.

### Bounded browsing instead of nested/infinite lists

- Contacts display 12 records per page, with explicit Previous/Next controls. Search and status filters compose and reset pagination. The Voice call selector remains populated across every filtered page rather than only the visible 12 cards.
- Call history uses the existing server cursor (`before_id`), with 12 entries per page and explicit Newer/Older controls. The request sequence guard prevents a late response from replacing a newer page, and the loading guard blocks repeated pager actions while a request is in flight.

No call-history database contract or server pagination endpoint was changed for this UX work.

## 3. Red Team merge and HTTP hardening

The candidate Red Team self-pentest harness is merged under `redteam/`. It targets a real HTTP instance; its boot mode is designed to use a scratch database and scratch Burn/Storage directories, loopback binding, and fail-closed payment configuration. The aggressive mode was not used.

The provided 2026-11-27 HTML Red Team report is retained at `redteam/reference/` as a **historical reference only**. It is not presented as a scan of this merged archive.

Narrow hardening changes merged into the authoritative base:

- HSTS is emitted only for a direct HTTPS request or when the immediate remote peer is explicitly listed in `TRUSTED_PROXIES` and supplies `X-Forwarded-Proto: https`.
- HSTS defaults to a two-year `max-age`. `includeSubDomains` and `preload` are separately configured; subdomain coverage defaults off because it is a domain-wide operational promise and must be enabled only after every subdomain is HTTPS-only.
- Absolute Open Graph origins use the operator-specified `PUBLIC_BASE_URL`. A request-derived Host is accepted only for loopback development requests. Arbitrary public Host headers therefore cannot choose the canonical origin.
- The existing strict `/voip` CSP remains same-origin-only. The QR bundle and NESS mark are served locally; the QR workflow does not add a remote QR provider, Google Fonts dependency or additional connect destination to the Voice page.

The local QR bundle's SHA-384 SRI value was recomputed from the delivered bytes and matches the `integrity` attribute in `templates/voip.html`. The upstream package/tarball was not fetched again during this merge; `static/vendor/VENDOR.md` states this limitation instead of claiming a fresh registry provenance audit.

## 4. Findings from the supplied historical report

The supplied report described a safe-mode test against `http://127.0.0.1:5408` on 2026-11-27: score 94/100, 32 findings, 0 critical, 0 high, 0 medium, 3 low, 3 informational and 26 pass findings. Its three low findings included the Werkzeug development-server banner, third-party Google Fonts hosts, and a denylist-based Burn note HTML sanitizer. The report also noted that the oversized-body probe was skipped in safe mode and that its then-configured body ceiling was 2048 MB.

Those results must not be carried forward as a certification of this merge. A fresh safe-mode run was attempted using the merged harness and isolated launcher, but the execution did not complete within the 180-second command window and produced no current report. No aggressive probe was run. The historical report remains attached for context; the merged build still requires a successful fresh scan and review of the remaining low/informational findings.

The Red Team report's observation that the Console control plane was gated (403) is historical evidence only. The merged branch's Console gate and other routes were not re-certified by this attempted run.

## 5. Deliberate non-changes

This is not a media-engine release. The following remain unchanged:

- `nativeWebRTCMedia` remains `false` in the web platform bridge and Android host capability declaration.
- The server-side native media-engine claim route still refuses `engine=native` with HTTP 403 until the native runtime is release-qualified and has call-bound proof of ownership.
- The current WebView/WebRTC implementation remains the production media owner.
- No second PeerConnection, silent Web-to-Native transfer, native media takeover or mid-call engine switch was introduced.
- No NCH billing, ledger, payment-intent, xPub, cryptographic identity, fingerprint-trust, signaling or call-state behavior was intentionally changed.

## 6. Verification performed

Commands and observed results in this environment:

| Verification | Result |
|---|---:|
| `python -m pytest -q --ignore=tests/test_burn_download_quota.py` | **270 passed, 2 skipped, 68 subtests passed** |
| `cd native && npm test` | **57 passed, 0 failed** |
| `node --check static/js/voip.js` | Passed |
| `node --check static/vendor/qrcode-1.5.3.min.js` | Passed |
| `python -m py_compile app.py config.py` | Passed |
| Vendored QR pure matrix generation (`QRCode.create`, ECC H) | Passed; 86-byte test payload encoded as QR version 9 / 53 modules |
| Local QR bundle SHA-384 vs template SRI | Exact match |
| Base-file preservation comparison | **233/233 authoritative files retained; 0 removed** |

Limitations:

- `tests/test_burn_download_quota.py` was excluded because Werkzeug is absent in this environment. It was not counted as passing.
- Two browser tests were skipped because the managed Chromium policy blocks local test pages. No live visual browser review or mobile compositor test is claimed for this merge.
- The safe-mode Red Team scan attempt timed out and did not yield a report. No current Red Team score is claimed.
- No production HTTPS reverse proxy, live remote host-header test, Android build, native device, physical QR scan, or end-to-end two-device call was available for validation in this merge environment.
- The QR generator was exercised at its QR matrix API. Canvas rendering with the logo overlay and camera decoding still require a real browser/device acceptance test.

## 7. Operator / release checklist

Before deploying this merge:

1. Set `PUBLIC_BASE_URL` to the exact canonical HTTPS origin used by the public deployment; this preserves absolute Open Graph links without trusting request Host headers.
2. Set `TRUSTED_PROXIES` to the exact immediate reverse-proxy peer addresses. Do not trust a broad or user-controlled network range.
3. Keep `HSTS_INCLUDE_SUBDOMAINS=0` unless every subdomain under the HSTS host is permanently HTTPS-only; keep preload disabled unless its operational implications have been reviewed.
4. Run `bash redteam/ness-redteam.sh` in a controlled test environment against the merged tree, review `redteam/out/report.html` and `report.json`, and resolve or explicitly accept findings before release. Do not use `--aggressive` against production.
5. Test QR scanning and link opening with the actual deployment origin on Android 10 / target browsers. Verify that the destination pre-fills the contact field and does not auto-save or trust.
6. Confirm contact filtering/pagination, call selector availability, history Newer/Older behavior, and keyboard tab navigation on desktop and a 320–414 CSS pixel mobile range.

---

**Conclusion:** The requested NESS Voice UX work is implemented and merged into the M5.3.1.3 code line. The supplied Red Team harness is included. Source-level regression suites pass, the authoritative base files are preserved, and native media ownership remains fail-closed. A successful fresh Red Team scan and real browser/device acceptance remain outstanding release gates.
