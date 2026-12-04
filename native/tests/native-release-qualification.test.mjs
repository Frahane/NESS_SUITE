import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import crypto from 'node:crypto';
import { fileURLToPath } from 'node:url';
import {
  canonicalHttpsOrigin,
  compareVersions,
  inspectGoogleServicesConfig,
  inspectProvisioningProfileXml,
  normalizeSha256Fingerprint,
  extractSha256Fingerprint,
  provisioningProfileSearchDirectories,
  parseVersion,
  summarizeAdbDevices,
  summarizeIosDevices,
  summarizeChecks,
  validateDeviceQualificationMatrix,
  verifyDeviceQualificationEvidence
} from '../scripts/lib/native-release-core.mjs';

const nativeRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const repoRoot = path.resolve(nativeRoot, '..');

function completedMatrix() {
  const template = JSON.parse(fs.readFileSync(path.join(nativeRoot, 'docs/qualification/M5_3_1_6_DEVICE_RUNTIME_MATRIX_TEMPLATE.json'), 'utf8'));
  template.artifacts.android = {
    applicationId: 'com.privateness.nesssuite',
    apkSha256: 'a'.repeat(64),
    aabSha256: 'b'.repeat(64),
    signatureVerified: true
  };
  template.artifacts.ios = {
    bundleIdentifier: 'com.privateness.nesssuite',
    ipaSha256: 'c'.repeat(64),
    signatureVerified: true,
    apsEnvironment: 'production'
  };
  template.devices = [
    { role: 'android10', platform: 'android', physical: true, apiLevel: 29, osVersion: '10', deviceLabel: 'Android 10 test handset' },
    { role: 'android13plus', platform: 'android', physical: false, apiLevel: 34, osVersion: '14', deviceLabel: 'Android 14 emulator' },
    { role: 'ios', platform: 'ios', physical: true, apiLevel: null, osVersion: '17.6', deviceLabel: 'iPhone test device' }
  ];
  template.scenarios = template.scenarios.map((scenario) => ({
    ...scenario,
    status: 'PASS',
    evidenceRef: `evidence/${scenario.id}.md`,
    evidenceSha256: 'd'.repeat(64)
  }));
  template.status = 'QUALIFIED';
  template.privacy = { containsDeviceIdentifiers: false, containsWalletIdentifiers: false, containsPushTokens: false };
  return template;
}

test('version parser compares toolchain versions numerically and fails closed on unknown versions', () => {
  assert.deepEqual(parseVersion('openjdk version "21.0.12.1"'), [21, 0, 12]);
  assert.deepEqual(parseVersion('Gradle 8.13'), [8, 13, 0]);
  assert.equal(compareVersions('8.13', '8.12.9'), 1);
  assert.equal(compareVersions('8.13.0', '8.13'), 0);
  assert.equal(compareVersions('unknown', '8.13'), null);
});

test('SHA-256 certificate pins normalize safely and extract Android signer output', () => {
  const fingerprint = 'ab'.repeat(32);
  const colonSeparated = fingerprint.match(/.{2}/g).join(':').toUpperCase();
  assert.equal(normalizeSha256Fingerprint(` ${colonSeparated}\n`), fingerprint);
  assert.equal(extractSha256Fingerprint(`Signer #1 certificate SHA-256 digest: ${colonSeparated}`), fingerprint);
  assert.equal(extractSha256Fingerprint(`SHA256: ${colonSeparated}`), fingerprint);
  assert.equal(normalizeSha256Fingerprint('ab:cd'), null);
  assert.equal(extractSha256Fingerprint('SHA-256 digest: ab:cd'), null);
});

test('release origin validation rejects paths, credentials, queries and insecure URLs', () => {
  assert.equal(canonicalHttpsOrigin('https://ness.example.test'), 'https://ness.example.test');
  for (const value of [
    'http://ness.example.test',
    'https://ness.example.test/path',
    'https://user:pass@ness.example.test',
    'https://ness.example.test?tenant=1',
    'https://ness.example.test/'
  ]) assert.equal(canonicalHttpsOrigin(value), null);
});

