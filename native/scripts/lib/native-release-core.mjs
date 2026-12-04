/** Pure, testable helpers shared by the native release assurance tools. */
import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';

export const CHECK_STATUS = Object.freeze({
  PASS: 'PASS',
  BLOCKED: 'BLOCKED',
  FAIL: 'FAIL',
  INFO: 'INFO'
});

export const REQUIRED_DEVICE_SCENARIOS = Object.freeze([
  ['android10.consent.tempmail', 'android'], ['android10.consent.burn', 'android'],
  ['android10.consent.pay', 'android'], ['android10.consent.ssh', 'android'],
  ['android10.consent.storage', 'android'], ['android10.consent.wormhole', 'android'],
  ['android10.install_pairing_restart', 'android'], ['android10.permission_model', 'android'],
  ['android10.foreground_delivery', 'android'], ['android10.background_delivery', 'android'],
  ['android10.process_recovery', 'android'], ['android10.token_rotation', 'android'],
  ['android10.offline_recovery', 'android'], ['android10.withdrawal_race', 'android'],
  ['android10.unpair_revocation', 'android'], ['android10.receipt_semantics', 'android'],
  ['android10.replay_and_expiry', 'android'],
  ['android13.notification_permission_grant', 'android'], ['android13.notification_permission_denial', 'android'],
  ['ios15.consent.tempmail', 'ios'], ['ios15.consent.burn', 'ios'], ['ios15.consent.pay', 'ios'],
  ['ios15.consent.ssh', 'ios'], ['ios15.consent.storage', 'ios'], ['ios15.consent.wormhole', 'ios'],
  ['ios15.install_pairing_restart', 'ios'], ['ios15.apns_registration', 'ios'],
  ['ios15.foreground_alert', 'ios'], ['ios15.background_alert', 'ios'],
  ['ios15.token_rotation', 'ios'], ['ios15.offline_recovery', 'ios'],
  ['ios15.withdrawal_race', 'ios'], ['ios15.unpair_revocation', 'ios'],
  ['ios15.receipt_semantics', 'ios'], ['ios15.pushkit_voice_isolation', 'ios'],
  ['crossplatform.service_isolation', 'shared'], ['crossplatform.financial_regression', 'shared'],
  ['crossplatform.webrtc_lock', 'shared'], ['crossplatform.git_secret_hygiene', 'shared']
].map(([id, platform]) => Object.freeze({ id, platform })));

export function parseVersion(value) {
  if (typeof value !== 'string') return null;
  const match = value.match(/(?:^|\D)(\d+)\.(\d+)(?:\.(\d+))?/);
  if (!match) return null;
  return [Number(match[1]), Number(match[2]), Number(match[3] || 0)];
}

export function compareVersions(left, right) {
  const a = Array.isArray(left) ? left : parseVersion(left);
  const b = Array.isArray(right) ? right : parseVersion(right);
  if (!a || !b) return null;
  for (let index = 0; index < 3; index += 1) {
    if (a[index] !== b[index]) return a[index] < b[index] ? -1 : 1;
  }
  return 0;
}

export function canonicalHttpsOrigin(value) {
  if (typeof value !== 'string' || value.length > 2048) return null;
  try {
    const url = new URL(value);
    const canonical = `${url.protocol}//${url.host}`;
    if (url.protocol !== 'https:' || !url.hostname || url.username || url.password ||
        url.pathname !== '/' || url.search || url.hash || canonical !== value) return null;
    return canonical;
  } catch {
    return null;
  }
}

