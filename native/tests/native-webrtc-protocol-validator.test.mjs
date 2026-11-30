import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const nativeRoot = path.resolve(here, '..');
const source = path.join(nativeRoot, 'android/app/src/nativeWebRtc/java/network/privateness/nesssuite/NativeWebRtcProtocolValidator.java');
const testSource = path.join(here, 'java/network/privateness/nesssuite/NativeWebRtcProtocolValidatorTest.java');

function run(command, args) {
  return spawnSync(command, args, { encoding: 'utf8', maxBuffer: 2 * 1024 * 1024 });
}

test('Production Java SDP/ICE validator compiles and passes its executable regression suite', (t) => {
  const probe = run('javac', ['-version']);
  if (probe.error?.code === 'ENOENT') {
    t.skip('JDK compiler is not installed; Android build environments must provide javac.');
    return;
  }
  assert.equal(probe.status, 0, `javac probe failed: ${probe.stderr}`);

  const tempDir = fs.mkdtempSync(path.join(os.tmpdir(), 'ness-webrtc-validator-'));
  try {
    const compile = run('javac', ['-encoding', 'UTF-8', '-Xlint:all', '-Werror', '-d', tempDir, source, testSource]);
    assert.equal(compile.status, 0, `javac failed:\n${compile.stdout}\n${compile.stderr}`);

    const execution = run('java', ['-cp', tempDir, 'network.privateness.nesssuite.NativeWebRtcProtocolValidatorTest']);
    assert.equal(execution.status, 0, `validator test failed:\n${execution.stdout}\n${execution.stderr}`);
    assert.match(execution.stdout, /\d+ assertions passed/);
  } finally {
    fs.rmSync(tempDir, { recursive: true, force: true });
  }
});
