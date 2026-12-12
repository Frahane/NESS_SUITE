/* NESS SUITE root Service Worker.
 * Push messages are wake-up hints only. They never authorize access or prove
 * that a payment, download or other business operation succeeded.
 */
'use strict';
const APP_URL = '/voip';
const SUITE_EVENTS = Object.freeze({
  'tempmail:new_message': { path: '/', title: 'New message received', body: 'Your NESS TempMail inbox has received a new message.', tag: 'ness-tempmail' },
  'burn:drop_accessed': { path: '/burn', title: 'Burn share accessed', body: 'A download was authorized for one of your NESS Burn shares.', tag: 'ness-burn' },
  'pay:payment_received': { path: '/invoice', title: 'Payment confirmed', body: 'A NESS Pay transaction was verified and recorded.', tag: 'ness-pay' },
  'ssh:key_activated': { path: '/ssh-access', title: 'SSH key activated', body: 'Your SSH public key activation was confirmed.', tag: 'ness-ssh' },
  'ssh:license_activated': { path: '/ssh-access', title: 'SSH access updated', body: 'Your NESS SSH access license is active.', tag: 'ness-ssh' },
  'storage:object_created': { path: '/storage', title: 'NESS Storage object created', body: 'A new private object was created in your NESS Storage workspace.', tag: 'ness-storage' },
  'wormhole:license_activated': { path: '/wormhole', title: 'NESS Wormhole access activated', body: 'A paid NESS Wormhole tool license was activated or extended.', tag: 'ness-wormhole' },
  'system:test': { path: '/suite', title: 'NESS SUITE notification check', body: 'This installation received a notification test. Verify the selected sound and vibration.', tag: 'ness-suite-test' }
});
self.addEventListener('install', event => { event.waitUntil(self.skipWaiting()); });
self.addEventListener('activate', event => { event.waitUntil(self.clients.claim()); });
async function reportVoicePushReceipt(eventId, alertSeq, source, stage) {
  try {
    await fetch('/api/voip/push/client-receipt', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      credentials: 'same-origin',
      cache: 'no-store',
      body: JSON.stringify({ event_id: eventId, alert_seq: alertSeq, source, stage })
    });
  } catch (_) {
    // Diagnostics must never prevent the user-facing alert.
  }
}
async function reportSuiteTestReceipt(eventId, stage) {
  try {
    await fetch('/api/notifications/test/receipt', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      credentials: 'same-origin',
      cache: 'no-store',
      body: JSON.stringify({ event_id: eventId, stage })
    });
  } catch (_) {
    // A missing diagnostic receipt must never suppress the actual alert.
  }
}
async function reportVoipTestReceipt(eventId, stage) {
  try {
    await fetch('/api/voip/push/test/receipt', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      credentials: 'same-origin',
      cache: 'no-store',
      body: JSON.stringify({ event_id: eventId, stage })
    });
  } catch (_) {
    // Diagnostic failure must never suppress or delay the notification.
  }
}

async function showVoipBackgroundTest(data) {
  const eventId = String(data.event_id || '');
  const expiry = Number(data.expires_at);
  if (!/^[A-Za-z0-9_-]{20,100}$/.test(eventId) || !Number.isFinite(expiry) ||
      expiry * 1000 <= Date.now() || expiry * 1000 > Date.now() + 5 * 60 * 1000) return false;
  try {
    await self.registration.showNotification('NESS SUITE · Background call-alert test', {
      body: 'This installation received a background call-alert test. No call was placed.',
      icon: '/static/icons/ness-suite-network-mark-128.png',
      badge: '/static/icons/ness-suite-badge.png',
      tag: `ness-voice-background-test-${eventId}`,
      renotify: false,
      silent: false,
      vibrate: [300, 120, 300, 120, 420],
      timestamp: Date.now(),
      data: { kind: 'voip_test', event_id: eventId, expires_at: expiry }
    });
    await reportVoipTestReceipt(eventId, 'posted');
    return true;
  } catch (_) {
    await reportVoipTestReceipt(eventId, 'failed');
    return false;
  }
}

