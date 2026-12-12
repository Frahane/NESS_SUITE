# NESS SUITE M5.3.1.51 — Groups Workspace and NCH Sales Gates

Date: 2026-12-09
Base: M5.3.1.50 full project

## User-visible correction

- Added a first-class **Groups** tab to the NESS Voice workspace.
- Moved the complete conference governance and NCH subscription panel out of Settings into the Groups view.
- Kept wallet, minute packages, audio profile and general security preferences in Settings.
- Updated tab routing and persisted-view validation for the new `groups` view.
- Replaced stale copy that implied an Android/native client was mandatory. The group media plane is browser/PWA-first.
- The subscription panel reports the monthly price, sales state and precise server-side release-gate reason.

## Policy corrections

- `/api/voip/config` no longer returns `enabled=false` and `available=false` unconditionally. It reports availability only when the operator enabled group calls, configured a valid positive monthly NCH price, and the SFU/PWA-SDK/token-revocation release gate passes.
- The optional Android native host is not a dependency of the universal PWA media gate.
- Subscription checkout and payment verification are refused while group media is not release-ready. This prevents selling a 30-day entitlement for a service that cannot yet start.
- Invitees remain free; only the room owner pays the monthly subscription.

## Deployment configuration

The sample `.env.example` remains fail-closed. The operator must set a real commercial price and independently qualify the exact media and payment infrastructure before setting sales flags. Do not copy test values from pytest fixtures. No production SFU image, payment binding, chain transaction or physical browser media call is attested by this source-level release.
