import base64
import os
import sys
import types
from pathlib import Path

import pytest
from dotenv import dotenv_values
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import setup_webpush


def _fake_pywebpush(monkeypatch):
    monkeypatch.setitem(sys.modules, "pywebpush", types.SimpleNamespace(webpush=lambda **_: None))


def _base_env(path: Path) -> None:
    path.write_text(
        "# Keep unrelated NESS settings\nAPP_ENV=development\n"
        "NESS_VOIP_WEB_PUSH_ENABLED=0\n"
        "NESS_VOIP_VAPID_PUBLIC_KEY=\n"
        "NESS_VOIP_VAPID_PRIVATE_KEY=\n"
        "NESS_VOIP_VAPID_SUBJECT=mailto:operator@example.invalid\n"
        "NESS_VOIP_PUSH_STORAGE_KEY=\n",
        encoding="utf-8",
    )
    path.chmod(0o600)


def test_first_setup_generates_private_vapid_key_and_updates_dotenv_atomically(tmp_path, monkeypatch):
    _fake_pywebpush(monkeypatch)
    dotenv = tmp_path / ".env"
    _base_env(dotenv)
    private_dir = tmp_path / "outside-project" / "secrets"

    result = setup_webpush.configure(dotenv, "mailto:ops@example.org", private_dir)
    values = {key: str(value or "") for key, value in dotenv_values(dotenv).items()}

    assert result["state"] == "ready"
    assert values["APP_ENV"] == "development"
    assert values["NESS_VOIP_WEB_PUSH_ENABLED"] == "1"
    assert values["NESS_VOIP_VAPID_SUBJECT"] == "mailto:ops@example.org"
    assert len(values["NESS_VOIP_VAPID_PUBLIC_KEY"]) == 87
    assert "NESS_VOIP_PUSH_STORAGE_KEY" not in values
    assert "NESS_VOIP_VAPID_PRIVATE_KEY" not in values
    assert Path(values["NESS_PRIVATE_ENV_FILE"]).is_file()
    private_env_values = dotenv_values(values["NESS_PRIVATE_ENV_FILE"])
    assert len(private_env_values["NESS_VOIP_PUSH_STORAGE_KEY"]) == 43
    private_path = Path(private_env_values["NESS_VOIP_VAPID_PRIVATE_KEY"])
    assert private_path.is_file()
    assert private_path.stat().st_mode & 0o777 == 0o600
    assert private_path.parent.stat().st_mode & 0o777 == 0o700
    assert Path(values["NESS_PRIVATE_ENV_FILE"]).stat().st_mode & 0o777 == 0o600

    private = serialization.load_pem_private_key(private_path.read_bytes(), password=None)
    numbers = private.public_key().public_numbers()
    raw_public = b"\x04" + numbers.x.to_bytes(32, "big") + numbers.y.to_bytes(32, "big")
    expected = base64.urlsafe_b64encode(raw_public).decode().rstrip("=")
    assert values["NESS_VOIP_VAPID_PUBLIC_KEY"] == expected


def test_setup_is_idempotent_and_does_not_rotate_existing_keys(tmp_path, monkeypatch):
    _fake_pywebpush(monkeypatch)
    dotenv = tmp_path / ".env"
    _base_env(dotenv)
    private_dir = tmp_path / "secrets"
    setup_webpush.configure(dotenv, "mailto:ops@example.org", private_dir)
    first = {key: str(value or "") for key, value in dotenv_values(dotenv).items()}
    first_secrets = {key: str(value or "") for key, value in dotenv_values(first["NESS_PRIVATE_ENV_FILE"]).items()}
    first_private = Path(first_secrets["NESS_VOIP_VAPID_PRIVATE_KEY"]).read_bytes()

    setup_webpush.configure(dotenv, "", private_dir)
    second = {key: str(value or "") for key, value in dotenv_values(dotenv).items()}
    second_secrets = {key: str(value or "") for key, value in dotenv_values(second["NESS_PRIVATE_ENV_FILE"]).items()}
    assert second["NESS_VOIP_VAPID_PUBLIC_KEY"] == first["NESS_VOIP_VAPID_PUBLIC_KEY"]
    assert second_secrets["NESS_VOIP_PUSH_STORAGE_KEY"] == first_secrets["NESS_VOIP_PUSH_STORAGE_KEY"]
    assert Path(second_secrets["NESS_VOIP_VAPID_PRIVATE_KEY"]).read_bytes() == first_private



