# NESS SUITE — Home branding and install identity refinement

Date: 2026-11-25

## Changes

- Replaced the Home page's house-shaped SVG mark with the user-provided PrivateNess Network `logo.png`, trimmed to its alpha bounds and rendered inside the existing brand tile.
- Added a dedicated NESS SUITE install-icon set: transparent `any` icons (192/512), a 512px maskable icon with a neutral background and safe-zone padding, a 180px Apple touch icon, and a monochrome notification badge.
- Changed the PWA manifest icons from NESS Voice branding to NESS Suite branding. The application `id` (`/voip`) and `start_url` (`/suite`) remain unchanged to avoid changing installed-app identity or launch behavior.
- Applied the Suite Apple touch icon to all first-party templates, including replacing the Voice page's Apple touch icon reference. Voice incoming-call notifications remain Voice-branded; Suite service-event notifications use Suite branding.
- Normalized Home service glyph containers from baseline-sensitive grid rendering to fixed flex centering, 40px tiles and 21px SVG glyphs. Added a small-screen kicker adjustment to avoid wrapping the brand label.
- Bumped the Home stylesheet cache version.


## Verification

- `PYTHONPATH=. pytest -q --disable-warnings --ignore=tests/test_burn_download_quota.py`: 198 passed, 64 subtests passed.
- Python compileall: passed.
- Node syntax checks for `suite-nav.js`, `ness-suite-runtime.js`, and `service-worker.js`: passed.
- Manifest JSON, declared icon files and exact dimensions: validated.
- Apple touch icon presence and uniqueness in all templates: validated.
- Home logo image loaded in Chromium; mobile viewport screenshot and logo/icon bounding boxes rendered and inspected.
- ZIP integrity: passed.
- The test `tests/test_burn_download_quota.py` remains excluded from this run because Werkzeug is unavailable in the environment. The rendered preview used a static template with local styles/assets; it is not a full live Flask/mobile-device test.


## Follow-up refinement — 2026-11-25

- Restored the dedicated Home SVG glyph next to the `Home` heading; the supplied PrivateNess/NESS mark is now a separate brand mark, not a replacement for the page glyph.
- Rebuilt the header hierarchy as three aligned levels: `PrivateNess Network`, `PrivateNess Network · NESS SUITE`, and the Home page heading. The brand mark is centred in its own fixed square grid tile.
- Added `ness-suite-network-mark-128.png`, regenerated from the original user-provided transparent `logo.png`, with alpha bounds trimmed and transparent square padding.
- Root cause of the service-glyph misalignment: the generic selector `.suite-card span` had greater specificity than `.suite-card-icon`, overriding its display mode and injecting a `margin-top: 4px`. The corrected selector `.suite-card .suite-card-icon` deliberately outranks the generic span rule; both tile and SVG now use zero margins and explicit CSS Grid centring.
- Consolidated Home CSS into a single coherent stylesheet instead of accumulating contradictory overrides; bumped Home stylesheet cache key to `v=4`.
- Kept the PWA manifest identity, `/suite` start URL, service-worker notification routing, per-service assets, and the `static/og/` packaging exclusion unchanged.

- Follow-up visual pass aligned the NESS-logo tile and Home-SVG tile to identical column widths at desktop, standard mobile, and narrow mobile breakpoints. Their text baselines now share an exact common left edge.

## Brand lockup centring correction — 2026-11-25

The previous pass aligned the logo image and brand name vertically, but the *combined lockup* still occupied the left side of the header. That did not satisfy the requested horizontal centring.

- The `.suite-network-lockup` is now centred against the full Home header using a positioned header anchor and `left: 50%` / `translateX(-50%)`. It is not centred inside the leftover flex space beside the action buttons; this avoids the common optical-offset bug caused by asymmetric header columns.
- The network mark and text remain one non-wrapping flex group with `align-items: center` and `justify-content: center`. The Home heading remains a separate, left-aligned page identifier below it.
- `PrivateNess Network` was increased from `0.88rem` to `1.1rem` on desktop, `1.04rem` on standard mobile, and `0.98rem` on narrow mobile, with stronger weight and tighter tracking.
- The header reserves a deliberate 58px first row for the centered brand. The fixed theme control remains above it, so no horizontal padding hack or content offset is required.
- Home CSS cache key advanced to `v=5`.

### Browser geometry verification

Chromium renders at 320, 350, 351, 393, 420, 421, 720, 721, 768 and 1280 CSS pixels measured:

- Combined brand-lockup horizontal centre delta: `0px` at all four widths.
- Logo tile / brand-name vertical centre delta: `0px` at all four widths.
- Network lockup / Home row collision: none.
- Home title / action-row collision at the 720px desktop/mobile breakpoint: none.
- Document horizontal overflow: none.

The browser pass used the exact Home template, CSS files and generated network-mark asset served from a local static render. It is not a live Flask server or a physical Android-device test.

### Test suite

- `PYTHONPATH=. pytest -q --disable-warnings --ignore=tests/test_burn_download_quota.py`: 200 passed, 64 subtests passed.
- `tests/test_burn_download_quota.py` remains uncollected because Werkzeug is not installed in this isolated build environment.


## Follow-up — centred Home hero (2026-11-25)

The Home masthead now follows the NESS Suite Console hero composition: the PrivateNess Network mark/name, the Home icon/title lockup, and action controls share one centred vertical axis. The former absolutely positioned network lockup and left-anchored page title were removed. Mobile typography and marks are deliberately larger, but the brand name, kicker and action row are kept on a single line; the action controls use `flex-wrap: nowrap`. Responsive font sizing is bounded for narrow 320 px devices. `suite-home.css` is cache-busted to v6.

Visual validation is performed at 320, 360, 393, 420, 720, 768, 1280 and 1920 CSS pixels. This is a browser-layout validation, not a claim of physical-device testing.


## Follow-up — Console-style centered mobile masthead (2026-11-25)

Refined the Home masthead to mirror the centered NESS Suite Console hero: a centered PrivateNess Network logo/name row, a separate full-width centered `PrivateNess Network · NESS SUITE` kicker, then a centered Home icon/title row. Separating the kicker from the icon/title pair gives it usable width on narrow screens, so it can be materially larger without wrapping or clipping. Network name, kicker and Home title are single-line; Home action buttons explicitly use `flex-wrap: nowrap`. Mobile network and page marks are 52–58 px and the title scales from 2.2 rem upward. Stylesheet cache key is now v7.


## Final mobile scale pass

After the full-width kicker was separated from the Home icon/title row, mobile type was increased again: the narrow-phone lower bounds are 20.48 px for the network name, 11.2 px for the kicker and 37.6 px for Home. All three strings remain non-wrapping; their container geometry is verified rather than relying on visual estimates.
