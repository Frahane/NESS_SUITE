import fs from 'node:fs';
import path from 'node:path';
import process from 'node:process';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const rawOrigin = process.env.NESS_SERVER_ORIGIN;
const appId = process.env.NESS_APP_ID || 'com.privateness.nesssuite.dev';
if (!rawOrigin) throw new Error('Run the native preflight first; NESS_SERVER_ORIGIN is missing.');
const parsed = new URL(rawOrigin);
const origin = `${parsed.protocol}//${parsed.host}`;
if (parsed.protocol !== 'https:' || origin !== rawOrigin || parsed.pathname !== '/' || parsed.search || parsed.hash || parsed.username || parsed.password) {
  throw new Error('Refusing to render a non-canonical trusted origin.');
}
if (!/^[A-Za-z][A-Za-z0-9]*(?:\.[A-Za-z][A-Za-z0-9]*){1,8}$/.test(appId)) {
  throw new Error('Refusing to render an invalid application identifier.');
}

const androidDir = path.join(root, 'android', 'app');
const iosDir = path.join(root, 'ios', 'Config');
fs.mkdirSync(androidDir, { recursive: true });
fs.mkdirSync(iosDir, { recursive: true });

const properties = [
  `NESS_SERVER_ORIGIN=${origin}`,
  `NESS_APP_ID=${appId}`
].join('\n') + '\n';
const androidConfigPath = path.join(androidDir, 'build-config.properties');
fs.writeFileSync(androidConfigPath, properties, { mode: 0o600 });
if (process.platform !== 'win32') fs.chmodSync(androidConfigPath, 0o600);

// The xcconfig values accepted here are validated to prevent build-setting injection.
const xcconfig = [
  `NESS_SERVER_ORIGIN = ${origin}`,
  `PRODUCT_BUNDLE_IDENTIFIER = ${appId}`,
  'IPHONEOS_DEPLOYMENT_TARGET = 15.0',
  'SWIFT_VERSION = 5.9',
  'CODE_SIGN_STYLE = Automatic'
];
if (process.env.NESS_IOS_DEVELOPMENT_TEAM) {
  if (!/^[A-Z0-9]{10}$/.test(process.env.NESS_IOS_DEVELOPMENT_TEAM)) throw new Error('Invalid NESS_IOS_DEVELOPMENT_TEAM.');
  xcconfig.push(`DEVELOPMENT_TEAM = ${process.env.NESS_IOS_DEVELOPMENT_TEAM}`);
}
if (process.env.NESS_IOS_PROVISIONING_PROFILE_SPECIFIER) {
  const profile = process.env.NESS_IOS_PROVISIONING_PROFILE_SPECIFIER;
  if (!/^[A-Za-z0-9 ._()\-]{3,128}$/.test(profile)) throw new Error('Invalid NESS_IOS_PROVISIONING_PROFILE_SPECIFIER.');
  xcconfig.push(`PROVISIONING_PROFILE_SPECIFIER = ${profile}`);
  xcconfig.push('CODE_SIGN_STYLE = Manual');
  xcconfig.push('CODE_SIGN_IDENTITY = Apple Distribution');
}
const iosConfigPath = path.join(iosDir, 'Native.xcconfig');
fs.writeFileSync(iosConfigPath, xcconfig.join('\n') + '\n', { mode: 0o600 });
if (process.platform !== 'win32') fs.chmodSync(iosConfigPath, 0o600);

console.log('[NESS Native config] Android and iOS build settings rendered.');
console.log(`  origin: ${origin}`);
console.log(`  app id: ${appId}`);
console.log('  signing secrets: not written to generated configuration');
