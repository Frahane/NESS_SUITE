# NESS Voice — identity creation and NCH purchase safety

Status: **identity bootstrap repaired; NCH sales intentionally hard-locked**.

This document is authoritative for the current implementation and the purchase release gate. Unique-address intent plumbing is integrated. Paid Voice sales remain gated pending a reproducible BIP32 vector run, live PrivateNess endpoint compatibility, production payment reconciliation and Voice-specific adversarial acceptance.

## 1. What the NESS Voice identity is

NESS Voice does not create a conventional user account. On first successful initialization, the browser creates an application-specific P-256 ECDSA identity. The public JWK is canonicalized; SHA-256 of that canonical public key produces the opaque `nv_…` Voice ID, while the full SHA-256 digest is shown as the identity fingerprint.

The Voice identity is **not**:

- a phone number, SIM, email, contact-book identity or social account;
- the user's NESS/NCH blockchain wallet;
- proof of which blockchain address sent an NCH transfer;
- a KYC or real-world identity assertion.

The Voice identity only identifies the cryptographic owner of a NESS Voice profile and its internal call-time wallet. The server stores its public key and Voice wallet ledger. Private-key material is encrypted through the shared NESS Vault before being persisted in the Voice IndexedDB record; the operational signing key is imported into memory only.

## 2. First launch sequence

The intended startup sequence is:

1. Open the `ness_voice_identity_v1` IndexedDB database and create its `identity` and `contacts` object stores if absent.
2. Read the `primary` identity record.
3. If no record exists, generate a P-256 signing keypair locally, derive the Voice ID, encrypt the private JWK through the shared NESS Vault (`NessVault.encryptJson`) and store only the versioned encrypted envelope plus public identity material in IndexedDB. Import the operational signing key as a non-extractable in-memory `CryptoKey`, then register only the public key with the server using a proof-of-possession signature.
4. If a record exists, validate the public-key fingerprint and re-register the same public key idempotently.
5. The server creates or returns the empty server-side Voice wallet associated with that public key.
6. The page shows the full identity fingerprint. The primary **Copy identity code** action copies the complete public `NESSVOICE1:` code; contacts are added by exchanging that code and checking the fingerprint out-of-band.

**No browser permission prompt is required to create the identity.** IndexedDB and Web Crypto are browser APIs, not a user permission workflow. In this application, microphone access is requested only when the user places or answers a call. Storage-persistence protection is a separate, optional user action.

### Critical defect found and repaired

The previous archive declared `let idb = null` and defined `openDb()`, but never assigned the opened database to `idb`. Every `idbRequest()` therefore attempted `idb.transaction(...)` on `null`; identity creation could fail before registration. The current build explicitly runs `idb = await openDb()` before any identity or contact operation, awaits transaction completion, closes stale connections on `versionchange`, and uses `add()` for first creation so concurrently opened tabs cannot overwrite an already-created primary identity.

If the browser displayed an unrelated permission or privacy prompt during the earlier visit, the code cannot identify which prompt it was after the fact. It was not a required NESS Voice identity-creation prompt. A microphone prompt is only expected after attempting to join or place a call.

## 3. Browser storage, origin and recovery

IndexedDB is scoped to the complete website origin and browser profile. A normal browser profile and a private-browsing profile therefore create separate identities even on the same device. Private-browsing storage is temporary and may be deleted after all private tabs are closed; do not rely on such an identity for lasting credits unless a recovery backup has been safely created. These are different storage locations:

- `http://127.0.0.1:5000`
- `http://localhost:5000`
- `https://your-production-domain.example`

Changing host, scheme, port, browser profile, browser app or device can make the original IndexedDB record unavailable. Clearing site data, uninstalling the browser or losing the device can also remove it.

The UI offers an explicit `navigator.storage.persist()` request. If granted, it reduces automatic browser eviction risk. It is **not** a backup and does not protect against the user clearing site data, profile deletion, device failure or application removal. The browser may deny or silently decide the request.

The encrypted recovery file is the portability/recovery mechanism. It uses PBKDF2-HMAC-SHA-256 (600,000 iterations in this build) and AES-256-GCM. The passphrase is processed locally and is never sent to NESS. Store the recovery file and passphrase separately. The server cannot reconstruct a lost private key because it stores only the public key. If both the local identity and its recovery backup are lost, the old Voice ID and its call-time balance cannot be proven or recovered.

### At-rest protection and shared NESS Vault

