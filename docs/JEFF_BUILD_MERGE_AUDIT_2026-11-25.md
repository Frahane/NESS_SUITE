# NESS SUITE — Jeff merge and post-merge audit

Date: 2026-11-25

## Source comparison

- Current base: `NESS_SUITE_NCH_XPub_Payment_Intent_Hardening_2026-11-24.zip` (100 files).
- Jeff source: `NESS_SUITE-2026-11-24 De JEFF.zip` (71 files).
- Consolidated tree before final audit: 129 files.
- All 100 files from the current base are present in the consolidated tree.
- Jeff contributes 27 of 28 Jeff-only files. `.si.json` is intentionally omitted: its `run` command is a placeholder `echo` and is not a valid project launcher.
- There were 31 shared-path content conflicts. The current NESS implementation was retained byte-for-byte in 28; `app.py`, `.env.example` and `README.md` were modified only for explicit Console registration/configuration/documentation. No Jeff version overwrote a shared payment, Voice, storage, navigation, theme or service-worker implementation.

## Jeff features included

- OSI L0–L7 NESS Suite Console page, route module, CSS and browser controller.
- Client-side entropy/hash analyzer.
- Console logos and Open Graph artwork.
- Cross-platform start/stop launcher and package builder.
- `.gitignore` and supporting launch assets.

## Findings discovered and corrected during final audit

1. **DNS rebinding exposure in read-only status:** the first merge checked the TCP peer for loopback but did not also validate the HTTP `Host` on `/api/console/status`. A loopback TCP connection carrying an attacker-controlled Host could therefore reach local component probes. Local diagnostics now require both a direct loopback peer and an explicit loopback Host; forwarded-IP headers are rejected. A route-handler regression test simulates the rebinding request and proves that probes do not execute.
2. **SMTP Stop was a false success:** the UI advertised Stop although the injected stop handler was a stub returning `False`, while the route reported a successful-looking “was not running”. Stop is no longer advertised; a direct stop request receives an explicit HTTP 501 until a safe SMTP lifecycle is implemented. Start remains separately advertised when aiosmtpd is installed.
3. **Unknown control configuration values:** `CONSOLE_CONTROL` is now a strict opt-in; only `1`, `true` or `yes` enables controls. Unrecognised values remain disabled. Public probes use the same strict boolean parser.
4. **Sensitive diagnostics caching:** Console HTML, status and terminal-log responses now carry `no-store` headers.
5. **Entropy analyzer resource bounds:** full-file analysis is capped at 256 MiB, Web Crypto SHA-family hashing at 64 MiB, and superseded analysis jobs stop at the next chunk boundary. No whole-file SHA operation is attempted above the explicit bound. MD5 remains chunked and is labelled as collision-broken/checksum-only.
6. **Third-party font request:** Google Fonts preconnect/stylesheet were removed from the Console. Local system-font fallbacks remain; visiting the Console no longer makes an automatic font request to Google.
7. **Launcher dependency false-positive:** after a failed `pip install`, the old launcher treated Flask + dotenv as sufficient. It now checks imports for all declared runtime dependencies (Flask/Werkzeug, aiosmtpd, dotenv, cryptography, pywebpush and bip_utils) before continuing.
8. **`.env` file permissions:** a newly generated Unix `.env` is created with mode `0600`.
9. **Packaging symlink/secret handling:** the package builder now refuses symbolic links rather than following them outside the project tree, and detects common extended private-key encodings plus labelled 64-hex secret fields in addition to its previous patterns.
10. **Stale xPub status documentation:** the previous invalid-checksum verdict referred to an earlier, differently transcribed Account xPub. Documentation now records that the Account xPub re-supplied on 2026-11-25 passed structural checks, while explicitly leaving real `/0/0..2` address-vector derivation pending. No key string was stored.

## Controls and exposure boundaries

- `CONSOLE_CONTROL=0` and `CONSOLE_PUBLIC_PROBES=0` by default.
- Console control requires explicit opt-in, direct loopback peer, loopback Host, same-origin POST, per-process token and rate limit.
- Component probes return no machine detail to non-loopback requests unless the operator deliberately sets `CONSOLE_PUBLIC_PROBES=1`.
- The Console page itself may load remotely, but does not disclose local component status or a control token to a non-loopback Host.
- SMTP Stop remains unavailable until the app owns a complete, race-safe start/stop lifecycle.
- No automatic third-party font request is made when loading the Console.

## Validation actually run after the audit fixes

- `PYTHONPATH=. pytest -q --disable-warnings --ignore=tests/test_burn_download_quota.py`: **192 passed, 64 subtests passed**.
- `python -m compileall -q .`: passed.
- `python -m py_compile scripts/launch.py scripts/package.py`: passed.
- Node syntax checks for `console.js`, `entropy.js`, `theme.js`, `suite-nav.js` and `ness-suite-runtime.js`: passed.
- POSIX shell syntax checks for start/stop and both deployment scripts: passed.
- ZIP integrity and SHA-256: recorded in the release response after packaging.
- Full `pytest` collection remains unavailable because Werkzeug is not installed in this isolated environment; `tests/test_burn_download_quota.py` was excluded and is not claimed as passed.
- Flask is not installed, so a real Flask server/browser end-to-end test could not be performed. The route guard logic was tested with a controlled route-registration harness; this does not replace a live Flask integration test.
- `bip_utils==2.9.3` is not installed and network/package access was unavailable. Actual Account xPub → `/0/0..2` derivation is not certified.
- No live PrivateNess endpoint, real payment, chain reorg, treasury sweep or production deployment test was performed.

## Release decision

**Merge integrity: accepted. Console code: hardened but not production-certified.** This archive is suitable as the consolidated source for Jeff review and continued development, not as a certification that every service or payment flow is production-ready. Preserve the explicit xPub, Voice-sales and production financial gates.
