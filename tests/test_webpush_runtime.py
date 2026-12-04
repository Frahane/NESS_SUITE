import base64
import os
import sys
import types

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

import webpush_runtime


def _b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _valid_env(tmp_path):
    private = ec.generate_private_key(ec.SECP256R1())
    key_path = tmp_path / "vapid.pem"
    key_path.write_bytes(private.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ))
    key_path.chmod(0o600)
    numbers = private.public_key().public_numbers()
    public = b"\x04" + numbers.x.to_bytes(32, "big") + numbers.y.to_bytes(32, "big")
    return {
        "NESS_VOIP_WEB_PUSH_ENABLED": "1",
        "NESS_VOIP_VAPID_PUBLIC_KEY": _b64u(public),
        "NESS_VOIP_VAPID_PRIVATE_KEY": str(key_path),
        "NESS_VOIP_VAPID_SUBJECT": "mailto:ops@example.org",
        "NESS_VOIP_PUSH_STORAGE_KEY": _b64u(b"K" * 32),
    }


def test_webpush_disabled_does_not_require_optional_package(monkeypatch):
    monkeypatch.setattr(webpush_runtime.importlib, "import_module", lambda *_: (_ for _ in ()).throw(AssertionError("must not import")))
    status = webpush_runtime.webpush_runtime_status({"NESS_VOIP_WEB_PUSH_ENABLED": "0"})
    assert status["ready"] is False
    assert status["reason"] == "disabled"


def test_webpush_ready_requires_pywebpush_import_and_matching_vapid_keypair(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "pywebpush", types.SimpleNamespace(webpush=lambda **_: None))
    status = webpush_runtime.webpush_runtime_status(_valid_env(tmp_path))
    assert status["ready"] is True
    assert status["sender"] == "pywebpush"


def test_webpush_missing_aiohttp_or_sender_dependency_is_not_ready(tmp_path, monkeypatch):
    env = _valid_env(tmp_path)
    def missing(_name):
        exc = ModuleNotFoundError("No module named 'aiohttp'")
        exc.name = "aiohttp"
        raise exc
    monkeypatch.setattr(webpush_runtime.importlib, "import_module", missing)
    status = webpush_runtime.webpush_runtime_status(env)
    assert status["ready"] is False
    assert status["reason"] == "dependency_missing:aiohttp"


def test_webpush_rejects_mismatched_vapid_keypair(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "pywebpush", types.SimpleNamespace(webpush=lambda **_: None))
    env = _valid_env(tmp_path)
    other = ec.generate_private_key(ec.SECP256R1()).public_key().public_numbers()
    env["NESS_VOIP_VAPID_PUBLIC_KEY"] = _b64u(b"\x04" + other.x.to_bytes(32, "big") + other.y.to_bytes(32, "big"))
    status = webpush_runtime.webpush_runtime_status(env)
    assert status["ready"] is False
    assert status["reason"] == "vapid_keypair_mismatch"


def test_webpush_rejects_loose_private_key_permissions(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "pywebpush", types.SimpleNamespace(webpush=lambda **_: None))
    env = _valid_env(tmp_path)
    (tmp_path / "vapid.pem").chmod(0o644)
    status = webpush_runtime.webpush_runtime_status(env)
    assert status["ready"] is False
    assert status["reason"] == "private_key_permissions_invalid"


def test_webpush_explicit_disable_overrides_complete_legacy_configuration(tmp_path, monkeypatch):
    env = _valid_env(tmp_path)
    env["NESS_VOIP_WEB_PUSH_ENABLED"] = "0"
    monkeypatch.setattr(webpush_runtime.importlib, "import_module", lambda *_: (_ for _ in ()).throw(AssertionError("must not import")))
    status = webpush_runtime.webpush_runtime_status(env)
    assert status["ready"] is False
    assert status["reason"] == "disabled"


def test_termux_private_app_sandbox_accepts_synthetic_file_mode_bits(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "pywebpush", types.SimpleNamespace(webpush=lambda **_: None))
    package_root = tmp_path / "data" / "data" / "com.termux"
    home = package_root / "files" / "home"
    key_dir = home / ".config" / "ness-suite" / "secrets"
    key_dir.mkdir(parents=True)
    package_root.chmod(0o700)
    env = _valid_env(key_dir)
    key_path = key_dir / "vapid.pem"
    key_path.chmod(0o644)  # Simulate Android storage reporting non-POSIX mode bits.
    env.update({
        "ANDROID_ROOT": "/system",
        "HOME": str(home),
        "PREFIX": str(package_root / "files" / "usr"),
        "TERMUX_VERSION": "0.118",
        "NESS_PRIVATE_ENV_FILE": str(home / ".config" / "ness-suite" / "secrets" / "ness-suite-secrets.env"),
    })
    status = webpush_runtime.webpush_runtime_status(env)
    assert status["ready"] is True
    assert status["permission_policy"] == "android_app_private_sandbox"


def test_termux_sandbox_does_not_accept_key_under_shared_storage(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "pywebpush", types.SimpleNamespace(webpush=lambda **_: None))
    package_root = tmp_path / "data" / "data" / "com.termux"
    home = package_root / "files" / "home"
    home.mkdir(parents=True)
    package_root.chmod(0o700)
    shared = tmp_path / "storage" / "emulated" / "0"
    shared.mkdir(parents=True)
    env = _valid_env(shared)
    # Even a synthetic 0600 report must not make Android shared storage valid.
    (shared / "vapid.pem").chmod(0o600)
    env.update({"ANDROID_ROOT": "/system", "HOME": str(home), "TERMUX_VERSION": "0.118"})
    status = webpush_runtime.webpush_runtime_status(env)
    assert status["ready"] is False
    assert status["reason"] == "private_key_permissions_invalid"