New Voice identity records use the suite-wide `NessVault` AES-GCM data-encryption envelope (`privateKeyEnvelope`, storage version 2). The private JWK is passed to `NessVault.encryptJson`; only the authenticated ciphertext envelope is persisted in the Voice IndexedDB record. When a page activates an identity, it decrypts the JWK in memory, validates its P-256 coordinates and wallet ID, signs a random challenge, verifies that signature against the stored public key, then imports the operational private key as a non-extractable in-memory `CryptoKey` for signing. The imported `CryptoKey` is not persisted as a Voice database field.

Older Voice records may contain the historical Voice-specific AES-GCM `privateBlob` and persisted `vaultKey`. A compatibility reader is retained solely for migration: it decrypts the legacy record, validates the private/public key match, encrypts the JWK using the shared NESS Vault, then atomically replaces the IndexedDB record with the version-2 envelope. If decryption, validation, vault access or the IndexedDB write fails, the old record is not deliberately deleted or overwritten. New identity creation and recovery restore do not write the legacy fields.

**Important limitation:** the current shared vault's default device mode wraps its data-encryption key with a device secret stored in the same browser profile. It reduces casual or partial-dump exposure but does not protect against same-origin XSS, malicious same-origin JavaScript, or theft of the complete browser profile. It is not hardware-backed storage. The passphrase-vault UI is not enabled in this release; if existing vault metadata indicates passphrase mode and no unlock is available, Voice fails closed rather than creating a replacement vault. The recovery backup remains independently encrypted with its user-supplied passphrase (PBKDF2-HMAC-SHA-256, 600,000 iterations, AES-256-GCM). Production still requires strict XSS prevention, reviewed script dependencies, HTTPS, a strict CSP and safe release practices.

## 4. Historical NCH race condition and implemented correction

The previous shared-address checkout allowed two buyers with pending intents for the same package and amount to race the same public TXID. A global replay ledger prevented a second credit, but it did not bind the first credit to the buyer who funded the transfer. This was a genuine attribution flaw.

The current code no longer uses the shared destination inside the NCH Voice verification path. `voip_payment_intent()` creates the generic suite intent and the Voice-specific wallet/package binding in one SQLite transaction through `payment_intents.py`. The persisted `payment_intents.pay_address` is then the sole expected destination used during chain verification. The client cannot supply or override that address.

The shared allocator now supports TempMail, Burn, Storage, SSH Access, Wormhole and NESS Voice. `NCH_XPUB_ENABLED=1` derives a unique external address `/0/index` from the configured depth-3 Account xPub, reserves the index under `BEGIN IMMEDIATE`, and writes the same address into the payment intent. The allocation and intent insertion commit or roll back together. There is no legacy fallback while xPub mode is enabled. When disabled, the legacy shared-address path is explicitly marked `address_source='legacy'`.

NESS Pay merchant invoices are deliberately excluded: their destination remains the merchant's `pay_to_address`.

## 5. Wallet hierarchy, key custody and intent verification

The target wallet profile is `m/44'/8000'/0'`; external receiving addresses are `/0/index` and change addresses are `/1/index`. Production runtime needs only the Account xPub. The receiving and change branch xPubs are used by the validation tool to verify that both public branch nodes are exact descendants of the Account xPub, including depth, child number, parent fingerprint, chain code and public key. The three derived `/0/0..2` addresses must then match the wallet-generated reference vectors byte-for-byte.

The standard deployment workflow prompts only for the Account xPub without echoing it, validates `/0/0..2` against all three wallet vectors, and stores only the Account xPub in the protected `.env`. An optional audit mode can additionally validate supplied `/0` and `/1` branch xPubs. No seed, mnemonic, xprv, private key or wallet password is required or permitted. The xPub cannot spend funds, but it is privacy-sensitive because it reveals the account's public derivation tree.

The intent verification path:

1. Loads the pending intent from the server database and enforces its product, plan, amount and expiry.
2. Reads the expected deposit address from that intent; it never trusts a client-supplied destination.
3. Validates the chain transaction, canonical inclusion, actual confirmation depth, block timestamp, destination outputs and NCH amount.
4. Claims the TXID in the suite-wide permanent replay ledger under a SQLite transaction.
5. Commits the product entitlement and intent transition with the claim, or rolls the transaction back. Storage has a separate retry state for ambiguous external provisioning outcomes.

An expired address is never recycled. Payment-intent evidence is now retained in the permanent `payment_intent_ledger`, even after the operational row expires or is pruned. Legacy allocator records whose intent metadata had already been deleted are marked `legacy_incomplete`; their product, plan and amount are never guessed. Late payments remain ineligible for automatic activation and require an explicit recovery review. Persistent chain watching, reorg reconciliation and automated refund/settlement are not certified complete.

