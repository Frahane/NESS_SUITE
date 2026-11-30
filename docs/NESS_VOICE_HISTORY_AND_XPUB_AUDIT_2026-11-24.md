# NESS Voice history controls and NCH xPub intake audit

Date: 2026-11-24

## 1. Call history: implemented behavior

Call history is a per-identity view, not the authoritative call ledger.

- The history viewport scrolls independently from the document on touch and desktop devices.
- An identity can hide an ended/missed/cancelled/rejected/failed call from its own history.
- Hiding an item does not delete the `voip_calls` record, alter append-only `voip_call_events`, affect the other participant's history, or change billing.
- The delete endpoint is signed and identity-authenticated, verifies that the caller is one of the two participants, is idempotent, rate-limited, and refuses to hide an active call.
- The UI uses a confirmation dialog and only refreshes the list after the server confirms success.

Cancellation semantics are now distinct from ending an established call:

- `/cancel` is for a caller cancelling during `ringing` or `accepted` before media is connected. It records `state=cancelled`, `end_reason=caller_cancelled`.
- `/end` remains the terminal action for a call that reached the connected stage (or an established session being torn down). A successful connected call can therefore be displayed as Completed; an `ended` row without `connected_at` is never labelled Completed.
- The client reconciles a cancel race against authoritative server state. It does not dismiss the call UI unless the server confirms a terminal state or confirms an established call was ended.

History deletion is intentionally soft-hide scoped to the requesting identity. The database retains the operational/audit history under its normal retention policy.

## 2. xPub material supplied during the session — corrected intake result

The three extended public keys are not copied into this repository, documentation, tests, `.env`, logs or ZIP archives. The three receiving addresses remain the non-secret public test vectors in `nch_xpub_vectors.py`.

The Account xPub was re-supplied from the wallet screenshot on 2026-11-25. Its Base58Check checksum, 82-byte extended-key serialization, xpub version and depth-3 account metadata passed the local structural checks performed in-session. This supersedes the earlier rejection of a differently transcribed string from 2026-11-24. No xPub key strings are embedded in the repository, tests, `.env`, logs or ZIP archives.

The actual cryptographic derivation of `/0/0`, `/0/1` and `/0/2` against the three fixed receiving-address vectors has not yet been run, because the pinned `bip_utils==2.9.3` dependency was unavailable in the isolated build environment. Structural checks do not prove address-vector equality. Only the depth-3 Account xPub is required by the runtime allocator; receive/change branch xPubs remain optional supplemental hierarchy checks.

The user clarified that this wallet is **not used for Skywire rewards** and that they do not operate a Skywire node. It is used with the wallet application to interact with applications; the user changes the Fiber node URL to the PrivateNess node to view NESS. The earlier recommendation to reject this xPub because of Skywire reward correlation remains withdrawn.

An Account xPub is public but privacy-sensitive: its public descendants can reveal the relationship between derived addresses. Creating a separate treasury wallet is an operational privacy choice, not a prerequisite imposed by PrivateNess.

## 3. Runtime derivation profile and validation

The wallet profile under review is `m/44'/8000'/0'`; receiving addresses are derived from the account public key along `/0/index`. The Account xPub must be depth 3, have the expected account child index, pass Base58Check and be accepted by the pinned secp256k1 BIP32 library. The three fixed wallet vectors `/0/0`, `/0/1`, `/0/2` must match byte-for-byte. The xpub serialization alone cannot prove its hardened ancestors or the BIP44 coin-type label; exact matching of all three wallet-generated receive-address vectors is the required operational cross-check. Optional branch xPubs add a separate hierarchy audit.

Never provide the seed, mnemonic, xprv, private key, wallet password or signer credential.

## 4. Payment-intent integration and release gate

The allocator is now connected through `payment_intents.py`. TempMail, Burn, Storage, SSH Access, Wormhole and NESS Voice payment-intent creation paths reserve an address and persist it in `payment_intents.pay_address` inside a `BEGIN IMMEDIATE` transaction. Their transaction verifiers use the destination stored in that intent, not the global static address. The UI no longer falls back to a page-wide address when intent creation fails.

`NCH_XPUB_ENABLED=1` is the fail-closed default; the Account xPub has passed structural intake checks, but new paid intents remain blocked until the deployment is configured and runtime derivation/vector validation is completed. If enabled, a missing/invalid xPub or derivation failure blocks intent creation; it never falls back to the shared address. The `NCH_PAYMENT_ADDRESS` compatibility path is used only when xPub mode is explicitly disabled.

`_voip_purchase_binding_ready()` intentionally remains `False`. Unique intent-address plumbing is now present, but the actual key vectors, live PrivateNess endpoint behavior, persistent late-payment/reorg reconciliation and Voice-specific adversarial acceptance suite are not certified. NESS Pay merchant invoices remain separate and use the merchant's `pay_to_address`.

The complete implementation state and test limitations are recorded in `docs/NCH_XPUB_PAYMENT_INTENT_INTEGRATION_2026-11-24.md`.

## 5. References

- Skywire reward xPub documentation: account-level xPub is depth 3; receive and change chains are depth 4; external is `/0`, change is `/1`.
- Skycoin wallet documentation: BIP44 external/change sequences, account index currently fixed to 0, xPub watch-only wallets can derive/monitor but cannot spend, and xPub sharing is privacy-sensitive.
- PrivateNess Skycoin tooling guide: PrivateNess configuration identifies NESS/NCH and reports `bip44_coin=8000` through the configured node status. Wallet/node must actually be pointed at that PrivateNess configuration.

These upstream references describe the required format and environment; they do not certify the user's wallet network configuration. The local wallet-generated vectors are still the acceptance oracle.


## 6. Regression checks included in this update

- A third, unrelated identity cannot hide another pair's call history (generic 404).
- Repeated identity-scoped hide requests remain idempotent.
- The other participant's history and the underlying call ledger remain unchanged.
- Active calls cannot be hidden.
- A caller can cancel in `ringing` or `accepted` before media connection; that transition is recorded as `cancelled` / `caller_cancelled`, not `completed`.
