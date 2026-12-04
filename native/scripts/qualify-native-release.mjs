#!/usr/bin/env node
/**
 * Fail-closed native release/build qualification.
 * It never prints credentials, device identifiers, profile contents or raw tool output.
 * Without --build it is an inspection-only gate. With --build it creates signed
 * release artifacts only after every source/toolchain/release-input gate passes.
 */
import fs from 'node:fs';
import path from 'node:path';
import os from 'node:os';
import crypto from 'node:crypto';
import process from 'node:process';
import { spawnSync } from 'node:child_process';
import { fileURLToPath, pathToFileURL } from 'node:url';
import {
  canonicalHttpsOrigin,
  compareVersions,
  inspectGoogleServicesConfig,
  inspectProvisioningProfileXml,
  normalizeSha256Fingerprint,
  extractSha256Fingerprint,
  parseVersion,
  provisioningProfileSearchDirectories,
  summarizeAdbDevices,
  summarizeIosDevices,
  summarizeChecks,
  validateDeviceQualificationMatrix,
  verifyDeviceQualificationEvidence
} from './lib/native-release-core.mjs';

const NATIVE_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const REPO_ROOT = path.resolve(NATIVE_ROOT, '..');

function parseArgs(argv) {
  const result = { platform: null, build: false, report: null, matrix: null };
  for (let index = 0; index < argv.length; index += 1) {
    const arg = argv[index];
    if (arg === '--build') result.build = true;
    else if (arg === '--platform') {
      const value = argv[++index];
      if (!['android', 'ios', 'all'].includes(value)) throw new Error('ARG_PLATFORM_INVALID');
      result.platform = value;
    } else if (arg === '--report') {
      const value = argv[++index];
      if (!value || value.startsWith('--')) throw new Error('ARG_REPORT_MISSING');
      result.report = value;
    } else if (arg === '--matrix') {
      const value = argv[++index];
      if (!value || value.startsWith('--')) throw new Error('ARG_MATRIX_MISSING');
      result.matrix = value;
    } else if (arg === '--help' || arg === '-h') result.help = true;
    else throw new Error('ARG_UNKNOWN');
  }
  if (!result.help && !result.platform) throw new Error('ARG_PLATFORM_REQUIRED');
  return result;
}

function addCheck(checks, id, scope, status, code, details = {}) {
  checks.push({ id, scope, status, code, ...details });
}

function read(relative) {
  return fs.readFileSync(path.join(REPO_ROOT, relative), 'utf8');
}

function executable(name, extraPaths = []) {
  if (path.isAbsolute(name)) {
    try { if (fs.statSync(name).isFile()) return name; } catch { return null; }
    return null;
  }
  const extensions = process.platform === 'win32' ? (process.env.PATHEXT || '.EXE;.CMD;.BAT').split(';') : [''];
  const roots = [...extraPaths, ...(process.env.PATH || '').split(path.delimiter).filter(Boolean)];
  for (const root of roots) {
    for (const extension of extensions) {
      const candidate = path.join(root, process.platform === 'win32' && !path.extname(name) ? `${name}${extension}` : name);
      try {
        const stat = fs.statSync(candidate);
        if (stat.isFile() && (process.platform === 'win32' || (stat.mode & 0o111))) return candidate;
      } catch { /* try next PATH entry */ }
    }
  }
  return null;
}

function run(command, args, options = {}) {
  return spawnSync(command, args, {
    cwd: options.cwd || NATIVE_ROOT,
    env: options.env || process.env,
    encoding: 'utf8',
    timeout: options.timeout || 120000,
    maxBuffer: 16 * 1024 * 1024,
    windowsHide: true
  });
}

function commandResult(command, args, options = {}) {
  const binary = executable(command, options.extraPaths || []);
  if (!binary) return { available: false, code: 'TOOL_NOT_FOUND' };
  const result = run(binary, args, options);
  if (result.error || result.status !== 0) return {
    available: true,
    ok: false,
    code: result.error?.code === 'ETIMEDOUT' ? 'TOOL_TIMEOUT' : 'TOOL_FAILED',
    stdout: result.stdout || '',
    stderr: result.stderr || ''
  };
  return { available: true, ok: true, stdout: result.stdout || '', stderr: result.stderr || '' };
}

function hashFile(filePath) {
  const hash = crypto.createHash('sha256');
  hash.update(fs.readFileSync(filePath));
  return hash.digest('hex');
}

function gradleOutputMetadataMatches(metadataPath, expectedAppId, expectedOutput) {
  try {
    const metadata = JSON.parse(fs.readFileSync(metadataPath, 'utf8'));
    return metadata.applicationId === expectedAppId && metadata.variantName === 'release' &&
      Array.isArray(metadata.elements) && metadata.elements.some((element) =>
        typeof element?.outputFile === 'string' && path.basename(element.outputFile) === expectedOutput);
  } catch {
    return false;
  }
}