## 6. Why NESS Voice paid sales remain locked

The Account, receiving-branch and change-branch xPubs were subsequently re-supplied in a wallet screenshot on 2026-11-25. The corrected strings passed structural Base58Check, version, depth and branch-index checks in that review. The earlier failure referred to a transcription variant and must not be treated as the status of the corrected screenshot values. No user xPub is stored in this repository.

The full BIP32 derivation test is still a distinct acceptance item: `/0/0`, `/0/1` and `/0/2` must be derived from the corrected Account xPub using the pinned `bip_utils==2.9.3` implementation and compared byte-for-byte with all three wallet reference addresses. The isolated build environment previously could not install that package, so structural validity must not be misrepresented as completed derivation. Optional hierarchy audit can additionally prove that the displayed `/0` and `/1` extended keys are exact descendants of the Account xPub. The production default remains `NCH_XPUB_ENABLED=1` fail-closed; NESS Voice paid checkout is separately hard-locked regardless of the generic suite xPub setting.

Even after the key vectors pass, NESS Voice paid-minute sales remain gated by `_voip_purchase_binding_ready() == False` until live PrivateNess endpoint compatibility, persistent late-payment/reorg reconciliation, Voice-specific adversarial acceptance and the funds-sweeping model are complete. This code-level release gate is independent of the generic xPub checkout integration.

## 7. Mandatory production acceptance tests

Before enabling any NCH sale, require all of the following:

- Known account-level xpub test vector: derived NESS addresses exactly match the official PrivateNess wallet/node implementation.
- Account-xpub depth validation; reject an external-chain xpub when the derivation code expects an account-level xpub (or explicitly support and test the correct depth).
- Correct PrivateNess address version and checksum; reject malformed/wrong-network xpubs.
- Parallel intent creation allocates unique, never-reused addresses under concurrent requests and after process restart.
- Same-amount front-running attempt against another user's transaction is rejected because the deposit address differs.
- A transaction hash cannot be credited to another wallet, product, or intent.
- Exact amount; underpayment, overpayment and multiple-output aggregation are tested and documented.
- Unconfirmed transactions are never credited; chain reorg/confirmation policy is tested.
- Duplicate concurrent verification credits exactly once.
- Expired/late payment is detected and reconciled; no address is recycled.
- Database crash between chain lookup and settlement leaves either no credit or one complete credit, never a partial state.
- Treasury sweep, low-balance, fee, xpub exposure and key-rotation procedures are tested.

Until then, the correct production behavior is: NESS Voice identities and free calling functionality may be tested, but paid NCH minute purchases remain unavailable.


## 8. Current Voice hardening and explicit release limits (2026-11-25)

- `_voip_purchase_binding_ready()` returns the literal boolean `False`. No environment variable, configuration file or API parameter can open paid Voice minute sales. The normal Voice identity and free-call flows remain separate from paid purchase availability.
- The `/voip` page has a same-origin-only CSP for scripts, styles and fonts. The page does not load Google Fonts or third-party runtime JavaScript. The JavaScript source has no `innerHTML`, `insertAdjacentHTML`, `outerHTML`, `document.write` or `eval` sink; dynamic payment amount content is assembled with text nodes. These are source-level controls, not a claim that all possible XSS vectors across the whole suite have been formally eliminated.
- The API has a coarse pre-authentication POST rate guard before route authentication: 600 requests/minute per trusted client IP and 12,000/minute process-wide. Existing narrower endpoint controls remain active. The shared limiter uses fixed-window in-memory counters and is single-process only; a multi-worker deployment needs a shared limiter before scale-out.
- Voice audio exposes Economy, Balanced and Quality presets. They request 16/32/64 kbit/s `maxBitrate` sender caps where the browser permits `RTCRtpSender.setParameters`; packet-loss feedback may request lower caps. These are sender ceilings, not guaranteed actual codec bitrates. A status region reports when the browser accepts a cap or falls back to native congestion control. No continuous slider is implemented.
- Signaling is authenticated HTTP polling, not Flask-SocketIO/WebSocket. WebRTC media uses standard DTLS-SRTP; identity/signaling signatures use classical P-256 ECDSA. There is no PQC or Insertable Streams media transform.
- Web Push is optional and best-effort. It carries only a generic opaque event reference; authenticated inbox retrieval and explicit acceptance remain mandatory. It is not guaranteed background delivery and is not a native Android call service.
