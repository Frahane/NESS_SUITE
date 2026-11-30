/* NESS Voice identity persistence primitives.
 * All compare-and-swap, restore snapshot, rollback and finalize operations run
 * inside real IndexedDB transactions. No plaintext key material belongs here.
 */
(function (global) {
  "use strict";

  const IDENTITY_STORE = "identity";
  const CONTACT_STORE = "contacts_v2";
  const OWNER_INDEX = "by_owner";

  function sameIdentity(a, b) {
    if (!a || !b || a.walletId !== b.walletId) return false;
    const ap = a.publicJwk || {};
    const bp = b.publicJwk || {};
    return ap.kty === bp.kty && ap.crv === bp.crv && ap.x === bp.x && ap.y === bp.y;
  }

  function hasLegacyMaterial(record) {
    return !!record && (
      Object.prototype.hasOwnProperty.call(record, "vaultKey") ||
      Object.prototype.hasOwnProperty.call(record, "privateBlob") ||
      Object.prototype.hasOwnProperty.call(record, "privateKey")
    );
  }

  function compareAndSwapPrimary(db, expectedIdentity, replacement) {
    return new Promise((resolve, reject) => {
      let tx;
      let outcome = null;
      try {
        tx = db.transaction([IDENTITY_STORE], "readwrite");
        const store = tx.objectStore(IDENTITY_STORE);
        const request = store.get("primary");
        request.onsuccess = () => {
          const current = request.result || null;
          if (!current) {
            outcome = { status: "missing", record: null };
            return;
          }
          if (!sameIdentity(current, expectedIdentity)) {
            outcome = { status: "conflict", record: current };
            return;
          }
          const legacy = hasLegacyMaterial(current);
          const modern = !!current.privateKeyEnvelope && !legacy && !!current.deviceId;
          if (modern) {
            outcome = { status: "already-migrated", record: current };
            return;
          }
          const hasRecoverableSource = !!current.privateKeyEnvelope || (!!current.privateBlob && !!current.vaultKey);
          if (!hasRecoverableSource) {
            outcome = { status: "unrecoverable", record: current };
            return;
          }
          if (!replacement || replacement.id !== "primary" || !sameIdentity(current, replacement) ||
              !replacement.privateKeyEnvelope || !replacement.deviceId || hasLegacyMaterial(replacement)) {
            outcome = { status: "invalid-replacement", record: current };
            return;
          }
          store.put(replacement);
          outcome = { status: "migrated", record: replacement };
        };
        request.onerror = () => tx.abort();
      } catch (error) {
        reject(error);
        return;
      }
      tx.oncomplete = () => resolve(outcome || { status: "unknown", record: null });
      tx.onabort = () => reject(tx.error || new Error("Identity migration transaction aborted."));
      tx.onerror = () => {};
    });
  }

  function applyRestore(db, expectedPrimary, replacement, contacts, replaceContactSnapshot) {
    return new Promise((resolve, reject) => {
      let tx;
      let snapshot = null;
      let identityRead = false;
      let contactsRead = false;
      let primaryRecord = null;
      let targetContacts = null;
      let failed = false;
      let abortReason = null;
      const targetWalletId = replacement && replacement.walletId;
      const operationId = replacement && replacement.pendingRestoreId;

      if (!replacement || replacement.id !== "primary" ||
          !/^nv_[A-Za-z0-9_-]{27}$/.test(String(targetWalletId || "")) ||
          typeof operationId !== "string" || operationId.length < 20 ||
          !Array.isArray(contacts) || contacts.length > 500) {
        reject(new Error("The identity recovery transaction is malformed."));
        return;
      }
      function abortWith(error) {
        if (failed) return;
        failed = true;
        abortReason = error;
        try { tx.abort(); } catch (_) { reject(error); }
      }
      function sameExpectedPrimary(current) {
        if (!expectedPrimary) return !current;
        return sameIdentity(current, expectedPrimary) &&
          String(current.deviceId || "") === String(expectedPrimary.deviceId || "");
      }
      function queueWrites() {
        if (failed || !identityRead || !contactsRead) return;
        if (!sameExpectedPrimary(primaryRecord)) {
          abortWith(new Error("The active NESS Voice identity changed in another tab. Reload and review the recovery operation again."));
          return;
        }
        snapshot = {
          previousPrimary: primaryRecord,
          targetWalletId,
          targetContacts: targetContacts || []
        };
        const identityStore = tx.objectStore(IDENTITY_STORE);
        const contactStore = tx.objectStore(CONTACT_STORE);
        const putContacts = () => {
          try {
            for (const contact of contacts) {
              if (!contact || !contact.walletId || contact.walletId === targetWalletId) {
                throw new Error("The restored contact snapshot contains an invalid identity.");
              }
              contactStore.put(Object.assign({}, contact, { ownerWalletId: targetWalletId }));
            }
            identityStore.put(replacement);
          } catch (error) { abortWith(error); }
        };
        if (!replaceContactSnapshot) {
          putContacts();
          return;
        }
        const keysRequest = contactStore.index(OWNER_INDEX).getAllKeys(IDBKeyRange.only(targetWalletId));
        keysRequest.onsuccess = () => {
          if (failed) return;
          try {
            for (const key of keysRequest.result || []) contactStore.delete(key);
            putContacts();
          } catch (error) { abortWith(error); }
        };
        keysRequest.onerror = () => abortWith(keysRequest.error || new Error("Could not snapshot the existing contact book."));
      }

      try {
        tx = db.transaction([IDENTITY_STORE, CONTACT_STORE], "readwrite");
        const identityRequest = tx.objectStore(IDENTITY_STORE).get("primary");
        const contactsRequest = tx.objectStore(CONTACT_STORE).index(OWNER_INDEX)
          .getAll(IDBKeyRange.only(targetWalletId));
        identityRequest.onsuccess = () => {
          primaryRecord = identityRequest.result || null;
          identityRead = true;
          queueWrites();
        };
        identityRequest.onerror = () => abortWith(identityRequest.error || new Error("Could not read the active identity."));
        contactsRequest.onsuccess = () => {
          targetContacts = contactsRequest.result || [];
          contactsRead = true;
          queueWrites();
        };
        contactsRequest.onerror = () => abortWith(contactsRequest.error || new Error("Could not read the target identity contact book."));
      } catch (error) {
        reject(error);
        return;
      }
      tx.oncomplete = () => resolve(snapshot);
      tx.onabort = () => reject(abortReason || tx.error || new Error("Could not commit the identity recovery transaction."));
      tx.onerror = () => {};
    });
  }

  function rollbackRestore(db, snapshot, restoredWalletId, operationId) {
    return new Promise((resolve, reject) => {
      let tx;
      let result = { rolledBack: false, reason: "unknown" };
      let currentRead = false;
      function restoreSnapshot() {
        if (!currentRead) return;
        const current = currentRecord;
        if (!current || current.walletId !== restoredWalletId || current.pendingRestoreId !== operationId) {
          result = { rolledBack: false, reason: "superseded" };
          return;
        }
        const identityStore = tx.objectStore(IDENTITY_STORE);
        const contactStore = tx.objectStore(CONTACT_STORE);
        const keysRequest = contactStore.index(OWNER_INDEX).getAllKeys(IDBKeyRange.only(restoredWalletId));
        keysRequest.onsuccess = () => {
          try {
            for (const key of keysRequest.result || []) contactStore.delete(key);
            for (const record of snapshot.targetContacts || []) contactStore.put(record);
            if (snapshot.previousPrimary) identityStore.put(snapshot.previousPrimary);
            else identityStore.delete("primary");
            result = { rolledBack: true, reason: "restored" };
          } catch (error) { try { tx.abort(); } catch (_) {} }
        };
        keysRequest.onerror = () => { try { tx.abort(); } catch (_) {} };
      }
      let currentRecord = null;
      try {
        tx = db.transaction([IDENTITY_STORE, CONTACT_STORE], "readwrite");
        const request = tx.objectStore(IDENTITY_STORE).get("primary");
        request.onsuccess = () => {
          currentRecord = request.result || null;
          currentRead = true;
          restoreSnapshot();
        };
        request.onerror = () => tx.abort();
      } catch (error) { reject(error); return; }
      tx.oncomplete = () => resolve(result);
      tx.onabort = () => reject(tx.error || new Error("Identity recovery rollback transaction aborted."));
      tx.onerror = () => {};
    });
  }

  function finalizeRestore(db, walletId, operationId) {
    return new Promise((resolve, reject) => {
      let tx;
      let finalized = false;
      try {
        tx = db.transaction([IDENTITY_STORE], "readwrite");
        const store = tx.objectStore(IDENTITY_STORE);
        const request = store.get("primary");
        request.onsuccess = () => {
          const current = request.result;
          if (!current || current.walletId !== walletId || current.pendingRestoreId !== operationId) return;
          const completed = Object.assign({}, current, { restoreCompletedAt: Date.now() });
          delete completed.pendingRestoreId;
          store.put(completed);
          finalized = true;
        };
        request.onerror = () => tx.abort();
      } catch (error) { reject(error); return; }
      tx.oncomplete = () => resolve(finalized);
      tx.onabort = () => reject(tx.error || new Error("Could not finalize the identity recovery."));
      tx.onerror = () => {};
    });
  }

  global.NessVoiceIdentityStorage = Object.freeze({
    compareAndSwapPrimary,
    applyRestore,
    rollbackRestore,
    finalizeRestore,
    sameIdentity
  });
})(typeof window !== "undefined" ? window : globalThis);
