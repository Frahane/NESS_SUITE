from pathlib import Path
import importlib.util

ROOT = Path(__file__).resolve().parents[1]


def _load_launch():
    spec = importlib.util.spec_from_file_location("ness_launch_under_test", ROOT / "scripts/launch.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_optional_packages_are_not_in_core_requirements():
    core = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    assert "bip_utils" not in core
    assert "pywebpush" not in core
    xpub = (ROOT / "requirements-xpub.txt").read_text(encoding="utf-8")
    termux_xpub = (ROOT / "requirements-xpub-termux.txt").read_text(encoding="utf-8")
    # Public BIP32/secp256k1 derivation is self-contained; no optional crypto
    # wheel or native extension is part of the xPub install profile.
    xpub_requirements = [line.split("#", 1)[0].strip().lower() for line in xpub.splitlines()]
    termux_xpub_requirements = [line.split("#", 1)[0].strip().lower() for line in termux_xpub.splitlines()]
    assert not any(line for line in xpub_requirements if line)
    assert not any(line for line in termux_xpub_requirements if line)
    assert "pywebpush==2.5.0" in (ROOT / "requirements-webpush.txt").read_text(encoding="utf-8")
    assert "pywebpush==2.3.0" in (ROOT / "requirements-webpush-termux.txt").read_text(encoding="utf-8")


def test_launcher_core_dependency_gate_does_not_require_optional_modules(monkeypatch):
    launch = _load_launch()
    captured = {}

    class Result:
        returncode = 0

    def fake_run(command, **kwargs):
        captured["check"] = command[2]
        return Result()

    monkeypatch.setattr(launch.subprocess, "run", fake_run)
    assert launch._deps_ok() is True
    assert "bip_utils" not in captured["check"]
    assert "pywebpush" not in captured["check"]


def test_termux_webpush_profile_uses_pure_python_installer_and_runtime_import_check():
    requirements = (ROOT / "requirements-webpush-termux.txt").read_text(encoding="utf-8")
    installer = (ROOT / "scripts/install_webpush_termux.sh").read_text(encoding="utf-8")
    checker = (ROOT / "scripts/check_webpush_runtime.py").read_text(encoding="utf-8")
    assert "pywebpush==2.3.0" in requirements
    assert "AIOHTTP_NO_EXTENSIONS=1" in installer
    assert "MULTIDICT_NO_EXTENSIONS=1" in installer
    assert "YARL_NO_EXTENSIONS=1" in installer
    assert "PROPCACHE_NO_EXTENSIONS=1" in installer
    assert "--config-settings=pure-python=" in installer
    assert "--imports-only" in checker
    runtime_checker = (ROOT / "scripts/check_webpush_runtime.py").read_text(encoding="utf-8")
    assert "scripts/setup_webpush.py --interactive" in runtime_checker


def test_termux_installer_runs_shared_operator_webpush_setup_wizard():
    installer = (ROOT / "scripts/install_webpush_termux.sh").read_text(encoding="utf-8")
    assert 'scripts/setup_webpush.py --interactive' in installer
    assert 'NESS_SKIP_WEBPUSH_SETUP' in installer


def test_webpush_operator_setup_is_documented_for_vps_without_source_changes():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    operations = (ROOT / "docs/NESS_VOICE_PUSH_OPERATIONS.md").read_text(encoding="utf-8")
    for content in (readme, operations):
        assert "requirements-webpush.txt" in content
        assert "scripts/setup_webpush.py" in content
        assert "--subject" in content
        assert "NESS_VOIP_WEB_PUSH_ENABLED=1" in content or "enables the shared transport" in content


def test_device_settings_hides_operator_runtime_details_from_end_users():
    runtime = (ROOT / "static/js/ness-suite-runtime.js").read_text(encoding="utf-8")
    assert "Device alerts are temporarily unavailable. You can continue using NESS SUITE normally." in runtime
    assert "The NESS operator has not configured the Web Push delivery service" not in runtime
    assert "error.message || 'Could not update notification" not in runtime
