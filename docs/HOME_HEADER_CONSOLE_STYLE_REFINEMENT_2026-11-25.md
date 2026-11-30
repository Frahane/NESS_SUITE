# NESS SUITE — Home Header Console-Style Refinement

Date: 2026-11-25
Base: `NESS_SUITE_Home_Brand_Centered_2026-11-25.zip`

## Intent

Bring the Home masthead into the same centered hero discipline used by the NESS Suite Console, while materially improving mobile scale and preventing any line wrapping or horizontal overflow.

## Final hierarchy

1. A centered, single-line PrivateNess Network lockup: brand mark plus `PrivateNess Network`.
2. A separate, full-width centered single-line kicker: `PrivateNess Network · NESS SUITE`.
3. A centered, single-line Home lockup: Home glyph plus `Home`.
4. A centered action row whose controls explicitly do not wrap.

The kicker was moved outside the icon/title flex row. This is deliberate: its previous width was constrained by the Home icon, forcing its type size down. It now receives the full content width and can be substantially more legible without wrapping.

## Responsive scale

- Network name: 20.48 px minimum at 320 px viewport; 24 px at typical 393–420 px widths.
- Kicker: 11.2 px minimum at 320 px; approximately 12.6 px at 393 px.
- Home title: 37.6 px minimum at 320 px; approximately 38.5 px at 393 px.
- Network/Home icon containers: 52–58 px depending on the breakpoint.
- All three text elements use `white-space: nowrap`.
- Header and action controls share one centered horizontal axis; action row uses `flex-wrap: nowrap`.

The stylesheet cache key was incremented to `suite-home.css?v=7`.

## Browser verification

Rendered the actual Home header markup and project stylesheet with Chromium at 320, 340, 360, 375, 393, 414, 420, 640, 720, 768, 1280 and 1920 CSS px.

At each viewport:

- no document-level horizontal overflow;
- no wrapping or clipping of the network name or kicker;
- action controls remain on one row;
- network, page lockup, Home lockup and action row centerlines differ by no more than 0.01 CSS px (subpixel layout precision).

The 320 px viewport was specifically checked: both action buttons fit on one row, the network name and kicker remain single-line, and the page header has no horizontal overflow.

This is Chromium-based layout verification using the real template markup and stylesheet; it is not a physical Android-device test.

## Regression checks

`PYTHONPATH=. pytest -q --disable-warnings --ignore=tests/test_burn_download_quota.py`:

- 201 tests passed.
- 64 subtests passed.
- `tests/test_burn_download_quota.py` remains uncollected because Werkzeug is absent from this build environment; the result must not be described as a complete-suite pass.

The excluded archive path `static/og/` remains excluded from the distributable ZIP, per the existing packaging policy. Local Open Graph assets are not deleted by the packaging process.