export function inspectGoogleServicesConfig(raw, expectedPackage) {
  let config;
  try {
    config = JSON.parse(String(raw));
  } catch {
    return { ok: false, code: 'FIREBASE_CONFIG_INVALID_JSON' };
  }
  const projectId = config?.project_info?.project_id;
  const clients = Array.isArray(config?.client) ? config.client : [];
  if (typeof projectId !== 'string' || !/^[a-z][a-z0-9-]{4,29}$/.test(projectId) || clients.length === 0) {
    return { ok: false, code: 'FIREBASE_CONFIG_INCOMPLETE' };
  }
  const matches = clients.filter((client) =>
    client?.client_info?.android_client_info?.package_name === expectedPackage &&
    typeof client?.client_info?.mobilesdk_app_id === 'string' &&
    /^1:\d+:android:[a-f0-9]+$/i.test(client.client_info.mobilesdk_app_id)
  );
  if (matches.length !== 1) {
    return { ok: false, code: matches.length === 0 ? 'FIREBASE_CLIENT_MISMATCH' : 'FIREBASE_CLIENT_AMBIGUOUS' };
  }
  const keys = Array.isArray(matches[0]?.api_key) ? matches[0].api_key : [];
  if (!keys.some((entry) => typeof entry?.current_key === 'string' && entry.current_key.length >= 20)) {
    return { ok: false, code: 'FIREBASE_API_KEY_MISSING' };
  }
  return { ok: true, code: 'FIREBASE_CLIENT_MATCHED' };
}

export function normalizeSha256Fingerprint(value) {
  if (typeof value !== 'string') return null;
  const normalized = value.replace(/[:\s]/g, '').toLowerCase();
  return /^[a-f0-9]{64}$/.test(normalized) ? normalized : null;
}

export function extractSha256Fingerprint(value) {
  if (typeof value !== 'string') return null;
  const match = value.match(/(?:SHA-256 digest|SHA256)\s*:\s*((?:[a-f0-9]{2}:?){32})/i);
  return match ? normalizeSha256Fingerprint(match[1]) : null;
}

export function inspectProvisioningProfileXml(xml, profileSpecifier, applicationId, teamId) {
  if (typeof xml !== 'string' || !xml.trim()) return { ok: false, code: 'PROFILE_DECODE_FAILED' };
  const field = (key) => {
    const escaped = key.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    return xml.match(new RegExp(`<key>${escaped}</key>\\s*<string>([^<]+)</string>`))?.[1] || '';
  };
  const name = field('Name');
  const uuid = field('UUID');
  const bundle = field('application-identifier');
  const aps = field('aps-environment');
  const team = field('com.apple.developer.team-identifier');
  const prefixesBlock = xml.match(/<key>ApplicationIdentifierPrefix<\/key>\s*<array>([\s\S]*?)<\/array>/)?.[1] || '';
  const prefixes = [...prefixesBlock.matchAll(/<string>([^<]+)<\/string>/g)].map((match) => match[1]);
  const expiration = xml.match(/<key>ExpirationDate<\/key>\s*<date>([^<]+)<\/date>/)?.[1] || '';
  const taskAllow = xml.match(/<key>get-task-allow<\/key>\s*<(true|false)\s*\/>/)?.[1] || '';
  const specifierMatches = profileSpecifier === name || profileSpecifier === uuid;
  const appMatches = prefixes.some((prefix) => bundle === `${prefix}.${applicationId}`);
  const profileUnexpired = Boolean(expiration && Number.isFinite(Date.parse(expiration)) && Date.parse(expiration) > Date.now());
  const ok = specifierMatches && appMatches && team === teamId && aps === 'production' && taskAllow === 'false' && profileUnexpired;
  return { ok, code: ok ? 'PROFILE_BUNDLE_TEAM_APS_MATCH' : 'PROFILE_IDENTITY_OR_APS_MISMATCH' };
}

export function summarizeAdbDevices(output) {
  const lines = String(output || '').split(/\r?\n/).slice(1);
  let connected = 0;
  let physical = 0;
  let emulators = 0;
  for (const line of lines) {
    const trimmed = line.trim();
    if (!trimmed) continue;
    const match = trimmed.match(/^(\S+)\s+(device|offline|unauthorized)\b(.*)$/);
    if (!match || match[2] !== 'device') continue;
    connected += 1;
    const details = match[3] || '';
    const emulator = /^emulator-/.test(match[1]) || /(?:^|\s)(?:product|model):(?:sdk|emulator|generic)/i.test(details);
    if (emulator) emulators += 1;
    else physical += 1;
  }
  return { connected, physical, emulators };
}

export function provisioningProfileSearchDirectories(homeDirectory) {
  return [
    path.join(homeDirectory, 'Library', 'Developer', 'Xcode', 'UserData', 'Provisioning Profiles'),
    path.join(homeDirectory, 'Library', 'MobileDevice', 'Provisioning Profiles')
  ];
}

