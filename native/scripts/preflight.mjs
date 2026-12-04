import fs from 'node:fs';
import path from 'node:path';
import process from 'node:process';
import { fileURLToPath } from 'node:url';

const NATIVE_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');

const fail = (message) => {
  console.error(`[NESS Native preflight] BLOCKED: ${message}`);
  process.exit(1);
};

const args = new Set(process.argv.slice(2));
for (const arg of args) {
  if (!['--android-release', '--ios-release', '--require-android-push'].includes(arg)) fail(`Unknown preflight argument: ${arg}`);
}
const releaseTarget = args.has('--android-release') ? 'android' : args.has('--ios-release') ? 'ios' : null;
const requireAndroidPush = args.has('--require-android-push') || process.env.NESS_NATIVE_REQUIRE_FCM === '1';
if (args.has('--android-release') && args.has('--ios-release')) {
  fail('Choose one platform release target per preflight invocation.');
}
const channel = releaseTarget ? 'release' : (process.env.NESS_BUILD_CHANNEL || 'development');
const rawOrigin = process.env.NESS_SERVER_ORIGIN;
if (!rawOrigin) {
  fail('NESS_SERVER_ORIGIN is required. Bind this native distribution to one exact HTTPS origin.');
}

let origin;
try {
  origin = new URL(rawOrigin);
} catch {
  fail('NESS_SERVER_ORIGIN must be an absolute URL.');
}

const canonicalOrigin = `${origin.protocol}//${origin.host}`;
if (
  origin.protocol !== 'https:' ||
  !origin.hostname ||
  origin.username ||
  origin.password ||
  origin.pathname !== '/' ||
  origin.search ||
  origin.hash ||
  canonicalOrigin !== rawOrigin
) {
  fail('NESS_SERVER_ORIGIN must be a canonical HTTPS origin only: https://host[:port] (no path, credentials, query or fragment).');
}

const appId = process.env.NESS_APP_ID || 'com.privateness.nesssuite.dev';
if (!/^[A-Za-z][A-Za-z0-9]*(?:\.[A-Za-z][A-Za-z0-9]*){1,8}$/.test(appId)) {
  fail('NESS_APP_ID must be a reverse-DNS application identifier.');
}

if (!['development', 'staging', 'release'].includes(channel)) {
  fail('NESS_BUILD_CHANNEL must be development, staging or release.');
}

const androidGoogleServicesPath = path.join(NATIVE_ROOT, 'android/app/google-services.json');
let androidFirebaseConfigured = false;
const inspectAndroidFirebase = releaseTarget !== 'ios' && fs.existsSync(androidGoogleServicesPath);
if (inspectAndroidFirebase) {
  let googleServices;
  try { googleServices = JSON.parse(fs.readFileSync(androidGoogleServicesPath, 'utf8')); }
  catch { fail('android/app/google-services.json exists but is not valid JSON.'); }
  const clients = Array.isArray(googleServices?.client) ? googleServices.client : [];
  const configuredPackages = clients
    .map((client) => client?.client_info?.android_client_info?.package_name)
    .filter((value) => typeof value === 'string');
  const expectedPackage = channel === 'release' ? appId : `${appId}.debug`;
  if (!configuredPackages.includes(expectedPackage)) {
    fail(`Firebase config has no exact Android client for ${expectedPackage}. Include the build variant's package in google-services.json.`);
  }
  androidFirebaseConfigured = true;
}
if (releaseTarget !== 'ios' && requireAndroidPush && !androidFirebaseConfigured) {
  fail('Native background-call wake-up requires native/android/app/google-services.json for the exact selected Android package. A PWA or shell without Firebase cannot receive FCM wake messages.');
}

const iosInfoPath = path.join(NATIVE_ROOT, 'ios/NESS_SUITE/Info.plist');
const iosEntitlementsPath = path.join(NATIVE_ROOT, 'ios/NESS_SUITE/NESS_SUITE.entitlements');
const iosInfoText = fs.existsSync(iosInfoPath) ? fs.readFileSync(iosInfoPath, 'utf8') : '';
const iosEntitlementsText = fs.existsSync(iosEntitlementsPath) ? fs.readFileSync(iosEntitlementsPath, 'utf8') : '';
if (!iosInfoText.includes('<string>voip</string>') ||
    !iosEntitlementsText.includes('<key>aps-environment</key>')) {
  fail('iOS Voice PushKit requires UIBackgroundModes=voip, and ordinary APNs alerts require the aps-environment entitlement in the native target.');
}

