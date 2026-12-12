import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';
import test from 'node:test';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const serviceWorkerSource = fs.readFileSync(path.join(root, 'static/service-worker.js'), 'utf8');

function createWorkerHarness(options = {}) {
  const listeners = new Map();
  const shown = [];
  const active = [];
  const receipts = [];
  let failuresRemaining = Number(options.failShowNotificationCount || 0);
  const registration = {
    async getNotifications() {
      return active.filter(notification => !notification.closed);
    },
    async showNotification(title, notificationOptions) {
      if (failuresRemaining > 0) {
        failuresRemaining -= 1;
        throw new Error('simulated optional-notification failure');
      }
      if (Number(options.showNotificationDelayMs) > 0) {
        await new Promise(resolve => setTimeout(resolve, Number(options.showNotificationDelayMs)));
      }
      const notification = {
        title,
        ...notificationOptions,
        closed: false,
        close() { this.closed = true; }
      };
      shown.push(notification);
      active.push(notification);
      return undefined;
    }
  };
  class MockMessageChannel {
    constructor() {
      this.port1 = { onmessage: null, close() {} };
      this.port2 = {
        postMessage: data => { if (typeof this.port1.onmessage === 'function') this.port1.onmessage({ data }); },
        close() {}
      };
    }
  }
  const self = {
    registration,
    location: { origin: 'https://ness.example' },
    clients: { matchAll: async () => options.clients || [], openWindow: async () => undefined },
    addEventListener(type, handler) { listeners.set(type, handler); },
    skipWaiting: async () => undefined
  };
  const fetchStub = async (url, init) => {
    receipts.push({ url, body: JSON.parse(init.body) });
    return { ok: true, status: 200 };
  };
  vm.runInNewContext(serviceWorkerSource, { self, URL, Date, Number, String, Object, Promise, MessageChannel: MockMessageChannel, setTimeout, clearTimeout, fetch: fetchStub });

  async function dispatch(type, event) {
    const pending = [];
    const handler = listeners.get(type);
    assert.equal(typeof handler, 'function', `${type} listener must be registered`);
    handler({ ...event, waitUntil(promise) { pending.push(promise); } });
    await Promise.all(pending);
  }

  async function push(payload) {
    await dispatch('push', { data: { json: () => payload } });
  }
  async function message(payload) {
    await dispatch('message', { data: payload });
  }

  return { push, message, shown, receipts, active: () => active.filter(notification => !notification.closed) };
}

test('Voice reminders create fresh notifications, close the prior card and suppress duplicate/stale sequences', async () => {
  const worker = createWorkerHarness();
  const eventId = 'evt_0123456789abcdef0123456789';
  const expiresAt = Math.floor(Date.now() / 1000) + 40;
  const payload = (alertSeq, reminder) => ({
    type: 'incoming_call', event_id: eventId, expires_at: expiresAt,
    alert_seq: alertSeq, reminder
  });

  await worker.push(payload(0, false));
  assert.equal(worker.shown.length, 1);
  assert.equal(worker.active().length, 1);
  assert.match(worker.active()[0].tag, /-0$/);
  assert.deepEqual(Array.from(worker.active()[0].vibrate), [300, 110, 300, 110, 480]);

  await worker.push(payload(1, true));
  assert.equal(worker.shown.length, 2);
  assert.equal(worker.active().length, 1);
  assert.match(worker.active()[0].tag, /-1$/);
  assert.deepEqual(Array.from(worker.active()[0].vibrate), [300, 110, 300, 110, 480]);

  await worker.push(payload(1, true));
  await worker.push(payload(0, false));
  assert.equal(worker.shown.length, 2, 'duplicate and stale sequences must not replay');
  assert.equal(worker.active().length, 1);

  await worker.push(payload(2, true));
  assert.equal(worker.shown.length, 3);
  assert.equal(worker.active().length, 1);
  assert.equal(worker.active()[0].data.alert_seq, 2);
  assert.equal(worker.active()[0].silent, false);
  assert.ok(worker.receipts.some(item => item.body.stage === 'push_received'));
  assert.ok(worker.receipts.some(item => item.body.stage === 'notification_posted'));
  assert.ok(worker.receipts.some(item => item.body.stage === 'duplicate_suppressed'));

  await worker.push(payload(14, true));
  assert.equal(worker.shown.length, 4);
  assert.equal(worker.active().length, 1);
  assert.match(worker.active()[0].tag, /-14$/);
  assert.deepEqual(Array.from(worker.active()[0].vibrate), [300, 110, 300, 110, 480]);
});