export function summarizeIosDevices(output) {
  let devices;
  try {
    devices = JSON.parse(String(output || ''));
  } catch {
    return { connected: 0, physical: 0, ios15PlusPhysical: 0, malformed: true };
  }
  if (!Array.isArray(devices)) return { connected: 0, physical: 0, ios15PlusPhysical: 0, malformed: true };
  const available = devices.filter((device) => device && device.available === true && device.simulator === false &&
    typeof device.platform === 'string' && /^(?:iOS|com\.apple\.platform\.iphoneos)$/i.test(device.platform));
  const ios15PlusPhysical = available.filter((device) => {
    const version = parseVersion(String(device.operatingSystemVersion || ''));
    return version !== null && compareVersions(version, '15.0.0') >= 0;
  }).length;
  return { connected: devices.filter((device) => device && device.available === true).length,
    physical: available.length, ios15PlusPhysical, malformed: false };
}

const FORBIDDEN_MATRIX_KEYS = new Set([
  'deviceid', 'device_id', 'serial', 'serialnumber', 'udid', 'imei', 'imsi',
  'walletid', 'wallet_id', 'token', 'pushtoken', 'push_token', 'email', 'phone'
]);

function findForbiddenKeys(value, path = '$') {
  const findings = [];
  if (!value || typeof value !== 'object') return findings;
  if (Array.isArray(value)) {
    value.forEach((item, index) => findings.push(...findForbiddenKeys(item, `${path}[${index}]`)));
    return findings;
  }
  for (const [key, child] of Object.entries(value)) {
    if (FORBIDDEN_MATRIX_KEYS.has(key.toLowerCase().replace(/[-\s]/g, ''))) {
      findings.push(`MATRIX_CONTAINS_SENSITIVE_FIELD:${path}.${key}`);
    }
    findings.push(...findForbiddenKeys(child, `${path}.${key}`));
  }
  return findings;
}

