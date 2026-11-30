"""Chromium visual contract for the focused NESS Voice call surface.

Renders the shipped voip.css against the call-modal DOM contract with page.set_content,
so it does not navigate to network/file URLs. This is not a physical-device compositor test.
"""
from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _luminance(rgb: str) -> float:
    parts = [int(value) / 255 for value in re.findall(r"\d+", rgb)[:3]]
    channels = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in parts]
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def _contrast(first: str, second: str) -> float:
    light, dark = sorted((_luminance(first), _luminance(second)), reverse=True)
    return (light + 0.05) / (dark + 0.05)


def test_call_modal_is_opaque_legible_animated_and_respects_reduced_motion():
    playwright_api = pytest.importorskip("playwright.sync_api")
    chromium_path = shutil.which("chromium") or shutil.which("chromium-browser")
    if not chromium_path:
        pytest.skip("Chromium executable is unavailable")

    fixture = (ROOT / "tests/browser/voip-call-ui-smoke.html").read_text(encoding="utf-8")
    css = (ROOT / "static/css/voip.css").read_text(encoding="utf-8")
    fixture = fixture.replace('<link rel="stylesheet" href="../../static/css/voip.css?v=24">',
                              "<style>" + css + "</style>")
    assert "<style>" in fixture and "ness-call-ripple" in fixture

    with playwright_api.sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=chromium_path,
            headless=True,
            args=["--no-sandbox", "--disable-dev-shm-usage"],
        )
        try:
            for theme, expected_bg in (("light", "rgb(255, 255, 255)"), ("dark", "rgb(16, 27, 35)")):
                for direction in ("outgoing", "incoming"):
                    for width in (320, 393, 414):
                        page = browser.new_page(viewport={"width": width, "height": 852}, device_scale_factor=1)
                        try:
                            page.set_content(fixture, wait_until="load")
                            page.evaluate("({theme,direction}) => { document.documentElement.dataset.theme = theme; document.querySelector('#active-call-panel').dataset.direction = direction; }",
                                          {"theme": theme, "direction": direction})
                            result = page.evaluate("""() => {
                              const card = document.querySelector('.call-dialog-card');
                              const avatar = document.querySelector('.call-avatar');
                              const backdrop = document.querySelector('.call-modal-backdrop');
                              const state = document.querySelector('#call-state-text');
                              const live = document.querySelector('#call-live-state');
                              const rect = card.getBoundingClientRect();
                              const css = getComputedStyle(card);
                              return {
                                background: css.backgroundColor,
                                backgroundImage: css.backgroundImage,
                                backdropFilter: css.backdropFilter,
                                rippleAnimation: getComputedStyle(avatar, '::before').animationName,
                                statusAnimation: getComputedStyle(live, '::before').animationName,
                                statusColor: getComputedStyle(live).color,
                                stateColor: getComputedStyle(state).color,
                                titleColor: getComputedStyle(document.querySelector('#active-call-title')).color,
                                cardWidth: rect.width,
                                viewportWidth: innerWidth,
                                horizontalOverflow: document.documentElement.scrollWidth > innerWidth,
                                visible: getComputedStyle(backdrop).display !== 'none'
                              };
                            }""")
                            assert result["background"] == expected_bg, (theme, direction, width, result)
                            assert result["backgroundImage"] == "none", (theme, direction, width, result)
                            assert result["backdropFilter"] == "none", (theme, direction, width, result)
                            assert result["rippleAnimation"] == "ness-call-ripple", (theme, direction, width, result)
                            assert result["statusAnimation"] == "ness-call-status-pulse", (theme, direction, width, result)
                            assert result["horizontalOverflow"] is False, (theme, direction, width, result)
                            assert result["visible"] is True, (theme, direction, width, result)
                            assert _contrast(result["statusColor"], expected_bg) >= 4.5, (theme, direction, width, result)
                            assert _contrast(result["stateColor"], expected_bg) >= 4.5, (theme, direction, width, result)
                            if width == 393:
                                page.screenshot(path=f"/tmp/ness-call-modal-{theme}-{direction}.png", full_page=True)
                            if width == 320 and direction == "outgoing":
                                page.emulate_media(reduced_motion="reduce")
                                reduced = page.evaluate("getComputedStyle(document.querySelector('.call-avatar'), '::before').animationDuration")
                                reduced_dot = page.evaluate("getComputedStyle(document.querySelector('#call-live-state'), '::before').animationDuration")
                                assert float(reduced.replace("s", "")) <= 0.00001, reduced
                                assert float(reduced_dot.replace("s", "")) <= 0.00001, reduced_dot
                        finally:
                            page.close()
        finally:
            browser.close()
