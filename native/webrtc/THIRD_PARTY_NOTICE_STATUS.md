# WebRTC third-party notice status

M5.2 records exact upstream SDK versions and binary identity but does not vendor
or link the binaries into the NESS SUITE application targets.

Before a distributable APK/AAB/IPA may include these artifacts, release engineering
must collect the exact license and third-party notice files shipped in the resolved
Android AAR and Apple XCFramework, audit transitive native components, and include
all required notices in the product's legal/third-party notices surface.

The Maven artifact metadata for the Android SDK identifies a BSD 3-Clause license.
The iOS Specs repository itself has an MIT repository license, but that repository
license must not be mistaken for a complete license grant covering every binary
component inside the WebRTC XCFramework. The upstream and transitive notices still
require inspection from the exact downloaded release artifacts.

No binary was downloaded or redistributed in this M5.2 archive. No legal clearance
is claimed by the dependency pin.