export function validateDeviceQualificationMatrix(matrix) {
  const errors = [];
  if (!matrix || typeof matrix !== 'object' || Array.isArray(matrix)) {
    return { ok: false, status: 'BLOCKED', errors: ['MATRIX_ROOT_INVALID'] };
  }
  if (matrix.schemaVersion !== 1 || matrix.qualification !== 'M5.3.1.6') errors.push('MATRIX_VERSION_INVALID');
  if (matrix.status !== 'QUALIFIED') errors.push('MATRIX_NOT_SIGNED_OFF');
  if (matrix.privacy?.containsDeviceIdentifiers !== false || matrix.privacy?.containsWalletIdentifiers !== false ||
      matrix.privacy?.containsPushTokens !== false) errors.push('MATRIX_PRIVACY_ASSERTIONS_MISSING');
  errors.push(...findForbiddenKeys(matrix));

  const artifacts = matrix.artifacts || {};
  const androidArtifact = artifacts.android;
  const iosArtifact = artifacts.ios;
  if (!androidArtifact || !/^[A-Za-z][A-Za-z0-9]*(?:\.[A-Za-z][A-Za-z0-9]*){1,8}$/.test(androidArtifact.applicationId || '') ||
      androidArtifact.applicationId.endsWith('.dev') || !/^[a-f0-9]{64}$/i.test(androidArtifact.apkSha256 || '') ||
      !/^[a-f0-9]{64}$/i.test(androidArtifact.aabSha256 || '') || androidArtifact.signatureVerified !== true) {
    errors.push('ANDROID_RELEASE_ARTIFACT_NOT_VERIFIED');
  }
  if (!iosArtifact || !/^[A-Za-z][A-Za-z0-9]*(?:\.[A-Za-z][A-Za-z0-9]*){1,8}$/.test(iosArtifact.bundleIdentifier || '') ||
      iosArtifact.bundleIdentifier.endsWith('.dev') || !/^[a-f0-9]{64}$/i.test(iosArtifact.ipaSha256 || '') || iosArtifact.signatureVerified !== true ||
      iosArtifact.apsEnvironment !== 'production') {
    errors.push('IOS_RELEASE_ARTIFACT_NOT_VERIFIED');
  }
  if (androidArtifact?.applicationId && iosArtifact?.bundleIdentifier && androidArtifact.applicationId !== iosArtifact.bundleIdentifier) {
    errors.push('ANDROID_IOS_APPLICATION_ID_MISMATCH');
  }

  const devices = Array.isArray(matrix.devices) ? matrix.devices : [];
  const android10 = devices.some((device) => device?.platform === 'android' && device?.role === 'android10' &&
    device?.physical === true && device?.apiLevel === 29 && device?.osVersion === '10');
  const android13 = devices.some((device) => device?.platform === 'android' && device?.role === 'android13plus' &&
    Number.isInteger(device?.apiLevel) && device.apiLevel >= 33);
  const iosDevice = devices.some((device) => device?.platform === 'ios' && device?.role === 'ios' &&
    device?.physical === true && compareVersions(device?.osVersion, '15.0') !== null && compareVersions(device?.osVersion, '15.0') >= 0);
  if (!android10) errors.push('PHYSICAL_ANDROID_10_DEVICE_NOT_QUALIFIED');
  if (!android13) errors.push('ANDROID_13_PLUS_PERMISSION_DEVICE_NOT_QUALIFIED');
  if (!iosDevice) errors.push('PHYSICAL_IOS_15_PLUS_DEVICE_NOT_QUALIFIED');

  const scenarios = Array.isArray(matrix.scenarios) ? matrix.scenarios : [];
  const ids = new Set();
  for (const scenario of scenarios) {
    if (!scenario || typeof scenario.id !== 'string' || !scenario.id.trim() || ids.has(scenario.id)) {
      errors.push('SCENARIO_ID_INVALID_OR_DUPLICATE');
      continue;
    }
    ids.add(scenario.id);
    if (!['PASS', 'FAIL', 'BLOCKED', 'NOT_RUN'].includes(scenario.status)) errors.push(`SCENARIO_STATUS_INVALID:${scenario.id}`);
    if (scenario.required !== true) continue;
    if (scenario.status !== 'PASS') errors.push(`REQUIRED_SCENARIO_NOT_PASSED:${scenario.id}`);
    if (typeof scenario.evidenceRef !== 'string' || !/^evidence\/[A-Za-z0-9][A-Za-z0-9._/-]{0,230}\.(?:md|json)$/.test(scenario.evidenceRef) ||
        scenario.evidenceRef.split('/').some((segment) => segment === '..' || segment === '.') ||
        /^(todo|tbd|pending|placeholder|none)$/i.test(String(scenario.evidenceRef || '').trim()) ||
        !/^[a-f0-9]{64}$/i.test(scenario.evidenceSha256 || '')) {
      errors.push(`REQUIRED_SCENARIO_EVIDENCE_MISSING_OR_UNPINNED:${scenario.id}`);
    }
  }
  if (scenarios.length === 0) errors.push('SCENARIOS_MISSING');
  for (const required of REQUIRED_DEVICE_SCENARIOS) {
    const scenario = scenarios.find((item) => item?.id === required.id);
    if (!scenario || scenario.required !== true || scenario.platform !== required.platform) {
      errors.push(`REQUIRED_SCENARIO_MISSING_OR_MISMATCHED:${required.id}`);
    }
  }

  return {
    ok: errors.length === 0,
    status: errors.length === 0 ? 'QUALIFIED' : 'BLOCKED',
    requiredScenarios: scenarios.filter((scenario) => scenario?.required === true).length,
    passedRequiredScenarios: scenarios.filter((scenario) => scenario?.required === true && scenario?.status === 'PASS' &&
      typeof scenario?.evidenceRef === 'string' && scenario.evidenceRef.trim()).length,
    errors
  };
}

