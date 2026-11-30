import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import vm from 'node:vm';

const source = await readFile(new URL('../static/js/ness-media-engine-authority.js', import.meta.url), 'utf8');
function createAuthority() {
  const window = {};
  vm.runInNewContext(source, { window, Promise, Set, Object, Error });
  return window.NessMediaEngineAuthority;
}
const callA = 'A'.repeat(28);
const callB = 'B'.repeat(28);

test('authority accepts a server-confirmed single engine claim', async () => {
  const authority = createAuthority();
  const result = await authority.acquire(callA, 'web', async () => ({ success: true, engine: 'web', locked: true }));
  assert.equal(result.engine, 'web');
  assert.equal(authority.owns(callA, 'web'), true);
  assert.equal(authority.release(callA, 'web'), true);
  assert.equal(authority.snapshot().active, null);
});

test('concurrent idempotent claim shares the in-flight server operation', async () => {
  const authority = createAuthority();
  let resolveClaim;
  let calls = 0;
  const claimServer = () => {
    calls += 1;
    return new Promise(resolve => { resolveClaim = resolve; });
  };
  const first = authority.acquire(callA, 'web', claimServer);
  const second = authority.acquire(callA, 'web', claimServer);
  await Promise.resolve();
  assert.equal(calls, 1);
  resolveClaim({ success: true, engine: 'web', locked: true });
  await Promise.all([first, second]);
  assert.equal(authority.owns(callA, 'web'), true);
});

test('a second call or second engine cannot race the active owner', async () => {
  const authority = createAuthority();
  await authority.acquire(callA, 'web', async () => ({ success: true, engine: 'web', locked: true }));
  await assert.rejects(authority.acquire(callA, 'native', async () => ({})), /already_owned/);
  await assert.rejects(authority.acquire(callB, 'web', async () => ({})), /already_owned/);
  assert.equal(authority.release(callB, 'web'), false);
  assert.equal(authority.owns(callA, 'web'), true);
});

test('claim is fail-closed when server does not confirm ownership', async () => {
  const authority = createAuthority();
  await assert.rejects(authority.acquire(callA, 'native', async () => ({ success: true, engine: 'web', locked: false })), /not_confirmed/);
  assert.equal(authority.snapshot().active, null);
});

test('invalid call IDs and engine labels are rejected', async () => {
  const authority = createAuthority();
  await assert.rejects(authority.acquire('../bad', 'web', async () => ({})), /invalid/);
  await assert.rejects(authority.acquire(callA, 'browser', async () => ({})), /invalid/);
});

test('ending a call cancels a pending local claim so late server success cannot acquire media', async () => {
  const authority = createAuthority();
  let resolveClaim;
  const request = authority.acquire(callA, 'web', () => new Promise(resolve => { resolveClaim = resolve; }));
  await Promise.resolve();
  assert.equal(authority.release(callA, 'web'), true);
  resolveClaim({ success: true, engine: 'web', locked: true });
  await assert.rejects(request, /superseded/);
  assert.equal(authority.snapshot().active, null);
  assert.equal(authority.snapshot().pending, null);
});
