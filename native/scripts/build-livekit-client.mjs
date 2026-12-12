import { createHash } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { mkdtemp, readFile, readdir, copyFile, mkdir, writeFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const scriptDir = dirname(fileURLToPath(import.meta.url));
const nativeDir = resolve(scriptDir, '..');
const projectRoot = resolve(nativeDir, '..');
const packageJson = JSON.parse(await readFile(resolve(nativeDir, 'package.json'), 'utf8'));
const expectedVersion = '2.26.2';
if (packageJson.nessSuite?.sfuBrowserSdkVersion !== expectedVersion) {
  throw new Error(`livekit-client must be pinned exactly to ${expectedVersion}`);
}

// The upstream npm package already publishes a self-contained UMD browser build.
// Fetch the exact package tarball instead of introducing a second bundler and an
// unpinned transitive build graph. Runtime pages never load a CDN.
const workDir = await mkdtemp(resolve(tmpdir(), 'ness-livekit-sdk-'));
try {
  execFileSync('npm', ['pack', `livekit-client@${expectedVersion}`, '--pack-destination', workDir], {
    cwd: nativeDir,
    stdio: 'inherit',
    timeout: 120_000,
    windowsHide: true,
  });
  const tarballs = (await readdir(workDir)).filter((name) => name.endsWith('.tgz'));
  if (tarballs.length !== 1) throw new Error('npm pack did not return exactly one SDK tarball');
  const extractDir = resolve(workDir, 'extract');
  await mkdir(extractDir, { recursive: true });
  execFileSync('tar', ['-xzf', resolve(workDir, tarballs[0]), '-C', extractDir], {
    stdio: 'inherit', timeout: 30_000, windowsHide: true,
  });
  const packageDir = resolve(extractDir, 'package');
  const metadata = JSON.parse(await readFile(resolve(packageDir, 'package.json'), 'utf8'));
  if (metadata.name !== 'livekit-client' || metadata.version !== expectedVersion) {
    throw new Error('The downloaded LiveKit package metadata does not match the pinned version');
  }
  const upstreamBundle = resolve(packageDir, 'dist', 'livekit-client.umd.js');
  const output = resolve(projectRoot, 'static/vendor/livekit-client-2.26.2.umd.js');
  const outputDir = dirname(output);
  await mkdir(outputDir, { recursive: true });
  const bundle = await readFile(upstreamBundle);
  if (bundle.length < 100_000 || bundle.length > 5_000_000) {
    throw new Error(`LiveKit bundle size is outside the reviewed bounds (${bundle.length} bytes)`);
  }
  await writeFile(output, bundle, { mode: 0o644 });
  const licenseSource = resolve(packageDir, 'LICENSE');
  await copyFile(licenseSource, resolve(outputDir, 'LICENSE-livekit-client-2.26.2.txt'));
  const digest = createHash('sha256').update(bundle).digest('hex');
  await writeFile(resolve(outputDir, 'livekit-client-2.26.2.umd.js.sha256'),
    `${digest}  livekit-client-2.26.2.umd.js\n`, { mode: 0o644 });
  process.stdout.write(`${JSON.stringify({
    package: 'livekit-client', version: expectedVersion, bytes: bundle.length,
    sha256: digest, output: 'static/vendor/livekit-client-2.26.2.umd.js',
    global: 'LivekitClient', source: 'official npm package UMD build',
  }, null, 2)}\n`);
} finally {
  await rm(workDir, { recursive: true, force: true });
}
