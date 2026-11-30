# Vendored third-party browser libraries

The QR generator is served from this origin so NESS Voice remains compatible with its strict `script-src 'self'` Content-Security-Policy and makes no QR-provider or third-party script requests. The HTML script element pins the exact local bytes with Subresource Integrity (SRI).

| File | Package/source recorded by upstream vendor manifest | Local integrity check | SRI |
|---|---|---|---|
| `qrcode-1.5.3.min.js` | npm `qrcode@1.5.3`, `lib/browser.js`, bundled as an ES2017 browser IIFE with esbuild 0.24.2 | SHA-384 recomputed over the delivered file and matched against the HTML integrity attribute | `sha384-4cElnUkeTDXM9zfRti3zi0wnPxI7nV7j/Op7mQ84ToEdcSoLXD2VuLhfkE8yO1+P` |

The upstream package/tarball was not re-fetched in this merge environment. Package provenance above is retained from the supplied candidate-branch vendor note; the locally delivered byte-level SRI match was independently recomputed here. Do not treat this as a fresh registry provenance audit.

The exposed API includes `QRCode.create`, `QRCode.toCanvas`, `QRCode.toDataURL`, and `QRCode.toString`. The QR code is generated entirely in the browser; no external QR service receives the identity code.

License: `qrcode-LICENSE.txt` (MIT).

To update, retrieve the exact package tarball from its canonical registry, verify its registry integrity metadata, rebuild the browser bundle reproducibly, recompute the local SRI value, and update the pinned `integrity` attribute.
