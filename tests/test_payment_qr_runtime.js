/* Runtime contract for the local payment QR generator shipped with NESS Suite. */
const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const root = path.resolve(__dirname, '..');
const vendorPath = path.join(root, 'static/vendor/qrcode-1.5.3.min.js');
const htmlPath = path.join(root, 'templates/index.html');
const source = fs.readFileSync(vendorPath, 'utf8');
const html = fs.readFileSync(htmlPath, 'utf8');
const expectedIntegrity = 'sha384-' + crypto.createHash('sha384').update(fs.readFileSync(vendorPath)).digest('base64');
assert.ok(html.includes(`integrity="${expectedIntegrity}"`), 'QR vendor SRI must match shipped bytes');

const sandbox = {};
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext(source, sandbox, { filename: 'qrcode-1.5.3.min.js' });
assert.equal(typeof sandbox.QRCode, 'object');
assert.equal(typeof sandbox.QRCode.toString, 'function');
assert.equal(typeof sandbox.QRCode.toCanvas, 'function');

(async () => {
  const address = '2FJrE3eFnKoTKSSpSZyTCyLjwfdDYRn9nor';
  const svg = await sandbox.QRCode.toString(address, {
    type: 'svg', width: 280, margin: 4,
    color: { dark: '#0A0A0A', light: '#FFFFFF' },
    errorCorrectionLevel: 'H'
  });
  assert.match(svg, /^<svg\s+xmlns="http:\/\/www\.w3\.org\/2000\/svg"/);
  assert.match(svg, /<path\s/);
  assert.match(svg, /viewBox="0 0 \d+ \d+"/);
  assert.doesNotMatch(svg, /<script|<foreignObject|href=/i);
  const matrix = sandbox.QRCode.create(address, { errorCorrectionLevel: 'H' });
  assert.ok(matrix.modules.size > 0, 'QR matrix must contain a usable module grid');
  console.log('PASS payment QR runtime: local SVG, matrix and SRI');
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
