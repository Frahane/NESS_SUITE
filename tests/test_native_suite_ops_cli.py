import importlib.util
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from native_suite_operations import reconcile_connection

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "native_suite_ops.py"
spec = importlib.util.spec_from_file_location("native_suite_ops_cli", SCRIPT)
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)


class NativeSuiteOpsCliTests(unittest.TestCase):
    def test_online_backup_is_exclusive_mode_600_and_integrity_checked(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            database = root / "live database.sqlite3"
            backup = root / "secure backup #1 ?.sqlite3"
            connection = sqlite3.connect(database)
            connection.execute("CREATE TABLE sentinel(value TEXT NOT NULL)")
            connection.execute("INSERT INTO sentinel VALUES('durable')")
            connection.commit()
            connection.close()

            module._create_verified_backup(database, backup)

            self.assertEqual(stat.S_IMODE(backup.stat().st_mode), 0o600)
            copy = sqlite3.connect(backup)
            self.assertEqual(copy.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(copy.execute("SELECT value FROM sentinel").fetchone()[0], "durable")
            copy.close()
            with self.assertRaises(FileExistsError):
                module._create_verified_backup(database, backup)

    def test_backup_callback_runs_under_lock_and_captures_pre_repair_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            database = root / "native.sqlite3"
            backup = root / "before-repair.sqlite3"
            connection = sqlite3.connect(database, timeout=5)
            connection.executescript("""
                CREATE TABLE voip_native_devices (
                    device_id TEXT PRIMARY KEY, wallet_id TEXT, platform TEXT, app_id TEXT,
                    public_jwk TEXT, state TEXT
                );
                CREATE TABLE ness_native_suite_push_registrations (
                    registration_id TEXT PRIMARY KEY, device_id TEXT UNIQUE, wallet_id TEXT,
                    platform TEXT, app_id TEXT, provider TEXT, token_ciphertext TEXT,
                    token_hash TEXT, services_json TEXT, consent_version TEXT, consented_at REAL,
                    created_at REAL, updated_at REAL, last_success_at REAL, state TEXT, revoked_at REAL
                );
                CREATE TABLE ness_native_suite_notification_outbox (
                    event_id TEXT PRIMARY KEY, dedupe_key TEXT, device_id TEXT, service TEXT,
                    event_type TEXT, expires_at REAL, state TEXT, attempts INTEGER,
                    next_attempt_at REAL, lease_until REAL, lease_token TEXT, created_at REAL, last_error TEXT
                );
                CREATE TABLE ness_native_suite_notification_receipts (
                    event_id TEXT, device_id TEXT, provider TEXT, received_at REAL,
                    opened_at REAL, updated_at REAL, PRIMARY KEY(event_id,device_id,provider)
                );
                INSERT INTO voip_native_devices VALUES
                    ('device-one','wallet-one','android','network.privateness.nesssuite','{}','active');
                INSERT INTO ness_native_suite_push_registrations VALUES
                    ('registration-one','device-one','wallet-one','android','network.privateness.nesssuite',
                     'fcm','ciphertext','hash','["burn"]','suite-alerts-v1',1,1,1,1,'active',NULL);
                INSERT INTO ness_native_suite_notification_outbox VALUES
                    ('event-one','dedupe-one','device-one','burn','drop_accessed',99,'pending',0,1,NULL,NULL,1,NULL);
            """)
            connection.commit()
            callback_transaction_state = []

            def take_backup():
                callback_transaction_state.append(connection.in_transaction)
                module._create_verified_backup(database, backup)

            result = reconcile_connection(connection, now=100, apply=True, before_apply=take_backup)
            live_state = connection.execute(
                "SELECT state FROM ness_native_suite_notification_outbox WHERE event_id='event-one'"
            ).fetchone()[0]
            connection.close()
            backup_db = sqlite3.connect(backup)
            backup_state = backup_db.execute(
                "SELECT state FROM ness_native_suite_notification_outbox WHERE event_id='event-one'"
            ).fetchone()[0]
            backup_db.close()

        self.assertEqual(callback_transaction_state, [True])
        self.assertEqual(live_state, "expired")
        self.assertEqual(backup_state, "pending")
        self.assertEqual(result["mode"], "apply")

    def test_apply_without_backup_is_rejected_before_database_access(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = subprocess.run(
                [sys.executable, str(SCRIPT), "reconcile", "--apply", "--db", str(Path(tmp) / "missing.sqlite")],
                capture_output=True, text=True, check=False,
            )
        self.assertEqual(result.returncode, 2)
        self.assertIn("--apply requires --backup", result.stderr)


if __name__ == "__main__":
    unittest.main()
