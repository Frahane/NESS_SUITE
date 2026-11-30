"""Real Chromium probe for the shipped Web Audio output-evidence helper.

This checks browser output-timeline progress only. It cannot measure acoustic
speaker output, Android volume/DND or whether a person heard the ringtone.
"""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_shipped_audio_output_probe_uses_advancing_output_timestamp_when_available():
    playwright_api = pytest.importorskip("playwright.sync_api")
    chromium_path = shutil.which("chromium") or shutil.which("chromium-browser")
    if not chromium_path:
        pytest.skip("Chromium executable is unavailable")

    js = (ROOT / "static/js/voip.js").read_text(encoding="utf-8")
    helper = js[js.index("async function confirmCallAudioRenderer"):js.index("async function enableCallRingtone")]

    with playwright_api.sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(
                executable_path=chromium_path,
                headless=True,
                args=["--no-sandbox", "--disable-dev-shm-usage"],
            )
        except Exception as error:
            pytest.skip(f"Chromium could not be started in this environment: {error}")
        try:
            page = browser.new_page()
            page.set_content("<!doctype html><title>NESS Voice audio probe test</title>")
            page.add_script_tag(content=helper + "\nwindow.__nessConfirmCallAudioRenderer = confirmCallAudioRenderer;")
            result = page.evaluate("""async () => {
              const Audio = window.AudioContext || window.webkitAudioContext;
              if (!Audio) return { unsupported: true };
              const context = new Audio({ latencyHint: 'interactive' });
              try {
                await context.resume();
                const oscillator = context.createOscillator();
                const gain = context.createGain();
                gain.gain.value = 0.001;
                oscillator.connect(gain);
                gain.connect(context.destination);
                const before = context.currentTime;
                oscillator.start();
                const evidence = await window.__nessConfirmCallAudioRenderer(context, before, 1100);
                const stamp = typeof context.getOutputTimestamp === 'function'
                  ? context.getOutputTimestamp()
                  : null;
                oscillator.stop();
                return {
                  evidence,
                  outputTimestampAvailable: typeof context.getOutputTimestamp === 'function',
                  outputContextTime: stamp && stamp.contextTime,
                  outputPerformanceTime: stamp && stamp.performanceTime
                };
              } finally {
                await context.close();
              }
            }""")
            if result.get("unsupported"):
                pytest.skip("Chromium build does not expose Web Audio")
            assert result["evidence"] in ("output_timestamp", "audio_context_clock")
            if result["outputTimestampAvailable"]:
                assert result["evidence"] == "output_timestamp"
                assert result["outputContextTime"] > 0
                assert result["outputPerformanceTime"] > 0
        finally:
            browser.close()
