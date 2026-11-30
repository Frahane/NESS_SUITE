import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import crypto from 'node:crypto';
import process from 'node:process';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const nativeRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const androidRoot = path.join(nativeRoot, 'android');
const suiteRoot = path.resolve(nativeRoot, '..');
const args = new Set(process.argv.slice(2));
const buildOnly = args.has('--build-only');
const javaMinimum = 17;
const gradleMinimum = [8, 13, 0];
const expectedCoordinate = 'io.github.webrtc-sdk:android:150.7871.09';
let qualificationDeviceSerial = null; // Deliberately never serialized into the qualification report.
const reportDirectory = path.join(nativeRoot, 'docs', 'qualification');
const reportPath = path.join(reportDirectory, 'M5_3_1_3_ANDROID_NATIVE_WEBRTC_RUNTIME_GATE.json');

const report = {
  schemaVersion: 1,
  qualification: 'M5.3.1.3',
  startedAt: new Date().toISOString(),
  baseline: 'M5.3.1.2',
  mode: buildOnly ? 'build-and-lint-only' : 'device-instrumentation-required',
  coordinate: expectedCoordinate,
  status: 'BLOCKED',
  checks: {},
  commands: [],
  outputs: {},
  limitations: [
    'This runner never builds or signs a release variant.',
    'A successful debug offer-generation test is not proof of TURN reachability, two-party connectivity, acoustic quality or production readiness.',
    'The resolved AAR hash is accepted only when it matches the reviewed exact-component entry in Gradle verification metadata; this runner does not manufacture or promote a hash into the independent release lock.'
  ]
};

function resolveExecutable(name) {
  const candidates = process.env.PATH?.split(path.delimiter) ?? [];
  const extensions = process.platform === 'win32'
    ? (process.env.PATHEXT ?? '.EXE;.CMD;.BAT').split(';')
    : [''];
  for (const directory of candidates) {
    for (const extension of extensions) {
      const candidate = path.join(directory, process.platform === 'win32' ? `${name}${extension}` : name);
      try {
        fs.accessSync(candidate, fs.constants.X_OK);
        return candidate;
      } catch { /* continue */ }
    }
  }
  return null;
}

function run(command, commandArgs, options = {}) {
  const result = spawnSync(command, commandArgs, {
    cwd: options.cwd ?? nativeRoot,
    encoding: 'utf8',
    env: options.env ?? process.env,
    maxBuffer: 16 * 1024 * 1024,
    timeout: options.timeout ?? 30 * 60 * 1000
  });
  const entry = {
    command: [path.basename(command), ...commandArgs.map((value) => {
      if (typeof value !== 'string') return String(value);
      if (path.isAbsolute(value) && (value === suiteRoot || value.startsWith(`${suiteRoot}${path.sep}`))) {
        return path.relative(suiteRoot, value) || '.';
      }
      return value;
    })].join(' '),
    exitCode: result.status,
    signal: result.signal ?? null,
    error: result.error?.message ?? null,
    stdout: (result.stdout ?? '').replaceAll(suiteRoot, '<NESS_SUITE>').slice(-12000),
    stderr: (result.stderr ?? '').replaceAll(suiteRoot, '<NESS_SUITE>').slice(-12000)
  };
  report.commands.push(entry);
  return result;
}

function parseVersionTuple(value) {
  const match = value.match(/(\d+)\.(\d+)(?:\.(\d+))?/);
  return match ? [Number(match[1]), Number(match[2]), Number(match[3] ?? 0)] : null;
}

function tupleAtLeast(actual, minimum) {
  if (!actual) return false;
  for (let index = 0; index < minimum.length; index += 1) {
    if (actual[index] > minimum[index]) return true;
    if (actual[index] < minimum[index]) return false;
  }
  return true;
}

function readCommandVersion(executable, argsList, matcher) {
  const result = run(executable, argsList, { timeout: 15000 });
  const combined = `${result.stdout ?? ''}\n${result.stderr ?? ''}`;
  const match = combined.match(matcher);
  return { result, text: match?.[1] ?? null, raw: combined.trim().slice(0, 3000) };
}

