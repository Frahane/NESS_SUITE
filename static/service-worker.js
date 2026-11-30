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
  'system:test': { path: '/suite', title: 'NESS SUITE test alert', body: 'A test alert reached the NESS SUITE notification worker on this device.', tag: 'ness-suite-test' }
});
self.addEventListener('install', event => { event.waitUntil(self.skipWaiting()); });
self.addEventListener('activate', event => { event.waitUntil(self.clients.claim()); });
self.addEventListener('push', event => {
  event.waitUntil((async () => {
    let data;
    try { data = event.data ? event.data.json() : null; } catch (_) { return; }
    if (!data || typeof data !== 'object') return;
    const expiry = Number(data.expires_at);
    if (!Number.isFinite(expiry) || expiry * 1000 <= Date.now()) return;

    if (data.type === 'incoming_call') {
      if (typeof data.event_id !== 'string' || !/^[A-Za-z0-9_-]{20,100}$/.test(data.event_id)) return;
      if (expiry * 1000 > Date.now() + 60000) return;
      await self.registration.showNotification('Incoming NESS Voice call', {
        body: 'Open NESS Voice to review this invitation.',
        icon: '/static/icons/ness-voice-192.png',
        badge: '/static/icons/ness-voice-badge.png',
        tag: `ness-voice-incoming-${data.event_id}`,
        // Ask the platform to use this browser/app notification channel's normal
        // sound policy and vibration. The web platform exposes no hardware-played receipt.
        silent: false,
        vibrate: [450, 160, 450, 900, 450, 160, 450],
        renotify: false, requireInteraction: true, timestamp: Date.now(),
        data: { kind: 'voice_call', event_id: data.event_id, expires_at: expiry },
        actions: [{ action: 'open', title: 'Open NESS Voice' }, { action: 'dismiss', title: 'Dismiss' }]
      });
      return;
    }

    if (data.type !== 'suite_event' || typeof data.event_id !== 'string' || !/^[A-Za-z0-9_-]{20,100}$/.test(data.event_id)) return;
    // Do not trust a path/title/body supplied by a remote push payload.
    const rule = SUITE_EVENTS[`${String(data.service || '')}:${String(data.event_type || '')}`];
    if (!rule || expiry * 1000 > Date.now() + 7 * 86400000) return;
    await self.registration.showNotification(rule.title, {
      body: rule.body,
      icon: '/static/icons/ness-suite-192.png',
      badge: '/static/icons/ness-suite-badge.png',
      tag: `${rule.tag}-${data.event_id}`,
      renotify: false,
      timestamp: Date.now(),
      data: { kind: 'suite_event', event_id: data.event_id, service: data.service, event_type: data.event_type, expires_at: expiry }
    });
  })());
});
self.addEventListener('notificationclick', event => {
  event.notification.close();
  if (event.action === 'dismiss') return;
  const data = event.notification.data || {};
  if (Number(data.expires_at) * 1000 <= Date.now()) return;
  event.waitUntil((async () => {
    let destination = '/suite';
    if (data.kind === 'voice_call') destination = APP_URL;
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
      if (isVoicePage) client.postMessage({ type: 'NESS_VOICE_WAKE', event_id: data.event_id });
      return;
    }
    if (self.clients.openWindow) await self.clients.openWindow(APP_URL);
  })());
});
