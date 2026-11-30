/* Shared NESS SUITE install, Push and storage-persistence controls. */
(function () {
  'use strict';
  if (window.__NESS_SUITE_RUNTIME__) return;
  window.__NESS_SUITE_RUNTIME__ = true;

  var deferredInstallPrompt = null;
  var pwaInstallationConfirmed = false;
  var SERVICE_OPTIONS = [
    { id: 'tempmail', label: 'NESS TempMail', event: 'New message received', description: 'When a new email is stored in a mailbox linked to this device.' },
    { id: 'burn', label: 'NESS Burn', event: 'Share accessed', description: 'When a recipient claims a download from one of your Burn shares.' },
    { id: 'pay', label: 'NESS Pay', event: 'Payment confirmed', description: 'When an invoice payment is verified on-chain and committed as paid.' },
    { id: 'ssh', label: 'SSH Access', event: 'Access activated', description: 'When an SSH key activation or paid access license is committed.' },
    { id: 'storage', label: 'NESS Storage', event: 'Private object created', description: 'When a new private storage object is committed to your workspace.' },
    { id: 'wormhole', label: 'NESS Wormhole', event: 'Tool access activated', description: 'When a paid Wormhole tool license is activated or extended.' }
  ];
  var registrationPromise = null;
  var pushState = { active: false, endpoint: null, services: [], busy: false,
    config: null, configAt: 0, configSupported: false, nativeShell: false,
    nativeSuiteSupported: false, nativeSuiteRegistered: false, browserSupported: false };

  function deviceId() {
    try {
      var id = localStorage.getItem('ness-device-id') || localStorage.getItem('ness_device_id') || localStorage.getItem('ness-tempmail-device');
      if (!id || !/^[A-Za-z0-9_-]{16,64}$/.test(id)) {
        var bytes = new Uint8Array(24);
        if (!window.crypto || !crypto.getRandomValues) throw new Error('Secure random generation is unavailable.');
        crypto.getRandomValues(bytes);
        id = Array.prototype.map.call(bytes, function (b) { return b.toString(16).padStart(2, '0'); }).join('');
      }
      localStorage.setItem('ness-device-id', id);
      localStorage.setItem('ness_device_id', id);
      localStorage.setItem('ness-tempmail-device', id);
      return id;
    } catch (err) { throw new Error('NESS SUITE cannot access persistent browser storage. Enable site storage and reload.'); }
  }

  function b64urlToBytes(value) {
    var normalized = String(value || '').replace(/-/g, '+').replace(/_/g, '/');
    normalized += '='.repeat((4 - normalized.length % 4) % 4);
    var raw = atob(normalized);
    var out = new Uint8Array(raw.length);
    for (var i = 0; i < raw.length; i += 1) out[i] = raw.charCodeAt(i);
    return out;
  }

  function ensureServiceWorker() {
    if (!window.isSecureContext || !('serviceWorker' in navigator)) {
      return Promise.reject(new Error('Push notifications require HTTPS and a browser with Service Worker support.'));
    }
    if (!registrationPromise) {
      registrationPromise = navigator.serviceWorker.register('/service-worker.js', { scope: '/', updateViaCache: 'none' })
        .then(function (registration) {
          return registration.update().catch(function () {}).then(function () { return registration; });
        })
        .catch(function (error) { registrationPromise = null; throw error; });
    }
    return registrationPromise;
  }

  // All shared runtime UI styles are loaded from a same-origin stylesheet.
  // Do not inject <style> blocks: the strict /voip CSP intentionally blocks inline CSS.

  function createPanel() {
    if (document.getElementById('ness-suite-settings')) return;
    var panel = document.createElement('div');
    panel.id = 'ness-suite-settings';
    panel.className = 'ness-suite-panel';
    panel.setAttribute('role', 'dialog');
    panel.setAttribute('aria-modal', 'true');
    panel.setAttribute('aria-labelledby', 'ness-suite-settings-title');
    var serviceHtml = SERVICE_OPTIONS.map(function (item) {
      return '<label class="ness-suite-check" data-service="' + item.id + '">' +
        '<input type="checkbox" value="' + item.id + '">' +
        '<span class="ness-suite-check-copy"><strong>' + item.label + '</strong>' +
        '<small>' + item.event + '</small><span class="ness-suite-check-description">' + item.description + '</span></span></label>';
    }).join('');
    panel.innerHTML = '<section class="ness-suite-dialog">' +
      '<div class="ness-suite-dialog-head"><div><p class="ness-suite-dialog-kicker">DEVICE CONTROL CENTER</p><h2 id="ness-suite-settings-title">Notifications &amp; local data</h2></div><button type="button" class="ness-suite-dialog-close" id="ness-suite-close" aria-label="Close device settings">×</button></div>' +
      '<p>Choose which NESS services may send general activity alerts to this device. Alert text is generic: it never contains message contents, payment amounts, document names, private keys or access tokens. NESS Voice call alerts are configured separately in NESS Voice.</p>' +
      '<div class="ness-suite-notice" id="ness-suite-push-scope"><strong>Delivery scope</strong><span>Service alerts use Web Push in supported HTTPS browsers and installed PWAs. Delivery depends on browser support, OS permission and network availability.</span></div>' +
      '<div class="ness-suite-notice" id="ness-suite-native-push-notice" hidden><strong id="ness-suite-native-push-title">Native service notifications</strong><span id="ness-suite-native-push-scope">Native service alerts use the platform push provider and remain independent from NESS Voice call alerts.</span></div>' +
      '<div class="ness-suite-checks" id="ness-suite-checks">' + serviceHtml + '</div>' +
      '<div class="ness-suite-actions">' +
      '<button type="button" id="ness-suite-push-enable" disabled>Enable selected alerts</button>' +
      '<button type="button" class="secondary" id="ness-suite-push-update" hidden>Apply changes</button>' +
      '<button type="button" class="secondary" id="ness-suite-push-disable" hidden>Disable service alerts</button>' +
      '<button type="button" class="secondary" id="ness-suite-push-test" hidden disabled>Send test alert</button>' +
      '</div>' +
      '<p id="ness-suite-push-status" class="ness-suite-status" role="status" aria-live="polite">Checking service-alert availability…</p>' +
      '<p class="ness-suite-footnote" id="ness-suite-push-test-footnote">A test alert checks the Web Push route to this browser subscription. It does not prove that the operating system displayed a banner or played a sound.</p>' +
      '<hr class="ness-suite-divider">' +
      '<h3 class="ness-suite-section-title"><svg viewBox="0 0 24 24" aria-hidden="true" preserveAspectRatio="xMidYMid meet"><rect x="4" y="4" width="16" height="16" rx="3"/><path d="M8 9h8M8 13h8M8 17h4"/></svg>Protect local data</h3>' +
      '<p id="ness-suite-storage-status">Checking browser storage persistence…</p>' +
      '<p id="ness-suite-context-status" class="ness-suite-footnote">Checking this application storage context…</p>' +
      '<div class="ness-suite-actions"><button type="button" class="secondary" id="ness-suite-storage-persist">Request persistent storage</button></div>' +
      '<p class="ness-suite-footnote">Persistent storage reduces automatic browser eviction risk. It is not a backup and cannot restore data after site data is cleared or a different browser profile is used.</p>' +
      '</section>';
    document.body.appendChild(panel);
    panel.addEventListener('click', function (event) { if (event.target === panel) closePanel(); });
    document.getElementById('ness-suite-close').addEventListener('click', closePanel);
    document.addEventListener('keydown', function (event) {
      if (!panel.classList.contains('open')) return;
      if (event.key === 'Escape') { event.preventDefault(); closePanel(); return; }
      if (event.key !== 'Tab') return;
      var focusable = Array.prototype.slice.call(panel.querySelectorAll('button:not([disabled]), input:not([disabled]), a[href], [tabindex]:not([tabindex="-1"])'))
        .filter(function (node) { return !node.hidden && node.getClientRects().length > 0; });
      if (!focusable.length) { event.preventDefault(); return; }
      var first = focusable[0], last = focusable[focusable.length - 1];
      if (event.shiftKey && (document.activeElement === first || !panel.contains(document.activeElement))) { event.preventDefault(); last.focus(); }
      else if (!event.shiftKey && (document.activeElement === last || !panel.contains(document.activeElement))) { event.preventDefault(); first.focus(); }
    });
    document.getElementById('ness-suite-push-enable').addEventListener('click', enablePush);
    document.getElementById('ness-suite-push-update').addEventListener('click', updatePushPreferences);
    document.getElementById('ness-suite-push-disable').addEventListener('click', disablePush);
    document.getElementById('ness-suite-push-test').addEventListener('click', sendTestPush);
    document.querySelectorAll('#ness-suite-checks input[type="checkbox"]').forEach(function (node) {
      node.addEventListener('change', function () {
        var label = node.closest('.ness-suite-check');
        if (label) label.classList.toggle('is-selected', node.checked);
        refreshPushActionVisibility();
      });
    });
    document.getElementById('ness-suite-storage-persist').addEventListener('click', protectStorage);
    refreshStorageStatus();
    refreshContextStatus();
  }

  function refreshContextStatus() {
    var status = document.getElementById('ness-suite-context-status');
    if (!status) return;
    try {
      var id = deviceId();
      var vault = null;
      try { vault = JSON.parse(localStorage.getItem('ness_vault_meta_v1') || 'null'); } catch (_) {}
      var mode = vault && vault.mode ? String(vault.mode) : 'not initialized in this storage context';
      var installed = window.matchMedia && window.matchMedia('(display-mode: standalone)').matches;
      status.textContent = 'Origin: ' + location.origin + ' · Display: ' + (installed ? 'installed app' : 'browser') + ' · Device ID: ' + id.slice(0, 6) + '…' + id.slice(-4) + ' · Local vault: ' + mode + '. The same origin/profile shares local storage; another browser profile or isolated web-app container does not.';
    } catch (error) { status.textContent = error.message || 'Storage context diagnostics unavailable.'; }
  }

  window.NESS_SUITE_REPORT_STORAGE_ISSUE = function (service, message) {
    // Prevent a fresh vault in an isolated storage container from overwriting
    // another service's still-present but currently inaccessible ciphertext.
    window.__NESS_SUITE_VAULT_ORPHANED = true;
    var id = 'ness-suite-storage-warning';
    var existing = document.getElementById(id);
    if (!existing) {
      existing = document.createElement('aside');
      existing.id = id;
      existing.setAttribute('role', 'alert');
      existing.className = 'ness-suite-storage-warning';
      document.body.appendChild(existing);
    }
    var text = document.createElement('p');
    text.className = 'ness-suite-storage-warning-message';
    text.textContent = String(service || 'NESS SUITE') + ': ' + String(message || 'Encrypted local data could not be unlocked. Do not clear this site’s storage. Return to the original browser profile or restore a verified backup.');
    existing.appendChild(text);
  };

  function detectOrphanedEncryptedVaultData() {
    // Run before DOMContentLoaded/product boot handlers. If this origin/profile
    // contains encrypted user records but not their NessVault metadata, block
    // all service writers before any page can initialize a replacement vault.
    try {
      var rawVaultMeta = localStorage.getItem('ness_vault_meta_v1');
      if (rawVaultMeta !== null) {
        var parsedVaultMeta = null;
        try { parsedVaultMeta = JSON.parse(rawVaultMeta); } catch (_) { parsedVaultMeta = null; }
        var validVaultMeta = false;
        try {
          validVaultMeta = !!(parsedVaultMeta && parsedVaultMeta.v === 1 &&
            (parsedVaultMeta.mode === 'device' || parsedVaultMeta.mode === 'passphrase') &&
            typeof parsedVaultMeta.salt === 'string' && parsedVaultMeta.wrapped &&
            typeof parsedVaultMeta.wrapped.iv === 'string' && typeof parsedVaultMeta.wrapped.ct === 'string' &&
            b64urlToBytes(parsedVaultMeta.salt).byteLength === 16 &&
            b64urlToBytes(parsedVaultMeta.wrapped.iv).byteLength === 12 &&
            b64urlToBytes(parsedVaultMeta.wrapped.ct).byteLength >= 32);
        } catch (_) { validVaultMeta = false; }
        if (!validVaultMeta) {
          window.NESS_SUITE_REPORT_STORAGE_ISSUE(
            'NESS SUITE storage protection',
            'The shared NESS Vault metadata is malformed or unsupported. Automatic encrypted writes are paused; no replacement vault will be created. Preserve this browser profile and restore the original vault metadata or a verified backup.'
          );
          return;
        }
        return;
      }
      var knownKeys = {
        'ness-tempmail-session': true,
        'ness_burn_draft_v1': true,
        'ness_burn_active_v1': true,
        'ness_burn_library_v1': true,
        'ness_pay_links_v2': true,
        'ness_stg_draft_v1': true
      };
      var orphanKey = null;
      for (var i = 0; i < localStorage.length; i += 1) {
        var key = localStorage.key(i);
        if (!knownKeys[key] && !(key && key.indexOf('ness-inv-manage-v2-') === 0)) continue;
        try {
          var record = JSON.parse(localStorage.getItem(key) || 'null');
          if (record && record.enc === true && typeof record.sealed === 'string' && record.sealed.length > 0) {
            orphanKey = key;
            break;
          }
        } catch (_) {
          // Malformed content is not treated as a valid vault envelope; the
          // product-specific restore path will report its own parsing failure.
        }
      }
      if (orphanKey) {
        window.NESS_SUITE_REPORT_STORAGE_ISSUE(
          'NESS SUITE storage protection',
          'Encrypted local data was found, but the matching NessVault metadata is missing in this browser context. All automatic writes to encrypted service records are paused to prevent a replacement vault from overwriting recoverable data. Return to the original browser profile or restore a verified vault backup. Do not clear site data.'
        );
      }
    } catch (error) {
      // A storage-access exception must not trigger a new vault or delete data.
      window.__NESS_SUITE_VAULT_ORPHANED = true;
      console.error('[NESS SUITE] Local storage preflight failed; encrypted writes are blocked.');
    }
  }

  detectOrphanedEncryptedVaultData();

  function openPanel() {
    settingsReturnFocus = document.activeElement;
    createPanel();
    var panel = document.getElementById('ness-suite-settings');
    panel.classList.add('open');
    var close = document.getElementById('ness-suite-close');
    if (close) close.focus();
    refreshPushStatus().catch(function (error) { setStatus(error.message); });
  }
  var settingsReturnFocus = null;
  function closePanel() {
    var panel = document.getElementById('ness-suite-settings');
    if (panel) panel.classList.remove('open');
    if (settingsReturnFocus && typeof settingsReturnFocus.focus === 'function') { try { settingsReturnFocus.focus(); } catch (_) {} }
    settingsReturnFocus = null;
  }
  function setStatus(message) {
    var element = document.getElementById('ness-suite-push-status');
    if (element) element.textContent = String(message || '');
  }
  function selectedServices() {
    return Array.prototype.slice.call(document.querySelectorAll('#ness-suite-checks input[type="checkbox"]:checked')).map(function (node) { return node.value; });
  }
  function authHeaders() { return { 'Content-Type': 'application/json', 'X-Device-Id': deviceId(), 'X-Requested-With': 'XMLHttpRequest' }; }

  function sortedServices(values) {
    return (Array.isArray(values) ? values.slice() : []).map(String).sort();
  }
  function sameServices(left, right) {
    var a = sortedServices(left), b = sortedServices(right);
    return a.length === b.length && a.every(function (value, index) { return value === b[index]; });
  }
  function isNativeShellContext() {
    return !!((window.NessSuiteNativeHost && typeof window.NessSuiteNativeHost.postMessage === 'function') ||
      (window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.nessSuiteNativeHost &&
       typeof window.webkit.messageHandlers.nessSuiteNativeHost.postMessage === 'function'));
  }
  function setServiceControlsDisabled(disabled) {
    document.querySelectorAll('#ness-suite-checks input[type="checkbox"]').forEach(function (node) {
      node.disabled = Boolean(disabled || pushState.busy);
    });
  }
  function isNativeSuiteMode() {
    return pushState.nativeShell && pushState.nativeSuiteSupported;
  }
  function pushControlsBlocked() {
    if (isNativeSuiteMode()) return false;
    return pushState.nativeShell || !pushState.browserSupported || !pushState.configSupported;
  }
  function refreshPushActionVisibility() {
    var enable = document.getElementById('ness-suite-push-enable');
    var update = document.getElementById('ness-suite-push-update');
    var disable = document.getElementById('ness-suite-push-disable');
    var test = document.getElementById('ness-suite-push-test');
    if (!enable || !update || !disable || !test) return;
    var nativeMode = isNativeSuiteMode();
    var blocked = pushControlsBlocked();
    var selected = selectedServices();
    enable.hidden = pushState.active;
    disable.hidden = !pushState.active;
    update.hidden = !pushState.active || !selected.length || sameServices(selected, pushState.services);
    test.hidden = nativeMode || !pushState.active;
    enable.disabled = pushState.busy || blocked || !selected.length || (!nativeMode && 'Notification' in window && Notification.permission === 'denied');
    update.disabled = pushState.busy || blocked;
    disable.disabled = pushState.busy || blocked;
    test.disabled = pushState.busy || blocked || nativeMode || !('Notification' in window) || Notification.permission !== 'granted';
    setServiceControlsDisabled(blocked || pushState.busy);
    var testFootnote = document.getElementById('ness-suite-push-test-footnote');
    if (testFootnote) testFootnote.hidden = nativeMode;
  }
  function setPushBusy(busy) {
    pushState.busy = Boolean(busy);
    refreshPushActionVisibility();
    ['ness-suite-push-enable', 'ness-suite-push-update', 'ness-suite-push-disable', 'ness-suite-push-test'].forEach(function (id) {
      var button = document.getElementById(id);
      if (button) button.disabled = pushState.busy || button.disabled;
    });
    setServiceControlsDisabled(pushControlsBlocked() || pushState.busy);
  }
  function applyPushStatus(active, endpoint, services) {
    pushState.active = Boolean(active);
    pushState.endpoint = endpoint || null;
    pushState.services = sortedServices(services);
    var selected = pushState.services;
    document.querySelectorAll('#ness-suite-checks input[type="checkbox"]').forEach(function (node) {
      node.checked = selected.indexOf(node.value) !== -1;
      var label = node.closest('.ness-suite-check');
      if (label) label.classList.toggle('is-selected', node.checked);
    });
    refreshPushActionVisibility();
  }
  async function loadPushConfig(force) {
    if (!force && pushState.config && Date.now() - pushState.configAt < 120000) return pushState.config;
    var response = await fetch('/api/notifications/config', { cache: 'no-store', credentials: 'same-origin' });
    var config = await response.json();
    if (!response.ok || !config || config.success !== true) throw new Error(config && config.error || 'Could not read service-alert configuration.');
    pushState.config = config;
    pushState.configAt = Date.now();
    pushState.configSupported = config.supported === true && typeof config.public_key === 'string' && config.public_key.length > 0;
    return config;
  }
  async function refreshPushStatus() {
    var status = document.getElementById('ness-suite-push-status');
    if (!status) return;
    var nativeNotice = document.getElementById('ness-suite-native-push-notice');
    var scopeNotice = document.getElementById('ness-suite-push-scope');
    pushState.nativeShell = isNativeShellContext();
    if (nativeNotice) nativeNotice.hidden = !pushState.nativeShell;
    if (scopeNotice) scopeNotice.hidden = pushState.nativeShell;
    if (pushState.nativeShell) {
      pushState.browserSupported = false;
      pushState.configSupported = false;
      pushState.nativeSuiteSupported = false;
      pushState.nativeSuiteRegistered = false;
      applyPushStatus(false, null, []);
      setPushBusy(false);
      try {
        var nativeBridge = window.NessSuiteNativeBridge;
        if (!nativeBridge || typeof nativeBridge.getNativeSuiteNotificationPreferences !== 'function' ||
            typeof nativeBridge.setNativeSuiteNotificationPreferences !== 'function') {
          setServiceControlsDisabled(true);
          setStatus('This native app build does not expose the secure NESS SUITE notification-settings bridge. Update the native app before changing service consent.');
          return;
        }
        var nativePlatform = String(nativeBridge.platform || '').toLowerCase();
        if (nativePlatform !== 'android' && nativePlatform !== 'ios') {
          setServiceControlsDisabled(true);
          setStatus('The native service-notification platform is not recognized. Product consent remains unavailable.');
          return;
        }
        var isIOS = nativePlatform === 'ios';
        var platformLabel = isIOS ? 'iOS' : 'Android';
        var providerLabel = isIOS ? 'APNs' : 'FCM';
        var configFlag = isIOS ? 'native_ios_service_notifications' : 'native_android_service_notifications';
        var nativeConfig = await loadPushConfig(true);
        if (nativeConfig[configFlag] !== true) {
          setServiceControlsDisabled(true);
          setStatus(platformLabel + ' native service-alert transport is not configured by the operator. No product consent can be enabled yet. NESS Voice call alerts remain separate.');
          return;
        }
        var nativePrefs = await nativeBridge.getNativeSuiteNotificationPreferences();
        if (!nativePrefs || nativePrefs.platform !== nativePlatform || nativePrefs.supported !== true) {
          setServiceControlsDisabled(true);
          setStatus('Native service notifications are not supported by this ' + platformLabel + ' app build. NESS Voice call alerts remain separate.');
          return;
        }
        if (nativePrefs.paired !== true) {
          setServiceControlsDisabled(true);
          setStatus('Pair this ' + platformLabel + ' installation with its NESS device identity before enabling product notifications. No product is preselected.');
          return;
        }
        pushState.nativeSuiteSupported = true;
        pushState.nativeSuiteRegistered = nativePrefs.registered === true;
        var nativeServices = Array.isArray(nativePrefs.services) ? nativePrefs.services : [];
        applyPushStatus(nativePrefs.consented === true && nativeServices.length > 0, null, nativeServices);
        var nativeTitle = document.getElementById('ness-suite-native-push-title');
        if (nativeTitle) nativeTitle.textContent = platformLabel + ' native service notifications';
        var nativeScope = document.getElementById('ness-suite-native-push-scope');
        if (nativeScope) nativeScope.textContent = 'Native ' + platformLabel + ' ' + providerLabel + ' delivery. Product consent is managed independently from NESS Voice call alerts. ' +
          (isIOS ? 'iOS uses ordinary alert notifications; PushKit remains reserved for genuine NESS Voice calls. Provider acceptance does not prove that iOS displayed the alert.' :
            'Each selected product has its own Android notification channel. FCM acceptance does not prove that Android displayed the notification.');
        if (nativePrefs.permissionRequired === true) {
          setStatus('Your selected product consent is saved, but ' + platformLabel + ' notification permission is not currently available. Enable NESS SUITE notifications in ' + (isIOS ? 'iOS Settings' : 'Android system settings') + ', then reopen Device settings.');
        } else if (nativePrefs.state === 'revocation_pending') {
          setStatus('Your changes are saved locally. The previous server registration is being revoked before the new service selection is registered.');
        } else if (nativePrefs.state === 'registered' && nativePrefs.consented === true) {
          setStatus(platformLabel + ' native service alerts are registered for: ' + sortedServices(nativeServices).join(', ') + '. Manage notification permissions in ' + (isIOS ? 'iOS Settings' : 'Android notification settings') + '.');
        } else if (nativePrefs.state === 'error') {
          setStatus('Your product consent is saved, but native registration failed. Check network access and operator ' + providerLabel + ' configuration, then reopen Device settings to retry.');
        } else if (nativePrefs.consented === true) {
          setStatus('Your product selection is saved. ' + platformLabel + ' native registration is pending; alerts are not active until the server confirms registration.');
        } else {
          setStatus('Select one or more products, then enable native service alerts. No product is preselected.');
        }
      } catch (error) {
        pushState.nativeSuiteSupported = false;
        setServiceControlsDisabled(true);
        setStatus('Could not load native service-notification settings. NESS Voice call alerts remain separate.');
      }
      refreshPushActionVisibility();
      return;
    }
    pushState.browserSupported = Boolean(window.isSecureContext && 'Notification' in window && 'PushManager' in window && 'serviceWorker' in navigator);
    if (!pushState.browserSupported) {
      pushState.configSupported = false;
      applyPushStatus(false, null, []);
      setServiceControlsDisabled(true);
      setStatus('This browser context does not support Web Push. Use a supported HTTPS browser or installed PWA for TempMail, Burn, Pay, SSH, Storage and Wormhole activity alerts.');
      return;
    }
    try {
      var config = await loadPushConfig(true);
      var registration = await ensureServiceWorker();
      var subscription = await registration.pushManager.getSubscription();
      if (!subscription) {
        applyPushStatus(false, null, []);
        setStatus(!pushState.configSupported
          ? 'The NESS operator has not configured the Web Push delivery service. No browser permission will be requested.'
          : (('Notification' in window && Notification.permission === 'denied')
            ? 'Notifications are blocked in browser site settings. Allow them for this site, then reopen Device settings.'
            : 'Service alerts are off. Select one or more services, then enable alerts. The permission prompt appears only after that action.'));
        refreshPushActionVisibility();
        return;
      }
      var response = await fetch('/api/notifications/status', {
        method: 'POST', headers: authHeaders(), credentials: 'same-origin',
        body: JSON.stringify({ endpoint: subscription.endpoint }), cache: 'no-store'
      });
      var data = await response.json();
      if (!response.ok || !data.success) throw new Error(data.error || 'Could not read notification settings.');
      var current = Array.isArray(data.services) ? data.services : [];
      var active = data.endpoint_registered === true && current.length > 0;
      applyPushStatus(active, subscription.endpoint, current);
      if (!pushState.configSupported || !data.transport_configured) {
        setStatus(active
          ? 'This device has saved service preferences, but the operator delivery transport is unavailable. Preferences are preserved; new alerts cannot currently be dispatched.'
          : 'Web Push is not configured by the NESS operator. The permission prompt will not be requested.');
        refreshPushActionVisibility();
        return;
      }
      setStatus(active
        ? (('Notification' in window && Notification.permission === 'denied')
          ? 'Service preferences are saved, but this browser has blocked notification display. Re-enable notifications in site settings before testing.'
          : 'Service alerts are active for: ' + sortedServices(current).join(', ') + '. Use “Send test alert” to verify this browser route.')
        : (('Notification' in window && Notification.permission === 'denied')
          ? 'Notifications are blocked in browser site settings. Allow them for this site, then reopen Device settings.'
          : 'A browser subscription exists, but no NESS service alerts are enabled for it. Select services and enable alerts.'));
    } catch (error) {
      pushState.configSupported = false;
      applyPushStatus(false, null, []);
      setServiceControlsDisabled(true);
      setStatus(error.message || 'Notification status is unavailable.');
    }
  }
  async function currentPushSubscription() {
    if (pushState.nativeShell) throw new Error('Browser Push subscriptions are not used by the native service-notification channel.');
    var registration = await ensureServiceWorker();
    var subscription = await registration.pushManager.getSubscription();
    if (!subscription) throw new Error('This browser has no Push subscription. Enable service alerts first.');
    return subscription;
  }
  async function postPushPreferences(subscription, services) {
    var response = await fetch('/api/notifications/subscribe', {
      method: 'POST', headers: authHeaders(), credentials: 'same-origin',
      body: JSON.stringify({ subscription: subscription.toJSON(), services: services }), cache: 'no-store'
    });
    var result = await response.json();
    if (!response.ok || !result.success) throw new Error(result.error || 'Could not save notification preferences.');
    return result;
  }
  async function saveNativeSuitePreferences(services) {
    if (pushState.busy) return;
    var bridge = window.NessSuiteNativeBridge;
    if (!isNativeSuiteMode() || !bridge || typeof bridge.setNativeSuiteNotificationPreferences !== 'function') {
      setStatus('Native service-notification settings are unavailable in this app build.');
      return;
    }
    setPushBusy(true);
    try {
      var platform = String(bridge.platform || '').toLowerCase();
      var platformLabel = platform === 'ios' ? 'iOS' : 'Android';
      var providerLabel = platform === 'ios' ? 'APNs' : 'FCM';
      var result = await bridge.setNativeSuiteNotificationPreferences({ services: sortedServices(services) });
      if (!result || result.saved !== true) {
        var reason = result && result.reason;
        if (reason === 'device_not_paired') throw new Error('Pair this ' + platformLabel + ' installation before enabling product notifications.');
        if (reason === 'native_transport_unavailable') throw new Error('The ' + platformLabel + ' ' + providerLabel + ' transport is not configured by the operator.');
        throw new Error(platformLabel + ' could not save the native product-notification selection.');
      }
      var acceptedServices = Array.isArray(result.services) ? result.services : sortedServices(services);
      pushState.nativeSuiteRegistered = result.registered === true;
      applyPushStatus(result.consented === true && acceptedServices.length > 0, null, acceptedServices);
      if (result.permissionRequired === true) {
        setStatus('Your selection is saved, but ' + platformLabel + ' notification permission must be enabled in system settings before delivery can start.');
      } else if (result.state === 'revocation_pending') {
        setStatus('Your selection is saved. The previous server registration is being revoked before the updated preferences are registered.');
      } else if (result.state === 'registered') {
        setStatus(acceptedServices.length
          ? platformLabel + ' native service alerts are active for: ' + sortedServices(acceptedServices).join(', ') + '.'
          : 'NESS SUITE native service alerts are disabled and the server registration has been revoked.');
      } else if (result.consented === true) {
        setStatus('Your selection is saved. Native registration is pending server confirmation; alerts are not active yet.');
      } else {
        setStatus('NESS SUITE native service alerts are disabled. NESS Voice call alerts remain independent.');
      }
    } catch (error) {
      setStatus(error.message || 'Could not update native service-notification preferences.');
      await refreshPushStatus();
    } finally {
      setPushBusy(false);
      refreshPushActionVisibility();
    }
  }
  async function enablePush() {
    if (pushState.busy) return;
    if (pushState.nativeShell) {
      var nativeServices = selectedServices();
      if (!nativeServices.length) { setStatus('Select at least one product before enabling native alerts.'); return; }
      return saveNativeSuitePreferences(nativeServices);
    }
    if (!pushState.browserSupported) { setStatus('This browser does not support Web Push.'); return; }
    // The server/config preflight runs when the panel opens. Do not perform a
    // fetch before requestPermission(), because that would lose the transient
    // user activation required by several browser permission implementations.
    if (!pushState.configSupported || !pushState.config || Date.now() - pushState.configAt > 120000) {
      setStatus('Service-alert configuration is not ready or has expired. Close and reopen Device settings, then try again.');
      refreshPushStatus();
      return;
    }
    var services = selectedServices();
    if (!services.length) { setStatus('Select at least one service before enabling alerts.'); return; }
    setPushBusy(true);
    try {
      var permission = Notification.permission;
      if (permission === 'default') permission = await Notification.requestPermission();
      if (permission !== 'granted') throw new Error(permission === 'denied'
        ? 'Notifications are blocked. Allow them in Android or browser site settings, then reopen Device settings.'
        : 'Notification permission was not granted.');
      var registration = await ensureServiceWorker();
      var subscription = await registration.pushManager.getSubscription();
      if (!subscription) subscription = await registration.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64urlToBytes(pushState.config.public_key) });
      var result = await postPushPreferences(subscription, services);
      applyPushStatus(result.registered === true && services.length > 0, subscription.endpoint, result.services || services);
      setStatus('Service alerts enabled for: ' + sortedServices(services).join(', ') + '. Use “Send test alert” to verify delivery to this browser subscription.');
    } catch (error) { setStatus(error.message || 'Could not enable notifications.'); }
    finally { setPushBusy(false); refreshPushActionVisibility(); }
  }
  async function updatePushPreferences() {
    if (pushState.busy) return;
    var services = selectedServices();
    if (pushState.nativeShell) {
      if (!services.length) {
        setStatus('Select at least one product, or use “Disable service alerts” to turn them all off.');
        refreshPushActionVisibility();
        return;
      }
      return saveNativeSuitePreferences(services);
    }
    if (!services.length) {
      setStatus('Select at least one service, or use “Disable service alerts” to turn them all off.');
      refreshPushActionVisibility();
      return;
    }
    setPushBusy(true);
    try {
      var subscription = await currentPushSubscription();
      var result = await postPushPreferences(subscription, services);
      applyPushStatus(result.registered === true && services.length > 0, subscription.endpoint, result.services || services);
      setStatus('Notification preferences updated for: ' + sortedServices(services).join(', ') + '.');
    } catch (error) { setStatus(error.message || 'Could not update notification preferences.'); }
    finally { setPushBusy(false); refreshPushActionVisibility(); }
  }
  async function sendTestPush() {
    if (pushState.busy) return;
    if (pushState.nativeShell) {
      setStatus('A native-device test receipt is not implemented yet. FCM provider acceptance is not treated as proof of on-device presentation.');
      return;
    }
    setPushBusy(true);
    try {
      var subscription = await currentPushSubscription();
      var response = await fetch('/api/notifications/test', {
        method: 'POST', headers: authHeaders(), credentials: 'same-origin',
        body: JSON.stringify({ endpoint: subscription.endpoint }), cache: 'no-store'
      });
      var data = await response.json();
      if (!response.ok || !data.success) throw new Error(data.error || 'Could not queue a test notification.');
      setStatus('Test alert queued. Check this device notification tray. Queue acceptance does not prove that Android displayed a banner or played a sound.');
    } catch (error) { setStatus(error.message || 'Could not send test notification.'); }
    finally { setPushBusy(false); refreshPushActionVisibility(); }
  }
  async function disablePush() {
    if (pushState.busy) return;
    if (pushState.nativeShell) return saveNativeSuitePreferences([]);
    setPushBusy(true);
    try {
      var registration = await ensureServiceWorker();
      var subscription = await registration.pushManager.getSubscription();
      if (!subscription) {
        applyPushStatus(false, null, []);
        setStatus('Service alerts are already off on this browser.');
        return;
      }
      var response = await fetch('/api/notifications/unsubscribe', {
        method: 'POST', headers: authHeaders(), credentials: 'same-origin',
        body: JSON.stringify({ endpoint: subscription.endpoint }), cache: 'no-store'
      });
      var data = await response.json();
      if (!response.ok || !data.success) throw new Error(data.error || 'Could not revoke the server subscription.');
      // Preserve the shared browser transport: NESS Voice may still depend on it.
      // Only the NESS SUITE business-event association is revoked here.
      applyPushStatus(false, subscription.endpoint, []);
      setStatus('NESS SUITE service alerts are disabled on this browser. NESS Voice call-alert settings remain independent.');
    } catch (error) { setStatus(error.message || 'Could not disable notifications.'); }
    finally { setPushBusy(false); refreshPushActionVisibility(); }
  }

  async function refreshStorageStatus() {
    var status = document.getElementById('ness-suite-storage-status');
    if (!status) return;
    if (!navigator.storage || typeof navigator.storage.persisted !== 'function') { status.textContent = 'This browser does not expose persistent-storage controls.'; return; }
    try {
      var persisted = await navigator.storage.persisted();
      status.textContent = persisted ? 'Persistent storage is already granted for this site.' : 'Browser-managed storage may be eligible for persistence.';
    } catch (_) { status.textContent = 'Storage persistence status is unavailable.'; }
  }
  async function protectStorage() {
    var status = document.getElementById('ness-suite-storage-status');
    var button = document.getElementById('ness-suite-storage-persist');
    button.disabled = true;
    try {
      if (!navigator.storage || typeof navigator.storage.persist !== 'function') throw new Error('This browser does not support persistent storage requests.');
      var granted = await navigator.storage.persist();
      status.textContent = granted ? 'Persistent storage granted. This reduces eviction risk, but it is not a backup.' : 'The browser declined persistent storage. Export or back up important data using each service’s supported method.';
    } catch (error) { status.textContent = error.message || 'Persistent storage request failed.'; }
    finally { button.disabled = false; }
  }

  function wireButtons() {
    var drawer = document.getElementById('suite-drawer');
    var settingsButton = document.getElementById('ness-suite-settings-open');
    var installButton = document.getElementById('ness-suite-install');
    if (drawer && (!settingsButton || !installButton)) {
      var controls = drawer.querySelector('.ness-suite-tools');
      if (!controls) {
        controls = document.createElement('div');
        controls.className = 'ness-suite-tools';
        controls.innerHTML = '<button type="button" id="ness-suite-settings-open"><svg class="suite-action-icon" viewBox="0 0 24 24" width="18" height="18" preserveAspectRatio="xMidYMid meet" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><circle cx="12" cy="12" r="3.1"/><circle cx="12" cy="12" r="7.2"/><path d="M12 1.8v3M12 19.2v3M1.8 12h3M19.2 12h3M4.78 4.78l2.12 2.12M17.1 17.1l2.12 2.12M19.22 4.78 17.1 6.9M6.9 17.1l-2.12 2.12"/></svg><span>Device settings</span></button><button type="button" id="ness-suite-install" data-ness-install-control><svg viewBox="0 0 24 24" aria-hidden="true" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3v11m-4-4 4 4 4-4"/><path d="M5 15v4a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-4"/></svg>Install NESS SUITE</button>';
        var foot = drawer.querySelector('.suite-drawer-foot');
        if (foot && foot.parentNode) foot.parentNode.insertBefore(controls, foot);
        else drawer.appendChild(controls);
      }
      settingsButton = document.getElementById('ness-suite-settings-open');
      installButton = document.getElementById('ness-suite-install');
    }
    // The /suite launch page has its own visible controls and no drawer.
    if (settingsButton && settingsButton.dataset.nessBound !== '1') {
      settingsButton.dataset.nessBound = '1';
      settingsButton.addEventListener('click', openPanel);
    }
    if (installButton) installButton.setAttribute('data-ness-install-control', '');
    if (installButton && installButton.dataset.nessBound !== '1') {
      installButton.dataset.nessBound = '1';
      installButton.addEventListener('click', installApp);
    }
  }

  function isInstalledAppContext() {
    if (window.navigator && window.navigator.standalone === true) return true; // iOS/iPadOS Home Screen app
    if (/^android-app:\/\//i.test(document.referrer || '')) return true; // Trusted Web Activity
    if (!window.matchMedia) return false;
    return ['standalone', 'fullscreen', 'minimal-ui', 'window-controls-overlay'].some(function (mode) {
      try { return window.matchMedia('(display-mode: ' + mode + ')').matches; } catch (_) { return false; }
    });
  }

  function refreshInstallControls() {
    var installed = isInstalledAppContext() || pwaInstallationConfirmed;
    document.querySelectorAll('[data-ness-install-control]').forEach(function (button) {
      button.hidden = installed;
      button.setAttribute('aria-hidden', installed ? 'true' : 'false');
      if (installed) button.setAttribute('tabindex', '-1');
      else button.removeAttribute('tabindex');
    });
  }

  async function installApp() {
    if (isInstalledAppContext()) { refreshInstallControls(); return; }
    if (deferredInstallPrompt) {
      var promptEvent = deferredInstallPrompt;
      deferredInstallPrompt = null; // beforeinstallprompt instances are single-use
      var choice = null;
      try {
        await promptEvent.prompt();
        choice = await promptEvent.userChoice;
      } catch (error) {
        console.warn('[NESS SUITE] Native install prompt failed:', error && error.message);
      }
      if (choice && choice.outcome === 'accepted') pwaInstallationConfirmed = true;
      refreshInstallControls();
      return;
    }
    var message = /iPhone|iPad|iPod/i.test(navigator.userAgent)
      ? 'In Safari, open Share, then choose “Add to Home Screen”.'
      : 'Open your browser menu and choose “Install app” or “Add to Home screen”.';
    window.alert(message);
  }

  window.addEventListener('beforeinstallprompt', function (event) {
    event.preventDefault();
    deferredInstallPrompt = event;
    refreshInstallControls();
  });
  window.addEventListener('appinstalled', function () {
    deferredInstallPrompt = null;
    pwaInstallationConfirmed = true;
    refreshInstallControls();
  });
  function bootSuiteRuntime() {
    wireButtons();
    refreshInstallControls();
    // A display-mode change is rare within a live document, but listen when supported.
    if (window.matchMedia) {
      ['standalone', 'fullscreen', 'minimal-ui', 'window-controls-overlay'].forEach(function (mode) {
        try {
          var query = window.matchMedia('(display-mode: ' + mode + ')');
          if (query.addEventListener) query.addEventListener('change', refreshInstallControls);
          else if (query.addListener) query.addListener(refreshInstallControls);
        } catch (_) {}
      });
    }
    // Browser/PWA only: native shells have their own authenticated push path.
    // Register quietly; never request notification permission on page load.
    if (!isNativeShellContext()) {
      ensureServiceWorker().catch(function (error) { console.warn('[NESS SUITE] Service Worker unavailable:', error.message); });
    }
  }
  var runtimeBooted = false;
  function bootSuiteRuntimeOnce() {
    if (runtimeBooted) return;
    runtimeBooted = true;
    bootSuiteRuntime();
  }
  // A defer script normally executes while readyState is 'interactive' but
  // before DOMContentLoaded. Always retain that event; also handle late dynamic
  // loading after DOMContentLoaded by falling back to the document complete event.
  if (document.readyState === 'complete') {
    bootSuiteRuntimeOnce();
  } else {
    document.addEventListener('DOMContentLoaded', bootSuiteRuntimeOnce, { once: true });
    document.addEventListener('readystatechange', function () {
      if (document.readyState === 'complete') bootSuiteRuntimeOnce();
    });
  }
})();