test('Firebase release client is matched exactly and malformed or ambiguous configurations are rejected', () => {
  const config = {
    project_info: { project_id: 'ness-prod-12345' },
    client: [{
      client_info: {
        mobilesdk_app_id: '1:123456789012:android:abcdef123456',
        android_client_info: { package_name: 'com.privateness.nesssuite' }
      },
      api_key: [{ current_key: 'A'.repeat(39) }]
    }]
  };
  assert.equal(inspectGoogleServicesConfig(JSON.stringify(config), 'com.privateness.nesssuite').ok, true);
  assert.equal(inspectGoogleServicesConfig(JSON.stringify(config), 'com.privateness.nesssuite.debug').code, 'FIREBASE_CLIENT_MISMATCH');
  assert.equal(inspectGoogleServicesConfig('{broken', 'com.privateness.nesssuite').code, 'FIREBASE_CONFIG_INVALID_JSON');
  config.client.push(config.client[0]);
  assert.equal(inspectGoogleServicesConfig(JSON.stringify(config), 'com.privateness.nesssuite').code, 'FIREBASE_CLIENT_AMBIGUOUS');
});

test('iOS provisioning profile must match profile specifier, app identifier prefix, team, production APNs and expiry', () => {
  const valid = `<?xml version="1.0"?><plist><dict>
    <key>Name</key><string>NESS App Store</string>
    <key>UUID</key><string>12345678-1234-1234-1234-123456789012</string>
    <key>ApplicationIdentifierPrefix</key><array><string>ABCDE12345</string></array>
    <key>Entitlements</key><dict>
      <key>application-identifier</key><string>ABCDE12345.com.privateness.nesssuite</string>
      <key>aps-environment</key><string>production</string>
      <key>com.apple.developer.team-identifier</key><string>ABCDE12345</string>
      <key>get-task-allow</key><false/>
    </dict>
    <key>ExpirationDate</key><date>2030-01-01T00:00:00Z</date>
  </dict></plist>`;
  assert.equal(inspectProvisioningProfileXml(valid, 'NESS App Store', 'com.privateness.nesssuite', 'ABCDE12345').ok, true);
  assert.equal(inspectProvisioningProfileXml(valid, 'wrong-profile', 'com.privateness.nesssuite', 'ABCDE12345').ok, false);
  assert.equal(inspectProvisioningProfileXml(valid, 'NESS App Store', 'com.other.app', 'ABCDE12345').ok, false);
  const development = valid.replace('<string>production</string>', '<string>development</string>');
  assert.equal(inspectProvisioningProfileXml(development, 'NESS App Store', 'com.privateness.nesssuite', 'ABCDE12345').ok, false);
});

test('ADB parser counts physical devices without exposing serials and excludes emulators', () => {
  const summary = summarizeAdbDevices([
    'List of devices attached',
    'emulator-5554 device product:sdk_gphone64_x86_64 model:emu64x transport_id:1',
    'R58M123456A device product:a13 model:SM_A135F transport_id:2',
    'ZXCV unauthorized usb:1-2',
    ''
  ].join('\n'));
  assert.deepEqual(summary, { connected: 2, physical: 1, emulators: 1 });
  assert.equal(JSON.stringify(summary).includes('R58M123456A'), false);
});

test('provisioning profile discovery supports Xcode 16 and the legacy install directory', () => {
  const directories = provisioningProfileSearchDirectories('/Users/release');
  assert.deepEqual(directories, [
    '/Users/release/Library/Developer/Xcode/UserData/Provisioning Profiles',
    '/Users/release/Library/MobileDevice/Provisioning Profiles'
  ]);
});

test('iOS device parser requires an available physical iOS 15+ device and never exposes identifiers', () => {
  const result = summarizeIosDevices(JSON.stringify([
    { identifier: 'PRIVATE-UDID-1', name: 'iPhone 15', platform: 'iOS', simulator: false, available: true, operatingSystemVersion: '17.4' },
    { identifier: 'PRIVATE-UDID-2', name: 'iOS Simulator', platform: 'iOS', simulator: true, available: true, operatingSystemVersion: '18.0' },
    { identifier: 'PRIVATE-UDID-3', name: 'Old iPhone', platform: 'iOS', simulator: false, available: true, operatingSystemVersion: '14.8' }
  ]));
  assert.deepEqual(result, { connected: 3, physical: 2, ios15PlusPhysical: 1, malformed: false });
  assert.equal(JSON.stringify(result).includes('PRIVATE-UDID'), false);
  assert.equal(summarizeIosDevices('{invalid').malformed, true);
});

test('matrix validator blocks an unrun template and qualifies only verified artifact/device/evidence records', () => {
  const template = JSON.parse(fs.readFileSync(path.join(nativeRoot, 'docs/qualification/M5_3_1_6_DEVICE_RUNTIME_MATRIX_TEMPLATE.json'), 'utf8'));
  const pending = validateDeviceQualificationMatrix(template);
  assert.equal(pending.ok, false);
  assert.equal(pending.status, 'BLOCKED');
  assert.ok(pending.errors.includes('ANDROID_RELEASE_ARTIFACT_NOT_VERIFIED'));
  assert.ok(pending.errors.includes('PHYSICAL_ANDROID_10_DEVICE_NOT_QUALIFIED'));
  assert.ok(pending.errors.includes('ANDROID_13_PLUS_PERMISSION_DEVICE_NOT_QUALIFIED'));

  const complete = validateDeviceQualificationMatrix(completedMatrix());
  assert.equal(complete.ok, true, complete.errors.join(', '));
  assert.equal(complete.status, 'QUALIFIED');
});