// Serialize display and close operations: a close request that races an
// in-flight showNotification() must run after the post, not before it.
let voiceCallNotificationQueue = Promise.resolve();
const foregroundOwnedCallEvents = new Map();
const FOREGROUND_VOICE_LEASE_MS = 9000;
function withVoiceCallNotificationLock(operation) {
  const pending = voiceCallNotificationQueue.catch(() => undefined).then(operation);
  voiceCallNotificationQueue = pending.catch(() => undefined);
  return pending;
}
function pruneForegroundOwnedCallEvents(now = Date.now()) {
  for (const [id, expiresAt] of foregroundOwnedCallEvents) {
    if (!Number.isFinite(expiresAt) || expiresAt <= now) foregroundOwnedCallEvents.delete(id);
  }
  while (foregroundOwnedCallEvents.size > 128) {
    const oldest = foregroundOwnedCallEvents.keys().next().value;
    foregroundOwnedCallEvents.delete(oldest);
  }
}
function markForegroundOwnedCallEvent(eventId, expiresAt) {
  const id = String(eventId || '');
  if (!/^[A-Za-z0-9_-]{20,100}$/.test(id)) return false;
  const now = Date.now();
  const callExpiry = Number(expiresAt);
  // Mirror the server's nine-second foreground lease, not the full call TTL.
  // Page heartbeats renew this marker every three seconds; a frozen/terminated
  // page therefore cannot suppress fallback Push after the server lease expires.
  const safeExpiry = Math.min(
    Number.isFinite(callExpiry) && callExpiry * 1000 > now ? callExpiry * 1000 : now + FOREGROUND_VOICE_LEASE_MS,
    now + FOREGROUND_VOICE_LEASE_MS
  );
  pruneForegroundOwnedCallEvents();
  foregroundOwnedCallEvents.set(id, safeExpiry);
  return true;
}
function isForegroundOwnedCallEvent(eventId) {
  pruneForegroundOwnedCallEvents();
  const id = String(eventId || '');
  const expiry = foregroundOwnedCallEvents.get(id);
  return Number.isFinite(expiry) && expiry > Date.now();
}
async function closeVoiceCallNotificationsNow(eventId) {
  const id = String(eventId || '');
  if (!/^[A-Za-z0-9_-]{20,100}$/.test(id) || typeof self.registration.getNotifications !== 'function') return 0;
  try {
    const notifications = await self.registration.getNotifications();
    let closed = 0;
    for (const notification of notifications) {
      const data = notification.data || {};
      if (data.kind === 'voice_call' && data.event_id === id) {
        notification.close();
        closed += 1;
      }
    }
    return closed;
  } catch (_) { return 0; }
}
function closeVoiceCallNotifications(eventId, options = {}) {
  return withVoiceCallNotificationLock(async () => {
    const id = String(eventId || '');
    if (options.foregroundOwned === true) markForegroundOwnedCallEvent(id, options.expiresAt);
    return closeVoiceCallNotificationsNow(id);
  });
}

async function askVisibleVoicePageToHandlePush(data) {
  if (typeof MessageChannel !== 'function') return false;
  let windows = [];
  try { windows = await self.clients.matchAll({ type: 'window', includeUncontrolled: true }); }
  catch (_) { return false; }
  for (const client of windows) {
    let url;
    try { url = new URL(client.url); } catch (_) { continue; }
    if (url.origin !== self.location.origin || url.pathname !== APP_URL || client.visibilityState !== 'visible') continue;
    const handled = await new Promise(resolve => {
      let settled = false;
      const finish = value => {
        if (settled) return;
        settled = true;
        try { channel.port1.close(); } catch (_) {}
        resolve(value === true);
      };
      const channel = new MessageChannel();
      const timer = setTimeout(() => finish(false), 2400);
      channel.port1.onmessage = messageEvent => {
        clearTimeout(timer);
        finish(Boolean(messageEvent.data && messageEvent.data.handled));
      };
      try {
        client.postMessage({
          type: 'NESS_VOICE_PUSH_WAKE_QUERY',
          event_id: String(data.event_id || ''),
          expires_at: Number(data.expires_at)
        }, [channel.port2]);
      } catch (_) {
        clearTimeout(timer);
        finish(false);
      }
    });
    if (handled) return true;
  }
  return false;
}

