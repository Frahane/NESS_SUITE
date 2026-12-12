# NESS SUITE M5.3.1.50 — Full Project Release

**Release date:** 2026-12-08  
**Base:** M5.3.1.49 full project archive  
**Overlay integrated:** M5.3.1.50 PWA Audio-Only Media Client  
**Delivery type:** Full project source archive (not an incremental patch)

## Delivery correction

This archive is the complete NESS SUITE project tree. It is assembled from the full M5.3.1.49 project archive and the verified M5.3.1.50 source overlay. The overlay was applied internally before packaging; the recipient does not need to download or apply a separate patch.

## Included

- Complete application source tree and existing project modules from M5.3.1.49.
- All 13 M5.3.1.50 overlay payload files, with their hashes checked against the patch manifest.
- Updated PWA audio-only LiveKit client, SFU control-plane changes, operator CLI, documentation and regression tests.
- Existing Termux/VPS deployment scripts, web assets, templates, tests, configuration examples and historical release records.
- `.env.example` files; no live `.env` secrets.

## Deliberately excluded

- Live `.env` files and credentials.
- SQLite databases and `-wal` / `-shm` files.
- Private keys, certificates containing private material, user uploads, logs, caches, Python bytecode and `node_modules`.
- The generated `static/vendor/livekit-client-2.26.2.umd.js`, its `.sha256` sidecar and generated license copy.

The last three LiveKit browser files were generated and verified by the operator in SmartIDE/Termux. Their exact bundle hash reported by the operator is:

```text
98f28b9999472f45fb933b1ee566fefb6abed399f8154345642fce8de4aa2494
```

The actual generated bundle bytes were not uploaded into this build environment, so they are not falsely represented as being inside this archive. The source archive contains the reproducible build script and npm command. On a clean extraction, regenerate the local web asset with:

```bash
cd native
npm run build:sfu-sdk
```

Then verify it from the project root:

```bash
sha256sum -c static/vendor/livekit-client-2.26.2.umd.js.sha256
```

This builds a browser JavaScript asset only. It does not build an APK or require Android Studio, Gradle, Xcode or a native LiveKit SDK.

## Validation performed on the assembled full tree

- Base M5.3.1.49 ZIP CRC: PASS.
- Base M5.3.1.49 release manifest: 482/482 file hashes and byte counts match.
- M5.3.1.50 patch ZIP CRC: PASS.
- M5.3.1.50 overlay payload: 13/13 file hashes and byte counts match its patch manifest.
- JavaScript syntax check for `static/js/voip-conference-media.js`: PASS.
- Node test suite: 118 passed, 0 failed.
- Python suite excluding the uncollectable `tests/test_burn_download_quota.py`: 806 passed, 12 skipped, 82 subtests passed, 9 warnings.

`tests/test_burn_download_quota.py` could not be collected in this isolated environment because `werkzeug.test` is not installed. It is not counted among the 806 passing tests.

## Operational status

This is a full source delivery for staging. It does **not** authorize production group audio. The SFU server image, DTLS/WebRTC dependency security, token-revocation behavior and real browser-to-browser media path must still pass their independent production gates. Existing 1:1 calling and the already validated foreground/background notification implementation were not rewritten by this M5.3.1.50 overlay.

## Applying the archive

Extract the ZIP into a new directory or over an existing source checkout. Preserve the operator's own `.env`, SQLite data, private keys and generated local SDK bundle separately. Do not replace live databases with archive contents. If the generated LiveKit browser bundle is absent, run the npm build command above.

## Final archive inventory

- Complete project directory: `NESS_SUITE/`.
- 486 regular files are present in the final ZIP, including this release report and the release manifest.
- The release manifest records SHA-256 and byte count for every project file except the manifest file itself (485 records).
- A local `tempmail.db` was found in the M5.3.1.49 source archive even though it was outside that release manifest. It was removed from this full release. The final archive scan found no SQLite databases, private keys, live `.env` files, logs or generated caches.