test('matrix validator rejects sensitive device/token identifiers and incomplete evidence', () => {
  const matrix = completedMatrix();
  matrix.devices[0].device_id = 'do-not-store';
  matrix.scenarios[0].evidenceRef = 'TODO';
  const result = validateDeviceQualificationMatrix(matrix);
  assert.equal(result.ok, false);
  assert.ok(result.errors.some((error) => error.startsWith('MATRIX_CONTAINS_SENSITIVE_FIELD:')));
  assert.ok(result.errors.includes(`REQUIRED_SCENARIO_EVIDENCE_MISSING_OR_UNPINNED:${matrix.scenarios[0].id}`));
});

test('runtime evidence must exist under the evidence directory and match its SHA-256 pin', () => {
  const tempDir = fs.mkdtempSync(path.join(os.tmpdir(), 'ness-device-evidence-'));
  try {
    const matrix = completedMatrix();
    const evidenceDir = path.join(tempDir, 'evidence');
    fs.mkdirSync(evidenceDir, { recursive: true });
    for (const scenario of matrix.scenarios) {
      const content = `# Evidence\nScenario: ${scenario.id}\nResult: PASS\n`;
      const file = path.join(evidenceDir, `${scenario.id}.md`);
      fs.writeFileSync(file, content, { mode: 0o600 });
      scenario.evidenceRef = `evidence/${scenario.id}.md`;
      scenario.evidenceSha256 = crypto.createHash('sha256').update(content).digest('hex');
    }
    const matrixPath = path.join(tempDir, 'matrix.json');
    fs.writeFileSync(matrixPath, JSON.stringify(matrix));
    assert.equal(validateDeviceQualificationMatrix(matrix).ok, true);
    const valid = verifyDeviceQualificationEvidence(matrix, matrixPath);
    assert.equal(valid.ok, true, valid.errors.join(', '));
    assert.equal(valid.verifiedEvidenceFiles, matrix.scenarios.length);

    fs.appendFileSync(path.join(evidenceDir, `${matrix.scenarios[0].id}.md`), 'tampered\n');
    const tampered = verifyDeviceQualificationEvidence(matrix, matrixPath);
    assert.equal(tampered.ok, false);
    assert.ok(tampered.errors.includes(`EVIDENCE_SHA256_MISMATCH:${matrix.scenarios[0].id}`));
  } finally {
    fs.rmSync(tempDir, { recursive: true, force: true });
  }
});

test('runtime evidence rejects path traversal, reused evidence and embedded credentials', () => {
  const tempDir = fs.mkdtempSync(path.join(os.tmpdir(), 'ness-device-evidence-invalid-'));
  try {
    const matrix = completedMatrix();
    fs.mkdirSync(path.join(tempDir, 'evidence'), { recursive: true });
    const content = '# Redacted evidence\n';
    const file = path.join(tempDir, 'evidence', 'shared.md');
    fs.writeFileSync(file, content);
    const digest = crypto.createHash('sha256').update(content).digest('hex');
    for (const scenario of matrix.scenarios) {
      scenario.evidenceRef = 'evidence/shared.md';
      scenario.evidenceSha256 = digest;
    }
    matrix.scenarios[0].evidenceRef = 'evidence/../../outside.md';
    const matrixPath = path.join(tempDir, 'matrix.json');
    fs.writeFileSync(matrixPath, JSON.stringify(matrix));
    const result = verifyDeviceQualificationEvidence(matrix, matrixPath);
    assert.equal(result.ok, false);
    assert.ok(result.errors.some((error) => error.startsWith('EVIDENCE_REFERENCE_REUSED:')));

    const secretContent = 'Authorization: Bearer do-not-leak\n';
    fs.writeFileSync(file, secretContent);
    matrix.scenarios.forEach((scenario, index) => {
      scenario.evidenceRef = `evidence/${index}.md`;
      scenario.evidenceSha256 = crypto.createHash('sha256').update(secretContent).digest('hex');
      if (index > 0) fs.writeFileSync(path.join(tempDir, 'evidence', `${index}.md`), secretContent);
    });
    const credentials = verifyDeviceQualificationEvidence(matrix, matrixPath);
    assert.equal(credentials.ok, false);
    assert.ok(credentials.errors.some((error) => error.startsWith('EVIDENCE_CONTAINS_CREDENTIAL_MATERIAL:')));
  } finally {
    fs.rmSync(tempDir, { recursive: true, force: true });
  }
});