def test_setup_migrates_shared_project_secrets_to_private_env_without_moving_project(tmp_path, monkeypatch):
    _fake_pywebpush(monkeypatch)
    dotenv = tmp_path / "shared-project" / ".env"
    dotenv.parent.mkdir(parents=True)
    private_source = tmp_path / "shared-project" / "ness_voice_vapid_private.pem"
    private = ec.generate_private_key(ec.SECP256R1())
    private_source.write_bytes(private.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ))
    private_source.chmod(0o600)
    numbers = private.public_key().public_numbers()
    public = base64.urlsafe_b64encode(b"\x04" + numbers.x.to_bytes(32, "big") + numbers.y.to_bytes(32, "big")).decode().rstrip("=")
    storage = base64.urlsafe_b64encode(b"S" * 32).decode().rstrip("=")
    dotenv.write_text(
        "APP_ENV=development\n"
        "NESS_VOIP_WEB_PUSH_ENABLED=0\n"
        f"NESS_VOIP_VAPID_PUBLIC_KEY={public}\n"
        f"NESS_VOIP_VAPID_PRIVATE_KEY={private_source}\n"
        "NESS_VOIP_VAPID_SUBJECT=mailto:ops@example.org\n"
        f"NESS_VOIP_PUSH_STORAGE_KEY={storage}\n", encoding="utf-8"
    )
    project_before = dotenv.parent.resolve()
    private_dir = tmp_path / "termux-home" / ".config" / "ness-suite" / "secrets"

    result = setup_webpush.configure(dotenv, "", private_dir)
    project_values = {key: str(value or "") for key, value in dotenv_values(dotenv).items()}
    secret_values = {key: str(value or "") for key, value in dotenv_values(result["private_env_file"]).items()}

    assert dotenv.parent.resolve() == project_before
    assert "NESS_VOIP_VAPID_PRIVATE_KEY" not in project_values
    assert "NESS_VOIP_PUSH_STORAGE_KEY" not in project_values
    assert project_values["NESS_PRIVATE_ENV_FILE"] == result["private_env_file"]
    assert Path(secret_values["NESS_VOIP_VAPID_PRIVATE_KEY"]).parent == private_dir
    assert secret_values["NESS_VOIP_PUSH_STORAGE_KEY"] == storage
    assert Path(secret_values["NESS_VOIP_VAPID_PRIVATE_KEY"]).read_bytes() == private_source.read_bytes()
    # Source copy is intentionally preserved until the operator verifies the migration.
    assert private_source.is_file()


def test_partial_existing_material_fails_closed_without_changing_dotenv(tmp_path, monkeypatch):
    _fake_pywebpush(monkeypatch)
    dotenv = tmp_path / ".env"
    _base_env(dotenv)
    original = dotenv.read_bytes()
    dotenv.write_text(original.decode() + "NESS_VOIP_VAPID_PUBLIC_KEY=partial\n", encoding="utf-8")
    original = dotenv.read_bytes()

    with pytest.raises(RuntimeError, match="partial Web Push key configuration"):
        setup_webpush.configure(dotenv, "mailto:ops@example.org", tmp_path / "secrets")
    assert dotenv.read_bytes() == original
    assert not (tmp_path / "secrets").exists()


def test_invalid_subject_fails_before_generating_secrets(tmp_path, monkeypatch):
    _fake_pywebpush(monkeypatch)
    dotenv = tmp_path / ".env"
    _base_env(dotenv)
    original = dotenv.read_bytes()
    with pytest.raises(ValueError, match="real operator email"):
        setup_webpush.configure(dotenv, "mailto:operator@example.invalid", tmp_path / "secrets")
    assert dotenv.read_bytes() == original
    assert not (tmp_path / "secrets").exists()


def test_setup_removes_duplicate_managed_lines_and_preserves_comments(tmp_path, monkeypatch):
    _fake_pywebpush(monkeypatch)
    dotenv = tmp_path / ".env"
    _base_env(dotenv)
    with dotenv.open("a", encoding="utf-8") as handle:
        handle.write("# stale duplicate below\nNESS_VOIP_WEB_PUSH_ENABLED=0\n")
    setup_webpush.configure(dotenv, "mailto:ops@example.org", tmp_path / "secrets")
    lines = dotenv.read_text(encoding="utf-8").splitlines()
    assert sum(line.startswith("NESS_VOIP_WEB_PUSH_ENABLED=") for line in lines) == 1
    assert "# Keep unrelated NESS settings" in lines
    assert "# stale duplicate below" in lines


def test_symlink_dotenv_is_rejected(tmp_path):
    target = tmp_path / "real.env"
    target.write_text("APP_ENV=dev\n", encoding="utf-8")
    link = tmp_path / ".env"
    link.symlink_to(target)
    with pytest.raises(RuntimeError, match="symbolic-link"):
        setup_webpush._read_dotenv(link)


