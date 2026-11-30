# NESS Voice Continuity Engine

This document describes the invitation, presence, recovery and billing invariants implemented by the current NESS Voice build.

## 1. Authority boundaries

- The server is authoritative for invitation state, participant ownership, call lifecycle, presence leases and credit settlement.
- Browser tabs may coordinate presentation and polling, but BroadcastChannel, localStorage leases and client timers are not authorization boundaries.
- A Push notification is a wake-up hint only. It does not accept a call, authenticate the caller or authorize media.
- A full page navigation destroys the browser's `RTCPeerConnection`. The application does not claim to restore an old media transport after a reload.
- NCH purchase sales remain disabled by the code-level purchase-binding gate.

## 2. Invitation lifecycle

The active states are `ringing`, `accepted` and `connected`. Terminal states include `rejected`, `missed`, `cancelled`, `failed` and `ended`.

A new call requires all of the following:

- An authenticated NESS Voice identity signature.
- A valid device identifier and tab-session identifier.
- A cryptographically random idempotency key (22–80 Base64URL characters).
- A valid, active recipient identity.
- No block relationship, no active call for either participant and positive caller credit.

Call creation runs under `BEGIN IMMEDIATE`. The unique `(caller_id, request_key)` index makes retries for one request converge on one call. Reusing a key with another recipient, device or tab is rejected. A database trigger independently prevents an identity from participating in more than one active call, whether as caller or callee.

The current ring window is 45 seconds. A Push outbox event is inserted in the same transaction as the invitation and has a 30-second maximum lifetime. If the invitation is accepted, cancelled, rejected or otherwise ended before dispatch, its pending outbox event is expired.

Accept is serialized under `BEGIN IMMEDIATE`. Only the first device/tab can move the invitation from `ringing` to `accepted`. A retry from the same owner tab is idempotent; another tab or device receives a conflict. Once a call is accepted, signaling and billing heartbeats are bound to the device/tab tuple recorded on that participant side.

There is no call waiting in this build. A participant already in `ringing`, `accepted` or `connected` state is busy and cannot be invited into another call. This policy is enforced both by route checks and database triggers.

## 3. Presence leases and multiple devices

Presence is stored per `(wallet_id, device_id)` lease, with a 75-second TTL. An offline update deletes only that device's lease; it cannot clear another device's presence.

Aggregate presence priority is:

1. `busy` if any active call exists or any live device lease is busy;
2. `online` if at least one live device is online;
3. `away` if at least one live device is away and none is online;
4. `offline` when no live lease remains.

A browser tab leader publishes presence for its browser profile. Web Locks are preferred; a short localStorage lease is the fallback. These mechanisms reduce duplicate polling in a browser profile but do not establish security trust. Server-side one-active-call enforcement remains authoritative across tabs and devices.

Each identity has one active call at a time across all its devices. An incoming invitation can be surfaced on multiple registered browser contexts; the server performs a first-accept-wins election under `BEGIN IMMEDIATE`. Acceptance binds the call to exactly one accepting device and tab. Other devices can observe that the identity is busy and reconcile the call state; they cannot take over its media signaling or heartbeat stream. This is session ownership election, not a cryptographic per-device credential or an independent per-device revocation system.

Device identifiers are installation-scoped coordination identifiers, not independent cryptographic identities. The NESS Voice identity key remains the authentication principal. A device holding a valid restored identity can authenticate as that identity; this build does not claim independent per-device cryptographic revocation.

## 4. Tab leadership

One visible tab per identity attempts to coordinate incoming polling and presence heartbeats.

- Web Locks API is preferred.
- A 12-second localStorage lease renewed every 4 seconds is used when Web Locks are unavailable.
- A hidden tab releases leadership and publishes `away`; an actual page exit attempts an `offline` update.
- Cross-tab messages contain only invalidation/event metadata (identity scope, event type, source, nonce and call identifiers). Contact names, notes, public-key material and fingerprints are not broadcast.
- If storage coordination is unavailable, the page remains usable. Server-side call ownership checks still prevent another tab from controlling a call bound to a different tab identifier.

## 5. Recovery after page restart

The active call identifier is stored in tab-scoped `sessionStorage`. On a new page context, only the exact session marker matching the authenticated identity, device and tab can be reconciled as an interrupted local session.

For a connected call, recovery settles only the last server-confirmed billing interval. It then closes the destroyed media session and releases unused reserved seconds. Reserve release uses a unique ledger idempotency key (`release:<call_id>`) and the call row's reserve is cleared atomically.

A recovery request without a matching marker never terminates a call owned by another tab or device. Instead, the UI records that the identity is busy and polls the server-side call status at a bounded interval until it becomes terminal. A stale call is ended by server cleanup when heartbeat/disconnection grace expires. The client watches foreign-session status with a bounded four-second poll; it does not attempt to seize another device’s media session.

A page reload cannot resume the old microphone stream, ICE state or `RTCPeerConnection`. A fresh call is required after a full reload.

## 6. ICE recovery

Only the caller currently initiates ICE restarts. The browser uses bounded retries with delays of 800 ms, 1.8 s and 3.2 s, and a 4-second response window after each successfully signaled restart. A 20-second local recovery deadline prevents unbounded retry loops when signaling never returns to a stable state.

The server's connection-recovery grace remains authoritative. A successful signaling POST is not treated as proof of media recovery; the browser waits for the actual peer connection state to become `connected`.

## 7. Billing invariants

- Billing begins only after both participants have fresh, connected media heartbeats and the server transitions the call to `connected`.
- Heartbeat freshness is limited to 5 seconds.
- Each billing heartbeat settles no more than the configured maximum delta (2 seconds).
- Disconnected intervals are not accrued as billable media time.
- Fractional milliseconds remain in the wallet and carry across calls; repeated short calls cannot avoid second-level billing.
- Call-time is reserved before it can be consumed. Consumed time is posted to the append-only ledger; unused reserve is released once on termination.
- Browser wall clocks do not set the amount charged.

## 8. Audit events and retention

`voip_call_events` records lifecycle events such as call creation, acceptance, media connection, media interruption/recovery/failure and termination. It deliberately does not store SDP, ICE candidates, audio, contact names, IP addresses or other media contents. Event rows are append-only while retained with their call. Completed call records and their event trail are retained for 90 days by cleanup.

## 9. Operational limitations

- Background delivery still depends on browser/OS Push support and delivery timing; it is not guaranteed.
- Browser tabs can be suspended or killed. Presence is therefore a TTL lease, not a promise that a user will answer.
- A true multi-instance deployment needs a shared coordination/queue design; the current SQLite WAL and in-process dispatcher assumptions are for a single application instance.
- TURN availability, production TLS, Android physical-device behavior and real two-device call quality must be validated in deployment.
- No commercial purchase flow is enabled. The NCH merchant transaction-to-intent binding issue remains a separate unresolved release gate.
