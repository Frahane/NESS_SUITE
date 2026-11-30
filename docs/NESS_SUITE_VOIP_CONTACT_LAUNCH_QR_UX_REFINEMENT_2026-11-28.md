# NESS SUITE — VoIP Contacts, QR Identity & Launch UX Refinement

**Date:** 2026-11-28  
**Baseline:** `NESS_SUITE_VoIP_UX_RedTeam_Merge_2026-11-28.zip`  
**Scope:** NESS Voice contacts comprehension, QR identity rendering, installed-app launch branding.  
**Release posture:** source changes and automated checks delivered; physical-device and native build qualification remain outstanding.

## 1. Contacts: first-use comprehension

The Contacts view now explains the user's next action without requiring an accordion to be opened:

- The section is titled **Your contacts** and has a one-sentence explanation of how a contact is added.
- The first-use state says **0 contacts · Add your first contact below**.
- Primary actions are **Add contact** and **Show my QR**.
- The visible **Add a contact** card presents two distinct routes: **Scan their QR** (the phone camera opens the sender's invitation) or **Enter their identity code** (paste the complete public identity code).
- The field is labelled **Their public identity code** and its action is **Review identity**. Review remains explicit; no imported identity is automatically trusted or saved.
- The saved area is separately titled **Contact list**, explains the confirmed-fingerprint call requirement, and gives a useful empty state.
- Search, filters and 12-item pagination remain in place. The call-recipient selector still works over the full saved-contact set rather than only the currently visible page.
- The Add contact action focuses the identity-code field. An invitation opened on the same device can prefill that field for review.

Responsive styling gives the two intake methods clear visual separation on narrow screens. Keyboard focus and existing ARIA semantics remain available.

## 2. QR identity: preserve the real brand geometry

The previous QR overlay drew the source image into a square destination, which could distort a non-square logo. The updated renderer:

1. Reads the source logo's alpha channel and crops only transparent padding.
2. Computes the rendered width and height from the visible logo's real aspect ratio.
3. Places the mark on a restrained white rounded plaque with a fine border and soft shadow.
4. Keeps QR error correction at level H and generates locally through the bundled QR library.
5. Marks the QR as downloadable only after both QR and brand-mark rendering succeed.

The checked source logo is 300 × 335 pixels; its visible alpha bounds are 248 × 279 pixels (aspect ratio approximately 0.889). The browser-rendered QR plaque in the visual harness preserved that ratio (46 × 52 pixels; approximately 0.885), rather than vertically compressing the mark.

The generated QR was decoded from the actual JavaScript canvas output using OpenCV. The decoded payload was 220 characters and began with the expected NESS invitation URL and `ness_voice_identity` fragment. This is a software decode check, not a physical phone-camera certification.

The QR dialog is now a compact responsive sheet: the header and action area remain visible, while instructions scroll within the body. Visual checks were performed at 390 × 844 and 360 × 740 CSS-pixel viewports.

## 3. Sharing semantics and privacy

The share panel now states plainly:

> NESS Voice does not send SMS or chat messages. Show this QR in person, or copy the invitation link and send it yourself in the messaging app you choose.

The recipient reviews the public identity and verifies the complete fingerprint through a separate trusted channel before trusting or calling. Only public identity material is carried by the invitation; private keys are not included.

The identity is placed in the URL fragment, not the query string. Fragments are not included in the HTTP request target or the Referer header. No third-party QR service or operating-system share sheet is used.

## 4. Launch branding: distinguish PWA from native shell

The screenshot provided is consistent with the browser-generated Android PWA splash screen. Chrome derives this screen from the web app manifest, including the app `name`, background color and icons. The manifest has therefore been shortened from `NESS SUITE — PrivateNess Network` to the concise, valid name `NESS SUITE`, and all HTML manifest references have been cache-busted.

**Important platform limit:** a standard Chrome Android PWA manifest does not provide an app-controlled setting to hide only the splash-screen title while retaining a valid, properly named installable app. The PWA splash may therefore continue to show the shorter text `NESS SUITE`. We did not blank or falsify the app name, because that would damage the app's identity, accessibility and install/launcher behavior.

For the actual native shells, logo-only launch screens have been prepared:

- **Android:** a dark launch background with a centered transparent NESS mark; no text label.
- **iOS:** the launch storyboard now contains only an aspect-fit NESS mark image view; the previous text label has been removed.

These are source/configuration changes. Android SDK/Gradle and Xcode builds were not available here, so neither native launch screen has been validated in a produced APK/IPA or on physical hardware.

## 5. Files and regression boundary

Comparison against the 257-file UX/Red Team baseline:

| Result | Count |
|---|---:|
| Baseline files | 257 |
| Unmodified byte-identical files | 232 |
| Modified existing files | 25 |
| Deleted files | **0** |
| New native launch assets | 5 |
| New release documentation/manifest | 2 |
| Final source files in release archive | **264** |

High-risk server/payment/identity files confirmed byte-for-byte unchanged include:

- `app.py`
- `voip.py`
- `payment_intents.py`
- `payment_security.py`
- `nch_xpub.py`
- `config.py`
- `native/android/app/src/main/java/network/privateness/nesssuite/MainActivity.java`

The existing media ownership guard remains closed: `nativeWebRTCMedia` is not activated and the server still refuses `engine=native` claims. No NCH ledger, payment-intent, xPub or backend call-signaling implementation was changed in this refinement.

## 6. Verification

| Check | Result |
|---|---:|
| Python suite (excluding missing-dependency test module) | **274 passed** |
| Python skipped tests | 2 |
| Python subtests | 67 passed |
| Native/Node test suite | **57 passed, 0 failed** |
| Web app manifest JSON | Valid |
| iOS asset catalog JSON | Valid |
| Android theme/color/launch XML | Well-formed |
| iOS launch storyboard XML | Well-formed |
| QR JavaScript canvas visual test | Rendered |
| QR OpenCV decode | Passed; 220-character payload decoded |
| Contacts mobile visual check | Passed at 390 × 844 |
| QR dialog layout checks | Passed at 390 × 844 and 360 × 740 |
| Android APK/AAB build | Not performed |
| iOS Xcode/IPA build | Not performed |
| Physical Android camera scan | Not performed |
| Full Red Team scan after this refinement | Not performed |

The test module `tests/test_burn_download_quota.py` was excluded because `werkzeug` is not installed in this environment. The two skipped tests concern browser restrictions in the local Chromium environment. The QR/contacts visual checks used Chromium rendering of the production markup/styles/scripts in a controlled test harness; they are not a substitute for physical handset testing.

## 7. Release rule

This release changes the contact and identity-sharing experience only. It does not enable native WebRTC, alter call media ownership, or change NCH accounting. Before calling the launch and QR work production-qualified, verify the exact installed build on Android 10 with a physical QR scan, compare the received identity fingerprint, and inspect the logo-only native startup on-device.
