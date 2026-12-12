import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const nativeRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const repoRoot = path.resolve(nativeRoot, '..');
const read = (relative) => fs.readFileSync(path.join(nativeRoot, relative), 'utf8');

function preflight(env) {
  return spawnSync(process.execPath, [path.join(nativeRoot, 'scripts', 'preflight.mjs')], {
    cwd: nativeRoot,
    env: { ...process.env, ...env },
    encoding: 'utf8'
  });
}

test('native build preflight requires a canonical HTTPS origin', () => {
  const missing = preflight({ NESS_SERVER_ORIGIN: '' });
  assert.notEqual(missing.status, 0);
  assert.match(missing.stderr, /NESS_SERVER_ORIGIN is required/);

  const http = preflight({ NESS_SERVER_ORIGIN: 'http://ness.example.test' });
  assert.notEqual(http.status, 0);
  assert.match(http.stderr, /canonical HTTPS origin/);

  const pathBound = preflight({ NESS_SERVER_ORIGIN: 'https://ness.example.test/tenant' });
  assert.notEqual(pathBound.status, 0);
});

test('development preflight accepts the approved origin and reports real native alert prerequisites', () => {
  const result = preflight({
    NESS_SERVER_ORIGIN: 'https://ness.example.test',
    NESS_APP_ID: 'com.privateness.nesssuite.dev',
    NESS_BUILD_CHANNEL: 'development'
  });
  assert.equal(result.status, 0, result.stdout + result.stderr);
  assert.match(result.stdout, /privileged native bridge: exact-origin \+ main-frame \+ trusted product\/Voice path allowlists \(method-scoped\)/);
  assert.match(result.stdout, /Android native push disabled/);
  assert.match(result.stdout, /Android call alert engine: source integrated/);
  assert.match(result.stdout, /iOS ordinary APNs Suite alerts: source integrated/);
  assert.match(result.stdout, /Apple PushKit\/CallKit: source integrated; reserved for genuine NESS Voice calls/);
});

test('release signing is platform-specific and cannot be replaced by a generic readiness flag', () => {
  const androidMissing = preflight({
    NESS_SERVER_ORIGIN: 'https://ness.example.test',
    NESS_BUILD_CHANNEL: 'release',
    NESS_APP_ID: 'com.privateness.nesssuite',
    NESS_RELEASE_ORIGIN_APPROVED: '1'
  });
  assert.notEqual(androidMissing.status, 0);
  assert.match(androidMissing.stderr, /--android-release or --ios-release/);
});

test('Android release requires an existing keystore path and all signing secrets', () => {
  const tempDir = fs.mkdtempSync(path.join(process.env.TMPDIR || '/tmp', 'ness-signing-'));
  const keystore = path.join(tempDir, 'release.jks');
  const firebaseConfig = path.join(nativeRoot, 'android/app/google-services.json');
  const existedFirebaseConfig = fs.existsSync(firebaseConfig);
  const priorFirebaseConfig = existedFirebaseConfig ? fs.readFileSync(firebaseConfig) : null;
  fs.writeFileSync(keystore, 'test-keystore-placeholder');
  if (!existedFirebaseConfig) {
    fs.writeFileSync(firebaseConfig, JSON.stringify({client:[{client_info:{android_client_info:{package_name:'com.privateness.nesssuite'}}}]}));
  }
  try {
    const result = spawnSync(process.execPath, [path.join(nativeRoot, 'scripts', 'preflight.mjs'), '--android-release'], {
      cwd: nativeRoot,
      env: {
        ...process.env,
        NESS_SERVER_ORIGIN: 'https://ness.example.test',
        NESS_APP_ID: 'com.privateness.nesssuite',
        NESS_RELEASE_ORIGIN_APPROVED: '1',
        NESS_ANDROID_KEYSTORE_PATH: keystore,
        NESS_ANDROID_KEYSTORE_PASSWORD: 'protected-test-value',
        NESS_ANDROID_KEY_ALIAS: 'ness-release',
        NESS_ANDROID_KEY_PASSWORD: 'protected-test-value',
        NESS_ANDROID_SIGNING_CERT_SHA256: 'ab'.repeat(32)
      },
      encoding: 'utf8'
    });
    assert.equal(result.status, 0, result.stdout + result.stderr);
    assert.doesNotMatch(result.stdout + result.stderr, /protected-test-value/);
    const invalidPin = spawnSync(process.execPath, [path.join(nativeRoot, 'scripts', 'preflight.mjs'), '--android-release'], {
      cwd: nativeRoot,
      env: {
        ...process.env,
        NESS_SERVER_ORIGIN: 'https://ness.example.test',
        NESS_APP_ID: 'com.privateness.nesssuite',
        NESS_RELEASE_ORIGIN_APPROVED: '1',
        NESS_ANDROID_KEYSTORE_PATH: keystore,
        NESS_ANDROID_KEYSTORE_PASSWORD: 'protected-test-value',
        NESS_ANDROID_KEY_ALIAS: 'ness-release',
        NESS_ANDROID_KEY_PASSWORD: 'protected-test-value',
        NESS_ANDROID_SIGNING_CERT_SHA256: 'not-a-certificate-pin'
      },
      encoding: 'utf8'
    });
    assert.notEqual(invalidPin.status, 0);
    assert.match(invalidPin.stderr, /pinned release certificate SHA-256 fingerprint/);
  } finally {
    if (existedFirebaseConfig) fs.writeFileSync(firebaseConfig, priorFirebaseConfig);
    else fs.rmSync(firebaseConfig, { force: true });
    fs.rmSync(tempDir, { recursive: true, force: true });
  }
});