function listDirectories(directory) {
  try {
    return fs.readdirSync(directory, { withFileTypes: true })
      .filter((entry) => entry.isDirectory())
      .map((entry) => entry.name);
  } catch {
    return [];
  }
}

function findFilesRecursive(directory, predicate, depth = 0) {
  if (depth > 8) return [];
  let entries;
  try { entries = fs.readdirSync(directory, { withFileTypes: true }); }
  catch { return []; }
  const found = [];
  for (const entry of entries) {
    const fullPath = path.join(directory, entry.name);
    if (entry.isFile() && predicate(fullPath)) found.push(fullPath);
    else if (entry.isDirectory()) found.push(...findFilesRecursive(fullPath, predicate, depth + 1));
  }
  return found;
}

function sha256(filePath) {
  const digest = crypto.createHash('sha256');
  digest.update(fs.readFileSync(filePath));
  return digest.digest('hex');
}

function checkStaticContracts() {
  const lockPath = path.join(nativeRoot, 'webrtc', 'WEBRTC_DEPENDENCY_LOCK.json');
  const lock = JSON.parse(fs.readFileSync(lockPath, 'utf8'));
  const gradleText = fs.readFileSync(path.join(androidRoot, 'app', 'build.gradle'), 'utf8');
  const properties = fs.readFileSync(path.join(androidRoot, 'gradle.properties'), 'utf8');
  const engineText = fs.readFileSync(path.join(androidRoot, 'app/src/nativeWebRtc/java/network/privateness/nesssuite/NativeWebRtcEngine.java'), 'utf8');
  const sessionText = fs.readFileSync(path.join(androidRoot, 'app/src/nativeWebRtc/java/network/privateness/nesssuite/NativeWebRtcCallSession.java'), 'utf8');
  const metadataPath = path.join(androidRoot, 'gradle', 'verification-metadata.xml');
  const gradleCoordinatePresent = gradleText.includes("implementation('io.github.webrtc-sdk:android:150.7871.09')") &&
    gradleText.includes("strictly('150.7871.09')");
  const sdkDefaultDisabled = /^nessNativeWebRtcSdk=false\s*$/m.test(properties);
  const lockMatches = lock.android?.coordinate === expectedCoordinate &&
    lock.android?.version === '150.7871.09' && lock.android?.defaultEnabled === false;
  const runtimeActivationLocked = lock.runtimeActivation?.nativeWebRTCMedia === false &&
    lock.runtimeActivation?.serverNativeMediaClaim === false &&
    lock.runtimeActivation?.productionFeatureFlag === false;
  const api = lock.android?.javaApiContract ?? {};
  const pinnedM150JavaApiContractMatches = api.sourceRevision === lock.upstream?.sourceRevision &&
    api.audioDeviceModule === 'org.webrtc.audio.AudioDeviceModule' &&
    api.javaAudioDeviceModule === 'org.webrtc.audio.JavaAudioDeviceModule' &&
    api.peerConnectionFactorySetter === 'org.webrtc.PeerConnectionFactory.Builder#setAudioDeviceModule(org.webrtc.audio.AudioDeviceModule)' &&
    api.microphoneRecordingGate === 'org.webrtc.PeerConnection#setAudioRecording(boolean)' &&
    api.microphoneDeviceModuleGate === 'org.webrtc.audio.AudioDeviceModule#setMicrophoneMute(boolean)' &&
    api.peerConnectionDispose === 'org.webrtc.PeerConnection#dispose()' &&
    api.iceCandidateConstructor === 'org.webrtc.IceCandidate#IceCandidate(String,int,String)' &&
    api.remoteTrackAccess === 'org.webrtc.RtpReceiver#track()' &&
    api.remoteTransceiverReceiver === 'org.webrtc.RtpTransceiver#getReceiver()' &&
    api.remoteTrackIdentity === 'org.webrtc.MediaStreamTrack#id()' &&
    api.remoteTrackEnableGate === 'org.webrtc.MediaStreamTrack#setEnabled(boolean)' &&
    Array.isArray(api.provenance) && api.provenance.length >= 9 &&
    engineText.includes('import org.webrtc.audio.AudioDeviceModule;') &&
    engineText.includes('import org.webrtc.audio.JavaAudioDeviceModule;') &&
    !engineText.includes('import org.webrtc.AudioDeviceModule;') &&
    sessionText.includes('peerConnection.setAudioRecording(false);') &&
    sessionText.includes('NativeWebRtcEngine.setMicrophoneMuted(true);') &&
    sessionText.includes('peerConnection.dispose()') &&
    sessionText.includes('remoteAudioTracks.containsKey(trackId)') &&
    sessionText.includes('remoteAudioTracks.values()') &&
    sessionText.includes('transceiver.getReceiver()');
  report.checks.pinnedM150JavaApiContract = {
    passed: pinnedM150JavaApiContractMatches,
    sourceRevision: api.sourceRevision ?? null,
    audioDeviceModulePackage: api.audioDeviceModule ?? null,
    microphoneRecordingGate: api.microphoneRecordingGate ?? null,
    microphoneDeviceModuleGate: api.microphoneDeviceModuleGate ?? null,
    provenanceSourceCount: Array.isArray(api.provenance) ? api.provenance.length : 0
  };
  report.checks.runtimeActivationLock = {
    passed: runtimeActivationLocked,
    nativeWebRTCMedia: lock.runtimeActivation?.nativeWebRTCMedia ?? null,
    serverNativeMediaClaim: lock.runtimeActivation?.serverNativeMediaClaim ?? null,
    productionFeatureFlag: lock.runtimeActivation?.productionFeatureFlag ?? null
  };
  report.checks.staticDependencyContract = {
    passed: gradleCoordinatePresent && sdkDefaultDisabled && lockMatches &&
      runtimeActivationLocked && pinnedM150JavaApiContractMatches,
    gradleCoordinatePresent,
    sdkDefaultDisabled,
    lockMatches
  };

  const metadataExists = fs.existsSync(metadataPath);
  const metadataText = metadataExists ? fs.readFileSync(metadataPath, 'utf8') : '';
  const verifyMetadata = /<verify-metadata>\s*true\s*<\/verify-metadata>/i.test(metadataText);
  const componentMatch = metadataText.match(/<component\b(?=[^>]*\bgroup="io\.github\.webrtc-sdk")(?=[^>]*\bname="android")(?=[^>]*\bversion="150\.7871\.09")[^>]*>([\s\S]*?)<\/component>/i);
  const artifactMatch = componentMatch?.[1].match(/<artifact\b(?=[^>]*\bname="android-150\.7871\.09\.aar")[^>]*>([\s\S]*?)<\/artifact>/i);
  const artifactSha256Pinned = [...(artifactMatch?.[1] ?? '').matchAll(/<sha256\s+value="([a-f0-9]{64})"/gi)].length > 0;
  report.checks.dependencyVerificationMetadata = {
    passed: metadataExists && verifyMetadata && artifactSha256Pinned,
    present: metadataExists,
    verifyMetadata,
    exactM150AarSha256Pinned: artifactSha256Pinned,
    path: path.relative(suiteRoot, metadataPath),
    reason: !metadataExists
      ? 'missing: resolve in a trusted environment, generate SHA-256 metadata, review and commit it before qualification'
      : !verifyMetadata
        ? 'verify-metadata must be true so module and POM metadata are verified as well'
        : !artifactSha256Pinned
          ? 'the exact io.github.webrtc-sdk:android:150.7871.09 AAR SHA-256 entry is missing'
          : 'exact M150.7871.09 AAR SHA-256 is pinned; Gradle will validate the resolved artifact against it'
  };
}

