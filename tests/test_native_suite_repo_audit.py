import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "native_suite_repo_audit.py"
spec = importlib.util.spec_from_file_location("native_suite_repo_audit", SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class NativeSuiteRepoAuditTests(unittest.TestCase):
    def test_missing_git_repository_is_reported_not_assumed_clean(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = module.audit_repository(Path(tmp))
        self.assertEqual(report["status"], "unavailable")
        self.assertFalse(report["history_scanned"])

    def test_current_index_secret_paths_and_pem_content_are_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shutil = __import__("shutil")
            shutil.copy2(SCRIPT.parents[1] / ".gitignore", root / ".gitignore")
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            (root / "safe.py").write_text("print('-----BEGIN PRIVATE KEY-----')\n", encoding="utf-8")
            (root / ".env").write_text("SECRET=value\n", encoding="utf-8")
            (root / "leaked.txt").write_text("-----BEGIN PRIVATE KEY-----\nmaterial\n", encoding="utf-8")
            subprocess.run(["git", "add", "safe.py"], cwd=root, check=True)
            subprocess.run(["git", "add", "-f", ".env", "leaked.txt"], cwd=root, check=True)
            report = module.audit_repository(root)
        codes = {item["code"] for item in report["findings"]}
        self.assertIn("sensitive_path_tracked", codes)
        self.assertIn("private_key_material_tracked", codes)
        self.assertEqual(report["status"], "critical")

    def test_clean_worktree_is_required_and_untracked_changes_block_release_hygiene(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".gitignore").write_text((SCRIPT.parents[1] / ".gitignore").read_text(), encoding="utf-8")
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            subprocess.run(["git", "add", ".gitignore"], cwd=root, check=True)
            subprocess.run(["git", "-c", "user.name=NESS Test", "-c", "user.email=ness-test@example.invalid",
                            "commit", "-qm", "baseline"], cwd=root, check=True)
            clean = module.audit_repository(root)
            self.assertEqual(clean["status"], "healthy")
            self.assertTrue(clean["working_tree_clean"])
            (root / "unreviewed-source.py").write_text("print('unreviewed')\n", encoding="utf-8")
            dirty = module.audit_repository(root)
            self.assertEqual(dirty["status"], "dirty")
            self.assertFalse(dirty["working_tree_clean"])
            self.assertEqual(dirty["changed_path_count"], 1)

    def test_gitignore_contract_hides_secrets_and_preserves_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".gitignore").write_text((SCRIPT.parents[1] / ".gitignore").read_text(), encoding="utf-8")
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            report = module.audit_repository(root)
        self.assertTrue(all(item["code"] != "gitignore_missing_sensitive_path" for item in report["findings"]))
        self.assertTrue(all(item["code"] != "gitignore_hides_required_source" for item in report["findings"]))


if __name__ == "__main__":
    unittest.main()
