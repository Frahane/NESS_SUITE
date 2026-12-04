import hashlib
import json
import sqlite3
import unittest

from native_suite_operations import diagnose_connection, reconcile_connection


class NativeSuiteOperationsTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        CREATE TABLE voip_native_devices (
            device_id TEXT PRIMARY KEY, wallet_id TEXT, platform TEXT, app_id TEXT,
            public_jwk TEXT, state TEXT
        );
        CREATE TABLE ness_native_suite_push_registrations (
            registration_id TEXT PRIMARY KEY, device_id TEXT UNIQUE, wallet_id TEXT,
            platform TEXT, app_id TEXT, provider TEXT, token_ciphertext TEXT,
            token_hash TEXT, services_json TEXT, consent_version TEXT,
            consented_at REAL, created_at REAL, updated_at REAL, last_success_at REAL,
            state TEXT, revoked_at REAL
        );
        CREATE TABLE ness_native_suite_notification_outbox (
            event_id TEXT PRIMARY KEY, dedupe_key TEXT, device_id TEXT, service TEXT,
            event_type TEXT, expires_at REAL, state TEXT, attempts INTEGER,
            next_attempt_at REAL, lease_until REAL, lease_token TEXT, created_at REAL,
            last_error TEXT
        );
        CREATE TABLE ness_native_suite_notification_receipts (
            event_id TEXT, device_id TEXT, provider TEXT, received_at REAL,
            opened_at REAL, updated_at REAL, PRIMARY KEY(event_id,device_id,provider)
        );
        """)
        self.now = 2_000_000_000.0
        self.device_id = "nd_" + "A" * 27
        self.db.execute(
            "INSERT INTO voip_native_devices VALUES(?,?,?,?,?,?)",
            (self.device_id, "wallet-private", "android", "network.privateness.nesssuite", "{}", "active"),
        )
        self.db.execute(
            "INSERT INTO ness_native_suite_push_registrations VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("registration-private", self.device_id, "wallet-private", "android",
             "network.privateness.nesssuite", "fcm", "ciphertext-private",
             hashlib.sha256(b"token-private").hexdigest(), json.dumps(["tempmail", "burn"]),
             "suite-alerts-v1", self.now - 10, self.now - 10, self.now - 10,
             self.now - 10, "active", None),
        )
        self.db.commit()

    def tearDown(self):
        self.db.close()

    def add_event(self, event_id, *, service="burn", event_type="drop_accessed",
                  state="pending", expires=2000000100.0, attempts=0,
                  lease_until=None, lease_token=None):
        self.db.execute(
            "INSERT INTO ness_native_suite_notification_outbox "
            "(event_id,dedupe_key,device_id,service,event_type,expires_at,state,attempts,"
            "next_attempt_at,lease_until,lease_token,created_at,last_error) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,NULL)",
            (event_id, "dedupe-" + event_id, self.device_id, service, event_type,
             expires, state, attempts, self.now, lease_until, lease_token, self.now - 5),
        )
        self.db.commit()

    def test_diagnostics_are_privacy_safe_and_do_not_claim_os_presentation(self):
        self.add_event("event-private")
        report = diagnose_connection(
            self.db, now=self.now, token_key_available=True,
            token_decoder=lambda *_: "token-private",
            transport_status={"fcm": True, "apns": False},
        )
        serialized = json.dumps(report)
        self.assertNotIn(self.device_id, serialized)
        self.assertNotIn("wallet-private", serialized)
        self.assertNotIn("ciphertext-private", serialized)
        self.assertNotIn("token-private", serialized)
        self.assertTrue(report["semantics"]["os_presentation_is_not_claimed"])
        self.assertEqual(report["status"], "healthy")

    def test_dry_run_is_read_only_and_plans_expired_stale_lease_and_consent_repairs(self):
        self.add_event("expired", expires=self.now - 1)
        self.add_event("stale", state="sending", lease_until=self.now - 1, lease_token="lease-old")
        self.add_event("missing-lease", state="sending", lease_until=self.now + 20, lease_token=None)
        self.add_event("consent-withdrawn", service="pay", event_type="payment_received")
        result = reconcile_connection(self.db, now=self.now, apply=False)
        self.assertEqual(result["mode"], "dry_run")
        self.assertGreaterEqual(result["planned_actions"], 4)
        self.assertEqual(self.db.execute("SELECT state FROM ness_native_suite_notification_outbox WHERE event_id='expired'").fetchone()[0], "pending")
        self.assertEqual(self.db.execute("SELECT state FROM ness_native_suite_notification_outbox WHERE event_id='stale'").fetchone()[0], "sending")

    def test_pending_event_with_exhausted_retry_budget_is_dead_lettered(self):
        self.add_event("pending-exhausted", state="pending", attempts=4)
        report = diagnose_connection(self.db, now=self.now)
        self.assertIn("outbox_retry_budget_exhausted", {item["code"] for item in report["findings"]})
        result = reconcile_connection(self.db, now=self.now, apply=True)
        state = self.db.execute(
            "SELECT state FROM ness_native_suite_notification_outbox WHERE event_id='pending-exhausted'"
        ).fetchone()[0]
        self.assertEqual(state, "dead")
        self.assertEqual(result["mode"], "apply")

    def test_pending_event_with_stale_lease_metadata_is_cleaned_without_requeueing(self):
        self.add_event("pending-lease", state="pending", attempts=1,
                       lease_until=self.now - 5, lease_token="stale-token")
        report = diagnose_connection(self.db, now=self.now)
        self.assertIn("outbox_pending_has_lease_metadata", {item["code"] for item in report["findings"]})
        reconcile_connection(self.db, now=self.now, apply=True)
        row = self.db.execute(
            "SELECT state,lease_until,lease_token FROM ness_native_suite_notification_outbox WHERE event_id='pending-lease'"
        ).fetchone()
        self.assertEqual(row[0], "pending")
        self.assertIsNone(row[1])
        self.assertIsNone(row[2])

    def test_apply_expires_recovers_and_suppresses_without_reactivating_anything(self):
        self.add_event("expired", expires=self.now - 1)
        self.add_event("stale", state="sending", lease_until=self.now - 1, lease_token="lease-old")
        self.add_event("exhausted", state="sending", attempts=4, lease_until=self.now - 1, lease_token="lease-old")
        self.add_event("consent-withdrawn", service="pay", event_type="payment_received")
        result = reconcile_connection(self.db, now=self.now, apply=True)
        states = {row[0]: row[1] for row in self.db.execute("SELECT event_id,state FROM ness_native_suite_notification_outbox").fetchall()}
        self.assertEqual(states["expired"], "expired")
        self.assertEqual(states["stale"], "pending")
        self.assertEqual(states["exhausted"], "dead")
        self.assertEqual(states["consent-withdrawn"], "suppressed")
        self.assertEqual(result["applied_actions"], result["planned_actions"])
        self.assertGreater(self.db.execute("SELECT COUNT(*) FROM ness_native_suite_ops_audit").fetchone()[0], 0)
        self.assertEqual(self.db.execute("SELECT state FROM ness_native_suite_push_registrations").fetchone()[0], "active")

    def test_inactive_or_mismatched_device_quarantines_registration_and_queue(self):
        self.db.execute("UPDATE voip_native_devices SET app_id='different.bundle' WHERE device_id=?", (self.device_id,))
        self.add_event("queued")
        result = reconcile_connection(self.db, now=self.now, apply=True)
        self.assertGreaterEqual(result["applied_actions"], 1)
        self.assertEqual(self.db.execute("SELECT state FROM ness_native_suite_push_registrations").fetchone()[0], "revoked")
        self.assertEqual(self.db.execute("SELECT state FROM ness_native_suite_notification_outbox WHERE event_id='queued'").fetchone()[0], "suppressed")

    def test_token_hash_mismatch_is_critical_and_can_be_quarantined(self):
        report = diagnose_connection(self.db, now=self.now, token_key_available=True,
                                     token_decoder=lambda *_: "different-token")
        self.assertIn("registration_token_hash_mismatch", {item["code"] for item in report["findings"]})
        reconcile_connection(self.db, now=self.now, apply=True, token_key_available=True,
                             token_decoder=lambda *_: "different-token")
        self.assertEqual(self.db.execute("SELECT state FROM ness_native_suite_push_registrations").fetchone()[0], "invalid")

    def test_apply_rejects_caller_owned_transaction_without_committing_it(self):
        self.db.execute("BEGIN")
        with self.assertRaisesRegex(RuntimeError, "without an active transaction"):
            reconcile_connection(self.db, now=self.now, apply=True)
        self.assertTrue(self.db.in_transaction)
        self.db.rollback()

    def test_apply_acquires_immediate_write_lock_before_reading_repair_candidates(self):
        statements = []
        self.db.set_trace_callback(statements.append)
        reconcile_connection(self.db, now=self.now, apply=True)
        normalized = [item.strip().upper() for item in statements]
        begin_index = normalized.index("BEGIN IMMEDIATE")
        first_select = next(index for index, statement in enumerate(normalized)
                            if statement.startswith("SELECT "))
        self.assertLess(begin_index, first_select)
        self.assertFalse(self.db.in_transaction)

    def test_non_ascii_decrypted_token_is_quarantinable_not_a_diagnostic_crash(self):
        report = diagnose_connection(
            self.db, now=self.now, token_key_available=True,
            token_decoder=lambda *_: "tokén-invalid",
        )
        codes = {item["code"] for item in report["findings"]}
        self.assertIn("registration_token_format_invalid", codes)
        reconcile_connection(
            self.db, now=self.now, apply=True, token_key_available=True,
            token_decoder=lambda *_: "tokén-invalid",
        )
        self.assertEqual(
            self.db.execute("SELECT state FROM ness_native_suite_push_registrations").fetchone()[0],
            "invalid",
        )

    def test_ambiguous_decryption_failure_never_auto_revokes(self):
        report = diagnose_connection(self.db, now=self.now, token_key_available=True,
                                     token_decoder=lambda *_: (_ for _ in ()).throw(ValueError("wrong key")))
        self.assertIn("registration_token_decryption_failed", {item["code"] for item in report["findings"]})
        reconcile_connection(self.db, now=self.now, apply=True, token_key_available=True,
                             token_decoder=lambda *_: (_ for _ in ()).throw(ValueError("wrong key")))
        self.assertEqual(self.db.execute("SELECT state FROM ness_native_suite_push_registrations").fetchone()[0], "active")

    def test_missing_storage_key_and_provider_runtime_degrade_active_registrations(self):
        report = diagnose_connection(
            self.db, now=self.now, token_key_available=False,
            transport_status={"fcm": False, "apns": False},
        )
        codes = {item["code"] for item in report["findings"]}
        self.assertIn("token_storage_key_unavailable", codes)
        self.assertIn("active_registration_transport_unavailable", codes)
        self.assertEqual(report["status"], "critical")

    def test_old_orphan_receipt_is_classified_as_expected_retention_not_incident(self):
        old = self.now - 20 * 86400
        self.db.execute("INSERT INTO ness_native_suite_notification_receipts VALUES(?,?,?,?,?,?)",
                        ("old-orphan", self.device_id, "fcm", old, None, old))
        report = diagnose_connection(self.db, now=self.now)
        codes = {item["code"] for item in report["findings"]}
        self.assertIn("receipt_parent_expired_by_retention", codes)
        self.assertNotIn("orphan_receipt", codes)

    def test_receipt_orphan_older_than_max_event_ttl_is_expected_while_recent_orphan_warns(self):
        old = self.now - 8 * 86400
        recent = self.now - 2 * 86400
        self.db.executemany(
            "INSERT INTO ness_native_suite_notification_receipts VALUES(?,?,?,?,?,?)",
            [
                ("old-orphan", self.device_id, "fcm", old, None, old),
                ("recent-orphan", self.device_id, "fcm", recent, None, recent),
            ],
        )
        report = diagnose_connection(self.db, now=self.now)
        codes = [item["code"] for item in report["findings"]]
        self.assertEqual(codes.count("receipt_parent_expired_by_retention"), 1)
        self.assertEqual(codes.count("orphan_receipt"), 1)

    def test_orphan_receipt_is_reported_without_exposing_identifiers(self):
        self.db.execute("INSERT INTO ness_native_suite_notification_receipts VALUES(?,?,?,?,?,?)",
                        ("orphan-event", self.device_id, "fcm", self.now, None, self.now))
        report = diagnose_connection(self.db, now=self.now)
        self.assertIn("orphan_receipt", {item["code"] for item in report["findings"]})
        self.assertEqual(report["summary"]["receipts"]["orphaned"], 1)


if __name__ == "__main__":
    unittest.main()
