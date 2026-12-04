import sqlite3
import unittest

import notifications


class NativeSuiteNotificationHardeningTests(unittest.TestCase):
    def test_malformed_or_missing_prior_consent_suppresses_all_preexisting_service_events(self):
        all_services = set(notifications._ALLOWED_SERVICES)
        malformed = notifications._native_suite_removed_services(
            {"tempmail"}, ["tempmail"], previous_active=True, previous_valid=False,
        )
        missing = notifications._native_suite_removed_services(
            set(), ["tempmail"], previous_active=False, previous_valid=True,
        )
        continuous = notifications._native_suite_removed_services(
            {"tempmail", "burn"}, ["tempmail"], previous_active=True, previous_valid=True,
        )
        self.assertEqual(malformed, all_services)
        self.assertEqual(missing, all_services)
        self.assertEqual(continuous, {"burn"})

    def test_remaining_ttl_never_extends_expired_event(self):
        self.assertEqual(notifications._native_suite_remaining_ttl(1000, now=1000), 0)
        self.assertEqual(notifications._native_suite_remaining_ttl(1000.9, now=1000), 0)
        self.assertEqual(notifications._native_suite_remaining_ttl(1002.9, now=1000), 2)
        self.assertEqual(notifications._native_suite_remaining_ttl(1000000, now=0), 7 * 86400)

    def test_receipt_timestamps_keep_opened_and_received_independent(self):
        self.assertEqual(notifications._native_suite_receipt_timestamps("received", 123.0), (123.0, None))
        self.assertEqual(notifications._native_suite_receipt_timestamps("opened", 456.0), (None, 456.0))

    def test_removed_service_events_are_suppressed_and_fenced_permanently(self):
        db = sqlite3.connect(":memory:")
        db.executescript("""
        CREATE TABLE ness_native_suite_notification_outbox (
            event_id TEXT PRIMARY KEY, device_id TEXT, service TEXT, state TEXT,
            lease_until REAL, lease_token TEXT, last_error TEXT
        );
        INSERT INTO ness_native_suite_notification_outbox VALUES
            ('burn-pending','device','burn','pending',NULL,NULL,NULL),
            ('burn-sending','device','burn','sending',999,'lease',''),
            ('pay-pending','device','pay','pending',NULL,NULL,NULL),
            ('done','device','burn','provider_accepted',NULL,NULL,NULL);
        """)
        count = notifications._suppress_native_suite_services(db, "device", {"burn"})
        self.assertEqual(count, 2)
        rows = {row[0]: row[1:] for row in db.execute(
            "SELECT event_id,state,lease_until,lease_token,last_error FROM ness_native_suite_notification_outbox"
        )}
        self.assertEqual(rows["burn-pending"], ("suppressed", None, None, "service consent withdrawn"))
        self.assertEqual(rows["burn-sending"], ("suppressed", None, None, "service consent withdrawn"))
        self.assertEqual(rows["pay-pending"][0], "pending")
        self.assertEqual(rows["done"][0], "provider_accepted")
        db.close()


if __name__ == "__main__":
    unittest.main()
