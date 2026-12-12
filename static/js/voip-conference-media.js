/* NESS Voice group media client.
 *
 * Security contract:
 * - No CDN or remote executable code; the exact SDK bundle is local.
 * - A room is joined with a NESS bootstrap JWT carrying no media permissions.
 * - NESS /media/authorize must confirm the connected opaque identity before
 *   any microphone action is offered.
 * - Microphone capture is always an explicit user action and starts muted.
 * - The browser-installed PWA uses standard browser media APIs on every OS.
 * - A separately maintained trusted Android WebView host may opt into an
 *   additional foreground media lease; that legacy adapter is never required
 *   by, or used as a gate for, the browser-installed PWA.
 */
(() => {
  "use strict";

  const state = {
    room: null,
    conferenceId: null,
    generation: null,
    connecting: false,
    connected: false,
    canPublish: false,
    canSubscribe: false,
    microphoneEnabled: false,
    audioPlaybackReady: false,
    nativeLease: false,
    nativeStartRequested: false,
    manualDisconnect: false,
    reconnectPending: false,
    audioNodes: new Map(),
    status: "idle",
    mediaAvailable: false,
    allowedPublishSources: [],
  };

  const $ = (id) => document.getElementById(id);
  const MEDIA_GATE_MESSAGE = "Group audio is temporarily unavailable. Please try again later.";

  function userFacingMediaError(error, fallback = "We couldn't connect to group audio. Please try again.") {
    const message = String(error && error.message || error || "");
    const normalized = message.toLowerCase();
    if (normalized.includes("microphone") && (normalized.includes("permission") || normalized.includes("denied") || normalized.includes("capture"))) {
      return "Allow microphone access in your browser settings, then try again.";
    }
    if (normalized.includes("secure https") || normalized.includes("secure browser context")) {
      return "Open NESS Voice using a secure connection to use group audio.";
    }
    if (normalized.includes("does not expose") || normalized.includes("not supported") || normalized.includes("webrtc")) {
      return "This browser doesn't support the audio features needed for group calls. Update your browser and try again.";
    }
    if (/sfu|livekit|release|permission contract|authorization|media gate|token revocation|digest|server image|bootstrap jwt/i.test(message)) {
      return MEDIA_GATE_MESSAGE;
    }
    return fallback;
  }

  function setStatus(message, kind = "info") {
    state.status = String(message || "");
    const node = $("conference-media-status");
    if (node) {
      node.textContent = state.status;
      node.dataset.state = kind;
    }
    renderControls();
  }

  function isNativeShell() {
    return Boolean(window.NessSuiteNativeBridge &&
      window.NessSuiteNativeBridge.platform === "android");
  }

  function api() {
    const bridge = window.NessVoiceConferenceApi;
    if (!bridge || typeof bridge.ready !== "function" || !bridge.ready()) {
      throw new Error("NESS identity session is not ready.");
    }
    return bridge;
  }

  function post(path, payload = {}) {
    return api().post(path, payload, { timeoutMs: 12000 });
  }

  function conferencePath(conferenceId, suffix) {
    return `/api/voip/conferences/${encodeURIComponent(conferenceId)}/media/${suffix}`;
  }

  function sdk() {
    const value = window.LivekitClient;
    if (!value || typeof value.Room !== "function" || !value.RoomEvent || !value.Track) {
      throw new Error(MEDIA_GATE_MESSAGE);
    }
    if (window.isSecureContext !== true) {
      throw new Error("NESS Voice group audio requires a secure HTTPS browser context.");
    }
    if (!window.RTCPeerConnection || !navigator.mediaDevices ||
        typeof navigator.mediaDevices.getUserMedia !== "function") {
      throw new Error("This browser does not support the audio features needed for group calls.");
    }
    return value;
  }

  function normalizedSources(value) {
    if (!Array.isArray(value)) return null;
    return value.map((source) => String(source).trim().toLowerCase()).sort();
  }

  function expectedPublishSources(canPublish) {
    return canPublish ? ["microphone"] : [];
  }

  function permissionSnapshotIsSafe(permissions, expectedCanPublish = state.canPublish) {
    if (!permissions || permissions.canSubscribe !== true ||
        permissions.canPublishData !== false ||
        permissions.canPublish !== Boolean(expectedCanPublish)) return false;
    const sources = normalizedSources(permissions.canPublishSources);
    const expected = expectedPublishSources(Boolean(expectedCanPublish));
    return Boolean(sources && sources.length === expected.length &&
      sources.every((source, index) => source === expected[index]));
  }

  async function waitForLocalPermissions(room, canPublish) {
    const deadline = Date.now() + 2500;
    while (Date.now() <= deadline) {
      if (state.room !== room) throw new Error("Media room changed during permission reconciliation.");
      const permissions = room.localParticipant?.permissions || {};
      if (permissionSnapshotIsSafe(permissions, canPublish)) return permissions;
      await new Promise((resolve) => window.setTimeout(resolve, 50));
    }
    throw new Error("LiveKit did not apply the exact NESS voice-only permissions before the authorization deadline.");
  }

  function subscribeRemoteAudioPublication(room, LK, publication, participant) {
    if (state.room !== room || !state.canSubscribe || !publication) return false;
    const audioKind = LK.Track.Kind && LK.Track.Kind.Audio ? LK.Track.Kind.Audio : "audio";
    if (publication.kind !== audioKind) return false;
    if (publication.isSubscribed === true || publication.isDesired === true) return true;
    if (typeof publication.setSubscribed !== "function") {
      setStatus(MEDIA_GATE_MESSAGE, "error");
      disconnect({ manual: false, reason: "audio_subscription_api_missing" }).catch(() => {});
      return false;
    }
    try {
      publication.setSubscribed(true);
      return true;
    } catch (_) {
      setStatus("We couldn't connect to one of the participants. Please reconnect to the room.", "error");
      disconnect({ manual: false, reason: "audio_subscription_rejected" }).catch(() => {});
      return false;
    }
  }

  function subscribeExistingRemoteAudio(room, LK) {
    if (!room || !room.remoteParticipants || typeof room.remoteParticipants.values !== "function") return;
    for (const participant of room.remoteParticipants.values()) {
      const publications = participant?.trackPublications;
      if (!publications || typeof publications.values !== "function") continue;
      for (const publication of publications.values()) {
        subscribeRemoteAudioPublication(room, LK, publication, participant);
      }
    }
  }

  function renderControls() {
    const connect = $("conference-media-connect");
    const mic = $("conference-media-microphone");
    const disconnect = $("conference-media-disconnect");
    const speaker = $("conference-media-speaker");
    if (!connect || !mic || !disconnect || !speaker) return;
    const live = Boolean(window.NessVoiceConferenceActiveId || state.conferenceId);
    const available = Boolean(state.mediaAvailable);
    connect.hidden = state.connected;
    connect.disabled = !available || state.connecting || state.connected;
    mic.hidden = !state.connected;
    mic.disabled = !state.connected || (!state.canPublish && !state.microphoneEnabled);
    mic.textContent = state.microphoneEnabled ? "Turn microphone off" : "Turn microphone on";
    disconnect.hidden = !state.connected && !state.connecting;
    speaker.hidden = !state.connected;
    speaker.disabled = !state.connected || state.audioPlaybackReady;
    speaker.textContent = state.audioPlaybackReady ? "Speaker audio enabled" : "Enable speaker audio";
    if (!live) {
      connect.disabled = true;
      mic.disabled = true;
    }
  }

  function detachTrack(track) {
    if (!track) return;
    try {
      const attached = track.detach();
      for (const node of (Array.isArray(attached) ? attached : [attached])) {
        if (node && node.parentNode) node.parentNode.removeChild(node);
      }
    } catch (_) {}
    for (const [sid, node] of state.audioNodes.entries()) {
      if (node && node.dataset && node.dataset.trackSid === String(track.sid || "")) {
        if (node.parentNode) node.parentNode.removeChild(node);
        state.audioNodes.delete(sid);
      }
    }
  }

  function attachRemoteAudio(track, participant) {
    const LK = sdk();
    const audioKind = LK.Track.Kind && LK.Track.Kind.Audio ? LK.Track.Kind.Audio : "audio";
    if (!track || track.kind !== audioKind) return;
    const container = $("conference-remote-audio");
    if (!container) return;
    const key = String(track.sid || `${participant?.identity || "participant"}-${Date.now()}`);
    if (state.audioNodes.has(key)) return;
    const audio = document.createElement("audio");
    audio.autoplay = true;
    audio.playsInline = true;
    audio.setAttribute("aria-label", "NESS Voice conference participant audio");
    audio.dataset.trackSid = key;
    audio.dataset.participant = String(participant?.identity || "remote");
    track.attach(audio);
    container.appendChild(audio);
    state.audioNodes.set(key, audio);
    // Autoplay may still be denied by OS policy. The connect button is a user
    // gesture; call startAudio during connect as well, but do not hide failures.
    if (audio.play) audio.play().then(() => {
      if (state.room && state.room.canPlaybackAudio !== false) state.audioPlaybackReady = true;
      renderControls();
    }).catch(() => {
      state.audioPlaybackReady = false;
      setStatus("Audio is connected. Use Enable speaker audio to allow playback on this device.", "warning");
    });
  }

  function clearRemoteAudio() {
    for (const node of state.audioNodes.values()) {
      try { node.pause(); node.srcObject = null; } catch (_) {}
      if (node.parentNode) node.parentNode.removeChild(node);
    }
    state.audioNodes.clear();
    state.audioPlaybackReady = false;
    const container = $("conference-remote-audio");
    if (container) container.replaceChildren();
  }

  async function stopNativeLease(reason = "ended") {
    if (!state.nativeLease && !state.nativeStartRequested) return;
    state.nativeLease = false;
    state.nativeStartRequested = false;
    const host = window.NessSuiteNativeBridge;
    if (host && typeof host.stopConferenceMediaSession === "function" && state.conferenceId) {
      try { await host.stopConferenceMediaSession({ conferenceId: state.conferenceId, reason }); } catch (_) {}
    }
  }

  async function forceMicrophoneOff(reason = "permission_revoked") {
    if (state.room && state.microphoneEnabled) {
      try { await state.room.localParticipant.setMicrophoneEnabled(false); } catch (_) {}
    }
    state.microphoneEnabled = false;
    await stopNativeLease(reason);
    renderControls();
  }

  async function startNativeLease(conferenceId) {
    const host = window.NessSuiteNativeBridge;
    if (!host || typeof host.startConferenceMediaSession !== "function" ||
        typeof host.renewConferenceMediaSession !== "function") {
      throw new Error("Android foreground microphone service is not installed in this build.");
    }

    // Trigger the OS/WebView permission flow while the Activity is visible,
    // then release this probe before starting the native foreground service.
    // The actual LiveKit publishing track is not created until that service
    // confirms its active state.
    const probe = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
    if (!probe || typeof probe.getTracks !== "function") {
      throw new Error("Android microphone permission probe returned an invalid stream.");
    }
    for (const track of probe.getTracks()) {
      try { track.stop(); } catch (_) {}
    }

    const started = await host.startConferenceMediaSession({ conferenceId });
    if (!started || started.success !== true || started.state !== "start_requested") {
      throw new Error("Android refused to start the foreground microphone service.");
    }
    state.nativeStartRequested = true;
    let confirmed = false;
    for (let attempt = 0; attempt < 5; attempt += 1) {
      await new Promise((resolve) => window.setTimeout(resolve, 200));
      try {
        const active = await host.renewConferenceMediaSession({ conferenceId });
        if (active && active.success === true && active.state === "active") {
          confirmed = true;
          break;
        }
      } catch (_) {}
    }
    if (!confirmed) throw new Error("Android foreground microphone service did not confirm its active state.");
    state.nativeLease = true;
    state.nativeStartRequested = false;
  }

  function bindRoomEvents(room, LK) {
    room.on(LK.RoomEvent.TrackPublished, (publication, participant) => {
      // No room-wide auto-subscription: only audio tracks are requested, and only
      // after NESS has granted the participant receive permission.
      subscribeRemoteAudioPublication(room, LK, publication, participant);
    });
    room.on(LK.RoomEvent.TrackSubscriptionFailed, (trackSid) => {
      setStatus("A participant's audio could not be connected. Try reconnecting to the room.", "warning");
    });
    room.on(LK.RoomEvent.TrackSubscribed, (track, publication, participant) => {
      try { attachRemoteAudio(track, participant); }
      catch (_) { setStatus("A participant's audio could not be played on this device.", "error"); }
    });
    room.on(LK.RoomEvent.TrackUnsubscribed, (track) => detachTrack(track));
    room.on(LK.RoomEvent.ParticipantDisconnected, (participant) => {
      for (const [sid, node] of state.audioNodes.entries()) {
        if (node.dataset.participant === String(participant?.identity || "")) {
          try { node.pause(); node.srcObject = null; } catch (_) {}
          if (node.parentNode) node.parentNode.removeChild(node);
          state.audioNodes.delete(sid);
        }
      }
    });
    room.on(LK.RoomEvent.ParticipantPermissionsChanged, (_previous, participant) => {
      if (participant && participant.identity === room.localParticipant.identity) {
        const permissions = participant.permissions || {};
        const publishNow = permissions.canPublish === true;
        if (!permissionSnapshotIsSafe(permissions, publishNow)) {
          setStatus(MEDIA_GATE_MESSAGE, "error");
          disconnect({ manual: false, reason: "permission_snapshot_unsafe" }).catch(() => {});
          return;
        }
        const wasSubscribed = state.canSubscribe;
        state.canPublish = publishNow;
        state.canSubscribe = true;
        state.allowedPublishSources = expectedPublishSources(publishNow);
        if (!state.canPublish) forceMicrophoneOff("permission_revoked").catch(() => {});
        if (!wasSubscribed && state.canSubscribe) subscribeExistingRemoteAudio(room, LK);
        renderControls();
      }
    });
    room.on(LK.RoomEvent.Reconnecting, () => setStatus("Reconnecting…", "warning"));
    room.on(LK.RoomEvent.Reconnected, () => setStatus("Connection restored. Your microphone is still off.", "success"));
    room.on(LK.RoomEvent.AudioPlaybackStatusChanged, () => {
      state.audioPlaybackReady = room.canPlaybackAudio !== false;
      if (!state.audioPlaybackReady) setStatus("Audio is connected. Tap Enable speaker audio to hear the room.", "warning");
      renderControls();
    });
    room.on(LK.RoomEvent.Disconnected, () => {
      if (state.room !== room) return;
      state.room = null;
      state.connected = false;
      state.canPublish = false;
      state.canSubscribe = false;
      state.allowedPublishSources = [];
      state.microphoneEnabled = false;
      state.reconnectPending = !state.manualDisconnect;
      stopNativeLease("ended").catch(() => {});
      clearRemoteAudio();
      setStatus(state.manualDisconnect ? "Audio disconnected." : "Your audio connection ended. Reconnect to continue.",
        state.manualDisconnect ? "info" : "warning");
    });
  }

  async function authorizeCurrentMember(conferenceId) {
    const result = await post(conferencePath(conferenceId, "authorize"), {});
    if (!result || result.success !== true || result.authorized !== true || !result.permissions) {
      throw new Error(result?.error || result?.error_code || "NESS did not authorize this media session.");
    }
    const canPublish = result.permissions.can_publish === true;
    const responseSources = normalizedSources(result.permissions.can_publish_sources);
    const expectedSources = expectedPublishSources(canPublish);
    if (result.permissions.can_subscribe !== true || result.permissions.can_publish_data !== false ||
        !responseSources || responseSources.length !== expectedSources.length ||
        !responseSources.every((source, index) => source === expectedSources[index])) {
      throw new Error("NESS media permission contract is not strictly audio-only. Media remains disconnected.");
    }
    state.canPublish = canPublish;
    state.canSubscribe = true;
    state.allowedPublishSources = expectedSources;
    if (state.room) await waitForLocalPermissions(state.room, canPublish);
    return result.permissions;
  }

  async function connect(conferenceId, options = {}) {
    const id = String(conferenceId || "");
    if (!/^[A-Za-z0-9_-]{20,64}$/.test(id)) throw new Error("Invalid NESS conference identifier.");
    if (state.connecting) return false;
    if (state.connected && state.conferenceId === id) return true;
    state.connecting = true;
    state.manualDisconnect = false;
    state.conferenceId = id;
    renderControls();
    setStatus("Connecting to your group…", "info");
    let room = null;
    try {
      const LK = sdk();
      const credentials = await post(conferencePath(id, "token"), {});
      if (!credentials || credentials.success !== true || credentials.provider !== "livekit" ||
          typeof credentials.url !== "string" || !credentials.url.startsWith("wss://") ||
          typeof credentials.token !== "string" || credentials.token.length < 32 ||
          typeof credentials.room !== "string" || !credentials.room.startsWith("nessc_") ||
          typeof credentials.identity !== "string" || !credentials.identity.startsWith("nessp_")) {
        throw new Error(credentials?.error || credentials?.error_code || MEDIA_GATE_MESSAGE);
      }
      const expectedGeneration = Number(options.mediaGeneration || credentials.media_generation || 0);
      if (expectedGeneration && Number(credentials.media_generation) !== expectedGeneration) {
        throw new Error("The conference media epoch changed during connection. Refresh room state and retry.");
      }
      // Explicit voice-only room. The NESS bootstrap token has no publish,
      // subscribe, data-channel or metadata-edit rights at this point.
      room = new LK.Room({
        adaptiveStream: false,
        dynacast: false,
        stopLocalTrackOnUnpublish: true,
      });
      bindRoomEvents(room, LK);
      // Start without subscribing to any publication. NESS authorizes this exact
      // participant first, then the client explicitly subscribes to audio only.
      await room.connect(credentials.url, credentials.token, { autoSubscribe: false, maxRetries: 1 });
      state.room = room;
      state.generation = Number(credentials.media_generation || expectedGeneration || 1);
      await authorizeCurrentMember(id);
      subscribeExistingRemoteAudio(room, LK);
      if (typeof room.startAudio === "function") {
        try {
          await room.startAudio();
          state.audioPlaybackReady = room.canPlaybackAudio !== false;
        } catch (_) { state.audioPlaybackReady = false; }
      }
      state.connected = true;
      state.reconnectPending = false;
      state.manualDisconnect = false;
      state.microphoneEnabled = false;
      state.mediaAvailable = true;
      setStatus(state.canPublish
        ? "Connected. Microphone is OFF until you explicitly enable it."
        : "Connected as a listener. Your microphone is off.", "success");
      renderControls();
      return true;
    } catch (error) {
      if (room) {
        try { await room.disconnect(); } catch (_) {}
      }
      state.room = null;
      state.connected = false;
      state.canPublish = false;
      state.canSubscribe = false;
      state.allowedPublishSources = [];
      state.microphoneEnabled = false;
      state.audioPlaybackReady = false;
      state.reconnectPending = Boolean(options.reconnect);
      await stopNativeLease("media_setup_failed");
      setStatus(userFacingMediaError(error, "We couldn't connect to group audio. Your microphone is still off. Please try again."), "error");
      throw error;
    } finally {
      state.connecting = false;
      renderControls();
    }
  }

  async function disconnect(options = {}) {
    const manual = options.manual !== false;
    state.manualDisconnect = manual;
    if (manual) state.reconnectPending = false;
    await forceMicrophoneOff(options.reason || "ended");
    const room = state.room;
    state.room = null;
    state.connected = false;
    state.canPublish = false;
    state.canSubscribe = false;
    state.allowedPublishSources = [];
    state.microphoneEnabled = false;
    state.audioPlaybackReady = false;
    if (room) {
      try { await room.disconnect(); } catch (_) {}
    }
    clearRemoteAudio();
    await stopNativeLease(options.reason || "ended");
    if (manual) setStatus("Audio disconnected. You are still in the room.", "info");
    renderControls();
  }

  async function suspendForAuthorityFailure(reason = "authority_unavailable") {
    state.mediaAvailable = false;
    state.reconnectPending = true;
    await disconnect({ manual: false, reason });
    // disconnect(manual:false) intentionally preserves the recovery intent.
    // A subsequent authoritative room-state response is the only way to resume.
    state.reconnectPending = true;
    setStatus("Your room connection changed. Audio has been disconnected; refresh the room and reconnect.", "warning");
    renderControls();
  }

  async function enableSpeakerAudio() {
    if (!state.room || !state.connected) throw new Error("Connect to conference audio first.");
    const room = state.room;
    const playback = [];
    try {
      // Invoke playback APIs synchronously in this click handler before the
      // first await, preserving transient user activation where required.
      if (typeof room.startAudio === "function") playback.push(Promise.resolve(room.startAudio()));
      for (const node of state.audioNodes.values()) {
        if (node && typeof node.play === "function") playback.push(Promise.resolve(node.play()));
      }
      await Promise.all(playback);
      if (state.room !== room || !state.connected) throw new Error("Media session changed while enabling speaker audio.");
      if (room.canPlaybackAudio === false) throw new Error("The browser has not enabled audio playback yet.");
      state.audioPlaybackReady = true;
      setStatus("You can hear the room. Your microphone is still off.", "success");
      renderControls();
      return true;
    } catch (error) {
      state.audioPlaybackReady = false;
      setStatus("Speaker playback is blocked. Allow audio playback and tap Enable speaker audio again.", "warning");
      renderControls();
      throw error;
    }
  }

  async function toggleMicrophone() {
    if (!state.room || !state.connected) throw new Error("Connect to conference audio first.");
    if (state.microphoneEnabled) {
      await forceMicrophoneOff("user_ended");
      setStatus("Microphone is OFF.", "success");
      return false;
    }
    // The server check happens at the exact user action, not from stale UI state.
    const permissions = await authorizeCurrentMember(state.conferenceId);
    if (permissions.can_publish !== true || !permissionSnapshotIsSafe(
      state.room.localParticipant.permissions || {}, true) ||
      state.allowedPublishSources.length !== 1 || state.allowedPublishSources[0] !== "microphone") {
      state.canPublish = false;
      renderControls();
      throw new Error("NESS has not granted the microphone-only speaker floor or the SFU permission snapshot is unsafe.");
    }
    if (!navigator.mediaDevices || typeof navigator.mediaDevices.getUserMedia !== "function") {
      throw new Error("Microphone capture is not available in this browser/WebView.");
    }
    try {
      // Android foreground lifetime must be confirmed before the microphone
      // publishing track is created or sent to the SFU.
      if (isNativeShell()) await startNativeLease(state.conferenceId);
      await state.room.localParticipant.setMicrophoneEnabled(true, {
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
      });
      state.microphoneEnabled = true;
      setStatus("Your microphone is on.", "success");
      return true;
    } catch (error) {
      try { await state.room.localParticipant.setMicrophoneEnabled(false); } catch (_) {}
      state.microphoneEnabled = false;
      await stopNativeLease("media_setup_failed");
      renderControls();
      throw error;
    }
  }

  async function renewNativeLease() {
    if (!state.nativeLease || !state.connected || !state.conferenceId || !isNativeShell()) return;
    const host = window.NessSuiteNativeBridge;
    if (!host || typeof host.renewConferenceMediaSession !== "function") {
      await forceMicrophoneOff("lease_lost");
      await disconnect({ manual: false, reason: "lease_lost" });
      return;
    }
    try {
      const renewed = await host.renewConferenceMediaSession({ conferenceId: state.conferenceId });
      if (!renewed || renewed.success !== true || renewed.state !== "active") throw new Error("lease renewal denied");
    } catch (_) {
      await forceMicrophoneOff("lease_lost");
      await disconnect({ manual: false, reason: "lease_lost" });
      setStatus("Your audio connection was interrupted. Your microphone has been turned off.", "error");
    }
  }

  async function onState(data) {
    const conf = data && data.conference ? data.conference : {};
    const member = data && data.member ? data.member : {};
    if (conf.conference_id) state.conferenceId = String(conf.conference_id);
    const generation = Number(conf.media_generation || 0);
    const resumable = Boolean(conf.state === "live" && member.member_state === "active" &&
      !data.archive_read_only);
    const available = Boolean(conf.media_available && resumable);
    const sameConference = Boolean(state.connected && state.conferenceId === conf.conference_id);
    const generationChanged = Boolean(sameConference && generation && state.generation &&
      generation !== state.generation);
    state.mediaAvailable = available;

    // A degraded / unavailable media plane is not a receive-only grace period.
    // Every client disconnects, so stale room transport cannot leak audio while
    // the server rotates credentials or reconciles a pending SFU operation.
    if (sameConference && (!available || generationChanged || !resumable)) {
      const shouldResume = resumable;
      await disconnect({ manual: false, reason: generationChanged ? "revoked" : "media_gate_closed" });
      state.reconnectPending = shouldResume;
      setStatus(generationChanged
        ? "Your room connection is being refreshed. Reconnecting…"
        : (shouldResume
          ? "Group audio is being restored. Your microphone is off; please wait before reconnecting."
          : "Your access to this room has ended. Use a valid invitation to join again."), "warning");
    } else if (sameConference && state.connected) {
      const speakerRole = ["owner", "moderator", "speaker"].includes(member.role);
      if (member.is_muted || !speakerRole) await forceMicrophoneOff("revoked");
    }

    // Reconnection is permitted only after NESS explicitly reports a live,
    // active membership and a ready media plane for the current generation.
    // The new session always starts receive-only with microphone OFF.
    if (!state.connected && !state.connecting && state.reconnectPending && available) {
      try { await connect(conf.conference_id, { reconnect: true, mediaGeneration: generation }); }
      catch (_) { state.reconnectPending = true; }
    }
    renderControls();
  }

  async function reset() {
    state.reconnectPending = false;
    await disconnect({ manual: true, reason: "user_ended" });
    state.conferenceId = null;
    state.generation = null;
    state.mediaAvailable = false;
    renderControls();
  }

  const controller = Object.freeze({
    connect,
    disconnect,
    suspendForAuthorityFailure,
    enableSpeakerAudio,
    toggleMicrophone,
    renewNativeLease,
    onState,
    reset,
    get state() {
      return Object.freeze({ connected: state.connected, connecting: state.connecting,
        canPublish: state.canPublish, canSubscribe: state.canSubscribe,
        allowedPublishSources: state.allowedPublishSources.slice(),
        microphoneEnabled: state.microphoneEnabled,
        audioPlaybackReady: state.audioPlaybackReady,
        generation: state.generation, status: state.status });
    },
    get mediaAvailable() { return state.mediaAvailable; },
  });
  window.NessVoiceConferenceMedia = controller;

  document.addEventListener("DOMContentLoaded", () => {
    const connectButton = $("conference-media-connect");
    const micButton = $("conference-media-microphone");
    const speakerButton = $("conference-media-speaker");
    const disconnectButton = $("conference-media-disconnect");
    if (connectButton) connectButton.addEventListener("click", async () => {
      const conferenceId = window.NessVoiceConferenceActiveId;
      const generation = Number(window.NessVoiceConferenceActiveGeneration || 0);
      if (!conferenceId) return;
      connectButton.disabled = true;
      try { await connect(conferenceId, { mediaGeneration: generation }); }
      catch (_) {}
      finally { renderControls(); }
    });
    if (micButton) micButton.addEventListener("click", async () => {
      micButton.disabled = true;
      try { await toggleMicrophone(); }
      catch (error) { setStatus(userFacingMediaError(error, "Your microphone could not be turned on. Check browser permissions and try again."), "error"); }
      finally { renderControls(); }
    });
    if (speakerButton) speakerButton.addEventListener("click", async () => {
      speakerButton.disabled = true;
      try { await enableSpeakerAudio(); }
      catch (error) { setStatus(userFacingMediaError(error, "Audio playback could not be started. Tap the speaker button and try again."), "warning"); }
      finally { renderControls(); }
    });
    if (disconnectButton) disconnectButton.addEventListener("click", () => {
      disconnect({ manual: true, reason: "user_ended" }).catch(() => {});
    });
    window.addEventListener("pagehide", () => {
      // Best-effort shutdown; Android's foreground lease independently expires
      // if the WebView process is frozen or killed before this promise settles.
      disconnect({ manual: false, reason: "lease_lost" }).catch(() => {});
    });
    renderControls();
  });
})();