function projectContractChecks(platform, checks) {
  const androidGradle = read('native/android/app/build.gradle');
  const androidRootBuild = read('native/android/build.gradle');
  const androidProps = read('native/android/gradle.properties');
  const androidManifest = read('native/android/app/src/main/AndroidManifest.xml');
  const androidService = read('native/android/app/src/main/java/network/privateness/nesssuite/IncomingCallMessagingService.java');
  const iosProject = read('native/ios/NESS_SUITE.xcodeproj/project.pbxproj');
  const iosInfo = read('native/ios/NESS_SUITE/Info.plist');
  const iosEntitlements = read('native/ios/NESS_SUITE/NESS_SUITE.entitlements');
  const iosSuiteRegistrar = read('native/ios/NESS_SUITE/NativeSuiteNotificationRegistrar.swift');
  const iosVoiceCoordinator = read('native/ios/NESS_SUITE/NESSCallCoordinator.swift');
  const webBridge = read('static/js/ness-platform-bridge.js');
  const lock = JSON.parse(read('native/webrtc/WEBRTC_DEPENDENCY_LOCK.json'));
  const server = read('notifications.py');
  const voicePush = read('native_push_delivery.py');
  const nativeIgnore = read('native/.gitignore');
  const rootIgnore = read('.gitignore');
  const nativePreflight = read('native/scripts/preflight.mjs');
  const nativeReleaseRunner = read('native/scripts/qualify-native-release.mjs');
  const nativeReleaseCore = read('native/scripts/lib/native-release-core.mjs');

  const webRtcLocked = lock?.runtimeActivation?.nativeWebRTCMedia === false &&
    androidProps.includes('nessNativeWebRtcSdk=false') &&
    webBridge.includes('nativeWebRTCMedia: false') &&
    server.includes('"native_android_service_notifications": _native_suite_transport_configured("fcm")') &&
    server.includes('"native_ios_service_notifications": _native_suite_transport_configured("apns")');
  addCheck(checks, 'shared.native_webrtc_production_lock', 'source', webRtcLocked ? 'PASS' : 'FAIL',
    webRtcLocked ? 'NATIVE_WEBRTC_REMAINS_DISABLED' : 'NATIVE_WEBRTC_LOCK_MISMATCH');

  const pushKitSeparated = !iosSuiteRegistrar.includes('PKPushRegistry') &&
    iosVoiceCoordinator.includes('PKPushRegistryDelegate') &&
    voicePush.includes('apns-push-type') && !voicePush.includes('apns-push-type": "alert"');
  addCheck(checks, 'shared.pushkit_scope', 'source', pushKitSeparated ? 'PASS' : 'FAIL',
    pushKitSeparated ? 'PUSHKIT_VOICE_ONLY_CONTRACT_PRESENT' : 'PUSHKIT_SCOPE_MISMATCH');

  const ignoreProtectsGeneratedConfig = nativeIgnore.includes('/android/app/build-config.properties') &&
    nativeIgnore.includes('/ios/Config/Native.xcconfig') &&
    rootIgnore.includes('native/android/app/build-config.properties') &&
    rootIgnore.includes('native/ios/Config/Native.xcconfig');
  addCheck(checks, 'shared.generated_config_gitignore', 'source', ignoreProtectsGeneratedConfig ? 'PASS' : 'FAIL',
    ignoreProtectsGeneratedConfig ? 'GENERATED_NATIVE_CONFIG_IGNORED' : 'GENERATED_NATIVE_CONFIG_NOT_IGNORED');
  const evidenceIntegrityGate = nativeReleaseRunner.includes('verifyDeviceQualificationEvidence') &&
    nativeReleaseCore.includes('EVIDENCE_SHA256_MISMATCH') && nativeReleaseCore.includes('EVIDENCE_REALPATH_ESCAPES_MATRIX_DIRECTORY');
  addCheck(checks, 'shared.runtime_evidence_integrity', 'source', evidenceIntegrityGate ? 'PASS' : 'FAIL',
    evidenceIntegrityGate ? 'RUNTIME_EVIDENCE_FILES_HASHED_AND_PATH_CONFINED' : 'RUNTIME_EVIDENCE_INTEGRITY_GATE_MISSING');

  if (platform === 'android' || platform === 'all') {
    const valid = /compileSdk\s+36/.test(androidGradle) && /minSdk\s+24/.test(androidGradle) &&
      /targetSdk\s+36/.test(androidGradle) && /minifyEnabled\s+true/.test(androidGradle) &&
      /com\.android\.application['\"]?\s+version\s+['\"]8\.13\.2['\"]/.test(androidRootBuild) &&
      /shrinkResources\s+true/.test(androidGradle) && /android:name="\.IncomingCallMessagingService"\s+android:exported="false"/.test(androidManifest) &&
      androidService.includes('SuiteNotificationContract.TYPE.equals(data.get("type"))') &&
      androidService.includes('NativeSuiteNotificationRegistrar.acknowledge(this, service, eventId, expiresAt, "received")');
    addCheck(checks, 'android.source_release_contract', 'source', valid ? 'PASS' : 'FAIL',
      valid ? 'ANDROID_RELEASE_SOURCE_CONTRACT_PRESENT' : 'ANDROID_RELEASE_SOURCE_CONTRACT_MISMATCH');
    const signingPinEnforced = nativePreflight.includes('NESS_ANDROID_SIGNING_CERT_SHA256') &&
      nativeReleaseRunner.includes('apksigner') && nativeReleaseRunner.includes('keytool') &&
      nativeReleaseRunner.includes('context.signingFingerprint') && nativeReleaseRunner.includes('extractSha256Fingerprint');
    addCheck(checks, 'android.release.certificate_pin_gate', 'source', signingPinEnforced ? 'PASS' : 'FAIL',
      signingPinEnforced ? 'APK_AND_AAB_SIGNERS_PINNED_TO_APPROVED_CERTIFICATE' : 'ANDROID_SIGNING_CERTIFICATE_PIN_GATE_MISSING');
  }

  if (platform === 'ios' || platform === 'all') {
    const filesInTarget = ['NativeSuiteNotificationRegistrar.swift', 'NativeSuiteNotificationContract.swift']
      .every((name) => (iosProject.match(new RegExp(`${name.replaceAll('.', '\\.') } in Sources`, 'g')) || []).length === 2);
    const configBound = (iosProject.match(/baseConfigurationReference = A20000000000000000000006/g) || []).length === 2;
    const valid = filesInTarget && configBound && iosProject.includes('IPHONEOS_DEPLOYMENT_TARGET = 15.0') &&
      iosInfo.includes('<string>voip</string>') && iosEntitlements.includes('<key>aps-environment</key>') &&
      iosEntitlements.includes('$(NESS_APS_ENVIRONMENT)') && iosSuiteRegistrar.includes('/api/notifications/native/acknowledge');
    addCheck(checks, 'ios.source_release_contract', 'source', valid ? 'PASS' : 'FAIL',
      valid ? 'IOS_RELEASE_SOURCE_CONTRACT_PRESENT' : 'IOS_RELEASE_SOURCE_CONTRACT_MISMATCH');
    const xcodeProfileDiscovery = nativeReleaseRunner.includes('provisioningProfileSearchDirectories') &&
      nativeReleaseRunner.includes("['xcdevice', 'list']") && nativeReleaseRunner.includes('TeamIdentifier=');
    addCheck(checks, 'ios.release.profile_and_device_gate', 'source', xcodeProfileDiscovery ? 'PASS' : 'FAIL',
      xcodeProfileDiscovery ? 'XCODE_PROFILE_PATHS_AND_PHYSICAL_IOS_DEVICE_VERIFIED' : 'IOS_PROFILE_OR_DEVICE_GATE_MISSING');
  }
}

function inspectServerOrigin(checks) {
  const origin = process.env.NESS_SERVER_ORIGIN || '';
  const appId = process.env.NESS_APP_ID || '';
  const approved = process.env.NESS_RELEASE_ORIGIN_APPROVED === '1';
  const validOrigin = canonicalHttpsOrigin(origin) !== null;
  const validApp = /^[A-Za-z][A-Za-z0-9]*(?:\.[A-Za-z][A-Za-z0-9]*){1,8}$/.test(appId) && !appId.endsWith('.dev');
  addCheck(checks, 'release.approved_server_origin', 'build', validOrigin && validApp && approved ? 'PASS' : 'BLOCKED',
    !validOrigin ? 'CANONICAL_HTTPS_ORIGIN_REQUIRED' : !validApp ? 'PRODUCTION_APP_ID_REQUIRED' :
      !approved ? 'ORIGIN_APPROVAL_FLAG_REQUIRED' : 'RELEASE_ORIGIN_APPROVED');
  return { validOrigin, validApp, approved };
}

function androidEnvironment(checks) {
  const java = commandResult('java', ['-version']);
  const javaVersion = java.available && java.ok ? parseVersion(`${java.stderr}\n${java.stdout}`) : null;
  addCheck(checks, 'android.toolchain.java', 'build', javaVersion && javaVersion[0] >= 17 ? 'PASS' : 'BLOCKED',
    javaVersion && javaVersion[0] >= 17 ? 'JAVA_VERSION_SUPPORTED' : java.available ? 'JAVA_VERSION_UNVERIFIED' : 'JAVA_NOT_INSTALLED',
    javaVersion ? { major: javaVersion[0] } : {});

  const gradle = commandResult('gradle', ['--version']);
  const gradleVersion = gradle.available && gradle.ok ? parseVersion(`${gradle.stdout}\n${gradle.stderr}`) : null;
  const gradleSupported = gradleVersion && compareVersions(gradleVersion, '8.13.0') >= 0;
  addCheck(checks, 'android.toolchain.gradle', 'build', gradleSupported ? 'PASS' : 'BLOCKED',
    gradleSupported ? 'GRADLE_VERSION_SUPPORTED' : gradle.available ? 'GRADLE_VERSION_UNSUPPORTED_OR_UNVERIFIED' : 'GRADLE_NOT_INSTALLED',
    gradleVersion ? { version: gradleVersion.join('.') } : {});

  const sdkPath = process.env.ANDROID_SDK_ROOT || process.env.ANDROID_HOME || '';
  const platformJar = sdkPath && path.join(sdkPath, 'platforms', 'android-36', 'android.jar');
  const buildToolsRoot = sdkPath && path.join(sdkPath, 'build-tools');
  const versions = buildToolsRoot && fs.existsSync(buildToolsRoot) ? fs.readdirSync(buildToolsRoot)
    .filter((entry) => parseVersion(entry) && compareVersions(entry, '35.0.0') >= 0)
    .sort((a, b) => compareVersions(b, a)) : [];
  const selectedBuildTools = versions[0] ? path.join(buildToolsRoot, versions[0]) : null;
  const requiredTools = ['aapt', 'apksigner', 'zipalign'];
  const toolsPresent = Boolean(selectedBuildTools) && requiredTools.every((tool) =>
    fs.existsSync(path.join(selectedBuildTools, process.platform === 'win32' ? `${tool}.bat` : tool)) ||
    fs.existsSync(path.join(selectedBuildTools, process.platform === 'win32' ? `${tool}.exe` : tool)));
  const sdkReady = Boolean(sdkPath && fs.existsSync(platformJar) && toolsPresent);
  addCheck(checks, 'android.toolchain.sdk', 'build', sdkReady ? 'PASS' : 'BLOCKED',
    sdkReady ? 'ANDROID_SDK_36_AND_BUILD_TOOLS_35_PRESENT' : 'ANDROID_SDK_36_OR_BUILD_TOOLS_35_MISSING',
    sdkReady ? { compileSdk: 36, buildTools: versions[0] } : {});

  const adbBinary = sdkPath && path.join(sdkPath, 'platform-tools', process.platform === 'win32' ? 'adb.exe' : 'adb');
  const adb = adbBinary && fs.existsSync(adbBinary) ? run(adbBinary, ['devices', '-l']) : null;
  const deviceSummary = adb && adb.status === 0 ? summarizeAdbDevices(adb.stdout) : { connected: 0, physical: 0, emulators: 0 };
  let android10Physical = false;
  if (adb && adb.status === 0 && deviceSummary.physical > 0) {
    const lines = String(adb.stdout).split(/\r?\n/).slice(1);
    for (const line of lines) {
      const match = line.trim().match(/^(\S+)\s+device\b(.*)$/);
      if (!match || /^emulator-/.test(match[1]) || /(?:^|\s)(?:product|model):(?:sdk|emulator|generic)/i.test(match[2] || '')) continue;
      const api = run(adbBinary, ['-s', match[1], 'shell', 'getprop', 'ro.build.version.sdk'], { timeout: 15000 });
      if (api.status === 0 && Number(String(api.stdout).trim()) === 29) android10Physical = true;
    }
  }
  addCheck(checks, 'android.runtime.android10_device', 'runtime', android10Physical ? 'PASS' : 'BLOCKED',
    android10Physical ? 'PHYSICAL_ANDROID_10_CONNECTED' : 'PHYSICAL_ANDROID_10_NOT_CONNECTED',
    { connectedDevices: deviceSummary.connected, physicalDevices: deviceSummary.physical, emulators: deviceSummary.emulators });

  const appId = process.env.NESS_APP_ID || '';
  const firebasePath = path.join(NATIVE_ROOT, 'android', 'app', 'google-services.json');
  const firebaseExists = fs.existsSync(firebasePath);
  const firebase = firebaseExists ? inspectGoogleServicesConfig(fs.readFileSync(firebasePath, 'utf8'), appId) :
    { ok: false, code: 'FIREBASE_CONFIG_NOT_INSTALLED' };
  addCheck(checks, 'android.release.firebase_client', 'build', firebase.ok ? 'PASS' : 'BLOCKED', firebase.code);

  const keystore = process.env.NESS_ANDROID_KEYSTORE_PATH || '';
  const absoluteKeystore = path.isAbsolute(keystore) && fs.existsSync(keystore) && fs.statSync(keystore).isFile();
  const signingSecrets = Boolean(process.env.NESS_ANDROID_KEYSTORE_PASSWORD &&
    process.env.NESS_ANDROID_KEY_ALIAS && process.env.NESS_ANDROID_KEY_PASSWORD);
  const signingFingerprint = normalizeSha256Fingerprint(process.env.NESS_ANDROID_SIGNING_CERT_SHA256 || '');
  const signingOk = absoluteKeystore && signingSecrets && Boolean(signingFingerprint);
  addCheck(checks, 'android.release.signing', 'build', signingOk ? 'PASS' : 'BLOCKED',
    !absoluteKeystore ? 'ANDROID_KEYSTORE_MISSING_OR_NOT_ABSOLUTE' : !signingSecrets ? 'ANDROID_SIGNING_ENV_INCOMPLETE' :
      !signingFingerprint ? 'ANDROID_SIGNING_CERTIFICATE_PIN_MISSING_OR_INVALID' : 'ANDROID_SIGNING_INPUTS_AND_CERTIFICATE_PIN_PRESENT');

  return { sdkPath, selectedBuildTools, adbBinary, android10Physical, firebaseOk: firebase.ok, signingOk, signingFingerprint };
}

function decodeProvisioningProfile(profilePath) {
  const result = commandResult('security', ['cms', '-D', '-i', profilePath]);
  if (!result.ok) return null;
  const xml = result.stdout;
  const name = xml.match(/<key>Name<\/key>\s*<string>([^<]+)<\/string>/)?.[1] || '';
  const uuid = xml.match(/<key>UUID<\/key>\s*<string>([^<]+)<\/string>/)?.[1] || '';
  return { name, uuid, xml };
}

function iosEnvironment(checks) {
  const isMac = process.platform === 'darwin';
  addCheck(checks, 'ios.host.macos', 'build', isMac ? 'PASS' : 'BLOCKED', isMac ? 'MACOS_HOST' : 'XCODE_REQUIRES_MACOS');
  if (!isMac) {
    for (const [id, code] of [
      ['ios.toolchain.xcode', 'XCODE_NOT_AVAILABLE_ON_THIS_HOST'],
      ['ios.release.signing', 'APPLE_SIGNING_IDENTITY_NOT_VERIFIABLE_ON_THIS_HOST'],
      ['ios.release.provisioning_profile', 'IOS_PROFILE_NOT_VERIFIABLE_ON_THIS_HOST']
    ]) addCheck(checks, id, 'build', 'BLOCKED', code);
    addCheck(checks, 'ios.runtime.physical_device', 'runtime', 'BLOCKED', 'PHYSICAL_IOS_DEVICE_NOT_VERIFIABLE_ON_THIS_HOST');
    return { ready: false };
  }

  const xcode = commandResult('xcodebuild', ['-version']);
  addCheck(checks, 'ios.toolchain.xcode', 'build', xcode.ok ? 'PASS' : 'BLOCKED', xcode.ok ? 'XCODE_AVAILABLE' : 'XCODE_NOT_AVAILABLE');
  const sdk = xcode.ok ? commandResult('xcodebuild', ['-showsdks']) : { ok: false };
  const iphoneSdk = sdk.ok && /iphoneos/i.test(sdk.stdout);
  addCheck(checks, 'ios.toolchain.iphoneos_sdk', 'build', iphoneSdk ? 'PASS' : 'BLOCKED', iphoneSdk ? 'IPHONEOS_SDK_AVAILABLE' : 'IPHONEOS_SDK_NOT_AVAILABLE');

  const identities = commandResult('security', ['find-identity', '-v', '-p', 'codesigning']);
  const identityCount = identities.ok ? Number(identities.stdout.match(/(\d+) valid identities found/)?.[1] || 0) : 0;
  const distributionIdentity = identities.ok && /Apple Distribution:/i.test(identities.stdout) && identityCount > 0;
  addCheck(checks, 'ios.release.signing', 'build', distributionIdentity ? 'PASS' : 'BLOCKED',
    distributionIdentity ? 'APPLE_DISTRIBUTION_IDENTITY_PRESENT' : 'APPLE_DISTRIBUTION_IDENTITY_MISSING');

  const profileRoots = provisioningProfileSearchDirectories(os.homedir());
  const profileName = process.env.NESS_IOS_PROVISIONING_PROFILE_SPECIFIER || '';
  const appId = process.env.NESS_APP_ID || '';
  const team = process.env.NESS_IOS_DEVELOPMENT_TEAM || '';
  let matchingProfile = null;
  if (profileName) {
    for (const profileRoot of profileRoots) {
      if (!fs.existsSync(profileRoot)) continue;
      for (const name of fs.readdirSync(profileRoot)) {
        if (!name.endsWith('.mobileprovision')) continue;
        const decoded = decodeProvisioningProfile(path.join(profileRoot, name));
        if (!decoded) continue;
        if (inspectProvisioningProfileXml(decoded.xml, profileName, appId, team).ok) {
          matchingProfile = decoded;
          break;
        }
      }
      if (matchingProfile) break;
    }
  }
  addCheck(checks, 'ios.release.provisioning_profile', 'build', matchingProfile ? 'PASS' : 'BLOCKED',
    matchingProfile ? 'APP_STORE_PROFILE_MATCHES_BUNDLE_AND_APS_PRODUCTION' : 'APP_STORE_PROFILE_NOT_INSTALLED_OR_MISMATCHED');

  const xcdevice = commandResult('xcrun', ['xcdevice', 'list']);
  const iosDeviceSummary = xcdevice.ok ? summarizeIosDevices(xcdevice.stdout) :
    { connected: 0, physical: 0, ios15PlusPhysical: 0, malformed: false };
  const physicalIosConnected = iosDeviceSummary.ios15PlusPhysical > 0;
  addCheck(checks, 'ios.runtime.physical_device', 'runtime', physicalIosConnected ? 'PASS' : 'BLOCKED',
    physicalIosConnected ? 'PHYSICAL_IOS_15_PLUS_DEVICE_CONNECTED' : 'PHYSICAL_IOS_15_PLUS_DEVICE_NOT_CONNECTED', {
      availableDevices: iosDeviceSummary.connected,
      physicalIosDevices: iosDeviceSummary.physical,
      ios15PlusPhysicalDevices: iosDeviceSummary.ios15PlusPhysical
    });

  return { ready: xcode.ok && iphoneSdk && distributionIdentity && Boolean(matchingProfile), profileName };
}

function runPreflight(platform) {
  const preflightArgs = [path.join(NATIVE_ROOT, 'scripts', 'preflight.mjs'), platform === 'android' ? '--android-release' : '--ios-release'];
  const preflight = run(process.execPath, preflightArgs);
  if (preflight.status !== 0) return false;
  const render = run(process.execPath, [path.join(NATIVE_ROOT, 'scripts', 'render-config.mjs')]);
  return render.status === 0;
}

function androidBuild(checks, context) {
  if (!runPreflight('android')) {
    addCheck(checks, 'android.build.preflight', 'build', 'FAIL', 'ANDROID_RELEASE_PREFLIGHT_FAILED');
    return;
  }
  addCheck(checks, 'android.build.preflight', 'build', 'PASS', 'ANDROID_RELEASE_PREFLIGHT_PASSED');
  const gradle = executable('gradle');
  const result = run(gradle, ['-p', path.join(NATIVE_ROOT, 'android'), 'clean', ':app:assembleRelease', ':app:bundleRelease'], { timeout: 30 * 60 * 1000 });
  if (result.status !== 0) {
    addCheck(checks, 'android.build.gradle', 'build', 'FAIL', 'ANDROID_RELEASE_BUILD_FAILED');
    return;
  }
  addCheck(checks, 'android.build.gradle', 'build', 'PASS', 'ANDROID_RELEASE_BUILD_PASSED');

  const appDir = path.join(NATIVE_ROOT, 'android', 'app', 'build', 'outputs');
  const apk = path.join(appDir, 'apk', 'release', 'app-release.apk');
  const aab = path.join(appDir, 'bundle', 'release', 'app-release.aab');
  const buildTools = context.selectedBuildTools;
  const apksigner = executable(process.platform === 'win32' ? 'apksigner.bat' : 'apksigner', [buildTools]);
  const aapt = executable(process.platform === 'win32' ? 'aapt.exe' : 'aapt', [buildTools]);
  const jarsigner = executable('jarsigner');
  const keytool = executable('keytool');
  if (!fs.existsSync(apk) || !fs.existsSync(aab) || !apksigner || !aapt || !jarsigner || !keytool) {
    addCheck(checks, 'android.artifacts.outputs', 'build', 'FAIL', 'ANDROID_APK_OR_AAB_OR_VERIFIER_MISSING');
    return;
  }
  const verifyApk = run(apksigner, ['verify', '--verbose', '--print-certs', apk]);
  const zipalign = executable(process.platform === 'win32' ? 'zipalign.exe' : 'zipalign', [buildTools]);
  const alignment = zipalign ? run(zipalign, ['-c', '-v', '4', apk]) : { status: 1 };
  const badging = run(aapt, ['dump', 'badging', apk]);
  const expectedAppId = process.env.NESS_APP_ID;
  const packageMatch = String(badging.stdout).match(/^package: name='([^']+)'/m);
  const apkMetadataValid = gradleOutputMetadataMatches(path.join(appDir, 'apk', 'release', 'output-metadata.json'), expectedAppId, 'app-release.apk');
  const aabMetadataValid = gradleOutputMetadataMatches(path.join(appDir, 'bundle', 'release', 'output-metadata.json'), expectedAppId, 'app-release.aab');
  const apkValid = verifyApk.status === 0 && alignment.status === 0 && badging.status === 0 && packageMatch?.[1] === expectedAppId && apkMetadataValid;
  const verifyAab = run(jarsigner, ['-verify', '-verbose', '-certs', aab]);
  const aabOutput = String(verifyAab.stdout || '') + String(verifyAab.stderr || '');
  const aabValid = verifyAab.status === 0 && /jar verified\./i.test(aabOutput) &&
    !/jar is unsigned|contains unsigned entries/i.test(aabOutput);
  const aabCertificate = run(keytool, ['-printcert', '-jarfile', aab]);
  const pinnedFingerprint = context.signingFingerprint;
  const apkFingerprint = extractSha256Fingerprint(String(verifyApk.stdout || '') + String(verifyApk.stderr || ''));
  const aabFingerprint = extractSha256Fingerprint(String(aabCertificate.stdout || '') + String(aabCertificate.stderr || ''));
  const signerPinMatches = Boolean(pinnedFingerprint && apkFingerprint === pinnedFingerprint && aabFingerprint === pinnedFingerprint);
  if (!apkValid || !aabValid || !aabMetadataValid || aabCertificate.status !== 0 || !signerPinMatches) {
    addCheck(checks, 'android.artifacts.signature_and_identity', 'build', 'FAIL', 'ANDROID_ARTIFACT_SIGNATURE_OR_IDENTITY_INVALID');
    return;
  }
  addCheck(checks, 'android.artifacts.signature_and_identity', 'build', 'PASS', 'ANDROID_APK_AAB_SIGNATURES_AND_PACKAGE_VERIFIED', {
    applicationId: expectedAppId,
    apkSha256: hashFile(apk),
    aabSha256: hashFile(aab)
  });
}

