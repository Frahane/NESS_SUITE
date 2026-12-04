# NESS SUITE — M5.3.1.11
## NESS BURN Developer Platform — UX hierarchy and progressive disclosure

**Baseline:** M5.3.1.10 — Burn API Runtime Hardening  
**Release date:** 2026-12-01  
**Status:** UI source delivered; API production status remains blocked pending the M5.3.1.10 release gates.

## Executive decision

M5.3.1.11 reduces the vertical footprint and visual noise of the NESS BURN Developer Platform without changing its API contract, payment logic, license semantics, credential handling, or server-side feature switches. The purchase/renewal path remains visible. Secondary platform workspaces are now native HTML disclosure sections and remain collapsed by default.

This is a presentation and interaction-structure release, not a production-readiness upgrade. It does not qualify NCH settlement, live webhooks, live Flask route behavior, backups, deployment or horizontal scaling.

## UX changes delivered

1. **Persistent purchase entry point.** The API Month price, sale state, short product description and subscription form remain visible without first opening an accordion.
2. **Progressive disclosure.** Plan limits/security model, license management, per-key analytics, signed webhooks and the developer sandbox are grouped into native `<details>/<summary>` sections. They are collapsed by default, have descriptive secondary text, and require no JavaScript to expand/collapse.
3. **Operator readiness guidance on demand.** The paused/open state remains visible. Detailed blockers and exact `.env` remediation steps are tucked behind a focused “View setup requirements” disclosure.
4. **Reduced visual noise.** Removed the sequence of heavy always-visible metric cards and repetitive feature chrome from the first view. Hero capability labels are quieter, section labels are shorter, and disclosure rows use a restrained hierarchy rather than multiple brightly bordered cards.
5. **Interaction clarity.** Expanded states have clear surface separation and a chevron affordance; focus-visible outlines are explicit. Reduced-motion users do not receive accordion transitions.
6. **Responsive behavior.** Mobile layouts collapse to one-column input and content flows while quota metrics use a compact two-column grid. Existing hidden one-time credential panels preserve their `[hidden]` contract.

## Compatibility and implementation boundaries

- Existing DOM IDs used by `static/js/burn.js` were preserved. The DOM audit also caught and fixed a pre-existing selector mismatch for webhook event checkboxes: the fieldset now exposes the `burn-api-webhook-events` ID expected by the event collector.
- The purchase/renewal form, payment intent, recovery secret acknowledgement, one-time API key display, license status/rotation/revocation, analytics, webhook and sandbox event hooks remain intact.
- Every new primary disclosure is a semantic native `<details>` with a `<summary>` and no forced-open `open` attribute.
- The existing inner advanced-action disclosure for key rotation/revocation remains nested within license management.
- The Burn stylesheet cache key is incremented from `v=5` to `v=6` so clients do not retain the old layout.
- No server-side Python API behavior, database schema, payment processing, credentials, OpenAPI schema or `.env` activation defaults were changed.

## Verification performed

| Check | Result |
|---|---:|
| Focused Developer API UI/configuration tests | 20 passed |
| Full collectable Python suite (`python -m pytest -q --ignore=tests/test_burn_download_quota.py`) | 435 passed, 9 skipped, 79 subtests passed |
| Node test suite (`node --test tests/*.js`) | 5 passed, 0 failed |
| JavaScript syntax (`node --check static/js/burn.js`) | PASS |
| Jinja template compilation | PASS |
| DOM ID uniqueness audit | PASS — no duplicate IDs in `templates/burn.html` |
| Disclosure structure audit | PASS — each primary disclosure has one summary and is collapsed by default |
| API JavaScript selector-to-DOM audit | PASS — 45 API selector IDs resolved |
| Existing runtime-hook ID preservation | PASS |
| Python compile smoke check | PASS |

The 9 Python skips are inherited environment limitations from the M5.3.1.10 baseline. The `tests/test_burn_download_quota.py` module remains uncollectable because `werkzeug.test` is absent; it was explicitly excluded and is not represented as passing. Seven Flask/Werkzeug route tests and two Chromium-dependent tests remain skipped. A visual Chromium run was attempted during this release, but this managed runtime blocks local file and localhost navigation (`ERR_BLOCKED_BY_ADMINISTRATOR`) and the standalone headless process did not complete. Therefore a rendered screenshot and actual browser interaction run are **not claimed**. HTML/Jinja, DOM structure, stylesheet responsive/focus/reduced-motion contracts and existing functional test suites were verified instead.

## Production gate — unchanged

M5.3.1.11 does not change the M5.3.1.10 decision: NESS BURN paid Developer API sales, webhooks and sandbox are not approved for production by this source-only release. Keep the corresponding server switches and secrets configured according to the previous production gate. Before opening sales, qualify the real Flask/Werkzeug routes, NCH settlement, HTTPS webhook receiver and DNS/TLS behavior, backup/restore, operational monitoring and the actual deployment topology.

## Files changed

- `templates/burn.html` — platform hierarchy, native disclosures, concise readiness summary and stylesheet cache bump.
- `static/css/burn.css` — disclosure layout, mobile refinements, focus-visible and reduced-motion treatment, lower-noise visual hierarchy.
- `tests/test_burn_api_configuration_ui.py` — disclosure, IDs, runtime-hook and responsive/focus regression tests.
- `tests/test_frontend_contracts.py` — updated stylesheet cache contract.
- `README.md` — release reference and UX behavior note.
- `docs/NESS_SUITE_M5_3_1_11_BURN_API_DEVELOPER_UX_2026-12-01.json` — machine-readable release and file-hash manifest.

**Release decision:** source delivered; UX regression suite passed; browser screenshot qualification incomplete due environment policy; API production gate remains blocked.