test('notification fallback preserves vibration requests when optional actions fail', async () => {
  const worker = createWorkerHarness({ failShowNotificationCount: 1 });
  await worker.push({
    type: 'incoming_call', event_id: 'evt_0123456789abcdef0123456789',
    expires_at: Math.floor(Date.now() / 1000) + 40, alert_seq: 0
  });
  assert.equal(worker.shown.length, 1);
  assert.deepEqual(Array.from(worker.active()[0].vibrate), [300, 110, 300, 110, 480]);
  assert.equal(Object.hasOwn(worker.active()[0], 'actions'), false);
  assert.ok(worker.receipts.some(item => item.body.stage === 'notification_posted'));
});

test('foreground page handoff posts a system alert and a later identical push is deduplicated', async () => {
  const visibleClient = { url: 'https://ness.example/voip', visibilityState: 'visible' };
  const worker = createWorkerHarness({ clients: [visibleClient] });
  const eventId = 'evt_abcdefghijklmnopqrstuvwxyz12';
  const expiresAt = Math.floor(Date.now() / 1000) + 40;

  await worker.message({ type: 'NESS_VOICE_HANDOFF_ALERT', event_id: eventId, expires_at: expiresAt });
  assert.equal(worker.shown.length, 1);
  assert.equal(worker.active().length, 1);
  assert.equal(worker.active()[0].data.event_id, eventId);
  assert.ok(worker.receipts.some(item => item.body.source === 'page_handoff' && item.body.stage === 'handoff_notification_posted'));

  await worker.push({ type: 'incoming_call', event_id: eventId, expires_at: expiresAt, alert_seq: 0 });
  assert.equal(worker.shown.length, 1, 'the original Push must not duplicate an already posted handoff alert');
  assert.equal(worker.active().length, 1);
});


test('visible NESS Voice page suppresses background Push only after foreground ownership is confirmed', async () => {
  const visibleClient = {
    url: 'https://ness.example/voip', visibilityState: 'visible',
    postMessage(message, ports) {
      if (message.type === 'NESS_VOICE_PUSH_WAKE_QUERY') ports[0].postMessage({ handled: true });
    }
  };
  const worker = createWorkerHarness({ clients: [visibleClient] });
  await worker.push({
    type: 'incoming_call', event_id: 'evt_0123456789abcdef0123456789',
    expires_at: Math.floor(Date.now() / 1000) + 35, alert_seq: 0
  });
  assert.equal(worker.shown.length, 0, 'foreground-owned calls must not create a competing OS notification');
  assert.equal(worker.active().length, 0);
  assert.ok(worker.receipts.some(item => item.body.stage === 'foreground_suppressed'));
});

test('visible NESS Voice page that cannot own the invitation keeps the OS Push fallback', async () => {
  const visibleClient = {
    url: 'https://ness.example/voip', visibilityState: 'visible',
    postMessage(message, ports) {
      if (message.type === 'NESS_VOICE_PUSH_WAKE_QUERY') ports[0].postMessage({ handled: false });
    }
  };
  const worker = createWorkerHarness({ clients: [visibleClient] });
  await worker.push({
    type: 'incoming_call', event_id: 'evt_0123456789abcdef0123456789',
    expires_at: Math.floor(Date.now() / 1000) + 35, alert_seq: 0
  });
  assert.equal(worker.shown.length, 1, 'OS alert remains the safe fallback when the page cannot confirm ownership');
  assert.equal(worker.active().length, 1);
  assert.ok(worker.receipts.some(item => item.body.stage === 'notification_posted'));
});

test('foreground ownership message closes an already posted background call notification', async () => {
  const worker = createWorkerHarness();
  const eventId = 'evt_0123456789abcdef0123456789';
  await worker.push({
    type: 'incoming_call', event_id: eventId,
    expires_at: Math.floor(Date.now() / 1000) + 35, alert_seq: 0
  });
  assert.equal(worker.active().length, 1);
  await worker.message({ type: 'NESS_VOICE_FOREGROUND_ACTIVE', event_id: eventId });
  assert.equal(worker.active().length, 0, 'entering the active Voice UI must remove the competing OS notification');
});