export function verifyDeviceQualificationEvidence(matrix, matrixPath) {
  const errors = [];
  if (typeof matrixPath !== 'string' || !matrixPath.trim()) {
    return { ok: false, verifiedEvidenceFiles: 0, errors: ['MATRIX_PATH_REQUIRED_FOR_EVIDENCE_VERIFICATION'] };
  }
  let baseDirectory;
  try {
    baseDirectory = fs.realpathSync(path.dirname(path.resolve(matrixPath)));
  } catch {
    return { ok: false, verifiedEvidenceFiles: 0, errors: ['MATRIX_DIRECTORY_UNAVAILABLE'] };
  }
  const seen = new Set();
  let verifiedEvidenceFiles = 0;
  for (const scenario of Array.isArray(matrix?.scenarios) ? matrix.scenarios : []) {
    if (scenario?.required !== true || scenario?.status !== 'PASS') continue;
    const reference = scenario.evidenceRef;
    const digest = normalizeSha256Fingerprint(scenario.evidenceSha256);
    if (typeof reference !== 'string' || !reference.startsWith('evidence/') || !digest) continue;
    if (seen.has(reference)) {
      errors.push(`EVIDENCE_REFERENCE_REUSED:${scenario.id}`);
      continue;
    }
    seen.add(reference);
    const candidate = path.resolve(baseDirectory, reference);
    const relative = path.relative(baseDirectory, candidate);
    if (!relative || relative.startsWith('..') || path.isAbsolute(relative)) {
      errors.push(`EVIDENCE_PATH_ESCAPES_MATRIX_DIRECTORY:${scenario.id}`);
      continue;
    }
    try {
      const stat = fs.lstatSync(candidate);
      if (!stat.isFile() || stat.isSymbolicLink() || stat.size < 1 || stat.size > 2 * 1024 * 1024) {
        errors.push(`EVIDENCE_FILE_TYPE_OR_SIZE_INVALID:${scenario.id}`);
        continue;
      }
      const realCandidate = fs.realpathSync(candidate);
      const realRelative = path.relative(baseDirectory, realCandidate);
      if (!realRelative || realRelative.startsWith('..') || path.isAbsolute(realRelative)) {
        errors.push(`EVIDENCE_REALPATH_ESCAPES_MATRIX_DIRECTORY:${scenario.id}`);
        continue;
      }
      const extension = path.extname(candidate).toLowerCase();
      const content = fs.readFileSync(candidate);
      if (extension === '.json') {
        let parsed;
        try { parsed = JSON.parse(content.toString('utf8')); }
        catch {
          errors.push(`EVIDENCE_JSON_INVALID:${scenario.id}`);
          continue;
        }
        const forbidden = findForbiddenKeys(parsed);
        if (forbidden.length) {
          errors.push(`EVIDENCE_CONTAINS_SENSITIVE_FIELDS:${scenario.id}`);
          continue;
        }
      } else if (extension !== '.md') {
        errors.push(`EVIDENCE_EXTENSION_NOT_ALLOWED:${scenario.id}`);
        continue;
      }
      if (/-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----|-----BEGIN ENCRYPTED PRIVATE KEY-----|authorization\s*:\s*bearer\s+\S+/i.test(content.toString('utf8'))) {
        errors.push(`EVIDENCE_CONTAINS_CREDENTIAL_MATERIAL:${scenario.id}`);
        continue;
      }
      const actualDigest = crypto.createHash('sha256').update(content).digest('hex');
      if (actualDigest !== digest) {
        errors.push(`EVIDENCE_SHA256_MISMATCH:${scenario.id}`);
        continue;
      }
      verifiedEvidenceFiles += 1;
    } catch {
      errors.push(`EVIDENCE_FILE_MISSING_OR_UNREADABLE:${scenario.id}`);
    }
  }
  return { ok: errors.length === 0, verifiedEvidenceFiles, errors };
}

export function summarizeChecks(checks) {
  const build = checks.filter((check) => check.scope === 'build');
  const runtime = checks.filter((check) => check.scope === 'runtime');
  const source = checks.filter((check) => check.scope === 'source');
  const summarize = (group) => {
    if (group.some((check) => check.status === 'FAIL')) return 'FAIL';
    if (group.some((check) => check.status === 'BLOCKED')) return 'BLOCKED';
    return 'PASS';
  };
  const sourceStatus = summarize(source);
  const buildStatus = summarize(build);
  const runtimeStatus = summarize(runtime);
  const overallStatus = [sourceStatus, buildStatus, runtimeStatus].includes('FAIL') ? 'FAIL' :
    [sourceStatus, buildStatus, runtimeStatus].includes('BLOCKED') ? 'BLOCKED' : 'QUALIFIED';
  return { sourceStatus, buildStatus, runtimeStatus, overallStatus };
}
