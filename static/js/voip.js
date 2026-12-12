(function () {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const SVG_NS = "http://www.w3.org/2000/svg";
  const XLINK_NS = "http://www.w3.org/1999/xlink";
  function makeVoiceIcon(name) {
    const svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("class", "voice-icon");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("focusable", "false");
    const use = document.createElementNS(SVG_NS, "use");
    use.setAttribute("href", `#voice-icon-${name}`);
    use.setAttributeNS(XLINK_NS, "xlink:href", `#voice-icon-${name}`);
    svg.appendChild(use);
    return svg;
  }
  function setVoiceIcon(useId, name) {
    const use = $(useId);
    if (!use) return;
    use.setAttribute("href", `#voice-icon-${name}`);
    use.setAttributeNS(XLINK_NS, "xlink:href", `#voice-icon-${name}`);
  }
  function setIconLabel(button, iconName, label) {
    button.replaceChildren(makeVoiceIcon(iconName), document.createTextNode(label));
  }
  function shortVoiceId(value) {
    const id = String(value || "");
    return id.length > 22 ? `${id.slice(0, 11)}…${id.slice(-7)}` : id;
  }
  const DB_NAME = "ness_voice_identity_v1";
  const DB_VERSION = 2;
  const STORE_IDENTITY = "identity";
  const STORE_CONTACTS_LEGACY = "contacts";
  const STORE_CONTACTS = "contacts_v2";
  const BACKUP_ITERATIONS = 600000;
  const MAX_BACKUP_BYTES = 4 * 1024 * 1024;
  const MAX_BACKUP_FILE_BYTES = 6 * 1024 * 1024;
  const MAX_CONTACTS_PER_BACKUP = 500;
  const MAX_CONTACTS_PER_PROFILE = 500;
  const WALLET_ID_PATTERN = /^nv_[A-Za-z0-9_-]{27}$/;
  const SYNC_STORAGE_KEY = "ness_voice_sync_v1";
  const DISCLOSURE_PREFS_KEY = "ness_voice_disclosures_v1";
  const POLL_INCOMING_MS = 2600;
  const CALL_RING_PREF_KEY = "ness_voice_ringtone_enabled_v1";
  const CALL_RING_STYLE_KEY = "ness_voice_ringtone_style_v1";
  const CALL_RING_HEARTBEAT_MS = 2200;
  const PRESENCE_HEARTBEAT_MS = 25000;
  const PRESENCE_LOOKUP_MS = 30000;
  const encoder = new TextEncoder();
  const decoder = new TextDecoder();
  let pendingNativeCallAction = null;
  let pendingIdentityInviteCode = null;
  let identityQrReady = false;
  let contactQrStream = null;
  let contactQrDetector = null;
  let contactQrScanTimer = null;
  let contactQrScanInFlight = false;
  let contactQrCameraRequestPromise = null;
  try {
    const inviteUrl = new URL(window.location.href);
    const inviteParams = new URLSearchParams(inviteUrl.hash.startsWith("#") ? inviteUrl.hash.slice(1) : inviteUrl.hash);
    const inviteCode = inviteParams.get("ness_voice_identity");
    if (typeof inviteCode === "string" && inviteCode.length > 0 && inviteCode.length <= 24000) {
      pendingIdentityInviteCode = inviteCode;
      inviteParams.delete("ness_voice_identity");
      const remainingHash = inviteParams.toString();
      try { history.replaceState(history.state, "", inviteUrl.pathname + inviteUrl.search + (remainingHash ? "#" + remainingHash : "")); }
      catch (_) { /* Retain the captured invite when address-bar cleanup is unavailable. */ }
    }
  } catch (_) { /* Malformed fragments never affect the active identity. */ }
  try {
    const nativeUrl = new URL(window.location.href);
    const action = nativeUrl.searchParams.get("native_action");
    const callId = nativeUrl.searchParams.get("native_call_id");
    const eventId = nativeUrl.searchParams.get("native_event_id");
    const expiresAt = Number(nativeUrl.searchParams.get("native_expires_at"));
    const nowSeconds = Math.floor(Date.now() / 1000);
    if (["answer", "decline", "end", "open"].includes(action || "") &&
        /^[A-Za-z0-9_-]{20,80}$/.test(callId || "") &&
        /^[A-Za-z0-9_-]{16,96}$/.test(eventId || "") &&
        Number.isSafeInteger(expiresAt) && expiresAt > nowSeconds && expiresAt <= nowSeconds + 90) {
      pendingNativeCallAction = { action, callId, eventId, expiresAt };
    }
    if (nativeUrl.searchParams.has("native_action")) {
      nativeUrl.searchParams.delete("native_action");
      nativeUrl.searchParams.delete("native_call_id");
      nativeUrl.searchParams.delete("native_event_id");
      nativeUrl.searchParams.delete("native_expires_at");
      history.replaceState(history.state, "", nativeUrl.pathname + nativeUrl.search + nativeUrl.hash);
    }
  } catch (_) { pendingNativeCallAction = null; }

  async function completeNativeCallKitAction(callId, action, success) {
    const bridge = window.NessSuiteNativeBridge;
    if (!bridge || typeof bridge.completeCallKitAction !== "function") return;
    try { await bridge.completeCallKitAction({ callId: String(callId), action, success: Boolean(success) }); }
    catch (_) { /* Android/Web do not expose CallKit; never let this affect call auth. */ }
  }
  let idb = null;
  let identity = null;
  let deviceId = null;
  let config = null;
  let contacts = {};
  let blockedIds = new Set();
  let currentCall = null;
  const callCancelInFlight = new Set();
  let statusPollInFlightCallId = null;
  let pendingIncomingCall = null;
  const incomingAlertAckedCalls = new Set();
  const incomingAlertAckInFlight = new Set();
  let callModalReturnFocus = null;
  let callAcceptanceInFlight = false;
  let peerConnection = null;
  let peerConnectionPreparationPromise = null;
  let localStream = null;
  let nativeMediaSessionCallId = null;
  let nativeMediaSessionActive = false;
  let nativeMediaLastRenewalAt = 0;
  let nativeMediaContinuityNoticeShown = false;
  let remoteStream = null;
  let signalCursor = 0;
  let signalQueue = Promise.resolve();
  let signalPolling = false;
  let heartbeatTimer = null;
  let heartbeatInFlight = false;
  let signalTimer = null;
  let incomingTimer = null;
  let statusTimer = null;
  let statsTimer = null;
  let callDisplayTimer = null;
  let iceRestartTimer = null;
  let turnCredentialRenewalTimer = null;
  let foreignCallWatchTimer = null;
  let heartbeatSeq = 0;
  let callStartedAt = 0;
  let lastBilledSeconds = 0;
  let audioMuted = false;
  let pendingIntent = null;
  let pendingVoiceCheckout = null;
  let pendingIpMaskingCheckout = null;
  let pendingPaymentPurpose = "voice";
  let ipMaskingSubscriptionState = null;
  let lastStats = null;
  let lastBitrate = 32000;
  let activeContactId = null;
  let contactValidationTimer = null;
  let contactValidationSequence = 0;
  let backupMode = "export";
  let pendingRestoreFile = null;
  let pendingRestorePayload = null;
  let oldIdentityRecordForRestore = null;
  let syncChannel = null;
  let tabInstanceId = null;
  let tabIsLeader = false;
  let tabLeadershipAttempting = false;
  let tabLeadershipRelease = null;
  let tabLeadershipRetryTimer = null;
  let tabLeadershipLeaseTimer = null;
  let tabActiveCall = null;
  let recoveryAttempted = false;
  let syncRefreshTimer = null;
  let activeContactOperation = false;
  let syncListenersInstalled = false;
  let incomingPollInFlight = false;
  // A short server lease tells the dispatcher that this exact invitation is
  // currently owned by a visible NESS Voice page. It is separate from the
  // Web Audio lease because a page may own the call UI even when audio is locked.
  let foregroundPresenceCallId = null;
  let foregroundPresenceTimer = null;
  let foregroundPresenceQueue = Promise.resolve();
  let foregroundPresenceStartPromise = null;
  let foregroundPresenceGeneration = 0;
  let presenceTimer = null;
  let presenceLookupTimer = null;
  let presenceInFlight = false;
  let contactPresence = Object.create(null);
  let historyCursor = null;
  let damagedContactsAlerted = false;
  let contactsViewFilter = "all";
  const CONTACTS_PAGE_SIZE = 12;
  let contactsPage = 1;
  const HISTORY_PAGE_SIZE = 12;
  let historyBeforeStack = [0];
  let historyPageIndex = 0;
  let historyHasOlder = false;
  let historyRequestSequence = 0;
  let historyLoading = false;
  let activeVoiceView = "voice";
  let hasWalletSnapshot = false;
  let deferredInstallPrompt = null;
  let pwaInstallationConfirmed = false;
  let voicePushPublicKey = null;
  let voicePushSetupReady = false;
  let voicePushEndpointRegistered = false;
  let callRingtoneEnabled = false;
  let callRingtoneStyle = "classic";
  let callRingtoneContext = null;
  const callRingtoneBuffers = Object.create(null);
  let activeIncomingRing = null;
  let activeOutgoingRingback = null;
  let callRingHeartbeatTimer = null;
  let callRingSignalChain = Promise.resolve();
  let callRingAudioControlsBound = false;
  let standaloneIdentityGateActive = false;
  let standaloneIdentityGateResolve = null;
  let installUiListenersBound = false;

  // Capture this before asynchronous bootstrap; Chromium may dispatch it early.
  window.addEventListener("beforeinstallprompt", event => {
    event.preventDefault();
    deferredInstallPrompt = event;
    refreshInstallControls();
  });
  window.addEventListener("appinstalled", () => {
    deferredInstallPrompt = null;
    pwaInstallationConfirmed = true;
    refreshInstallControls();
    toast("NESS Voice was added to your device.", "success");
  });

  const DISCLOSURE_IDS = Object.freeze([
    "identity-guidance-disclosure",
    "wallet-disclosure",
    "packages-disclosure",
    "history-disclosure"
  ]);

  function readDisclosurePreferences() {
    try {
      const raw = localStorage.getItem(DISCLOSURE_PREFS_KEY);
      if (!raw) return {};
      const parsed = JSON.parse(raw);
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return {};
      const allowed = {};
      for (const id of DISCLOSURE_IDS) {
        const disclosure = document.getElementById(id);
        const key = disclosure && disclosure.dataset.disclosureKey;
        if (key && typeof parsed[key] === "boolean") allowed[key] = parsed[key];
      }
      return allowed;
    } catch (_) {
      return {};
    }
  }

  function persistDisclosurePreferences() {
    const preferences = {};
    for (const id of DISCLOSURE_IDS) {
      const disclosure = document.getElementById(id);
      if (!disclosure) continue;
      const key = disclosure.dataset.disclosureKey;
      if (key) preferences[key] = disclosure.open === true;
    }
    try { localStorage.setItem(DISCLOSURE_PREFS_KEY, JSON.stringify(preferences)); } catch (_) {
      // Details remain fully functional when browser preference storage is unavailable.
    }
  }

  function initializeDisclosurePreferences() {
    const preferences = readDisclosurePreferences();
    for (const id of DISCLOSURE_IDS) {
      const disclosure = document.getElementById(id);
      if (!disclosure) continue;
      const key = disclosure.dataset.disclosureKey;
      disclosure.open = Boolean(key && preferences[key] === true);
      disclosure.addEventListener("toggle", persistDisclosurePreferences);
    }
  }

  function setVoiceView(viewName, options) {
    const allowed = ["voice", "contacts", "history", "groups", "settings"];
    if (!allowed.includes(viewName)) return false;
    const panels = document.querySelectorAll("[data-voice-view]");
    const tabs = document.querySelectorAll("[data-voice-tab]");
    if (!panels.length || !tabs.length) return false;
    activeVoiceView = viewName;
    panels.forEach(panel => { panel.hidden = panel.dataset.voiceView !== viewName; });
    tabs.forEach(tab => {
      const selected = tab.dataset.voiceTab === viewName;
      tab.classList.toggle("is-active", selected);
      tab.setAttribute("aria-selected", String(selected));
      tab.tabIndex = selected ? 0 : -1;
    });
    try { sessionStorage.setItem("ness_voice_active_view_v1", viewName); } catch (_) {}
    if (options && options.focus) {
      const selectedTab = document.querySelector(`[data-voice-tab="${viewName}"]`);
      if (selectedTab) selectedTab.focus();
    }
    if (options && options.scroll) {
      requestAnimationFrame(() => {
        const panel = document.querySelector(`[data-voice-view="${viewName}"]`);
        if (panel) panel.scrollIntoView({ behavior: "smooth", block: "start" });
      });
    }
    return true;
  }

  function initializeVoiceViews() {
    const tabsRoot = $("voice-view-tabs");
    if (!tabsRoot) return;
    tabsRoot.querySelectorAll("[data-voice-tab]").forEach(tab => {
      tab.addEventListener("click", () => setVoiceView(tab.dataset.voiceTab, { scroll: true }));
    });
    tabsRoot.addEventListener("keydown", event => {
      if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
      const tabs = Array.from(tabsRoot.querySelectorAll("[data-voice-tab]"));
      const current = Math.max(0, tabs.indexOf(document.activeElement));
      const next = event.key === "Home" ? 0 : event.key === "End" ? tabs.length - 1
        : (current + (event.key === "ArrowRight" ? 1 : -1) + tabs.length) % tabs.length;
      event.preventDefault();
      setVoiceView(tabs[next].dataset.voiceTab, { focus: true, scroll: true });
    });
    let preferred = "voice";
    try {
      const saved = sessionStorage.getItem("ness_voice_active_view_v1");
      if (["voice", "contacts", "history", "groups", "settings"].includes(saved)) preferred = saved;
    } catch (_) {}
    setVoiceView(preferred);
  }

  function setDisclosureOpen(id, open, options) {
    const disclosure = document.getElementById(id);
    if (!disclosure) return false;
    const ownerView = disclosure.closest("[data-voice-view]");
    if (open && ownerView && ownerView.hidden) setVoiceView(ownerView.dataset.voiceView);
    disclosure.open = Boolean(open);
    persistDisclosurePreferences();
    if (disclosure.open && options && options.scroll) {
      requestAnimationFrame(() => disclosure.scrollIntoView({ behavior: "smooth", block: "nearest" }));
    }
    if (disclosure.open && options && options.focusSummary) {
      requestAnimationFrame(() => {
        const summary = disclosure.querySelector(":scope > summary");
        if (summary) summary.focus({ preventScroll: true });
      });
    }
    return true;
  }

  function canonical(value) {
    if (Array.isArray(value)) return "[" + value.map(canonical).join(",") + "]";
    if (value && typeof value === "object") {
      return "{" + Object.keys(value).sort().map((k) => JSON.stringify(k) + ":" + canonical(value[k])).join(",") + "}";
    }
    return JSON.stringify(value);
  }
  function b64url(bytes) {
    let binary = "";
    const view = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
    for (let i = 0; i < view.length; i++) binary += String.fromCharCode(view[i]);
    return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/g, "");
  }
  function unb64url(text) {
    const value = String(text || "").replace(/-/g, "+").replace(/_/g, "/");
    return Uint8Array.from(atob(value + "=".repeat((4 - value.length % 4) % 4)), c => c.charCodeAt(0));
  }
  function randomToken(length) {
    const bytes = new Uint8Array(length || 24);
    crypto.getRandomValues(bytes);
    return b64url(bytes);
  }
  function recoveryMarkerKey() {
    return identity ? `ness_voice_active_call_v1:${identity.walletId}` : null;
  }
  function persistActiveCallMarker(callId) {
    try {
      const key = recoveryMarkerKey();
      if (key && callId) sessionStorage.setItem(key, String(callId));
    } catch (_) {}
  }
  function readActiveCallMarker() {
    try { const key = recoveryMarkerKey(); return key ? sessionStorage.getItem(key) || "" : ""; }
    catch (_) { return ""; }
  }
  function clearActiveCallMarker(callId) {
    try {
      const key = recoveryMarkerKey();
      if (!key) return;
      if (!callId || sessionStorage.getItem(key) === String(callId)) sessionStorage.removeItem(key);
    } catch (_) {}
  }
  function pendingCallRequestKey(peerId, privacyMode = "direct") {
    const key = `ness_voice_pending_call_v1:${identity.walletId}`;
    try {
      const saved = JSON.parse(sessionStorage.getItem(key) || "null");
      if (saved && saved.peerId === peerId && (saved.privacyMode || "direct") === privacyMode &&
          typeof saved.requestKey === "string" && Date.now() - Number(saved.createdAt || 0) < 180000) return saved.requestKey;
      const requestKey = randomToken(24);
      sessionStorage.setItem(key, JSON.stringify({ peerId, privacyMode, requestKey, createdAt: Date.now() }));
      return requestKey;
    } catch (_) { return randomToken(24); }
  }
  function clearPendingCallRequestKey() {
    try { if (identity) sessionStorage.removeItem(`ness_voice_pending_call_v1:${identity.walletId}`); } catch (_) {}
  }
  function toast(message, type) {
    const region = $("toast-region");
    if (!region) return;
    const el = document.createElement("div");
    el.className = "toast" + (type === "error" ? " error" : type === "success" ? " success" : "");
    el.setAttribute("role", type === "error" ? "alert" : "status");
    el.textContent = String(message == null ? "" : message);
    region.appendChild(el);
    while (region.children.length > 5) region.firstElementChild.remove();
    const duration = type === "error" ? 7000 : 4800;
    window.setTimeout(() => { if (el.isConnected) el.remove(); }, duration);
  }
  function setTabLeadership(isLeader) {
    const changed = tabIsLeader !== Boolean(isLeader);
    tabIsLeader = Boolean(isLeader);
    if (!changed) return;
    if (tabIsLeader) {
      startPresenceService();
      if (!recoveryAttempted) {
        recoveryAttempted = true;
        // Recovery must complete before this tab starts receiving or originating
        // calls. Otherwise a just-restored page can race its own stale session.
        reconcileAfterRestore().catch(err => console.warn("Session recovery:", err.message));
      } else if (tabActiveCall) {
        watchForeignCall();
      } else if (!document.hidden && !currentCall) {
        startIncomingPolling();
      }
    } else {
      stopIncomingPolling("Another NESS Voice tab is coordinating this browser profile.");
      clearInterval(presenceTimer); clearInterval(presenceLookupTimer); clearInterval(foreignCallWatchTimer);
      presenceTimer = presenceLookupTimer = foreignCallWatchTimer = null;
    }
  }
  function scheduleLeadershipRetry() {
    clearTimeout(tabLeadershipRetryTimer);
    if (!identity || document.hidden) return;
    tabLeadershipRetryTimer = setTimeout(startTabLeadership, 1800 + Math.floor(Math.random() * 900));
  }
  function tryStorageLeaseLeadership() {
    if (!identity || document.hidden || tabLeadershipAttempting) return;
    const key = `ness_voice_tab_leader_v1:${identity.walletId}`;
    const now = Date.now();
    try {
      const current = JSON.parse(localStorage.getItem(key) || "null");
      if (current && current.owner !== tabInstanceId && Number(current.expiresAt) > now) {
        setTabLeadership(false);
        scheduleLeadershipRetry();
        return;
      }
      localStorage.setItem(key, JSON.stringify({ owner: tabInstanceId, expiresAt: now + 12000 }));
      const confirmed = JSON.parse(localStorage.getItem(key) || "null");
      if (!confirmed || confirmed.owner !== tabInstanceId) {
        setTabLeadership(false);
        scheduleLeadershipRetry();
        return;
      }
      setTabLeadership(true);
      clearInterval(tabLeadershipLeaseTimer);
      tabLeadershipLeaseTimer = setInterval(() => {
        if (document.hidden || !identity) { releaseTabLeadership(); return; }
        try {
          const latest = JSON.parse(localStorage.getItem(key) || "null");
          if (latest && latest.owner !== tabInstanceId && Number(latest.expiresAt) > Date.now()) {
            clearInterval(tabLeadershipLeaseTimer); tabLeadershipLeaseTimer = null;
            setTabLeadership(false); scheduleLeadershipRetry(); return;
          }
          localStorage.setItem(key, JSON.stringify({ owner: tabInstanceId, expiresAt: Date.now() + 12000 }));
        } catch (_) {
          clearInterval(tabLeadershipLeaseTimer); tabLeadershipLeaseTimer = null;
          setTabLeadership(false);
        }
      }, 4000);
    } catch (_) {
      // When storage APIs are blocked, keep the current page usable. Server-side
      // device/tab binding still prevents two tabs from controlling one call.
      setTabLeadership(true);
    }
  }
  function startTabLeadership() {
    if (!identity || document.hidden || tabLeadershipAttempting || tabIsLeader) return;
    if (navigator.locks && typeof navigator.locks.request === "function") {
      tabLeadershipAttempting = true;
      navigator.locks.request(`ness-voice-profile:${identity.walletId}`, { mode: "exclusive", ifAvailable: true }, async lock => {
        tabLeadershipAttempting = false;
        if (!lock) { scheduleLeadershipRetry(); return; }
        setTabLeadership(true);
        await new Promise(resolve => { tabLeadershipRelease = resolve; });
        tabLeadershipRelease = null;
        setTabLeadership(false);
        scheduleLeadershipRetry();
      }).catch(() => {
        tabLeadershipAttempting = false;
        tryStorageLeaseLeadership();
      });
      return;
    }
    tryStorageLeaseLeadership();
  }
  function releaseTabLeadership(options) {
    const publishOffline = Boolean(options && options.offline);
    clearTimeout(tabLeadershipRetryTimer); tabLeadershipRetryTimer = null;
    if (tabLeadershipRelease) {
      const release = tabLeadershipRelease; tabLeadershipRelease = null; release();
    }
    clearInterval(tabLeadershipLeaseTimer); tabLeadershipLeaseTimer = null;
    if (identity && tabInstanceId) {
      try {
        const key = `ness_voice_tab_leader_v1:${identity.walletId}`;
        const latest = JSON.parse(localStorage.getItem(key) || "null");
        if (latest && latest.owner === tabInstanceId) localStorage.removeItem(key);
      } catch (_) {}
    }
    if (tabIsLeader) {
      if (publishOffline) publishPresence("offline").catch(() => {});
      setTabLeadership(false);
    }
  }
  function ensureTabInstanceId() {
    if (tabInstanceId) return tabInstanceId;
    const tabKey = identity ? `ness_voice_tab_instance_v1:${identity.walletId}` : "ness_voice_tab_instance_v1";
    try {
      const savedTabId = sessionStorage.getItem(tabKey);
      tabInstanceId = savedTabId && /^[A-Za-z0-9_-]{20,80}$/.test(savedTabId) ? savedTabId : randomToken(18);
      sessionStorage.setItem(tabKey, tabInstanceId);
    } catch (_) {
      // A per-page identifier still permits a safe session when storage is blocked.
      tabInstanceId = randomToken(18);
    }
    return tabInstanceId;
  }
  function startCrossTabSync() {
    ensureTabInstanceId();
    if (typeof BroadcastChannel === "function" && !syncChannel) {
      try {
        syncChannel = new BroadcastChannel("ness-voice-sync-v1");
        syncChannel.addEventListener("message", event => handleCrossTabMessage(event.data));
      } catch (_) { syncChannel = null; }
    }
    if (!syncListenersInstalled) {
      window.addEventListener("storage", event => {
        if (event.key === SYNC_STORAGE_KEY && event.newValue) {
          try { handleCrossTabMessage(JSON.parse(event.newValue)); } catch (_) {}
        }
        if (event.key && event.key.startsWith("ness_voice_tab_leader_v1:" ) && !tabIsLeader && !document.hidden) scheduleLeadershipRetry();
      });
      window.addEventListener("pageshow", event => {
        if (event.persisted && identity) {
          if (!syncChannel && typeof BroadcastChannel === "function") startCrossTabSync();
          startTabLeadership();
        }
      });
      window.addEventListener("pagehide", () => {
        releaseTabLeadership({ offline: true });
        if (syncChannel) { syncChannel.close(); syncChannel = null; }
      });
      // Visibility leadership is coordinated by the single lifecycle handler in
      // bootstrap. Keeping one listener avoids order-dependent leader release.
      syncListenersInstalled = true;
    }
    startTabLeadership();
  }
  function publishCrossTabEvent(type, extra) {
    if (!identity || !tabInstanceId) return;
    if (!["contacts_changed", "blocks_changed", "identity_changed", "call_active", "call_ended"].includes(type)) return;
    const message = Object.assign({ version: 1, type, walletId: identity.walletId,
      source: tabInstanceId, nonce: randomToken(8), at: Date.now() }, extra || {});
    if (syncChannel) { try { syncChannel.postMessage(message); } catch (_) {} }
    try { localStorage.setItem(SYNC_STORAGE_KEY, JSON.stringify(message)); } catch (_) {}
  }
  function handleCrossTabMessage(message) {
    if (!message || message.version !== 1 || message.source === tabInstanceId || !identity) return;
    if (message.type === "identity_changed" && message.walletId !== identity.walletId) {
      if (currentCall) endCall().catch(() => finishCall("Identity changed in another tab. Reload the page to protect this session.", false));
      toast("The active identity changed in another NESS Voice tab. Reloading to keep this session consistent.", "error");
      setTimeout(() => window.location.reload(), 700);
      return;
    }
    if (message.walletId !== identity.walletId) return;
    if (message.type === "call_active") {
      tabActiveCall = { callId: String(message.callId || ""), peerId: String(message.peerId || "") };
      stopIncomingPolling("A call is active in another NESS Voice tab.");
      if (tabIsLeader) publishPresence("busy");
      if (!currentCall) { $("start-call").disabled = true; }
      if (tabIsLeader) watchForeignCall();
      return;
    }
    if (message.type === "call_ended") {
      if (!message.callId || (tabActiveCall && tabActiveCall.callId === message.callId)) {
        tabActiveCall = null;
        clearInterval(foreignCallWatchTimer); foreignCallWatchTimer = null;
      }
      if (!currentCall && !tabActiveCall) {
        if (tabIsLeader && !document.hidden) startIncomingPolling();
        if (tabIsLeader) publishPresence(document.hidden ? "away" : "online");
        renderContacts();
        if (tabIsLeader) refreshCallHistory().catch(() => {});
      }
      return;
    }
    if (!["contacts_changed", "blocks_changed"].includes(message.type)) return;
    clearTimeout(syncRefreshTimer);
    syncRefreshTimer = setTimeout(() => {
      if (message.type === "blocks_changed") {
        loadContacts().catch(err => toast("Contact permissions could not be refreshed: " + err.message, "error"));
      } else {
        loadContactsFromLocal().catch(err => toast("The contact list could not be refreshed: " + err.message, "error"));
      }
    }, 80);
  }
  function openDb() {
    return new Promise((resolve, reject) => {
      if (!window.indexedDB) {
        reject(new Error("This browser has disabled local identity storage. Enable site data for NESS SUITE, then reload."));
        return;
      }
      const req = indexedDB.open(DB_NAME, DB_VERSION);
      req.onupgradeneeded = (event) => {
        const db = req.result;
        const tx = req.transaction;
        if (!db.objectStoreNames.contains(STORE_IDENTITY)) {
          db.createObjectStore(STORE_IDENTITY, { keyPath: "id" });
        }
        if (!db.objectStoreNames.contains(STORE_CONTACTS)) {
          const contactsStore = db.createObjectStore(STORE_CONTACTS, { keyPath: ["ownerWalletId", "walletId"] });
          contactsStore.createIndex("by_owner", "ownerWalletId", { unique: false });
        }
        // Version 1 stored contacts globally. Move them under the identity that owned
        // the existing primary key so restoring another identity cannot mix address books.
        if (event.oldVersion < 2 && db.objectStoreNames.contains(STORE_CONTACTS_LEGACY)) {
          const identityRequest = tx.objectStore(STORE_IDENTITY).get("primary");
          identityRequest.onsuccess = () => {
            const ownerWalletId = identityRequest.result && identityRequest.result.walletId;
            if (!ownerWalletId) return;
            const cursorRequest = tx.objectStore(STORE_CONTACTS_LEGACY).openCursor();
            cursorRequest.onsuccess = () => {
              const cursor = cursorRequest.result;
              if (!cursor) return;
              const legacy = cursor.value;
              tx.objectStore(STORE_CONTACTS).put(Object.assign({}, legacy, { ownerWalletId }));
              cursor.continue();
            };
          };
        }
      };
      req.onsuccess = () => {
        const db = req.result;
        db.onversionchange = () => db.close();
        resolve(db);
      };
      req.onerror = () => reject(req.error || new Error("Could not open the local identity vault."));
      req.onblocked = () => reject(new Error("Another NESS Voice tab is blocking local storage setup. Close the other NESS Voice tabs and reload."));
    });
  }
  function idbRequest(store, mode, action) {
    return new Promise((resolve, reject) => {
      if (!idb) { reject(new Error("Local identity storage is not initialized.")); return; }
      let tx, req, result;
      try {
        tx = idb.transaction(store, mode);
        req = action(tx.objectStore(store));
      } catch (err) { reject(err); return; }
      req.onsuccess = () => { result = req.result; };
      req.onerror = () => reject(req.error || new Error("Local storage request failed."));
      tx.oncomplete = () => resolve(result);
      tx.onabort = () => reject(tx.error || req.error || new Error("Local storage transaction aborted."));
      tx.onerror = () => { /* onabort owns the rejection path */ };
    });
  }
  async function createIdentityIfAbsent(rec) { return idbRequest(STORE_IDENTITY, "readwrite", store => store.add(rec)); }
  function voiceIdentityStorage() {
    const storage = window.NessVoiceIdentityStorage;
    if (!storage || typeof storage.compareAndSwapPrimary !== "function" ||
        typeof storage.applyRestore !== "function" || typeof storage.rollbackRestore !== "function" ||
        typeof storage.finalizeRestore !== "function") {
      throw new Error("The NESS Voice identity-storage safeguards are unavailable. Reload before changing identity data.");
    }
    return storage;
  }
  async function loadIdentity() { return idbRequest(STORE_IDENTITY, "readonly", store => store.get("primary")); }
  async function saveContact(contact) {
    if (!identity) throw new Error("Your identity is not ready.");
    const ownerWalletId = identity.walletId;
    const record = Object.assign({}, contact, { ownerWalletId });
    await new Promise((resolve, reject) => {
      let tx, capacityError = null;
      try {
        tx = idb.transaction(STORE_CONTACTS, "readwrite");
        const store = tx.objectStore(STORE_CONTACTS);
        const countRequest = store.index("by_owner").count(ownerWalletId);
        countRequest.onsuccess = () => {
          if (countRequest.result >= MAX_CONTACTS_PER_PROFILE) {
            capacityError = new Error(`This profile has reached the ${MAX_CONTACTS_PER_PROFILE}-contact limit. Remove an unused contact before adding another.`);
            tx.abort();
            return;
          }
          store.add(record);
        };
        countRequest.onerror = () => tx.abort();
      } catch (err) { reject(err); return; }
      tx.oncomplete = () => resolve();
      tx.onabort = () => {
        if (capacityError) { reject(capacityError); return; }
        if (tx.error && tx.error.name === "ConstraintError") {
          reject(new Error("This identity was added in another tab. Your contact list is being refreshed."));
          return;
        }
        reject(tx.error || new Error("The contact could not be saved to this browser profile."));
      };
      tx.onerror = () => {};
    });
    publishCrossTabEvent("contacts_changed");
  }
  async function updateContact(contact) {
    if (!identity) throw new Error("Your identity is not ready.");
    const record = Object.assign({}, contact, { ownerWalletId: identity.walletId });
    await idbRequest(STORE_CONTACTS, "readwrite", store => store.put(record));
    publishCrossTabEvent("contacts_changed");
  }
  async function removeContact(walletId) {
    if (!identity) throw new Error("Your identity is not ready.");
    await idbRequest(STORE_CONTACTS, "readwrite", store => store.delete([identity.walletId, walletId]));
    publishCrossTabEvent("contacts_changed");
  }
  async function loadContactsFromLocal() {
    if (!identity) throw new Error("Your identity is not ready.");
    const all = await idbRequest(STORE_CONTACTS, "readonly", store => store.index("by_owner").getAll(identity.walletId));
    const next = {};
    const invalid = [];
    for (const source of (all || [])) {
      try {
        if (!source || source.ownerWalletId !== identity.walletId || !WALLET_ID_PATTERN.test(String(source.walletId || "")) || source.walletId === identity.walletId) {
          throw new Error("Invalid contact identity record");
        }
        const publicJwk = canonicalJwk(source.publicJwk);
        if (await calcWalletId(publicJwk) !== source.walletId) throw new Error("Contact key does not match its identity");
        const fingerprint = await calcFingerprint(publicJwk);
        if (source.fingerprint && source.fingerprint !== fingerprint) throw new Error("Contact fingerprint mismatch");
        await crypto.subtle.importKey("jwk", publicJwk, { name: "ECDSA", namedCurve: "P-256" }, false, ["verify"]);
        next[source.walletId] = {
          walletId: source.walletId,
          publicJwk,
          fingerprint,
          name: cleanContactName(source.name),
          note: cleanContactNote(source.note),
          addedAt: Number.isFinite(Number(source.addedAt)) && Number(source.addedAt) > 0 ? Number(source.addedAt) : Date.now(),
          fingerprintConfirmedAt: Number.isFinite(Number(source.fingerprintConfirmedAt)) ? Number(source.fingerprintConfirmedAt) : 0
        };
      } catch (_) {
        invalid.push(source && source.walletId);
      }
    }
    contacts = next;
    renderContacts();
    if (invalid.length && !damagedContactsAlerted) {
      damagedContactsAlerted = true;
      toast(`${invalid.length} damaged contact record(s) were hidden. Keep your recovery backup before clearing this site's data.`, "error");
    }
  }
  async function loadContacts() {
    if (!identity) throw new Error("Your identity is not ready.");
    await loadContactsFromLocal();
    const blocks = await postSigned("/api/voip/blocks", {});
    blockedIds = new Set((blocks.blocked_ids || []).filter(value => typeof value === "string" && WALLET_ID_PATTERN.test(value) && value !== identity.walletId));
    renderContacts();
  }
  async function setBlocked(walletId, shouldBlock) {
    if (!WALLET_ID_PATTERN.test(String(walletId || "")) || walletId === identity.walletId) throw new Error("This identity cannot be blocked.");
    if (activeContactOperation) return;
    activeContactOperation = true;
    try {
      const result = await postSigned(shouldBlock ? "/api/voip/block" : "/api/voip/unblock", { blocked_id: walletId });
      if (shouldBlock) blockedIds.add(walletId); else blockedIds.delete(walletId);
      publishCrossTabEvent("blocks_changed");
      renderContacts();
      if (activeContactId === walletId) updateContactDetailActions();
      if (shouldBlock && currentCall && currentCall.peerId === walletId) {
        finishCall("This contact was blocked. The call has ended.", false);
      } else {
        await pollIncoming();
      }
      if (result.active_calls_terminated) toast("The active call with this identity was terminated.");
      else toast(shouldBlock ? "Identity blocked. Future calls will be rejected." : "Identity unblocked.", "success");
    } finally {
      activeContactOperation = false;
      if (activeContactId === walletId) updateContactDetailActions();
    }
  }
  function cleanContactName(value) {
    return Array.from(String(value || "").normalize("NFKC")
      .replace(/[\u0000-\u001F\u007F-\u009F\u202A-\u202E\u2066-\u2069]/g, "")
      .replace(/\s+/g, " ").trim()).slice(0, 48).join("");
  }
  function cleanContactNote(value) {
    return String(value || "").normalize("NFKC")
      .replace(/[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F-\u009F\u202A-\u202E\u2066-\u2069]/g, "")
      .trim().slice(0, 280);
  }
  function contactLabel(walletId, contact) {
    const label = cleanContactName(contact && contact.name);
    return label || shortVoiceId(walletId);
  }
  function hasCallableContacts() {
    return Object.keys(contacts).some(walletId => !blockedIds.has(walletId) && Number(contacts[walletId].fingerprintConfirmedAt) > 0);
  }
  function canonicalJwk(jwk) { return { crv: "P-256", kty: "EC", x: jwk.x, y: jwk.y }; }
  async function calcWalletId(jwk) {
    const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", encoder.encode(canonical(canonicalJwk(jwk)))));
    return "nv_" + b64url(digest.slice(0, 20));
  }
  async function calcFingerprint(jwk) {
    const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", encoder.encode(canonical(canonicalJwk(jwk)))));
    const hex = Array.from(digest).map(v => v.toString(16).padStart(2, "0")).join("").toUpperCase();
    return hex.match(/.{4}/g).join(" ");
  }
  function buildPublicIdentityCode() {
    if (!identity) throw new Error("Your NESS Voice identity is not ready yet.");
    const payload = {
      version: 1,
      wallet_id: identity.walletId,
      public_jwk: canonicalJwk(identity.publicJwk)
    };
    return "NESSVOICE1:" + b64url(encoder.encode(JSON.stringify(payload)));
  }
  function buildContactIdentityCode(contact) {
    if (!contact || !WALLET_ID_PATTERN.test(String(contact.walletId || "")) || !contact.publicJwk) {
      throw new Error("The contact identity is unavailable.");
    }
    const payload = { version: 1, wallet_id: contact.walletId, public_jwk: canonicalJwk(contact.publicJwk) };
    return "NESSVOICE1:" + b64url(encoder.encode(JSON.stringify(payload)));
  }
  function revealIdentityCode(selectText) {
    const area = $("share-area");
    const toggle = $("toggle-identity-code");
    const field = $("identity-code");
    if (!area || !toggle || !field) return;
    area.hidden = false;
    toggle.setAttribute("aria-expanded", "true");
    toggle.textContent = "Hide identity code";
    if (selectText) {
      area.scrollIntoView({ behavior: "smooth", block: "nearest" });
      field.focus();
      field.select();
      field.setSelectionRange(0, field.value.length);
    }
  }
  async function copyText(value) {
    const text = String(value == null ? "" : value);
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      try { await navigator.clipboard.writeText(text); return true; } catch (_) { /* use the local selection fallback */ }
    }
    const field = document.createElement("textarea");
    field.value = text;
    field.setAttribute("readonly", "readonly");
    field.setAttribute("aria-hidden", "true");
    field.className = "voice-copy-fallback-field";
    document.body.appendChild(field);
    field.focus();
    field.select();
    field.setSelectionRange(0, field.value.length);
    let copied = false;
    try { copied = !!document.execCommand && document.execCommand("copy"); } catch (_) { copied = false; }
    field.remove();
    return copied;
  }
  async function copyIdentityCode() {
    if (!identity) {
      toast("Your NESS Voice identity is still being created. Please try again shortly.", "error");
      return;
    }
    const code = buildPublicIdentityCode();
    $("identity-code").value = code;
    const copied = await copyText(code);
    if (copied) {
      toast("Complete identity code copied. It is ready to share.");
      return;
    }
    revealIdentityCode(true);
    toast("The complete identity code is selected. Use the browser's Copy command.", "error");
  }
  function buildIdentityInviteUrl() {
    const url = new URL("/voip", window.location.origin);
    // Keep the public identity in the URL fragment: browsers never send it in
    // the HTTP request or Referer header. The receiving page imports it locally.
    url.hash = new URLSearchParams({ ness_voice_identity: buildPublicIdentityCode() }).toString();
    return url.href;
  }

  async function renderIdentityQr(identityCode) {
    identityQrReady = false;
    const canvas = $("identity-qr-code");
    if (!canvas || !window.QRCode || typeof window.QRCode.toCanvas !== "function") {
      throw new Error("The local QR generator is unavailable. Copy the public identity code instead.");
    }
    const code = String(identityCode || "").trim();
    if (!code.startsWith("NESSVOICE1:") || code.length > 24000) {
      throw new Error("The public identity code is incomplete. Generate it again before sharing.");
    }
    // Encode the portable identity itself. Use Q correction and a deliberately
    // small, white-backed brand mark; the previous oversized plaque obscured
    // too many data modules. The mark is decorative only and never carries data.
    await window.QRCode.toCanvas(canvas, code, {
      errorCorrectionLevel: "Q",
      margin: 6,
      width: 480,
      color: { dark: "#10232b", light: "#ffffff" }
    });
    const ctx = canvas.getContext("2d", { alpha: false });
    if (!ctx) throw new Error("The branded QR canvas is unavailable.");
    const mark = new Image();
    mark.decoding = "async";
    mark.src = "/static/icons/ness-suite-mark-96.png?v=2";
    await new Promise((resolve, reject) => {
      mark.onload = resolve;
      mark.onerror = () => reject(new Error("The NESS brand mark could not be loaded."));
      if (mark.complete && mark.naturalWidth > 0) resolve();
    });
    const plate = 40;
    const center = canvas.width / 2;
    ctx.save();
    ctx.beginPath();
    ctx.arc(center, center, plate / 2, 0, Math.PI * 2);
    ctx.fillStyle = "#ffffff";
    ctx.fill();
    ctx.lineWidth = 2;
    ctx.strokeStyle = "#25a45a";
    ctx.stroke();
    const markSize = 26;
    ctx.drawImage(mark, center - markSize / 2, center - markSize / 2, markSize, markSize);
    ctx.restore();
    identityQrReady = true;
    return canvas;
  }

  async function copyIdentityInvite() {
    const link = buildIdentityInviteUrl();
    const copied = await copyText(link);
    if (copied) {
      $("identity-share-status").textContent = "Invitation link copied. Paste it into the message you send to your contact.";
      toast("NESS Voice invitation link copied.", "success");
    } else {
      $("identity-share-status").textContent = "Clipboard unavailable. Use the public identity code option and copy it manually.";
      toast("Clipboard is unavailable on this browser.", "error");
    }
  }

  async function downloadIdentityQr() {
    const canvas = $("identity-qr-code");
    if (!identityQrReady || !canvas || !canvas.width) throw new Error("The branded QR code is not ready to save. Generate it again or copy the invitation link.");
    const blob = await new Promise(resolve => canvas.toBlob(resolve, "image/png"));
    if (!blob) throw new Error("The QR image could not be exported by this browser.");
    const objectUrl = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = objectUrl;
    anchor.download = `ness-voice-identity-${identity.walletId}.png`;
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    setTimeout(() => URL.revokeObjectURL(objectUrl), 1500);
    $("identity-share-status").textContent = "QR image saved on this device. Send the image through a channel you trust.";
  }

  function setContactQrScannerStatus(message, state) {
    const status = $("contact-qr-scanner-status");
    if (!status) return;
    status.textContent = String(message || "");
    status.dataset.state = state || "info";
  }

  function stopContactQrCamera() {
    if (contactQrScanTimer !== null) {
      window.clearTimeout(contactQrScanTimer);
      contactQrScanTimer = null;
    }
    contactQrScanInFlight = false;
    if (contactQrStream) {
      for (const track of contactQrStream.getTracks()) {
        try { track.stop(); } catch (_) { /* Stream teardown is best-effort per track. */ }
      }
      contactQrStream = null;
    }
    const video = $("contact-qr-video");
    if (video) {
      try { video.pause(); } catch (_) { /* Some embedded engines throw after teardown. */ }
      video.srcObject = null;
    }
    const frame = $("contact-qr-camera-frame");
    const placeholder = $("contact-qr-camera-placeholder");
    if (frame) frame.classList.remove("is-live");
    if (placeholder) placeholder.hidden = false;
  }

  function closeContactQrScanner() {
    stopContactQrCamera();
    contactQrDetector = null;
    const dialog = $("contact-qr-scanner-dialog");
    if (dialog && dialog.open) dialog.close();
  }

  function acceptScannedContactQr(rawValue) {
    const parser = window.NessVoiceQr;
    if (!parser || typeof parser.extractIdentityCode !== "function") {
      setContactQrScannerStatus("The NESS QR verifier did not load. Reload NESS Voice before scanning.", "error");
      return false;
    }
    const result = parser.extractIdentityCode(rawValue, window.location.href);
    if (!result.ok) {
      setContactQrScannerStatus(result.message, "error");
      return false;
    }
    const field = $("contact-code");
    if (!field) return false;
    closeContactQrScanner();
    field.value = result.identityCode;
    field.setAttribute("aria-invalid", "false");
    setContactImportStatus("checking", "NESS QR captured. Checking the public identity and key…");
    field.scrollIntoView({ behavior: "smooth", block: "center" });
    scheduleContactCodeCheck();
    window.setTimeout(() => field.focus({ preventScroll: true }), 180);
    return true;
  }

  function scheduleContactQrScan() {
    if (contactQrScanTimer !== null) window.clearTimeout(contactQrScanTimer);
    if (!contactQrStream || !contactQrDetector || !$("contact-qr-scanner-dialog")?.open) return;
    contactQrScanTimer = window.setTimeout(scanContactQrFrame, 160);
  }

  async function scanContactQrFrame() {
    contactQrScanTimer = null;
    const dialog = $("contact-qr-scanner-dialog");
    const video = $("contact-qr-video");
    if (!dialog || !dialog.open || !contactQrStream || !contactQrDetector || !video) return;
    if (contactQrScanInFlight) { scheduleContactQrScan(); return; }
    if (video.readyState < HTMLMediaElement.HAVE_CURRENT_DATA || !video.videoWidth || !video.videoHeight) {
      scheduleContactQrScan();
      return;
    }
    contactQrScanInFlight = true;
    try {
      const detections = await contactQrDetector.detect(video);
      if (detections && detections.length) {
        const raw = detections.find(item => item && typeof item.rawValue === "string" && item.rawValue.trim());
        if (raw && acceptScannedContactQr(raw.rawValue)) return;
      }
    } catch (_) {
      // Transient camera frames can fail while focus/exposure is adjusting.
    } finally {
      contactQrScanInFlight = false;
    }
    scheduleContactQrScan();
  }

  function cameraPolicyAllowsAccess() {
    const policy = document.permissionsPolicy || document.featurePolicy;
    if (!policy || typeof policy.allowsFeature !== "function") return true;
    try { return policy.allowsFeature("camera"); } catch (_) { return true; }
  }

  async function queryCameraPermissionState() {
    if (!navigator.permissions || typeof navigator.permissions.query !== "function") return "unknown";
    try {
      const permission = await navigator.permissions.query({ name: "camera" });
      return permission && ["granted", "denied", "prompt"].includes(permission.state)
        ? permission.state : "unknown";
    } catch (_) {
      return "unknown";
    }
  }

  function setContactQrPermissionActions(state) {
    const retry = $("retry-contact-qr-camera");
    if (retry) retry.hidden = state !== "retry";
  }

  function cameraFailureMessage(error, permissionState) {
    const name = error && error.name;
    const nativeShell = window.NessNativeShellContext === true;
    if (name === "NotAllowedError" || name === "PermissionDeniedError" || permissionState === "denied") {
      if (nativeShell) {
        return "Your device did not grant camera access. Tap Request camera access to try again. If access was blocked earlier, open the system app-permission settings for NESS SUITE, allow Camera, then retry. Available controls depend on the operating system.";
      }
      const browser = getDeviceNotificationContext().browser;
      return browser + " did not grant camera access. The first scan should show a permission prompt. If access was blocked earlier, open this browser’s site permissions for NESS SUITE, allow camera access, then retry.";
    }
    if (name === "NotFoundError" || name === "DevicesNotFoundError") {
      return "No usable camera was found on this device. Choose a saved QR image or enter the public identity code instead.";
    }
    if (name === "NotReadableError" || name === "TrackStartError") {
      return "The camera is busy in another app. Close other camera apps and request access again.";
    }
    if (name === "OverconstrainedError") {
      return "The rear camera could not be selected. Check camera availability and try again.";
    }
    if (!window.isSecureContext) {
      return "Camera scanning requires a secure HTTPS connection. Open the official NESS SUITE address and try again.";
    }
    return "The camera could not be started. Check the camera permission for NESS SUITE and try again.";
  }

  async function startContactQrCamera() {
    const dialog = $("contact-qr-scanner-dialog");
    if (!dialog || !dialog.open) return;
    if (contactQrCameraRequestPromise) return contactQrCameraRequestPromise;
    contactQrCameraRequestPromise = (async () => {
      stopContactQrCamera();
      setContactQrPermissionActions("hidden");
      const video = $("contact-qr-video");
      const frame = $("contact-qr-camera-frame");
      const placeholder = $("contact-qr-camera-placeholder");
      if (video) video.srcObject = null;
      if (frame) frame.classList.remove("is-live");
      if (placeholder) placeholder.hidden = false;

      if (!window.isSecureContext || !navigator.mediaDevices || typeof navigator.mediaDevices.getUserMedia !== "function") {
        setContactQrScannerStatus(cameraFailureMessage({ name: "SecurityError" }), "error");
        setContactQrPermissionActions("retry");
        return;
      }
      if (!cameraPolicyAllowsAccess()) {
        setContactQrScannerStatus("NESS SUITE's server security policy is blocking camera access before the device can show a permission prompt. Reload the updated NESS SUITE page; camera access is permitted only inside NESS Voice.", "error");
        return;
      }
      if (typeof window.BarcodeDetector !== "function") {
        $("choose-contact-qr-image").disabled = true;
        setContactQrScannerStatus("This browser has no built-in QR decoder. Camera scanning and QR-image decoding are unavailable here; enter the public identity code instead.", "error");
        return;
      }
      $("choose-contact-qr-image").disabled = false;

      try {
        contactQrDetector = new window.BarcodeDetector({ formats: ["qr_code"] });
      } catch (_) {
        contactQrDetector = null;
        $("choose-contact-qr-image").disabled = true;
        setContactQrScannerStatus("This browser could not initialize its QR decoder. Enter the public identity code instead.", "error");
        return;
      }

      setContactQrScannerStatus(
        window.NessNativeShellContext === true
          ? "Android will ask whether NESS SUITE may use the camera. Choose Allow to begin QR scanning."
          : "Your browser will ask whether NESS SUITE may use the camera. Choose Allow to begin QR scanning.",
        "info"
      );

      // Start getUserMedia immediately from the explicit Scan/Retry tap. Do not
      // await a capability query first: the browser must be able to present its
      // permission prompt in direct response to this user action.
      const streamPromise = navigator.mediaDevices.getUserMedia({
        audio: false,
        video: { facingMode: { ideal: "environment" }, width: { ideal: 1280 }, height: { ideal: 720 } }
      });
      const formatsPromise = typeof window.BarcodeDetector.getSupportedFormats === "function"
        ? window.BarcodeDetector.getSupportedFormats().catch(() => ["qr_code"])
        : Promise.resolve(["qr_code"]);
      const [stream, formats] = await Promise.all([streamPromise, formatsPromise]);
      if (!Array.isArray(formats) || !formats.includes("qr_code")) {
        for (const track of stream.getTracks()) { try { track.stop(); } catch (_) {} }
        contactQrDetector = null;
        setContactQrScannerStatus("The camera opened, but this browser cannot decode QR codes. Choose a saved QR image or enter the identity code instead.", "error");
        return;
      }
      if (!dialog.open) {
        for (const track of stream.getTracks()) { try { track.stop(); } catch (_) {} }
        contactQrDetector = null;
        return;
      }
      contactQrStream = stream;
      video.srcObject = stream;
      video.muted = true;
      video.playsInline = true;
      await video.play();
      if (!dialog.open) { stopContactQrCamera(); return; }
      if (placeholder) placeholder.hidden = true;
      if (frame) frame.classList.add("is-live");
      setContactQrScannerStatus("Camera ready. Hold their NESS QR inside the frame; scanning happens on this device.", "ready");
      scheduleContactQrScan();
    })().catch(async error => {
      stopContactQrCamera();
      const permissionState = await queryCameraPermissionState();
      setContactQrScannerStatus(cameraFailureMessage(error, permissionState), "error");
      setContactQrPermissionActions(error && (error.name === "NotAllowedError" || error.name === "PermissionDeniedError") ? "retry" : "hidden");
    }).finally(() => {
      contactQrCameraRequestPromise = null;
    });
    return contactQrCameraRequestPromise;
  }

  async function openContactQrScanner() {
    const dialog = $("contact-qr-scanner-dialog");
    if (!dialog) throw new Error("The NESS QR scanner interface is unavailable. Reload NESS Voice.");
    if (dialog.open) return;
    stopContactQrCamera();
    contactQrDetector = null;
    $("contact-qr-image").value = "";
    setContactQrPermissionActions("hidden");
    const video = $("contact-qr-video");
    if (video) video.srcObject = null;
    const frame = $("contact-qr-camera-frame");
    const placeholder = $("contact-qr-camera-placeholder");
    if (frame) frame.classList.remove("is-live");
    if (placeholder) placeholder.hidden = false;
    dialog.showModal();
    await startContactQrCamera();
  }

  async function decodeContactQrImage(file) {
    if (!file) return;
    if (!contactQrDetector) {
      setContactQrScannerStatus("QR image decoding is unavailable in this browser. Paste the complete public identity code instead.", "error");
      return;
    }
    if (!/^image\//i.test(file.type) || file.size > 12 * 1024 * 1024) {
      setContactQrScannerStatus("Choose an image file up to 12 MB containing a clear NESS QR code.", "error");
      return;
    }
    setContactQrScannerStatus("Reading the selected QR image locally…", "info");
    let bitmap = null;
    try {
      if (typeof createImageBitmap !== "function") throw new Error("Image decoding is not available in this browser.");
      bitmap = await createImageBitmap(file);
      const detections = await contactQrDetector.detect(bitmap);
      const found = (detections || []).find(item => item && typeof item.rawValue === "string" && item.rawValue.trim());
      if (!found) {
        setContactQrScannerStatus("No QR code was found in that image. Choose a sharper image showing the whole NESS QR.", "error");
        return;
      }
      acceptScannedContactQr(found.rawValue);
    } catch (error) {
      setContactQrScannerStatus(error && error.message ? error.message : "That image could not be decoded. Try another image or paste the identity code.", "error");
    } finally {
      if (bitmap && typeof bitmap.close === "function") bitmap.close();
    }
  }

  function focusContactCode() {
    const field = $("contact-code");
    if (!field) return;
    field.scrollIntoView({ behavior: "smooth", block: "center" });
    window.setTimeout(() => field.focus({ preventScroll: true }), 180);
  }

  async function shareIdentity() {
    if (!identity) {
      toast("Your identity is not ready yet.", "error");
      return;
    }
    const dialog = $("identity-share-dialog");
    const status = $("identity-share-status");
    const canvas = $("identity-qr-code");
    identityQrReady = false;
    $("download-identity-qr").disabled = true;
    if (canvas) {
      const context = canvas.getContext("2d");
      if (context) context.clearRect(0, 0, canvas.width, canvas.height);
    }
    status.textContent = "Generating your public identity QR code locally…";
    try {
      await renderIdentityQr(buildPublicIdentityCode());
      $("download-identity-qr").disabled = !identityQrReady;
      status.textContent = "Ready. This QR contains your portable public identity code; it is not tied to this domain or tunnel URL.";
      if (!dialog.open) dialog.showModal();
      $("close-identity-share").focus();
    } catch (err) {
      $("download-identity-qr").disabled = true;
      status.textContent = err.message || "QR generation failed. You can still copy the public identity code.";
      if (!dialog.open) dialog.showModal();
    }
  }
  async function signObject(privateKey, obj) {
    const sig = await crypto.subtle.sign({ name: "ECDSA", hash: "SHA-256" }, privateKey, encoder.encode(canonical(obj)));
    return b64url(sig);
  }
  async function importPrivateKey(jwk) {
    return crypto.subtle.importKey("jwk", jwk, { name: "ECDSA", namedCurve: "P-256" }, false, ["sign"]);
  }
  const VOICE_KEY_ENVELOPE_FORMAT = "NESS-VOICE-PRIVATE-KEY";
  const VOICE_KEY_ENVELOPE_VERSION = 1;

  async function ensureSharedNessVault() {
    if (window.__NESS_SUITE_VAULT_ORPHANED) {
      throw new Error("NESS SUITE detected encrypted data without its matching local vault. Voice identity writes are blocked to protect recoverable data. Return to the original browser profile or restore the matching vault; do not clear site data.");
    }
    const vault = window.NessVault;
    if (!vault || typeof vault.ensureVault !== "function" || typeof vault.encryptJson !== "function" ||
        typeof vault.decryptJson !== "function" || typeof vault.isUnlocked !== "function") {
      throw new Error("The shared NESS Vault is unavailable. Reload NESS SUITE after its security components finish loading.");
    }
    if (!vault.isUnlocked()) {
      const result = await vault.ensureVault();
      if (!result || result.ok !== true || !vault.isUnlocked()) {
        if (result && result.needPassphrase) {
          throw new Error("The shared NESS Vault is passphrase-locked. Unlock it in a supported NESS Vault session before opening NESS Voice. No replacement vault or identity was created.");
        }
        throw new Error((result && result.error) || "The shared NESS Vault could not be unlocked. Voice identity access is blocked.");
      }
    }
    return vault;
  }

  async function createLocalVault(privateJwk, walletId) {
    if (typeof walletId !== "string" || !WALLET_ID_PATTERN.test(walletId)) {
      throw new Error("Cannot protect a Voice private key without a valid identity identifier.");
    }
    const vault = await ensureSharedNessVault();
    const sealed = await vault.encryptJson({
      format: VOICE_KEY_ENVELOPE_FORMAT,
      version: VOICE_KEY_ENVELOPE_VERSION,
      wallet_id: walletId,
      private_jwk: privateJwk
    });
    return {
      format: VOICE_KEY_ENVELOPE_FORMAT,
      version: VOICE_KEY_ENVELOPE_VERSION,
      walletId,
      sealed
    };
  }

  async function decryptLocalPrivate(rec) {
    if (rec && rec.privateKeyEnvelope) {
      const envelope = rec.privateKeyEnvelope;
      if (envelope.format !== VOICE_KEY_ENVELOPE_FORMAT || envelope.version !== VOICE_KEY_ENVELOPE_VERSION ||
          envelope.walletId !== rec.walletId || !envelope.sealed) {
        throw new Error("The stored NESS Voice key envelope is malformed or bound to another identity.");
      }
      const vault = await ensureSharedNessVault();
      const payload = await vault.decryptJson(envelope.sealed);
      if (!payload || payload.format !== VOICE_KEY_ENVELOPE_FORMAT ||
          payload.version !== VOICE_KEY_ENVELOPE_VERSION || payload.wallet_id !== rec.walletId || !payload.private_jwk) {
        throw new Error("The decrypted Voice key does not match its protected identity envelope.");
      }
      return payload.private_jwk;
    }

    // One-time compatibility reader for records created before Voice used the
    // shared NessVault. This path is read-only: every successful load is migrated
    // to privateKeyEnvelope before the old CryptoKey/blob fields are discarded.
    if (rec && rec.privateBlob && rec.vaultKey) {
      const clear = await crypto.subtle.decrypt(
        { name: "AES-GCM", iv: unb64url(rec.privateBlob.iv) },
        rec.vaultKey,
        unb64url(rec.privateBlob.ciphertext)
      );
      return JSON.parse(decoder.decode(clear));
    }
    throw new Error("No recoverable encrypted private key was found for this NESS Voice identity. Restore its encrypted identity backup.");
  }

  async function validateAndImportIdentityPrivateKey(walletId, publicJwk, privateJwk) {
    const normalizedPublic = canonicalJwk(publicJwk);
    if (!privateJwk || privateJwk.kty !== "EC" || privateJwk.crv !== "P-256" ||
        typeof privateJwk.d !== "string" || !/^[A-Za-z0-9_-]{43}$/.test(privateJwk.d) ||
        privateJwk.x !== normalizedPublic.x || privateJwk.y !== normalizedPublic.y) {
      throw new Error("The protected private key is malformed or does not match the public identity.");
    }
    if (await calcWalletId(normalizedPublic) !== walletId) {
      throw new Error("The stored Voice identity checksum does not match its public key.");
    }
    const privateKey = await importPrivateKey(privateJwk);
    const publicKey = await crypto.subtle.importKey("jwk", normalizedPublic,
      { name: "ECDSA", namedCurve: "P-256" }, false, ["verify"]);
    const challenge = { purpose: "NESS-VOICE-LOCAL-KEYPAIR-CHECK-v1", nonce: randomToken(24) };
    const signature = await signObject(privateKey, challenge);
    const valid = await crypto.subtle.verify(
      { name: "ECDSA", hash: "SHA-256" }, publicKey,
      unb64url(signature), encoder.encode(canonical(challenge))
    );
    if (!valid) throw new Error("The recovered private key does not control the public Voice identity.");
    return privateKey;
  }

  async function activateStoredIdentity(saved) {
    if (!saved || saved.id !== "primary" || !saved.walletId || !saved.publicJwk) {
      throw new Error("The local NESS Voice identity record is incomplete. Restore a valid encrypted recovery backup.");
    }
    const publicJwk = canonicalJwk(saved.publicJwk);
    if (await calcWalletId(publicJwk) !== saved.walletId) {
      throw new Error("Local identity integrity check failed. Restore a valid recovery backup.");
    }
    const privateJwk = await decryptLocalPrivate(saved);
    const privateKey = await validateAndImportIdentityPrivateKey(saved.walletId, publicJwk, privateJwk);
    let device = saved.deviceId;
    if (!device) device = randomToken(24);

    const hasLegacyFields = Object.prototype.hasOwnProperty.call(saved, "vaultKey") ||
      Object.prototype.hasOwnProperty.call(saved, "privateBlob") || Object.prototype.hasOwnProperty.call(saved, "privateKey");
    const needsMigration = !saved.privateKeyEnvelope || hasLegacyFields || !saved.deviceId;
    let privateKeyEnvelope = saved.privateKeyEnvelope;
    let pendingRestoreId = saved.pendingRestoreId || null;
    if (needsMigration) {
      if (!privateKeyEnvelope || hasLegacyFields) privateKeyEnvelope = await createLocalVault(privateJwk, saved.walletId);
      const migrated = {
        id: "primary",
        walletId: saved.walletId,
        publicJwk,
        keyStorageVersion: 2,
        privateKeyEnvelope,
        deviceId: device,
        createdAt: Number.isFinite(Number(saved.createdAt)) ? Number(saved.createdAt) : Date.now(),
        migratedAt: hasLegacyFields || !saved.privateKeyEnvelope ? Date.now() : (saved.migratedAt || undefined),
        restoredAt: Number.isFinite(Number(saved.restoredAt)) ? Number(saved.restoredAt) : undefined,
        pendingRestoreId: pendingRestoreId || undefined
      };
      // Compare-and-swap in a single IndexedDB readwrite transaction. A stale
      // tab can never overwrite a newer identity or another tab's completed migration.
      const result = await voiceIdentityStorage().compareAndSwapPrimary(idb, saved, migrated);
      if (result.status === "migrated" || result.status === "already-migrated") {
        const winner = result.record;
        if (!winner || !winner.privateKeyEnvelope) throw new Error("The identity migration completed without a usable NESS Vault envelope.");
        privateKeyEnvelope = winner.privateKeyEnvelope;
        device = winner.deviceId;
        pendingRestoreId = winner.pendingRestoreId || null;
      } else if (result.status === "conflict") {
        throw new Error("The active NESS Voice identity changed in another tab during migration. Reload before continuing.");
      } else if (result.status === "missing") {
        throw new Error("The local NESS Voice identity was removed during migration. Restore a verified recovery backup.");
      } else {
        throw new Error("The legacy NESS Voice identity could not be migrated safely. The original record was preserved; restore its verified recovery backup if necessary.");
      }
    }
    return { walletId: saved.walletId, publicJwk, privateKey, privateKeyEnvelope, deviceId: device, pendingRestoreId };
  }
  async function registerIdentity() {
    const proofNonce = randomToken(24);
    const proofPayload = { wallet_id: identity.walletId, public_jwk: canonicalJwk(identity.publicJwk), proof_nonce: proofNonce, purpose: "NESS-VOICE-IDENTITY-REGISTRATION-v1" };
    const proof = await signObject(identity.privateKey, proofPayload);
    const response = await fetch("/api/voip/identity", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ wallet_id: identity.walletId, public_jwk: canonicalJwk(identity.publicJwk), proof_nonce: proofNonce, proof })
    });
    const body = await response.json();
    if (!response.ok || !body.success) throw new Error(body.error || "Identity registration failed");
    identity.fingerprint = body.fingerprint;
    return body;
  }
  async function createIdentity() {
    await ensureSharedNessVault();
    const pair = await crypto.subtle.generateKey({ name: "ECDSA", namedCurve: "P-256" }, true, ["sign", "verify"]);
    const publicJwk = canonicalJwk(await crypto.subtle.exportKey("jwk", pair.publicKey));
    const privateJwk = await crypto.subtle.exportKey("jwk", pair.privateKey);
    const walletId = await calcWalletId(publicJwk);
    const privateKey = await validateAndImportIdentityPrivateKey(walletId, publicJwk, privateJwk);
    const privateKeyEnvelope = await createLocalVault(privateJwk, walletId);
    const record = {
      id: "primary", walletId, publicJwk, keyStorageVersion: 2, privateKeyEnvelope,
      deviceId: randomToken(24), createdAt: Date.now()
    };
    try {
      // add(), not put(), ensures two tabs opened simultaneously cannot overwrite each other's identity.
      await createIdentityIfAbsent(record);
      identity = { walletId, publicJwk, privateKey, privateKeyEnvelope, deviceId: record.deviceId };
      deviceId = record.deviceId;
    } catch (err) {
      if (err && err.name === "ConstraintError") {
        const winner = await loadIdentity();
        if (!winner) throw new Error("Identity creation raced with another tab. Reload NESS Voice and try again.");
        identity = await activateStoredIdentity(winner);
        deviceId = identity.deviceId;
      } else {
        throw err;
      }
    }
    await registerIdentity();
  }
  function presentStandaloneIdentityGate() {
    const shell = document.querySelector(".voice-shell");
    if (shell) shell.inert = true;
    showModal("installed-identity-gate");
  }
  function completeStandaloneIdentityGate() {
    standaloneIdentityGateActive = false;
    const shell = document.querySelector(".voice-shell");
    if (shell) shell.inert = false;
    const gate = $("installed-identity-gate");
    if (gate && !gate.hidden) hideModal("installed-identity-gate", true);
    if (typeof standaloneIdentityGateResolve === "function") {
      const resolve = standaloneIdentityGateResolve;
      standaloneIdentityGateResolve = null;
      resolve(true);
    }
  }
  function waitForStandaloneIdentityChoice() {
    return new Promise((resolve, reject) => {
      standaloneIdentityGateActive = true;
      standaloneIdentityGateResolve = resolve;
      const create = $("installed-create-identity");
      const restore = $("installed-restore-identity");
      const restoreFile = $("installed-restore-file");
      if (!create || !restore || !restoreFile) { standaloneIdentityGateActive = false; reject(new Error("Installed identity recovery controls are unavailable.")); return; }
      restore.onclick = () => restoreFile.click();
      create.onclick = async () => {
        create.disabled = true;
        restore.disabled = true;
        restoreFile.disabled = true;
        try {
          await createIdentity();
          completeStandaloneIdentityGate();
        } catch (err) {
          create.disabled = false;
          restore.disabled = false;
          restoreFile.disabled = false;
          toast(err.message || "Could not create the new identity.", "error");
        }
      };
      presentStandaloneIdentityGate();
    });
  }
  async function finalizePendingIdentityRestore() {
    if (!identity || !identity.pendingRestoreId) return true;
    try {
      const finalized = await voiceIdentityStorage().finalizeRestore(idb, identity.walletId, identity.pendingRestoreId);
      if (finalized) identity.pendingRestoreId = null;
      return finalized;
    } catch (error) {
      // Retain the marker; idempotent registration on the next boot can finalize it.
      console.warn("Voice identity recovery finalization is pending:", error.message);
      return false;
    }
  }
  async function initializeIdentity() {
    if (!window.crypto || !crypto.subtle || !window.indexedDB) {
      throw new Error("This browser does not provide the secure cryptography and local storage required by NESS Voice. Use an up-to-date browser over HTTPS or localhost.");
    }
    await ensureSharedNessVault();
    let saved = await loadIdentity();
    if (!saved && isStandaloneDisplayMode()) {
      // Standalone contexts can have distinct origin storage on some platforms.
      // Never silently mint a second identity merely because the app was installed.
      await waitForStandaloneIdentityChoice();
      saved = await loadIdentity();
    }
    if (!saved && !identity) {
      await createIdentity();
    } else if (saved) {
      identity = await activateStoredIdentity(saved);
      deviceId = identity.deviceId;
      await registerIdentity();
      await finalizePendingIdentityRestore();
    }
    if (!identity) throw new Error("The NESS Voice identity could not be initialized.");
    $("my-fingerprint").textContent = await calcFingerprint(identity.publicJwk);
    $("identity-status").textContent = "Active in this profile";
    $("service-state").textContent = "Cryptographic identity ready";
    $("service-detail").textContent = config.ip_masking && config.ip_masking.available
      ? "Identity ready · paid relay available"
      : "Identity ready · direct ICE may reveal network IP";
    $("service-orb").classList.add("ready");
    $("identity-code").value = buildPublicIdentityCode();
    $("start-call").disabled = true;
    return identity;
  }
  async function refreshStorageProtectionStatus() {
    const status = $("storage-protection-status");
    const button = $("protect-storage");
    if (!status || !button) return;
    const summary = $("storage-protection-summary");
    const setSummary = (label, state) => {
      if (!summary) return;
      summary.textContent = label;
      summary.dataset.state = state;
    };
    if (!navigator.storage || typeof navigator.storage.persisted !== "function") {
      status.textContent = "This browser does not expose persistent-storage controls. Create and keep a recovery backup.";
      setSummary("Backup recommended", "unsupported");
      button.disabled = true;
      return;
    }
    try {
      const persisted = await navigator.storage.persisted();
      status.textContent = persisted
        ? "Browser storage eviction protection is active. This is not a backup."
        : "Browser storage may be cleared by the browser or by clearing site data. A recovery backup is essential.";
      setSummary(persisted ? "Storage protected" : "Backup recommended", persisted ? "protected" : "unprotected");
      button.disabled = persisted || typeof navigator.storage.persist !== "function";
      button.textContent = persisted ? "Storage protected" : "Request storage protection";
    } catch (_) {
      status.textContent = "Storage protection status is unavailable. Keep a recovery backup.";
      setSummary("Status unavailable", "unknown");
      button.disabled = typeof navigator.storage.persist !== "function";
    }
  }
  async function requestStorageProtection() {
    const button = $("protect-storage");
    if (!navigator.storage || typeof navigator.storage.persist !== "function") {
      toast("Persistent storage is not supported by this browser. Create a recovery backup instead.", "error");
      return;
    }
    button.disabled = true;
    try {
      const granted = await navigator.storage.persist();
      await refreshStorageProtectionStatus();
      toast(granted
        ? "Browser storage protection was granted. Keep a separate recovery backup too."
        : "The browser did not grant persistent storage. Your identity still works, but a recovery backup is strongly recommended.", granted ? "success" : "error");
    } catch (_) {
      button.disabled = false;
      toast("The browser could not change storage protection. Create a recovery backup.", "error");
    }
  }
  async function signedPayload(extra, path) {
    if (!identity) throw new Error("Identity not ready");
    const payload = Object.assign({}, extra || {}, {
      wallet_id: identity.walletId,
      ...(deviceId ? { device_id: deviceId } : {}),
      ...(tabInstanceId ? { tab_id: tabInstanceId } : {}),
      method: "POST",
      path,
      timestamp: Math.floor(Date.now() / 1000),
      nonce: randomToken(18)
    });
    payload.signature = await signObject(identity.privateKey, payload);
    return payload;
  }
  async function postSigned(url, extra, options) {
    const target = new URL(url, location.origin);
    if (target.origin !== location.origin) throw new Error("Refusing cross-origin signed request");
    const payload = await signedPayload(extra, target.pathname);
    const timeoutMs = Number(options && options.timeoutMs);
    const controller = timeoutMs > 0 && typeof AbortController === "function"
      ? new AbortController() : null;
    const request = (async () => {
      const response = await fetch(target.pathname, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
        cache: "no-store",
        credentials: "same-origin",
        ...(controller ? { signal: controller.signal } : {})
      });
      let body;
      try { body = await response.json(); } catch (_) { throw new Error("Invalid server response"); }
      if (!response.ok || !body.success) {
        const error = new Error(body.error || "Request failed");
        error.status = response.status;
        error.code = body.error_code || body.code || null;
        error.retryAfter = body.retry_after || response.headers.get("Retry-After") || null;
        throw error;
      }
      return body;
    })();
    if (!(timeoutMs > 0)) return request;
    let timeoutHandle;
    const timeout = new Promise((_, reject) => {
      timeoutHandle = setTimeout(() => {
        if (controller) controller.abort();
        const error = new Error("The server did not confirm the request before the timeout.");
        error.code = "NESS_REQUEST_TIMEOUT";
        error.status = 0;
        reject(error);
      }, timeoutMs);
    });
    try {
      return await Promise.race([request, timeout]);
    } finally {
      clearTimeout(timeoutHandle);
    }
  }

  // Narrow signed API bridge used by the separate conference UI module.
  // It deliberately exposes no key material and cannot sign requests outside
  // the conference namespace or to another origin.
  window.NessVoiceConferenceApi = Object.freeze({
    ready: () => Boolean(identity && deviceId && tabInstanceId),
    post: (path, payload, options) => {
      if (typeof path !== "string") throw new Error("Invalid conference API path");
      const target = new URL(path, location.origin);
      if (target.origin !== location.origin || !(target.pathname.startsWith("/api/voip/conferences/") || target.pathname.startsWith("/api/voip/group-subscription/"))) {
        throw new Error("Conference API bridge rejected a non-voice-conference route");
      }
      return postSigned(target.pathname, payload || {}, options || { timeoutMs: 9000 });
    }
  });

  function setCallAudioStatus(message, state) {
    const node = $("call-audio-status");
    if (!node) return;
    node.textContent = String(message || "");
    node.dataset.state = state || "notice";
  }
  function persistCallRingtonePreference(enabled) {
    callRingtoneEnabled = Boolean(enabled);
    try {
      if (callRingtoneEnabled) localStorage.setItem(CALL_RING_PREF_KEY, "1");
      else localStorage.removeItem(CALL_RING_PREF_KEY);
    } catch (_) {
      if (callRingtoneEnabled) setCallAudioStatus("This installation could not save the in-app ringtone preference. Test the ringtone again after reloading.", "warning");
    }
    refreshCallAudioControls();
  }
  function refreshCallAudioControls() {
    const enable = $("enable-call-audio"), disable = $("disable-call-audio"), testAlert = $("test-device-alert");
    const backgroundTest = $("test-background-call-delivery");
    if (enable) {
      enable.hidden = callRingtoneEnabled;
      enable.disabled = !(window.AudioContext || window.webkitAudioContext);
    }
    if (disable) disable.hidden = !callRingtoneEnabled;
    if (testAlert) {
      const canNotify = Boolean(voiceServiceWorkerRegistration && "Notification" in window && Notification.permission === "granted");
      testAlert.disabled = !canNotify;
      testAlert.title = canNotify ? "Preview the local notification presentation on this device" : "Allow notifications for NESS SUITE first";
    }
    if (backgroundTest) {
      const canTestRemote = Boolean(voicePushSetupReady && voicePushEndpointRegistered &&
        "Notification" in window && Notification.permission === "granted" && identity);
      backgroundTest.disabled = !canTestRemote;
      backgroundTest.title = canTestRemote
        ? "Send one background alert to this NESS SUITE installation"
        : "Complete call-notification setup on this installation first";
    }
  }
  function buildCallRingtoneBuffer(context, style) {
    const selected = ["classic", "bright", "soft"].includes(style) ? style : "classic";
    const cached = callRingtoneBuffers[selected];
    if (cached && cached.sampleRate === context.sampleRate) return cached;
    const duration = 3.6;
    const frameCount = Math.max(1, Math.floor(context.sampleRate * duration));
    const buffer = context.createBuffer(1, frameCount, context.sampleRate);
    const samples = buffer.getChannelData(0);
    const profiles = {
      classic: { bursts: [[0.04, 0.43], [0.60, 0.99]], frequencies: [440, 480], amplitude: 0.34 },
      bright: { bursts: [[0.04, 0.20], [0.27, 0.43], [0.62, 0.78], [0.85, 1.01]], frequencies: [660, 880], amplitude: 0.30 },
      soft: { bursts: [[0.04, 0.32], [0.44, 0.74]], frequencies: [523.25, 659.25], amplitude: 0.30 }
    };
    const profile = profiles[selected];
    for (let i = 0; i < frameCount; i += 1) {
      const time = i / context.sampleRate;
      let envelope = 0;
      for (const burst of profile.bursts) {
        if (time >= burst[0] && time <= burst[1]) {
          const attack = Math.min(1, (time - burst[0]) / 0.025);
          const release = Math.min(1, (burst[1] - time) / 0.055);
          envelope = Math.max(envelope, Math.max(0, Math.min(attack, release)));
        }
      }
      const tone = (Math.sin(2 * Math.PI * profile.frequencies[0] * time) +
        Math.sin(2 * Math.PI * profile.frequencies[1] * time)) * 0.5;
      samples[i] = envelope * profile.amplitude * tone;
    }
    callRingtoneBuffers[selected] = buffer;
    return buffer;
  }

  function buildOutgoingRingbackBuffer(context, phase) {
    const mode = phase === "ringing" ? "ringing" : phase === "alerted" ? "alerted" : "calling";
    const duration = 6;
    const frameCount = Math.max(1, Math.floor(context.sampleRate * duration));
    const buffer = context.createBuffer(1, frameCount, context.sampleRate);
    const samples = buffer.getChannelData(0);
    const bursts = mode === "ringing"
      ? [[0.08, 1.55]]
      : mode === "alerted"
        ? [[0.06, 0.27], [0.39, 0.60], [3.06, 3.27], [3.39, 3.60]]
        : [[0.06, 0.34], [0.57, 0.85], [3.06, 3.34], [3.57, 3.85]];
    const frequencies = mode === "ringing" ? [440, 480] : mode === "alerted" ? [660, 740] : [480, 0];
    for (let i = 0; i < frameCount; i += 1) {
      const time = i / context.sampleRate;
      let envelope = 0;
      for (const burst of bursts) {
        // Repeat short call/alert pulses every 6 seconds; real ringback uses a
        // longer cadence so the caller hears the recipient-confirmed state.
        const local = time % duration;
        if (local >= burst[0] && local <= burst[1]) {
          const attack = Math.min(1, (local - burst[0]) / 0.018);
          const release = Math.min(1, (burst[1] - local) / 0.035);
          envelope = Math.max(envelope, Math.max(0, Math.min(attack, release)));
        }
      }
      const first = Math.sin(2 * Math.PI * frequencies[0] * time);
      const second = frequencies[1] ? Math.sin(2 * Math.PI * frequencies[1] * time) : 0;
      samples[i] = envelope * (mode === "ringing" ? 0.24 : 0.19) * (first + second) * (frequencies[1] ? 0.5 : 0.75);
    }
    return buffer;
  }

  async function stopOutgoingRingback() {
    const active = activeOutgoingRingback;
    if (!active) return false;
    activeOutgoingRingback = null;
    try { active.source.stop(); } catch (_) {}
    try { active.source.disconnect(); active.gain.disconnect(); } catch (_) {}
    return true;
  }

  async function setOutgoingRingback(phase, suppliedContext) {
    if (!currentCall || currentCall.role !== "caller") return false;
    if (!phase) return stopOutgoingRingback();
    const normalized = ["calling", "alerted", "ringing"].includes(phase) ? phase : "calling";
    if (activeOutgoingRingback && activeOutgoingRingback.phase === normalized) return true;
    await stopOutgoingRingback();
    let context = suppliedContext || callRingtoneContext;
    if (!context || context.state !== "running") return false;
    const source = context.createBufferSource();
    const gain = context.createGain();
    source.buffer = buildOutgoingRingbackBuffer(context, normalized);
    source.loop = true;
    gain.gain.value = 0.72;
    source.connect(gain);
    gain.connect(context.destination);
    try { source.start(); } catch (_) {
      try { source.disconnect(); gain.disconnect(); } catch (_) {}
      return false;
    }
    activeOutgoingRingback = { callId: String(currentCall.id), phase: normalized, source, gain };
    currentCall.ringbackPhase = normalized;
    return true;
  }

  function getCallRingtoneContext() {
    const AudioContextClass = window.AudioContext || window.webkitAudioContext;
    if (!AudioContextClass) throw new Error("This browser does not support the Web Audio API required for an in-app ringtone.");
    if (!callRingtoneContext || callRingtoneContext.state === "closed") {
      callRingtoneContext = new AudioContextClass({ latencyHint: "interactive" });
      Object.keys(callRingtoneBuffers).forEach(key => delete callRingtoneBuffers[key]);
      callRingtoneContext.addEventListener("statechange", () => {
        if (!callRingtoneContext || callRingtoneContext.state === "running") return;
        if (activeIncomingRing) {
          const interruptedCallId = activeIncomingRing.callId;
          stopIncomingRingtone(interruptedCallId, { notifyServer: true, reason: "audio_context_suspended" });
          const pending = pendingIncomingCall;
          if (pending && pending.callId === interruptedCallId) {
            handoffPendingCallToSystemNotification(pending).catch(() => {});
          }
          setCallAudioStatus("The system suspended in-app audio. NESS Voice requested a background alert fallback; return to the app and interact with it to restore the in-app ringtone.", "warning");
        }
        if (activeOutgoingRingback) {
          stopOutgoingRingback();
          setCallAudioStatus("Call audio was paused by the host environment. Return to NESS Voice and interact with it to resume the caller tone.", "warning");
        }
      });
    }
    return callRingtoneContext;
  }
  async function resumeCallRingtoneContext() {
    const context = getCallRingtoneContext();
    if (context.state === "suspended" || context.state === "interrupted") await context.resume();
    if (context.state !== "running") throw new Error("The browser has not unlocked audio playback. Tap Enable & test ringtone again.");
    return context;
  }
  async function playCallRingtonePreview(context) {
    const source = context.createBufferSource();
    const gain = context.createGain();
    source.buffer = buildCallRingtoneBuffer(context, callRingtoneStyle);
    source.loop = false;
    gain.gain.value = 0.88;
    source.connect(gain);
    gain.connect(context.destination);
    const startAt = context.currentTime;
    source.start();
    try {
      await new Promise(resolve => setTimeout(resolve, 1150));
      if (context.state !== "running" || context.currentTime - startAt < 0.08) {
        throw new Error("The browser did not render the ringtone preview.");
      }
    } finally {
      try { source.stop(); } catch (_) {}
      try { source.disconnect(); gain.disconnect(); } catch (_) {}
    }
  }
  function queueCallRingSignal(callId, action, outputEvidence) {
    const id = String(callId || "");
    if (!id || !identity) return Promise.reject(new Error("Call identity is unavailable."));
    const operation = callRingSignalChain.catch(() => {}).then(() => postSigned(
      `/api/voip/calls/${encodeURIComponent(id)}/alert-audio`,
      {
        action,
        ...(action === "start" ? {
          mode: "web_audio",
          output_evidence: outputEvidence === "output_timestamp" ? "output_timestamp" : "audio_context_clock"
        } : {})
      }
    ));
    callRingSignalChain = operation.catch(() => {});
    return operation;
  }
  async function confirmCallAudioRenderer(context, contextTimeBefore, timeoutMs) {
    // AudioContext.currentTime alone is only a render-clock signal. Prefer the
    // output-device timestamp when exposed by the browser; it is still not an
    // acoustic/human-hearing receipt, but is a stronger output-pipeline probe.
    const hasOutputTimestamp = typeof context.getOutputTimestamp === "function";
    const started = performance.now();
    let firstOutputTime = null;
    const timeout = Math.max(300, Math.min(1600, Number(timeoutMs) || 1100));
    while (performance.now() - started < timeout) {
      if (context.state !== "running" || document.hidden) return null;
      if (context.currentTime - contextTimeBefore >= 0.12) {
        if (!hasOutputTimestamp) return "audio_context_clock";
        let stamp = null;
        try { stamp = context.getOutputTimestamp(); } catch (_) { stamp = null; }
        const outputTime = stamp && Number(stamp.performanceTime);
        const outputContextTime = stamp && Number(stamp.contextTime);
        if (Number.isFinite(outputTime) && outputTime > 0 &&
            Number.isFinite(outputContextTime) && outputContextTime > 0) {
          if (firstOutputTime === null) firstOutputTime = outputTime;
          else if (outputTime - firstOutputTime >= 24) return "output_timestamp";
        }
      }
      await new Promise(resolve => setTimeout(resolve, 55));
    }
    return null;
  }
  async function enableCallRingtone() {
    const button = $("enable-call-audio");
    if (button) button.disabled = true;
    try {
      const context = await resumeCallRingtoneContext();
      await playCallRingtonePreview(context);
      persistCallRingtonePreference(true);
      setCallAudioStatus("Ringtone test played. In-app audible alerts are enabled for this installation. Device volume and silent-mode rules still apply.", "success");
      if (pendingIncomingCall && !document.hidden) await startIncomingRingtone(pendingIncomingCall.callId);
      toast("NESS Voice ringtone enabled on this installation.", "success");
    } catch (err) {
      setCallAudioStatus(err.message || "Could not start browser audio.", "error");
      toast(err.message || "Could not enable ringtone.", "error");
    } finally {
      if (button) button.disabled = false;
      refreshCallAudioControls();
    }
  }
  async function testDeviceNotificationAlert() {
    const button = $("test-device-alert");
    if (!("Notification" in window) || Notification.permission !== "granted") {
      setCallAudioStatus("Allow notifications for the NESS SUITE installation in device settings before previewing its alert profile.", "warning");
      return;
    }
    if (button) button.disabled = true;
    try {
      const registration = voiceServiceWorkerRegistration || await navigator.serviceWorker.ready;
      if (!registration || typeof registration.showNotification !== "function") {
        throw new Error("This installation’s notification service is not ready. Reload NESS SUITE and try again.");
      }
      if (typeof registration.update === "function") await registration.update().catch(() => {});
      const existing = typeof registration.getNotifications === "function"
        ? await registration.getNotifications({ tag: "ness-voice-device-alert-preview" }).catch(() => [])
        : [];
      for (const notification of existing) notification.close();
      const fullOptions = {
        body: "Check the sound, vibration and lock-screen presentation selected for NESS SUITE.",
        icon: "/static/icons/ness-suite-network-mark-128.png",
        badge: "/static/icons/ness-suite-badge.png",
        tag: "ness-voice-device-alert-preview",
        renotify: false,
        requireInteraction: false,
        silent: false,
        vibrate: [450, 160, 450, 900, 450, 160, 450],
        timestamp: Date.now(),
        data: { kind: "voice_alert_preview", expires_at: Math.floor(Date.now() / 1000) + 60 }
      };
      try {
        await registration.showNotification("NESS SUITE · Call alert preview", fullOptions);
      } catch (primaryError) {
        // Older browser/OS combinations may reject optional icon/badge details.
        // Retry with the essential notification and haptic request intact.
        await registration.showNotification("NESS SUITE · Call alert preview", {
          body: fullOptions.body,
          tag: fullOptions.tag,
          renotify: false,
          silent: false,
          vibrate: fullOptions.vibrate,
          timestamp: fullOptions.timestamp,
          data: fullOptions.data
        });
      }
      setCallAudioStatus("Preview submitted to the NESS SUITE notification service. Verify the selected sound and vibration on this device; the operating system does not return an acoustic or haptic receipt.", "success");
    } catch (err) {
      const message = err && err.name === "NotAllowedError"
        ? "The device rejected this notification. Re-enable notifications for NESS SUITE in system settings."
        : err && err.name === "InvalidStateError"
          ? "The notification service is not active yet. Reload NESS SUITE and run the preview again."
          : (err.message || "The device could not present the notification preview.");
      setCallAudioStatus(message, "error");
    } finally {
      refreshCallAudioControls();
    }
  }
  function setBackgroundDeliveryStatus(message, state) {
    const node = $("background-delivery-status");
    if (!node) return;
    node.textContent = String(message || "");
    node.dataset.state = state || "notice";
  }
  function backgroundPushTestErrorMessage(error) {
    const code = String(error && error.code || "");
    if (code === "IDENTITY_AUTH_FAILED") return "Your NESS Voice identity is not ready to run this test. Unlock or restore it, then try again.";
    if (code === "PUSH_TRANSPORT_NOT_READY" || code === "PUSH_SENDER_DEPENDENCY_MISSING") return "Background alerts are temporarily unavailable. The NESS SUITE service operator needs to check notification setup.";
    if (code === "PUSH_SUBSCRIPTION_NOT_REGISTERED") return "This installation is not connected to your NESS Voice identity. Enable call notifications first.";
    if (code === "PUSH_SUBSCRIPTION_EXPIRED") return "This installation’s notification connection has expired. Turn call notifications off and on again to reconnect it.";
    if (code === "PUSH_VAPID_AUTH_REJECTED") return "The NESS SUITE notification service could not authenticate with its delivery provider. This is a server-side issue; your device settings are not the cause.";
    if (code === "PUSH_PROVIDER_RATE_LIMITED" || code === "TEST_RATE_LIMITED") return "Too many tests were requested in a short time. Wait briefly, then try again.";
    if (code === "PUSH_PROVIDER_UNAVAILABLE" || code === "PUSH_PROVIDER_REQUEST_FAILED") return "NESS SUITE could not send the alert. Check your connection and try again shortly. If this continues, contact support.";
    if (error && error.name === "AbortError") return "The server did not respond in time. Check the connection and the last alert status before trying again.";
    if (error && error.status === 0) return "NESS SUITE could not reach the service. Check this device’s connection and try again.";
    return error && error.message ? error.message : "The alert test could not be completed. Please try again or contact support.";
  }
  async function testBackgroundCallDelivery() {
    const button = $("test-background-call-delivery");
    if (backgroundDeliveryTestBusy) return;
    let testEndpoint = "";
    backgroundDeliveryHistoryLoaded = false;
    backgroundDeliveryHistoryState = "";
    backgroundDeliveryTestBusy = true;
    if (button) button.disabled = true;
    try {
      if (!identity) throw Object.assign(new Error("Your NESS Voice identity is not ready."), { code: "IDENTITY_AUTH_FAILED" });
      if (!("Notification" in window) || Notification.permission !== "granted") {
        throw Object.assign(new Error("Allow notifications for NESS SUITE in the device settings before testing background delivery."), { code: "PUSH_PERMISSION_REQUIRED" });
      }
      const registration = voiceServiceWorkerRegistration || await navigator.serviceWorker.ready;
      if (!registration || !registration.pushManager) throw new Error("The background notification service is unavailable in this installation.");
      const subscription = await registration.pushManager.getSubscription();
      if (!subscription) throw Object.assign(new Error("This installation has no active background-alert connection. Enable call notifications first."), { code: "PUSH_SUBSCRIPTION_NOT_REGISTERED" });
      testEndpoint = subscription.endpoint;

      setBackgroundDeliveryStatus("Sending one test alert to this device…", "pending");
      const accepted = await postSigned("/api/voip/push/test", { endpoint: subscription.endpoint }, { timeoutMs: 10000 });
      if (!accepted || !accepted.event_id || accepted.provider_accepted !== true) {
        throw Object.assign(new Error("The server did not confirm acceptance by the push provider."), { code: "PUSH_PROVIDER_REQUEST_FAILED" });
      }

      setBackgroundDeliveryStatus("The alert was sent. Waiting for this device to confirm it…", "pending");
      let finalState = null;
      for (let attempt = 0; attempt < 9; attempt += 1) {
        await new Promise(resolve => setTimeout(resolve, 650));
        const status = await postSigned("/api/voip/push/test/status", { event_id: accepted.event_id }, { timeoutMs: 5000 });
        if (status.client_receipt === "posted") { finalState = "posted"; break; }
        if (status.client_receipt === "failed") { finalState = "failed"; break; }
      }
      if (finalState === "posted") {
        setBackgroundDeliveryStatus("Alert received. NESS SUITE asked your device to display it. Check the selected sound and vibration; the device cannot tell us whether they were heard or felt.", "success");
      } else if (finalState === "failed") {
        setBackgroundDeliveryStatus("The alert reached this device, but it could not be displayed. Check notification permission for NESS SUITE in device settings.", "error");
      } else {
        setBackgroundDeliveryStatus("The alert was sent, but this device has not confirmed receiving it. It may be offline or delaying background alerts. Check the connection before trying again.", "warning");
      }
    } catch (error) {
      setBackgroundDeliveryStatus(backgroundPushTestErrorMessage(error), "error");
      if (error && error.status === 409) refreshPushControls().catch(() => {});
    } finally {
      backgroundDeliveryTestBusy = false;
      if (button) button.disabled = false;
      refreshPushControls().catch(() => {});
    }
  }

  function setupCallAudioControls() {
    if (callRingAudioControlsBound) return;
    callRingAudioControlsBound = true;
    try {
      callRingtoneEnabled = localStorage.getItem(CALL_RING_PREF_KEY) === "1";
      const savedStyle = localStorage.getItem(CALL_RING_STYLE_KEY);
      callRingtoneStyle = ["classic", "bright", "soft"].includes(savedStyle) ? savedStyle : "classic";
    } catch (_) { callRingtoneEnabled = false; callRingtoneStyle = "classic"; }
    const enable = $("enable-call-audio"), disable = $("disable-call-audio"), testAlert = $("test-device-alert");
    const backgroundTest = $("test-background-call-delivery");
    refreshDeviceNotificationGuidance();
    if (backgroundTest && backgroundTest.dataset.bound !== "1") {
      backgroundTest.dataset.bound = "1";
      backgroundTest.addEventListener("click", testBackgroundCallDelivery);
    }
    const styleSelect = $("call-ringtone-style");
    if (styleSelect) {
      styleSelect.value = callRingtoneStyle;
      styleSelect.addEventListener("change", () => {
        const value = ["classic", "bright", "soft"].includes(styleSelect.value) ? styleSelect.value : "classic";
        callRingtoneStyle = value;
        Object.keys(callRingtoneBuffers).forEach(key => delete callRingtoneBuffers[key]);
        try { localStorage.setItem(CALL_RING_STYLE_KEY, value); } catch (_) {}
        setCallAudioStatus("In-app ringtone style saved for this installation. Use Enable & test ringtone to preview it.", "success");
      });
    }
    if (enable) enable.addEventListener("click", enableCallRingtone);
    if (disable) disable.addEventListener("click", async () => {
      const callId = activeIncomingRing && activeIncomingRing.callId;
      await stopIncomingRingtone(callId, { notifyServer: true, reason: "user_disabled" });
      persistCallRingtonePreference(false);
      setCallAudioStatus("In-app ringtone is disabled. Background notification alerts remain controlled by this device's settings.", "notice");
    });
    if (testAlert) testAlert.addEventListener("click", testDeviceNotificationAlert);
    // A fresh page load needs a new user activation before Web Audio can be resumed.
    // Create the context here when the saved preference is enabled: after reload it
    // is intentionally null, so merely checking an existing context would never unlock it.
    document.addEventListener("pointerdown", () => {
      if (document.hidden) return;
      if (callRingtoneEnabled || (currentCall && currentCall.role === "caller" && currentCall.ringbackPhase)) {
        resumeCallRingtoneContext().then(context => {
          if (currentCall && currentCall.role === "caller" && currentCall.ringbackPhase) {
            setOutgoingRingback(currentCall.ringbackPhase, context).catch(() => {});
          } else if (pendingIncomingCall && callRingtoneEnabled) {
            startIncomingRingtone(pendingIncomingCall.callId).catch(() => {});
          }
        }).catch(() => {});
      }
    }, { capture: true, passive: true });
    document.addEventListener("visibilitychange", () => {
      if (document.hidden) {
        // Transfer the invitation before releasing the foreground lease. The
        // next server reminder is delayed briefly to avoid a handoff collision.
        if (pendingIncomingCall) {
          handoffPendingCallToSystemNotification(pendingIncomingCall).catch(() => {});
          stopIncomingForegroundPresence(pendingIncomingCall.callId).catch(() => {});
        }
        if (activeIncomingRing) stopIncomingRingtone(activeIncomingRing.callId, { notifyServer: true, reason: "page_hidden" });
        if (activeOutgoingRingback) stopOutgoingRingback();
      } else {
        if (currentCall && currentCall.role === "caller" && currentCall.ringbackPhase) {
          resumeCallRingtoneContext().then(context => setOutgoingRingback(currentCall.ringbackPhase, context)).catch(() => {});
        } else if (pendingIncomingCall) {
          startIncomingForegroundPresence(pendingIncomingCall).catch(() => {});
          startIncomingRingtone(pendingIncomingCall.callId).catch(() => {});
        }
      }
    });
    const handoffBeforePageSuspension = () => {
      if (pendingIncomingCall) {
        handoffPendingCallToSystemNotification(pendingIncomingCall).catch(() => {});
        stopIncomingForegroundPresence(pendingIncomingCall.callId).catch(() => {});
      }
      if (activeIncomingRing) stopIncomingRingtone(activeIncomingRing.callId, { notifyServer: true, reason: "page_suspended" });
      if (activeOutgoingRingback) stopOutgoingRingback();
    };
    window.addEventListener("pagehide", handoffBeforePageSuspension);
    // Chromium may freeze a hidden document after visibilitychange/pagehide. The
    // extra lifecycle edge is idempotent in the Service Worker and closes OEM
    // lifecycle-order differences without keeping JavaScript alive in the background.
    document.addEventListener("freeze", handoffBeforePageSuspension);
    if (callRingtoneEnabled) {
      setCallAudioStatus("Audible in-app ringtone is enabled. After a reload, interact with NESS Voice once to unlock audio again.", "notice");
    } else {
      setCallAudioStatus("Audible in-app ringtone is not enabled. Use Enable & test ringtone on this installation.", "notice");
    }
    refreshCallAudioControls();
  }
  async function handoffPendingCallToSystemNotification(call) {
    const eventId = String(call && call.pushEventId || "");
    const expiresAt = Number(call && call.pushExpiresAt);
    if (!eventId || !/^[A-Za-z0-9_-]{20,100}$/.test(eventId) ||
        !Number.isSafeInteger(expiresAt) || expiresAt * 1000 <= Date.now()) return false;
    const worker = (voiceServiceWorkerRegistration && voiceServiceWorkerRegistration.active) || navigator.serviceWorker.controller;
    if (!worker || typeof worker.postMessage !== "function") return false;
    worker.postMessage({ type: "NESS_VOICE_HANDOFF_ALERT", event_id: eventId, expires_at: expiresAt });
    return true;
  }
  function queueIncomingForegroundPresence(callId, action) {
    const id = String(callId || "");
    if (!id || !identity || !deviceId || !tabInstanceId) return Promise.resolve(false);
    const request = foregroundPresenceQueue.catch(() => undefined).then(() =>
      postSigned(`/api/voip/calls/${encodeURIComponent(id)}/foreground-presence`, { action }, { timeoutMs: 3500 })
    );
    foregroundPresenceQueue = request.catch(() => undefined);
    return request;
  }
  function notifyServiceWorkerForegroundActive(call) {
    const eventId = String(call && call.pushEventId || "");
    if (!eventId) return;
    const worker = (voiceServiceWorkerRegistration && voiceServiceWorkerRegistration.active) || navigator.serviceWorker.controller;
    if (worker && typeof worker.postMessage === "function") {
      try {
        worker.postMessage({
          type: "NESS_VOICE_FOREGROUND_ACTIVE",
          event_id: eventId,
          expires_at: Number(call && (call.pushExpiresAt || call.push_expires_at) || 0)
        });
      } catch (_) {}
    }
  }
  async function startIncomingForegroundPresence(call) {
    const id = String(call && call.callId || call && call.call_id || "");
    if (!id || !identity || !deviceId || !tabInstanceId || !tabIsLeader || document.hidden ||
        currentCall || tabActiveCall || !call || !callModalIsShowing()) return false;
    if (foregroundPresenceCallId === id && foregroundPresenceTimer) {
      notifyServiceWorkerForegroundActive(call);
      return true;
    }
    if (foregroundPresenceStartPromise && foregroundPresenceCallId === id) return foregroundPresenceStartPromise;
    if (foregroundPresenceCallId && foregroundPresenceCallId !== id) {
      await stopIncomingForegroundPresence(foregroundPresenceCallId);
    }
    const generation = ++foregroundPresenceGeneration;
    foregroundPresenceCallId = id;
    const startPromise = queueIncomingForegroundPresence(id, "start").then(result => {
      if (generation !== foregroundPresenceGeneration || foregroundPresenceCallId !== id) return false;
      if (!result || result.active !== true) {
        foregroundPresenceCallId = null;
        return false;
      }
      notifyServiceWorkerForegroundActive(call);
      clearTimeout(foregroundPresenceTimer);
      const renewLease = async () => {
        foregroundPresenceTimer = null;
        if (generation !== foregroundPresenceGeneration || foregroundPresenceCallId !== id ||
            document.hidden || !tabIsLeader || currentCall || tabActiveCall || !callModalIsShowing()) {
          stopIncomingForegroundPresence(id).catch(() => {});
          return;
        }
        try {
          const heartbeat = await queueIncomingForegroundPresence(id, "heartbeat");
          if (!heartbeat || heartbeat.active !== true) {
            stopIncomingForegroundPresence(id).catch(() => {});
            return;
          }
          notifyServiceWorkerForegroundActive(call);
        } catch (error) {
          // Do not queue overlapping heartbeats. The 9-second server lease is
          // the fail-safe; a later retry can renew it if the connection recovers.
          if (error && [404, 409, 410].includes(error.status)) {
            stopIncomingForegroundPresence(id).catch(() => {});
            return;
          }
          console.warn("Foreground call-presence heartbeat:", error && error.message);
        }
        if (generation === foregroundPresenceGeneration && foregroundPresenceCallId === id) {
          foregroundPresenceTimer = setTimeout(renewLease, 3000);
        }
      };
      foregroundPresenceTimer = setTimeout(renewLease, 3000);
      return true;
    }).catch(error => {
      if (generation === foregroundPresenceGeneration && foregroundPresenceCallId === id) foregroundPresenceCallId = null;
      if (!error || ![404, 409, 410].includes(error.status)) console.warn("Foreground call-presence start:", error && error.message);
      return false;
    }).finally(() => {
      if (foregroundPresenceStartPromise === startPromise) foregroundPresenceStartPromise = null;
    });
    foregroundPresenceStartPromise = startPromise;
    return startPromise;
  }
  async function stopIncomingForegroundPresence(callId) {
    const id = String(callId || foregroundPresenceCallId || "");
    if (!id) return false;
    const ownsCurrent = foregroundPresenceCallId === id;
    if (ownsCurrent) {
      foregroundPresenceGeneration += 1;
      clearTimeout(foregroundPresenceTimer);
      foregroundPresenceTimer = null;
      foregroundPresenceCallId = null;
      foregroundPresenceStartPromise = null;
    }
    if (!identity || !deviceId || !tabInstanceId) return false;
    try {
      const result = await queueIncomingForegroundPresence(id, "stop");
      return Boolean(result && result.success && result.active === false);
    } catch (error) {
      // The server's 9-second lease is the fail-safe if lifecycle suspension
      // prevents this explicit release from reaching the backend.
      if (!error || ![404, 409, 410].includes(error.status)) console.warn("Foreground call-presence stop:", error && error.message);
      return false;
    }
  }
  function callModalIsShowing() {
    const overlay = $("call-modal-backdrop");
    return Boolean(overlay && !overlay.hidden && pendingIncomingCall);
  }
  async function waitForIncomingPoll(maxWaitMs) {
    const deadline = Date.now() + Math.max(0, Number(maxWaitMs) || 0);
    while (incomingPollInFlight && Date.now() < deadline) {
      await new Promise(resolve => setTimeout(resolve, 80));
    }
    return !incomingPollInFlight;
  }
  async function handleForegroundPushWakeQuery(event) {
    const port = event && event.ports && event.ports[0];
    if (!port) return;
    const message = event.data || {};
    const eventId = String(message.event_id || "");
    const expiresAt = Number(message.expires_at);
    const reply = handled => { try { port.postMessage({ handled: handled === true }); } catch (_) {} };
    if (!/^[A-Za-z0-9_-]{20,100}$/.test(eventId) || !Number.isFinite(expiresAt) ||
        expiresAt * 1000 <= Date.now() || !identity || !tabIsLeader || document.hidden || currentCall || tabActiveCall) {
      reply(false);
      return;
    }
    const isThisInvitationPresented = () => Boolean(
      pendingIncomingCall && pendingIncomingCall.pushEventId === eventId && callModalIsShowing() &&
      !document.hidden && tabIsLeader && !currentCall && !tabActiveCall
    );
    if (!isThisInvitationPresented()) {
      if (incomingPollInFlight) await waitForIncomingPoll(1900);
      if (!isThisInvitationPresented() && !incomingPollInFlight) {
        await pollIncoming();
        if (incomingPollInFlight) await waitForIncomingPoll(1900);
      }
    }
    if (!isThisInvitationPresented()) {
      reply(false);
      return;
    }
    // The Service Worker suppresses the OS notification only after the page has
    // opened the matching invitation and the server accepted its foreground lease.
    const leaseActive = await startIncomingForegroundPresence(pendingIncomingCall);
    reply(leaseActive && isThisInvitationPresented());
  }
  async function startIncomingRingtone(callId) {
    const id = String(callId || "");
    if (!id || !pendingIncomingCall || String(pendingIncomingCall.callId) !== id || document.hidden || !callRingtoneEnabled) return false;
    if (activeIncomingRing && activeIncomingRing.callId === id) return true;
    if (activeIncomingRing) await stopIncomingRingtone(activeIncomingRing.callId, { notifyServer: true, reason: "replaced" });
    let context;
    try {
      context = await resumeCallRingtoneContext();
    } catch (err) {
      const detail = "The invitation is visible, but this browser has not unlocked ringtone audio. Tap Enable & test ringtone in Call notifications & device availability.";
      if ($("call-state-text")) $("call-state-text").textContent = detail;
      setCallAudioStatus(err.message || detail, "warning");
      return false;
    }
    const source = context.createBufferSource();
    const gain = context.createGain();
    source.buffer = buildCallRingtoneBuffer(context, callRingtoneStyle);
    source.loop = true;
    gain.gain.value = 0.92;
    source.connect(gain);
    gain.connect(context.destination);
    const before = context.currentTime;
    try { source.start(); } catch (err) {
      try { source.disconnect(); gain.disconnect(); } catch (_) {}
      setCallAudioStatus("The browser refused to start the ringtone: " + (err.message || "audio start failed"), "error");
      return false;
    }
    const ringSession = {
      callId: id, source, gain, serverActive: false, startedAt: Date.now(),
      outputEvidence: null, signalInFlight: false, nextStartAttemptAt: 0, retryDelayMs: 1000
    };
    activeIncomingRing = ringSession;
    ringSession.outputEvidence = await confirmCallAudioRenderer(context, before, 1100);
    if (activeIncomingRing !== ringSession || context.state !== "running" || !ringSession.outputEvidence || document.hidden) {
      await stopIncomingRingtone(id, { notifyServer: false, reason: "audio_output_not_confirmed" });
      setCallAudioStatus("The browser did not confirm progress through its audio output pipeline. No RINGING confirmation was sent.", "warning");
      return false;
    }
    markIncomingAlertRinging("audio");
    const updateLeaseStatus = () => {
      if (activeIncomingRing !== ringSession) return;
      if (ringSession.serverActive) {
        setCallAudioStatus("The in-page ringtone is active and the server has accepted its signed audio lease. The caller sees RINGING · PWA while fresh heartbeats continue; this is not an acoustic speaker receipt.", "success");
      } else {
        setCallAudioStatus("The in-page ringtone is playing locally, but the server has not accepted a fresh audio lease. The caller remains at ALERTED/CALLING, not RINGING · PWA.", "warning");
      }
    };
    const sendStart = async () => {
      if (activeIncomingRing !== ringSession || !pendingIncomingCall ||
          String(pendingIncomingCall.callId) !== id || document.hidden) return false;
      try {
        await queueCallRingSignal(id, "start", ringSession.outputEvidence);
        if (activeIncomingRing === ringSession) {
          ringSession.serverActive = true;
          ringSession.retryDelayMs = 1000;
          ringSession.nextStartAttemptAt = 0;
          updateLeaseStatus();
        }
        return true;
      } catch (err) {
        console.warn("Ringtone acknowledgement:", err && err.message);
        if (activeIncomingRing !== ringSession) return false;
        if (err && [401, 403, 404, 409, 410].includes(err.status)) {
          await stopIncomingRingtone(id, { notifyServer: false, reason: "audio_lease_rejected" });
          setCallAudioStatus("The server did not accept this tab's ringtone lease. The caller will not be shown RINGING · PWA.", "warning");
        } else {
          ringSession.serverActive = false;
          ringSession.nextStartAttemptAt = Date.now() + ringSession.retryDelayMs;
          ringSession.retryDelayMs = Math.min(15000, ringSession.retryDelayMs * 2);
          updateLeaseStatus();
        }
        return false;
      }
    };
    await sendStart();
    clearInterval(callRingHeartbeatTimer);
    callRingHeartbeatTimer = setInterval(async () => {
      const active = activeIncomingRing;
      if (!active || active !== ringSession || active.callId !== id || active.signalInFlight) return;
      if (document.hidden || context.state !== "running") {
        stopIncomingRingtone(id, { notifyServer: true, reason: "audio_suspended" });
        return;
      }
      active.signalInFlight = true;
      try {
        if (!active.serverActive) {
          if (Date.now() >= active.nextStartAttemptAt) await sendStart();
        } else {
          await queueCallRingSignal(id, "heartbeat");
        }
      } catch (err) {
        if (err && err.status === 409 && /no active audio alert session|audio alert session is no longer active/i.test(err.message || "")) {
          // The server may have expired a lease during a transient outage. Re-open
          // the same authenticated session; the server still enforces tab ownership.
          active.serverActive = false;
          active.nextStartAttemptAt = 0;
          await sendStart();
        } else if (err && [401, 403, 404, 409, 410].includes(err.status)) {
          await stopIncomingRingtone(id, { notifyServer: false, reason: "audio_lease_lost" });
          setCallAudioStatus("The ringtone session was rejected or the invitation ended. The caller's RINGING state will expire.", "warning");
        } else {
          // Transient network/5xx errors do not fabricate an acknowledgement.
          // The server lease expires automatically if fresh heartbeats stop.
          active.serverActive = false;
          active.nextStartAttemptAt = Date.now() + active.retryDelayMs;
          active.retryDelayMs = Math.min(15000, active.retryDelayMs * 2);
          updateLeaseStatus();
        }
      } finally {
        active.signalInFlight = false;
      }
    }, CALL_RING_HEARTBEAT_MS);
    updateLeaseStatus();
    return true;
  }
  async function stopIncomingRingtone(callId, options) {
    const id = String(callId || "");
    const opts = options || {};
    const active = activeIncomingRing;
    if (!active || (id && active.callId !== id)) return false;
    activeIncomingRing = null;
    clearInterval(callRingHeartbeatTimer);
    callRingHeartbeatTimer = null;
    try { active.source.stop(); } catch (_) {}
    try { active.source.disconnect(); active.gain.disconnect(); } catch (_) {}
    if (opts.notifyServer && identity) {
      queueCallRingSignal(active.callId, "stop").catch(err => {
        if (!err || ![404, 409, 410].includes(err.status)) console.warn("Ringtone stop acknowledgement:", err && err.message);
      });
    }
    return true;
  }

  let voiceServiceWorkerRegistration = null;
  function isIOSPlatform() {
    const ua = navigator.userAgent || "";
    return /iPad|iPhone|iPod/.test(ua) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  }
  function getDeviceNotificationContext() {
    const ua = String(navigator.userAgent || "");
    const uaPlatform = String((navigator.userAgentData && navigator.userAgentData.platform) || navigator.platform || "");
    let platform = "Other device";
    if (isIOSPlatform()) platform = "iOS / iPadOS";
    else if (/Android/i.test(ua) || /Android/i.test(uaPlatform)) platform = "Android";
    else if (/CrOS/i.test(ua) || /Chrome OS/i.test(uaPlatform)) platform = "ChromeOS";
    else if (/Windows/i.test(ua) || /Windows/i.test(uaPlatform)) platform = "Windows";
    else if (/Macintosh|Mac OS X/i.test(ua) || /macOS|MacIntel/i.test(uaPlatform)) platform = "macOS";
    else if (/Linux/i.test(ua) || /Linux/i.test(uaPlatform)) platform = "Linux";

    let browser = "the current browser";
    if (/SamsungBrowser\//i.test(ua)) browser = "Samsung Internet";
    else if (/EdgA?\//i.test(ua) || /EdgiOS\//i.test(ua)) browser = "Microsoft Edge";
    else if (/OPR\//i.test(ua)) browser = "Opera";
    else if (/Firefox\//i.test(ua) || /FxiOS\//i.test(ua)) browser = "Firefox";
    else if (/CriOS\//i.test(ua) || /Chrome\//i.test(ua)) browser = "Chrome";
    else if (/Safari\//i.test(ua)) browser = "Safari";

    return {
      platform,
      browser,
      installed: isStandaloneDisplayMode(),
      notificationPermission: ("Notification" in window) ? Notification.permission : "unsupported"
    };
  }
  function notificationPermissionLabel(permission) {
    if (permission === "granted") return "allowed for this website";
    if (permission === "denied") return "blocked for this website";
    if (permission === "default") return "not yet allowed for this website";
    return "not available in this browser";
  }
  function notificationPermissionRecoveryGuidance(context) {
    const current = context || getDeviceNotificationContext();
    if (current.platform === "Android") {
      return "Allow notifications for the NESS SUITE website in " + current.browser + " → Site settings → Notifications. Then send a test alert and check the sender shown by Android: if it says " + current.browser + " with the website address, manage that alert in the browser’s site settings; if it says NESS SUITE, manage it under device Settings → Apps → NESS SUITE → Notifications. These are separate controls, and the sender tells you which one owns the alert. Return to NESS SUITE and test again. Menu names vary by device.";
    }
    if (current.platform === "iOS / iPadOS" && current.installed) {
      return "Open Settings → Notifications → NESS SUITE and allow notifications, Lock Screen, Notification Center, Banners and Sounds. Then return to NESS SUITE. Focus settings may also affect alerts.";
    }
    if (current.installed) {
      return "Allow notifications for the NESS SUITE website in the browser used to install it. If your device also lists NESS SUITE as a separate app, allow its system notifications as well. Both controls may apply.";
    }
    return "Allow notifications for NESS SUITE in " + current.browser + " site settings, then allow notifications for that browser in your device or desktop settings.";
  }
  function refreshDeviceNotificationGuidance() {
    const detected = $("device-alert-detected");
    const guidance = $("device-notification-guidance");
    const context = getDeviceNotificationContext();
    const platform = context.platform;
    const permissionLabel = notificationPermissionLabel(context.notificationPermission);
    if (detected) {
      detected.textContent = context.installed
        ? "Device profile: " + platform + " · installed NESS SUITE · website notifications " + permissionLabel + " · " + context.browser
        : "Device profile: " + platform + " · " + context.browser + " · website notifications " + permissionLabel;
    }
    if (!guidance) return;

    let message = context.installed
      ? "NESS SUITE is installed on this device, but background web alerts still use the permission for the NESS SUITE website. Allow it in " + context.browser + " site settings. Check the sender name on a test alert to identify any additional device-level control."
      : "Allow notifications for the NESS SUITE website in " + context.browser + ", then allow notifications for that browser in your device or desktop settings.";

    if (platform === "Android") {
      message = context.installed
        ? "NESS SUITE is installed, but this alert may still be delivered by " + context.browser + " on behalf of the website. Allow NESS SUITE in " + context.browser + " → Site settings → Notifications. Then send a test alert and check the sender shown by Android. If it says " + context.browser + " with the website address, use the browser’s site settings and allow browser notifications in Android. If it says NESS SUITE, use device Settings → Apps → NESS SUITE → Notifications. Do not assume the NESS SUITE app switch controls an alert sent by " + context.browser + ". Enable sound, vibration, banners and lock-screen display for the sender that Android actually shows; choose a distinctive longer tone if offered."
        : "Allow notifications for the NESS SUITE website in " + context.browser + " → Site settings → Notifications. Also allow notifications for " + context.browser + " in device Settings → Apps → " + context.browser + " → Notifications. Send a test alert and check which sender Android displays; configure sound, vibration, banners and lock-screen display for that sender.";
    } else if (platform === "iOS / iPadOS") {
      message = context.installed
        ? "Open Settings → Notifications → NESS SUITE. Turn on Allow Notifications and enable Lock Screen, Notification Center, Banners and Sounds. Also make sure the notification permission was granted from this installed app. Review Focus settings. iOS chooses the alert sound and does not let a web app select a custom ringtone or vibration pattern."
        : "For background web alerts, add NESS SUITE to the Home Screen and launch it from that icon. Then open Settings → Notifications → NESS SUITE, allow notifications and enable the alert surfaces offered by the device. Review Focus settings.";
    } else if (platform === "macOS") {
      message = context.installed
        ? "Open System Settings → Notifications → NESS SUITE. Allow notifications, choose an alert style and enable notification sounds. Also allow notifications for NESS SUITE in the browser’s website settings if requested. Review Focus settings."
        : "Open System Settings → Notifications → " + context.browser + ". Allow notifications and sound, then confirm that NESS SUITE is permitted in the browser’s website notification settings. Review Focus settings.";
    } else if (platform === "Windows") {
      message = context.installed
        ? "Allow notifications for the NESS SUITE website in the browser that installed it. If Windows also lists NESS SUITE separately under Settings → System → Notifications, allow that app entry too. Enable banners and sound, then review Do not disturb and Focus settings."
        : "Open Settings → System → Notifications → " + context.browser + ". Allow notifications, banners and sound, then confirm that NESS SUITE is permitted in the browser’s site notification settings. Review Do not disturb and Focus settings.";
    } else if (platform === "ChromeOS") {
      message = context.installed
        ? "Open Settings → Apps → Manage your apps → NESS SUITE if it is listed, and allow notifications. Also make sure NESS SUITE is allowed in the browser’s website notification settings. Enable available alert options and review Do Not Disturb."
        : "Open Settings → Apps → Notifications and allow " + context.browser + ". Then allow NESS SUITE in the browser’s site notification settings. Review Do Not Disturb.";
    } else if (platform === "Linux") {
      message = context.installed
        ? "Allow notifications for the NESS SUITE website in the browser that installed it. If your desktop also lists NESS SUITE as a separate app, allow it there too. Enable banners and sound, then review Do Not Disturb."
        : "Allow notifications for NESS SUITE in " + context.browser + ". Then open your desktop environment’s notification settings and enable browser banners and sound. Review Do Not Disturb.";
    }
    guidance.textContent = message;
  }
  function isStandaloneDisplayMode() {
    // Native WebViews use storage isolated from Chrome/Safari even when the
    // app origin is identical. Treat a native host as an
    // installed context so an empty WebView vault cannot silently mint a
    // second NESS Voice identity.
    const platformBridge = window.NessPlatformBridge;
    let nativeShell = false;
    try {
      const capacitor = window.Capacitor; // Legacy/diagnostic compatibility only; native shell is WebView-API based.
      nativeShell = !!(window.NessNativeShellContext === true);
      // Check the platform-injected transport directly as a continuity fallback.
      // This is a local storage guard only, never server-side native attestation.
      const androidHost = window.NessSuiteNativeHost;
      const appleHost = window.webkit && window.webkit.messageHandlers &&
        window.webkit.messageHandlers.nessSuiteNativeHost;
      nativeShell = nativeShell || !!(androidHost && typeof androidHost.postMessage === "function");
      nativeShell = nativeShell || !!(appleHost && typeof appleHost.postMessage === "function");
      nativeShell = nativeShell || !!(capacitor && typeof capacitor.isNativePlatform === "function" &&
        capacitor.isNativePlatform() && ["android", "ios"].includes(String(capacitor.getPlatform())));
      nativeShell = nativeShell || !!(platformBridge && platformBridge.getSnapshot &&
        platformBridge.getSnapshot().runtime === "native");
    } catch (_) {}
    return nativeShell || !!((window.matchMedia && window.matchMedia("(display-mode: standalone)").matches) ||
      (window.matchMedia && window.matchMedia("(display-mode: fullscreen)").matches) ||
      window.navigator.standalone === true);
  }
  function refreshInstallControls() {
    const button = $("install-app"), status = $("install-device-status"), guidance = $("install-app-guidance");
    const installExplanation = $("pwa-install-explanation");
    if (!button || !status || !guidance) return;
    if (isStandaloneDisplayMode() || pwaInstallationConfirmed) {
      button.hidden = true;
      guidance.hidden = true;
      if (installExplanation) installExplanation.hidden = true;
      status.textContent = isStandaloneDisplayMode()
        ? "NESS SUITE is running as an installed app. Continue here; you do not need to open it in a browser."
        : "NESS SUITE has been installed. Launch it from your device home screen.";
      return;
    }
    if (installExplanation) installExplanation.hidden = false;
    button.hidden = false;
    if (deferredInstallPrompt) {
      button.disabled = false;
      const label = button.querySelector("span");
      if (label) label.textContent = "Install";
      else button.textContent = "Install";
      button.setAttribute("aria-label", "Install NESS SUITE on this device");
      status.textContent = "Install NESS SUITE for a focused, app-style launch from your device home screen.";
      guidance.hidden = true;
      return;
    }
    button.disabled = false;
    const label = button.querySelector("span");
    if (label) label.textContent = "Add";
    else button.textContent = "Add";
    button.setAttribute("aria-label", "Show instructions to add NESS SUITE to this device");
    if (isIOSPlatform()) {
      status.textContent = "On iPhone or iPad, add NESS SUITE to your Home Screen from the browser's Share menu.";
      guidance.textContent = "Open the Share menu → Add to Home Screen. Choose “Open as Web App” if offered. If your current browser does not provide this action, open the page in Safari and use its Share menu. Launch NESS SUITE from the Home Screen icon. Web Push requires a Home Screen web app on iOS/iPadOS 16.4 or later.";
    } else {
      status.textContent = "Use your browser's install or home-screen command.";
      guidance.textContent = "Open the browser menu and choose “Install app” or “Add to Home screen”. If that option is unavailable, check that NESS Voice is served from HTTPS and that your browser supports PWA installation.";
    }
    guidance.hidden = true;
  }
  function setupInstallControls() {
    const button = $("install-app"), guidance = $("install-app-guidance");
    if (!button || !guidance) return;
    if (!installUiListenersBound) {
      installUiListenersBound = true;
    button.addEventListener("click", async () => {
        if (isStandaloneDisplayMode()) {
          refreshInstallControls();
          return;
        }
        if (deferredInstallPrompt) {
          const promptEvent = deferredInstallPrompt;
          deferredInstallPrompt = null;
          button.disabled = true;
          try {
            await promptEvent.prompt();
            const choice = await promptEvent.userChoice;
            if (choice && choice.outcome === "accepted") {
              pwaInstallationConfirmed = true;
              button.hidden = true;
              $("install-device-status").textContent = "Installation accepted. Launch NESS SUITE from your device home screen. Your existing identity is not intentionally replaced.";
              guidance.hidden = true;
            } else {
              $("install-device-status").textContent = "Installation was not completed. You can install later from the browser menu.";
              refreshInstallControls();
            }
          } catch (_) {
            $("install-device-status").textContent = "The browser could not open its installation prompt. Use the browser menu instead.";
            guidance.textContent = "Open the browser menu and choose “Install app” or “Add to Home screen”.";
            guidance.hidden = false;
          } finally {
            button.disabled = false;
          }
          return;
        }
        refreshInstallControls();
        guidance.hidden = false;
        guidance.scrollIntoView({ behavior: "smooth", block: "nearest" });
      });
    }
    refreshInstallControls();
  }
  function showPushPermissionGuidance(message) {
    const help = $("push-permission-help");
    if (!help) return;
    help.textContent = message;
    help.hidden = !message;
  }
  let pushControlsRefreshPromise = null;
  let backgroundDeliveryTestBusy = false;
  let backgroundDeliveryHistoryLoaded = false;
  let backgroundDeliveryHistoryEndpoint = "";
  let backgroundDeliveryHistoryState = "";
  let backgroundDeliveryHistoryLoadedAt = 0;
  function formatBackgroundTestTime(epochSeconds) {
    const timestamp = Number(epochSeconds) * 1000;
    if (!Number.isFinite(timestamp) || timestamp <= 0) return "";
    try { return new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" }).format(new Date(timestamp)); }
    catch (_) { return new Date(timestamp).toLocaleString(); }
  }
  function renderRestoredBackgroundTest(result) {
    if (!result || result.found !== true) {
      if (result && result.state === "not_registered") {
        setBackgroundDeliveryStatus("This installation is not yet connected to your NESS Voice identity. Enable call notifications to finish setup.", "notice");
      } else {
        setBackgroundDeliveryStatus("No alert test has been run from this device yet.", "notice");
      }
      return;
    }
    const when = formatBackgroundTestTime(result.created_at);
    const prefix = when ? `Last check · ${when}: ` : "Last check: ";
    if (result.state === "received") {
      setBackgroundDeliveryStatus(prefix + "The alert reached this device and was presented. Sound and vibration follow the notification settings chosen for NESS SUITE.", "success");
    } else if (result.state === "display_failed") {
      setBackgroundDeliveryStatus(prefix + "The background alert reached this installation, but the device did not accept the notification. Review NESS SUITE notification permissions.", "error");
    } else if (result.state === "rejected") {
      const error = { code: result.failure_code || "PUSH_PROVIDER_REQUEST_FAILED" };
      setBackgroundDeliveryStatus(prefix + backgroundPushTestErrorMessage(error), "error");
    } else if (result.state === "awaiting_receipt" || result.state === "no_receipt") {
      setBackgroundDeliveryStatus(prefix + "The alert was sent, but this device has not confirmed receiving it. It may be offline or delaying background alerts.", "warning");
    } else if (result.state === "sending") {
      setBackgroundDeliveryStatus(prefix + "NESS SUITE was still checking this alert when it last updated.", "pending");
    } else if (result.state === "not_registered") {
      setBackgroundDeliveryStatus("This installation is not yet linked to your NESS Voice identity. Enable call notifications to finish setup.", "notice");
    } else {
      setBackgroundDeliveryStatus("No background-alert test has been run from this installation yet.", "notice");
    }
  }
  async function restoreLatestBackgroundTest(endpoint) {
    if (!identity || !voicePushSetupReady || !endpoint || backgroundDeliveryTestBusy) return;
    const sameEndpoint = backgroundDeliveryHistoryEndpoint === endpoint;
    const unresolved = ["sending", "awaiting_receipt"].includes(backgroundDeliveryHistoryState);
    if (backgroundDeliveryHistoryLoaded && sameEndpoint && !unresolved) return;
    if (backgroundDeliveryHistoryLoaded && sameEndpoint && unresolved && Date.now() - backgroundDeliveryHistoryLoadedAt < 4000) return;
    try {
      const result = await postSigned("/api/voip/push/test/latest", { endpoint }, { timeoutMs: 6500 });
      if (backgroundDeliveryTestBusy) return;
      renderRestoredBackgroundTest(result);
      backgroundDeliveryHistoryEndpoint = endpoint;
      backgroundDeliveryHistoryState = result && result.found === true ? String(result.state || "unknown") : String(result && result.state || "not_tested");
      backgroundDeliveryHistoryLoadedAt = Date.now();
      backgroundDeliveryHistoryLoaded = true;
    } catch (_) {
      // Do not leave a permanent loading state when the history service is
      // temporarily unavailable. A later focus/pageshow retries this lookup.
      if (!backgroundDeliveryTestBusy) {
        setBackgroundDeliveryStatus("NESS SUITE could not retrieve the previous alert check. Check your connection or run the test again.", "warning");
      }
    }
  }
  async function refreshPushControlsNow() {
    const status = $("push-device-status"), enable = $("enable-push"), disable = $("disable-push");
    voicePushEndpointRegistered = false;
    if (!status || !enable || !disable) return;
    if (!window.isSecureContext || !("serviceWorker" in navigator) || !("PushManager" in window) || !("Notification" in window)) {
      status.textContent = "Background call alerts are not available in this browser or app environment. Calls remain available while NESS Voice is open.";
      setBackgroundDeliveryStatus("This device cannot run a background-alert test in the current app or browser. You can still use NESS Voice while it is open.", "warning");
      enable.disabled = true; enable.hidden = false; disable.hidden = true;
      return;
    }
    const permission = Notification.permission;
    let subscription = null;
    try {
      const reg = voiceServiceWorkerRegistration || await navigator.serviceWorker.ready;
      subscription = await reg.pushManager.getSubscription();
    } catch (_) { /* keep the permission state visible even if subscription lookup fails */ }
    if (isIOSPlatform() && !isStandaloneDisplayMode()) {
      status.textContent = "Add NESS SUITE to your Home Screen before enabling notifications on iPhone or iPad.";
      setBackgroundDeliveryStatus("Add NESS SUITE to your Home Screen, open it from its icon, then run the background-alert test here.", "notice");
      enable.disabled = true; enable.hidden = true; disable.hidden = !subscription;
      showPushPermissionGuidance("After adding NESS SUITE to the Home Screen, launch it from its icon, then return here and enable call notifications.");
      return;
    }
    if (subscription) {
      let endpointRegistered = false;
      let serverStatusKnown = false;
      if (identity && voicePushSetupReady) {
        try {
          const serverState = await postSigned("/api/voip/push/status", { endpoint: subscription.endpoint });
          endpointRegistered = serverState.endpoint_registered === true;
          voicePushEndpointRegistered = endpointRegistered;
          serverStatusKnown = true;
        } catch (_) { /* show a recoverable registration state instead of assuming server ownership */ }
      }
      if (endpointRegistered) await restoreLatestBackgroundTest(subscription.endpoint);
      if (permission === "granted" && endpointRegistered) {
        status.textContent = "Background call alerts are enabled for this NESS SUITE installation. Delivery and interruption still depend on network availability and this device’s notification settings.";
        enable.hidden = true;
        disable.hidden = false;
        showPushPermissionGuidance("");
      } else {
        status.textContent = permission === "denied"
          ? "Notifications for the NESS SUITE website are blocked in this browser. Allow the website permission; device app settings may be an additional control."
          : serverStatusKnown
            ? "This installation still needs to be connected to your NESS Voice identity. Complete notification setup to finish."
            : "NESS SUITE could not confirm this installation’s notification setup. Check the connection and try again.";
        if (!endpointRegistered && !backgroundDeliveryHistoryLoaded) {
          setBackgroundDeliveryStatus("Background call alerts are not connected to this NESS Voice identity yet. Complete notification setup before testing.", "notice");
        }
        enable.hidden = false;
        enable.textContent = permission === "denied" ? "How to re-enable notifications" : "Complete notification setup";
        enable.disabled = permission !== "denied" && (!voicePushSetupReady || !voicePushPublicKey);
        disable.hidden = false;
        showPushPermissionGuidance(permission === "denied"
          ? notificationPermissionRecoveryGuidance(getDeviceNotificationContext())
          : "Complete setup to connect this installation to your NESS Voice identity. Your existing notification permission will be kept; no new permission prompt is needed when it is already allowed.");
      }
      return;
    }
    disable.hidden = true;
    enable.hidden = false;
    if (permission === "denied") {
      status.textContent = "Notifications for the NESS SUITE website are blocked. Re-enable the website permission before using background call alerts.";
      setBackgroundDeliveryStatus("Allow notifications for the NESS SUITE website before testing background delivery. Device app settings may also need to allow alerts.", "notice");
      enable.textContent = "How to re-enable notifications";
      enable.disabled = false;
      showPushPermissionGuidance(notificationPermissionRecoveryGuidance(getDeviceNotificationContext()));
    } else if (permission === "granted") {
      status.textContent = voicePushPublicKey
        ? "Notifications are allowed. Complete setup to connect this installation to your NESS Voice identity."
        : "Background call alerts are temporarily unavailable. NESS Voice remains available while open.";
      setBackgroundDeliveryStatus("Complete notification setup on this installation before running a background-alert test.", "notice");
      enable.textContent = voicePushPublicKey ? "Complete notification setup" : "Call alerts unavailable";
      enable.disabled = !voicePushSetupReady || !voicePushPublicKey;
      showPushPermissionGuidance("");
    } else {
      status.textContent = voicePushPublicKey
        ? "Notifications have not been enabled for this installation. Select the button to allow them."
        : "Background call alerts are temporarily unavailable. NESS Voice remains available while open.";
      setBackgroundDeliveryStatus("Allow notifications for NESS SUITE and complete setup before testing background delivery.", "notice");
      enable.textContent = voicePushSetupReady && voicePushPublicKey ? "Allow call notifications" : "Call alerts unavailable";
      enable.disabled = !voicePushSetupReady || !voicePushPublicKey;
      showPushPermissionGuidance(voicePushPublicKey ? "" : "Call alerts are temporarily unavailable. Please try again later.");
    }
  }
  function refreshPushControls() {
    if (pushControlsRefreshPromise) return pushControlsRefreshPromise;
    const running = refreshPushControlsNow();
    pushControlsRefreshPromise = running.finally(() => {
      if (pushControlsRefreshPromise === wrapped) pushControlsRefreshPromise = null;
      refreshCallAudioControls();
    });
    const wrapped = pushControlsRefreshPromise;
    return wrapped;
  }
  async function finishPushEnable(permissionPromise) {
    const status = $("push-device-status"), enable = $("enable-push"), disable = $("disable-push");
    try {
      const permission = await permissionPromise;
      if (permission === "default") {
        status.textContent = "No notification permission decision was recorded. The system prompt may have been dismissed or timed out.";
        enable.textContent = "Try notification permission again";
        showPushPermissionGuidance("No decision was recorded for NESS SUITE notifications. Use the Allow call notifications button again. If the permission was previously blocked, allow the NESS SUITE website in the browser’s site settings first.");
        return;
      }
      if (permission === "denied") {
        status.textContent = "Notifications for the NESS SUITE website are blocked. NESS Voice cannot override this choice.";
        enable.textContent = "How to re-enable notifications";
        showPushPermissionGuidance(notificationPermissionRecoveryGuidance(getDeviceNotificationContext()));
        return;
      }
      if (permission !== "granted") throw new Error("The browser returned an unknown notification permission state.");
      if (!voiceServiceWorkerRegistration || !voicePushPublicKey) throw new Error("Call alerts are temporarily unavailable.");
      if (!identity) throw new Error("Your NESS Voice identity is not ready.");
      let subscription = await voiceServiceWorkerRegistration.pushManager.getSubscription();
      if (!subscription) {
        subscription = await voiceServiceWorkerRegistration.pushManager.subscribe({
          userVisibleOnly: true,
          applicationServerKey: voicePushPublicKey
        });
      }
      await postSigned("/api/voip/push/subscribe", { subscription: subscription.toJSON() });
      voicePushEndpointRegistered = true;
      status.textContent = "Background call alerts are enabled for this NESS SUITE installation. Delivery and interruptions still depend on the network and the notification settings chosen on this device.";
      enable.hidden = true;
      disable.hidden = false;
      showPushPermissionGuidance("");
      refreshCallAudioControls();
      toast("Background call alerts enabled for this NESS SUITE installation.", "success");
    } catch (err) {
      status.textContent = err && err.message
        ? "Background call alerts could not be enabled: " + err.message
        : "Background call alerts could not be enabled. Review notification permission and connection, then retry.";
      toast("Background call-alert setup was not completed.", "error");
      await refreshPushControls();
    } finally {
      enable.disabled = false;
    }
  }
  async function setupPushControls() {
    const status = $("push-device-status"), enable = $("enable-push"), disable = $("disable-push");
    if (!status || !enable || !disable) return;
    try {
      setupInstallControls();
    } catch (error) {
      // Installation affordances are optional. A UI failure must never block call-alert setup.
      console.warn("PWA install controls could not be initialized; continuing with Web Push:", error && error.message);
    }
    // The permission request is called synchronously inside the button's click handler.
    // No network or Service Worker await is allowed to precede Notification.requestPermission().
    enable.addEventListener("click", () => {
      if (isIOSPlatform() && !isStandaloneDisplayMode()) {
        showPushPermissionGuidance("On iPhone and iPad, first add NESS SUITE to the Home Screen and launch it from that icon. Then enable notifications for the installed NESS SUITE app.");
        return;
      }
      if (Notification.permission === "denied") {
        refreshPushControls();
        showPushPermissionGuidance(notificationPermissionRecoveryGuidance(getDeviceNotificationContext()));
        return;
      }
      if (!voicePushSetupReady || !voicePushPublicKey) {
        status.textContent = "Background call alerts are temporarily unavailable. NESS Voice remains available while open.";
        showPushPermissionGuidance("The background-alert service is not ready. No device permission has been requested. Retry after the service status is restored.");
        return;
      }
      let permissionRequest;
      try {
        permissionRequest = Notification.permission === "granted"
          ? Promise.resolve("granted")
          : Notification.requestPermission();
      } catch (err) {
        status.textContent = "The device could not enable notifications. Review NESS SUITE notification permissions and try again.";
        return;
      }
      enable.disabled = true;
      finishPushEnable(permissionRequest);
    });
    disable.addEventListener("click", async () => {
      disable.disabled = true;
      try {
        const reg = voiceServiceWorkerRegistration || await navigator.serviceWorker.ready;
        const subscription = await reg.pushManager.getSubscription();
        if (subscription) {
          // The origin has one PushSubscription shared with NESS SUITE events.
          // Revoke only this Voice identity's association; never unsubscribe
          // the browser transport and break another service's notifications.
          await postSigned("/api/voip/push/unsubscribe", { endpoint: subscription.endpoint });
        }
        voicePushEndpointRegistered = false;
        status.textContent = "NESS Voice call alerts are disabled for this NESS SUITE installation. Other NESS SUITE notifications remain independently configured.";
        enable.hidden = false;
        disable.hidden = true;
        toast("NESS Voice call notifications disabled.", "success");
      } catch (err) { toast("Call notifications could not be updated right now. Please try again.", "error"); }
      finally { disable.disabled = false; await refreshPushControls(); }
    });
    if (!window.isSecureContext || !("serviceWorker" in navigator) || !("PushManager" in window) || !("Notification" in window)) {
      await refreshPushControls();
      return;
    }
    try {
      voiceServiceWorkerRegistration = await navigator.serviceWorker.register("/service-worker.js?v=20261205-voip-foreground-coordination-v2", { scope: "/", updateViaCache: "none" });
      await navigator.serviceWorker.ready;
      const response = await fetch("/api/voip/push/public-key", { cache: "no-store", credentials: "same-origin" });
      const keyResult = await response.json();
      if (!response.ok || !keyResult.success || !keyResult.supported || !keyResult.public_key) {
        throw new Error("Call alerts are temporarily unavailable.");
      }
      voicePushPublicKey = unb64url(keyResult.public_key);
      if (voicePushPublicKey.length !== 65 || voicePushPublicKey[0] !== 4) throw new Error("Call alerts are temporarily unavailable.");
      voicePushSetupReady = true;
    } catch (err) {
      voicePushSetupReady = false;
      status.textContent = "Background call alerts are temporarily unavailable. NESS Voice remains available while open.";
      enable.textContent = "Call alerts unavailable";
      enable.disabled = true;
    }
    await refreshPushControls();
    refreshCallAudioControls();
    window.addEventListener("focus", () => refreshPushControls().catch(() => {}));
    window.addEventListener("pageshow", () => refreshPushControls().catch(() => {}));
    document.addEventListener("visibilitychange", () => { if (!document.hidden) refreshPushControls().catch(() => {}); });
  }
  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.addEventListener("message", event => {
      const message = event.data || {};
      if (message.type === "NESS_VOICE_WAKE") {
        // The event ID is only a wake-up hint; always fetch authoritative inbox state.
        if (identity && !currentCall) pollIncoming().catch(() => {});
        return;
      }
      if (message.type === "NESS_VOICE_PUSH_WAKE_QUERY") {
        handleForegroundPushWakeQuery(event).catch(error => {
          console.warn("Foreground call-push handoff:", error && error.message);
          try { event.ports && event.ports[0] && event.ports[0].postMessage({ handled: false }); } catch (_) {}
        });
      }
    });
  }
  function ipMaskingSelected() {
    const input = $("call-ip-masking");
    return Boolean(input && !input.disabled && input.checked);
  }
  function compactNch(value) { return window.NessPaymentCheckout ? NessPaymentCheckout.formatNchCompact(value) : String(value == null ? "—" : value).replace(/\B(?=(\d{3})+(?!\d))/g, ","); }
  function exactNch(value) { return window.NessPaymentCheckout ? NessPaymentCheckout.formatNchExact(value) : String(value == null ? "—" : value).replace(/\B(?=(\d{3})+(?!\d))/g, ","); }
  function setExactPaymentAmount(value) {
    const raw = String(value == null ? "" : value).trim();
    if (!/^\d+$/.test(raw) || /^0+$/.test(raw)) throw new Error("Invalid exact NCH amount returned by payment service.");
    const amountNode = $("payment-amount");
    amountNode.dataset.amountNch = raw;
    amountNode.replaceChildren(document.createTextNode(`${exactNch(raw)} `));
    const amountUnit = document.createElement("small"); amountUnit.textContent = "NCH"; amountNode.appendChild(amountUnit);
  }
  function renderIpMaskingOption() {
    const wrap = $("ip-masking-option");
    const input = $("call-ip-masking");
    const note = $("ip-masking-price-note");
    const status = $("ip-masking-subscription-status");
    const subscribe = $("ip-masking-subscribe");
    const privacyNote = $("ip-masking-privacy-note");
    const policy = config && config.ip_masking;
    const subscription = ipMaskingSubscriptionState && ipMaskingSubscriptionState.subscription;
    if (!wrap || !input || !policy || !policy.enabled) {
      if (wrap) wrap.hidden = true;
      if (input) { input.checked = false; input.disabled = true; }
      return;
    }
    wrap.hidden = false;
    const active = Boolean(subscription && subscription.active);
    const relayReady = policy.available === true;
    const salesReady = Boolean(subscription && subscription.sales_available === true)
      || policy.sales_available === true;
    const priceNch = String((subscription && subscription.price_nch) || policy.subscription_price_nch || "").trim();
    const hasPriceNch = /^\d+$/.test(priceNch) && BigInt(priceNch) > 0n;

    // This control must always respond. Before purchase it starts the monthly
    // checkout when sales are qualified; otherwise it gives the precise setup
    // state. Only a paid entitlement plus a qualified relay can select relay mode.
    input.disabled = false;
    if (!active || !relayReady) input.checked = false;
    input.setAttribute("aria-checked", String(Boolean(input.checked)));

    if (note) {
      note.textContent = hasPriceNch
        ? `${compactNch(priceNch)} NCH · 30 days`
        : "NCH price is being updated";
    }
    if (status) {
      status.dataset.state = active && relayReady ? "active" : salesReady ? "ready" : "pending";
      status.textContent = active && relayReady
        ? `Protected until ${new Date(Number(subscription.expires_at) * 1000).toLocaleDateString()}`
        : salesReady ? "Ready to activate" : !relayReady ? "Relay setup pending" : "Payment setup pending";
    }
    if (subscribe) {
      subscribe.hidden = active;
      subscribe.disabled = !hasPriceNch;
      subscribe.textContent = salesReady && hasPriceNch
        ? `Activate · ${compactNch(priceNch)} NCH`
        : hasPriceNch ? "Protection setup pending" : "Price updating";
      subscribe.title = salesReady ? "Activate 30 days of IP privacy" : "IP privacy activation is not yet qualified on this server";
    }
    if (privacyNote) privacyNote.hidden = !(active && relayReady);
  }
  async function refreshIpMaskingSubscriptionStatus() {
    try {
      const result = await postSigned("/api/voip/ip-masking/subscription/status", {});
      ipMaskingSubscriptionState = result;
      if (result.ip_masking && config) config.ip_masking = Object.assign({}, config.ip_masking, result.ip_masking);
      renderIpMaskingOption();
      return result;
    } catch (error) {
      console.warn("Monthly privacy status unavailable:", error && error.message);
      const status = $("ip-masking-subscription-status");
      if (status) status.textContent = "Privacy status unavailable";
      renderIpMaskingOption();
      return null;
    }
  }
  async function loadConfig() {
    const res = await fetch("/api/voip/config", { cache: "no-store" });
    config = await res.json();
    if (!res.ok || !config.success) throw new Error("Voice service configuration unavailable");
    if (window.NessPaymentCheckout) {
      try {
        const quotes = await NessPaymentCheckout.loadCatalogPrices("voip");
        (config.packages || []).forEach(pkg => {
          const quote = quotes[pkg.id] || {};
          pkg.price_nch = quote.status === "quoted" ? String(quote.amount_nch) : null;
          pkg.price_nch_status = quote.status || "unavailable";
          pkg.available = pkg.is_paid === true && Boolean(pkg.price_nch);
        });
      } catch (_) {
        (config.packages || []).forEach(pkg => { if (pkg.is_paid) { pkg.price_nch = null; pkg.price_nch_status = "unavailable"; pkg.available = false; } });
      }
    }
    renderPackages();
    renderIpMaskingOption();
  }
  function fmt(seconds) {
    const n = Math.max(0, Math.floor(Number(seconds) || 0));
    const h = Math.floor(n / 3600), m = Math.floor((n % 3600) / 60), s = n % 60;
    return h ? `${String(h).padStart(2,"0")}:${String(m).padStart(2,"0")}:${String(s).padStart(2,"0")}` : `${String(m).padStart(2,"0")}:${String(s).padStart(2,"0")}`;
  }
  function packageDurationLabel(seconds) {
    const minutes = Math.max(0, Math.floor((Number(seconds) || 0) / 60));
    if (minutes < 60) return `${minutes} min`;
    const hours = Math.floor(minutes / 60);
    const remainder = minutes % 60;
    return remainder ? `${hours} hr ${remainder} min` : `${hours} hr`;
  }
  function updateWalletPreview(wallet) {
    if (config && config.prepaid_required === false && !ipMaskingSelected()) {
      const freeState = $("wallet-balance-state");
      const freeBalance = $("balance-time");
      if (freeBalance) freeBalance.textContent = "FREE";
      if (freeState) {
        freeState.dataset.state = "ready";
        freeState.textContent = "Calling is available on this device";
      }
      if ($("reserved-time-stat")) $("reserved-time-stat").hidden = true;
      const accessLabel = $("call-access-label");
      if (accessLabel) accessLabel.textContent = "Free private calls";
      const timeLabel = $("call-time-label");
      if (timeLabel) timeLabel.textContent = "Call duration";
      const timeSource = $("call-time-source");
      if (timeSource) timeSource.textContent = "Live session";
      const stats = document.querySelector(".wallet-stats");
      if (stats) stats.hidden = true;
      const balanceCaption = document.querySelector(".wallet-balance-preview > span");
      if (balanceCaption) balanceCaption.textContent = "CALLING ACCESS";
      const walletTitle = document.querySelector(".wallet-summary-copy strong");
      if (walletTitle) walletTitle.textContent = "Call access";
      const walletEyebrow = document.querySelector(".wallet-summary-copy .eyebrow");
      if (walletEyebrow) walletEyebrow.textContent = "SERVICE STATUS";
      const walletNote = document.querySelector(".wallet-note");
      if (walletNote) walletNote.textContent = "Private voice calls are available from this device. Your identity and trusted contacts remain protected in this browser profile.";
      return;
    }
    const accessLabel = $("call-access-label");
    if (accessLabel) accessLabel.textContent = "Caller-funded · recipient free";
    const timeLabel = $("call-time-label");
    if (timeLabel) timeLabel.textContent = "Billable time";
    const timeSource = $("call-time-source");
    if (timeSource) timeSource.textContent = "Server-accounted";
    const balanceSeconds = Math.max(0, Math.floor(Number(wallet && wallet.balance_seconds) || 0));
    const reservedSeconds = Math.max(0, Math.floor(Number(wallet && wallet.reserved_seconds) || 0));
    const balance = $("balance-time");
    const state = $("wallet-balance-state");
    if (balance) balance.textContent = fmt(balanceSeconds);
    if (state) {
      state.dataset.state = balanceSeconds > 0 ? "ready" : reservedSeconds > 0 ? "active" : "empty";
      state.textContent = balanceSeconds > 0
        ? "Ready for outgoing calls · credits never expire"
        : reservedSeconds > 0
          ? `${fmt(reservedSeconds)} reserved for an active call`
          : "No call time available · receiving remains free";
    }
    if ($("reserved-time-stat")) {
      $("reserved-time-stat").hidden = reservedSeconds <= 0;
      $("reserved-time").textContent = fmt(reservedSeconds);
    }
  }
  function markWalletPreviewUnavailable() {
    const state = $("wallet-balance-state");
    const balance = $("balance-time");
    if (state) {
      state.dataset.state = hasWalletSnapshot ? "stale" : "unavailable";
      state.textContent = hasWalletSnapshot
        ? "Last confirmed balance · refresh to update"
        : "Balance unavailable · retry refresh";
    }
    if (!hasWalletSnapshot) {
      if (balance) balance.textContent = "—";
      if ($("purchased-time")) $("purchased-time").textContent = "—";
      if ($("consumed-time")) $("consumed-time").textContent = "—";
      if ($("reserved-time-stat")) $("reserved-time-stat").hidden = true;
    }
  }
  async function refreshWallet() {
    if (config && config.prepaid_required === false && !ipMaskingSelected()) {
      hasWalletSnapshot = true;
      const freeWallet = { balance_seconds: 0, reserved_seconds: 0, purchased_seconds: 0, consumed_seconds: 0 };
      updateWalletPreview(freeWallet);
      return freeWallet;
    }
    try {
      const result = await postSigned("/api/voip/wallet", {});
      const wallet = result && result.wallet;
      const fields = ["balance_seconds", "reserved_seconds", "purchased_seconds", "consumed_seconds"];
      if (!wallet || fields.some(field => typeof wallet[field] !== "number" || !Number.isSafeInteger(wallet[field]) || wallet[field] < 0)) {
        throw new Error("Wallet service returned an invalid balance snapshot.");
      }
      updateWalletPreview(wallet);
      $("purchased-time").textContent = fmt(wallet.purchased_seconds);
      $("consumed-time").textContent = fmt(wallet.consumed_seconds);
      hasWalletSnapshot = true;
      return wallet;
    } catch (err) {
      markWalletPreviewUnavailable();
      throw err;
    }
  }
  function updatePackagePreview(packages) {
    const meta = $("packages-preview-meta");
    const status = $("packages-preview-status");
    const list = Array.isArray(packages) ? packages : [];
    const durations = list.map(pkg => Number(pkg.seconds)).filter(value => Number.isFinite(value) && value > 0).sort((a, b) => a - b);
    if (meta) {
      if (!durations.length) meta.textContent = "Package durations are not available yet";
      else {
        const range = durations.length === 1
          ? packageDurationLabel(durations[0])
          : `${packageDurationLabel(durations[0])}–${packageDurationLabel(durations[durations.length - 1])}`;
        meta.textContent = `${durations.length} options · ${range} · never expire`;
      }
    }
    if (status) {
      const configured = list.filter(pkg => pkg.available).length;
      if (!config || config.sales_enabled !== true) {
        status.textContent = "Purchases unavailable";
        status.dataset.state = "locked";
      } else if (configured > 0) {
        status.textContent = `${configured} available`;
        status.dataset.state = "ready";
      } else {
        status.textContent = "Plans awaiting configuration";
        status.dataset.state = "pending";
      }
    }
  }
  function renderPackages() {
    const root = $("packages-list");
    if (root) root.replaceChildren();
    const packagesPanel = document.querySelector(".packages-panel");
    const walletActions = document.querySelector(".wallet-detail-actions");
    if (config && config.prepaid_required === false) {
      if (packagesPanel) packagesPanel.hidden = true;
      if (walletActions) walletActions.hidden = true;
      updateWalletPreview({ balance_seconds: 0, reserved_seconds: 0, purchased_seconds: 0, consumed_seconds: 0 });
      return;
    }
    if (packagesPanel) packagesPanel.hidden = false;
    if (walletActions) walletActions.hidden = false;
    const packages = Array.isArray(config.packages) ? config.packages : [];
    updatePackagePreview(packages);
    packages.forEach(pkg => {
      const row = document.createElement("div"); row.className = "package-row" + (pkg.available ? "" : " package-disabled");
      const main = document.createElement("div"); main.className = "package-main";
      const title = document.createElement("b"); title.textContent = pkg.label;
      const detail = document.createElement("span"); detail.textContent = pkg.available ? `${fmt(pkg.seconds)} credited · never expires` : "Price not configured";
      main.append(title, detail);
      const price = document.createElement("div"); price.className = "package-price";
      price.textContent = pkg.is_paid !== true ? "Free" : (pkg.price_nch ? `${compactNch(pkg.price_nch)} NCH` : "NCH price unavailable");
      const purchasable = Boolean(config.sales_enabled && pkg.available && pkg.price_nch);
      const button = document.createElement("button"); button.className = "button button-secondary"; button.type = "button"; button.textContent = "Buy"; button.disabled = !purchasable;
      button.addEventListener("click", () => createPaymentIntent(pkg));
      row.append(main, price, button); root.appendChild(row);
    });
    if (!config.sales_enabled || !(config.packages || []).some(p => p.available)) {
      const note = document.createElement("div"); note.className = "empty-state";
      note.textContent = !config.sales_enabled ? "Credit sales are currently unavailable. Direct NESS Voice calls remain free." : "Packages are being prepared by the service operator.";
      root.appendChild(note);
    }
  }
  async function createPaymentIntent(pkg) {
    try {
      if (!window.NessPaymentCheckout) throw new Error("Payment recovery module unavailable");
      pendingVoiceCheckout = NessPaymentCheckout.begin("voip", "package_" + pkg.id, "wallet");
      const result = await postSigned("/api/voip/payment-intent", { package_id: pkg.id, checkout_key: pendingVoiceCheckout.checkout_key });
      pendingVoiceCheckout = NessPaymentCheckout.saveIntent(pendingVoiceCheckout, result);
      pendingIntent = result.intent_id;
      pendingPaymentPurpose = "voice";
      $("payment-title").textContent = "Add voice time";
      $("payment-description").textContent = "Pay the exact NCH amount shown below to the PrivateNess payment address.";
      $("verify-payment").textContent = "Verify and credit wallet";
      $("payment-address-value").textContent = result.pay_address;
      const amountNch = String(result.amount_nch == null ? "" : result.amount_nch);
      if (!/^\d+$/.test(amountNch) || /^0+$/.test(amountNch)) {
        throw new Error("We couldn't prepare your payment safely. Please try again shortly.");
      }
      setExactPaymentAmount(amountNch);
      $("payment-description").textContent = `Purchase ${pkg.label} for ${exactNch(amountNch)} NCH. Your wallet receives ${fmt(pkg.seconds)} of non-expiring call time after PrivateNess Network payment verification.`;
      $("payment-tx").value = pendingVoiceCheckout.tx_hash || "";
      $("payment-tx").oninput = () => { try { NessPaymentCheckout.saveTx(pendingVoiceCheckout, $("payment-tx").value); } catch (_) {} };
      if (result.status === "paid") { toast("This Voice purchase is already settled. Refreshing the wallet."); await refreshWallet(); return; }
      if (result.status && result.status !== "pending") { toast(`This payment request is ${result.status}. Keep the original transaction hash and contact support before paying again.`, "error"); return; }
      $("payment-expiry").textContent = `Payment intent expires at ${new Date(result.expires_at).toLocaleTimeString()}.`;
      showModal("payment-modal");
    } catch (_) {
      toast("We couldn't prepare your payment right now. Please try again shortly.", "error");
    }
  }
  async function createIpMaskingSubscriptionIntent() {
    const button = $("ip-masking-subscribe");
    if (!button || button.disabled) return;
    const policy = config && config.ip_masking;
    const subscription = ipMaskingSubscriptionState && ipMaskingSubscriptionState.subscription;
    const salesReady = Boolean((subscription && subscription.sales_available === true)
      || (policy && policy.sales_available === true));
    if (!salesReady) {
      const status = $("ip-masking-subscription-status");
      const relayReady = Boolean(policy && policy.available === true);
      if (status) status.textContent = relayReady ? "Payment setup pending" : "Relay setup pending";
      toast(relayReady ? "IP privacy payment setup is not ready yet." : "IP privacy relay is not deployed yet.", "notice");
      return;
    }
    button.disabled = true;
    try {
      if (!window.NessPaymentCheckout) throw new Error("Payment recovery module unavailable");
      pendingIpMaskingCheckout = NessPaymentCheckout.begin("voip_ipmask", "monthly", "wallet");
      pendingPaymentPurpose = "ipmask";
      const result = await postSigned("/api/voip/ip-masking/subscription/intent", {
        checkout_key: pendingIpMaskingCheckout.checkout_key
      });
      pendingIpMaskingCheckout = NessPaymentCheckout.saveIntent(pendingIpMaskingCheckout, result);
      pendingIntent = result.intent_id;
      if (result.status === "paid") {
        await refreshIpMaskingSubscriptionStatus();
        try { NessPaymentCheckout.clear(pendingIpMaskingCheckout); } catch (_) {}
        pendingIpMaskingCheckout = null;
        toast("Your monthly privacy subscription is already active.", "success");
        return;
      }
      if (result.status && result.status !== "pending") {
        throw new Error("This payment request is no longer active. Keep its transaction hash and contact support before paying again.");
      }
      const amountNch = String(result.amount_nch == null ? "" : result.amount_nch);
      if (!/^\d+$/.test(amountNch) || /^0+$/.test(amountNch) || !result.pay_address) {
        throw new Error("We couldn't prepare this payment safely. Please try again shortly.");
      }
      $("payment-address-value").textContent = result.pay_address;
      setExactPaymentAmount(amountNch);
      $("payment-title").textContent = "Monthly IP privacy";
      $("payment-description").textContent = `30-day IP privacy subscription. Send exactly ${exactNch(amountNch)} NCH. Your payment is verified by PrivateNess Network.`;
      $("payment-tx").value = pendingIpMaskingCheckout.tx_hash || "";
      $("payment-tx").oninput = () => { try { NessPaymentCheckout.saveTx(pendingIpMaskingCheckout, $("payment-tx").value); } catch (_) {} };
      $("payment-expiry").textContent = `This payment request expires at ${new Date(result.expires_at).toLocaleTimeString()}. Pay only the exact amount shown.`;
      $("verify-payment").textContent = "Verify subscription";
      showModal("payment-modal");
    } catch (error) {
      toast(error && error.message ? error.message : "We couldn't prepare the privacy subscription right now.", "error");
    } finally {
      button.disabled = false;
    }
  }
  async function verifyPayment() {
    const tx = $("payment-tx").value.trim();
    if (!pendingIntent || !tx) { toast("Enter the confirmed NCH transaction hash.", "error"); return; }
    const btn = $("verify-payment"); btn.disabled = true; btn.textContent = "Verifying on-chain…";
    const checkoutRecord = pendingPaymentPurpose === "ipmask" ? pendingIpMaskingCheckout : pendingVoiceCheckout;
    const verifyPath = pendingPaymentPurpose === "ipmask"
      ? "/api/voip/ip-masking/subscription/verify"
      : "/api/voip/payment-verify";
    try {
      try { NessPaymentCheckout.saveTx(checkoutRecord, tx); } catch (_) {}
      const checkout = window.NessPaymentCheckout;
      if (!checkout || typeof checkout.verifyWithRetry !== "function") {
        throw new Error("Payment verification is temporarily unavailable. Refresh this page and try again.");
      }
      const result = await checkout.verifyWithRetry(
        () => postSigned(verifyPath, { intent_id: pendingIntent, tx_hash: tx }),
        {
          maxAttempts: 3,
          onAttempt: (attempt, maxAttempts) => {
            btn.textContent = `Checking transfer (${attempt}/${maxAttempts})…`;
          }
        }
      );
      try { NessPaymentCheckout.clear(checkoutRecord); } catch (_) {}
      if (pendingPaymentPurpose === "ipmask") {
        pendingIpMaskingCheckout = null;
        pendingIntent = null;
        pendingPaymentPurpose = "voice";
        hideModal("payment-modal");
        await refreshIpMaskingSubscriptionStatus();
        toast("Your 30-day IP privacy subscription is active.", "success");
      } else {
        pendingVoiceCheckout = null;
        pendingIntent = null; hideModal("payment-modal");
        await refreshWallet();
        toast(`Wallet credited with ${fmt(result.credited_seconds)} of call time.`);
      }
    } catch (err) { toast(err.message, "error"); }
    finally {
      btn.disabled = false;
      btn.textContent = pendingPaymentPurpose === "ipmask" ? "Verify subscription" : "Verify and credit wallet";
    }
  }
  const modalFocusOrigins = new WeakMap();
  const modalKeyHandlers = new WeakMap();
  function showModal(id) {
    const modal = $(id);
    if (!modal) return;
    modalFocusOrigins.set(modal, document.activeElement);
    modal.hidden = false;
    if (id === "trust-contact-modal") return;
    const handler = event => {
      if (event.key === "Escape") {
        event.preventDefault();
        if (id !== "installed-identity-gate") hideModal(id);
        return;
      }
      if (event.key !== "Tab") return;
      const focusable = Array.from(modal.querySelectorAll('button:not(:disabled), input:not(:disabled), textarea:not(:disabled), select:not(:disabled), [href], [tabindex]:not([tabindex="-1"])'))
        .filter(element => !element.hidden && element.getAttribute("aria-hidden") !== "true");
      if (!focusable.length) { event.preventDefault(); return; }
      const first = focusable[0], last = focusable[focusable.length - 1];
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
    };
    modal.addEventListener("keydown", handler);
    modalKeyHandlers.set(modal, handler);
    const first = modal.querySelector('button:not(:disabled), input:not(:disabled), textarea:not(:disabled), select:not(:disabled)');
    if (first) setTimeout(() => { if (!modal.hidden) first.focus(); }, 0);
  }
  function hideModal(id, force) {
    if (id === "installed-identity-gate" && standaloneIdentityGateActive && !force) return;
    const modal = $(id);
    if (modal) {
      modal.hidden = true;
      const handler = modalKeyHandlers.get(modal);
      if (handler) { modal.removeEventListener("keydown", handler); modalKeyHandlers.delete(modal); }
      const origin = modalFocusOrigins.get(modal);
      if (origin && typeof origin.focus === "function") origin.focus();
    }
    if (id === "contact-details-modal") {
      activeContactId = null;
      $("contact-code-copy-fallback").hidden = true;
      if (pendingIncomingCall && identity && tabIsLeader && !document.hidden) setTimeout(() => pollIncoming().catch(() => {}), 120);
    }
    if (id === "backup-modal") {
      resetBackupFlow();
      if (standaloneIdentityGateActive && !identity) setTimeout(presentStandaloneIdentityGate, 0);
    }
  }
  function setContactImportStatus(state, message, action) {
    const status = $("contact-import-status");
    const actionRoot = $("contact-import-actions");
    const actionButton = $("contact-import-action");
    status.dataset.state = state;
    status.textContent = message;
    $("contact-code").setAttribute("aria-invalid", state === "error" ? "true" : "false");
    $("import-contact").disabled = state !== "ready";
    $("contact-import-preview").hidden = state !== "ready";
    if (state !== "ready") {
      $("contact-preview-id").textContent = "—";
      $("contact-preview-fingerprint").textContent = "—";
    }
    actionButton.onclick = null;
    actionRoot.hidden = !action || typeof action.run !== "function";
    if (actionRoot.hidden) return;
    actionButton.textContent = action.label;
    actionButton.disabled = false;
    actionButton.onclick = async () => {
      if (actionButton.disabled) return;
      actionButton.disabled = true;
      try { await action.run(); }
      catch (err) { setContactImportStatus("error", err.message || "That action could not be completed."); }
      finally { actionButton.disabled = false; }
    };
  }
  async function inspectContactCode(raw) {
    if (String(raw == null ? "" : raw).length > 24000) return { kind: "error", message: "This identity code is larger than the supported import limit." };
    if (!identity) return { kind: "error", message: "Your identity is still being prepared. Try again shortly." };
    if (!window.NessVoiceIdentity || typeof window.NessVoiceIdentity.parseImportInput !== "function") {
      return { kind: "error", message: "The identity-code verifier could not load. Reload NESS Voice before importing a contact." };
    }
    const parsed = window.NessVoiceIdentity.parseImportInput(raw, identity.walletId);
    if (parsed.kind === "self") {
      return { kind: "self", message: "This is the identity active in this browser profile. To add another person, use the code from their separate browser profile." };
    }
    if (parsed.kind !== "share-code") return { kind: "error", message: parsed.message || "This identity code could not be recognized." };

    const publicJwk = canonicalJwk(parsed.publicJwk);
    let walletId;
    try {
      walletId = await calcWalletId(publicJwk);
      if (walletId !== parsed.walletId) {
        return { kind: "error", message: "The public key does not match the identity ID in this code. Ask the sender to copy a fresh code." };
      }
      await crypto.subtle.importKey("jwk", publicJwk, { name: "ECDSA", namedCurve: "P-256" }, false, ["verify"]);
    } catch (_) {
      return { kind: "error", message: "This code does not contain a usable P-256 public identity key." };
    }
    if (walletId === identity.walletId) {
      return { kind: "self", message: "This is your own active identity. Share its complete public identity code with another person instead." };
    }
    if (contacts[walletId]) {
      return { kind: "duplicate", walletId, message: `${contactLabel(walletId, contacts[walletId])} is already saved in this profile. Open its details to review trust or block settings.` };
    }
    if (blockedIds.has(walletId)) {
      return { kind: "blocked", walletId, message: "This identity is blocked in this profile. Unblock it before adding it as a contact." };
    }
    if (Object.keys(contacts).length >= MAX_CONTACTS_PER_PROFILE) {
      return { kind: "error", message: `This profile has reached the ${MAX_CONTACTS_PER_PROFILE}-contact limit. Remove an unused contact before adding another.` };
    }
    return { kind: "ready", walletId, publicJwk, fingerprint: await calcFingerprint(publicJwk) };
  }
  async function validateContactCode(expectedSequence) {
    const sequence = Number.isInteger(expectedSequence) ? expectedSequence : ++contactValidationSequence;
    const raw = $("contact-code").value;
    if (!raw.trim()) {
      setContactImportStatus("idle", "Paste an identity code to check it before adding a contact.");
      return;
    }
    setContactImportStatus("checking", "Checking identity code and public key…");
    const result = await inspectContactCode(raw);
    if (sequence !== contactValidationSequence) return;
    if (result.kind !== "ready") {
      if (result.kind === "self") {
        setContactImportStatus("notice", result.message, {
          label: "Copy my complete identity code",
          run: () => copyIdentityCode()
        });
      } else if (result.kind === "duplicate") {
        const walletId = result.walletId || result.wallet_id;
        setContactImportStatus("notice", result.message, {
          label: "Open saved contact",
          run: () => openContactDetails(walletId)
        });
      } else if (result.kind === "blocked") {
        const walletId = result.walletId || result.wallet_id;
        setContactImportStatus("notice", result.message, {
          label: "Unblock this identity",
          run: async () => {
            await setBlocked(walletId, false);
            await validateContactCode();
          }
        });
      } else if (result.kind === "incomplete-code") {
        setContactImportStatus("error", result.message);
      } else {
        setContactImportStatus("error", result.message);
      }
      return;
    }
    $("contact-preview-id").textContent = shortVoiceId(result.walletId);
    $("contact-preview-fingerprint").textContent = result.fingerprint;
    setContactImportStatus("ready", "Identity code is valid. Review the fingerprint before saving this contact.");
  }
  function scheduleContactCodeCheck() {
    clearTimeout(contactValidationTimer);
    // Invalidate any older async parse immediately, not only after the debounce.
    // Otherwise a slow result for the previous paste could briefly replace current feedback.
    const sequence = ++contactValidationSequence;
    setContactImportStatus("checking", "Checking the complete identity code…");
    contactValidationTimer = setTimeout(() => {
      validateContactCode(sequence).catch(() => {
        if (sequence === contactValidationSequence) setContactImportStatus("error", "The identity code could not be checked. Try again.");
      });
    }, 220);
  }
  function requestContactTrust(fingerprint, walletId, options) {
    return new Promise((resolve) => {
      const settings = options || {};
      const mode = settings.mode === "verify" ? "verify" : "add";
      const modal = $("trust-contact-modal");
      const confirmButton = $("confirm-trust-contact");
      const cancelButton = $("cancel-trust-contact");
      const copyButton = $("copy-trust-fingerprint");
      const checkbox = $("trust-fingerprint-confirm");
      const previousFocus = document.activeElement;
      let settled = false;
      const finish = (result) => {
        if (settled) return;
        settled = true;
        confirmButton.removeEventListener("click", onConfirm);
        cancelButton.removeEventListener("click", onCancel);
        copyButton.removeEventListener("click", onCopy);
        checkbox.removeEventListener("change", onCheck);
        modal.removeEventListener("click", onBackdrop);
        document.removeEventListener("keydown", onKeydown);
        hideModal("trust-contact-modal");
        if (previousFocus && typeof previousFocus.focus === "function") previousFocus.focus();
        resolve(result);
      };
      const onConfirm = () => {
        if (!checkbox.checked) return;
        finish({ confirmed: true, name: cleanContactName($("trust-contact-name").value) });
      };
      const onCancel = () => finish(null);
      const onCheck = () => { confirmButton.disabled = !checkbox.checked; };
      const onBackdrop = (event) => { if (event.target === modal) finish(null); };
      const onKeydown = (event) => {
        if (event.key === "Escape") { event.preventDefault(); finish(null); return; }
        if (event.key === "Tab") {
          const focusable = [$("trust-contact-name"), copyButton, checkbox, cancelButton, confirmButton].filter(el => !el.disabled && !el.hidden);
          const first = focusable[0], last = focusable[focusable.length - 1];
          if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
          else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
        }
      };
      const onCopy = async () => {
        const copied = await copyText(fingerprint);
        toast(copied ? "Fingerprint copied. Compare every group with your contact." : "Select the fingerprint above and copy it manually.", copied ? "success" : "error");
      };
      $("trust-contact-fingerprint").textContent = fingerprint;
      $("trust-contact-id").textContent = shortVoiceId(walletId);
      $("trust-contact-name").value = cleanContactName(settings.name || "");
      $("trust-contact-name").disabled = mode === "verify";
      $("trust-contact-title").textContent = mode === "verify" ? "Confirm this contact identity" : "Verify this identity";
      $("trust-contact-description").textContent = mode === "verify"
        ? "Compare the full fingerprint again with the person through a separate trusted channel. This confirms key continuity; it does not verify a real-world name."
        : "Compare the full fingerprint with the person through a separate trusted channel before saving. A valid code proves key consistency, not a real-world name.";
      confirmButton.textContent = mode === "verify" ? "Confirm fingerprint" : "Save trusted contact";
      checkbox.checked = false;
      confirmButton.disabled = true;
      confirmButton.addEventListener("click", onConfirm);
      cancelButton.addEventListener("click", onCancel);
      copyButton.addEventListener("click", onCopy);
      checkbox.addEventListener("change", onCheck);
      modal.addEventListener("click", onBackdrop);
      document.addEventListener("keydown", onKeydown);
      showModal("trust-contact-modal");
      if (mode === "verify") copyButton.focus();
      else $("trust-contact-name").focus();
    });
  }
  async function importContactCode(raw) {
    const inspected = await inspectContactCode(raw);
    if (inspected.kind === "self") return { kind: "self", message: inspected.message };
    if (inspected.kind === "duplicate") return { kind: "duplicate", walletId: inspected.walletId, message: inspected.message };
    if (inspected.kind !== "ready") throw new Error(inspected.message || "This identity cannot be added.");
    const approval = await requestContactTrust(inspected.fingerprint, inspected.walletId);
    if (!approval) return { kind: "cancelled" };
    const now = Date.now();
    const contact = {
      walletId: inspected.walletId,
      publicJwk: inspected.publicJwk,
      fingerprint: inspected.fingerprint,
      name: cleanContactName(approval.name),
      note: "",
      addedAt: now,
      fingerprintConfirmedAt: now
    };
    try {
      await saveContact(contact);
    } catch (err) {
      if (/added in another tab/i.test(err.message)) {
        await loadContactsFromLocal();
        if (contacts[contact.walletId]) return { kind: "duplicate", walletId: contact.walletId, message: `${contactLabel(contact.walletId, contacts[contact.walletId])} was added from another NESS Voice tab.` };
      }
      throw err;
    }
    contacts[contact.walletId] = contact;
    renderContacts();
    return { kind: "added", walletId: contact.walletId, name: contact.name };
  }
  async function reconfirmActiveContact() {
    const current = contacts[activeContactId];
    if (!current || blockedIds.has(activeContactId) || activeContactOperation) return;
    activeContactOperation = true;
    updateContactDetailActions();
    try {
      const fingerprint = await calcFingerprint(current.publicJwk);
      if (current.fingerprint && current.fingerprint !== fingerprint) {
        throw new Error("This contact's saved fingerprint does not match its public key. Remove it and import a fresh identity code.");
      }
      const approval = await requestContactTrust(fingerprint, current.walletId, { mode: "verify", name: current.name });
      if (!approval) return;
      const updated = Object.assign({}, current, { fingerprint, fingerprintConfirmedAt: Date.now() });
      await updateContact(updated);
      contacts[current.walletId] = updated;
      renderContacts();
      updateContactDetailsContent(updated);
      toast("Fingerprint comparison recorded. This contact is now enabled for calls.", "success");
    } finally {
      activeContactOperation = false;
      updateContactDetailActions();
    }
  }
  function updateContactDetailsContent(contact) {
    if (!contact) return;
    $("edit-contact-name").value = cleanContactName(contact.name);
    $("edit-contact-note").value = cleanContactNote(contact.note);
    $("edit-contact-id").textContent = contact.walletId;
    $("edit-contact-fingerprint").textContent = contact.fingerprint || "Fingerprint unavailable";
    const verifiedAt = Number(contact.fingerprintConfirmedAt || 0);
    $("contact-trust-status").textContent = verifiedAt > 0
      ? `Fingerprint comparison recorded ${new Date(verifiedAt).toLocaleString()}. Reconfirm it whenever you suspect a key change.`
      : "Fingerprint comparison has not been recorded in this profile. Verify it through a separate trusted channel before calling.";
    $("edit-contact-added").textContent = contact.addedAt ? `Added ${new Date(contact.addedAt).toLocaleString()}.` : "Added date unavailable.";
  }
  async function copyActiveContactIdentityCode() {
    const contact = contacts[activeContactId];
    if (!contact) return;
    const code = buildContactIdentityCode(contact);
    const copied = await copyText(code);
    if (copied) toast("Complete public identity code copied.", "success");
    else {
      const fallback = $("contact-code-copy-fallback");
      const area = $("contact-code-copy-value");
      area.value = code;
      fallback.hidden = false;
      area.focus();
      area.select();
      area.setSelectionRange(0, area.value.length);
      toast("Clipboard access was unavailable. The complete code is selected below for manual copying.", "error");
    }
  }
  function createContactAction(label, iconName, className, handler, disabled) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = className || "button button-quiet";
    button.disabled = Boolean(disabled);
    if (iconName) button.appendChild(makeVoiceIcon(iconName));
    button.appendChild(document.createTextNode(label));
    button.addEventListener("click", handler);
    return button;
  }
  function filteredContactIds() {
    const query = String($("contact-search").value || "").trim().toLocaleLowerCase();
    const ids = Object.keys(contacts).sort((left, right) => contactLabel(left, contacts[left]).localeCompare(contactLabel(right, contacts[right])));
    const stateFor = id => blockedIds.has(id) ? "blocked" : Number(contacts[id].fingerprintConfirmedAt) > 0 ? "ready" : "review";
    return ids.filter(id => {
      const contact = contacts[id];
      const haystack = [contactLabel(id, contact), id, contact.fingerprint || "", contact.note || ""].join(" ").toLocaleLowerCase();
      return (!query || haystack.includes(query)) && (contactsViewFilter === "all" || stateFor(id) === contactsViewFilter);
    });
  }

  function renderContacts() {
    const root = $("contacts-list"), select = $("call-contact"), blockedRoot = $("blocked-list");
    const previousSelection = select.value;
    root.replaceChildren(); select.replaceChildren(); blockedRoot.replaceChildren();
    const query = String($("contact-search").value || "").trim().toLocaleLowerCase();
    const placeholder = document.createElement("option");
    placeholder.value = "";
    placeholder.textContent = "Choose a contact…";
    select.appendChild(placeholder);
    const ids = Object.keys(contacts).sort((left, right) => contactLabel(left, contacts[left]).localeCompare(contactLabel(right, contacts[right])));
    const stateFor = id => blockedIds.has(id) ? "blocked" : Number(contacts[id].fingerprintConfirmedAt) > 0 ? "ready" : "review";
    const readyCount = ids.filter(id => stateFor(id) === "ready").length;
    const reviewCount = ids.filter(id => stateFor(id) === "review").length;
    const blockedContactCount = ids.filter(id => stateFor(id) === "blocked").length;
    const filterCounts = { all: ids.length, ready: readyCount, review: reviewCount, blocked: blockedContactCount };
    Object.entries(filterCounts).forEach(([filter, count]) => {
      const countNode = $(`filter-count-${filter}`);
      if (countNode) countNode.textContent = String(count);
    });
    document.querySelectorAll("[data-contact-filter]").forEach(button => {
      const selected = button.dataset.contactFilter === contactsViewFilter;
      button.classList.toggle("is-active", selected);
      button.setAttribute("aria-pressed", String(selected));
    });
    const visibleIds = filteredContactIds();
    const pageCount = Math.max(1, Math.ceil(visibleIds.length / CONTACTS_PAGE_SIZE));
    contactsPage = Math.min(Math.max(1, contactsPage), pageCount);
    const pageStart = (contactsPage - 1) * CONTACTS_PAGE_SIZE;
    const pageIds = visibleIds.slice(pageStart, pageStart + CONTACTS_PAGE_SIZE);
    $("contact-count").textContent = String(ids.length);
    const summaryParts = [`${ids.length} ${ids.length === 1 ? "contact" : "contacts"}`];
    if (readyCount) summaryParts.push(`${readyCount} ready to call`);
    if (reviewCount) summaryParts.push(`${reviewCount} to verify`);
    if (blockedContactCount) summaryParts.push(`${blockedContactCount} blocked`);
    $("contact-summary").textContent = ids.length ? summaryParts.join(" · ") : "0 contacts · Add your first contact below";
    root.classList.remove("is-scrollable");
    root.removeAttribute("tabindex");
    root.removeAttribute("aria-describedby");
    const pagination = $("contacts-pagination");
    if (pagination) {
      pagination.hidden = visibleIds.length <= CONTACTS_PAGE_SIZE;
      $("contacts-page-prev").disabled = contactsPage <= 1;
      $("contacts-page-next").disabled = contactsPage >= pageCount;
      $("contacts-page-status").textContent = visibleIds.length
        ? `Page ${contactsPage} of ${pageCount} · ${pageStart + 1}–${Math.min(pageStart + CONTACTS_PAGE_SIZE, visibleIds.length)} of ${visibleIds.length}`
        : "No contacts";
    }
    const contactCountBadge = $("voice-tab-contact-count");
    if (contactCountBadge) contactCountBadge.textContent = String(ids.length);
    $("clear-contact-search").hidden = !String($("contact-search").value || "").trim();
    $("contact-filter-group").hidden = ids.length === 0;
    const contactsToolbar = $("contacts-toolbar");
    if (contactsToolbar) contactsToolbar.hidden = ids.length === 0;
    if (!ids.length) {
      const empty = document.createElement("div");
      empty.className = "empty-state contact-first-use";
      const message = document.createElement("span");
      const title = document.createElement("strong");
      title.textContent = "Your contact list is empty";
      message.textContent = "Use Add a contact above to scan a NESS QR invitation or review a public identity code. A person appears here only after you choose to save the reviewed identity.";
      empty.append(title, message);
      root.appendChild(empty);
    } else if (!visibleIds.length) {
      const empty = document.createElement("div");
      empty.className = "empty-state contact-filter-empty";
      const message = document.createElement("span");
      message.textContent = query
        ? "No contacts match this search and filter. Adjust either one to see more contacts."
        : contactsViewFilter === "ready" ? "No contacts are ready to call yet. Confirm a contact's full fingerprint before calling."
        : contactsViewFilter === "review" ? "All saved contacts have a recorded fingerprint comparison."
        : contactsViewFilter === "blocked" ? "No saved contacts are blocked in this profile."
        : "No contacts match the current view.";
      empty.appendChild(message);
      if (query || contactsViewFilter !== "all") {
        const reset = document.createElement("button");
        reset.type = "button";
        reset.className = "button button-quiet";
        reset.textContent = "Clear search and filters";
        reset.addEventListener("click", () => {
          $("contact-search").value = "";
          contactsViewFilter = "all";
          contactsPage = 1;
          renderContacts();
          const allFilter = document.querySelector('[data-contact-filter="all"]');
          if (allFilter) allFilter.focus();
        });
        empty.appendChild(reset);
      }
      root.appendChild(empty);
    }
    // The call selector must not be limited to the currently visible page.
    // Pagination bounds the rendered contact cards only.
    visibleIds.forEach(id => {
      const contact = contacts[id];
      if (blockedIds.has(id)) return;
      const fingerprintPinned = Number(contact.fingerprintConfirmedAt) > 0;
      const option = document.createElement("option");
      option.value = id;
      option.disabled = !fingerprintPinned;
      option.textContent = fingerprintPinned
        ? `${contactLabel(id, contact)} · ${shortVoiceId(id)}`
        : `${contactLabel(id, contact)} · fingerprint review required`;
      select.appendChild(option);
    });
    pageIds.forEach(id => {
      const contact = contacts[id];
      const isBlocked = blockedIds.has(id);
      const row = document.createElement("article");
      row.setAttribute("role", "listitem");
      row.className = "contact-card" + (isBlocked ? " is-blocked" : "");
      row.dataset.walletId = id;
      const avatar = document.createElement("div");
      avatar.className = "identity-avatar" + (isBlocked ? " identity-avatar-blocked" : "");
      avatar.setAttribute("aria-hidden", "true");
      avatar.appendChild(makeVoiceIcon(isBlocked ? "blocked-contact" : "contact"));
      const main = document.createElement("div"); main.className = "contact-main";
      const name = document.createElement("b"); name.textContent = contactLabel(id, contact);
      const publicId = document.createElement("small"); publicId.className = "contact-public-id"; publicId.textContent = shortVoiceId(id);
      const presence = document.createElement("span"); presence.className = "contact-presence"; presence.dataset.presenceId = id;
      const presenceState = contactPresence[id] || "unknown";
      presence.dataset.state = presenceState;
      presence.textContent = presenceState === "online" ? "Online" : presenceState === "busy" ? "Busy" : presenceState === "away" ? "Away" : presenceState === "offline" ? "Offline" : "Presence unavailable";
      const state = document.createElement("span"); state.className = "contact-state";
      const fingerprintPinned = Number(contact.fingerprintConfirmedAt) > 0;
      state.textContent = isBlocked ? "Blocked · calls disabled" : (fingerprintPinned ? "Fingerprint comparison recorded" : "Fingerprint review required before calling");
      main.append(name, publicId, presence, state);
      const actions = document.createElement("div"); actions.className = "contact-actions";
      const call = createContactAction(fingerprintPinned ? "Call" : "Verify", fingerprintPinned ? "call-outgoing" : "shield-check", "button button-quiet contact-call", () => {
        if (isBlocked || currentCall) return;
        if (!fingerprintPinned) { openContactDetails(id); return; }
        select.value = id;
        startOutgoingCall();
      }, isBlocked || Boolean(currentCall || tabActiveCall));
      call.setAttribute("aria-label", fingerprintPinned ? `Call ${contactLabel(id, contact)}` : `Verify ${contactLabel(id, contact)} before calling`);
      const details = createContactAction("Details", "contact-card", "button button-secondary contact-details", () => openContactDetails(id));
      details.setAttribute("aria-label", `View ${contactLabel(id, contact)} contact details`);
      actions.append(call, details);
      row.append(avatar, main, actions);
      root.appendChild(row);
    });
    const blockedOnly = Array.from(blockedIds).filter(id => !contacts[id]).sort();
    $("blocked-count").textContent = String(blockedIds.size);
    $("blocked-group").hidden = blockedIds.size === 0;
    blockedOnly.forEach(id => {
      const row = document.createElement("div"); row.className = "blocked-identity-row";
      const label = document.createElement("code"); label.textContent = shortVoiceId(id);
      const unblock = document.createElement("button"); unblock.type = "button"; unblock.className = "button button-quiet"; unblock.textContent = "Unblock";
      unblock.addEventListener("click", () => setBlocked(id, false).catch(err => toast(err.message, "error")));
      row.append(label, unblock); blockedRoot.appendChild(row);
    });
    if (blockedIds.size && !blockedOnly.length) {
      const note = document.createElement("p"); note.className = "microcopy"; note.textContent = "All blocked identities are also saved contacts. Open a contact's details to unblock it.";
      blockedRoot.appendChild(note);
    }
    if (previousSelection && contacts[previousSelection] && !blockedIds.has(previousSelection) && Number(contacts[previousSelection].fingerprintConfirmedAt) > 0) select.value = previousSelection;
    $("start-call").disabled = !hasCallableContacts() || Boolean(currentCall || tabActiveCall);
  }
  function openContactDetails(walletId) {
    const contact = contacts[walletId];
    if (!contact) return;
    setVoiceView("contacts");
    activeContactId = walletId;
    $("contact-code-copy-fallback").hidden = true;
    updateContactDetailsContent(contact);
    $("contact-remove-confirm").hidden = true;
    updateContactDetailActions();
    showModal("contact-details-modal");
    $("edit-contact-name").focus();
  }
  function updateContactDetailActions() {
    if (!activeContactId) return;
    const contact = contacts[activeContactId];
    if (!contact) return;
    const isBlocked = blockedIds.has(activeContactId);
    const fingerprintPinned = Number(contact.fingerprintConfirmedAt) > 0;
    const activeWithPeer = Boolean(currentCall && currentCall.peerId === activeContactId);
    $("toggle-contact-block").textContent = isBlocked ? "Unblock contact" : "Block contact";
    $("toggle-contact-block").classList.toggle("button-danger", !isBlocked);
    $("toggle-contact-block").disabled = activeWithPeer || activeContactOperation;
    $("toggle-contact-block").title = activeWithPeer ? "End the active call before changing this block status." : "";
    $("call-contact-now").disabled = isBlocked || !fingerprintPinned || Boolean(currentCall || tabActiveCall);
    $("call-contact-now").textContent = isBlocked ? "Blocked" : fingerprintPinned ? "Call" : "Verify fingerprint first";
    $("verify-contact-fingerprint").hidden = isBlocked || fingerprintPinned;
    $("verify-contact-fingerprint").disabled = isBlocked || activeContactOperation;
    $("remove-contact").disabled = activeWithPeer || activeContactOperation;
    $("save-contact-details").disabled = activeContactOperation;
  }
  async function saveContactDetails() {
    const contact = contacts[activeContactId];
    if (!contact || activeContactOperation) return;
    activeContactOperation = true;
    updateContactDetailActions();
    const updated = Object.assign({}, contact, {
      name: cleanContactName($("edit-contact-name").value),
      note: cleanContactNote($("edit-contact-note").value),
      updatedAt: Date.now()
    });
    try {
      await updateContact(updated);
      contacts[activeContactId] = updated;
      renderContacts();
      updateContactDetailsContent(updated);
      toast("Contact details saved on this device.", "success");
    } finally {
      activeContactOperation = false;
      updateContactDetailActions();
    }
  }
  async function copyActiveContactFingerprint() {
    const contact = contacts[activeContactId];
    if (!contact || !contact.fingerprint) return;
    const copied = await copyText(contact.fingerprint);
    toast(copied ? "Fingerprint copied." : "Select the fingerprint and copy it manually.", copied ? "success" : "error");
  }
  function callActiveContact() {
    if (!activeContactId || blockedIds.has(activeContactId) || currentCall) return;
    $("call-contact").value = activeContactId;
    hideModal("contact-details-modal");
    startOutgoingCall();
  }
  async function toggleActiveContactBlock() {
    if (!activeContactId) return;
    await setBlocked(activeContactId, !blockedIds.has(activeContactId));
  }
  function showRemoveContactConfirmation() {
    if (!activeContactId || (currentCall && currentCall.peerId === activeContactId)) return;
    $("contact-remove-confirm").hidden = false;
    $("confirm-remove-contact").focus();
  }
  async function confirmRemoveContact() {
    const walletId = activeContactId;
    if (!walletId || (currentCall && currentCall.peerId === walletId)) return;
    await removeContact(walletId);
    delete contacts[walletId];
    activeContactId = null;
    hideModal("contact-details-modal");
    renderContacts();
    toast("Contact removed from this profile. Its blocked status, if any, is unchanged.");
  }
  async function verifySignal(message, signature, senderId) {
    const contact = contacts[senderId];
    if (!contact) throw new Error("Incoming signal from an untrusted identity. Import and verify its identity code first.");
    if (!message || message.from !== senderId || message.to !== identity.walletId || !currentCall || message.call_id !== currentCall.id) throw new Error("Signal identity or call binding mismatch");
    const pub = await crypto.subtle.importKey("jwk", contact.publicJwk, { name: "ECDSA", namedCurve: "P-256" }, false, ["verify"]);
    const valid = await crypto.subtle.verify({ name: "ECDSA", hash: "SHA-256" }, pub, unb64url(signature), encoder.encode(canonical(message)));
    if (!valid) throw new Error("Signal signature verification failed");
    return message;
  }
  async function sendSignal(type, data) {
    if (!currentCall) return;
    if (String(currentCall.privacyMode || "direct") === "relay") {
      if (type === "relay-renewal-request") {
        const generation = Number(data && data.generation);
        if (!Number.isSafeInteger(generation) || generation < 1) throw new Error("Invalid protected relay renewal generation.");
        data = { generation };
      } else if (type === "ice") {
        const candidate = data && typeof data.candidate === "string"
          ? sanitizeRelayCandidate(data.candidate) : null;
        if (candidate === null) {
          throw new Error("Paid IP masking rejected a non-relay ICE candidate. Direct-address signaling is forbidden.");
        }
        data = { ...data, candidate };
      } else if (["offer", "answer", "ice-restart"].includes(type)) {
        if (!data || typeof data.sdp !== "string") throw new Error("Malformed relay SDP.");
        data = { ...data, sdp: sanitizeRelaySdp(data.sdp) };
      }
    }
    const message = { v: 1, call_id: currentCall.id, from: identity.walletId, to: currentCall.peerId, type, data };
    const signature = await signObject(identity.privateKey, message);
    const payload = { message, signature };
    signalQueue = signalQueue.then(() => postSigned(`/api/voip/calls/${encodeURIComponent(currentCall.id)}/signal`, { signal_type: type, payload }));
    return signalQueue;
  }
  function startSignalPolling() {
    clearInterval(signalTimer);
    signalTimer = setInterval(pollSignals, 900);
    pollSignals();
  }
  async function pollSignals() {
    if (!identity || !currentCall || signalPolling) return;
    signalPolling = true;
    try {
      const result = await postSigned("/api/voip/signals", { after: signalCursor, call_id: currentCall.id });
      for (const signal of result.signals || []) {
        signalCursor = Math.max(signalCursor, signal.id);
        if (signal.signal_type === "ended" && currentCall && signal.call_id === currentCall.id) {
          finishCall(signal.payload.reason || signal.payload.state || "Call ended", false);
          continue;
        }
        if (!currentCall || signal.call_id !== currentCall.id || signal.sender_id === "system") continue;
        const envelope = signal.payload || {};
        const message = await verifySignal(envelope.message, envelope.signature, signal.sender_id);
        if (message.type === "offer") await handleOffer(message.data, false);
        else if (message.type === "ice-restart") await handleOffer(message.data, true);
        else if (message.type === "answer") await handleAnswer(message.data);
        else if (message.type === "ice") await handleIce(message.data);
        else if (message.type === "relay-renewal-request") await handleRelayRenewalRequest(message.data);
      }
    } catch (err) {
      if (currentCall && !/Call not active|Authentication failed/.test(err.message)) console.warn("NESS Voice signaling:", err.message);
    } finally { signalPolling = false; }
  }
  function normalizeRelayIp(value) {
    let text = String(value || "").trim().replace(/^\[|\]$/g, "").split("%")[0];
    if (!text) return "";
    if (text.includes(":")) {
      try { text = new URL(`http://[${text}]/`).hostname.replace(/^\[|\]$/g, "").toLowerCase(); }
      catch (_) { return ""; }
      return text;
    }
    const octets = text.split(".");
    if (octets.length !== 4 || octets.some(part => !/^\d{1,3}$/.test(part) || Number(part) > 255)) return "";
    return octets.map(part => String(Number(part))).join(".");
  }
  function normalizeExpectedRelayIps(values) {
    if (!Array.isArray(values) || values.length < 1 || values.length > 8) return [];
    const normalized = values.map(normalizeRelayIp);
    if (normalized.some(value => !value) || new Set(normalized).size !== normalized.length) return [];
    return normalized;
  }
  async function loadCallIceConfig(callId) {
    if (!currentCall || String(currentCall.id) !== String(callId)) throw new Error("Call changed before ICE configuration was loaded.");
    const result = await postSigned("/api/voip/ice", { call_id: String(callId) }, { timeoutMs: 6000 });
    if (!result || !result.success || !Array.isArray(result.ice_servers)) throw new Error("Secure call ICE configuration is unavailable.");
    const mode = String(currentCall.privacyMode || "direct");
    const policy = String(result.ice_transport_policy || "all");
    if (mode === "relay") {
      const relayUrls = result.ice_servers.flatMap(server => {
        const urls = Array.isArray(server.urls) ? server.urls : [server.urls];
        return urls.filter(url => typeof url === "string");
      });
      const hasTlsTurn = relayUrls.some(url => /^turns:/i.test(url));
      const onlyTlsTurn = relayUrls.length > 0 && relayUrls.every(url => /^turns:[^\s]+(?:\?transport=tcp)?$/i.test(url));
      if (policy !== "relay" || !hasTlsTurn || !onlyTlsTurn) {
        throw new Error("Protected calls require the qualified split TLS relay. Direct or plaintext TURN fallback is forbidden.");
      }
      const expiresAt = Number(result.turn_credential_expires_at || 0);
      const renewBefore = Number(result.turn_credential_renew_before_sec || 0);
      if (!Number.isSafeInteger(expiresAt) || expiresAt <= Math.floor(Date.now() / 1000) ||
          !Number.isSafeInteger(renewBefore) || renewBefore < 30 || renewBefore > 900 ||
          typeof result.turn_credential_renewable !== "boolean") {
        throw new Error("TURN credential lease metadata is invalid. Paid IP masking cannot continue safely.");
      }
      currentCall.turnCredentialExpiresAt = expiresAt;
      currentCall.turnCredentialGeneration = Number(result.turn_credential_generation || 0);
      currentCall.turnCredentialRenewBeforeSec = renewBefore;
      currentCall.turnCredentialRenewable = result.turn_credential_renewable;
      const expectedLocalRelayIps = normalizeExpectedRelayIps(result.expected_local_relay_ips);
      const expectedRemoteRelayIps = normalizeExpectedRelayIps(result.expected_remote_relay_ips);
      if (!expectedLocalRelayIps.length || !expectedRemoteRelayIps.length) {
        throw new Error("The crossed relay IP bindings are missing or invalid. Protected calling cannot continue.");
      }
      currentCall.expectedLocalRelayIps = expectedLocalRelayIps;
      currentCall.expectedRemoteRelayIps = expectedRemoteRelayIps;
    } else if (policy !== "all" || result.ice_servers.some(server => server.username || server.credential)) {
      throw new Error("Direct call unexpectedly received a TURN credential or relay-only policy.");
    }
    currentCall.iceConfig = { iceServers: result.ice_servers, iceTransportPolicy: policy };
  }
  function sanitizeRelayCandidate(candidateLine) {
    const value = String(candidateLine || "").trim().replace(/^a=/i, "");
    if (!value) return "";
    const tokens = value.split(/\s+/);
    const typeIndex = tokens.findIndex(token => token.toLowerCase() === "typ");
    if (typeIndex < 0 || String(tokens[typeIndex + 1] || "").toLowerCase() !== "relay") return null;
    const safe = [];
    for (let index = 0; index < tokens.length; index += 1) {
      const token = tokens[index].toLowerCase();
      if (token === "raddr" || token === "rport") {
        index += 1;
        continue;
      }
      safe.push(tokens[index]);
    }
    return safe.join(" ");
  }
  function sanitizeRelaySdp(sdp) {
    const lines = String(sdp || "").split(/\r?\n/);
    const clean = [];
    for (const line of lines) {
      const lower = line.trim().toLowerCase();
      if (lower.startsWith("a=candidate:")) {
        const candidate = sanitizeRelayCandidate(line.trim().slice(2));
        if (candidate === null) throw new Error("Paid IP masking rejected SDP containing a non-relay candidate.");
        clean.push(`a=${candidate}`);
        continue;
      }
      if (lower.startsWith("a=remote-candidates:")) {
        throw new Error("Paid IP masking rejected SDP exposing remote candidate addresses.");
      }
      if (lower.startsWith("o=")) {
        const fields = line.trim().slice(2).split(/\s+/);
        const address = String(fields[5] || "");
        if (fields.length < 6 || !["0.0.0.0", "::", "0:0:0:0:0:0:0:0"].includes(address)) {
          throw new Error("Paid IP masking rejected SDP with a concrete origin address.");
        }
      }
      if (lower.startsWith("a=rtcp:")) {
        const fields = line.trim().slice("a=rtcp:".length).split(/\s+/);
        const address = String(fields[fields.length - 1] || "").split("/")[0];
        if (fields.length >= 4 && address && !["0.0.0.0", "::", "0:0:0:0:0:0:0:0"].includes(address)) {
          throw new Error("Paid IP masking rejected SDP with a concrete RTCP address.");
        }
      }
      if (lower.startsWith("c=")) {
        const fields = line.trim().slice(2).split(/\s+/);
        const address = String(fields[2] || "").split("/")[0];
        if (address && !["0.0.0.0", "::", "0:0:0:0:0:0:0:0"].includes(address)) {
          throw new Error("Paid IP masking rejected SDP with a concrete connection address.");
        }
      }
      clean.push(line);
    }
    return clean.join("\r\n");
  }
  async function selectedRelayCandidatePairState() {
    if (!peerConnection || typeof peerConnection.getStats !== "function") return null;
    let stats;
    try { stats = await peerConnection.getStats(); }
    catch (_) { return null; }
    if (!stats || typeof stats.get !== "function" || typeof stats.forEach !== "function") return null;
    let pairId = null;
    stats.forEach(report => {
      if (report.type === "transport" && report.selectedCandidatePairId) pairId = report.selectedCandidatePairId;
    });
    let pair = pairId ? stats.get(pairId) : null;
    if (!pair) {
      // Do not treat a merely nominated or historical succeeded pair as the
      // current path. Only an explicitly selected pair can authorize billing.
      stats.forEach(report => {
        if (report.type === "candidate-pair" && report.state === "succeeded" && report.selected === true) pair = report;
      });
    }
    if (!pair || !pair.localCandidateId || !pair.remoteCandidateId) return null;
    const local = stats.get(pair.localCandidateId);
    const remote = stats.get(pair.remoteCandidateId);
    if (!local || !remote || !local.candidateType || !remote.candidateType) return null;
    if (String(local.candidateType).toLowerCase() !== "relay" ||
        String(remote.candidateType).toLowerCase() !== "relay") return false;
    const localIp = normalizeRelayIp(local.address || local.ip);
    const remoteIp = normalizeRelayIp(remote.address || remote.ip);
    if (!localIp || !remoteIp) return null;
    const expectedLocal = currentCall && currentCall.expectedLocalRelayIps;
    const expectedRemote = currentCall && currentCall.expectedRemoteRelayIps;
    if (!Array.isArray(expectedLocal) || !Array.isArray(expectedRemote)) return false;
    return expectedLocal.includes(localIp) && expectedRemote.includes(remoteIp);
  }
  function rtcConfig() {
    const ice = currentCall && currentCall.iceConfig;
    if (!ice) throw new Error("Call-scoped ICE credentials have not been loaded.");
    return { iceServers: ice.iceServers, iceTransportPolicy: ice.iceTransportPolicy, bundlePolicy: "max-bundle", rtcpMuxPolicy: "require" };
  }
  async function prepareMedia() {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) throw new Error("Microphone access requires HTTPS and a supported browser.");
    const callId = currentCall && String(currentCall.id || "");
    const platformBridge = window.NessPlatformBridge;
    let nativeLifecycle = false;
    let runtime = null;
    if (callId && platformBridge && typeof platformBridge.initialize === "function") {
      try {
        runtime = await platformBridge.initialize();
        nativeLifecycle = Boolean(runtime && runtime.capabilities && runtime.capabilities.nativeCallMediaLifecycle);
        if (nativeLifecycle) {
          const prepared = await platformBridge.prepareCallMediaSession({ callId });
          if (prepared && prepared.supported && prepared.success) nativeMediaSessionCallId = callId;
          else nativeLifecycle = false;
        }
      } catch (error) {
        console.warn("NESS native audio-session preparation:", error && error.message);
        nativeLifecycle = false;
      }
    }

    try {
      localStream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true }, video: false });
    } catch (error) {
      if (nativeMediaSessionCallId === callId && platformBridge) {
        platformBridge.stopCallMediaSession({ callId, reason: "media_setup_failed" }).catch(() => {});
        nativeMediaSessionCallId = null;
      }
      throw error;
    }

    if (nativeLifecycle && nativeMediaSessionCallId === callId) {
      try {
        const started = await platformBridge.startCallMediaSession({ callId });
        if (started && started.supported && started.success) {
          nativeMediaSessionActive = true;
          nativeMediaLastRenewalAt = Date.now();
          // The Android service starts asynchronously. Its diagnostics are the
          // source of truth; a request accepted by startForegroundService is not
          // itself proof that the foreground service reached ACTIVE.
          if (runtime.platform === "android") {
            // startForegroundService is asynchronous. Poll a bounded window; a
            // request acknowledgement is not proof the OS accepted the FGS.
            let confirmed = false;
            for (const delay of [150, 250, 400, 600]) {
              await new Promise(resolve => setTimeout(resolve, delay));
              const diagnostics = await platformBridge.getCallMediaDiagnostics();
              if (diagnostics && diagnostics.success && diagnostics.diagnostics &&
                  diagnostics.diagnostics.state === "active") {
                confirmed = true;
                break;
              }
            }
            if (!confirmed) nativeMediaSessionActive = false;
          } else if (runtime.platform === "ios") {
            const diagnostics = await platformBridge.getCallMediaDiagnostics();
            const state = diagnostics && diagnostics.success && diagnostics.diagnostics
              ? diagnostics.diagnostics.state : "unknown";
            // CallKit may legitimately activate its audio session just after
            // the WebRTC permission flow. Keep the lifecycle lease alive while
            // waiting, but fail closed for explicit activation/interruption errors.
            if (!diagnostics || !diagnostics.success || ["activation_failed", "interrupted"].includes(state)) {
              nativeMediaSessionActive = false;
            }
          }
        } else {
          nativeMediaSessionActive = false;
        }
      } catch (error) {
        nativeMediaSessionActive = false;
        console.warn("NESS native media lifecycle:", error && error.message);
      }
      if (!nativeMediaSessionActive && !nativeMediaContinuityNoticeShown) {
        nativeMediaContinuityNoticeShown = true;
        toast("Native background media continuity could not be activated. Keep NESS SUITE open during this call.", "notice");
      }
    }

    remoteStream = new MediaStream();
    $("remote-audio").srcObject = remoteStream;
  }
  function scheduleTurnCredentialRenewal(delayOverrideMs) {
    clearTimeout(turnCredentialRenewalTimer);
    turnCredentialRenewalTimer = null;
    if (!currentCall || !["caller", "callee"].includes(currentCall.role) || currentCall.privacyMode !== "relay" ||
        !peerConnection || !Number.isSafeInteger(Number(currentCall.turnCredentialExpiresAt)) ||
        !Number.isSafeInteger(Number(currentCall.turnCredentialRenewBeforeSec))) return;
    const nowMs = Date.now();
    const expiryMs = Number(currentCall.turnCredentialExpiresAt) * 1000;
    const renewBeforeMs = Number(currentCall.turnCredentialRenewBeforeSec) * 1000;
    const finalEntitlementLease = currentCall.turnCredentialRenewable === false;
    const delayMs = finalEntitlementLease
      ? Math.max(1000, expiryMs + 1000 - nowMs)
      : (Number.isFinite(delayOverrideMs)
        ? Math.max(3000, Number(delayOverrideMs))
        : Math.max(3000, expiryMs - renewBeforeMs + 5000 - nowMs));
    turnCredentialRenewalTimer = setTimeout(() => {
      turnCredentialRenewalTimer = null;
      if (!currentCall || currentCall.privacyMode !== "relay") return;
      if (currentCall.turnCredentialRenewable === false) {
        postSigned(`/api/voip/calls/${encodeURIComponent(currentCall.id)}/end`, {
          reason: "ip_privacy_subscription_expired"
        }).catch(() => {});
        finishCall("ip_privacy_subscription_expired", true);
        return;
      }
      const renewal = currentCall.role === "caller"
        ? renewTurnCredentialsAndRestart()
        : renewCalleeTurnCredentialsAndRequestRestart();
      renewal.catch(error => {
        console.error("NESS Voice TURN credential renewal failed:", error && error.message);
        if (currentCall && currentCall.privacyMode === "relay") {
          postSigned(`/api/voip/calls/${encodeURIComponent(currentCall.id)}/end`, {
            reason: "privacy_relay_renewal_failed"
          }).catch(() => {});
          finishCall("privacy_relay_renewal_failed", true);
        }
      });
    }, Math.min(delayMs, 2_147_000_000));
  }

  function waitForIceRestartConnection(pc, timeoutMs) {
    return new Promise(resolve => {
      let sawChecking = false;
      let settled = false;
      const finish = result => {
        if (settled) return;
        settled = true;
        clearTimeout(timeout);
        pc.removeEventListener("iceconnectionstatechange", inspect);
        resolve(Boolean(result));
      };
      const inspect = () => {
        const state = String(pc.iceConnectionState || "").toLowerCase();
        if (state === "checking" || state === "disconnected") sawChecking = true;
        if (sawChecking && (state === "connected" || state === "completed")) finish(true);
        else if (state === "failed" || state === "closed") finish(false);
      };
      const timeout = setTimeout(() => finish(false), timeoutMs);
      pc.addEventListener("iceconnectionstatechange", inspect);
      inspect();
    });
  }

  function localIceUfrag(sdp) {
    const match = String(sdp || "").match(/^a=ice-ufrag:([^\r\n]+)/m);
    return match ? match[1].trim() : "";
  }

  async function renewTurnCredentialsAndRestart(options) {
    const peerRequested = Boolean(options && options.peerRequested);
    if (!currentCall || currentCall.role !== "caller" || currentCall.privacyMode !== "relay" || !peerConnection) return;
    if (currentCall.turnCredentialRenewable === false) {
      scheduleTurnCredentialRenewal();
      return;
    }
    if (currentCall.turnCredentialRenewalInFlight || currentCall.iceRestartInFlight) {
      scheduleTurnCredentialRenewal(5000);
      return;
    }
    if (peerConnection.connectionState !== "connected" || peerConnection.signalingState !== "stable") {
      scheduleTurnCredentialRenewal(5000);
      return;
    }

    const callId = String(currentCall.id);
    const previousGeneration = Number(currentCall.turnCredentialGeneration || 0);
    const previousExpiry = Number(currentCall.turnCredentialExpiresAt || 0);
    const previousUfrag = localIceUfrag(peerConnection.localDescription && peerConnection.localDescription.sdp);
    currentCall.turnCredentialRenewalInFlight = true;
    currentCall.relayPathVerified = false;
    setCallPresentationPhase("reconnecting", "REFRESHING PRIVATE RELAY", "Renewing the protected media route.");

    try {
      await loadCallIceConfig(callId);
      if (!currentCall || String(currentCall.id) !== callId || !peerConnection) throw new Error("The protected call ended during credential renewal.");
      if (currentCall.turnCredentialRenewable === false) {
        currentCall.relayPathVerified = true;
        currentCall.turnCredentialRenewalInFlight = false;
        currentCall.iceRestartInFlight = false;
        scheduleTurnCredentialRenewal();
        return;
      }
      const ownLeaseRotated = Number(currentCall.turnCredentialGeneration || 0) > previousGeneration &&
        Number(currentCall.turnCredentialExpiresAt || 0) > previousExpiry;
      if (!ownLeaseRotated && !peerRequested) {
        throw new Error("The TURN credential lease did not rotate inside its renewal window.");
      }
      peerConnection.setConfiguration(rtcConfig());
      currentCall.iceRestartInFlight = true;
      pendingIce.length = 0;
      const restartObserved = waitForIceRestartConnection(peerConnection, 25000);
      const offer = await peerConnection.createOffer({ iceRestart: true });
      await peerConnection.setLocalDescription(offer);
      const nextUfrag = localIceUfrag(peerConnection.localDescription && peerConnection.localDescription.sdp);
      if (!nextUfrag || (previousUfrag && nextUfrag === previousUfrag)) {
        throw new Error("The browser did not create a fresh ICE generation for TURN credential renewal.");
      }
      currentCall.remoteDescriptionSet = false;
      await sendSignal("ice-restart", {
        sdp: peerConnection.localDescription.sdp,
        restart_no: Number(currentCall.turnCredentialGeneration || 0)
      });
      const reconnected = await restartObserved;
      if (!reconnected || !currentCall || String(currentCall.id) !== callId || !peerConnection) {
        throw new Error("The protected relay did not recover after TURN credential renewal.");
      }

      let relayVerified = false;
      for (let attempt = 0; attempt < 12; attempt += 1) {
        const selected = await selectedRelayCandidatePairState();
        if (selected === true) { relayVerified = true; break; }
        if (selected === false) throw new Error("The renewed ICE path is not relay-to-relay.");
        await new Promise(resolve => setTimeout(resolve, 500));
      }
      if (!relayVerified) throw new Error("The renewed relay candidate pair could not be verified.");
      currentCall.relayPathVerified = true;
      currentCall.iceRestartInFlight = false;
      currentCall.turnCredentialRenewalInFlight = false;
      presentCallMediaConnected();
    } catch (error) {
      if (currentCall && String(currentCall.id) === callId) {
        currentCall.iceRestartInFlight = false;
        currentCall.turnCredentialRenewalInFlight = false;
      }
      throw error;
    }
  }

  async function renewCalleeTurnCredentialsAndRequestRestart() {
    if (!currentCall || currentCall.role !== "callee" || currentCall.privacyMode !== "relay" || !peerConnection) return;
    if (currentCall.turnCredentialRenewalInFlight || currentCall.iceRestartInFlight) {
      scheduleTurnCredentialRenewal(5000);
      return;
    }
    if (peerConnection.connectionState !== "connected" || peerConnection.signalingState !== "stable") {
      scheduleTurnCredentialRenewal(5000);
      return;
    }
    const callId = String(currentCall.id);
    const previousGeneration = Number(currentCall.turnCredentialGeneration || 0);
    const previousExpiry = Number(currentCall.turnCredentialExpiresAt || 0);
    currentCall.turnCredentialRenewalInFlight = true;
    currentCall.relayPathVerified = false;
    setCallPresentationPhase("reconnecting", "REFRESHING PRIVATE RELAY", "Renewing the protected media route.");
    try {
      await loadCallIceConfig(callId);
      if (!currentCall || String(currentCall.id) !== callId || !peerConnection) {
        throw new Error("The protected call ended during recipient credential renewal.");
      }
      if (currentCall.turnCredentialRenewable === false) {
        currentCall.turnCredentialRenewalInFlight = false;
        currentCall.relayPathVerified = true;
        scheduleTurnCredentialRenewal();
        return;
      }
      const rotated = Number(currentCall.turnCredentialGeneration || 0) > previousGeneration &&
        Number(currentCall.turnCredentialExpiresAt || 0) > previousExpiry;
      if (!rotated) {
        currentCall.turnCredentialRenewalInFlight = false;
        scheduleTurnCredentialRenewal(10000);
        return;
      }
      peerConnection.setConfiguration(rtcConfig());
      const restartObserved = waitForIceRestartConnection(peerConnection, 25000);
      await sendSignal("relay-renewal-request", { generation: Number(currentCall.turnCredentialGeneration) });
      const reconnected = await restartObserved;
      if (!reconnected || !currentCall || String(currentCall.id) !== callId || !peerConnection) {
        throw new Error("The caller did not complete the ICE restart requested for recipient TURN renewal.");
      }
      let relayVerified = false;
      for (let attempt = 0; attempt < 12; attempt += 1) {
        const selected = await selectedRelayCandidatePairState();
        if (selected === true) { relayVerified = true; break; }
        if (selected === false) throw new Error("The renewed ICE path is not relay-to-relay.");
        await new Promise(resolve => setTimeout(resolve, 500));
      }
      if (!relayVerified) throw new Error("The renewed relay candidate pair could not be verified.");
      currentCall.relayPathVerified = true;
      currentCall.iceRestartInFlight = false;
      currentCall.turnCredentialRenewalInFlight = false;
      presentCallMediaConnected();
    } catch (error) {
      if (currentCall && String(currentCall.id) === callId) {
        currentCall.iceRestartInFlight = false;
        currentCall.turnCredentialRenewalInFlight = false;
      }
      throw error;
    }
  }

  async function handleRelayRenewalRequest(data) {
    if (!currentCall || currentCall.role !== "caller" || currentCall.privacyMode !== "relay" || !peerConnection) return;
    const generation = Number(data && data.generation);
    if (!Number.isSafeInteger(generation) || generation < 1) throw new Error("Malformed recipient relay renewal request.");
    if (generation <= Number(currentCall.lastPeerRenewalGeneration || 0)) return;
    currentCall.lastPeerRenewalGeneration = generation;
    // A caller-side renewal or network ICE restart already in progress also
    // services the callee's request; do not create colliding offers.
    if (currentCall.turnCredentialRenewalInFlight || currentCall.iceRestartInFlight) return;
    if (peerConnection.connectionState !== "connected" || peerConnection.signalingState !== "stable") {
      scheduleTurnCredentialRenewal(5000);
      return;
    }
    await renewTurnCredentialsAndRestart({ peerRequested: true });
  }

  function scheduleIceRestart() {
    if (!currentCall || currentCall.role !== "caller" || !peerConnection) return;
    if (currentCall.iceRestartInFlight || iceRestartTimer) return;
    const attempts = Number(currentCall.iceRestartAttempts || 0);
    const delays = [800, 1800, 3200];
    if (!currentCall.iceRestartStartedAt) currentCall.iceRestartStartedAt = Date.now();
    if (attempts >= delays.length || Date.now() - currentCall.iceRestartStartedAt >= 20000) {
      postSigned(`/api/voip/calls/${encodeURIComponent(currentCall.id)}/end`, { reason: "media_recovery_exhausted" }).catch(() => {});
      finishCall("media_recovery_exhausted", true);
      return;
    }
    iceRestartTimer = setTimeout(async () => {
      iceRestartTimer = null;
      if (!currentCall || currentCall.role !== "caller" || !peerConnection || peerConnection.connectionState === "connected") return;
      if (peerConnection.signalingState !== "stable") { scheduleIceRestart(); return; }
      currentCall.iceRestartInFlight = true;
      currentCall.iceRestartAttempts = attempts + 1;
      try {
        if (String(currentCall.privacyMode || "direct") === "relay") {
          await loadCallIceConfig(currentCall.id);
          if (!currentCall || !peerConnection) throw new Error("Call ended while refreshing TURN credentials.");
          peerConnection.setConfiguration(rtcConfig());
          currentCall.relayPathVerified = false;
        }
        pendingIce.length = 0;
        const offer = await peerConnection.createOffer({ iceRestart: true });
        await peerConnection.setLocalDescription(offer);
        currentCall.remoteDescriptionSet = false;
        await sendSignal("ice-restart", { sdp: peerConnection.localDescription.sdp, restart_no: currentCall.iceRestartAttempts });
        // A successful signaling POST is not proof that ICE recovered. Keep a
        // bounded response window, then schedule the next backoff attempt if the
        // peer connection still has not returned to connected.
        if (currentCall) {
          currentCall.iceRestartWaitTimer = setTimeout(() => {
            if (!currentCall || !peerConnection || peerConnection.connectionState === "connected") return;
            currentCall.iceRestartInFlight = false;
            scheduleIceRestart();
          }, 4000);
        }
      } catch (err) {
        console.warn("NESS Voice ICE restart:", err);
        if (currentCall) currentCall.iceRestartInFlight = false;
        scheduleIceRestart();
      }
    }, delays[attempts]);
  }

  async function claimWebMediaEngine(callId) {
    const authority = window.NessMediaEngineAuthority;
    if (!authority || typeof authority.acquire !== "function") {
      throw new Error("NESS Voice media-engine authority is unavailable. Reload before starting the call.");
    }
    return authority.acquire(callId, "web", () => postSigned(
      `/api/voip/calls/${encodeURIComponent(callId)}/media-engine/claim`,
      { engine: "web", protocol_version: 1 }
    ));
  }

  function presentCallMediaConnected() {
    if (!currentCall) return;
    if (activeOutgoingRingback) stopOutgoingRingback();
    if (currentCall.role === "caller") currentCall.ringbackPhase = null;
    clearTimeout(iceRestartTimer); iceRestartTimer = null;
    clearTimeout(currentCall.iceRestartWaitTimer);
    currentCall.iceRestartWaitTimer = null;
    currentCall.iceRestartInFlight = false;
    currentCall.iceRestartAttempts = 0;
    currentCall.iceRestartStartedAt = 0;
    setCallPresentationPhase("connected", "CONNECTED", currentCall.privacyMode === "relay"
      ? "Encrypted audio established through the verified TURN relay path."
      : "Encrypted audio connection established.");
    if ($("active-call-title")) $("active-call-title").textContent = "On call";
    $("call-timer").hidden = false;
    if (currentCall.privacyMode === "relay") {
      scheduleTurnCredentialRenewal();
    }
    if (!callStartedAt) {
      callStartedAt = Date.now();
      clearInterval(callDisplayTimer);
      callDisplayTimer = setInterval(() => {
        if (!currentCall || !callStartedAt) return;
        const elapsed = Math.floor((Date.now() - callStartedAt) / 1000);
        $("call-timer").textContent = fmt(elapsed);
        if (config && config.prepaid_required === false) $("charged-time").textContent = fmt(elapsed);
      }, 1000);
    }
    applyAudioProfile().catch(() => {});
  }

  async function ensureRelayPathVerified(callId) {
    if (!currentCall || String(currentCall.id) !== String(callId)) return false;
    if (String(currentCall.privacyMode || "direct") !== "relay") return true;
    if (currentCall.relayPathVerified === true) return true;
    if (currentCall.relayPathCheckInFlight) return null;
    currentCall.relayPathCheckInFlight = true;
    try {
      const result = await selectedRelayCandidatePairState();
      if (!currentCall || String(currentCall.id) !== String(callId)) return false;
      if (result === true) {
        currentCall.relayPathVerified = true;
        presentCallMediaConnected();
      } else if (result === false) {
        toast("Paid IP masking could not verify a relay-to-relay media path. The call will be closed without billing direct media.", "error");
        postSigned(`/api/voip/calls/${encodeURIComponent(callId)}/end`, { reason: "media_recovery_exhausted" }).catch(() => {});
        finishCall("media_recovery_exhausted", true);
      }
      return result;
    } finally {
      if (currentCall && String(currentCall.id) === String(callId)) currentCall.relayPathCheckInFlight = false;
    }
  }

  async function preparePeerConnection() {
    if (peerConnection) return;
    if (peerConnectionPreparationPromise) return peerConnectionPreparationPromise;
    const callId = currentCall && String(currentCall.id || "");
    if (!callId) throw new Error("There is no active call to prepare.");

    const preparation = (async () => {
      let claimed = false;
      try {
        // Bootstrap never receives TURN credentials. Each accepted call now
        // receives its own credentials only after signed membership/device checks.
        await loadCallIceConfig(callId);
        if (!currentCall || currentCall.id !== callId) throw new Error("Call ended before ICE authorization completed.");
        // The server locks one media implementation per participant before the
        // microphone is opened or any PeerConnection can be constructed.
        await claimWebMediaEngine(callId);
        claimed = true;
        if (!currentCall || currentCall.id !== callId) throw new Error("Call ended before media ownership was established.");

        await prepareMedia();
        if (!currentCall || currentCall.id !== callId) {
          if (localStream) localStream.getTracks().forEach(track => track.stop());
          localStream = null;
          if (remoteStream) remoteStream.getTracks().forEach(track => track.stop());
          remoteStream = null;
          throw new Error("Call ended while microphone access was pending.");
        }

        peerConnection = new RTCPeerConnection(rtcConfig());
      } catch (error) {
        if (peerConnection) {
          try { peerConnection.close(); } catch (_) {}
          peerConnection = null;
        }
        if (localStream) localStream.getTracks().forEach(track => track.stop());
        if (remoteStream) remoteStream.getTracks().forEach(track => track.stop());
        localStream = remoteStream = null;
        if (claimed && window.NessMediaEngineAuthority) {
          window.NessMediaEngineAuthority.release(callId, "web");
        }
        throw error;
      }
    })();
    peerConnectionPreparationPromise = preparation;
    try {
      await preparation;
    } finally {
      if (peerConnectionPreparationPromise === preparation) peerConnectionPreparationPromise = null;
    }

    $("call-pending-actions").hidden = true;
    $("call-live-controls").hidden = false;
    localStream.getTracks().forEach(track => peerConnection.addTrack(track, localStream));
    // Prefer Opus when the browser exposes codec preference controls.
    try {
      const capabilities = RTCRtpSender.getCapabilities && RTCRtpSender.getCapabilities("audio");
      const codecs = capabilities && capabilities.codecs;
      if (codecs && codecs.length) {
        const opus = codecs.filter(codec => String(codec.mimeType).toLowerCase() === "audio/opus");
        const remainder = codecs.filter(codec => String(codec.mimeType).toLowerCase() !== "audio/opus");
        if (opus.length) peerConnection.getTransceivers().forEach(transceiver => {
          if (transceiver.sender.track && transceiver.sender.track.kind === "audio" && transceiver.setCodecPreferences) {
            transceiver.setCodecPreferences(opus.concat(remainder));
          }
        });
      }
    } catch (_) {}
    peerConnection.ontrack = (event) => {
      if (event.streams && event.streams[0]) {
        $("remote-audio").srcObject = event.streams[0];
      } else {
        remoteStream.addTrack(event.track);
        $("remote-audio").srcObject = remoteStream;
      }
      $("remote-audio").play().catch(() => toast("Tap the audio control to enable playback."));
    };
    peerConnection.onicecandidate = (event) => {
      if (event.candidate && currentCall) sendSignal("ice", event.candidate.toJSON()).catch(err => console.warn(err));
    };
    peerConnection.onconnectionstatechange = () => {
      const state = peerConnection ? peerConnection.connectionState : "closed";
      if (state === "connected") {
        if (currentCall && currentCall.privacyMode === "relay") {
          setCallPresentationPhase("connecting", "VERIFYING TURN RELAY", "Checking that both selected ICE candidates use the relay before billing starts.");
          ensureRelayPathVerified(currentCall.id).catch(err => console.warn("TURN relay path verification:", err && err.message));
        } else {
          presentCallMediaConnected();
        }
      } else if (state === "disconnected" || state === "failed") {
        if (currentCall && currentCall.privacyMode === "relay") currentCall.relayPathVerified = false;
        setCallPresentationPhase("reconnecting", "RECONNECTING", config && config.prepaid_required === false
          ? "Network interrupted · reconnecting securely."
          : "Network interrupted · billing paused · attempting secure recovery.");
        scheduleIceRestart();
      }
    };
    startHeartbeat();
    startSignalPolling();
    startStatsMonitor();
  }
  function setAudioProfileStatus(message, state) {
    const status = $("audio-profile-status");
    if (!status) return;
    status.textContent = message;
    if (state) status.dataset.state = state;
    else delete status.dataset.state;
  }

  async function applyAudioProfile() {
    const mode = $("audio-profile").value;
    const labels = { economy: "Economy", balanced: "Balanced", quality: "Quality" };
    const caps = { economy: 16000, balanced: 32000, quality: 64000 };
    const max = caps[mode] || caps.balanced;
    if (!peerConnection) {
      setAudioProfileStatus(`${labels[mode] || "Balanced"} profile selected · applied when a call connects.`, "pending");
      return;
    }
    let audioSenders = 0;
    let applied = 0;
    for (const sender of peerConnection.getSenders()) {
      if (!sender.track || sender.track.kind !== "audio") continue;
      audioSenders += 1;
      try {
        const params = sender.getParameters();
        if (!params.encodings || !params.encodings.length) {
          setAudioProfileStatus("This browser does not expose a configurable audio sender. Native WebRTC congestion control remains active.", "limited");
          continue;
        }
        params.encodings[0].maxBitrate = max;
        await sender.setParameters(params);
        applied += 1;
      } catch (_) {
        // An unsupported sender parameter must not stop the call. Keep the
        // browser's native congestion control and disclose the fallback.
      }
    }
    if (applied > 0) {
      lastBitrate = max;
      setAudioProfileStatus(`${labels[mode] || "Balanced"} profile active · ${Math.round(max / 1000)} kbit/s sender cap. Network feedback may reduce it automatically.`, "active");
    } else if (!audioSenders) {
      setAudioProfileStatus("Waiting for the microphone sender. The selected profile will apply when media is ready.", "pending");
    } else {
      setAudioProfileStatus("The browser declined the sender bitrate cap. Native WebRTC congestion control remains active.", "limited");
    }
  }
  function startStatsMonitor() {
    clearInterval(statsTimer);
    statsTimer = setInterval(async () => {
      if (!peerConnection || peerConnection.connectionState !== "connected") return;
      try {
        const stats = await peerConnection.getStats();
        let inbound = null;
        stats.forEach(report => { if (report.type === "remote-inbound-rtp" && report.kind === "audio") inbound = report; });
        if (!inbound || typeof inbound.packetsLost !== "number" || typeof inbound.packetsReceived !== "number") return;
        if (lastStats) {
          const lost = Math.max(0, inbound.packetsLost - lastStats.lost);
          const received = Math.max(0, inbound.packetsReceived - lastStats.received);
          const total = lost + received;
          const loss = total ? lost / total : 0;
          const profile = $("audio-profile").value;
          let target = profile === "economy" ? 16000 : profile === "quality" ? 64000 : 32000;
          if (loss > 0.08) target = Math.min(target, 16000);
          else if (loss > 0.03) target = Math.min(target, 24000);
          if (target !== lastBitrate) {
            let applied = 0;
            for (const sender of peerConnection.getSenders()) {
              if (!sender.track || sender.track.kind !== "audio") continue;
              try {
                const params = sender.getParameters();
                if (!params.encodings || !params.encodings.length) continue;
                params.encodings[0].maxBitrate = target;
                await sender.setParameters(params);
                applied += 1;
              } catch (_) { /* keep the previous cap and native congestion control */ }
            }
            if (applied > 0) {
              lastBitrate = target;
              setAudioProfileStatus(`Adaptive network control · ${Math.round(target / 1000)} kbit/s sender cap.`, "adaptive");
            }
          }
        }
        lastStats = { lost: inbound.packetsLost, received: inbound.packetsReceived };
      } catch (_) {}
    }, 6000);
  }
  async function handleOffer(data, isRestart) {
    if (!currentCall || currentCall.role !== "callee" || !peerConnection || (currentCall.remoteDescriptionSet && !isRestart)) return;
    if (!data || typeof data.sdp !== "string") throw new Error("Malformed SDP offer");
    if (isRestart && String(currentCall.privacyMode || "direct") === "relay") {
      await loadCallIceConfig(currentCall.id);
      peerConnection.setConfiguration(rtcConfig());
      currentCall.relayPathVerified = false;
    }
    await peerConnection.setRemoteDescription({ type: "offer", sdp: data.sdp });
    currentCall.remoteDescriptionSet = true;
    const answer = await peerConnection.createAnswer();
    await peerConnection.setLocalDescription(answer);
    await sendSignal("answer", { sdp: peerConnection.localDescription.sdp });
    await flushIceQueue();
  }
  async function handleAnswer(data) {
    if (!currentCall || currentCall.role !== "caller" || !peerConnection || currentCall.remoteDescriptionSet) return;
    if (!data || typeof data.sdp !== "string") throw new Error("Malformed SDP answer");
    await peerConnection.setRemoteDescription({ type: "answer", sdp: data.sdp });
    currentCall.remoteDescriptionSet = true;
    if (currentCall.iceRestartInFlight) {
      currentCall.iceRestartInFlight = false;
      clearTimeout(currentCall.iceRestartWaitTimer);
      currentCall.iceRestartWaitTimer = null;
    }
    await flushIceQueue();
  }
  const pendingIce = [];
  async function handleIce(data) {
    if (!data || typeof data !== "object") return;
    if (!peerConnection || !peerConnection.remoteDescription) { pendingIce.push(data); return; }
    try { await peerConnection.addIceCandidate(data); } catch (err) { console.warn("ICE candidate rejected", err); }
  }
  async function flushIceQueue() {
    while (pendingIce.length && peerConnection && peerConnection.remoteDescription) {
      const candidate = pendingIce.shift();
      try { await peerConnection.addIceCandidate(candidate); } catch (_) {}
    }
  }
  async function sendOffer() {
    await preparePeerConnection();
    const offer = await peerConnection.createOffer({ offerToReceiveAudio: true });
    await peerConnection.setLocalDescription(offer);
    await sendSignal("offer", { sdp: peerConnection.localDescription.sdp });
  }
  async function startOutgoingCall() {
    if (currentCall || tabActiveCall) { toast("A voice call is already active in this browser profile. End it before starting another call.", "error"); return; }
    const peerId = $("call-contact").value;
    if (!peerId || !contacts[peerId] || blockedIds.has(peerId)) { toast("Choose a saved, unblocked contact first.", "error"); return; }
    if (!(Number(contacts[peerId].fingerprintConfirmedAt) > 0)) { toast("Compare and confirm this contact's full fingerprint before calling.", "error"); openContactDetails(peerId); return; }
    const privacyMode = ipMaskingSelected() ? "relay" : "direct";
    const btn = $("start-call"); btn.disabled = true;
    // Capture the user activation before wallet/network awaits so browsers can
    // unlock Web Audio for caller-side ringback without a second tap.
    const outgoingAudioUnlock = resumeCallRingtoneContext().catch(() => null);
    try {
      if (!config || config.prepaid_required !== false || privacyMode === "relay") await refreshWallet();
      const requestKey = pendingCallRequestKey(peerId, privacyMode);
      const result = await postSigned("/api/voip/calls", { callee_id: peerId, request_key: requestKey, privacy_mode: privacyMode });
      if (result.state !== "ringing") {
        clearPendingCallRequestKey();
        if (["accepted", "connected"].includes(result.state)) {
          tabActiveCall = { callId: String(result.call_id), peerId, owner: "remote" };
          publishCrossTabEvent("call_active", { callId: result.call_id, peerId });
          setIncomingAvailability("busy", "This call request is already active on another session.");
          watchForeignCall();
          renderContacts();
          toast("This call is already active on another NESS Voice session.", "notice");
          return;
        }
        throw new Error("The previous call request is already closed. Start a new call attempt.");
      }
      clearPendingCallRequestKey();
      currentCall = { id: result.call_id, role: "caller", peerId, privacyMode: result.privacy_mode || privacyMode,
        billingCreditSecondsPerMinute: Number(result.billing_credit_seconds_per_minute || 0),
        remoteDescriptionSet: false, startRequested: false, remotePresented: false, remoteAudioRinging: false,
        ringbackPhase: "calling", iceRestartAttempts: 0, iceRestartInFlight: false };
      persistActiveCallMarker(result.call_id);
      publishCrossTabEvent("call_active", { callId: result.call_id, peerId });
      renderContacts();
      if (activeContactId) updateContactDetailActions();
      openCallUI(peerId, "Calling…", "Calling the contact. A distinct ringback will indicate when their device is actively ringing.");
      outgoingAudioUnlock.then(context => {
        if (context && currentCall && currentCall.id === String(result.call_id) && currentCall.role === "caller") {
          setOutgoingRingback("calling", context).catch(() => {});
        }
      }).catch(() => {});
      statusTimer = setInterval(pollCallStatus, 900);
      signalCursor = 0; startSignalPolling();
    } catch (err) {
      if (err.status) clearPendingCallRequestKey();
      if (err.status === 409 && /already have an active call|already has an active call|already has another active call/i.test(err.message)) {
        await reconcileAfterRestore().catch(() => {});
      }
      toast(err.message, "error"); btn.disabled = false;
    }
  }
  async function pollCallStatus() {
    if (!currentCall || currentCall.role !== "caller") return;
    const callId = String(currentCall.id);
    if (statusPollInFlightCallId === callId) return;
    statusPollInFlightCallId = callId;
    try {
      const result = await postSigned(`/api/voip/calls/${encodeURIComponent(callId)}/status`, {}, { timeoutMs: 4500 });
      // A late response for a previous call must never mutate the UI/media state
      // of a newer call that has already replaced it.
      if (!currentCall || String(currentCall.id) !== callId || currentCall.role !== "caller") return;
      const call = result.call;
      if (call.state === "ringing") {
        if (call.recipient_ring_audio_active) {
          currentCall.remoteAudioRinging = true;
          currentCall.remotePresented = true;
          currentCall.remoteAlertState = "foreground_audio";
          setCallPresentationPhase("ringing", "RINGING · NESS VOICE", "The recipient's NESS Voice page has confirmed that its in-app ringtone is running.");
          setOutgoingRingback("ringing").catch(() => {});
        } else if (call.recipient_foreground_active) {
          currentCall.remoteAudioRinging = false;
          currentCall.remotePresented = true;
          currentCall.remoteAlertState = "foreground_active";
          setCallPresentationPhase("alert-presented", "RECIPIENT IN NESS VOICE", "The recipient's NESS Voice screen is active for this call. Audio output has not been confirmed.");
          setOutgoingRingback("alerted").catch(() => {});
        } else if (call.recipient_push_alerted) {
          currentCall.remoteAudioRinging = false;
          currentCall.remotePresented = true;
          currentCall.remoteAlertState = "background_push_accepted";
          setCallPresentationPhase("alert-presented", "DEVICE ALERTED", "The recipient's device notification service accepted the background call alert. This does not confirm that it was heard.");
          setOutgoingRingback("alerted").catch(() => {});
        } else if (call.recipient_alerted) {
          currentCall.remoteAudioRinging = false;
          currentCall.remotePresented = true;
          currentCall.remoteAlertState = "foreground_presented";
          setCallPresentationPhase("alert-presented", "CALL PRESENTED", "The recipient's NESS Voice interface acknowledged the incoming call. Audio output has not been confirmed.");
          setOutgoingRingback("alerted").catch(() => {});
        } else {
          currentCall.remoteAudioRinging = false;
          currentCall.remotePresented = false;
          currentCall.remoteAlertState = "pending";
          setCallPresentationPhase("calling", "CALLING", "Calling the recipient's NESS Voice identity.");
          setOutgoingRingback("calling").catch(() => {});
        }
      }
      if (["accepted", "connected"].includes(call.state) && !currentCall.startRequested) {
        stopOutgoingRingback();
        currentCall.ringbackPhase = null;
        currentCall.startRequested = true;
        clearInterval(statusTimer); statusTimer = null;
        setCallPresentationPhase("connecting", "CONNECTING", "Contact answered · establishing encrypted media.");
        $("call-pending-actions").hidden = true;
        try { await sendOffer(); }
        catch (err) {
          toast(err.message || "Could not establish secure media", "error");
          postSigned(`/api/voip/calls/${encodeURIComponent(currentCall.id)}/end`, {}).catch(() => {});
          finishCall("media_connection_failed", false);
        }
      } else if (["rejected", "missed", "cancelled", "failed", "ended"].includes(call.state)) {
        finishCall(call.end_reason || call.state, false);
      }
    } catch (err) { console.warn("Call status:", err.message); }
    finally {
      if (statusPollInFlightCallId === callId) statusPollInFlightCallId = null;
    }
  }
  async function acceptIncoming(callId, callerId) {
    const contact = contacts[callerId];
    if (callAcceptanceInFlight) return;
    if (currentCall || tabActiveCall) { toast("Another voice call is already active for this identity.", "error"); return; }
    if (!contact || blockedIds.has(callerId) || !(Number(contact.fingerprintConfirmedAt) > 0)) { toast("This caller is not a saved contact with a confirmed fingerprint. Verify the identity before accepting.", "error"); if (contact) openContactDetails(callerId); return; }
    callAcceptanceInFlight = true;
    try {
      await stopIncomingForegroundPresence(callId);
      await stopIncomingRingtone(callId, { notifyServer: true, reason: "accepted" });
      let acceptedCall = null;
      try {
        acceptedCall = await postSigned(`/api/voip/calls/${encodeURIComponent(callId)}/accept`, {});
      } catch (firstError) {
        // If the response was lost after the server committed acceptance, query
        // authoritative state and repeat the same idempotent accept from this tab.
        // Never infer success from a Push notification or local UI state.
        try {
          const status = await postSigned(`/api/voip/calls/${encodeURIComponent(callId)}/status`, {});
          if (!["ringing", "accepted", "connected"].includes(status.call && status.call.state)) throw firstError;
          acceptedCall = await postSigned(`/api/voip/calls/${encodeURIComponent(callId)}/accept`, {});
        } catch (reconcileError) {
          if (reconcileError === firstError) throw firstError;
          throw reconcileError;
        }
      }
      await completeNativeCallKitAction(callId, "answer", true);
      if (pendingNativeCallAction && pendingNativeCallAction.callId === callId && pendingNativeCallAction.action === "answer") pendingNativeCallAction = null;
      const invitePrivacy = pendingIncomingCall && pendingIncomingCall.callId === String(callId) ? pendingIncomingCall.privacyMode : "direct";
      pendingIncomingCall = null;
      currentCall = { id: callId, role: "callee", peerId: callerId,
        privacyMode: acceptedCall && acceptedCall.privacy_mode || invitePrivacy || "direct",
        billingCreditSecondsPerMinute: Number(acceptedCall && acceptedCall.billing_credit_seconds_per_minute || 0),
        remoteDescriptionSet: false, iceRestartAttempts: 0, iceRestartInFlight: false };
      persistActiveCallMarker(callId);
      publishCrossTabEvent("call_active", { callId, peerId: callerId });
      renderContacts();
      if (activeContactId) updateContactDetailActions();
      openCallUI(callerId, "Incoming call", "Accepted · establishing encrypted media");
      await preparePeerConnection();
    } catch (err) {
      await completeNativeCallKitAction(callId, "answer", false);
      if (pendingNativeCallAction && pendingNativeCallAction.callId === callId && pendingNativeCallAction.action === "answer") pendingNativeCallAction = null;
      if (err.status === 409) {
        tabActiveCall = { callId: String(callId), peerId: String(callerId), owner: "remote" };
        publishCrossTabEvent("call_active", { callId, peerId: callerId });
        setIncomingAvailability("busy", "This invitation was accepted or reserved on another device.");
        watchForeignCall();
        renderContacts();
      }
      toast(err.message, "error");
      if (currentCall) postSigned(`/api/voip/calls/${encodeURIComponent(currentCall.id)}/end`, {}).catch(() => {});
      finishCall("Could not accept", false);
    } finally {
      callAcceptanceInFlight = false;
    }
  }
  async function rejectIncoming(callId) {
    if (pendingIncomingCall && String(pendingIncomingCall.callId) === String(callId)) closePendingIncomingUI(true);
    try {
      await postSigned(`/api/voip/calls/${encodeURIComponent(callId)}/reject`, {});
      await completeNativeCallKitAction(callId, "decline", true);
      if (pendingNativeCallAction && pendingNativeCallAction.callId === callId) pendingNativeCallAction = null;
      toast("Call declined.");
    } catch (err) {
      await completeNativeCallKitAction(callId, "decline", false);
      toast(err.message, "error");
    }
    await pollIncoming();
  }
  async function publishPresence(state) {
    if (!identity || !deviceId || !tabIsLeader || presenceInFlight) return;
    presenceInFlight = true;
    try { await postSigned("/api/voip/presence", { state }); }
    catch (err) { console.warn("Presence update:", err.message); }
    finally { presenceInFlight = false; }
  }
  async function refreshContactPresence() {
    if (!identity) return;
    const ids = Object.keys(contacts).filter(id => !blockedIds.has(id)).slice(0, 100);
    if (!ids.length) { contactPresence = Object.create(null); return; }
    try {
      const result = await postSigned("/api/voip/presence/lookup", { wallet_ids: ids });
      contactPresence = Object.assign(Object.create(null), result.presence || {});
      document.querySelectorAll("[data-presence-id]").forEach(node => {
        const state = contactPresence[node.dataset.presenceId] || "unknown";
        node.dataset.state = state;
        node.textContent = state === "online" ? "Online" : state === "busy" ? "Busy" : state === "away" ? "Away" : state === "offline" ? "Offline" : "Presence unavailable";
      });
    } catch (err) {
      contactPresence = Object.create(null);
      document.querySelectorAll("[data-presence-id]").forEach(node => { node.dataset.state = "unknown"; node.textContent = "Presence unavailable"; });
      console.warn("Presence lookup:", err.message);
    }
  }
  function startPresenceService() {
    clearInterval(presenceTimer); clearInterval(presenceLookupTimer);
    if (!identity || !tabIsLeader) return;
    const desired = () => document.hidden ? "away" : (currentCall || tabActiveCall) ? "busy" : "online";
    publishPresence(desired());
    presenceTimer = setInterval(() => publishPresence(desired()), PRESENCE_HEARTBEAT_MS);
    presenceLookupTimer = setInterval(refreshContactPresence, PRESENCE_LOOKUP_MS);
    refreshContactPresence();
  }
  function callHistoryOutcome(call) {
    const state = String(call && call.state || "").toLowerCase();
    const reason = String(call && call.end_reason || "").toLowerCase();
    if (state === "missed" || reason === "no_answer") return "Missed";
    if (state === "rejected" || reason === "recipient_rejected" || reason === "recipient_blocked") return "Declined";
    if (state === "cancelled" || ["caller_cancelled", "caller_blocked"].includes(reason)) return "Cancelled";
    if (state === "failed" || ["media_connection_failed", "connection_timeout", "media_recovery_exhausted"].includes(reason)) return "Connection failed";
    if (state === "ended") {
      if (reason === "client_context_restarted") return "Interrupted";
      if (["media_connection_failed", "connection_timeout", "media_recovery_exhausted"].includes(reason)) return "Connection failed";
      if (call.connected_at) return reason === "user_cancelled" ? "Ended" : "Completed";
      return reason === "user_cancelled" ? "Cancelled" : "Ended before connection";
    }
    return state === "completed" ? "Completed" : "Ended";
  }

  let historyDeleteTarget = null;
  let historyDeleteReturnFocus = null;
  let historyDeleteInFlight = false;

  function openHistoryDeleteDialog(callId, trigger) {
    const dialog = $("call-history-delete-dialog");
    if (!dialog || !callId) return;
    historyDeleteTarget = String(callId);
    historyDeleteReturnFocus = trigger || null;
    if (typeof dialog.showModal === "function") {
      dialog.showModal();
      $("confirm-history-delete").focus();
      return;
    }
    if (window.confirm("Remove this call from your history on this identity? The other participant's history will not be affected.")) {
      deleteCallHistoryItem().catch(err => toast(err.message, "error"));
    } else {
      historyDeleteTarget = null;
      historyDeleteReturnFocus = null;
    }
  }

  function closeHistoryDeleteDialog() {
    const dialog = $("call-history-delete-dialog");
    if (dialog && dialog.open) dialog.close();
    historyDeleteTarget = null;
    const target = historyDeleteReturnFocus;
    historyDeleteReturnFocus = null;
    if (target && target.isConnected && !target.disabled) {
      try { target.focus({ preventScroll: true }); } catch (_) { target.focus(); }
    }
  }

  async function deleteCallHistoryItem() {
    if (!historyDeleteTarget || historyDeleteInFlight) return;
    const callId = historyDeleteTarget;
    const button = $("confirm-history-delete");
    historyDeleteInFlight = true;
    if (button) { button.disabled = true; button.setAttribute("aria-busy", "true"); }
    try {
      await postSigned(`/api/voip/history/${encodeURIComponent(callId)}/delete`, {});
      closeHistoryDeleteDialog();
      toast("Call removed from this identity's history.", "success");
      await refreshCallHistory();
    } catch (err) {
      toast(err.message || "Could not remove this call from history.", "error");
    } finally {
      historyDeleteInFlight = false;
      if (button) { button.disabled = false; button.removeAttribute("aria-busy"); }
    }
  }

  async function refreshCallHistory(options) {
    if (!identity) return;
    const root = $("call-history-list");
    if (!root) return;
    const opts = options || {};
    if (opts.reset !== false && typeof opts.beforeId === "undefined") {
      historyBeforeStack = [0];
      historyPageIndex = 0;
    }
    const beforeId = Number.isSafeInteger(opts.beforeId) && opts.beforeId >= 0
      ? opts.beforeId : Number(historyBeforeStack[historyPageIndex] || 0);
    const requestSequence = ++historyRequestSequence;
    historyLoading = true;
    const olderButton = $("history-page-older");
    const newerButton = $("history-page-newer");
    if (olderButton) olderButton.disabled = true;
    if (newerButton) newerButton.disabled = true;
    root.setAttribute("aria-busy", "true");
    try {
      const result = await postSigned("/api/voip/history", { limit: HISTORY_PAGE_SIZE + 1, before_id: beforeId });
      if (requestSequence !== historyRequestSequence) return;
      const fetched = Array.isArray(result.calls) ? result.calls : [];
      historyHasOlder = fetched.length > HISTORY_PAGE_SIZE;
      const calls = fetched.slice(0, HISTORY_PAGE_SIZE);
      root.replaceChildren();
      $("history-summary").textContent = calls.length
        ? `${calls.length} calls on this page · Private to this identity`
        : historyPageIndex > 0 ? "No older calls on this page" : "No call history yet · Private to this identity";
      if (!calls.length) {
        const empty = document.createElement("div");
        empty.className = "empty-state";
        empty.textContent = historyPageIndex > 0
          ? "There are no more calls in this direction. Return to newer calls."
          : "No call history yet. Incoming and outgoing calls will appear here.";
        root.appendChild(empty);
      }
      calls.forEach(call => {
        const row = document.createElement("article");
        row.className = "call-history-row";
        row.dataset.callId = String(call.call_id || "");
        const icon = makeVoiceIcon(call.direction === "incoming" ? "call-incoming" : "call-outgoing");
        const main = document.createElement("div");
        main.className = "call-history-main";
        const title = document.createElement("strong");
        title.textContent = `${call.direction === "incoming" ? "Incoming" : "Outgoing"} · ${contactLabel(call.peer_id, contacts[call.peer_id])}`;
        const meta = document.createElement("small");
        const when = call.created_at ? new Date(call.created_at).toLocaleString() : "Time unavailable";
        meta.textContent = `${when} · ${callHistoryOutcome(call)}`;
        main.append(title, meta);
        const side = document.createElement("div");
        side.className = "call-history-side";
        const duration = document.createElement("b");
        duration.className = "call-history-duration";
        duration.textContent = call.connected_at && call.billed_seconds ? fmt(call.billed_seconds) : "No charge";
        const remove = document.createElement("button");
        remove.type = "button";
        remove.className = "call-history-delete";
        remove.dataset.deleteCallId = String(call.call_id || "");
        remove.setAttribute("aria-label", "Remove call from your history");
        remove.setAttribute("title", "Remove from this history");
        remove.appendChild(makeVoiceIcon("trash"));
        side.append(duration, remove);
        row.append(icon, main, side);
        root.appendChild(row);
      });
      historyCursor = calls.length ? Number(calls[calls.length - 1].cursor || 0) : null;
      const pager = $("history-pagination");
      if (pager) {
        pager.hidden = !(calls.length && (historyPageIndex > 0 || historyHasOlder));
        $("history-page-newer").disabled = historyPageIndex <= 0;
        $("history-page-older").disabled = !historyHasOlder;
        $("history-page-status").textContent = `Page ${historyPageIndex + 1}`;
      }
    } catch (err) {
      if (requestSequence !== historyRequestSequence) return;
      root.replaceChildren();
      const message = document.createElement("div");
      message.className = "empty-state";
      message.textContent = "Call history is temporarily unavailable. Your saved contacts and identity remain available.";
      root.appendChild(message);
      const pager = $("history-pagination");
      if (pager) pager.hidden = true;
      console.warn("Call history:", err.message);
    } finally {
      if (requestSequence === historyRequestSequence) {
        historyLoading = false;
        root.removeAttribute("aria-busy");
        const pager = $("history-pagination");
        if (pager && !pager.hidden) {
          $("history-page-newer").disabled = historyPageIndex <= 0;
          $("history-page-older").disabled = !historyHasOlder;
        }
      }
    }
  }

  function loadOlderCallHistory() {
    if (historyLoading || !historyHasOlder || !historyCursor) return;
    historyBeforeStack = historyBeforeStack.slice(0, historyPageIndex + 1);
    historyBeforeStack.push(historyCursor);
    historyPageIndex += 1;
    refreshCallHistory({ reset: false, beforeId: historyCursor });
  }

  function loadNewerCallHistory() {
    if (historyLoading || historyPageIndex <= 0) return;
    historyPageIndex -= 1;
    refreshCallHistory({ reset: false, beforeId: historyBeforeStack[historyPageIndex] || 0 });
  }

  async function cancelPendingCall() {
    if (!currentCall || currentCall.role !== "caller" || callCancelInFlight.has(String(currentCall.id))) return;
    const call = currentCall;
    const button = $("call-cancel-pending");
    callCancelInFlight.add(String(call.id));
    if (button) {
      button.disabled = true;
      button.setAttribute("aria-busy", "true");
      const label = button.querySelector("span");
      if (label) label.textContent = "Cancelling…";
    }
    try {
      await postSigned(`/api/voip/calls/${encodeURIComponent(call.id)}/cancel`, {}, { timeoutMs: 6500 });
      finishCall("caller_cancelled", false);
      return;
    } catch (cancelError) {
      // The request may have reached the server even if its response was lost.
      // Reconcile authoritative state, then retry exactly once while cancellable.
      try {
        const snapshot = await postSigned(`/api/voip/calls/${encodeURIComponent(call.id)}/status`, {}, { timeoutMs: 5000 });
        const authoritative = snapshot.call || {};
        if (["cancelled", "rejected", "missed", "failed", "ended"].includes(authoritative.state)) {
          finishCall(authoritative.end_reason || authoritative.state, false);
          return;
        }
        if (["ringing", "accepted"].includes(authoritative.state)) {
          await postSigned(`/api/voip/calls/${encodeURIComponent(call.id)}/cancel`, {}, { timeoutMs: 6500 });
          finishCall("caller_cancelled", false);
          return;
        }
        if (authoritative.state === "connected" && currentCall && currentCall.id === call.id) {
          await postSigned(`/api/voip/calls/${encodeURIComponent(call.id)}/end`, { reason: "user_cancelled" }, { timeoutMs: 6500 });
          finishCall("user_cancelled", false);
          return;
        }
        throw new Error("The call is no longer in a cancellable state. Its current state is " +
          String(authoritative.state || "unknown") + ".");
      } catch (reconcileError) {
        toast(reconcileError.message || cancelError.message || "Could not confirm call cancellation. Retry.", "error");
        return;
      }
    } finally {
      callCancelInFlight.delete(String(call.id));
      // Never leave the shared DOM button disabled because a status poll ended
      // the original call while the cancel request was still in flight.
      const newerCancelIsActive = currentCall && callCancelInFlight.has(String(currentCall.id));
      if (button && !newerCancelIsActive) {
        button.disabled = false;
        button.removeAttribute("aria-busy");
        const label = button.querySelector("span");
        if (label) label.textContent = "Cancel call";
      }
    }
  }
  async function reconcileAfterRestore() {
    if (!identity || !deviceId || !tabInstanceId || !tabIsLeader) return;
    try {
      const marker = readActiveCallMarker();
      const result = await postSigned("/api/voip/recovery", { recovery_call_id: marker });
      if (pendingNativeCallAction && pendingNativeCallAction.action === "end") {
        const pendingAction = pendingNativeCallAction;
        try {
          const snapshot = await postSigned(`/api/voip/calls/${encodeURIComponent(pendingAction.callId)}/status`, {});
          const callState = snapshot.call && snapshot.call.state;
          if (["accepted", "connected"].includes(callState)) {
            await postSigned(`/api/voip/calls/${encodeURIComponent(pendingAction.callId)}/end`, {});
            await completeNativeCallKitAction(pendingAction.callId, "end", true);
          } else {
            await completeNativeCallKitAction(pendingAction.callId, "end", false);
          }
        } catch (_) { await completeNativeCallKitAction(pendingAction.callId, "end", false); }
        pendingNativeCallAction = null;
      }
      if (result.reconciled_call_ids && result.reconciled_call_ids.length) {
        clearActiveCallMarker(marker);
        toast("A previous call was safely closed after this page restarted. Unused reserved time was returned.", "notice");
      }
      const foreignCall = (result.other_tab_calls || [])[0] || (result.other_device_calls || [])[0] || (result.active_calls || [])[0];
      if (foreignCall) {
        const isCurrentTab = Boolean((result.active_calls || []).length && foreignCall === result.active_calls[0]);
        tabActiveCall = { callId: String(foreignCall.call_id), peerId: "", owner: isCurrentTab ? "recovered-tab" : (foreignCall.role || "remote") };
        const location = isCurrentTab ? "a previous session in this tab" : (result.other_tab_calls || []).length
          ? "another NESS Voice tab" : "another device";
        setIncomingAvailability("busy", `A call is active in ${location} for this identity.`);
        stopIncomingPolling("This identity already has an active call on another tab or device.");
        renderContacts();
        watchForeignCall();
      } else {
        tabActiveCall = null;
        if (!document.hidden && !currentCall) pollIncoming().catch(() => {});
      }
    } catch (err) { console.warn("Session recovery:", err.message); }
    await refreshCallHistory();
    publishPresence(document.hidden ? "away" : currentCall || tabActiveCall ? "busy" : "online");
    if (!tabActiveCall && tabIsLeader && !document.hidden && !currentCall) startIncomingPolling();
  }

  function watchForeignCall() {
    clearInterval(foreignCallWatchTimer);
    if (!tabActiveCall || !tabActiveCall.callId || !identity || !tabIsLeader) return;
    foreignCallWatchTimer = setInterval(async () => {
      if (!tabActiveCall || !tabActiveCall.callId || !tabIsLeader) return;
      try {
        const result = await postSigned(`/api/voip/calls/${encodeURIComponent(tabActiveCall.callId)}/status`, {});
        if (!result.call || !["ringing", "accepted", "connected"].includes(result.call.state)) {
          tabActiveCall = null;
          clearInterval(foreignCallWatchTimer); foreignCallWatchTimer = null;
          renderContacts();
          publishPresence(document.hidden ? "away" : currentCall ? "busy" : "online");
          refreshCallHistory().catch(() => {});
          if (!document.hidden && !currentCall) startIncomingPolling();
        }
      } catch (err) {
        if (err.status === 404) {
          tabActiveCall = null;
          clearInterval(foreignCallWatchTimer); foreignCallWatchTimer = null;
          renderContacts();
          publishPresence(document.hidden ? "away" : currentCall ? "busy" : "online");
          refreshCallHistory().catch(() => {});
          if (!document.hidden && !currentCall) startIncomingPolling();
        } else {
          console.warn("Active call reconciliation:", err.message);
        }
      }
    }, 4000);
  }

  function setIncomingAvailability(state, message) {
    const status = $("incoming-availability");
    if (!status) return;
    status.dataset.state = state;
    status.textContent = message;
    const indicator = $("incoming-live-indicator");
    if (indicator) {
      indicator.textContent = state === "ready" || state === "incoming" ? "LIVE" : state === "reconnecting" ? "RETRYING" : "PAUSED";
      indicator.dataset.state = state;
    }
  }
  function stopIncomingPolling(reason) {
    clearInterval(incomingTimer);
    incomingTimer = null;
    if (reason) setIncomingAvailability("paused", reason);
  }
  function startIncomingPolling() {
    const nativeEndPending = pendingNativeCallAction && pendingNativeCallAction.action === "end";
    if (!identity || !tabIsLeader || ((currentCall || tabActiveCall) && !nativeEndPending) || document.hidden || incomingTimer) return;
    setIncomingAvailability("ready", "Foreground inbox connected · background alerts depend on browser Push settings.");
    incomingTimer = setInterval(pollIncoming, POLL_INCOMING_MS);
    pollIncoming();
  }
  async function pollIncoming() {
    const nativeEndPending = pendingNativeCallAction && pendingNativeCallAction.action === "end";
    if (!identity || !tabIsLeader || ((currentCall || tabActiveCall) && !nativeEndPending) || document.hidden || incomingPollInFlight) return;
    incomingPollInFlight = true;
    try {
      const result = await postSigned("/api/voip/incoming", {});
      if (currentCall || document.hidden) return;
      const incomingCalls = Array.isArray(result.calls) ? result.calls.slice(0, 10) : [];
      if (pendingNativeCallAction && pendingNativeCallAction.expiresAt <= Math.floor(Date.now() / 1000)) {
        if (pendingNativeCallAction.action === "answer") await completeNativeCallKitAction(pendingNativeCallAction.callId, "answer", false);
        else if (pendingNativeCallAction.action === "decline") await completeNativeCallKitAction(pendingNativeCallAction.callId, "decline", false);
        else if (pendingNativeCallAction.action === "end") await completeNativeCallKitAction(pendingNativeCallAction.callId, "end", false);
        pendingNativeCallAction = null;
      }
      if (pendingNativeCallAction && ["answer", "decline"].includes(pendingNativeCallAction.action)) {
        const actionCall = incomingCalls.find(call => String(call.call_id) === pendingNativeCallAction.callId);
        if (actionCall) {
          const pendingAction = pendingNativeCallAction;
          if (pendingAction.action === "answer") await acceptIncoming(actionCall.call_id, actionCall.caller_id);
          else await rejectIncoming(actionCall.call_id);
          if (pendingNativeCallAction === pendingAction) {
            await completeNativeCallKitAction(pendingAction.callId, pendingAction.action, false);
            pendingNativeCallAction = null;
          }
          return;
        }
      }
      if (pendingNativeCallAction && pendingNativeCallAction.action === "end") {
        const pendingAction = pendingNativeCallAction;
        if (currentCall && currentCall.id === pendingAction.callId) {
          await endCall();
          return;
        }
        try {
          const status = await postSigned(`/api/voip/calls/${encodeURIComponent(pendingAction.callId)}/status`, {});
          const callState = status.call && status.call.state;
          if (["accepted", "connected"].includes(callState)) {
            await postSigned(`/api/voip/calls/${encodeURIComponent(pendingAction.callId)}/end`, {});
            await completeNativeCallKitAction(pendingAction.callId, "end", true);
          } else {
            await completeNativeCallKitAction(pendingAction.callId, "end", false);
          }
        } catch (_) {
          await completeNativeCallKitAction(pendingAction.callId, "end", false);
        }
        pendingNativeCallAction = null;
        return;
      }
      if (pendingIncomingCall && !incomingCalls.some(call => String(call.call_id) === String(pendingIncomingCall.callId))) {
        closePendingIncomingUI(true);
        toast("This incoming invitation is no longer available.", "notice");
      }
      setIncomingAvailability("ready", "Inbox connected · waiting for private calls.");
      const root = $("incoming-list"); root.replaceChildren();
      if (!incomingCalls.length) {
        const empty = document.createElement("div"); empty.className = "empty-state incoming-empty-state";
        empty.appendChild(makeVoiceIcon("call-incoming"));
        const label = document.createElement("span"); label.textContent = "Listening for private calls to your identity…";
        empty.appendChild(label); root.appendChild(empty);
        setIncomingAvailability("ready", "Inbox connected · waiting for private calls.");
        return;
      }
      incomingCalls.forEach(call => {
        const savedContact = contacts[call.caller_id] && !blockedIds.has(call.caller_id) ? contacts[call.caller_id] : null;
        const known = savedContact && Number(savedContact.fingerprintConfirmedAt) > 0 ? savedContact : null;
        const row = document.createElement("div");
        row.className = `incoming-card ${known ? "is-trusted" : "is-untrusted"}`;
        row.setAttribute("data-call-id", call.call_id);
        const mark = document.createElement("div");
        mark.className = "incoming-call-mark";
        mark.appendChild(makeVoiceIcon("call-incoming"));
        const main = document.createElement("div"); main.className = "incoming-meta";
        const who = document.createElement("b"); who.textContent = known ? `${contactLabel(call.caller_id, known)} is calling` : "Incoming call · identity not pinned";
        const caption = document.createElement("span"); caption.className = "incoming-caption";
        const inAppRingtoneActive = Boolean(activeIncomingRing && String(activeIncomingRing.callId) === String(call.call_id));
        const backgroundAlertPreviouslyPresented = Number(call.push_alert_posted_at || 0) > 0;
        const relayCaption = call.privacy_mode === "relay"
          ? `IP hidden from you · this call remains free to you`
          : "";
        const stateCaption = inAppRingtoneActive
          ? "Ringing in NESS Voice · this screen is handling the call"
          : backgroundAlertPreviouslyPresented
            ? "Background alert received · manage the invitation here"
            : known ? "Saved identity · signed signaling will be verified" : savedContact ? "Fingerprint review required before accepting" : "Only saved, verified contacts can be accepted";
        caption.textContent = [stateCaption, relayCaption].filter(Boolean).join(" · ");
        const fp = document.createElement("small");
        fp.textContent = known ? `Identity · ${shortVoiceId(call.caller_id)}` : shortVoiceId(call.caller_id);
        main.append(who, caption, fp);
        const actions = document.createElement("div"); actions.className = "incoming-actions";
        const decline = document.createElement("button"); decline.className = "button button-secondary"; decline.type = "button";
        setIconLabel(decline, "phone-end", "Decline"); decline.setAttribute("aria-label", "Decline incoming call");
        decline.addEventListener("click", () => rejectIncoming(call.call_id));
        const accept = document.createElement("button"); accept.className = "button button-primary"; accept.type = "button";
        setIconLabel(accept, "phone", "Accept"); accept.disabled = !known || blockedIds.has(call.caller_id);
        accept.setAttribute("aria-label", "Accept incoming call");
        accept.addEventListener("click", () => acceptIncoming(call.call_id, call.caller_id));
        const block = document.createElement("button"); block.className = "button button-quiet"; block.type = "button";
        block.appendChild(makeVoiceIcon("ban"));
        const blockText = document.createElement("span"); blockText.textContent = blockedIds.has(call.caller_id) ? "Blocked" : "Block";
        block.appendChild(blockText); block.disabled = blockedIds.has(call.caller_id);
        block.setAttribute("aria-label", blockedIds.has(call.caller_id) ? "Caller is blocked" : "Block caller");
        block.addEventListener("click", () => setBlocked(call.caller_id, true).catch(err => toast(err.message, "error")));
        actions.append(decline, accept, block);
        row.append(mark, main, actions);
        root.appendChild(row);
      });
      if (pendingIncomingCall) {
        const stillWaitingForPresentation = incomingCalls.find(call => String(call.call_id) === String(pendingIncomingCall.callId));
        if (stillWaitingForPresentation) {
          pendingIncomingCall.pushAlertPostedAt = Number(stillWaitingForPresentation.push_alert_posted_at || pendingIncomingCall.pushAlertPostedAt || 0);
          if (pendingIncomingCall.pushAlertPostedAt > 0 && !activeIncomingRing) markIncomingAlertRinging("system");
          if (!$("call-modal-backdrop").hidden && !document.hidden) acknowledgeIncomingPresentation(pendingIncomingCall.callId);
        }
      }
      // Present the first invitation in the focused call manager. A browser-side
      // Push or polling result is only a wake-up hint; acceptance still revalidates
      // and authorizes the call through the signed server endpoint.
      if (!pendingIncomingCall && incomingCalls.length) {
        openIncomingInviteUI(incomingCalls[0]);
      } else if (pendingIncomingCall && $("call-modal-backdrop").hidden && $("contact-details-modal").hidden) {
        const stillWaiting = incomingCalls.find(call => String(call.call_id) === String(pendingIncomingCall.callId));
        if (stillWaiting) openIncomingInviteUI(stillWaiting);
      }
      const alertRinging = Boolean(activeIncomingRing);
      setIncomingAvailability("incoming", alertRinging
        ? `Ringing in NESS Voice · ${incomingCalls.length} incoming call${incomingCalls.length === 1 ? "" : "s"} waiting.`
        : `${incomingCalls.length} incoming call${incomingCalls.length === 1 ? "" : "s"} waiting · the invitation is open in NESS Voice.`);
    } catch (err) {
      const root = $("incoming-list");
      root.replaceChildren();
      const empty = document.createElement("div");
      empty.className = "empty-state incoming-empty-state";
      empty.appendChild(makeVoiceIcon("call-incoming"));
      const label = document.createElement("span");
      label.textContent = "The private call inbox is reconnecting. Previous call alerts were cleared to avoid stale actions.";
      empty.appendChild(label);
      root.appendChild(empty);
      setIncomingAvailability("reconnecting", "Call inbox temporarily unavailable · reconnecting automatically.");
      console.warn("Incoming poll:", err.message);
    } finally {
      incomingPollInFlight = false;
    }
  }
  function showCallModal(focusTarget) {
    const overlay = $("call-modal-backdrop");
    if (!overlay) return;
    if (overlay.hidden) callModalReturnFocus = document.activeElement;
    overlay.hidden = false;
    overlay.setAttribute("aria-hidden", "false");
    document.body.classList.add("voice-call-modal-open");
    requestAnimationFrame(() => {
      const target = focusTarget && $(focusTarget);
      if (target && !target.disabled) target.focus();
      else $("active-call-panel").focus();
    });
  }
  function hideCallModal(restoreFocus) {
    const overlay = $("call-modal-backdrop");
    if (overlay) {
      overlay.hidden = true;
      overlay.setAttribute("aria-hidden", "true");
    }
    document.body.classList.remove("voice-call-modal-open");
    if (restoreFocus !== false) {
      const preferred = callModalReturnFocus;
      const preferredVisible = preferred && preferred.isConnected && !preferred.disabled &&
        !preferred.closest("[hidden]") && preferred.getClientRects().length > 0;
      const fallback = $("start-call") && !$("start-call").disabled
        ? $("start-call")
        : document.getElementById("suite-burger");
      const target = preferredVisible ? preferred : fallback;
      if (target && typeof target.focus === "function") {
        try { target.focus({ preventScroll: true }); } catch (_) { try { target.focus(); } catch (_) {} }
      }
    }
    callModalReturnFocus = null;
  }
  function closePendingIncomingUI(restoreFocus) {
    const closingCallId = pendingIncomingCall && String(pendingIncomingCall.callId);
    if (closingCallId) {
      stopIncomingRingtone(closingCallId, { notifyServer: true, reason: "incoming_ui_closed" });
      stopIncomingForegroundPresence(closingCallId).catch(() => {});
    }
    pendingIncomingCall = null;
    $("incoming-call-actions").hidden = true;
    $("active-call-panel").hidden = true;
    $("call-modal-backdrop").hidden = true;
    hideCallModal(restoreFocus !== false);
  }
  function setCallPresentationPhase(phase, status, detail) {
    const panel = $("active-call-panel");
    if (!panel) return;
    const normalized = String(phase || "idle");
    panel.dataset.callPhase = normalized;
    if (currentCall) currentCall.presentationPhase = normalized;
    if (status) $("call-live-state").textContent = String(status);
    if (detail) $("call-state-text").textContent = String(detail);
    const title = $("active-call-title");
    if (title) {
      const titles = { calling: "Calling…", "alert-presented": "Alerting recipient…", ringing: "Ringing…", "incoming-alert-ringing": "Incoming call", connecting: "Connecting…", connected: "On call", reconnecting: "Reconnecting…" };
      if (titles[normalized]) title.textContent = titles[normalized];
    }
  }

  async function acknowledgeIncomingPresentation(callId) {
    const id = String(callId || "");
    const overlay = $("call-modal-backdrop");
    if (!id || !identity || !tabIsLeader || document.hidden || !overlay || overlay.hidden ||
        incomingAlertAckedCalls.has(id) || incomingAlertAckInFlight.has(id)) return;
    incomingAlertAckInFlight.add(id);
    try {
      const result = await postSigned(`/api/voip/calls/${encodeURIComponent(id)}/alert-presented`, {});
      if (result && result.alerted) {
        incomingAlertAckedCalls.add(id);
        // Bound the per-page deduplication set; the server remains authoritative.
        if (incomingAlertAckedCalls.size > 48) {
          const oldest = incomingAlertAckedCalls.values().next().value;
          incomingAlertAckedCalls.delete(oldest);
        }
      }
    } catch (err) {
      // Incoming polling retries the acknowledgement while the same invitation
      // remains visible. A failed acknowledgement must never be inferred locally.
      if (!err || ![404, 409, 410].includes(err.status)) console.warn("Call alert acknowledgement:", err && err.message);
    } finally {
      incomingAlertAckInFlight.delete(id);
    }
  }

  function markIncomingAlertRinging(source) {
    if (!pendingIncomingCall) return;
    if (source === "system") {
      // This timestamp is historical evidence that the background notification
      // was posted. Once the page is visible it must not be described as still
      // ringing; the foreground page now owns presentation of the invitation.
      setCallPresentationPhase("incoming-background-alerted", "BACKGROUND ALERT RECEIVED",
        "The background alert reached this device before NESS Voice was opened. The invitation is now being handled here.");
      return;
    }
    const detail = "NESS Voice is playing the incoming-call tone on this device. Volume and quiet-mode settings remain under your control.";
    setCallPresentationPhase("incoming-ringing-audio", "ALERT RINGING", detail);
  }

  function openIncomingInviteUI(call) {
    if (!call || currentCall || tabActiveCall) return;
    const callerId = String(call.caller_id || "");
    const savedContact = contacts[callerId] && !blockedIds.has(callerId) ? contacts[callerId] : null;
    const trusted = Boolean(savedContact && Number(savedContact.fingerprintConfirmedAt) > 0);
    pendingIncomingCall = {
      callId: String(call.call_id), callerId: callerId,
      privacyMode: String(call.privacy_mode || "direct"),
      billingCreditSecondsPerMinute: Number(call.billing_credit_seconds_per_minute || 0),
      pushEventId: String(call.push_event_id || ""),
      pushExpiresAt: Number(call.push_expires_at || 0),
      pushAlertPostedAt: Number(call.push_alert_posted_at || 0)
    };
    const panel = $("active-call-panel");
    panel.hidden = false;
    panel.dataset.direction = "incoming";
    $("active-call-eyebrow").textContent = "INCOMING VOICE CALL";
    $("active-call-title").textContent = "Incoming call";
    $("call-direction-pill").classList.add("call-direction-incoming");
    $("call-direction-pill").classList.remove("call-direction-outgoing");
    setVoiceIcon("call-direction-icon", "call-incoming");
    $("call-direction-label").textContent = "Incoming";
    $("call-peer-label").textContent = contactLabel(callerId, savedContact);
    if (pendingIncomingCall.pushAlertPostedAt > 0) {
      markIncomingAlertRinging("system");
    } else {
      setCallPresentationPhase("incoming-ringing", "INCOMING CALL", trusted ? "A trusted contact is calling you. Preparing this device’s call alert." : "An incoming call is waiting. The caller’s identity has not been verified.");
    }
    $("call-timer").hidden = true;
    $("incoming-call-actions").hidden = false;
    $("incoming-identity-state").dataset.state = trusted ? "verified" : "unverified";
    const relayNotice = pendingIncomingCall.privacyMode === "relay"
      ? " The caller enabled monthly IP privacy for this call. Answering remains free; the relay provider may process connection metadata."
      : "";
    $("incoming-identity-state").textContent = (trusted
      ? "Saved contact · complete fingerprint previously confirmed on this device."
      : savedContact
        ? "This contact's fingerprint has not been confirmed. Review and verify the full fingerprint in Contacts before accepting."
        : "This identity is not a verified contact. Only saved contacts with a confirmed full fingerprint can be accepted.") + relayNotice;
    $("accept-incoming-modal").disabled = !trusted;
    $("incoming-review-contact").hidden = !savedContact;
    $("incoming-call-actions").querySelector(".incoming-modal-buttons").dataset.trusted = trusted ? "true" : "false";
    $("call-pending-actions").hidden = true;
    $("call-live-controls").hidden = true;
    const cancelButton = $("call-cancel-pending");
    if (cancelButton) {
      cancelButton.disabled = false;
      cancelButton.removeAttribute("aria-busy");
      const cancelLabel = cancelButton.querySelector("span");
      if (cancelLabel) cancelLabel.textContent = "Cancel call";
    }
    showCallModal(trusted ? "accept-incoming-modal" : "decline-incoming-modal");
    startIncomingForegroundPresence(pendingIncomingCall).catch(() => {});
    try { if (navigator.vibrate) navigator.vibrate([180, 90, 180]); } catch (_) {}
    const presentedCallId = String(call.call_id);
    requestAnimationFrame(() => {
      if (pendingIncomingCall && pendingIncomingCall.callId === presentedCallId &&
          !$("call-modal-backdrop").hidden && !document.hidden) {
        acknowledgeIncomingPresentation(presentedCallId);
        startIncomingRingtone(presentedCallId).then(started => {
          // Do not create a competing OS notification while this visible page
          // owns the invitation. A suspended/locked audio context remains an
          // explicit foreground limitation; Web Push takes over only on hide.
          if (!started && pendingIncomingCall && pendingIncomingCall.callId === presentedCallId && !document.hidden) {
            setCallPresentationPhase("incoming-ringing", "INCOMING CALL",
              "The invitation is open in NESS Voice. Enable the in-app ringtone if you want audible foreground ringing; background alerts are paused while this screen is active.");
          }
          return started;
        }).catch(err => {
          console.warn("Incoming ringtone:", err && err.message);
          if (pendingIncomingCall && pendingIncomingCall.callId === presentedCallId && !document.hidden) {
            setCallPresentationPhase("incoming-ringing", "INCOMING CALL",
              "The invitation is open in NESS Voice, but foreground sound could not start. Background alerts resume when this screen is closed or hidden.");
          }
        });
      }
    });
  }
  function openCallUI(peerId, title, detail) {
    const direction = currentCall && currentCall.role === "callee" ? "incoming" : "outgoing";
    const isIncoming = direction === "incoming";
    const panel = $("active-call-panel");
    panel.hidden = false;
    panel.dataset.direction = direction;
    $("active-call-eyebrow").textContent = isIncoming ? "INCOMING VOICE CALL" : "OUTGOING VOICE CALL";
    $("active-call-title").textContent = title;
    $("call-direction-pill").classList.toggle("call-direction-incoming", isIncoming);
    $("call-direction-pill").classList.toggle("call-direction-outgoing", !isIncoming);
    setVoiceIcon("call-direction-icon", isIncoming ? "call-incoming" : "call-outgoing");
    $("call-direction-label").textContent = isIncoming ? "Incoming" : "Outgoing";
    $("call-peer-label").textContent = contactLabel(peerId, contacts[peerId]);
    const relayDetail = currentCall && currentCall.privacyMode === "relay"
      ? `Monthly IP privacy is active for this call. The relay provider may process connection metadata.`
      : "";
    setCallPresentationPhase(isIncoming ? "connecting" : "calling", isIncoming ? "CONNECTING" : "CALLING",
      [detail, relayDetail].filter(Boolean).join(" · "));
    $("call-timer").textContent = "00:00";
    $("call-timer").hidden = true;
    $("incoming-call-actions").hidden = true;
    $("call-pending-actions").hidden = isIncoming || Boolean(currentCall && currentCall.startRequested);
    $("call-live-controls").hidden = true;
    const cancelButton = $("call-cancel-pending");
    if (cancelButton) {
      cancelButton.disabled = false;
      cancelButton.removeAttribute("aria-busy");
      const cancelLabel = cancelButton.querySelector("span");
      if (cancelLabel) cancelLabel.textContent = "Cancel call";
    }
    audioMuted = false;
    $("mute-call").setAttribute("aria-pressed", "false");
    $("mute-call").setAttribute("aria-label", "Mute microphone");
    $("mute-call").querySelector("small").textContent = "Mute";
    setVoiceIcon("mute-icon-use", "mic");
    $("remote-audio").muted = false;
    $("remote-audio").volume = 1;
    $("speaker-toggle").setAttribute("aria-pressed", "false");
    $("speaker-toggle").setAttribute("aria-label", "Mute call audio");
    $("speaker-toggle").setAttribute("title", "Mute call audio");
    $("speaker-toggle-label").textContent = "Mute audio";
    setVoiceIcon("speaker-icon-use", "volume");
    $("call-playback-volume").value = "100";
    $("call-playback-volume-value").textContent = "100%";
    $("charged-time").textContent = "00:00";
    callStartedAt = 0; lastBilledSeconds = 0;
    showCallModal();
    stopIncomingPolling("Paused while you are in a call."); publishPresence("busy"); clearInterval(statusTimer);
    statusTimer = null;
    clearInterval(callDisplayTimer);
    callDisplayTimer = null;
    signalCursor = 0;
  }
  async function renewNativeMediaLease() {
    if (!nativeMediaSessionActive || !nativeMediaSessionCallId || !currentCall ||
        currentCall.id !== nativeMediaSessionCallId || Date.now() - nativeMediaLastRenewalAt < 15000) return;
    nativeMediaLastRenewalAt = Date.now();
    const bridge = window.NessPlatformBridge;
    if (!bridge || typeof bridge.renewCallMediaSession !== "function") return;
    const renewed = await bridge.renewCallMediaSession({ callId: nativeMediaSessionCallId });
    let continuityLost = !renewed || !renewed.supported || !renewed.success;
    const runtime = typeof bridge.getSnapshot === "function" ? bridge.getSnapshot() : null;
    if (!continuityLost && runtime && runtime.platform === "ios" && typeof bridge.getCallMediaDiagnostics === "function") {
      const diagnostics = await bridge.getCallMediaDiagnostics();
      continuityLost = !diagnostics || !diagnostics.success ||
        (diagnostics.diagnostics && diagnostics.diagnostics.state === "activation_failed");
    }
    if (continuityLost) {
      nativeMediaSessionActive = false;
      if (!nativeMediaContinuityNoticeShown) {
        nativeMediaContinuityNoticeShown = true;
        toast("Native media session supervision is no longer confirmed. Keep NESS SUITE in the foreground.", "notice");
      }
    }
  }

  function startHeartbeat() {
    clearInterval(heartbeatTimer); heartbeatSeq = 0; heartbeatInFlight = false;
    heartbeatTimer = setInterval(async () => {
      if (!currentCall || !peerConnection || heartbeatInFlight) return;
      heartbeatInFlight = true;
      try {
        renewNativeMediaLease().catch(err => console.warn("Native media lease:", err && err.message));
        const callId = String(currentCall.id);
        const pcState = peerConnection.connectionState;
        let mediaState = pcState === "connected" ? "connected" : "disconnected";
        if (mediaState === "connected" && currentCall.privacyMode === "relay") {
          const relayVerified = await ensureRelayPathVerified(callId);
          mediaState = relayVerified === true ? "connected" : relayVerified === false ? "failed" : "disconnected";
        }
        if (!currentCall || String(currentCall.id) !== callId) return;
        const result = await postSigned(`/api/voip/calls/${encodeURIComponent(currentCall.id)}/heartbeat`, { seq: ++heartbeatSeq, media_state: mediaState, media_engine: "web" });
        lastBilledSeconds = result.billed_seconds || 0;
        $("charged-time").textContent = fmt(lastBilledSeconds);
        if (result.state === "ended" || result.state === "failed") finishCall(result.end_reason || result.state, false);
      } catch (err) { console.warn("Billing heartbeat:", err.message); }
      finally { heartbeatInFlight = false; }
    }, 1000);
  }
  async function endCall() {
    if (!currentCall) return;
    const callId = currentCall.id;
    let serverEnded = false;
    try {
      if (peerConnection) {
        let state = peerConnection.connectionState === "connected" ? "connected" : "disconnected";
        if (state === "connected" && currentCall.privacyMode === "relay") {
          state = (await ensureRelayPathVerified(callId)) === true ? "connected" : "disconnected";
        }
        await postSigned(`/api/voip/calls/${encodeURIComponent(callId)}/heartbeat`, { seq: ++heartbeatSeq, media_state: state, media_engine: "web" });
      }
      await postSigned(`/api/voip/calls/${encodeURIComponent(callId)}/end`, {});
      serverEnded = true;
    } catch (_) {}
    await completeNativeCallKitAction(callId, "end", serverEnded);
    if (pendingNativeCallAction && pendingNativeCallAction.callId === callId) pendingNativeCallAction = null;
    finishCall("Call ended", false);
  }
  function finishCall(reason, refresh) {
    if (!currentCall && $("active-call-panel").hidden && $("call-modal-backdrop").hidden) return;
    const finishedCallPrivacyMode = currentCall && currentCall.privacyMode || "direct";
    if (activeIncomingRing) stopIncomingRingtone(activeIncomingRing.callId, { notifyServer: true, reason: "call_finished" });
    if (activeOutgoingRingback) stopOutgoingRingback();
    const finishedCallId = currentCall && currentCall.id;
    if (finishedCallId && window.NessMediaEngineAuthority &&
        typeof window.NessMediaEngineAuthority.release === "function") {
      window.NessMediaEngineAuthority.release(finishedCallId, "web");
    }
    const finishedMediaCallId = nativeMediaSessionCallId === finishedCallId ? nativeMediaSessionCallId : null;
    if (finishedCallId) { incomingAlertAckedCalls.delete(finishedCallId); incomingAlertAckInFlight.delete(finishedCallId); }
    if (finishedMediaCallId && window.NessPlatformBridge && typeof window.NessPlatformBridge.stopCallMediaSession === "function") {
      const stopReason = /fail|error|timeout/i.test(String(reason || "")) ? "failed" :
        /cancel|reject|missed|expired/i.test(String(reason || "")) ? "cancelled" : "ended";
      window.NessPlatformBridge.stopCallMediaSession({ callId: finishedMediaCallId, reason: stopReason }).catch(() => {});
    }
    if (finishedMediaCallId) {
      nativeMediaSessionCallId = null;
      nativeMediaSessionActive = false;
      nativeMediaLastRenewalAt = 0;
      nativeMediaContinuityNoticeShown = false;
    }
    if ($("active-call-panel")) delete $("active-call-panel").dataset.callPhase;
    clearActiveCallMarker(finishedCallId);
    clearInterval(heartbeatTimer); clearInterval(signalTimer); clearInterval(statusTimer); clearInterval(statsTimer); clearInterval(callDisplayTimer); clearTimeout(iceRestartTimer); clearTimeout(turnCredentialRenewalTimer);
    if (currentCall && currentCall.iceRestartWaitTimer) clearTimeout(currentCall.iceRestartWaitTimer);
    heartbeatTimer = signalTimer = statusTimer = statsTimer = callDisplayTimer = iceRestartTimer = turnCredentialRenewalTimer = null;
    heartbeatInFlight = false;
    if (peerConnection) { try { peerConnection.close(); } catch (_) {} }
    peerConnection = null;
    if (localStream) localStream.getTracks().forEach(t => t.stop());
    if (remoteStream) remoteStream.getTracks().forEach(t => t.stop());
    localStream = remoteStream = null;
    $("remote-audio").srcObject = null;
    $("active-call-panel").hidden = true;
    $("incoming-call-actions").hidden = true;
    $("call-pending-actions").hidden = true;
    $("call-live-controls").hidden = true;
    const cancelButton = $("call-cancel-pending");
    if (cancelButton) {
      cancelButton.disabled = false;
      cancelButton.removeAttribute("aria-busy");
      const cancelLabel = cancelButton.querySelector("span");
      if (cancelLabel) cancelLabel.textContent = "Cancel call";
    }
    $("call-timer").hidden = true;
    pendingIncomingCall = null;
    hideCallModal(true);
    $("start-call").disabled = Object.keys(contacts).length === 0;
    currentCall = null; pendingIce.length = 0; lastStats = null; signalPolling = false;
    if (finishedCallId) publishCrossTabEvent("call_ended", { callId: finishedCallId });
    renderContacts();
    if (activeContactId) updateContactDetailActions();
    const freeCalling = !!(config && config.prepaid_required === false) && finishedCallPrivacyMode !== "relay";
    const relayNoCharge = finishedCallPrivacyMode === "relay" && lastBilledSeconds <= 0;
    const noCharge = (freeCalling || relayNoCharge) ? " No Voice credits were charged." : "";
    const endMessages = {
      no_answer: "No answer." + noCharge,
      recipient_rejected: "Call declined." + noCharge,
      caller_cancelled: "Call cancelled.",
      user_cancelled: "Call ended.",
      client_context_restarted: "The previous call session was interrupted by a page or device restart.",
      recipient_blocked: "The recipient blocked this identity. The call has ended.",
      caller_blocked: "The call ended because this contact was blocked.",
      connection_timeout: freeCalling ? "Connection lost. The call could not be restored." : "Connection lost. Unused reserved time was returned.",
      balance_exhausted: "Voice balance exhausted. Call ended.",
      media_connection_failed: "Secure media could not be established." + noCharge
    };
    toast(endMessages[reason] || reason || "Call ended.");
    if (refresh) refreshWallet().catch(() => {});
    publishPresence(document.hidden ? "away" : "online");
    refreshCallHistory();
    setTimeout(() => { startIncomingPolling(); refreshWallet().catch(() => {}); }, 400);
  }
  async function setupNativeDeviceControls() {
    const panel = $("native-device-management");
    const button = $("pair-native-device");
    const alertsButton = $("enable-native-call-alerts");
    const readinessButton = $("check-native-call-readiness");
    const batterySettingsButton = $("open-background-call-settings");
    const callNotificationSettingsButton = $("open-call-notification-settings");
    const readinessStatus = $("native-call-readiness-status");
    const status = $("native-device-status");
    const list = $("native-device-list");
    const count = $("native-device-count");
    const nativeBridge = window.NessSuiteNativeBridge;
    const platformBridge = window.NessPlatformBridge;
    if (!panel || !button || !alertsButton || !readinessButton || !batterySettingsButton || !callNotificationSettingsButton || !readinessStatus || !status || !list || !nativeBridge || !platformBridge) return;
    let runtime;
    try { runtime = await platformBridge.initialize(); } catch (_) { return; }
    if (!runtime || runtime.runtime !== "native" || typeof nativeBridge.getDeviceIdentity !== "function" ||
        typeof nativeBridge.signPairingChallenge !== "function") return;
    panel.hidden = false;

    function renderDevices(devices, currentDeviceId) {
      list.replaceChildren();
      const active = devices.filter(device => device.state === "active");
      const current = active.find(device => device.device_id === currentDeviceId);
      count.textContent = `${active.length} active · ${devices.length} recorded`;
      button.disabled = Boolean(current);
      button.textContent = current ? "This installation is securely paired" : "Secure this installation";
      alertsButton.disabled = !current;
      alertsButton.textContent = current ? "Enable native call alerts" : "Pair this installation first";
      if (!devices.length) {
        const empty = document.createElement("p");
        empty.className = "microcopy";
        empty.textContent = "No native installation is currently associated with this NESS Voice identity.";
        list.appendChild(empty);
        return;
      }
      for (const device of devices) {
        const row = document.createElement("div");
        row.className = "native-device-row";
        row.setAttribute("role", "listitem");
        const details = document.createElement("div");
        details.className = "native-device-row-details";
        const title = document.createElement("strong");
        title.textContent = `${device.platform === "ios" ? "Apple" : "Android"} · ${device.device_id === currentDeviceId ? "This installation" : device.app_version || "NESS SUITE"}`;
        const meta = document.createElement("small");
        meta.textContent = `${device.state === "active" ? "Active" : "Revoked"} · key ${String(device.key_fingerprint || "unavailable").slice(0, 19)}…`;
        details.append(title, meta);
        row.appendChild(details);
        if (device.state === "active") {
          const revoke = document.createElement("button");
          revoke.type = "button";
          revoke.className = "button button-quiet native-device-revoke";
          revoke.textContent = "Revoke";
          revoke.addEventListener("click", async () => {
            if (!window.confirm("Revoke this NESS SUITE installation? Its native push token will be removed and the device will no longer be trusted.")) return;
            revoke.disabled = true;
            try {
              await postSigned(`/api/voip/native/devices/${encodeURIComponent(device.device_id)}/revoke`, {});
              if (device.device_id === currentDeviceId && typeof nativeBridge.clearDevicePairing === "function") {
                await nativeBridge.clearDevicePairing({ deviceId: device.device_id });
              }
              status.textContent = "Native installation revoked. Its push registration and pending proof challenges were invalidated.";
              await refreshNativeDevices(currentDeviceId);
            } catch (error) {
              status.textContent = error.message || "Could not revoke this installation.";
              revoke.disabled = false;
            }
          });
          row.appendChild(revoke);
        }
        list.appendChild(row);
      }
    }

    async function refreshNativeDevices(currentDeviceId) {
      const result = await postSigned("/api/voip/native/devices", {});
      renderDevices(Array.isArray(result.devices) ? result.devices : [], currentDeviceId || "");
    }

    async function refreshNativeCallReadiness() {
      readinessButton.disabled = true;
      readinessStatus.textContent = "Checking the native push and Android background settings…";
      try {
        const result = await platformBridge.getCallAlertDiagnostics();
        if (!result || result.success !== true || !result.diagnostics) {
          readinessStatus.textContent = "Native call diagnostics are unavailable in this app build.";
          return;
        }
        const d = result.diagnostics;
        const issues = [];
        if (d.firebaseConfigured !== true) issues.push("This installed app build has no Firebase Android client configuration. It must be rebuilt with the matching google-services.json.");
        if (d.paired !== true) issues.push("This installation is not paired with your NESS Voice identity.");
        if (d.pushRegistration !== "registered") issues.push("The native push token is not registered yet.");
        if (d.notificationPermission !== "granted") issues.push("Android notification permission is not enabled.");
        if (d.notificationChannelImportance === "none" || d.notificationChannelImportance === "min" || d.notificationChannelImportance === "low") issues.push("The NESS Voice call notification channel is disabled or too quiet.");
        if (d.notificationChannelSoundEnabled === false) issues.push("The NESS Voice call notification channel has no audible ringtone. Open call notification settings and enable sound.");
        if (d.notificationChannelVibrationEnabled === false) issues.push("Vibration is disabled for the NESS Voice call notification channel.");
        if (d.fullScreenIntentAllowed === false) issues.push("Android full-screen call presentation is not allowed.");
        if (d.batteryOptimizationExempt === false) issues.push("Battery optimization may delay native background execution. Allow unrestricted battery use for NESS SUITE.");
        if (d.powerSaveMode === true) issues.push("Android Battery Saver is currently enabled.");
        if (d.ringerMode === "silent") issues.push("The phone is in silent mode. Android will not play the NESS Voice call ringtone until sound is restored.");
        if (d.ringerMode === "vibrate") issues.push("The phone is in vibration mode. Calls may vibrate without an audible ringtone.");
        readinessStatus.textContent = issues.length
          ? issues.join(" ") + " On some Android devices, also allow NESS SUITE Auto-start and background activity in the manufacturer's app-management settings."
          : "Native push registration and Android call-alert prerequisites are ready. This is a configuration check, not proof of an actual incoming push delivery. On some Android devices, also allow NESS SUITE Auto-start and background activity in the manufacturer's app-management settings.";
      } catch (_) {
        readinessStatus.textContent = "Could not complete the background call readiness check. Reopen NESS Voice and try again.";
      } finally {
        readinessButton.disabled = false;
      }
    }

    readinessButton.addEventListener("click", refreshNativeCallReadiness);
    const isAndroidNative = runtime.platform === "android";
    // These settings screens exist only in the Android native host. Never expose
    // dead Android controls in a browser PWA or an iOS WebView.
    batterySettingsButton.hidden = !isAndroidNative;
    callNotificationSettingsButton.hidden = !isAndroidNative || typeof nativeBridge.openCallNotificationSettings !== "function";

    if (isAndroidNative) {
      batterySettingsButton.addEventListener("click", async () => {
        batterySettingsButton.disabled = true;
        try {
          const result = await platformBridge.openBackgroundCallSettings();
          if (!result || result.success !== true) throw new Error("Android battery settings could not be opened.");
          readinessStatus.textContent = "In Android Battery settings, review NESS SUITE background restrictions. Then return and check readiness again.";
        } catch (error) {
          readinessStatus.textContent = error.message || "Android battery settings could not be opened.";
        } finally {
          batterySettingsButton.disabled = false;
        }
      });
    }

    if (!callNotificationSettingsButton.hidden) {
      callNotificationSettingsButton.addEventListener("click", async () => {
        callNotificationSettingsButton.disabled = true;
        try {
          // The settings intent is exposed by the authenticated native host adapter,
          // not by NessPlatformBridge (which deliberately exposes capability-safe APIs).
          const result = await nativeBridge.openCallNotificationSettings();
          if (!result || result.success !== true) throw new Error("Android call notification settings could not be opened.");
          readinessStatus.textContent = "Review the NESS Voice channel: notifications enabled, sound enabled, vibration enabled, and lock-screen presentation allowed where supported.";
        } catch (error) {
          readinessStatus.textContent = error.message || "Android call notification settings could not be opened.";
        } finally {
          callNotificationSettingsButton.disabled = false;
        }
      });
    }

    button.addEventListener("click", async () => {
      if (button.disabled) return;
      button.disabled = true;
      status.textContent = "Creating or retrieving the operating-system protected device key…";
      try {
        const device = await nativeBridge.createDeviceIdentity();
        if (!device || device.success !== true || !device.public_jwk ||
            !/^[A-Za-z0-9_-]{20,80}$/.test(String(device.device_id || "")) ||
            !["android", "ios"].includes(device.platform) ||
            typeof device.app_id !== "string" || typeof device.app_version !== "string") {
          throw new Error("The native operating system could not provide a valid device identity.");
        }
        status.textContent = "Requesting identity-authorized pairing challenge…";
        const pending = await postSigned("/api/voip/native/pair/begin", {
          platform: device.platform,
          app_id: device.app_id,
          app_version: device.app_version,
          public_jwk: device.public_jwk,
          key_storage_claim: device.key_storage_claim
        });
        if (pending.device_id !== device.device_id) throw new Error("The server and native device derived different installation identifiers.");
        status.textContent = "Proving possession of the private key without exporting it…";
        const proof = await nativeBridge.signPairingChallenge({
          walletId: identity.walletId,
          deviceId: device.device_id,
          challengeId: pending.challenge_id,
          challenge: pending.challenge,
          expiresAt: pending.expires_at
        });
        if (!proof || proof.success !== true || proof.device_id !== device.device_id ||
            !/^[A-Za-z0-9_-]{86}$/.test(String(proof.device_signature || ""))) {
          throw new Error("The operating system did not produce a valid device proof.");
        }
        status.textContent = "Completing server-side pairing…";
        const completed = await postSigned("/api/voip/native/pair/complete", {
          challenge_id: pending.challenge_id,
          challenge: pending.challenge,
          expires_at: pending.expires_at,
          device_signature: proof.device_signature
        });
        if (!completed.paired || completed.device_id !== device.device_id) throw new Error("The server did not confirm this native installation.");
        const localPairing = await nativeBridge.markDevicePaired({ walletId: identity.walletId, deviceId: device.device_id });
        if (!localPairing || localPairing.success !== true || localPairing.paired !== true) {
          throw new Error("Server pairing succeeded, but this installation could not persist its local pairing state. Do not assume native alerts are active.");
        }
        status.textContent = `Installation paired. Key fingerprint: ${completed.key_fingerprint}. Next, explicitly enable native call alerts. Hardware attestation is not claimed.`;
        await refreshNativeDevices(device.device_id);
      } catch (error) {
        status.textContent = error.message || "Native installation pairing failed.";
        button.disabled = false;
      }
    });

    alertsButton.addEventListener("click", async () => {
      if (alertsButton.disabled) return;
      alertsButton.disabled = true;
      status.textContent = "Requesting operating-system call-alert permissions…";
      try {
        const permission = await nativeBridge.requestCallAlertPermissions();
        if (permission && permission.reason === "notification_permission_prompt_requested") {
          status.textContent = "Android has opened the notification permission prompt. Grant permission, then tap Enable native call alerts again.";
          return;
        }
        if (permission && permission.success === false) {
          throw new Error(permission.reason || "The operating system has not authorized call notifications.");
        }
        const registration = await nativeBridge.registerCallAlertTransport();
        if (!registration || registration.success !== true) {
          throw new Error(registration && registration.reason || "Native push registration could not be scheduled.");
        }
        const diagnostics = await nativeBridge.getCallAlertDiagnostics();
        const state = diagnostics && (diagnostics.pushRegistrationState || diagnostics.pushRegistration);
        status.textContent = state === "registered"
          ? "Native call-alert transport registered. The operating system still controls interruption, sound and full-screen presentation."
          : `Native call-alert registration ${state || registration.registrationState || "pending"}. Registration is not proof of push delivery or audible playback.`;
      } catch (error) {
        status.textContent = error.message || "Native call-alert setup failed.";
      } finally {
        alertsButton.disabled = false;
      }
    });

    try {
      const local = await nativeBridge.getDeviceIdentity();
      await refreshNativeDevices(local && local.success === true ? local.device_id : "");
      await refreshNativeCallReadiness();
    } catch (error) {
      status.textContent = "Native installation inventory is unavailable. Pairing remains disabled until the device key can be verified.";
      button.disabled = true;
    }
  }

  function setupPlatformBridgeStatus() {
    const target = $("platform-runtime-status");
    const bridge = window.NessPlatformBridge;
    if (!target) return;
    if (!bridge || typeof bridge.initialize !== "function") {
      const context = getDeviceNotificationContext();
      target.textContent = isStandaloneDisplayMode()
        ? "NESS SUITE is installed as a web app. Background calls use permission for the NESS SUITE website, managed by " + context.browser + ". Check the sender on a test alert: browser-labelled alerts use the browser’s site settings; alerts labelled NESS SUITE use its device app settings."
        : "NESS SUITE is running in a browser. Background calls use this site’s notification permission and the browser’s device notification settings.";
      return;
    }
    bridge.initialize().then(state => {
      if (!state || !state.capabilities) {
        const context = getDeviceNotificationContext();
        target.textContent = isStandaloneDisplayMode()
          ? "Installed web app. Background calls use the NESS SUITE website permission managed by " + context.browser + ". Use device app settings only when Android attributes the alert to NESS SUITE itself; browser-labelled alerts follow the browser’s site permission."
          : "Browser session. Background calls use the NESS SUITE website permission and the browser’s device notification settings.";
        return;
      }
      if (state.runtime === "native") {
        if (state.capabilities.nativeIncomingCallAlerts) {
          target.textContent = `NESS SUITE device integration is available on ${state.platform}. Notification permission and call-alert registration must also be enabled.`;
        } else {
          target.textContent = `NESS SUITE is using its web notification service on this ${state.platform} installation. Device notification settings control sound, vibration and lock-screen presentation.`;
        }
        return;
      }
      const installed = isStandaloneDisplayMode();
      const pushAvailable = Boolean(state.web && state.web.webPushApi);
      if (!pushAvailable) {
        target.textContent = "Background call notifications are not supported in this browser context. Calls remain available while NESS Voice is open.";
        return;
      }
      const context = getDeviceNotificationContext();
      target.textContent = installed
        ? "Installed web app. Background calls use permission for the NESS SUITE website, managed by " + context.browser + ". If Android shows the alert sender as " + context.browser + " plus the website address, use that browser’s site settings; use NESS SUITE app settings only when the sender is NESS SUITE."
        : "Browser session. Background calls use the NESS SUITE website permission and push connection; the browser and device control sound, vibration and interruption.";
    }).catch(() => {
      const context = getDeviceNotificationContext();
      target.textContent = isStandaloneDisplayMode()
        ? "Installed web app. " + context.browser + " manages permission for NESS SUITE website notifications. Check the sender name on a test alert before changing device app settings."
        : "Browser session. The browser manages permission for NESS SUITE website notifications; device settings control their presentation.";
    });
  }

  function setupUi() {
    initializeDisclosurePreferences();
    initializeVoiceViews();
    $("share-identity").addEventListener("click", shareIdentity);
    $("contacts-add-contact").addEventListener("click", focusContactCode);
    $("contact-scan-qr").addEventListener("click", () => openContactQrScanner().catch(error => {
      setContactQrScannerStatus(error && error.message ? error.message : "The QR scanner could not be opened.", "error");
    }));
    $("close-contact-qr-scanner").addEventListener("click", closeContactQrScanner);
    $("close-contact-qr-scanner-secondary").addEventListener("click", closeContactQrScanner);
    $("retry-contact-qr-camera").addEventListener("click", () => {
      startContactQrCamera().catch(error => setContactQrScannerStatus(cameraFailureMessage(error), "error"));
    });
    $("use-contact-code-instead").addEventListener("click", () => {
      closeContactQrScanner();
      focusContactCode();
    });
    $("contact-qr-scanner-dialog").addEventListener("close", () => {
      stopContactQrCamera();
      contactQrDetector = null;
      $("contact-scan-qr").focus({ preventScroll: true });
    });
    $("contact-qr-scanner-dialog").addEventListener("cancel", () => {
      stopContactQrCamera();
      contactQrDetector = null;
    });
    $("contact-qr-scanner-dialog").addEventListener("click", event => {
      if (event.target === $("contact-qr-scanner-dialog")) closeContactQrScanner();
    });
    $("choose-contact-qr-image").addEventListener("click", () => {
      stopContactQrCamera();
      setContactQrScannerStatus("Choose an existing QR image from your files. It is decoded locally and is not uploaded.", "info");
      $("contact-qr-image").click();
    });
    $("contact-qr-image").addEventListener("change", event => {
      const file = event.target.files && event.target.files[0];
      decodeContactQrImage(file).catch(error => setContactQrScannerStatus(error.message || "The QR image could not be read.", "error"));
      event.target.value = "";
    });
    $("contacts-share-identity").addEventListener("click", () => shareIdentity().catch(err => toast(err.message, "error")));
    $("copy-identity-invite").addEventListener("click", () => copyIdentityInvite().catch(err => toast(err.message, "error")));
    $("download-identity-qr").addEventListener("click", () => downloadIdentityQr().catch(err => toast(err.message, "error")));
    $("identity-share-copy-code").addEventListener("click", () => copyIdentityCode().catch(err => toast(err.message, "error")));
    $("close-identity-share").addEventListener("click", () => $("identity-share-dialog").close());
    $("identity-share-dialog").addEventListener("click", event => {
      if (event.target === $("identity-share-dialog")) $("identity-share-dialog").close();
    });
    $("contacts-page-prev").addEventListener("click", () => { contactsPage = Math.max(1, contactsPage - 1); renderContacts(); $("contacts-page-prev").focus(); });
    $("contacts-page-next").addEventListener("click", () => { contactsPage += 1; renderContacts(); $("contacts-page-next").focus(); });
    $("history-page-older").addEventListener("click", loadOlderCallHistory);
    $("history-page-newer").addEventListener("click", loadNewerCallHistory);
    $("copy-identity-code").addEventListener("click", copyIdentityCode);
    $("protect-storage").addEventListener("click", requestStorageProtection);
    $("refresh-call-history").addEventListener("click", refreshCallHistory);
    $("history-disclosure").addEventListener("toggle", () => { if ($("history-disclosure").open) refreshCallHistory(); });
    $("call-history-list").addEventListener("click", event => {
      const button = event.target.closest("[data-delete-call-id]");
      if (!button || !$("call-history-list").contains(button)) return;
      openHistoryDeleteDialog(button.dataset.deleteCallId, button);
    });
    $("cancel-history-delete").addEventListener("click", closeHistoryDeleteDialog);
    $("confirm-history-delete").addEventListener("click", () => deleteCallHistoryItem().catch(err => toast(err.message, "error")));
    $("call-history-delete-dialog").addEventListener("cancel", () => { historyDeleteTarget = null; historyDeleteReturnFocus = null; });
    $("toggle-identity-code").addEventListener("click", () => {
      const area = $("share-area");
      const toggle = $("toggle-identity-code");
      area.hidden = !area.hidden;
      toggle.setAttribute("aria-expanded", String(!area.hidden));
      toggle.textContent = area.hidden ? "View identity code" : "Hide identity code";
      if (!area.hidden) area.scrollIntoView({ behavior: "smooth", block: "nearest" });
    });
    $("contact-code").addEventListener("input", scheduleContactCodeCheck);
    $("contact-code").addEventListener("paste", () => setTimeout(scheduleContactCodeCheck, 0));
    $("import-contact").addEventListener("click", async () => {
      clearTimeout(contactValidationTimer);
      contactValidationSequence += 1;
      const button = $("import-contact");
      button.disabled = true;
      button.setAttribute("aria-busy", "true");
      button.textContent = "Reviewing identity…";
      try {
        const result = await importContactCode($("contact-code").value);
        if (result.kind === "self") {
          setContactImportStatus("notice", result.message, {
            label: "Copy my complete identity code",
            run: () => copyIdentityCode()
          });
          return;
        }
        if (result.kind === "duplicate") {
          setContactImportStatus("notice", result.message || "This identity is already saved in this profile.", {
            label: "Open saved contact",
            run: () => openContactDetails(result.walletId)
          });
          return;
        }
        if (result.kind === "cancelled") {
          setContactImportStatus("notice", "No changes made. The identity was not added.");
          return;
        }
        $("contact-code").value = "";
        $("contact-search").value = "";
        contactsViewFilter = "ready";
        const newContactIds = Object.keys(contacts).sort((left, right) => contactLabel(left, contacts[left]).localeCompare(contactLabel(right, contacts[right])));
        const newContactIndex = newContactIds.indexOf(result.walletId);
        contactsPage = newContactIndex >= 0 ? Math.floor(newContactIndex / CONTACTS_PAGE_SIZE) + 1 : 1;
        setVoiceView("contacts", { scroll: true });
        setContactImportStatus("success", result.name ? `${result.name} is now saved as a trusted contact in this profile.` : "Contact saved. You can add a private name in its details.");
        $("contact-preview-id").textContent = "—";
        $("contact-preview-fingerprint").textContent = "—";
        renderContacts();
        const newCard = Array.from($("contacts-list").querySelectorAll(".contact-card")).find(card => card.dataset.walletId === result.walletId);
        if (newCard) {
          newCard.classList.add("contact-card-new");
          newCard.scrollIntoView({ behavior: "smooth", block: "center" });
          setTimeout(() => newCard.classList.remove("contact-card-new"), 2400);
          const detailsButton = newCard.querySelector(".contact-details");
          if (detailsButton) detailsButton.focus({ preventScroll: true });
        }
      } catch (err) {
        setContactImportStatus("error", err.message);
      } finally {
        button.removeAttribute("aria-busy");
        button.textContent = "Review identity";
        if ($("contact-code").value.trim()) scheduleContactCodeCheck();
      }
    });
    $("contact-search").addEventListener("input", () => { contactsPage = 1; renderContacts(); });
    document.querySelectorAll("[data-contact-filter]").forEach(button => {
      button.addEventListener("click", () => {
        const requested = button.dataset.contactFilter;
        if (!["all", "ready", "review", "blocked"].includes(requested)) return;
        contactsViewFilter = requested;
        contactsPage = 1;
        renderContacts();
        button.focus();
      });
    });
    $("clear-contact-search").addEventListener("click", () => {
      $("contact-search").value = "";
      contactsPage = 1;
      renderContacts();
      $("contact-search").focus();
    });
    $("save-contact-details").addEventListener("click", () => saveContactDetails().catch(err => toast(err.message, "error")));
    $("copy-contact-fingerprint").addEventListener("click", () => copyActiveContactFingerprint().catch(err => toast(err.message, "error")));
    $("copy-contact-code").addEventListener("click", () => copyActiveContactIdentityCode().catch(err => toast(err.message, "error")));
    $("close-contact-code-copy-fallback").addEventListener("click", () => { $("contact-code-copy-fallback").hidden = true; $("copy-contact-code").focus(); });
    $("verify-contact-fingerprint").addEventListener("click", () => reconfirmActiveContact().catch(err => toast(err.message, "error")));
    $("call-contact-now").addEventListener("click", callActiveContact);
    $("toggle-contact-block").addEventListener("click", () => toggleActiveContactBlock().catch(err => toast(err.message, "error")));
    $("remove-contact").addEventListener("click", showRemoveContactConfirmation);
    $("cancel-remove-contact").addEventListener("click", () => { $("contact-remove-confirm").hidden = true; $("remove-contact").focus(); });
    $("confirm-remove-contact").addEventListener("click", () => confirmRemoveContact().catch(err => toast(err.message, "error")));

    $("start-call").addEventListener("click", startOutgoingCall);
    if ($("call-ip-masking")) {
      $("call-ip-masking").addEventListener("change", () => {
        const input = $("call-ip-masking");
        if (!input || !input.checked) return;
        const policy = config && config.ip_masking;
        const subscription = ipMaskingSubscriptionState && ipMaskingSubscriptionState.subscription;
        const active = Boolean(subscription && subscription.active);
        const relayReady = Boolean(policy && policy.available === true);
        if (active && relayReady) {
          input.setAttribute("aria-checked", "true");
          toast("IP privacy enabled for your next call.", "success");
          return;
        }
        input.checked = false;
        input.setAttribute("aria-checked", "false");
        if ((subscription && subscription.sales_available === true) || (policy && policy.sales_available === true)) {
          createIpMaskingSubscriptionIntent();
        } else {
          const status = $("ip-masking-subscription-status");
          if (status) status.textContent = !relayReady ? "Relay setup pending" : "Payment setup pending";
          toast(!relayReady ? "IP privacy relay is not deployed yet." : "IP privacy activation is not ready yet.", "notice");
        }
      });
    }
    if ($("ip-masking-subscribe")) {
      $("ip-masking-subscribe").addEventListener("click", () => createIpMaskingSubscriptionIntent());
    }
    $("refresh-wallet").addEventListener("click", () => refreshWallet().then(() => toast("Wallet balance refreshed.")).catch(err => toast(err.message, "error")));
    $("open-packages").addEventListener("click", () => {
      if (!setDisclosureOpen("packages-disclosure", true, { scroll: true, focusSummary: true })) return;
    });
    $("verify-payment").addEventListener("click", verifyPayment);
    $("copy-payment-address").addEventListener("click", async () => {
      const copied = await copyText($("payment-address-value").textContent);
      toast(copied ? "Payment address copied." : "Clipboard unavailable. Select the address and copy it manually.", copied ? "success" : "error");
    });
    document.querySelectorAll("[data-close-modal]").forEach(btn => btn.addEventListener("click", () => hideModal(btn.getAttribute("data-close-modal"))));
    document.querySelectorAll(".modal-backdrop").forEach(modal => modal.addEventListener("click", event => { if (event.target === modal && modal.id !== "installed-identity-gate") hideModal(modal.id); }));
    $("end-call").addEventListener("click", endCall);
    $("call-cancel-pending").addEventListener("click", cancelPendingCall);
    $("accept-incoming-modal").addEventListener("click", () => {
      if (!pendingIncomingCall) return;
      acceptIncoming(pendingIncomingCall.callId, pendingIncomingCall.callerId);
    });
    $("incoming-review-contact").addEventListener("click", () => {
      if (!pendingIncomingCall || !contacts[pendingIncomingCall.callerId]) return;
      const peerId = pendingIncomingCall.callerId;
      $("active-call-panel").hidden = true;
      hideCallModal(false);
      openContactDetails(peerId);
    });
    $("decline-incoming-modal").addEventListener("click", () => {
      if (!pendingIncomingCall) return;
      rejectIncoming(pendingIncomingCall.callId);
    });
    $("block-incoming-modal").addEventListener("click", async () => {
      if (!pendingIncomingCall) return;
      const callerId = pendingIncomingCall.callerId;
      const button = $("block-incoming-modal");
      button.disabled = true;
      try {
        await setBlocked(callerId, true);
      } catch (err) {
        button.disabled = false;
        toast(err.message || "Could not block this identity.", "error");
      }
    });
    document.addEventListener("keydown", event => {
      const overlay = $("call-modal-backdrop");
      if (!overlay || overlay.hidden) return;
      if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); return; }
      if (event.key !== "Tab") return;
      const panel = $("active-call-panel");
      const focusable = Array.from(panel.querySelectorAll('button:not([disabled]):not([hidden]), audio[controls], [href], input:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])'))
        .filter(node => !node.hidden && node.getClientRects().length > 0);
      if (!focusable.length) { event.preventDefault(); panel.focus(); return; }
      const first = focusable[0], last = focusable[focusable.length - 1];
      if (event.shiftKey && (document.activeElement === first || !panel.contains(document.activeElement))) { event.preventDefault(); last.focus(); }
      else if (!event.shiftKey && (document.activeElement === last || !panel.contains(document.activeElement))) { event.preventDefault(); first.focus(); }
    }, true);
    $("mute-call").addEventListener("click", () => {
      audioMuted = !audioMuted;
      if (localStream) localStream.getAudioTracks().forEach(track => { track.enabled = !audioMuted; });
      $("mute-call").setAttribute("aria-pressed", String(audioMuted));
      $("mute-call").setAttribute("aria-label", audioMuted ? "Unmute microphone" : "Mute microphone");
      $("mute-call").querySelector("small").textContent = audioMuted ? "Unmute" : "Mute";
      setVoiceIcon("mute-icon-use", audioMuted ? "mic-off" : "mic");
    });
    $("speaker-toggle").addEventListener("click", () => {
      const audio = $("remote-audio");
      audio.muted = !audio.muted;
      const muted = audio.muted;
      $("speaker-toggle").setAttribute("aria-pressed", String(muted));
      $("speaker-toggle").setAttribute("aria-label", muted ? "Unmute call audio" : "Mute call audio");
      $("speaker-toggle").setAttribute("title", muted ? "Unmute call audio" : "Mute call audio");
      $("speaker-toggle-label").textContent = muted ? "Unmute audio" : "Mute audio";
      setVoiceIcon("speaker-icon-use", muted ? "volume-muted" : "volume");
      if (!muted) audio.play().catch(() => toast("Tap the audio control again or check browser audio permissions.", "error"));
    });
    $("call-playback-volume").addEventListener("input", event => {
      const value = Math.max(0, Math.min(100, Number(event.target.value) || 0));
      $("remote-audio").volume = value / 100;
      $("call-playback-volume-value").textContent = `${value}%`;
      if (value > 0 && $("remote-audio").muted) {
        $("remote-audio").muted = false;
        $("speaker-toggle").setAttribute("aria-pressed", "false");
        $("speaker-toggle").setAttribute("aria-label", "Mute call audio");
        $("speaker-toggle").setAttribute("title", "Mute call audio");
        $("speaker-toggle-label").textContent = "Mute audio";
        setVoiceIcon("speaker-icon-use", "volume");
      }
    });
    $("audio-profile").addEventListener("change", applyAudioProfile);
    $("export-backup").addEventListener("click", openBackupExportDialog);
    $("restore-backup-file").addEventListener("change", handleRestoreBackupFile);
    $("installed-restore-file").addEventListener("change", handleRestoreBackupFile);
    $("confirm-backup").addEventListener("click", handleBackupConfirmation);
    $("backup-restore-confirm").addEventListener("change", () => {
      if (backupMode === "restore" && pendingRestorePayload) {
        $("confirm-backup").disabled = !$("backup-restore-confirm").checked;
      }
    });
  }
  async function deriveBackupKey(passphrase, salt, iterations) {
    const material = await crypto.subtle.importKey("raw", encoder.encode(passphrase), "PBKDF2", false, ["deriveKey"]);
    return crypto.subtle.deriveKey({ name: "PBKDF2", salt, iterations: iterations || BACKUP_ITERATIONS, hash: "SHA-256" }, material, { name: "AES-GCM", length: 256 }, false, ["encrypt", "decrypt"]);
  }
  function resetBackupFlow() {
    backupMode = "export";
    pendingRestoreFile = null;
    pendingRestorePayload = null;
    oldIdentityRecordForRestore = null;
    if ($("backup-passphrase")) $("backup-passphrase").value = "";
    if ($("backup-status")) { $("backup-status").hidden = true; $("backup-status").textContent = ""; }
    if ($("backup-replace-warning")) $("backup-replace-warning").hidden = true;
    if ($("backup-restore-confirm")) $("backup-restore-confirm").checked = false;
    if ($("confirm-backup")) $("confirm-backup").disabled = false;
  }
  function setBackupStatus(message, state) {
    const box = $("backup-status");
    box.hidden = !message;
    box.dataset.state = state || "notice";
    box.textContent = message || "";
  }
  function openBackupExportDialog() {
    resetBackupFlow();
    backupMode = "export";
    $("backup-title").textContent = "Create encrypted recovery backup";
    $("backup-description").textContent = "Your private identity key and local contact book are encrypted in this browser. The passphrase is never uploaded.";
    $("backup-passphrase-label").textContent = "Backup passphrase";
    $("backup-passphrase").placeholder = "At least 12 characters";
    $("backup-passphrase").autocomplete = "new-password";
    $("confirm-backup").textContent = "Create encrypted backup";
    showModal("backup-modal");
    $("backup-passphrase").focus();
  }
  function validateBackupEnvelope(fileObject) {
    if (!fileObject || fileObject.format !== "NESS-VOICE-RECOVERY" || ![1, 2].includes(fileObject.version)) {
      throw new Error("This is not a supported NESS Voice recovery file.");
    }
    if (fileObject.kdf !== "PBKDF2-SHA256") throw new Error("This recovery file uses an unsupported key-derivation method.");
    const iterations = Number(fileObject.iterations);
    if (!Number.isInteger(iterations) || iterations < 100000 || iterations > 1000000) {
      throw new Error("The recovery file has an unsupported security-work setting.");
    }
    const salt = unb64url(fileObject.salt);
    const iv = unb64url(fileObject.iv);
    const ciphertext = unb64url(fileObject.ciphertext);
    if (salt.length !== 16 || iv.length !== 12 || ciphertext.length < 32 || ciphertext.length > MAX_BACKUP_BYTES) {
      throw new Error("The recovery file is incomplete or has invalid cryptographic parameters.");
    }
    return { iterations, salt, iv, ciphertext };
  }
  async function handleRestoreBackupFile(event) {
    if (currentCall) {
      event.target.value = "";
      toast("End the active call before restoring a different identity.", "error");
      return;
    }
    const file = event.target.files && event.target.files[0];
    event.target.value = "";
    if (!file) return;
    if (standaloneIdentityGateActive && !identity) {
      hideModal("installed-identity-gate", true);
      const shell = document.querySelector(".voice-shell");
      if (shell) shell.inert = false;
    }
    try {
      if (file.size > MAX_BACKUP_FILE_BYTES) throw new Error("The recovery file is larger than the supported limit.");
      const envelope = JSON.parse(await file.text());
      validateBackupEnvelope(envelope);
      resetBackupFlow();
      backupMode = "restore";
      pendingRestoreFile = envelope;
      $("backup-title").textContent = "Restore identity backup";
      $("backup-description").textContent = "Enter the passphrase used when this recovery file was created. Decryption and validation happen locally.";
      $("backup-passphrase-label").textContent = "Recovery passphrase";
      $("backup-passphrase").placeholder = "Enter the backup passphrase";
      $("backup-passphrase").autocomplete = "current-password";
      $("confirm-backup").textContent = "Decrypt and review";
      setBackupStatus("The recovery file is readable. Its identity and contact data will be checked after decryption.", "notice");
      showModal("backup-modal");
      $("backup-passphrase").focus();
    } catch (err) {
      toast(err.message || "Could not read the recovery file.", "error");
      if (standaloneIdentityGateActive && !identity) presentStandaloneIdentityGate();
    }
  }
  async function verifyRestoredContacts(rawContacts, restoredWalletId) {
    if (rawContacts == null) return [];
    if (!Array.isArray(rawContacts) || rawContacts.length > MAX_CONTACTS_PER_PROFILE) {
      throw new Error(`The recovery file contains an invalid contact list or exceeds the ${MAX_CONTACTS_PER_PROFILE}-contact limit.`);
    }
    const verified = [];
    const seen = new Set();
    for (const source of rawContacts) {
      if (!source || typeof source !== "object" || !source.public_jwk || typeof source.wallet_id !== "string") {
        throw new Error("A saved contact in the recovery file is malformed.");
      }
      if (source.private_jwk || source.private_key || source.seed || source.secret || Object.prototype.hasOwnProperty.call(source.public_jwk, "d")) {
        throw new Error("The recovery file contains private material in a contact record and was rejected.");
      }
      const publicJwk = canonicalJwk(source.public_jwk);
      const walletId = await calcWalletId(publicJwk);
      if (walletId !== source.wallet_id || walletId === restoredWalletId || seen.has(walletId)) {
        throw new Error("A saved contact has an invalid, duplicate or self-referencing identity.");
      }
      await crypto.subtle.importKey("jwk", publicJwk, { name: "ECDSA", namedCurve: "P-256" }, false, ["verify"]);
      const fingerprint = await calcFingerprint(publicJwk);
      if (source.fingerprint && source.fingerprint !== fingerprint) {
        throw new Error("A saved contact fingerprint does not match its public key.");
      }
      seen.add(walletId);
      verified.push({
        walletId,
        publicJwk,
        fingerprint,
        name: cleanContactName(source.name),
        note: cleanContactNote(source.note),
        addedAt: Number.isFinite(Number(source.added_at)) ? Number(source.added_at) : Date.now(),
        fingerprintConfirmedAt: Number.isFinite(Number(source.fingerprint_confirmed_at)) ? Number(source.fingerprint_confirmed_at) : 0
      });
    }
    return verified;
  }
  async function prepareRestorePayload(passphrase) {
    const envelope = pendingRestoreFile;
    const params = validateBackupEnvelope(envelope);
    const key = await deriveBackupKey(passphrase, params.salt, params.iterations);
    const clear = await crypto.subtle.decrypt({ name: "AES-GCM", iv: params.iv }, key, params.ciphertext);
    const payload = JSON.parse(decoder.decode(clear));
    if (!payload || ![1, 2].includes(payload.version) || payload.version !== envelope.version || typeof payload.wallet_id !== "string" || !payload.public_jwk || !payload.private_jwk) {
      throw new Error("The decrypted recovery data has an unsupported structure or version mismatch.");
    }
    if (payload.version === 2 && !Array.isArray(payload.contacts)) {
      throw new Error("This version-2 recovery file is missing its contact-book snapshot.");
    }
    const publicJwk = canonicalJwk(payload.public_jwk);
    const privateJwk = payload.private_jwk;
    if (!privateJwk || privateJwk.kty !== "EC" || privateJwk.crv !== "P-256" || typeof privateJwk.d !== "string" || privateJwk.x !== publicJwk.x || privateJwk.y !== publicJwk.y) {
      throw new Error("The recovery private key does not match its public identity.");
    }
    const walletId = await calcWalletId(publicJwk);
    if (walletId !== payload.wallet_id) throw new Error("Recovery identity checksum mismatch.");
    const privateKey = await importPrivateKey(privateJwk);
    const publicKey = await crypto.subtle.importKey("jwk", publicJwk, { name: "ECDSA", namedCurve: "P-256" }, false, ["verify"]);
    const challenge = { purpose: "NESS-VOICE-RECOVERY-KEYPAIR-CHECK-v1", nonce: randomToken(24) };
    const signature = await signObject(privateKey, challenge);
    const keyPairMatches = await crypto.subtle.verify({ name: "ECDSA", hash: "SHA-256" }, publicKey, unb64url(signature), encoder.encode(canonical(challenge)));
    if (!keyPairMatches) throw new Error("The recovery private key does not control the public identity in this file.");
    const restoredContacts = await verifyRestoredContacts(payload.contacts || [], walletId);
    const privateKeyEnvelope = await createLocalVault(privateJwk, walletId);
    return {
      walletId,
      publicJwk,
      privateKey,
      privateKeyEnvelope,
      createdAt: Number.isFinite(Date.parse(payload.created_at || "")) ? Date.parse(payload.created_at) : Date.now(),
      contacts: restoredContacts,
      contactSnapshotIncluded: payload.version >= 2 && Array.isArray(payload.contacts)
    };
  }
  async function saveRestoredState(record, contactRecords, replaceContactSnapshot, expectedPrimary) {
    return voiceIdentityStorage().applyRestore(idb, expectedPrimary, record, contactRecords, replaceContactSnapshot);
  }
  async function handleBackupConfirmation() {
    const button = $("confirm-backup");
    if (button.disabled) return;
    const passphrase = $("backup-passphrase").value;
    if (passphrase.length < 12) {
      setBackupStatus("Use a passphrase of at least 12 characters.", "error");
      $("backup-passphrase").focus();
      return;
    }
    button.disabled = true;
    try {
      if (backupMode === "export") {
        await exportBackup(passphrase);
      } else if (!pendingRestorePayload) {
        await prepareRestoreReview(passphrase);
      } else {
        if (!$("backup-restore-confirm").checked) throw new Error("Confirm the recovery summary before applying this backup.");
        await commitRestoredIdentity();
      }
    } catch (err) {
      const message = err && err.name === "OperationError" ? "The passphrase is incorrect or the recovery file is damaged." : (err.message || "The recovery operation failed.");
      setBackupStatus(message, "error");
      button.disabled = Boolean(pendingRestorePayload && !$("backup-restore-confirm").checked);
    } finally {
      if (backupMode === "export" && $("backup-modal").hidden) return;
      if (backupMode === "restore" && !pendingRestorePayload) button.disabled = false;
      else if (backupMode === "restore" && pendingRestorePayload) button.disabled = !$("backup-restore-confirm").checked;
    }
  }
  async function prepareRestoreReview(passphrase) {
    setBackupStatus("Decrypting and validating the identity, key pair and saved contacts…", "working");
    const restored = await prepareRestorePayload(passphrase);
    pendingRestorePayload = restored;
    oldIdentityRecordForRestore = await loadIdentity();
    const hasActiveIdentity = !!identity;
    const sameIdentity = hasActiveIdentity && restored.walletId === identity.walletId;
    const localCount = Object.keys(contacts || {}).length;
    const importedCount = restored.contacts.length;
    $("backup-replace-warning").hidden = false;
    $("backup-restore-confirm").checked = false;
    if (!hasActiveIdentity) {
      $("backup-review-title").textContent = "Restore this existing identity on this device?";
      $("backup-review-summary").textContent = `No local identity is currently stored in this installed app. The backup will restore its cryptographic identity and ${importedCount} saved contact(s). Existing server-side call-time credits remain attached to that identity; they are not copied from the backup.`;
      $("backup-review-confirm-label").textContent = "I understand that this backup restores the existing identity on this device.";
      $("confirm-backup").textContent = "Restore existing identity";
    } else if (sameIdentity) {
      $("backup-review-title").textContent = "Restore this identity and its contact book?";
      const contactText = restored.contactSnapshotIncluded
        ? `The current contact book (${localCount} contact(s)) will be replaced by the ${importedCount} contact(s) saved in this backup. Names and private notes from the backup will replace later local edits.`
        : "This older recovery format does not contain a contact-book snapshot. Existing local contacts for this identity will be kept.";
      $("backup-review-summary").textContent = `The backup matches the identity active in this profile. ${contactText} Server-side blocked identities and call-time credits will not be changed.`;
      $("backup-review-confirm-label").textContent = restored.contactSnapshotIncluded
        ? "I understand that this backup replaces the current local contact book."
        : "I understand this backup restores the identity but does not replace the contact book.";
      $("confirm-backup").textContent = "Restore identity and contacts";
    } else {
      $("backup-review-title").textContent = "Switch to the identity in this backup?";
      const contactText = restored.contactSnapshotIncluded
        ? `Its contact book will be replaced by the ${importedCount} contact(s) contained in this backup.`
        : "This older recovery format contains no contact-book snapshot; any contacts already stored for that identity will be kept.";
      $("backup-review-summary").textContent = `The active identity in this browser profile will be replaced. ${contactText} Existing call-time credits stay attached to the current identity and will not transfer. Back up the current identity before continuing.`;
      $("backup-review-confirm-label").textContent = "I have backed up the active identity and understand that its credits will not transfer.";
      $("confirm-backup").textContent = "Replace active identity";
    }
    $("confirm-backup").disabled = true;
    setBackupStatus(`Identity checksum and key-pair proof passed. ${importedCount} contact(s) in the recovery data passed validation.`, "success");
    $("backup-restore-confirm").focus();
  }
  async function exportBackup(passphrase) {
    const privateJwk = await decryptLocalPrivate(identity);
    const contactRecords = Object.values(contacts).map(contact => ({
      wallet_id: contact.walletId,
      public_jwk: canonicalJwk(contact.publicJwk),
      fingerprint: contact.fingerprint,
      name: cleanContactName(contact.name),
      note: cleanContactNote(contact.note),
      added_at: Number(contact.addedAt || 0),
      fingerprint_confirmed_at: Number(contact.fingerprintConfirmedAt || 0)
    }));
    const payload = {
      version: 2,
      wallet_id: identity.walletId,
      public_jwk: canonicalJwk(identity.publicJwk),
      private_jwk: privateJwk,
      contacts: contactRecords,
      created_at: new Date().toISOString()
    };
    const payloadBytes = encoder.encode(JSON.stringify(payload));
    if (payloadBytes.length > MAX_BACKUP_BYTES - 128 || contactRecords.length > MAX_CONTACTS_PER_BACKUP) {
      throw new Error(`This recovery backup exceeds the supported size or contact limit (${MAX_CONTACTS_PER_BACKUP} contacts). Remove unused contacts or create a smaller address book before exporting.`);
    }
    const salt = crypto.getRandomValues(new Uint8Array(16));
    const iv = crypto.getRandomValues(new Uint8Array(12));
    const key = await deriveBackupKey(passphrase, salt, BACKUP_ITERATIONS);
    const ciphertext = await crypto.subtle.encrypt({ name: "AES-GCM", iv }, key, payloadBytes);
    const file = { format: "NESS-VOICE-RECOVERY", version: 2, kdf: "PBKDF2-SHA256", iterations: BACKUP_ITERATIONS, salt: b64url(salt), iv: b64url(iv), ciphertext: b64url(ciphertext) };
    const blob = new Blob([JSON.stringify(file, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = `ness-voice-${identity.walletId}.recovery.json`;
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1500);
    hideModal("backup-modal");
    toast(`Encrypted recovery backup created with ${contactRecords.length} saved contact(s). Store the file safely.`);
  }
  async function commitRestoredIdentity() {
    const restored = pendingRestorePayload;
    if (!restored) throw new Error("Decrypt and review the recovery file first.");
    if (!$("backup-restore-confirm").checked) {
      throw new Error("Confirm the recovery summary before applying this backup.");
    }
    const previousIdentity = identity;
    const previousContacts = contacts || {};
    const previousBlockedIds = blockedIds || new Set();
    const previousDeviceId = deviceId;
    const previousRecord = oldIdentityRecordForRestore || await loadIdentity();
    const restoreOperationId = randomToken(24);
    const newRecord = {
      id: "primary",
      walletId: restored.walletId,
      publicJwk: restored.publicJwk,
      keyStorageVersion: 2,
      privateKeyEnvelope: restored.privateKeyEnvelope,
      deviceId: randomToken(24),
      createdAt: restored.createdAt,
      restoredAt: Date.now(),
      pendingRestoreId: restoreOperationId
    };
    setBackupStatus("Saving the restored identity and contact book…", "working");
    // Snapshot the previous primary and the target identity's existing contacts
    // inside the same IndexedDB transaction that applies the restore.
    const restoreSnapshot = await saveRestoredState(
      newRecord, restored.contacts, restored.contactSnapshotIncluded, previousRecord
    );
    identity = {
      walletId: restored.walletId,
      publicJwk: restored.publicJwk,
      privateKey: restored.privateKey,
      privateKeyEnvelope: restored.privateKeyEnvelope,
      deviceId: newRecord.deviceId,
      pendingRestoreId: restoreOperationId
    };
    deviceId = newRecord.deviceId;
    // Never leave the previous identity's displayed balance beside a restored identity.
    hasWalletSnapshot = false;
    markWalletPreviewUnavailable();

    try {
      // Server registration is the commit barrier. It is idempotent by public identity.
      await registerIdentity();
    } catch (registrationError) {
      try {
        const rollback = await voiceIdentityStorage().rollbackRestore(
          idb, restoreSnapshot, restored.walletId, restoreOperationId
        );
        if (!rollback.rolledBack) {
          throw new Error("The restore was superseded by another identity change. Reload NESS Voice before continuing.");
        }
      } catch (rollbackError) {
        // Keep the persisted recovery marker. The next successful boot repeats
        // idempotent registration and finalizes the identity; never claim rollback.
        throw new Error(`Server registration failed and automatic rollback could not be completed. The restored identity remains encrypted in local storage; do not clear site data. Reload when connectivity is available. Details: ${rollbackError.message}`);
      }
      identity = previousIdentity;
      contacts = previousContacts;
      blockedIds = previousBlockedIds;
      deviceId = previousDeviceId;
      renderContacts();
      hasWalletSnapshot = false;
      if (previousIdentity) {
        try {
          await registerIdentity();
          await refreshWallet();
        } catch (_) { markWalletPreviewUnavailable(); }
      } else {
        markWalletPreviewUnavailable();
      }
      throw registrationError;
    }

    // After successful server registration, secondary refresh failures must not
    // roll back a valid local identity or discard the restored key material.
    await finalizePendingIdentityRestore();
    try {
      await loadContacts();
    } catch (contactsError) {
      console.warn("Restored identity is active, but remote block-state refresh failed:", contactsError.message);
      blockedIds = new Set();
      await loadContactsFromLocal().catch(() => {});
      toast("Identity restored. Contact data is available locally, but remote block status could not be refreshed. Retry before relying on the block list.", "error");
    }
    try {
      await refreshWallet();
    } catch (walletError) {
      console.warn("Voice wallet is temporarily unavailable after identity restore:", walletError.message);
      markWalletPreviewUnavailable();
    }
    $("my-fingerprint").textContent = await calcFingerprint(identity.publicJwk);
    $("identity-code").value = buildPublicIdentityCode();
    $("identity-status").textContent = "Active in this profile";
    hideModal("backup-modal");
    if (previousIdentity) publishCrossTabEvent(previousIdentity.walletId === restored.walletId ? "contacts_changed" : "identity_changed");
    else publishCrossTabEvent("identity_changed");
    toast("Identity restored. Its call-time balance remains attached to this cryptographic identity.", "success");
    completeStandaloneIdentityGate();
  }
  async function bootstrap() {
    try { localStorage.removeItem("ness_voice_call_ready_screen_lock_v1"); } catch (_) {}
    setupUi();
    // Resolve the native/web boundary before identity initialization. Native
    // WebViews have an isolated IndexedDB store; detecting them only after
    // initializeIdentity() would risk silently creating a second identity.
    const platformBridge = window.NessPlatformBridge;
    if (platformBridge && typeof platformBridge.initialize === "function") {
      try { await platformBridge.initialize(); }
      catch (error) { console.warn("Platform runtime negotiation failed; retaining the web-safe path:", error && error.message); }
    }
    setupPlatformBridgeStatus();
    setupCallAudioControls();
    try {
      // Critical: all identity/contact persistence helpers depend on this connection.
      // The previous build defined openDb() but never assigned its result to `idb`.
      idb = await openDb();
      await loadConfig();
      await initializeIdentity();
      // Conference API readiness includes the per-tab session identifier. Create
      // it before announcing identity readiness; cross-tab leader election can
      // still start later, after push/device controls have been configured.
      ensureTabInstanceId();
      window.dispatchEvent(new Event("ness-voice-identity-ready"));
      await refreshIpMaskingSubscriptionStatus();
      if (pendingNativeCallAction && pendingNativeCallAction.action === "open") pendingNativeCallAction = null;
      await setupNativeDeviceControls();
      await setupPushControls();
      startCrossTabSync();
      await refreshStorageProtectionStatus();
      const ice = await postSigned("/api/voip/ice", {});
      config.ice_servers = ice.ice_servers || [];
      await loadContacts();
      if (pendingIdentityInviteCode) {
        const inviteCode = pendingIdentityInviteCode;
        pendingIdentityInviteCode = null;
        $("contact-code").value = inviteCode;
        setVoiceView("contacts", { scroll: true });
        await validateContactCode();
        $("contact-code").focus({ preventScroll: true });
        toast("Identity invitation loaded. Review it and verify the fingerprint through a separate trusted channel before saving.", "success");
      }
      try {
        await refreshWallet();
      } catch (walletError) {
        // A balance outage must not disable free incoming calls or identity features.
        console.warn("Voice wallet is temporarily unavailable:", walletError.message);
      }
      // startCrossTabSync already elects one visible tab; only that tab runs recovery.
      document.addEventListener("visibilitychange", () => {
        if (document.hidden) {
          // Camera capture is a foreground-only interaction: revoke it immediately
          // when the page/app is backgrounded, independently of WebRTC call state.
          closeContactQrScanner();
          if (tabIsLeader) publishPresence("away");
          stopIncomingPolling("Page is in the background. Push notifications may alert this device if enabled; delivery is not guaranteed.");
          releaseTabLeadership({ offline: false });
        } else {
          startTabLeadership();
          if (pendingIncomingCall) startIncomingForegroundPresence(pendingIncomingCall).catch(() => {});
          refreshWallet().catch(() => {});
          refreshContactPresence();
        }
      });
    } catch (err) {
      $("service-state").textContent = "Secure setup unavailable";
      $("service-detail").textContent = err.message;
      $("identity-status").textContent = "Unavailable";
      $("service-orb").classList.remove("ready");
      $("start-call").disabled = true;
      $("refresh-wallet").disabled = true;
      toast(err.message, "error");
    }
  }
  window.addEventListener("pagehide", stopContactQrCamera);
  document.addEventListener("DOMContentLoaded", bootstrap);
})();