async function showVoiceCallNotificationNow(data, source) {
  const eventId = String(data.event_id || '');
  const expiry = Number(data.expires_at);
  const alertSeq = Number.isSafeInteger(data.alert_seq) ? data.alert_seq : 0;
  const isPush = source === 'push';
  const isReminder = data.reminder === true && alertSeq > 0;
  if (!/^[A-Za-z0-9_-]{20,100}$/.test(eventId) || !Number.isFinite(expiry) ||
      expiry * 1000 <= Date.now() || expiry * 1000 > Date.now() + 60000 ||
      !Number.isSafeInteger(alertSeq) || alertSeq < 0 || alertSeq > 14) return false;

  let existing = [];
  try {
    if (typeof self.registration.getNotifications === 'function') {
      existing = await self.registration.getNotifications();
    }
  } catch (_) { existing = []; }
  const related = existing.filter(notification => {
    const prior = notification.data || {};
    return prior.kind === 'voice_call' && prior.event_id === eventId;
  });
  // A Push provider retry and a foreground-to-background handoff can race.
  // One event/sequence may be posted only once; an older delayed sequence may
  // never replace a newer alert already visible in the notification tray.
  if (related.some(notification => Number((notification.data || {}).alert_seq) >= alertSeq)) {
    await reportVoicePushReceipt(eventId, alertSeq, source,
      isPush ? 'duplicate_suppressed' : 'handoff_received');
    return false;
  }
  for (const notification of related) notification.close();

  const notificationOptions = {
    body: isReminder
      ? 'This call is still waiting. Open NESS Voice to answer or decline.'
      : 'Open NESS Voice to review this invitation.',
    icon: '/static/icons/ness-suite-network-mark-128.png',
    badge: '/static/icons/ness-suite-badge.png',
    tag: `ness-voice-incoming-${eventId}-${alertSeq}`,
    // Every sequence is a fresh OS notification request. The same urgent
    // vibration cadence is requested for the initial alert and every reminder.
    // Sound remains controlled by the browser notification channel; Web Push
    // cannot select a ringtone or override mute, DND or Android cooldown.
    silent: false,
    vibrate: [300, 110, 300, 110, 480],
    renotify: false,
    requireInteraction: true,
    timestamp: Date.now(),
    data: {
      kind: 'voice_call', event_id: eventId, alert_seq: alertSeq,
      expires_at: expiry
    },
    actions: [{ action: 'open', title: 'Open NESS Voice' }, { action: 'dismiss', title: 'Dismiss' }]
  };

  const postedStage = isPush ? 'notification_posted' : 'handoff_notification_posted';
  const failedStage = isPush ? 'notification_failed' : 'handoff_notification_failed';
  const receivedStage = isPush ? 'push_received' : 'handoff_received';
  await reportVoicePushReceipt(eventId, alertSeq, source, receivedStage);
  try {
    await self.registration.showNotification(
      isReminder ? 'NESS Voice — call still waiting' : 'Incoming NESS Voice call',
      notificationOptions
    );
    await reportVoicePushReceipt(eventId, alertSeq, source, postedStage);
    return true;
  } catch (_) {
    // Retry once without optional action/badge decoration, but preserve the
    // vibration request: silently dropping haptics would defeat call alerting.
    const fallback = { ...notificationOptions };
    delete fallback.actions;
    delete fallback.badge;
    fallback.renotify = false;
    try {
      await self.registration.showNotification(
        isReminder ? 'NESS Voice — call still waiting' : 'Incoming NESS Voice call',
        fallback
      );
      await reportVoicePushReceipt(eventId, alertSeq, source, postedStage);
      return true;
    } catch (_) {
      await reportVoicePushReceipt(eventId, alertSeq, source, failedStage);
      return false;
    }
  }
}
function showVoiceCallNotification(data, source) {
  return withVoiceCallNotificationLock(async () => {
    const eventId = String(data && data.event_id || '');
    if (source === 'push' && isForegroundOwnedCallEvent(eventId)) {
      await reportVoicePushReceipt(eventId, Number(data.alert_seq) || 0, 'push', 'foreground_suppressed');
      return false;
    }
    return showVoiceCallNotificationNow(data, source);
  });
}

self.addEventListener('push', event => {
  event.waitUntil((async () => {
    let data;
    try { data = event.data ? event.data.json() : null; } catch (_) { return; }
    if (!data || typeof data !== 'object') return;
    const expiry = Number(data.expires_at);
    if (!Number.isFinite(expiry) || expiry * 1000 <= Date.now()) return;

    if (data.type === 'incoming_call') {
      // A visible NESS Voice page gets first right of presentation. It must
      // confirm that it is the active inbox leader and has fetched this exact
      // invitation; otherwise the OS alert remains the safe fallback.
      const handledInForeground = await askVisibleVoicePageToHandlePush(data);
      if (handledInForeground) {
        await closeVoiceCallNotifications(data.event_id, {
          foregroundOwned: true, expiresAt: data.expires_at
        });
        await reportVoicePushReceipt(String(data.event_id), Number(data.alert_seq) || 0, 'push', 'foreground_suppressed');
        return;
      }
      await showVoiceCallNotification(data, 'push');
      return;
    }

    if (data.type === 'voip_test_alert') {
      await showVoipBackgroundTest(data);
      return;
    }

    if (data.type !== 'suite_event' || typeof data.event_id !== 'string' || !/^[A-Za-z0-9_-]{20,100}$/.test(data.event_id)) return;
    // Do not trust a path/title/body supplied by a remote push payload.
    const rule = SUITE_EVENTS[`${String(data.service || '')}:${String(data.event_type || '')}`];
    if (!rule || expiry * 1000 > Date.now() + 7 * 86400000) return;
    try {
      await self.registration.showNotification(rule.title, {
        body: rule.body,
        icon: '/static/icons/ness-suite-192.png',
        badge: '/static/icons/ness-suite-badge.png',
        tag: `${rule.tag}-${data.event_id}`,
        renotify: false,
        silent: false,
        timestamp: Date.now(),
        data: { kind: 'suite_event', event_id: data.event_id, service: data.service, event_type: data.event_type, expires_at: expiry }
      });
      if (data.service === 'system' && data.event_type === 'test') {
        await reportSuiteTestReceipt(data.event_id, 'notification_posted');
      }
    } catch (_) {
      if (data.service === 'system' && data.event_type === 'test') {
        await reportSuiteTestReceipt(data.event_id, 'notification_failed');
      }
    }
  })());
});