test('release summary cannot call an incomplete runtime qualification ready', () => {
  const summary = summarizeChecks([
    { scope: 'source', status: 'PASS' },
    { scope: 'build', status: 'PASS' },
    { scope: 'runtime', status: 'BLOCKED' }
  ]);
  assert.deepEqual(summary, {
    sourceStatus: 'PASS',
    buildStatus: 'PASS',
    runtimeStatus: 'BLOCKED',
    overallStatus: 'BLOCKED'
  });
});

test('release qualifier is inspection-only unless --build is explicit and never serializes secret values', () => {
  const tempDir = fs.mkdtempSync(path.join(os.tmpdir(), 'ness-release-qualification-'));
  const reportPath = path.join(tempDir, 'report.json');
  const result = spawnSync(process.execPath, [path.join(nativeRoot, 'scripts/qualify-native-release.mjs'),
    '--platform', 'all', '--report', reportPath], {
    cwd: repoRoot,
    env: { ...process.env, NESS_SERVER_ORIGIN: '', NESS_ANDROID_KEYSTORE_PASSWORD: 'NEVER_WRITE_THIS' },
    encoding: 'utf8'
  });
  assert.equal(result.status, 3, result.stdout + result.stderr);
  assert.match(result.stdout, /\[NESS Native Release Assurance\] BLOCKED/);
  const report = JSON.parse(fs.readFileSync(reportPath, 'utf8'));
  assert.equal(report.buildRequested, false);
  assert.equal(report.summary.overallStatus, 'BLOCKED');
  assert.equal(JSON.stringify(report).includes('NEVER_WRITE_THIS'), false);
  assert.ok(report.checks.some((check) => check.id === 'ios.host.macos' && check.status === 'BLOCKED'));
  fs.rmSync(tempDir, { recursive: true, force: true });
});

test('explicit release build remains fail-closed and does not render native configuration when prerequisites are blocked', () => {
  const tempDir = fs.mkdtempSync(path.join(os.tmpdir(), 'ness-release-build-blocked-'));
  const reportPath = path.join(tempDir, 'report.json');
  const androidConfig = path.join(nativeRoot, 'android/app/build-config.properties');
  const iosConfig = path.join(nativeRoot, 'ios/Config/Native.xcconfig');
  const androidExisted = fs.existsSync(androidConfig);
  const iosExisted = fs.existsSync(iosConfig);
  try {
    const result = spawnSync(process.execPath, [path.join(nativeRoot, 'scripts/qualify-native-release.mjs'),
      '--platform', 'android', '--build', '--report', reportPath], {
      cwd: repoRoot,
      env: { ...process.env, NESS_SERVER_ORIGIN: '', NESS_ANDROID_KEYSTORE_PASSWORD: 'never-write-this' },
      encoding: 'utf8'
    });
    assert.equal(result.status, 3, result.stdout + result.stderr);
    const report = JSON.parse(fs.readFileSync(reportPath, 'utf8'));
    assert.equal(report.buildRequested, true);
    assert.ok(report.checks.some((check) => check.id === 'android.build.skipped' && check.code === 'BUILD_SKIPPED_PRECONDITIONS_NOT_MET'));
    assert.equal(JSON.stringify(report).includes('never-write-this'), false);
    assert.equal(fs.existsSync(androidConfig), androidExisted);
    assert.equal(fs.existsSync(iosConfig), iosExisted);
  } finally {
    fs.rmSync(tempDir, { recursive: true, force: true });
  }
});

test('preflight resolves native config paths independently of the caller working directory and rejects unknown flags', () => {
  const env = { ...process.env, NESS_SERVER_ORIGIN: 'https://ness.example.test', NESS_APP_ID: 'com.privateness.nesssuite.dev', NESS_BUILD_CHANNEL: 'development' };
  const valid = spawnSync(process.execPath, [path.join(nativeRoot, 'scripts/preflight.mjs')], {
    cwd: repoRoot, env, encoding: 'utf8'
  });
  assert.equal(valid.status, 0, valid.stdout + valid.stderr);
  const invalid = spawnSync(process.execPath, [path.join(nativeRoot, 'scripts/preflight.mjs'), '--unexpected'], {
    cwd: repoRoot, env, encoding: 'utf8'
  });
  assert.notEqual(invalid.status, 0);
  assert.match(invalid.stderr, /Unknown preflight argument/);
});