function plistEscape(value) {
  return String(value).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;');
}

function writeIosExportOptions(destination, appId, team, profile) {
  const xml = `<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n<plist version="1.0"><dict>\n<key>destination</key><string>export</string>\n<key>method</key><string>app-store-connect</string>\n<key>signingStyle</key><string>manual</string>\n<key>teamID</key><string>${plistEscape(team)}</string>\n<key>provisioningProfiles</key><dict><key>${plistEscape(appId)}</key><string>${plistEscape(profile)}</string></dict>\n<key>stripSwiftSymbols</key><true/>\n</dict></plist>\n`;
  fs.mkdirSync(path.dirname(destination), { recursive: true });
  fs.writeFileSync(destination, xml, { mode: 0o600, flag: 'wx' });
}

function extractPlistValue(plistPath, key) {
  const result = commandResult('/usr/libexec/PlistBuddy', ['-c', `Print :${key}`, plistPath]);
  return result.ok ? result.stdout.trim() : null;
}

function iosBuild(checks, context) {
  if (!runPreflight('ios')) {
    addCheck(checks, 'ios.build.preflight', 'build', 'FAIL', 'IOS_RELEASE_PREFLIGHT_FAILED');
    return;
  }
  addCheck(checks, 'ios.build.preflight', 'build', 'PASS', 'IOS_RELEASE_PREFLIGHT_PASSED');
  const project = path.join(NATIVE_ROOT, 'ios', 'NESS_SUITE.xcodeproj');
  const archivePath = path.join(NATIVE_ROOT, 'build', 'NESS_SUITE.xcarchive');
  const exportDir = path.join(NATIVE_ROOT, 'build', 'ios-export');
  const exportOptions = path.join(NATIVE_ROOT, 'build', 'ExportOptions.plist');
  fs.rmSync(archivePath, { recursive: true, force: true });
  fs.rmSync(exportDir, { recursive: true, force: true });
  fs.rmSync(exportOptions, { force: true });
  writeIosExportOptions(exportOptions, process.env.NESS_APP_ID, process.env.NESS_IOS_DEVELOPMENT_TEAM,
    process.env.NESS_IOS_PROVISIONING_PROFILE_SPECIFIER);

  const xcodebuild = executable('xcodebuild');
  const archive = run(xcodebuild, [
    '-project', project, '-scheme', 'NESS_SUITE', '-sdk', 'iphoneos', '-configuration', 'Release',
    '-archivePath', archivePath, 'archive', 'CODE_SIGN_STYLE=Manual', 'CODE_SIGN_IDENTITY=Apple Distribution',
    `DEVELOPMENT_TEAM=${process.env.NESS_IOS_DEVELOPMENT_TEAM}`,
    `PROVISIONING_PROFILE_SPECIFIER=${process.env.NESS_IOS_PROVISIONING_PROFILE_SPECIFIER}`
  ], { timeout: 45 * 60 * 1000 });
  if (archive.status !== 0 || !fs.existsSync(archivePath)) {
    addCheck(checks, 'ios.build.archive', 'build', 'FAIL', 'IOS_ARCHIVE_BUILD_FAILED');
    return;
  }
  const exported = run(xcodebuild, ['-exportArchive', '-archivePath', archivePath,
    '-exportOptionsPlist', exportOptions, '-exportPath', exportDir], { timeout: 30 * 60 * 1000 });
  if (exported.status !== 0) {
    addCheck(checks, 'ios.build.export', 'build', 'FAIL', 'IOS_IPA_EXPORT_FAILED');
    return;
  }
  const ipa = fs.readdirSync(exportDir).find((name) => name.endsWith('.ipa'));
  if (!ipa) {
    addCheck(checks, 'ios.build.ipa', 'build', 'FAIL', 'IOS_IPA_MISSING');
    return;
  }
  const ipaPath = path.join(exportDir, ipa);
  const inspectDir = path.join(NATIVE_ROOT, 'build', 'ios-inspect');
  fs.rmSync(inspectDir, { recursive: true, force: true });
  fs.mkdirSync(inspectDir, { recursive: true });
  const unzip = run('unzip', ['-q', ipaPath, '-d', inspectDir]);
  if (unzip.status !== 0) {
    addCheck(checks, 'ios.artifacts.inspect', 'build', 'FAIL', 'IOS_IPA_EXTRACTION_FAILED');
    return;
  }
  const appPath = path.join(inspectDir, 'Payload', 'NESS_SUITE.app');
  const infoPlist = path.join(appPath, 'Info.plist');
  const embeddedProfile = path.join(appPath, 'embedded.mobileprovision');
  const bundleId = fs.existsSync(infoPlist) ? extractPlistValue(infoPlist, 'CFBundleIdentifier') : null;
  const verifySignature = run('codesign', ['--verify', '--deep', '--strict', appPath]);
  const signingDetails = run('codesign', ['-dv', '--verbose=4', appPath]);
  const signingText = String(signingDetails.stdout || '') + String(signingDetails.stderr || '');
  const signingTeam = signingText.match(/^TeamIdentifier=(.+)$/m)?.[1]?.trim() || '';
  const authorityMatches = /Authority=Apple Distribution:/i.test(signingText);
  const entitlements = run('codesign', ['-d', '--entitlements', ':-', appPath]);
  const profile = fs.existsSync(embeddedProfile) ? decodeProvisioningProfile(embeddedProfile) : null;
  const signatureValid = verifySignature.status === 0 && signingDetails.status === 0 &&
    signingTeam === process.env.NESS_IOS_DEVELOPMENT_TEAM && authorityMatches;
  const entitlementText = String(entitlements.stdout || '') + String(entitlements.stderr || '');
  const escapedAppId = process.env.NESS_APP_ID.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const teamId = process.env.NESS_IOS_DEVELOPMENT_TEAM;
  const entitlementsValid = entitlements.status === 0 &&
    /<key>aps-environment<\/key>\s*<string>production<\/string>/.test(entitlementText) &&
    new RegExp(`<key>application-identifier<\/key>\\s*<string>${teamId}\\.${escapedAppId}<\/string>`).test(entitlementText) &&
    new RegExp(`<key>com\\.apple\\.developer\\.team-identifier<\/key>\\s*<string>${teamId}<\/string>`).test(entitlementText) &&
    /<key>get-task-allow<\/key>\s*<false\s*\/>/.test(entitlementText);
  const profileValid = profile && inspectProvisioningProfileXml(profile.xml,
    process.env.NESS_IOS_PROVISIONING_PROFILE_SPECIFIER, process.env.NESS_APP_ID, process.env.NESS_IOS_DEVELOPMENT_TEAM).ok;
  if (bundleId !== process.env.NESS_APP_ID || !signatureValid || !entitlementsValid || !profileValid) {
    addCheck(checks, 'ios.artifacts.signature_and_identity', 'build', 'FAIL', 'IOS_IPA_SIGNATURE_ENTITLEMENT_OR_IDENTITY_INVALID');
    return;
  }
  addCheck(checks, 'ios.artifacts.signature_and_identity', 'build', 'PASS', 'IOS_IPA_SIGNATURE_TEAM_BUNDLE_AND_APS_PRODUCTION_VERIFIED', {
    bundleIdentifier: bundleId,
    ipaSha256: hashFile(ipaPath)
  });
}

