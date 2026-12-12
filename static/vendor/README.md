# Local LiveKit browser SDK

The browser bundle is intentionally not loaded from a third-party CDN. Build the exact pinned upstream UMD artifact with:

```sh
cd native
npm run build:sfu-sdk
```

The build script downloads the exact `livekit-client@2.26.2` npm tarball, validates its package metadata, copies the upstream self-contained UMD file and Apache-2.0 license, then writes the SHA-256 digest. It does not run package lifecycle scripts.

The output is `static/vendor/livekit-client-2.26.2.umd.js`. Configure `NESS_VOIP_SFU_CLIENT_SDK_READY=1` and set `NESS_VOIP_SFU_CLIENT_SDK_SHA256` to the digest only after verifying the file and completing the browser/WebView test matrix. A missing file or digest mismatch keeps the media start gate closed.