function checkHostTools() {
  const java = resolveExecutable('java');
  const javac = resolveExecutable('javac');
  const gradle = resolveExecutable('gradle');
  const adbFromPath = resolveExecutable('adb');
  report.checks.java = { present: Boolean(java), executable: java ? path.basename(java) : null };
  report.checks.javac = { present: Boolean(javac), executable: javac ? path.basename(javac) : null, passed: false };
  report.checks.gradle = { present: Boolean(gradle), executable: gradle ? path.basename(gradle) : null };

  if (java) {
    const javaVersion = readCommandVersion(java, ['-version'], /version "([^"]+)"/);
    const major = Number((javaVersion.text ?? '').match(/(?:1\.)?(\d+)/)?.[1] ?? 0);
    report.checks.java.version = javaVersion.text;
    report.checks.java.major = major;
    report.checks.java.passed = major >= javaMinimum;
  } else report.checks.java.passed = false;

  if (javac) {
    const compilerVersion = readCommandVersion(javac, ['-version'], /javac\s+([^\s]+)/);
    const compilerTuple = parseVersionTuple(compilerVersion.text ?? '');
    report.checks.javac.version = compilerVersion.text;
    report.checks.javac.major = compilerTuple?.[0] ?? 0;
    report.checks.javac.passed = Boolean(compilerTuple && compilerTuple[0] >= javaMinimum);
  }

  if (gradle) {
    const gradleVersion = readCommandVersion(gradle, ['--version'], /Gradle\s+([0-9.]+)/);
    const tuple = parseVersionTuple(gradleVersion.text ?? '');
    report.checks.gradle.version = gradleVersion.text;
    report.checks.gradle.passed = tupleAtLeast(tuple, gradleMinimum) && (tuple?.[0] ?? 99) < 9;
  } else report.checks.gradle.passed = false;

  const sdkRoot = process.env.ANDROID_SDK_ROOT || process.env.ANDROID_HOME ||
    [path.join(os.homedir(), 'Android', 'Sdk'), '/opt/android-sdk', '/usr/lib/android-sdk']
      .find((candidate) => fs.existsSync(candidate)) || null;
  const platformJar = sdkRoot && path.join(sdkRoot, 'platforms', 'android-36', 'android.jar');
  const buildTools = sdkRoot && path.join(sdkRoot, 'build-tools');
  const installedBuildTools = buildTools ? listDirectories(buildTools).sort() : [];
  const qualifyingBuildTools = installedBuildTools.filter((version) =>
    tupleAtLeast(parseVersionTuple(version), [36, 0, 0]));
  const adb = adbFromPath || (sdkRoot && fs.existsSync(path.join(sdkRoot, 'platform-tools', process.platform === 'win32' ? 'adb.exe' : 'adb'))
    ? path.join(sdkRoot, 'platform-tools', process.platform === 'win32' ? 'adb.exe' : 'adb') : null);
  report.checks.androidSdk = {
    present: Boolean(sdkRoot),
    rootDetected: Boolean(sdkRoot),
    compileSdk36PlatformPresent: Boolean(platformJar && fs.existsSync(platformJar)),
    minimumBuildToolsVersion: '36.0.0',
    installedBuildTools,
    qualifyingBuildTools,
    qualifyingBuildToolsPresent: qualifyingBuildTools.length > 0,
    passed: Boolean(sdkRoot && platformJar && fs.existsSync(platformJar) && qualifyingBuildTools.length > 0)
  };
  report.checks.adb = { present: Boolean(adb), executable: adb ? path.basename(adb) : null };

  if (adb) {
    const devices = run(adb, ['devices'], { timeout: 15000 });
    const connected = (devices.stdout ?? '').split(/\r?\n/)
      .map((line) => line.trim().split(/\s+/))
      .filter((fields) => fields.length >= 2 && fields[1] === 'device')
      .map((fields) => fields[0]);
    const physicalApiLevels = [];
    let aliasIndex = 0;
    for (const serial of connected) {
      if (serial.startsWith('emulator-')) continue;
      aliasIndex += 1;
      const api = spawnSync(adb, ['-s', serial, 'shell', 'getprop', 'ro.build.version.sdk'], {
        encoding: 'utf8', timeout: 15000, maxBuffer: 1024 * 1024
      });
      const sdk = api.status === 0 ? Number((api.stdout ?? '').trim()) : 0;
      physicalApiLevels.push({ alias: `physical_${aliasIndex}`, sdk: sdk || null });
      if (sdk === 29 && qualificationDeviceSerial === null) qualificationDeviceSerial = serial;
    }
    report.checks.adb.connectedDevices = connected.length;
    report.checks.adb.physicalDeviceCount = physicalApiLevels.length;
    report.checks.adb.physicalDeviceApiLevels = physicalApiLevels;
    report.checks.adb.android10PhysicalDevicePresent = physicalApiLevels.some((device) => device.sdk === 29);
    report.checks.adb.queryPassed = devices.status === 0;
    report.checks.adb.passed = devices.status === 0 &&
      (buildOnly || report.checks.adb.android10PhysicalDevicePresent);
  } else {
    report.checks.adb.connectedDevices = 0;
    report.checks.adb.physicalDeviceCount = 0;
    report.checks.adb.physicalDeviceApiLevels = [];
    report.checks.adb.android10PhysicalDevicePresent = false;
    report.checks.adb.passed = buildOnly;
  }
}