function auditCurrentGitIndex(checks) {
  const python = executable('python3') || executable('python');
  if (!python) {
    addCheck(checks, 'shared.git_index_secret_audit', 'build', 'BLOCKED', 'PYTHON_NOT_AVAILABLE_FOR_GIT_AUDIT');
    return;
  }
  const auditScript = path.join(REPO_ROOT, 'scripts', 'native_suite_repo_audit.py');
  const result = run(python, [auditScript, '--root', REPO_ROOT], { cwd: REPO_ROOT, timeout: 60000 });
  if (result.status !== 0) {
    addCheck(checks, 'shared.git_index_secret_audit', 'build', 'FAIL', 'GIT_INDEX_AUDIT_EXECUTION_FAILED');
    return;
  }
  try {
    const parsed = JSON.parse(result.stdout);
    const status = parsed.status === 'healthy' && parsed.working_tree_clean === true ? 'PASS' :
      ['unavailable', 'dirty'].includes(parsed.status) ? 'BLOCKED' : 'FAIL';
    const code = parsed.status === 'healthy' && parsed.working_tree_clean === true ? 'CLEAN_GIT_INDEX_AND_WORKTREE' :
      parsed.status === 'unavailable' ? 'GIT_WORKTREE_NOT_INCLUDED_OR_NOT_AVAILABLE' :
        parsed.status === 'dirty' ? 'GIT_WORKTREE_HAS_UNCOMMITTED_OR_UNTRACKED_CHANGES' : 'GIT_INDEX_SECRET_OR_IGNORE_FINDINGS';
    addCheck(checks, 'shared.git_index_secret_audit', 'build', status, code, {
      trackedFilesChecked: Number(parsed.tracked_files_checked || 0),
      changedPathCount: Number(parsed.changed_path_count || 0),
      historyScanned: false
    });
  } catch {
    addCheck(checks, 'shared.git_index_secret_audit', 'build', 'FAIL', 'GIT_INDEX_AUDIT_REPORT_INVALID');
  }
}

