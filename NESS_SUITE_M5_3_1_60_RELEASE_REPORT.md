# NESS SUITE M5.3.1.60 — NCH-only UI / Groups invitation UX

Date: 2026-12-11
Base: M5.3.1.59

## Delivery scope

- Removed customer-facing USDT amounts and labels from TempMail, Burn, Burn Developer API, Storage, EmerSSH, Wormhole and NESS Voice purchase surfaces. Customers are told to pay in NCH; the exact NCH amount is fixed and displayed when a payment intent is created.
- Added compact NCH formatting (`k`, `M`) for payment amounts and receipts.
- Fixed TempMail mailbox address flex overflow using min-width constraints and safe wrapping.
- Simplified Groups creation to one primary “Create group & invitation link” action. Room title and capacity are optional advanced settings.
- Invitation links use a URL fragment containing the room ID and one-time/multi-use invite token. The fragment is parsed client-side and removed from browser history; the guest sees one Join action and does not manually enter room ID/token.
- IP Privacy copy now describes relay-only WebRTC behavior and the distinction between peer-visible ICE address and transport metadata handled by the relay operator. Existing relay-only ICE enforcement is retained; caller label says “IP hidden from you”.

## Critical payment architecture preserved

XBTS is a read-only pricing oracle only. It calculates the amount of NCH due from the configured commercial reference. It does not receive NCH payments, derive payment addresses, verify NCH transactions, or replace the PrivateNess Network chain.

NCH payment remains on the existing Skycoin Fiber / PrivateNess Network path: Account xPub-derived per-intent NCH address allocation, configured PrivateNess node/explorer transaction lookup, canonical block inclusion checks, and confirmation depth. No xPub, wallet derivation, payment-intent, Fiber explorer, transaction verification, or settlement implementation files were modified in this release.

## Validation

- Python: 161 passed across xPub, Fiber transaction verification, source-bound payment, XBTS oracle, SFU/Coturn, group moderation and paid IP privacy tests.
- Node: 16 passed across checkout runtime, payment retry/UI, voice identity/QR and service-worker push flows.
- JavaScript syntax: all 28 top-level `static/js/*.js` files passed `node --check`.
- Python syntax: all top-level Python modules passed `py_compile`.

## Explicit limits

- Plan cards say “Pay in NCH” / “NCH at checkout”; this release does not add a separate live-quote API for every plan card. The exact NCH due is displayed at checkout, from the current XBTS quote.
- Group live audio is still dependent on a separately deployed and qualified SFU. This release improves room creation/invitation UX and does not claim to deploy the SFU.
- IP Privacy only protects the peer-facing WebRTC ICE path when the server grants a TURN relay-only configuration. The relay infrastructure necessarily handles network metadata to transport packets; this is not a promise of anonymity from the relay operator or network provider.
- No real-device, public DNS, real payment or live media test is claimed by this local artifact validation.

## Installation

Manually update the project from this ZIP. Do not replace `.env`, SQLite databases, wallet data or private secrets. No CLI deployment step is required.