function checkBuildConfig() {
  const preflight = run(process.execPath, [path.join(nativeRoot, 'scripts', 'preflight.mjs')], { timeout: 30000 });
  const preflightPassed = preflight.status === 0;
  let renderPassed = false;
  if (preflightPassed) {
    const render = run(process.execPath, [path.join(nativeRoot, 'scripts', 'render-config.mjs')], { timeout: 30000 });
    renderPassed = render.status === 0;
  }
  report.checks.deploymentBuildConfig = {
    passed: preflightPassed && renderPassed,
    preflightPassed,
    renderPassed,
    secretsRecorded: false
  };
}

function missingPrerequisites() {
  const checks = report.checks;
  const required = [
    ['staticDependencyContract', checks.staticDependencyContract?.passed],
    ['pinnedM150JavaApiContract', checks.pinnedM150JavaApiContract?.passed],
    ['runtimeActivationLock', checks.runtimeActivationLock?.passed],
    ['dependencyVerificationMetadata', checks.dependencyVerificationMetadata?.passed],
    ['java', checks.java?.passed],
    ['javac', checks.javac?.passed],
    ['gradle', checks.gradle?.passed],
    ['androidSdk', checks.androidSdk?.passed],
    ['adb', buildOnly || (checks.adb?.present && checks.adb?.passed)],
    ['deploymentBuildConfig', checks.deploymentBuildConfig?.passed]
  ];
  return required.filter(([, passed]) => !passed).map(([name]) => name);
}