test('foreground ownership serializes with an in-flight OS notification post and suppresses later Push', async () => {
  const worker = createWorkerHarness({ showNotificationDelayMs: 35 });
  const eventId = 'evt_foreground_race_0123456789abcdef012345';
  const expiresAt = Math.floor(Date.now() / 1000) + 40;
  const pushPending = worker.push({
    type: 'incoming_call', event_id: eventId, expires_at: expiresAt, alert_seq: 0
  });
  await new Promise(resolve => setTimeout(resolve, 5));
  const foregroundPending = worker.message({
    type: 'NESS_VOICE_FOREGROUND_ACTIVE', event_id: eventId, expires_at: expiresAt
  });
  await Promise.all([pushPending, foregroundPending]);
  assert.equal(worker.active().length, 0,
    'a foreground takeover queued during showNotification must close the notification after the post completes');

  await worker.push({
    type: 'incoming_call', event_id: eventId, expires_at: expiresAt, alert_seq: 1, reminder: true
  });
  assert.equal(worker.active().length, 0, 'further background reminders must remain suppressed while the lease marker is renewed');
  assert.ok(worker.receipts.some(item => item.body.stage === 'foreground_suppressed'));

  await worker.message({ type: 'NESS_VOICE_HANDOFF_ALERT', event_id: eventId, expires_at: expiresAt });
  assert.equal(worker.active().length, 1, 'explicit handoff back to the OS must release foreground suppression');
});

test('NESS SUITE delivery test reports Service Worker presentation receipt', async () => {
  const worker = createWorkerHarness();
  const eventId = 'test_0123456789abcdefghijklmnopqrstuv';
  await worker.push({
    type: 'suite_event', event_id: eventId, service: 'system', event_type: 'test',
    expires_at: Math.floor(Date.now() / 1000) + 240
  });
  assert.equal(worker.shown.length, 1);
  assert.equal(worker.shown[0].title, 'NESS SUITE notification check');
  assert.ok(worker.receipts.some(item => item.url === '/api/notifications/test/receipt' &&
    item.body.event_id === eventId && item.body.stage === 'notification_posted'));
});

test('NESS SUITE delivery test reports presentation failure without swallowing diagnostics', async () => {
  const worker = createWorkerHarness({ failShowNotificationCount: 1 });
  const eventId = 'test_0123456789abcdefghijklmnopqrstuv';
  await worker.push({
    type: 'suite_event', event_id: eventId, service: 'system', event_type: 'test',
    expires_at: Math.floor(Date.now() / 1000) + 240
  });
  assert.equal(worker.shown.length, 0);
  assert.ok(worker.receipts.some(item => item.url === '/api/notifications/test/receipt' &&
    item.body.event_id === eventId && item.body.stage === 'notification_failed'));
});

test('remote NESS Voice background test displays an OS alert and reports a Service Worker receipt', async () => {
  const worker = createWorkerHarness();
  const eventId = 'voip_test_0123456789abcdefghijklmnop';
  await worker.push({
    type: 'voip_test_alert', event_id: eventId,
    expires_at: Math.floor(Date.now() / 1000) + 120
  });
  assert.equal(worker.shown.length, 1);
  assert.equal(worker.shown[0].title, 'NESS SUITE · Background call-alert test');
  assert.equal(worker.active().length, 1);
  assert.equal(worker.active()[0].silent, false);
  assert.deepEqual(Array.from(worker.active()[0].vibrate), [300, 120, 300, 120, 420]);
  assert.ok(worker.receipts.some(item => item.url === '/api/voip/push/test/receipt' &&
    item.body.event_id === eventId && item.body.stage === 'posted'));
});

test('remote NESS Voice background test reports notification presentation failure', async () => {
  const worker = createWorkerHarness({ failShowNotificationCount: 1 });
  const eventId = 'voip_test_0123456789abcdefghijklmnop';
  await worker.push({
    type: 'voip_test_alert', event_id: eventId,
    expires_at: Math.floor(Date.now() / 1000) + 120
  });
  assert.equal(worker.shown.length, 0);
  assert.ok(worker.receipts.some(item => item.url === '/api/voip/push/test/receipt' &&
    item.body.event_id === eventId && item.body.stage === 'failed'));
});