def test_setup_runtime_validation_preserves_termux_platform_context(tmp_path, monkeypatch):
    _fake_pywebpush(monkeypatch)
    dotenv = tmp_path / ".env"
    _base_env(dotenv)
    package_root = tmp_path / "data" / "data" / "com.termux"
    home = package_root / "files" / "home"
    package_root.mkdir(parents=True)
    (package_root / "files").mkdir()
    home.mkdir()
    package_root.chmod(0o700)
    monkeypatch.setenv("ANDROID_ROOT", "/system")
    monkeypatch.setenv("TERMUX_VERSION", "0.118")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PREFIX", str(package_root / "files" / "usr"))

    result = setup_webpush.configure(
        dotenv, "mailto:ops@example.org", home / ".config" / "ness-suite" / "secrets"
    )
    assert result["state"] == "ready"
    assert result["permission_policy"] in {"posix_owner_only", "android_app_private_sandbox"}


def test_termux_migration_keeps_project_in_shared_storage_and_moves_only_webpush_secrets(tmp_path, monkeypatch):
    _fake_pywebpush(monkeypatch)
    shared_project = tmp_path / "storage" / "emulated" / "0" / "NESS_SUITE"
    shared_project.mkdir(parents=True)
    dotenv = shared_project / ".env"

    private = ec.generate_private_key(ec.SECP256R1())
    source_pem = private.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    source_key = shared_project / "ness_voice_vapid_private.pem"
    source_key.write_bytes(source_pem)
    source_key.chmod(0o600)
    nums = private.public_key().public_numbers()
    public = base64.urlsafe_b64encode(b"\x04" + nums.x.to_bytes(32, "big") + nums.y.to_bytes(32, "big")).decode().rstrip("=")
    storage_key = base64.urlsafe_b64encode(b"T" * 32).decode().rstrip("=")
    dotenv.write_text(
        "NESS_VOIP_WEB_PUSH_ENABLED=0\n"
        f"NESS_VOIP_VAPID_PUBLIC_KEY={public}\n"
        f"NESS_VOIP_VAPID_PRIVATE_KEY={source_key}\n"
        "NESS_VOIP_VAPID_SUBJECT=mailto:ops@example.org\n"
        f"NESS_VOIP_PUSH_STORAGE_KEY={storage_key}\n", encoding="utf-8"
    )

    package_root = tmp_path / "data" / "data" / "com.termux"
    home = package_root / "files" / "home"
    package_root.mkdir(parents=True)
    (package_root / "files").mkdir()
    home.mkdir()
    package_root.chmod(0o700)
    monkeypatch.setenv("ANDROID_ROOT", "/system")
    monkeypatch.setenv("TERMUX_VERSION", "0.118")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PREFIX", str(package_root / "files" / "usr"))
    private_dir = home / ".config" / "ness-suite" / "secrets"

    result = setup_webpush.configure(dotenv, "", private_dir)
    project_values = {key: str(value or "") for key, value in dotenv_values(dotenv).items()}
    private_values = {key: str(value or "") for key, value in dotenv_values(result["private_env_file"]).items()}

    assert dotenv.parent == shared_project
    assert dotenv.exists() and source_key.exists()
    assert "NESS_VOIP_VAPID_PRIVATE_KEY" not in project_values
    assert "NESS_VOIP_PUSH_STORAGE_KEY" not in project_values
    assert project_values["NESS_PRIVATE_ENV_FILE"] == result["private_env_file"]
    protected_key = Path(private_values["NESS_VOIP_VAPID_PRIVATE_KEY"])
    assert protected_key.parent == private_dir
    assert protected_key.read_bytes() == source_pem
    assert private_values["NESS_VOIP_PUSH_STORAGE_KEY"] == storage_key
    # Confirm the app's loader can resolve secrets while the project stays shared.
    from private_env import load_application_environment
    runtime_env = dict(os.environ)
    load_application_environment(dotenv, environ=runtime_env)
    assert runtime_env["NESS_VOIP_VAPID_PRIVATE_KEY"] == str(protected_key)
    assert runtime_env["NESS_VOIP_PUSH_STORAGE_KEY"] == storage_key
    from webpush_runtime import webpush_runtime_status
    status = webpush_runtime_status(runtime_env)
    assert status["ready"] is True
    assert status["permission_policy"] == "android_app_private_sandbox"


def test_setup_webpush_script_imports_project_root_when_invoked_outside_project(tmp_path):
    import subprocess
    script = ROOT / "scripts" / "setup_webpush.py"
    result = subprocess.run(
        [sys.executable, str(script), "--help"], cwd=tmp_path,
        text=True, capture_output=True, timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert "Safely configure shared NESS Suite" in result.stdout