function verifyResolvedArtifact() {
  const cacheRoot = path.join(os.homedir(), '.gradle', 'caches', 'modules-2', 'files-2.1', 'io.github.webrtc-sdk', 'android', '150.7871.09');
  const aarFiles = findFilesRecursive(cacheRoot, (filePath) => filePath.endsWith('android-150.7871.09.aar'));
  if (aarFiles.length !== 1) {
    throw new Error(`Expected exactly one resolved M150.7871.09 AAR in Gradle cache; found ${aarFiles.length}.`);
  }
  const aarPath = aarFiles[0];
  const artifactHash = sha256(aarPath);
  const metadataPath = path.join(androidRoot, 'gradle', 'verification-metadata.xml');
  const metadata = fs.readFileSync(metadataPath, 'utf8');
  if (!/<verify-metadata>\s*true\s*<\/verify-metadata>/i.test(metadata)) {
    throw new Error('Gradle metadata verification must be enabled; POM/module metadata is part of the trust boundary.');
  }
  const componentMatch = metadata.match(/<component\b(?=[^>]*\bgroup="io\.github\.webrtc-sdk")(?=[^>]*\bname="android")(?=[^>]*\bversion="150\.7871\.09")[^>]*>([\s\S]*?)<\/component>/i);
  const artifactMatch = componentMatch?.[1].match(/<artifact\b(?=[^>]*\bname="android-150\.7871\.09\.aar")[^>]*>([\s\S]*?)<\/artifact>/i);
  const hashes = [...(artifactMatch?.[1] ?? '').matchAll(/<sha256\s+value="([a-f0-9]{64})"/gi)]
    .map((match) => match[1].toLowerCase());
  if (!hashes.includes(artifactHash)) {
    throw new Error('Resolved M150.7871.09 AAR SHA-256 is not pinned under its exact Gradle component/artifact entry.');
  }
  report.outputs.androidAar = {
    file: path.relative(suiteRoot, aarPath),
    sha256: artifactHash,
    hashSource: 'local resolved artifact, matched against Gradle verification-metadata.xml'
  };
}