// If a call was already fetched by the visible page when the user locks the
// screen, explicitly transfer that pending invitation to the system notification
// surface before Android freezes the page. A later server Push follows the same
// path above and is deduplicated by event_id + alert_seq.
self.addEventListener('message', event => {
  const data = event.data || {};
  if (data.type === 'NESS_VOICE_FOREGROUND_ACTIVE') {
    event.waitUntil(closeVoiceCallNotifications(data.event_id, {
      foregroundOwned: true, expiresAt: data.expires_at
    }));
    return;
  }
  if (data.type !== 'NESS_VOICE_HANDOFF_ALERT') return;
  event.waitUntil(withVoiceCallNotificationLock(async () => {
    const eventId = String(data.event_id || '');
    // The page is deliberately handing ownership back to the OS notification
    // surface before it freezes. Release the foreground suppression marker first.
    foregroundOwnedCallEvents.delete(eventId);
    await showVoiceCallNotificationNow({
      type: 'incoming_call', event_id: eventId,
      expires_at: data.expires_at, alert_seq: 0, reminder: false
    }, 'page_handoff');
  }));
});

self.addEventListener('notificationclick', event => {
  event.notification.close();
  if (event.action === 'dismiss') return;
  const data = event.notification.data || {};
  if (Number(data.expires_at) * 1000 <= Date.now()) return;
  event.waitUntil((async () => {
    let destination = '/suite';
    if (data.kind === 'voice_call' || data.kind === 'voip_test') destination = APP_URL;
    else if (data.kind === 'suite_event') {
      const rule = SUITE_EVENTS[`${String(data.service || '')}:${String(data.event_type || '')}`];
      if (!rule) return;
      destination = rule.path;
    } else {
      return;
    }

    const target = new URL(destination, self.location.origin);
    const windows = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });

    if (data.kind === 'suite_event') {
      // Never navigate an unrelated existing app window for a service event:
      // it could be an active Voice call or a form with unsaved user data.
      const matchesDestination = pathname => target.pathname === '/'
        ? pathname === '/'
        : pathname === target.pathname || pathname.startsWith(target.pathname + '/');
      for (const client of windows) {
        let clientUrl;
        try { clientUrl = new URL(client.url); } catch (_) { continue; }
        if (clientUrl.origin !== self.location.origin || !matchesDestination(clientUrl.pathname)) continue;
        if ('focus' in client) await client.focus();
        return;
      }
      if (self.clients.openWindow) await self.clients.openWindow(target.href);
      return;
    }

    // Voice invitations may focus an existing page or move an idle same-origin
    // window to NESS Voice. Only post a wake message when the Voice document is
    // already loaded; a newly navigated document performs its own inbox poll.
    const voicePath = APP_URL;
    for (const client of windows) {
      let clientUrl;
      try { clientUrl = new URL(client.url); } catch (_) { continue; }
      if (clientUrl.origin !== self.location.origin) continue;
      const isVoicePage = clientUrl.pathname === voicePath;
      if (!isVoicePage && 'navigate' in client) {
        try { await client.navigate(target.href); } catch (_) { continue; }
      }
      if ('focus' in client) await client.focus();
      if (isVoicePage && data.kind === 'voice_call') client.postMessage({ type: 'NESS_VOICE_WAKE', event_id: data.event_id });
      return;
    }
    if (self.clients.openWindow) await self.clients.openWindow(APP_URL);
  })());
});
