"""Real Chromium/IndexedDB integration tests for NESS Voice identity storage.

This is an optional development test: Playwright and Chromium are not production
runtime dependencies. It exercises the browser's real IndexedDB transactions,
CryptoKey structured cloning, compare-and-swap migration, and restore rollback.
"""
from __future__ import annotations

import shutil
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, *_args):
        pass


def test_voice_identity_migration_restore_and_rollback_in_real_indexeddb():
    playwright_api = pytest.importorskip("playwright.sync_api")
    chromium_path = shutil.which("chromium") or shutil.which("chromium-browser")
    if not chromium_path:
        pytest.skip("Chromium executable is unavailable")

    handler = lambda *args, **kwargs: QuietHandler(*args, directory=str(ROOT), **kwargs)
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"

    try:
        with playwright_api.sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=chromium_path,
                headless=True,
                args=["--no-sandbox", "--disable-dev-shm-usage"],
            )
            page = browser.new_page()
            try:
                page.goto(base_url + "/tests/browser/identity-storage.html", wait_until="load")
            except Exception as error:
                if "ERR_BLOCKED_BY_ADMINISTRATOR" in str(error):
                    pytest.skip("Managed Chromium policy blocks local test pages")
                raise
            result = page.evaluate("""async () => {
              const storage = window.NessVoiceIdentityStorage;
              if (!storage) throw new Error('Identity storage module did not load');
              const DB = 'ness_voice_identity_integration_test';
              await new Promise((resolve, reject) => {
                const req = indexedDB.open(DB, 1);
                req.onupgradeneeded = () => {
                  const db = req.result;
                  db.createObjectStore('identity', { keyPath: 'id' });
                  const contacts = db.createObjectStore('contacts_v2', { keyPath: ['ownerWalletId', 'walletId'] });
                  contacts.createIndex('by_owner', 'ownerWalletId', { unique: false });
                };
                req.onsuccess = () => { window.testDb = req.result; resolve(); };
                req.onerror = () => reject(req.error);
              });
              const db = window.testDb;
              const wallet = c => 'nv_' + c.repeat(27);
              const publicJwk = c => ({ kty: 'EC', crv: 'P-256', x: c.repeat(43), y: c.toUpperCase().repeat(43) });
              const idA = wallet('A'), idB = wallet('B'), idC = wallet('C');
              const pubA = publicJwk('a'), pubB = publicJwk('b'), pubC = publicJwk('c');
              const read = (store, key) => new Promise((resolve, reject) => {
                const tx = db.transaction(store, 'readonly');
                const req = tx.objectStore(store).get(key);
                req.onsuccess = () => resolve(req.result || null);
                req.onerror = () => reject(req.error);
              });
              const allOwned = owner => new Promise((resolve, reject) => {
                const tx = db.transaction('contacts_v2', 'readonly');
                const req = tx.objectStore('contacts_v2').index('by_owner').getAll(owner);
                req.onsuccess = () => resolve(req.result);
                req.onerror = () => reject(req.error);
              });
              const seed = async (primary, contacts) => new Promise((resolve, reject) => {
                const tx = db.transaction(['identity', 'contacts_v2'], 'readwrite');
                tx.objectStore('identity').clear();
                tx.objectStore('contacts_v2').clear();
                if (primary) tx.objectStore('identity').put(primary);
                for (const contact of contacts || []) tx.objectStore('contacts_v2').put(contact);
                tx.oncomplete = resolve;
                tx.onabort = () => reject(tx.error || new Error('seed aborted'));
              });

              // 1) Verify an actual legacy AES-GCM CryptoKey can be structured-cloned
              // through IndexedDB and safely replaced by a NESS Vault envelope.
              await NessVault.ensureVault();
              const legacyKey = await crypto.subtle.generateKey({ name: 'AES-GCM', length: 256 }, false, ['encrypt', 'decrypt']);
              const iv = crypto.getRandomValues(new Uint8Array(12));
              const legacyJwk = { kty: 'EC', crv: 'P-256', x: 'x'.repeat(43), y: 'y'.repeat(43), d: 'd'.repeat(43) };
              const encryptedLegacy = await crypto.subtle.encrypt({ name: 'AES-GCM', iv }, legacyKey, new TextEncoder().encode(JSON.stringify(legacyJwk)));
              const legacyRecord = {
                id: 'primary', walletId: idA, publicJwk: pubA, deviceId: 'device_A', createdAt: 10,
                vaultKey: legacyKey,
                privateBlob: { iv: btoa(String.fromCharCode(...iv)), ciphertext: btoa(String.fromCharCode(...new Uint8Array(encryptedLegacy))) }
              };
              await seed(legacyRecord, []);
              const legacyRead = await read('identity', 'primary');
              const decrypted = await crypto.subtle.decrypt(
                { name: 'AES-GCM', iv: Uint8Array.from(atob(legacyRead.privateBlob.iv), c => c.charCodeAt(0)) },
                legacyRead.vaultKey,
                Uint8Array.from(atob(legacyRead.privateBlob.ciphertext), c => c.charCodeAt(0))
              );
              if (JSON.parse(new TextDecoder().decode(decrypted)).d !== legacyJwk.d) throw new Error('legacy crypto round trip failed');
              const sealed = await NessVault.encryptJson({ format: 'NESS-VOICE-PRIVATE-KEY', version: 1, wallet_id: idA, private_jwk: legacyJwk });
              const migratedRecord = {
                id: 'primary', walletId: idA, publicJwk: pubA, keyStorageVersion: 2,
                privateKeyEnvelope: { format: 'NESS-VOICE-PRIVATE-KEY', version: 1, walletId: idA, sealed },
                deviceId: 'device_A', createdAt: 10, migratedAt: 20
              };
              const race = await Promise.all([
                storage.compareAndSwapPrimary(db, legacyRecord, migratedRecord),
                storage.compareAndSwapPrimary(db, legacyRecord, migratedRecord)
              ]);
              const statuses = race.map(item => item.status).sort();
              if (statuses.join(',') !== 'already-migrated,migrated') throw new Error('CAS migration race was not serialized: ' + statuses.join(','));
              const afterMigration = await read('identity', 'primary');
              if (!afterMigration.privateKeyEnvelope || 'vaultKey' in afterMigration || 'privateBlob' in afterMigration) {
                throw new Error('legacy key material survived migration');
              }
              const opened = await NessVault.decryptJson(afterMigration.privateKeyEnvelope.sealed);
              if (opened.private_jwk.d !== legacyJwk.d || opened.wallet_id !== idA) throw new Error('shared vault envelope failed round trip');

              // 2) A stale migration must never overwrite a newer primary identity.
              const recordC = { id: 'primary', walletId: idC, publicJwk: pubC, privateKeyEnvelope: { sealed: {} }, deviceId: 'device_C' };
              await seed(recordC, []);
              const conflict = await storage.compareAndSwapPrimary(db, legacyRecord, migratedRecord);
              if (conflict.status !== 'conflict' || (await read('identity', 'primary')).walletId !== idC) {
                throw new Error('stale migration overwrote a newer identity');
              }

              // 3) Restore B over A. The transaction snapshots B's former contacts.
              const primaryA = { id: 'primary', walletId: idA, publicJwk: pubA, deviceId: 'device_A', privateKeyEnvelope: { sealed: {} } };
              const contact = (owner, c, label) => ({ ownerWalletId: owner, walletId: wallet(c), publicJwk: publicJwk(c.toLowerCase()), name: label });
              const oldBContact = contact(idB, 'D', 'old B contact');
              const keepAContact = contact(idA, 'E', 'A contact');
              await seed(primaryA, [oldBContact, keepAContact]);
              const operation = 'restore_operation_1234567890123456';
              const invalidReplacement = { id: 'primary', walletId: idB, publicJwk: pubB, deviceId: 'device_B', privateKeyEnvelope: { sealed: {} }, pendingRestoreId: operation };
              let invalidRestoreRejected = false;
              try {
                await storage.applyRestore(db, primaryA, invalidReplacement, [{ walletId: null }], true);
              } catch (_) { invalidRestoreRejected = true; }
              if (!invalidRestoreRejected || (await read('identity', 'primary')).walletId !== idA ||
                  (await allOwned(idB)).map(item => item.name).join(',') !== 'old B contact') {
                throw new Error('failed restore transaction partially modified identity or contacts');
              }
              const replacementB = { id: 'primary', walletId: idB, publicJwk: pubB, deviceId: 'device_B', privateKeyEnvelope: { sealed: {} }, pendingRestoreId: operation };
              const newBContact = contact(idB, 'F', 'restored B contact');
              const snapshot = await storage.applyRestore(db, primaryA, replacementB, [newBContact], true);
              if ((await read('identity', 'primary')).walletId !== idB) throw new Error('restore did not set the new primary identity');
              if ((await allOwned(idB)).map(item => item.name).join(',') !== 'restored B contact') throw new Error('restore did not replace target contact snapshot');
              if ((await allOwned(idA)).map(item => item.name).join(',') !== 'A contact') throw new Error('restore damaged previous identity contacts');
              const rolled = await storage.rollbackRestore(db, snapshot, idB, operation);
              if (!rolled.rolledBack || (await read('identity', 'primary')).walletId !== idA) throw new Error('restore rollback did not restore the prior identity');
              if ((await allOwned(idB)).map(item => item.name).join(',') !== 'old B contact') throw new Error('rollback failed to restore the target identity contact snapshot');

              // 4) Finalization is idempotent and removes the crash-recovery marker.
              const operation2 = 'restore_operation_abcdefghijklmn';
              const replacementC = { id: 'primary', walletId: idC, publicJwk: pubC, deviceId: 'device_C2', privateKeyEnvelope: { sealed: {} }, pendingRestoreId: operation2 };
              const snapshot2 = await storage.applyRestore(db, primaryA, replacementC, [], false);
              const finalized = await storage.finalizeRestore(db, idC, operation2);
              const finalizedRecord = await read('identity', 'primary');
              if (!finalized || 'pendingRestoreId' in finalizedRecord) throw new Error('restore finalize left the pending marker');
              const staleRollback = await storage.rollbackRestore(db, snapshot2, idC, operation2);
              if (staleRollback.rolledBack) throw new Error('stale rollback overwrote a finalized restore');

              // 5) A primary identity change between review and commit is rejected.
              await seed(recordC, []);
              let staleReviewRejected = false;
              try {
                await storage.applyRestore(db, primaryA, replacementB, [], false);
              } catch (error) {
                staleReviewRejected = /changed in another tab/i.test(error.message);
              }
              if (!staleReviewRejected || (await read('identity', 'primary')).walletId !== idC) {
                throw new Error('stale restore review was not rejected safely');
              }
              db.close();
              indexedDB.deleteDatabase(DB);
              return { migrationRace: statuses, legacyKeyRemoved: true, staleMigrationRejected: true, restoreRollback: true, targetContactsRestored: true, crashMarkerFinalized: true, staleReviewRejected: true, invalidRestoreAtomic: true };
            }""")
            assert result["legacyKeyRemoved"] is True
            assert result["staleMigrationRejected"] is True
            assert result["restoreRollback"] is True
            assert result["targetContactsRestored"] is True
            assert result["crashMarkerFinalized"] is True
            assert result["staleReviewRejected"] is True
            assert result["invalidRestoreAtomic"] is True
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=2)