function verifyApk() {
  const apkDirectory = path.join(androidRoot, 'app', 'build', 'outputs', 'apk', 'debug');
  const apks = findFilesRecursive(apkDirectory, (filePath) => filePath.endsWith('.apk'));
  if (apks.length !== 1) throw new Error(`Expected exactly one debug APK; found ${apks.length}.`);
  report.outputs.debugApk = {
    file: path.relative(suiteRoot, apks[0]),
    bytes: fs.statSync(apks[0]).size,
    sha256: sha256(apks[0]),
    variant: 'debug-only; not installable production proof'
  };
}

function writeReport() {
  fs.mkdirSync(reportDirectory, { recursive: true });
  report.finishedAt = new Date().toISOString();
  fs.writeFileSync(reportPath, `${JSON.stringify(report, null, 2)}\n`, { mode: 0o600 });
  console.log(`[NESS Android WebRTC qualification] ${report.status}`);
  console.log(`Report: ${path.relative(suiteRoot, reportPath)}`);
}

try {
  checkStaticContracts();
  checkHostTools();
  checkBuildConfig();

  const missing = missingPrerequisites();
  if (missing.length) {
    report.blockers = missing;
    report.status = 'BLOCKED';
    writeReport();
    process.exitCode = 2;
  } else {
    const gradle = resolveExecutable('gradle');
    const tasks = [
      '--no-daemon',
      '--stacktrace',
      '-PnessNativeWebRtcSdk=true',
      ':app:assembleDebug',
      ':app:lintDebug',
      ':app:testDebugUnitTest'
    ];
    if (!buildOnly) tasks.push(':app:connectedDebugAndroidTest');
    const gradleEnvironment = { ...process.env };
    if (!buildOnly && qualificationDeviceSerial) {
      // Run connected instrumentation against the qualifying Android 10 physical handset,
      // not whichever emulator happens to appear first in ADB's device list.
      gradleEnvironment.ANDROID_SERIAL = qualificationDeviceSerial;
    }
    const build = run(gradle, tasks, {
      cwd: androidRoot,
      timeout: 60 * 60 * 1000,
      env: gradleEnvironment
    });
    if (build.status !== 0) throw new Error(`Gradle qualification tasks failed with exit code ${build.status}.`);
    const insight = run(gradle, [
      '--no-daemon', '--stacktrace', '-PnessNativeWebRtcSdk=true',
      ':app:dependencyInsight', '--configuration', 'debugRuntimeClasspath',
      '--dependency', 'io.github.webrtc-sdk:android'
    ], { cwd: androidRoot, timeout: 20 * 60 * 1000 });
    if (insight.status !== 0 || !`${insight.stdout ?? ''}\n${insight.stderr ?? ''}`.includes('150.7871.09')) {
      throw new Error('Resolved dependency insight did not confirm the exact M150.7871.09 artifact.');
    }
    verifyResolvedArtifact();
    verifyApk();
    report.status = buildOnly ? 'DEBUG_BUILD_AND_LINT_PASSED_DEVICE_TESTS_NOT_RUN' : 'DEVICE_INSTRUMENTATION_PASSED';
    report.blockers = buildOnly ? ['Physical-device instrumentation was explicitly not requested.'] : [];
    writeReport();
    if (buildOnly) process.exitCode = 3;
  }
} catch (error) {
  report.status = 'FAILED';
  report.failure = error instanceof Error ? error.message : String(error);
  writeReport();
  process.exitCode = 1;
}
