# NESS SUITE M5.3.1.18 — Web Push, Termux & xPub Runtime

Date: 2026-12-01  
Baseline: M5.3.1.17  
Scope: NESS Voice browser call-alert delivery, Web Push runtime dependencies, Termux installation, watch-only BIP32 dependency reduction, and user-facing error privacy.

## 1. Delivery model

NESS uses the synchronous `pywebpush.webpush()` sender. It sends short encrypted wake-up payloads to browser push services using a VAPID keypair. NESS does not operate or require a dedicated push daemon. Browser push infrastructure is provided by the browser vendor's push service; the NESS server only needs outbound HTTPS connectivity.

Web Push is an alert/wake-up transport. It does not carry microphone/audio media, replace WebRTC signaling, or guarantee a call can establish media. WebRTC connectivity remains governed by ICE/STUN/TURN and device/network capabilities.

The VoIP dispatcher now:

- starts only when Web Push or a configured native call-alert provider is ready;
- uses a bounded 2–10 second polling interval (default 2.5 seconds);
- sends with a five-second network timeout and a short event TTL;
- uses a minimal payload containing an event ID and expiry, not call identity or caller metadata;
- records delivery attempts and retires expired subscriptions on 404/410;
- does not allow a push delivery receipt to authorize or transition a call;
- never exposes VAPID, provider or transport diagnostics to end users.

## 2. Dependency separation

### xPub

The external BIP32 public-child derivation needed by NESS uses the standard-library implementation in `nch_xpub.py`. The optional `bip_utils`, `coincurve` and `ecdsa` packages are not required by the NESS xPub code path. `requirements-xpub.txt` and `requirements-xpub-termux.txt` are intentionally dependency-free.

This removes the incomplete `bip_utils==2.9.3` dependency tree from NESS's watch-only derivation path. The implementation is tested against the official BIP32 public derivation vector and the project's address formatting/checksum tests. The operator's real wallet still requires a successful address-vector comparison before xPub payment allocation is enabled.

### Web Push

`pywebpush` is an optional transport package and remains outside `requirements.txt` (the core application dependency file).

- General Python profile: `requirements-webpush.txt` pins `pywebpush==2.5.0`.
- Termux/Python 3.13 ARM64 profile: `requirements-webpush-termux.txt` pins `pywebpush==2.3.0` to retain a lower `cryptography` minimum than 2.5.0.

Both profiles require `aiohttp` because pywebpush imports it at module load, even though NESS uses the synchronous `webpush()` path that performs the outbound request with `requests`. This dependency is not optional for a normal `from pywebpush import webpush` import.

The Termux profile uses documented pure-Python modes for `aiohttp`, `multidict`, `yarl`, `propcache`, and `frozenlist`, avoiding native C extension compilation where those packages support a Python fallback. This is slower than compiled extensions but fits NESS's low-volume call-alert dispatch. The installer is `scripts/install_webpush_termux.sh`.

Termux install:

```bash
bash scripts/install_webpush_termux.sh
```

The installer requires Termux ARM64 and Python 3.10+. It installs only the Web Push transport and verifies the actual `pywebpush` import stack. It does not install or modify the core application dependencies, the broken/incomplete `bip_utils` tree, or any unrelated package. If an upstream dependency changes its build interface and the installer fails, preserve the pip error and do not bypass dependencies with `--no-deps`.

Check the installed import stack without needing VAPID credentials:

```bash
python scripts/check_webpush_runtime.py --imports-only
```

## 3. Web Push activation

Generate a dedicated VAPID P-256 keypair and a separate subscription-encryption storage key:

```bash
python scripts/generate-voice-push-keys.py
```

The generator creates `ness_voice_vapid_private.pem` with owner-only permissions and prints the public key, absolute private-key path, storage key and subject placeholders. Keep the private PEM and storage key out of source control and never send them in support logs.

Set these values in `.env` (replace placeholders with locally generated output):

```dotenv
NESS_VOIP_WEB_PUSH_ENABLED=1
NESS_VOIP_VAPID_PUBLIC_KEY=<generated-public-key>
NESS_VOIP_VAPID_PRIVATE_KEY=/absolute/private/path/ness_voice_vapid_private.pem
NESS_VOIP_VAPID_SUBJECT=mailto:operator@example.org
NESS_VOIP_PUSH_STORAGE_KEY=<generated-32-byte-storage-key>
NESS_VOIP_PUSH_POLL_INTERVAL_SECONDS=2.5
```

Ensure the private PEM is readable only by the application user (`chmod 600`). Never reuse the NCH, wallet, native FCM/APNs or other application encryption keys.

Then run:

```bash
python scripts/check_webpush_runtime.py
```

The output `READY` means the sender package/import dependencies, VAPID P-256 public/private pair and subscription-encryption key passed local checks. It does not prove a browser subscription exists or that a push provider accepted a real message.

Restart Flask/Waitress after changing `.env`. Open NESS Voice from the HTTPS application origin (or localhost during local development), grant browser notification permission and complete device subscription registration. Test with a second online identity/browser/device and initiate an incoming call. The service worker presents the notification and opens/focuses NESS Voice; the normal authenticated call inbox still decides whether the call is live.

## 4. Resource and infrastructure limits

- No local PrivateNess daemon is required for Web Push.
- No self-hosted push gateway is required.
- No idle VoIP dispatcher thread is started if no notification transport is configured.
- When configured, one background worker polls at a bounded interval and sends short payloads.
- Browser push delivery depends on the browser's vendor push service, device notification settings, network access and subscription validity.
- Web Push is not a substitute for TURN. STUN-only WebRTC may work on many paths but is not reliable across all carrier NATs/firewalls. A TURN relay or a managed TURN service remains a separate media-connectivity decision.

## 5. User-facing error policy

Browser/app users receive neutral actionable wording (for example, call alerts are temporarily unavailable). They do not receive Python exception names, dependency/module names, VAPID configuration details, SQLite errors, hostnames or provider responses.

Detailed reasons remain in operator diagnostics and server logs. Secret values, VAPID private-key contents, push subscription auth secrets and complete provider responses must not be logged.

## 6. Verification performed in this source build

- Python: `526 passed, 9 skipped, 79 subtests passed` using `python -m pytest -q --ignore=tests/test_burn_download_quota.py`.
- The ignored tests include environment-specific or browser-dependent cases. `tests/test_burn_download_quota.py` could not be collected in this audit runtime because `werkzeug.test` is unavailable; it is not counted as passed.
- Node: `34 passed` using `node --test tests/*.js tests/*.mjs`.
- `python -m compileall -q .`: PASS.
- `node --check static/js/voip.js`: PASS.
- The VoIP dispatcher/outbox integration test uses a fake provider and temporary SQLite database. A real browser push-provider delivery was not executed in this build environment. Complete that acceptance test from the operator's Termux/server after installing the sender and registering a browser subscription.
