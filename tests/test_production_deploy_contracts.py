import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_vps_rsync_update_preserves_persistent_data_and_private_env(tmp_path):
    if not shutil.which("rsync"):
        pytest.skip("rsync is not installed in this test environment")
    script = (ROOT / "scripts" / "deploy-vps.sh").read_text(encoding="utf-8")
    excludes = re.findall(r"--exclude '([^']+)'", script)
    assert "data/" in excludes
    assert "burn_data/" in excludes
    assert "storage_data/" in excludes
    assert ".env" in excludes
    assert ".env.*" in excludes
    for secret_pattern in ("*.p8", "*.pem", "google-services.json", "GoogleService-Info.plist",
                           "*service-account*.json", ".secrets/", ".ssh/", "uploads/", "*.nessbak"):
        assert secret_pattern in excludes

    src = tmp_path / "source"
    dst = tmp_path / "install"
    (src / "scripts").mkdir(parents=True)
    (src / ".secrets").mkdir()
    (src / "uploads").mkdir()
    (src / "private").mkdir()
    (dst / "data").mkdir(parents=True)
    (dst / "burn_data" / "drop-1").mkdir(parents=True)
    (dst / "storage_data" / "object-1").mkdir(parents=True)
    (dst / "instance").mkdir()
    (src / "app.py").write_text("new source", encoding="utf-8")
    (src / "AuthKey_ABCDEF1234.p8").write_text("PRIVATE", encoding="utf-8")
    (src / "google-services.json").write_text("{}", encoding="utf-8")
    (src / "credentials.json").write_text("{}", encoding="utf-8")
    (src / ".npmrc").write_text("//registry.example/:_authToken=secret", encoding="utf-8")
    (src / ".secrets" / "secret.txt").write_text("secret", encoding="utf-8")
    (src / "uploads" / "private.txt").write_text("private", encoding="utf-8")
    (dst / "app.py").write_text("old source", encoding="utf-8")
    (dst / ".env").write_text("PRIVATE=keep", encoding="utf-8")
    (dst / "data" / "ness_suite.db").write_bytes(b"database")
    (dst / "data" / "console_state.json").write_text("{}", encoding="utf-8")
    (dst / "burn_data" / "drop-1" / "secret.bin").write_bytes(b"burn")
    (dst / "storage_data" / "object-1" / "secret.bin").write_bytes(b"storage")
    (dst / "instance" / "session").write_bytes(b"session")
    (dst / "stale.py").write_text("remove me", encoding="utf-8")

    cmd = ["rsync", "-a", "--checksum", "--delete"]
    for pattern in excludes:
        cmd.extend(["--exclude", pattern])
    cmd.extend([str(src) + "/", str(dst) + "/"])
    subprocess.run(cmd, check=True)

    assert (dst / "app.py").read_text(encoding="utf-8") == "new source"
    assert not (dst / "stale.py").exists()
    assert (dst / ".env").read_text(encoding="utf-8") == "PRIVATE=keep"
    assert (dst / "data" / "ness_suite.db").read_bytes() == b"database"
    assert (dst / "data" / "console_state.json").exists()
    assert (dst / "burn_data" / "drop-1" / "secret.bin").exists()
    assert (dst / "storage_data" / "object-1" / "secret.bin").exists()
    assert (dst / "instance" / "session").exists()
    assert not (dst / "AuthKey_ABCDEF1234.p8").exists()
    assert not (dst / "google-services.json").exists()
    assert not (dst / "credentials.json").exists()
    assert not (dst / ".npmrc").exists()
    assert not (dst / ".secrets").exists()
    assert not (dst / "uploads").exists()


def test_production_deploy_never_claims_http_only_is_tls_ready():
    vps = (ROOT / "scripts" / "deploy-vps.sh").read_text(encoding="utf-8")
    user = (ROOT / "scripts" / "deploy-user.sh").read_text(encoding="utf-8")
    assert "certbot --nginx --non-interactive --agree-tos --redirect" in vps
    assert '"https://$DOMAIN/health/ready"' in vps
    assert "Is a local reverse proxy already serving valid public HTTPS" in vps
    assert "Direct public HTTP is forbidden" in user
    assert '"https://$DOMAIN/health/ready"' in user
    assert not re.search(r"(?m)^\s*source\s+\.env(?:\s|$)", user)


def test_nginx_overwrites_client_forwarded_for_instead_of_appending_spoofable_input():
    script = (ROOT / "scripts" / "deploy-vps.sh").read_text(encoding="utf-8")
    assert "proxy_set_header X-Forwarded-For \$remote_addr;" in script
    assert "proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;" not in script


def test_user_startup_reads_dotenv_through_python_not_shell_evaluation():
    script = (ROOT / "scripts" / "deploy-user.sh").read_text(encoding="utf-8")
    assert "python-dotenv" in script
    assert "exec .venv/bin/python scripts/serve.py" in script
    assert not re.search(r"(?m)^\s*source\s+\.env(?:\s|$)", script)


