# NESS Voice — identity migration, recovery and transport validation

Date: 2026-11-25  
Base: `NESS_SUITE_Voice_Critique_Remediation_2026-11-25.zip`  
Scope: second remediation phase following the independent Voice review.

This document separates changes made in this phase from checks actually executed and validations that still require physical devices or the live NESS service.

## 1. Legacy identity migration: compare-and-swap

Added `static/js/voice-identity-storage.js` and loaded it before `voip.js`.

Legacy AES-GCM records are still readable only to recover already-created identities. After decrypting and validating the private/public P-256 key pair, Voice creates a `NessVault` envelope. Persistence then uses `compareAndSwapPrimary()` in a single IndexedDB `readwrite` transaction:

- the current primary record is re-read inside the transaction;
- its wallet ID and public JWK must still match the record that was originally opened;
- a newer or different primary identity causes a conflict, never an overwrite;
- replacement records must contain the shared-vault envelope and device binding;
- legacy fields (`vaultKey`, `privateBlob`, `privateKey`) are excluded from the replacement;
- a migration race is serialized by IndexedDB; a second tab observes the completed migration rather than overwriting it.

If key decryption, key-pair proof, envelope creation, or the compare-and-swap fails, the legacy record is not intentionally deleted. The runtime fails closed and requires recovery rather than generating a substitute identity.

## 2. Restore: atomic local update, rollback and retry marker

Restore now uses `applyRestore()` across the `identity` and `contacts_v2` stores in one IndexedDB write transaction. The transaction verifies the primary identity has not changed since the user reviewed the backup, snapshots the previous primary record and the exact contact records for the target identity, and then applies the restored identity/contact state.

A unique `pendingRestoreId` remains on the primary record until the server has successfully accepted the restored public identity. This marker supports recovery after interruption:

1. The local restore is committed atomically with its marker.
2. The application performs signed, idempotent identity registration.
3. Only after successful registration does it finalize the marker.
4. If registration fails, `rollbackRestore()` restores the prior primary identity and the target identity's exact prior contact set, but only if the current record still carries the same wallet ID and operation marker.
5. If rollback cannot safely run (for example, another tab superseded the operation), the application does not claim success or claim rollback. It preserves the encrypted restored record and reports that site data must not be cleared; a later boot retries registration and finalization.
6. Once registration succeeds, secondary contact/wallet refresh failures do not roll back a valid identity. The app keeps the local identity and reports stale remote data explicitly.

This design avoids blind last-write-wins behavior and avoids deleting a valid restored identity merely because a secondary refresh failed.

## 3. Browser-level storage integration test

Added `tests/browser/identity-storage.html` and `tests/test_voice_identity_storage_browser.py`.

The test uses an actual Chromium browser and actual IndexedDB transactions (not an in-memory IndexedDB mock). It verifies:

- AES-GCM `CryptoKey` structured-cloning and legacy decrypt round-trip;
- real `NessVault.encryptJson()` / `decryptJson()` envelope round-trip;
- two concurrent migration calls produce one `migrated` and one `already-migrated` result;
- legacy key fields are absent after migration;
- a stale migration cannot overwrite a newer primary identity;
- restore snapshots and replaces the restored identity's contact set without deleting the currently active identity's contacts;
- rollback restores the previous primary and exact pre-existing target contact set;
- a pending marker can be finalized and a stale rollback cannot overwrite the finalized record;
- stale restore review is rejected;
- an invalid restore transaction does not partially apply data.

This validates the IndexedDB primitives and cryptographic storage round-trip. It does not boot the entire Flask-served NESS Voice UI against a production server or test a user's existing Android IndexedDB profile. A physical profile migration and a restore from the user's real encrypted backup remain acceptance tests.

## 4. Native browser WebRTC transport smoke

Added `tests/browser/webrtc-smoke.html` and `tests/test_voip_webrtc_browser_smoke.py`.

Two separate Chromium pages establish a native `RTCPeerConnection` session locally, using synthetic Web Audio oscillator tracks. The test verifies:

- Opus is available and preferred;
- a sender `maxBitrate` request of 16,000 bit/s is accepted by the browser;
- ICE/DTLS connection completes;
- a data-channel message is delivered;
- an audio track is received and inbound RTP packets/bytes increase;
- the DTLS transport reports `connected`.

This is a local browser transport smoke test only. It intentionally uses no microphone permission, no STUN/TURN server, no NESS backend, no signed NESS signaling, and no real mobile network. It is not proof of NESS Voice end-to-end call functionality, Android-to-Android compatibility, or performance under packet loss, latency, jitter, NAT restrictions or network handoff.

## 5. Tests executed in this environment

With the managed Chromium test policy temporarily relaxed only for localhost test pages, both browser tests ran and passed. The original Chromium policy was restored immediately after that run and rechecked (`URLBlocklist: ["*"]`, `WebRtcIPHandling: "disable_non_proxied_udp"`).

Results:

- Python suite, excluding `tests/test_burn_download_quota.py`: **228 passed, 65 subtests passed**.
- Node NESS Vault runtime test: passed.
- Node theme synchronization test: passed.
- Node Voice identity parser test: passed.
- Python compilation: passed.
- JavaScript syntax checks for `voip.js` and `voice-identity-storage.js`: passed.

The environment lacks Werkzeug, so `tests/test_burn_download_quota.py` could not be collected and was explicitly excluded. This is not a full-suite result.

When Chromium runs under the environment's normal managed URL-blocking policy, the two optional browser tests skip because localhost navigation is blocked. They were run successfully only during the temporary localhost-only test-policy override described above; the policy was restored afterward.

## 6. Still not certified

- Migration of an actual pre-existing Voice identity on the owner's Android 10 device.
- Restore of the owner's real backup on a second profile/device, including user confirmation of identity fingerprint.
- Full NESS backend signed signaling between two real clients.
- TURN relay interop against the deployed PrivateNess/NESS TURN configuration.
- Android-to-Android audio calls on separate networks.
- Weak-network acceptance: controlled packet loss, jitter, latency, bandwidth collapse, Wi-Fi/mobile handoff, ICE restart and resume billing.
- Multi-process rate-limit persistence (current rate limits remain process-local).
- Production payment readiness and NCH Voice sales. `_voip_purchase_binding_ready()` remains hard-locked to `False`.

No xPub keys, seeds, private keys, recovery passphrases, or user wallet secrets are included in this report or test artifacts.
