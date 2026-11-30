# Android WebView camera permission — M5.3.1.3a

The NESS Voice contact QR scanner uses `getUserMedia({ video })` only after an explicit user click. The trusted Android WebView host allows only `RESOURCE_VIDEO_CAPTURE` requests made by the pinned NESS origin on `/voip`, after Android grants `Manifest.permission.CAMERA`.

Microphone and camera permission requests are separate. A camera grant never grants `RESOURCE_AUDIO_CAPTURE`; a microphone grant never grants `RESOURCE_VIDEO_CAPTURE`.

A source audit found duplicate `onRequestPermissionsResult(int, String[], int[])` declarations in `MainActivity.java`. The duplicate override was merged into one dispatcher for notifications, microphone and camera. `native/tests/native-shell.test.mjs` now guards against reintroducing duplicate overrides.

This is an Android shell prerequisite and does not enable or claim native WebRTC. `nativeWebRTCMedia` remains false, the server's native media claim remains forbidden, and the WebView continues to own production media.