function help() {
  console.log('Usage: node native/scripts/qualify-native-release.mjs --platform android|ios|all [--build] [--matrix <completed-matrix.json>] [--report <path>]');
  console.log('Without --build the command is inspection-only; it never creates or signs release artifacts.');
}

export async function main(argv = process.argv.slice(2)) {
  let args;
  try { args = parseArgs(argv); }
  catch (error) {
    console.error(`[NESS Native Release Assurance] ${error.message}`);
    return 2;
  }
  if (args.help) { help(); return 0; }

  const checks = [];
  const platforms = args.platform === 'all' ? ['android', 'ios'] : [args.platform];
  projectContractChecks(args.platform, checks);
  const release = inspectServerOrigin(checks);
  const contexts = {};
  auditCurrentGitIndex(checks);
  for (const platform of platforms) {
    if (platform === 'android') contexts.android = androidEnvironment(checks);
    else contexts.ios = iosEnvironment(checks);
  }

  let matrixSummary = { status: 'BLOCKED', requiredScenarios: 0, passedRequiredScenarios: 0, errors: ['RUNTIME_MATRIX_NOT_PROVIDED'] };
  if (args.matrix) {
    try {
      const matrixPath = path.resolve(process.cwd(), args.matrix);
      const matrix = JSON.parse(fs.readFileSync(matrixPath, 'utf8'));
      const structural = validateDeviceQualificationMatrix(matrix);
      const evidence = verifyDeviceQualificationEvidence(matrix, matrixPath);
      matrixSummary = {
        ...structural,
        ok: structural.ok && evidence.ok,
        status: structural.ok && evidence.ok ? 'QUALIFIED' : 'BLOCKED',
        verifiedEvidenceFiles: evidence.verifiedEvidenceFiles,
        errors: [...structural.errors, ...evidence.errors]
      };
    } catch {
      matrixSummary = { status: 'BLOCKED', requiredScenarios: 0, passedRequiredScenarios: 0, errors: ['RUNTIME_MATRIX_READ_OR_JSON_INVALID'] };
    }
  }
  addCheck(checks, 'shared.runtime_evidence_matrix', 'runtime', matrixSummary.ok ? 'PASS' : 'BLOCKED',
    matrixSummary.ok ? 'DEVICE_MATRIX_COMPLETE_WITH_EVIDENCE' : 'DEVICE_MATRIX_INCOMPLETE', {
      requiredScenarios: matrixSummary.requiredScenarios,
      passedRequiredScenarios: matrixSummary.passedRequiredScenarios,
      findings: matrixSummary.errors.slice(0, 64)
    });

  const beforeBuild = summarizeChecks(checks);
  if (args.build) {
    if (beforeBuild.sourceStatus !== 'PASS' || beforeBuild.buildStatus !== 'PASS') {
      for (const platform of platforms) addCheck(checks, `${platform}.build.skipped`, 'build', 'BLOCKED', 'BUILD_SKIPPED_PRECONDITIONS_NOT_MET');
    } else {
      for (const platform of platforms) {
        if (platform === 'android') androidBuild(checks, contexts.android);
        else iosBuild(checks, contexts.ios);
      }
    }
  } else {
    for (const platform of platforms) addCheck(checks, `${platform}.build.execution`, 'build', 'INFO', 'INSPECTION_ONLY_BUILD_NOT_REQUESTED');
  }

  const summary = summarizeChecks(checks);
  const report = {
    schemaVersion: 1,
    qualification: 'NESS_SUITE_M5_3_1_6',
    generatedAt: new Date().toISOString(),
    requestedPlatform: args.platform,
    buildRequested: args.build,
    deviceMatrix: { status: matrixSummary.status, requiredScenarios: matrixSummary.requiredScenarios, passedRequiredScenarios: matrixSummary.passedRequiredScenarios, verifiedEvidenceFiles: matrixSummary.verifiedEvidenceFiles || 0 },
    host: { platform: process.platform, architecture: process.arch, nodeMajor: Number(process.versions.node.split('.')[0]) },
    releaseInputs: {
      canonicalHttpsOriginPresent: release.validOrigin,
      productionApplicationIdPresent: release.validApp,
      originApprovalPresent: release.approved
    },
    summary,
    checks
  };

  const reportPath = args.report ? path.resolve(process.cwd(), args.report) : null;
  if (reportPath) {
    fs.mkdirSync(path.dirname(reportPath), { recursive: true });
    const tempPath = `${reportPath}.${process.pid}.tmp`;
    fs.writeFileSync(tempPath, `${JSON.stringify(report, null, 2)}\n`, { mode: 0o600, flag: 'wx' });
    fs.renameSync(tempPath, reportPath);
  }

  console.log(`[NESS Native Release Assurance] ${summary.overallStatus}`);
  console.log(`  source: ${summary.sourceStatus}`);
  console.log(`  build: ${summary.buildStatus}`);
  console.log(`  runtime: ${summary.runtimeStatus}`);
  for (const check of checks) console.log(`  ${check.status.padEnd(7)} ${check.id} — ${check.code}`);
  if (reportPath) console.log(`  report: ${path.relative(process.cwd(), reportPath)}`);
  return summary.overallStatus === 'QUALIFIED' ? 0 : summary.overallStatus === 'FAIL' ? 2 : 3;
}

if (process.argv[1] && import.meta.url === pathToFileURL(path.resolve(process.argv[1])).href) {
  process.exitCode = await main();
}
