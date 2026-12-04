#!/usr/bin/env node
/** Prevents a release from being called runtime-qualified without device evidence. */
import fs from 'node:fs';
import path from 'node:path';
import process from 'node:process';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { validateDeviceQualificationMatrix, verifyDeviceQualificationEvidence } from './lib/native-release-core.mjs';

export function main(argv = process.argv.slice(2)) {
  if (argv.length !== 1 || argv[0] === '--help' || argv[0] === '-h') {
    console.log('Usage: node native/scripts/validate-device-qualification.mjs <completed-device-matrix.json>');
    return argv.length === 1 ? 0 : 2;
  }
  const matrixPath = path.resolve(process.cwd(), argv[0]);
  let matrix;
  try { matrix = JSON.parse(fs.readFileSync(matrixPath, 'utf8')); }
  catch {
    console.error('[NESS Device Qualification] BLOCKED — MATRIX_READ_OR_JSON_INVALID');
    return 2;
  }
  const structural = validateDeviceQualificationMatrix(matrix);
  const evidence = verifyDeviceQualificationEvidence(matrix, matrixPath);
  const errors = [...structural.errors, ...evidence.errors];
  const ok = structural.ok && evidence.ok;
  console.log(`[NESS Device Qualification] ${ok ? 'QUALIFIED' : 'BLOCKED'}`);
  console.log(`  required scenarios: ${structural.passedRequiredScenarios}/${structural.requiredScenarios} passed`);
  console.log(`  evidence files verified: ${evidence.verifiedEvidenceFiles}`);
  for (const code of errors) console.log(`  BLOCKED ${code}`);
  return ok ? 0 : 3;
}

if (process.argv[1] && import.meta.url === pathToFileURL(path.resolve(process.argv[1])).href) {
  process.exitCode = main();
}
