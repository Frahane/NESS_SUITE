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
    } catch (err) { throw new Error('NESS SUITE cannot save information on this device right now. Check the device’s app storage settings and reopen NESS SUITE.'); }
  }

  function b64urlToBytes(value) {
    var normalized = String(value || '').replace(/-/g, '+').replace(/_/g, '/');
    normalized += '='.repeat((4 - normalized.length % 4) % 4);
    var raw = atob(normalized);
    var out = new Uint8Array(raw.length);
    for (var i = 0; i < raw.length; i += 1) out[i] = raw.charCodeAt(i);
    return out;
  }

  function isInstalledWebApp() {
    try {
      return Boolean((window.matchMedia && window.matchMedia('(display-mode: standalone)').matches) ||
        (window.matchMedia && window.matchMedia('(display-mode: fullscreen)').matches) ||
        window.navigator.standalone === true);
    } catch (_) { return false; }
  }
  function notificationContextName() {
    return isInstalledWebApp() ? 'this NESS SUITE installation' : 'this browser';
  }
  function notificationPermissionGuidance() {
    return isInstalledWebApp()
      ? 'Notifications for the NESS SUITE website are blocked. Allow this website in the browser’s site notification settings. Then send a test alert and check the sender shown by your device: browser-labelled alerts use the browser’s settings; alerts labelled NESS SUITE use that app’s device settings. These controls are not interchangeable.'
      : 'Notifications are turned off for the NESS SUITE website. Allow them in this browser’s site settings, then return here.';
  }

  function ensureServiceWorker() {
    if (!window.isSecureContext || !('serviceWorker' in navigator)) {
      return Promise.reject(new Error('Background alerts need a secure NESS SUITE connection and a browser that supports device notifications. Open NESS SUITE from its secure address and try again.'));
    }
    if (!registrationPromise) {
      registrationPromise = navigator.serviceWorker.register('/service-worker.js?v=20261205-voip-foreground-coordination-v2', { scope: '/', updateViaCache: 'none' })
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
      '<div class="ness-suite-dialog-head"><div><p class="ness-suite-dialog-kicker">DEVICE SETTINGS</p><h2 id="ness-suite-settings-title">Notifications &amp; your data</h2></div><button type="button" class="ness-suite-dialog-close" id="ness-suite-close" aria-label="Close device settings">×</button></div>' +
      '<div class="ness-suite-dialog-body">' +
      '<p>Choose which NESS services may send activity updates to this device. These alerts never include message contents, payment amounts, document names or private information. NESS Voice call alerts are managed separately.</p>' +
      '<div class="ness-suite-notice" id="ness-suite-push-scope"><strong>Alerts on this device</strong><span>NESS SUITE uses permission for this website to deliver browser-based alerts. Some devices also have a separate app-level notification switch; allow both when they are available.</span></div>' +
      '<div class="ness-suite-notice" id="ness-suite-native-push-notice" hidden><strong id="ness-suite-native-push-title">Device alerts</strong><span id="ness-suite-native-push-scope">Your device handles these alerts. They are separate from NESS Voice call alerts.</span></div>' +
      '<div class="ness-suite-checks" id="ness-suite-checks">' + serviceHtml + '</div>' +
      '<div class="ness-suite-actions">' +
      '<button type="button" id="ness-suite-push-enable" disabled>Enable selected alerts</button>' +
      '<button type="button" class="secondary" id="ness-suite-push-update" hidden>Apply changes</button>' +
      '<button type="button" class="secondary" id="ness-suite-push-disable" hidden>Disable service alerts</button>' +
      '<button type="button" class="secondary" id="ness-suite-push-test" hidden disabled>Test delivery</button>' +
      '</div>' +
      '<p id="ness-suite-push-status" class="ness-suite-status" role="status" aria-live="polite">Checking device alerts…</p>' +
      '<p class="ness-suite-footnote" id="ness-suite-push-test-footnote">The test sends one alert to this installation. NESS SUITE can confirm when the alert reaches the device; check the sound and vibration yourself because the device cannot report whether they were heard or felt.</p>' +
      '<hr class="ness-suite-divider">' +
      '<h3 class="ness-suite-section-title"><svg viewBox="0 0 24 24" aria-hidden="true" preserveAspectRatio="xMidYMid meet"><rect x="4" y="4" width="16" height="16" rx="3"/><path d="M8 9h8M8 13h8M8 17h4"/></svg>Keep NESS SUITE information on this device</h3>' +
      '<p id="ness-suite-storage-status" role="status" aria-live="polite">Checking whether this device can keep your saved information…</p>' +
      '<p id="ness-suite-context-status" class="ness-suite-footnote">Your saved information belongs to this device and app profile. Keep a recovery copy before changing devices or clearing app data.</p>' +
      '<div class="ness-suite-actions"><button type="button" class="secondary" id="ness-suite-storage-persist" aria-live="polite">Keep my information here</button></div>' +
      '<p class="ness-suite-footnote">Ask your device not to automatically remove saved NESS SUITE information when storage space is low. This is not a backup; keep a separate recovery copy of anything important.</p>' +
      '</div>' +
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
    status.textContent = 'Your saved information stays with this NESS SUITE installation. Keep a recovery copy before changing devices or clearing app data.';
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
    document.body.classList.add('ness-suite-panel-open');
    var body = panel.querySelector('.ness-suite-dialog-body');
    if (body) body.scrollTop = 0;
    var close = document.getElementById('ness-suite-close');
    if (close) close.focus();
    refreshPushStatus().catch(function () { setStatus('Device alerts are temporarily unavailable. You can continue using NESS SUITE normally.'); });
  }
  var settingsReturnFocus = null;
  function closePanel() {
    var panel = document.getElementById('ness-suite-settings');
    if (panel) panel.classList.remove('open');
    document.body.classList.remove('ness-suite-panel-open');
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
          setStatus('Activity alerts are not available in this version of NESS SUITE. Update the app before changing these settings.');
          return;
        }
        var nativePlatform = String(nativeBridge.platform || '').toLowerCase();
        if (nativePlatform !== 'android' && nativePlatform !== 'ios') {
          setServiceControlsDisabled(true);
          setStatus('NESS SUITE could not identify this device’s notification settings. Activity alerts cannot be changed right now.');
          return;
        }
        var isIOS = nativePlatform === 'ios';
        var configFlag = isIOS ? 'native_ios_service_notifications' : 'native_android_service_notifications';
        var nativeConfig = await loadPushConfig(true);
        if (nativeConfig[configFlag] !== true) {
          setServiceControlsDisabled(true);
          setStatus('Separate activity alerts are not available on this NESS SUITE installation yet. NESS Voice call alerts are managed independently.');
          return;
        }
        var nativePrefs = await nativeBridge.getNativeSuiteNotificationPreferences();
        if (!nativePrefs || nativePrefs.platform !== nativePlatform || nativePrefs.supported !== true) {
          setServiceControlsDisabled(true);
          setStatus('This NESS SUITE installation cannot manage separate activity alerts yet. NESS Voice call alerts remain available independently.');
          return;
        }
        if (nativePrefs.paired !== true) {
          setServiceControlsDisabled(true);
          setStatus('Finish linking this NESS SUITE installation to your device identity before enabling activity alerts. No service is selected automatically.');
          return;
        }
        pushState.nativeSuiteSupported = true;
        pushState.nativeSuiteRegistered = nativePrefs.registered === true;
        var nativeServices = Array.isArray(nativePrefs.services) ? nativePrefs.services : [];
        applyPushStatus(nativePrefs.consented === true && nativeServices.length > 0, null, nativeServices);
        var nativeTitle = document.getElementById('ness-suite-native-push-title');
        if (nativeTitle) nativeTitle.textContent = 'Activity alerts on this device';
        var nativeScope = document.getElementById('ness-suite-native-push-scope');
        if (nativeScope) nativeScope.textContent = 'Your device handles these activity alerts. They are separate from NESS Voice call alerts. Choose the services you want to hear about, then manage sound and display in this device’s NESS SUITE notification settings.';
        if (nativePrefs.permissionRequired === true) {
          setStatus('Allow notifications for NESS SUITE in your device settings, then return here to finish setup.');
        } else if (nativePrefs.state === 'revocation_pending') {
          setStatus('Your changes are being applied. NESS SUITE is updating the selected activity alerts.');
        } else if (nativePrefs.state === 'registered' && nativePrefs.consented === true) {
          setStatus('Activity alerts are active for: ' + sortedServices(nativeServices).join(', ') + '. Manage their sound and display in this device’s NESS SUITE notification settings.');
        } else if (nativePrefs.state === 'error') {
          setStatus('Your choices were saved, but NESS SUITE could not finish enabling activity alerts. Check your connection and try again. If this continues, contact support.');
        } else if (nativePrefs.consented === true) {
          setStatus('Your selection is saved. NESS SUITE is finishing setup; activity alerts are not active yet.');
        } else {
          setStatus('Choose at least one NESS service, then enable its activity alerts. No service is selected automatically.');
        }
      } catch (error) {
        pushState.nativeSuiteSupported = false;
        setServiceControlsDisabled(true);
        setStatus('NESS SUITE could not load activity-alert settings. NESS Voice call alerts remain available independently.');
      }
      refreshPushActionVisibility();
      return;
    }
    pushState.browserSupported = Boolean(window.isSecureContext && 'Notification' in window && 'PushManager' in window && 'serviceWorker' in navigator);
    if (!pushState.browserSupported) {
      pushState.configSupported = false;
      applyPushStatus(false, null, []);
      setServiceControlsDisabled(true);
      setStatus('Background alerts need a secure NESS SUITE connection. Open the app from its secure address and try again.');
      return;
    }
    try {
      var config = await loadPushConfig(true);
      var registration = await ensureServiceWorker();
      var subscription = await registration.pushManager.getSubscription();
      if (!subscription) {
        applyPushStatus(false, null, []);
        setStatus(!pushState.configSupported
          ? 'Device alerts are temporarily unavailable. You can continue using NESS SUITE normally.'
          : (('Notification' in window && Notification.permission === 'denied')
            ? notificationPermissionGuidance()
            : 'Device alerts are off for ' + notificationContextName() + '. Select one or more services, then enable alerts. Permission is requested only after that action.'));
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
          ? 'Your alert preferences are saved. Device alerts will resume when delivery becomes available.'
          : 'Background alerts are not available right now. No notification permission has been requested. Please try again later.');
        refreshPushActionVisibility();
        return;
      }
      setStatus(active
        ? (('Notification' in window && Notification.permission === 'denied')
          ? notificationPermissionGuidance()
          : 'Service alerts are active for: ' + sortedServices(current).join(', ') + '. Use Test delivery to verify the route to ' + notificationContextName() + '.')
        : (('Notification' in window && Notification.permission === 'denied')
          ? notificationPermissionGuidance()
          : 'Notifications are available for ' + notificationContextName() + ', but no NESS services have been selected. Choose the alerts you want to receive.'));
    } catch (error) {
      pushState.configSupported = false;
      applyPushStatus(false, null, []);
      setServiceControlsDisabled(true);
      setStatus('Device alert settings are temporarily unavailable. Please try again later.');
    }
  }
  async function currentPushSubscription() {
    if (pushState.nativeShell) throw new Error('Use the notification settings for this NESS SUITE app to manage its alerts.');
    var registration = await ensureServiceWorker();
    var subscription = await registration.pushManager.getSubscription();
    if (!subscription) throw new Error('Notifications are not enabled for ' + notificationContextName() + '. Turn them on before testing.');
    return subscription;
  }
  async function postPushPreferences(subscription, services) {
    var response = await fetch('/api/notifications/subscribe', {
      method: 'POST', headers: authHeaders(), credentials: 'same-origin',
      body: JSON.stringify({ subscription: subscription.toJSON(), services: services }), cache: 'no-store'
    });
    var result = await response.json();
    if (!response.ok || !result.success) throw new Error('Could not save device alert settings.');
    return result;
  }
  async function saveNativeSuitePreferences(services) {
    if (pushState.busy) return;
    var bridge = window.NessSuiteNativeBridge;
    if (!isNativeSuiteMode() || !bridge || typeof bridge.setNativeSuiteNotificationPreferences !== 'function') {
      setStatus('Activity alerts are not available in this version of NESS SUITE. Update the app before changing these settings.');
      return;
    }
    setPushBusy(true);
    try {
      var result = await bridge.setNativeSuiteNotificationPreferences({ services: sortedServices(services) });
      if (!result || result.saved !== true) {
        var reason = result && result.reason;
        if (reason === 'device_not_paired') throw new Error('Complete this device’s NESS SUITE setup before enabling service alerts.');
        if (reason === 'native_transport_unavailable') throw new Error('Service alerts are not available for this installation yet. Contact support if this continues.');
        throw new Error('NESS SUITE could not save these alert preferences. Please try again.');
      }
      var acceptedServices = Array.isArray(result.services) ? result.services : sortedServices(services);
      pushState.nativeSuiteRegistered = result.registered === true;
      applyPushStatus(result.consented === true && acceptedServices.length > 0, null, acceptedServices);
      if (result.permissionRequired === true) {
        setStatus('Your choices are saved. Allow notifications for NESS SUITE in device settings before alerts can arrive.');
      } else if (result.state === 'revocation_pending') {
        setStatus('Your choices are saved. NESS SUITE is updating the alert settings for this device.');
      } else if (result.state === 'registered') {
        setStatus(acceptedServices.length
          ? 'Activity alerts are active for: ' + sortedServices(acceptedServices).join(', ') + '.'
          : 'NESS SUITE activity alerts are off on this device. NESS Voice call alerts are not affected.');
      } else if (result.consented === true) {
        setStatus('Your choices are saved. NESS SUITE is still confirming these alert settings. Alerts are not active yet.');
      } else {
        setStatus('NESS SUITE service alerts are off on this device. NESS Voice call alerts are not affected.');
      }
    } catch (error) {
      setStatus('Device alert settings could not be updated. Please try again later.');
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
      if (!nativeServices.length) { setStatus('Select at least one service before enabling alerts.'); return; }
      return saveNativeSuitePreferences(nativeServices);
    }
    if (!pushState.browserSupported) { setStatus('This browser cannot receive background alerts for this installation.'); return; }
    // The server/config preflight runs when the panel opens. Do not perform a
    // fetch before requestPermission(), because that would lose the transient
    // user activation required by several browser permission implementations.
    if (!pushState.configSupported || !pushState.config || Date.now() - pushState.configAt > 120000) {
      setStatus('NESS SUITE could not confirm its alert settings. Close Device settings, reopen it, and try again.');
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
        ? notificationPermissionGuidance()
        : 'Allow notifications to continue.');
      var registration = await ensureServiceWorker();
      var subscription = await registration.pushManager.getSubscription();
      if (!subscription) subscription = await registration.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64urlToBytes(pushState.config.public_key) });
      var result = await postPushPreferences(subscription, services);
      applyPushStatus(result.registered === true && services.length > 0, subscription.endpoint, result.services || services);
      setStatus('Service alerts enabled for: ' + sortedServices(services).join(', ') + '. Use Test delivery to verify the route to ' + notificationContextName() + '.');
    } catch (error) { setStatus(error && error.message ? error.message : 'Device alerts could not be enabled. Review this installation’s notification permissions and try again.'); }
    finally { setPushBusy(false); refreshPushActionVisibility(); }
  }
  async function updatePushPreferences() {
    if (pushState.busy) return;
    var services = selectedServices();
    if (pushState.nativeShell) {
      if (!services.length) {
        setStatus('Select at least one service, or choose “Disable service alerts” to turn them all off.');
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
    } catch (error) { setStatus('Device alert preferences could not be updated. Please try again later.'); }
    finally { setPushBusy(false); refreshPushActionVisibility(); }
  }
  function waitForNotificationTest(ms) {
    return new Promise(function (resolve) { window.setTimeout(resolve, ms); });
  }
  async function notificationTestRequest(path, payload, timeoutMs) {
    var controller = typeof AbortController === 'function' ? new AbortController() : null;
    var timer = controller ? window.setTimeout(function () { controller.abort(); }, timeoutMs || 10000) : null;
    var response;
    try {
      response = await fetch(path, {
        method: 'POST', headers: authHeaders(), credentials: 'same-origin',
        body: JSON.stringify(payload || {}), cache: 'no-store',
        ...(controller ? { signal: controller.signal } : {})
      });
    } catch (error) {
      if (error && error.name === 'AbortError') {
        throw new Error('The notification service did not respond in time. The test may not have been submitted; check the connection before retrying.');
      }
      throw new Error('NESS SUITE could not reach the notification service. Check this device’s connection and retry.');
    } finally {
      if (timer !== null) window.clearTimeout(timer);
    }
    var data;
    try { data = await response.json(); }
    catch (_) {
      throw new Error('NESS SUITE could not read the alert-service response. Please try again; if the problem continues, contact support.');
    }
    if (!response.ok || !data || data.success !== true) {
      var message = data && typeof data.error === 'string' ? data.error : '';
      if (!message && response.status === 429) message = 'The test service is temporarily rate-limited. Wait before trying again.';
      if (!message && response.status >= 500) message = 'The notification service is temporarily unavailable. No successful delivery has been confirmed.';
      if (!message) message = 'The alert test could not be completed. Please try again.';
      throw new Error(message);
    }
    return data;
  }
  function describeNotificationProviderFailure(status) {
    if (status === 404 || status === 410) return 'The notification link for this installation has expired. Turn notifications off and on again to reconnect it.';
    if (status === 401 || status === 403) return 'NESS SUITE could not authorize the alert service. This is not a problem with your device settings; contact support.';
    if (status === 429) return 'Too many tests were requested in a short time. Wait briefly, then try again.';
    if (typeof status === 'number' && status >= 500) return 'The notification service is temporarily unavailable. Try again shortly.';
    return 'NESS SUITE could not send the alert. Check the server notification service or contact the operator.';
  }
  async function sendTestPush() {
    if (pushState.busy) return;
    if (pushState.nativeShell) {
      setStatus('This NESS SUITE app uses its own device alert settings. Check its notification preferences to verify sound and vibration.');
      return;
    }
    setPushBusy(true);
    try {
      var subscription = await currentPushSubscription();
      var queued = await notificationTestRequest('/api/notifications/test', { endpoint: subscription.endpoint }, 12000);
      if (!queued.event_id) throw new Error('NESS SUITE could not confirm the test. Please try again later.');
      setStatus('Test sent. Waiting for this device to show the alert…');
      var latest = null;
      for (var attempt = 0; attempt < 10; attempt += 1) {
        await waitForNotificationTest(900);
        try {
          latest = await notificationTestRequest('/api/notifications/test/status', { event_id: queued.event_id }, 8000);
        } catch (statusError) {
          // The initial request was accepted. A temporary status-read failure
          // must not misreport that the test itself failed or enqueue a second.
          if (attempt === 9) {
            setStatus('The test was sent, but its result is not available yet. Check this device’s notifications before trying again.');
            return;
          }
          continue;
        }
        if (latest.client_receipt === 'notification_posted') {
          setStatus('NESS SUITE showed the test alert on this device. Check that the chosen sound and vibration worked; your device cannot tell us whether they were heard or felt.');
          return;
        }
        if (latest.client_receipt === 'notification_failed') {
          setStatus('The test reached this device, but it could not show the alert. Allow notifications for NESS SUITE in device settings, then try again.');
          return;
        }
        if (latest.state === 'dead' || latest.state === 'expired') {
          setStatus(latest.state === 'expired'
            ? 'The test expired before NESS SUITE could deliver it. The service may be temporarily unavailable; try again shortly.'
            : describeNotificationProviderFailure(latest.http_status));
          return;
        }
      }
      if (latest && latest.provider_accepted) {
        setStatus('NESS SUITE sent the test, but this device has not confirmed showing it. Check notifications and your connection before trying again.');
      } else {
        setStatus('NESS SUITE is still checking the test. No alert has been confirmed yet. Check your connection and try again shortly.');
      }
    } catch (error) {
      setStatus(error && error.message ? error.message : 'The test could not be completed. Check the notification service and retry.');
    }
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
        setStatus('Service alerts are already off for this device.');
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
      setStatus('NESS SUITE activity alerts are off for ' + notificationContextName() + '. NESS Voice call alerts are not affected.');
    } catch (error) { setStatus(error && error.message ? error.message : 'Device alerts could not be disabled right now. Please try again.'); }
    finally { setPushBusy(false); refreshPushActionVisibility(); }
  }

  function setStorageProtectionButton(state) {
    var button = document.getElementById('ness-suite-storage-persist');
    if (!button) return;
    button.dataset.state = state;
    button.removeAttribute('aria-busy');
    if (state === 'checking') {
      button.textContent = 'Checking…';
      button.disabled = true;
      button.setAttribute('aria-busy', 'true');
    } else if (state === 'enabled') {
      button.textContent = 'Enabled';
      button.disabled = true;
    } else if (state === 'requesting') {
      button.textContent = 'Saving preference…';
      button.disabled = true;
      button.setAttribute('aria-busy', 'true');
    } else if (state === 'unsupported') {
      button.textContent = 'Not offered here';
      button.disabled = true;
    } else if (state === 'denied') {
      button.textContent = 'Try again';
      button.disabled = false;
    } else {
      button.textContent = 'Keep my NESS SUITE data';
      button.disabled = false;
    }
  }
  async function refreshStorageStatus() {
    var status = document.getElementById('ness-suite-storage-status');
    var button = document.getElementById('ness-suite-storage-persist');
    if (!status || !button) return;
    if (!navigator.storage || typeof navigator.storage.persisted !== 'function' || typeof navigator.storage.persist !== 'function') {
      status.textContent = 'This option is not offered by your device. NESS SUITE remains available; keep a recovery copy of important information.';
      setStorageProtectionButton('unsupported');
      return;
    }
    setStorageProtectionButton('checking');
    try {
      var persisted = await navigator.storage.persisted();
      if (persisted) {
        status.textContent = 'Your device is set to keep saved NESS SUITE information when storage space is low.';
        setStorageProtectionButton('enabled');
      } else {
        status.textContent = 'Your device may remove saved NESS SUITE information when it needs space. You can ask it to keep this information.';
        setStorageProtectionButton('available');
      }
    } catch (_) {
      status.textContent = 'Your device could not check this setting. You can still ask it to keep your saved information.';
      setStorageProtectionButton('available');
    }
  }
  async function protectStorage() {
    var status = document.getElementById('ness-suite-storage-status');
    var button = document.getElementById('ness-suite-storage-persist');
    if (!status || !button || ['checking', 'requesting', 'enabled'].includes(button.dataset.state)) return;
    setStorageProtectionButton('requesting');
    status.textContent = 'Asking your device to keep NESS SUITE information when storage space is low…';
    try {
      if (!navigator.storage || typeof navigator.storage.persist !== 'function') throw new Error('This device does not offer this protection option.');
      var granted = await navigator.storage.persist();
      if (granted) {
        status.textContent = 'Your device agreed to keep saved NESS SUITE information when storage space is low. This does not replace a recovery copy.';
        setStorageProtectionButton('enabled');
      } else {
        status.textContent = 'Your device did not enable this setting. NESS SUITE remains available; keep a separate recovery copy of important information.';
        setStorageProtectionButton('denied');
      }
    } catch (error) {
      status.textContent = 'Your device could not save this setting right now. You can try again or keep a separate recovery copy.';
      setStorageProtectionButton('denied');
    }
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
