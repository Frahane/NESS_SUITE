from pathlib import Path
import shutil
import subprocess
import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_voice_loads_platform_bridge_before_voip_runtime():
    html = (ROOT / "templates" / "voip.html").read_text(encoding="utf-8")
    assert 'id="platform-runtime-status"' in html
    assert 'ness-native-host-adapter.js?v=8' in html
    assert 'ness-platform-bridge.js?v=8' in html
    assert html.index("ness-native-host-adapter.js?v=8") < html.index("ness-platform-bridge.js?v=8")
    assert html.index("ness-platform-bridge.js?v=8") < html.index("ness-media-engine-authority.js?v=1")
    assert html.index("ness-media-engine-authority.js?v=1") < html.index("voip.js?v=72")
    assert html.index("voip.js?v=72") < html.index("livekit-client-2.26.2.umd.js")
    assert html.index("livekit-client-2.26.2.umd.js") < html.index("voip-conference-media.js?v=3")
    assert html.index("voip-conference-media.js?v=3") < html.index("voip-conferences.js?v=11")
    assert 'id="conference-media-speaker"' in html


def test_native_bridge_contract_is_versioned_and_security_bounded():
    bridge = (ROOT / "static" / "js" / "ness-platform-bridge.js").read_text(encoding="utf-8")
    contract = (ROOT / "platform" / "bridge" / "CONTRACT_V1.md").read_text(encoding="utf-8")
    assert 'const PROTOCOL_VERSION = 1' in bridge
    assert 'const PRODUCT_ID = "ness-suite"' in bridge
    assert 'const NATIVE_BRIDGE_NAME = "NessSuiteNativeBridge"' in bridge
    assert '"RINGING · PWA"' not in bridge
    assert "browser ness voice private key is never copied" in contract.lower()
    assert "fcm/apns tokens are not authenticators" in contract.lower()
    assert "no second ness voice app" in contract.lower()


def test_native_capability_requires_full_handshake_not_user_agent_or_capacitor_flag():
    bridge = (ROOT / "static" / "js" / "ness-platform-bridge.js").read_text(encoding="utf-8")
    assert "nativeHandshakeIsValid(info)" in bridge
    assert "requiredAlertMethods(adapter)" in bridge
    assert 'status === "ready" && info.capabilities.incomingCallAlerts === true' in bridge
    assert 'global.Capacitor' not in bridge


def test_existing_pwa_audio_lease_semantics_are_preserved():
    js = (ROOT / "static" / "js" / "voip.js").read_text(encoding="utf-8")
    backend = (ROOT / "voip.py").read_text(encoding="utf-8")
    assert '`/api/voip/calls/${encodeURIComponent(id)}/alert-audio`' in js
    assert '"output_timestamp"' in js
    assert "RINGING · PWA" in backend
    assert "setupPlatformBridgeStatus();" in js


def test_platform_bridge_runtime_node_suite():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is not installed in this environment")
    result = subprocess.run(
        [node, str(ROOT / "tests" / "test_ness_platform_bridge.js")],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
        timeout=15,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "5 passed" in result.stdout