def test_deployment_source_audit_blocks_untracked_private_credentials(tmp_path):
    import json
    root = tmp_path / "source"
    root.mkdir()
    (root / "app.py").write_text("print('safe')", encoding="utf-8")
    (root / ".env.example").write_text("NESS_ENV=development\n", encoding="utf-8")
    result = subprocess.run([
        __import__("sys").executable, str(ROOT / "scripts" / "deployment_source_audit.py"),
        "--root", str(root), "--json"
    ], capture_output=True, text=True)
    assert result.returncode == 0
    assert json.loads(result.stdout)["status"] == "HEALTHY"

    (root / "AuthKey_ABCDEF1234.p8").write_text("not-even-a-valid-key", encoding="utf-8")
    result = subprocess.run([
        __import__("sys").executable, str(ROOT / "scripts" / "deployment_source_audit.py"),
        "--root", str(root), "--json"
    ], capture_output=True, text=True)
    assert result.returncode == 2
    assert "private_credential_extension" in result.stdout


def test_deployment_source_audit_detects_private_key_material_in_renamed_files(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    (root / "data.txt").write_text("-----BEGIN PRIVATE KEY-----\nnot-a-real-key\n", encoding="utf-8")
    result = subprocess.run([
        __import__("sys").executable, str(ROOT / "scripts" / "deployment_source_audit.py"),
        "--root", str(root), "--json"
    ], capture_output=True, text=True)
    assert result.returncode == 2
    assert "private_key_material" in result.stdout


def test_production_backup_cycle_requires_offsite_copy_and_download_verification():
    cycle = (ROOT / "scripts" / "backup_cycle.sh").read_text(encoding="utf-8")
    offsite = (ROOT / "scripts" / "backup_offsite.py").read_text(encoding="utf-8")
    assert cycle.index("backup_database.py backup") < cycle.index("backup_offsite.py sync-latest")
    assert cycle.index("backup_offsite.py sync-latest") < cycle.index("backup_database.py prune")
    assert '"--immutable"' in offsite
    assert '"--download"' in offsite
    assert "offsite_verified" in offsite


def test_user_deploy_requires_lingering_and_removes_systemd_envfile():
    script = (ROOT / "scripts" / "deploy-user.sh").read_text(encoding="utf-8")
    assert 'loginctl show-user "$USER" -p Linger --value' in script
    assert '"$LINGER_STATE" == "yes"' in script
    assert "EnvironmentFile=" not in script
    assert "ProtectSystem=strict" in script
    assert "ProtectHome=read-only" in script


def test_both_deploy_modes_require_offsite_backup_and_fail_closed_readiness():
    vps = (ROOT / "scripts" / "deploy-vps.sh").read_text(encoding="utf-8")
    user = (ROOT / "scripts" / "deploy-user.sh").read_text(encoding="utf-8")
    for script in (vps, user):
        assert "NESS_BACKUP_OFFSITE_REMOTE" in script
        assert "NESS_RCLONE_CONFIG" in script
        assert "backup_cycle.sh" in script
        assert "mode 0600" in script or "exact mode 0600" in script


def test_backup_hygiene_does_not_ignore_legitimate_backup_named_source_files():
    from scripts.package import skipped

    assert skipped(Path("tests/test_backup_database.py")) is False
    assert skipped(Path("tests/test_backup_health.py")) is False
    assert skipped(Path("tests/test_backup_offsite.py")) is False
    assert skipped(Path("scripts/backup_offsite.py")) is False
    assert skipped(Path("local_backup/old_dump.txt")) is True


def test_gitignore_keeps_backup_named_sources_but_ignores_backup_directories(tmp_path):
    if not shutil.which("git"):
        pytest.skip("git is not installed")
    repo = tmp_path / "repo"
    repo.mkdir()
    shutil.copy2(ROOT / ".gitignore", repo / ".gitignore")
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    keep = [
        "tests/test_backup_database.py",
        "tests/test_backup_health.py",
        "tests/test_backup_offsite.py",
        "scripts/backup_offsite.py",
    ]
    for rel in keep:
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# source\n", encoding="utf-8")
    ignored = repo / "local_backup" / "manifest.txt"
    ignored.parent.mkdir(parents=True)
    ignored.write_text("generated backup\n", encoding="utf-8")
    for rel in keep:
        result = subprocess.run(["git", "-C", str(repo), "check-ignore", "-q", "--", rel])
        assert result.returncode == 1, f"legitimate source unexpectedly ignored: {rel}"
    result = subprocess.run(["git", "-C", str(repo), "check-ignore", "-q", "--", "local_backup/manifest.txt"])
    assert result.returncode == 0, "generated backup directory is not ignored"