def test_termux_sandbox_requires_private_package_root(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "pywebpush", types.SimpleNamespace(webpush=lambda **_: None))
    package_root = tmp_path / "data" / "data" / "com.termux"
    home = package_root / "files" / "home"
    key_dir = home / ".config" / "ness-suite" / "secrets"
    key_dir.mkdir(parents=True)
    package_root.chmod(0o755)
    env = _valid_env(key_dir)
    (key_dir / "vapid.pem").chmod(0o644)
    env.update({"ANDROID_ROOT": "/system", "HOME": str(home), "TERMUX_VERSION": "0.118"})
    status = webpush_runtime.webpush_runtime_status(env)
    assert status["ready"] is False
    assert status["reason"] == "private_key_permissions_invalid"


def test_private_env_secret_file_is_loaded_from_app_private_home(tmp_path, monkeypatch):
    from private_env import load_application_environment
    package_root = tmp_path / "data" / "data" / "com.termux"
    home = package_root / "files" / "home"
    secrets_dir = home / ".config" / "ness-suite" / "secrets"
    secrets_dir.mkdir(parents=True)
    package_root.chmod(0o700)
    secret_file = secrets_dir / "ness-suite-secrets.env"
    secret_file.write_text("NESS_VOIP_PUSH_STORAGE_KEY=" + _b64u(b"P" * 32) + "\n", encoding="utf-8")
    secret_file.chmod(0o600)
    project = tmp_path / "shared-project" / ".env"
    project.parent.mkdir()
    project.write_text("NESS_VOIP_WEB_PUSH_ENABLED=1\nNESS_PRIVATE_ENV_FILE=" + str(secret_file) + "\n", encoding="utf-8")
    monkeypatch.setenv("ANDROID_ROOT", "/system")
    monkeypatch.setenv("TERMUX_VERSION", "0.118")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PREFIX", str(package_root / "files" / "usr"))
    monkeypatch.delenv("NESS_VOIP_PUSH_STORAGE_KEY", raising=False)
    monkeypatch.delenv("NESS_PRIVATE_ENV_ERROR", raising=False)
    runtime_env = dict(os.environ)
    load_application_environment(project, environ=runtime_env)
    assert runtime_env["NESS_VOIP_PUSH_STORAGE_KEY"] == _b64u(b"P" * 32)
    assert "NESS_PRIVATE_ENV_ERROR" not in runtime_env


def test_private_env_loader_rejects_shared_storage_even_with_0600(tmp_path, monkeypatch):
    from private_env import load_application_environment
    package_root = tmp_path / "data" / "data" / "com.termux"
    home = package_root / "files" / "home"
    home.mkdir(parents=True)
    package_root.chmod(0o700)
    shared = tmp_path / "storage" / "emulated" / "0"
    shared.mkdir(parents=True)
    secret_file = shared / "ness-suite-secrets.env"
    secret_file.write_text("NESS_VOIP_PUSH_STORAGE_KEY=" + _b64u(b"P" * 32) + "\n", encoding="utf-8")
    secret_file.chmod(0o600)
    project = tmp_path / "shared-project" / ".env"
    project.parent.mkdir()
    project.write_text("NESS_VOIP_WEB_PUSH_ENABLED=1\nNESS_PRIVATE_ENV_FILE=" + str(secret_file) + "\n", encoding="utf-8")
    monkeypatch.setenv("ANDROID_ROOT", "/system")
    monkeypatch.setenv("TERMUX_VERSION", "0.118")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PREFIX", str(package_root / "files" / "usr"))
    monkeypatch.delenv("NESS_VOIP_PUSH_STORAGE_KEY", raising=False)
    runtime_env = dict(os.environ)
    load_application_environment(project, environ=runtime_env)
    assert "NESS_VOIP_PUSH_STORAGE_KEY" not in runtime_env
    assert runtime_env.get("NESS_PRIVATE_ENV_ERROR") == "private_env_permissions_invalid"


def test_termux_webpush_requires_private_secrets_file_pointer_even_when_pem_is_private(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "pywebpush", types.SimpleNamespace(webpush=lambda **_: None))
    package_root = tmp_path / "data" / "data" / "com.termux"
    home = package_root / "files" / "home"
    key_dir = home / ".config" / "ness-suite" / "secrets"
    key_dir.mkdir(parents=True)
    package_root.chmod(0o700)
    env = _valid_env(key_dir)
    env.update({"ANDROID_ROOT": "/system", "HOME": str(home), "PREFIX": str(package_root / "files" / "usr"), "TERMUX_VERSION": "0.118"})
    status = webpush_runtime.webpush_runtime_status(env)
    assert status["ready"] is False
    assert status["reason"] == "private_env_invalid"


def test_webpush_diagnostic_treats_loopback_http_as_secure_but_lan_http_requires_https():
    from scripts.diagnose_webpush import _origin_security
    assert _origin_security("http://127.0.0.1:5000")["status"] == "SECURE_CONTEXT_EXPECTED"
    assert _origin_security("http://localhost:5000")["status"] == "SECURE_CONTEXT_EXPECTED"
    assert _origin_security("http://192.168.1.20:5000")["status"] == "HTTPS_REQUIRED"
    assert _origin_security("https://ness.example.test")["status"] == "SECURE_CONTEXT_EXPECTED"