if (channel === 'release') {
  if (!releaseTarget) fail('Release builds must use the platform-specific --android-release or --ios-release preflight.');
  if (!process.env.NESS_APP_ID || appId.endsWith('.dev')) {
    fail('Release requires an explicitly assigned production NESS_APP_ID.');
  }
  if (process.env.NESS_RELEASE_ORIGIN_APPROVED !== '1') {
    fail('Release requires NESS_RELEASE_ORIGIN_APPROVED=1 after server ownership, deployment and TLS have been reviewed.');
  }

  if (releaseTarget === 'android') {
    if (!androidFirebaseConfigured) {
      fail('Android release requires android/app/google-services.json with the exact production applicationId client.');
    }
    const keystorePath = process.env.NESS_ANDROID_KEYSTORE_PATH;
    const absoluteKeystorePath = keystorePath && path.resolve(keystorePath);
    if (!absoluteKeystorePath || !path.isAbsolute(keystorePath) || !fs.existsSync(absoluteKeystorePath) || !fs.statSync(absoluteKeystorePath).isFile()) {
      fail('Android release requires NESS_ANDROID_KEYSTORE_PATH pointing to an existing keystore file.');
    }
    for (const name of ['NESS_ANDROID_KEYSTORE_PASSWORD', 'NESS_ANDROID_KEY_ALIAS', 'NESS_ANDROID_KEY_PASSWORD']) {
      if (!process.env[name]) fail(`Android release requires ${name} in the protected build environment.`);
    }
    const signingFingerprint = (process.env.NESS_ANDROID_SIGNING_CERT_SHA256 || '').replace(/[:\s]/g, '').toLowerCase();
    if (!/^[a-f0-9]{64}$/.test(signingFingerprint)) {
      fail('Android release requires NESS_ANDROID_SIGNING_CERT_SHA256 with the pinned release certificate SHA-256 fingerprint.');
    }
  }

  if (releaseTarget === 'ios') {
    if (!/^[A-Z0-9]{10}$/.test(process.env.NESS_IOS_DEVELOPMENT_TEAM || '')) {
      fail('iOS release requires a valid NESS_IOS_DEVELOPMENT_TEAM (10-character Apple Team ID).');
    }
    const profile = process.env.NESS_IOS_PROVISIONING_PROFILE_SPECIFIER || '';
    if (!/^[A-Za-z0-9 ._()\-]{3,128}$/.test(profile)) {
      fail('iOS release requires NESS_IOS_PROVISIONING_PROFILE_SPECIFIER for the approved App Store distribution profile.');
    }
  }
}

console.log('[NESS Native preflight] PASS');
console.log(`  channel: ${channel}`);
if (releaseTarget) console.log(`  release target: ${releaseTarget}`);
console.log(`  app id: ${appId}`);
console.log(`  trusted origin: ${canonicalOrigin}`);
console.log('  initial route: /suite');
console.log('  privileged native bridge: exact-origin + main-frame + trusted product/Voice path allowlists (method-scoped)');
console.log(`  Android FCM client config: ${releaseTarget === 'ios' ? 'not applicable to iOS-only release' : androidFirebaseConfigured ? 'present for exact variant' : 'absent (Android native push disabled)'}`);
console.log('  Android call alert engine: source integrated; runtime gated by FCM, notification permission and system policy');
console.log('  iOS ordinary APNs Suite alerts: source integrated; runtime gated by server APNs credentials, aps entitlement, consent and pairing');
console.log('  Apple PushKit/CallKit: source integrated; reserved for genuine NESS Voice calls');
console.log('  iOS cancellation: authenticated call-state reconciliation; no subsequent PushKit cancellation pushes');
if (channel === 'release') console.log('  signing material: present in protected build environment (secrets are not printed)');