test('iOS release requires a valid team id and distribution profile identifier', () => {
  const result = spawnSync(process.execPath, [path.join(nativeRoot, 'scripts', 'preflight.mjs'), '--ios-release'], {
    cwd: nativeRoot,
    env: {
      ...process.env,
      NESS_SERVER_ORIGIN: 'https://ness.example.test',
      NESS_APP_ID: 'com.privateness.nesssuite',
      NESS_RELEASE_ORIGIN_APPROVED: '1',
      NESS_IOS_DEVELOPMENT_TEAM: 'A1B2C3D4E5',
      NESS_IOS_PROVISIONING_PROFILE_SPECIFIER: 'NESS SUITE App Store'
    },
    encoding: 'utf8'
  });
  assert.equal(result.status, 0, result.stdout + result.stderr);
  assert.doesNotMatch(result.stdout + result.stderr, /A1B2C3D4E5/);
});

test('Android host uses exact origin rules and never exposes legacy JavaScript interfaces', () => {
  const java = read('android/app/src/main/java/network/privateness/nesssuite/MainActivity.java');
  const manifest = read('android/app/src/main/AndroidManifest.xml');
  const gradle = read('android/app/build.gradle');
  assert.match(java, /WebViewCompat\.addWebMessageListener/);
  assert.match(java, /Collections\.singleton\(trustedOrigin\.toString\(\)\)/);
  assert.match(java, /!isMainFrame \|\| !isTrustedOrigin\(sourceOrigin\) \|\| !isTrustedNativeBridgePage\(view\.getUrl\(\)\)/);
  assert.match(java, /suiteNotificationMethod \? !isTrustedSuiteProductPage\(pageUrl\) : !isTrustedVoicePage\(pageUrl\)/);
  assert.match(java, /case "getNativeSuiteNotificationPreferences"/);
  assert.match(java, /case "setNativeSuiteNotificationPreferences"/);
  assert.doesNotMatch(java, /addJavascriptInterface\s*\(/);
  assert.match(java, /MIXED_CONTENT_NEVER_ALLOW/);
  assert.match(java, /hasOnlyKeys\(request, "protocolVersion", "requestId", "method", "payload"\)/);
  assert.match(java, /versionValue instanceof Integer/);
  assert.match(java, /handler\.cancel\(\)/);
  assert.equal((java.match(/public void onRequestPermissionsResult\(/g) || []).length, 1,
    'Android permission results must be dispatched by one lifecycle callback');
  assert.match(java, /PermissionRequest\.RESOURCE_VIDEO_CAPTURE/);
  assert.match(manifest, /android\.permission\.CAMERA/);
  assert.match(manifest, /usesCleartextTraffic="false"/);
  assert.match(manifest, /allowBackup="false"/);
  assert.match(gradle, /minSdk 24/);
  assert.match(gradle, /targetSdk 36/);
  assert.match(gradle, /androidx\.webkit:webkit:1\.18\.0/);
  assert.match(gradle, /if \(keystorePassword\) storePassword keystorePassword/);
  assert.match(gradle, /if \(keyPasswordValue\) keyPassword keyPasswordValue/);
});

test('iOS host binds messages to the exact main-frame Voice origin and does not bypass microphone consent', () => {
  const swift = read('ios/NESS_SUITE/NESSMainViewController.swift');
  const plist = read('ios/NESS_SUITE/Info.plist');
  assert.match(swift, /message\.frameInfo\.isMainFrame/);
  assert.match(swift, /Set\(request\.keys\) == Set\(\["protocolVersion", "requestId", "method", "payload"\]\)/);
  assert.match(swift, /sameTrustedOrigin\(message\.frameInfo\.securityOrigin\)/);
  assert.match(swift, /isTrustedNativeBridgeURL\(message\.frameInfo\.request\.url\)/);
  assert.match(swift, /suitePreferenceMethod \? isTrustedSuiteProductURL\(pageURL\) : isTrustedVoiceURL\(pageURL\)/);
  assert.match(swift, /case \"getNativeSuiteNotificationPreferences\"/);
  assert.match(swift, /case \"setNativeSuiteNotificationPreferences\"/);
  assert.match(swift, /decisionHandler\(\.prompt\)/);
  assert.match(swift, /type == \.microphone/);
  assert.doesNotMatch(swift, /decisionHandler\(\.grant\)/);
  assert.match(plist, /NSMicrophoneUsageDescription/);
  assert.doesNotMatch(plist, /NSCameraUsageDescription/);
});

test('Android M4 alert engine is wired and reports prerequisites independently', () => {
  const java = read('android/app/src/main/java/network/privateness/nesssuite/MainActivity.java');
  const manifest = read('android/app/src/main/AndroidManifest.xml');
  const service = read('android/app/src/main/java/network/privateness/nesssuite/NativeCallAlertService.java');
  const messaging = read('android/app/src/main/java/network/privateness/nesssuite/IncomingCallMessagingService.java');
  const registrar = read('android/app/src/main/java/network/privateness/nesssuite/NativePushRegistrar.java');
  assert.match(java, /capabilities\.put\("incomingCallAlerts", true\)/);
  assert.match(java, /capabilities\.put\("nativePushRegistration", NativePushRegistrar\.isFirebaseConfigured\(this\)\)/);
  assert.match(manifest, /com\.google\.firebase\.MESSAGING_EVENT/);
  assert.match(manifest, /foregroundServiceType="mediaPlayback"/);
  assert.match(service, /player\.setLooping\(true\)/);
  assert.match(service, /prepareAsync\(\)/);
  assert.doesNotMatch(service, /player\.prepare\(\)/);
  assert.match(service, /requestRingtoneAudioFocus\(attributes\)/);
  assert.match(service, /AUDIOFOCUS_LOSS_TRANSIENT/);
  assert.match(service, /abandonAudioFocusRequest/);
  assert.match(registrar, /setInstanceFollowRedirects\(false\)/);
  assert.match(registrar, /effectivePort\(origin\) != effectivePort\(url\)/);
  assert.match(service, /Notification\.CallStyle\.forIncomingCall/);
  assert.match(service, /canUseFullScreenIntent\(context\)/);
  assert.match(messaging, /message\.getPriority\(\) == RemoteMessage\.PRIORITY_HIGH/);
});

test('iOS M4 uses PushKit only for genuine invitations and reconciles CallKit through signed status requests', () => {
  const coordinator = read('ios/NESS_SUITE/NESSCallCoordinator.swift');
  const registrar = read('ios/NESS_SUITE/NativePushRegistrar.swift');
  const identity = read('ios/NESS_SUITE/NativeDeviceIdentity.swift');
  const plist = read('ios/NESS_SUITE/Info.plist');
  assert.match(coordinator, /PKPushRegistry/);
  assert.match(coordinator, /reportNewIncomingCall/);
  assert.match(coordinator, /reconcileActiveCalls/);
  assert.doesNotMatch(coordinator, /guard !call\.answered, !statusChecksInFlight\.contains\(callID\)/);
  assert.match(coordinator, /if active\.answered \{\s*validState = acceptedState/s);
  assert.match(coordinator, /state == "accepted" \|\| state == "connected"/);
  assert.match(coordinator, /let expiryNumber = record\["expires_at"\] as\? NSNumber/);
  assert.match(coordinator, /finishCall\(callID: callID, reason: endedReason, reportToProvider: true/);
  assert.match(registrar, /call-status/);
  assert.match(coordinator, /registerStoredVoIPToken\(\)/);
  assert.match(coordinator, /acceptedObservationStartedAt/);
  assert.match(coordinator, /call\.answered \|\| call\.expiresAt > now/);
  assert.match(coordinator, /if !call\.answered && call\.expiresAt <= now/);
  assert.match(coordinator, /call\.answered \|\| call\.expiresAt > now/);
  assert.match(coordinator, /!call\.answered,[\s\S]{0,120}call\.expiresAt <= Int64\(Date\(\)\.timeIntervalSince1970\)/);
  assert.match(coordinator, /pendingActions\[callID\]\?\.operation == "answer"/);
  assert.match(coordinator, /reportToProvider: pending == nil/);
  assert.match(identity, /NESS-VOICE-NATIVE-CALL-STATUS-v1/);
  assert.match(plist, /<string>voip<\/string>/);
  assert.doesNotMatch(coordinator, /messageType == "call_stopped"/);
});

test('native project contains real application icons and a correctly referenced generated Xcode config', () => {
  const project = read('ios/NESS_SUITE.xcodeproj/project.pbxproj');
  const schemePath = path.join(nativeRoot, 'ios/NESS_SUITE.xcodeproj/xcshareddata/xcschemes/NESS_SUITE.xcscheme');
  const iconPath = path.join(nativeRoot, 'ios/NESS_SUITE/Assets.xcassets/AppIcon.appiconset/AppIcon-1024.png');
  const androidIconPath = path.join(nativeRoot, 'android/app/src/main/res/drawable-nodpi/ness_suite_mark.png');
  assert.match(project, /path = Config\/Native\.xcconfig/);
  assert.ok(fs.existsSync(schemePath), 'a shared NESS_SUITE scheme must exist for reproducible xcodebuild invocations');
  assert.match(fs.readFileSync(schemePath, 'utf8'), /BlueprintName="NESS_SUITE"/);
  assert.ok(fs.existsSync(iconPath));
  assert.ok(fs.statSync(iconPath).size > 10_000);
  assert.ok(fs.existsSync(androidIconPath));
  assert.ok(fs.statSync(androidIconPath).size > 10_000);
  assert.ok(!fs.existsSync(path.join(nativeRoot, 'ios/Config/Native.xcconfig')));
});

test('production shell does not use Capacitor remote server.url and pins native SDK opt-in outside npm runtime', () => {
  const packageJson = JSON.parse(read('package.json'));
  const java = read('android/app/src/main/java/network/privateness/nesssuite/MainActivity.java');
  const swift = read('ios/NESS_SUITE/NESSMainViewController.swift');
  assert.deepEqual(packageJson.dependencies || {}, {});
  assert.doesNotMatch(java, /capacitor|server\.url/i);
  assert.doesNotMatch(swift, /capacitor|server\.url/i);
  assert.match(read('android/app/build.gradle'), /nessNativeWebRtcSdk/);
  assert.match(read('android/gradle.properties'), /nessNativeWebRtcSdk=false/);
});

test('Voice loads native adapter before the platform bridge and identity initialization remains protected', () => {
  const html = fs.readFileSync(path.join(repoRoot, 'templates/voip.html'), 'utf8');
  const js = fs.readFileSync(path.join(repoRoot, 'static/js/voip.js'), 'utf8');
  assert.ok(html.indexOf('ness-native-host-adapter.js?v=8') < html.indexOf('ness-platform-bridge.js?v=8'));
  assert.ok(html.indexOf('ness-platform-bridge.js?v=8') < html.indexOf('ness-media-engine-authority.js?v=1'));
  assert.ok(html.indexOf('ness-media-engine-authority.js?v=1') < html.indexOf('/static/js/voip.js?v='));
  assert.match(js, /window\.NessNativeShellContext === true/);
  assert.match(js, /window\.NessSuiteNativeHost/);
  assert.match(js, /messageHandlers\.nessSuiteNativeHost/);
  assert.match(js, /Native WebViews use storage isolated from Chrome\/Safari/);
  const bootstrap = js.slice(js.indexOf('async function bootstrap'));
  assert.match(bootstrap, /await platformBridge\.initialize\(\)/);
  assert.ok(bootstrap.indexOf('await platformBridge.initialize()') < bootstrap.indexOf('await initializeIdentity()'));
});

test('Android M3 Keystore operations fail closed for checked provider exceptions', () => {
  const java = read('android/app/src/main/java/network/privateness/nesssuite/MainActivity.java');
  const identity = read('android/app/src/main/java/network/privateness/nesssuite/NativeDeviceIdentity.java');
  assert.match(java, /catch \(Exception error\)[\s\S]*native_operation_failed/);
  assert.match(identity, /KeyStore\.getInstance\("AndroidKeyStore"\)/);
  assert.match(identity, /KeyProperties\.PURPOSE_SIGN/);
  assert.match(identity, /derToP1363/);
  assert.doesNotMatch(identity, /getEncoded\(\)/);
});


test('native signing never creates a device key implicitly and background proof signing is not exposed to JavaScript', () => {
  const androidIdentity = read('android/app/src/main/java/network/privateness/nesssuite/NativeDeviceIdentity.java');
  const iosIdentity = read('ios/NESS_SUITE/NativeDeviceIdentity.swift');
  const androidBridge = read('android/app/src/main/java/network/privateness/nesssuite/MainActivity.java');
  const iosBridge = read('ios/NESS_SUITE/NESSMainViewController.swift');
  const adapter = fs.readFileSync(path.join(repoRoot, 'static/js/ness-native-host-adapter.js'), 'utf8');
  const androidPairing = androidIdentity.slice(androidIdentity.indexOf('static JSONObject signPairingChallenge'), androidIdentity.indexOf('static JSONObject signProofChallengeRequest'));
  const iosPairing = iosIdentity.slice(iosIdentity.indexOf('static func signPairingChallenge'), iosIdentity.indexOf('static func signProofChallengeRequest'));
  assert.match(androidPairing, /getExistingIdentity\(activity\)/);
  assert.match(androidPairing, /signMessageWithExistingKey/);
  assert.doesNotMatch(androidPairing, /getIdentity\(activity\)|loadOrCreateKeyPair/);
  assert.match(iosPairing, /existingIdentity\(\)/);
  assert.match(iosPairing, /loadExistingKey\(\)/);
  assert.doesNotMatch(iosPairing, /identity\(\)|loadOrCreateKey/);
  assert.match(androidIdentity, /signProofChallengeRequest/);
  assert.match(iosIdentity, /signProofChallengeRequest/);
  assert.doesNotMatch(androidBridge, /signProofChallengeRequest/);
  assert.doesNotMatch(iosBridge, /signProofChallengeRequest/);
  assert.doesNotMatch(adapter, /signProofChallengeRequest/);
});

test('M5.1 Android media supervisor is lease-bound, microphone-gated and cannot terminate another active call', () => {
  const service = read('android/app/src/main/java/network/privateness/nesssuite/NativeCallMediaSessionService.java');
  const activity = read('android/app/src/main/java/network/privateness/nesssuite/MainActivity.java');
  const manifest = read('android/app/src/main/AndroidManifest.xml');
  assert.match(manifest, /FOREGROUND_SERVICE_MICROPHONE/);
  assert.match(manifest, /foregroundServiceType="microphone\|mediaPlayback"/);
  assert.match(service, /LEASE_MS = 60_000L/);
  assert.match(service, /checkSelfPermission\(android\.Manifest\.permission\.RECORD_AUDIO\)/);
  assert.match(service, /startForeground\(NOTIFICATION_ID, notification, types\)/);
  assert.match(service, /START_NOT_STICKY/);
  assert.match(service, /if \(activeCallId != null && !activeCallId\.equals\(callId\)\)[\s\S]{0,300}return START_NOT_STICKY/);
  assert.doesNotMatch(service, /conflicting_session";\s*stopSelfResult/);
  assert.match(activity, /if \(!activityResumed\) return operationFailure\("activity_not_foreground"\)/);
  assert.match(activity, /!NativeCallMediaSessionService\.hasActiveSession\(\)\s*&&\s*!NativeConferenceMediaSessionService\.hasActiveSession\(\)\s*&&\s*!mediaPermissionPromptInFlight\)\s*\{\s*webView\.onPause\(\)/);
});

test('M5.1 iOS AVAudioSession lifecycle is CallKit-owned where required and expires stale JS leases', () => {
  const media = read('ios/NESS_SUITE/NESSNativeMediaSession.swift');
  const coordinator = read('ios/NESS_SUITE/NESSCallCoordinator.swift');
  const plist = read('ios/NESS_SUITE/Info.plist');
  const project = read('ios/NESS_SUITE.xcodeproj/project.pbxproj');
  assert.match(media, /setCategory\(\.playAndRecord, mode: \.voiceChat/);
  assert.match(media, /if !managedByCallKit \{[\s\S]{0,160}setActive\(true\)/);
  assert.match(media, /leaseDuration: TimeInterval = 60/);
  assert.match(media, /armLeaseLocked\(\)/);
  assert.match(media, /if prepared \{ return \[\"success\": true/);
  assert.match(media, /expireLease\(\)/);
  assert.match(media, /options\.contains\(\.shouldResume\)/);
  assert.match(coordinator, /NESSNativeMediaSession\.shared\.prepare\(callID: callID, managedByCallKit: true\)/);
  assert.match(coordinator, /NESSNativeMediaSession\.shared\.callKitDidActivate\(\)/);
  assert.match(coordinator, /NESSNativeMediaSession\.shared\.callKitDidDeactivate\(\)/);
  assert.match(plist, /<string>audio<\/string>/);
  assert.match(project, /NESSNativeMediaSession\.swift/);
});

test('M5.1 Voice only renews confirmed native lifecycle and verifies asynchronous Android FGS start', () => {
  const js = fs.readFileSync(path.join(repoRoot, 'static/js/voip.js'), 'utf8');
  const bridge = fs.readFileSync(path.join(repoRoot, 'static/js/ness-platform-bridge.js'), 'utf8');
  assert.match(js, /nativeMediaSessionActive/);
  assert.match(js, /for \(const delay of \[150, 250, 400, 600\]\)/);
  assert.match(js, /diagnostics\.diagnostics\.state === "active"/);
  assert.match(js, /renewNativeMediaLease\(\)/);
  assert.match(js, /Date\.now\(\) - nativeMediaLastRenewalAt < 15000/);
  assert.match(bridge, /"activation_failed"/);
  assert.match(bridge, /nativeCallMediaLifecycle: false/);
});

test('iOS-only release preflight is independent of optional Android Firebase configuration', () => {
  const nativeRoot = path.resolve(import.meta.dirname, '..');
  const configPath = path.join(nativeRoot, 'android/app/google-services.json');
  const hadConfig = fs.existsSync(configPath);
  const prior = hadConfig ? fs.readFileSync(configPath) : null;
  fs.writeFileSync(configPath, '{ invalid Android-only config');
  try {
    const result = spawnSync(process.execPath, [path.join(nativeRoot, 'scripts/preflight.mjs'), '--ios-release'], {
      cwd: path.resolve(nativeRoot, '..'),
      env: {
        ...process.env,
        NESS_SERVER_ORIGIN: 'https://ness.example.test',
        NESS_APP_ID: 'com.privateness.nesssuite',
        NESS_BUILD_CHANNEL: 'release',
        NESS_RELEASE_ORIGIN_APPROVED: '1',
        NESS_IOS_DEVELOPMENT_TEAM: 'ABCDE12345',
        NESS_IOS_PROVISIONING_PROFILE_SPECIFIER: 'NESS App Store Profile'
      },
      encoding: 'utf8'
    });
    assert.equal(result.status, 0, result.stdout + result.stderr);
    assert.match(result.stdout, /not applicable to iOS-only release/);
  } finally {
    if (hadConfig) fs.writeFileSync(configPath, prior);
    else fs.rmSync(configPath, { force: true });
  }
});
