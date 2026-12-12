/* NESS Voice Groups workspace: conference control, owner subscription and gated PWA media. */
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const API = () => window.NessVoiceConferenceApi;
  const ACTIVE_KEY = "ness_voice_active_conference_v1";
  const POLL_MS = 5000;
  const HEARTBEAT_MS = 15000;
  const META_REFRESH_MS = 20000;
  const IDENTITY_WAIT_TIMEOUT_MS = 20000;
  const IDENTITY_POLL_MS = 250;
  let activeConferenceId = null;
  let activeState = null;
  let pollingTimer = null;
  let heartbeatTimer = null;
  let stateInFlight = false;
  let heartbeatInFlight = false;
  let roomList = [];
  let lastMetaRefresh = 0;
  let initialized = false;
  let currentInviteToken = "";
  let auditCursor = null;
  let auditHasMore = false;
  let auditLoading = false;
  let groupSubscriptionStatus = null;
  let groupSubscriptionIntent = null;
  let identityPollTimer = null;
  let identityWaitStartedAt = 0;

  function compactNch(value) {
    return window.NessPaymentCheckout
      ? window.NessPaymentCheckout.formatNchCompact(value)
      : String(value == null ? "—" : value).replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  }

  function exactNch(value) {
    return window.NessPaymentCheckout
      ? window.NessPaymentCheckout.formatNchExact(value)
      : String(value == null ? "—" : value).replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  }

  function setGroupAmount(value) {
    const raw = String(value == null ? "" : value).trim();
    const node = $("conference-subscription-amount");
    const copy = $("conference-subscription-copy-amount");
    if (!node) return;
    if (!/^\d+$/.test(raw) || /^0+$/.test(raw)) {
      node.textContent = "Exact NCH amount unavailable.";
      node.removeAttribute("data-amount-nch");
      if (copy) copy.disabled = true;
      return;
    }
    node.setAttribute("data-amount-nch", raw);
    node.textContent = `${exactNch(raw)} NCH`;
    if (copy) copy.disabled = false;
  }

  function status(message, kind = "info") {
    const node = $("conference-status");
    if (!node) return;
    node.textContent = String(message || "");
    node.dataset.state = kind;
  }

  function userFacingError(error, fallback = "This action could not be completed. Please try again.") {
    const message = String(error && error.message || error || "").trim();
    const code = String(error && (error.code || error.error_code) || "").toUpperCase();
    const httpStatus = Number(error && (error.status || error.status_code) || 0);
    if (code === "GROUP_MEDIA_NOT_READY" || code.includes("MEDIA_NOT_READY") ||
        httpStatus >= 500 ||
        /sfu|livekit|xbts|order.?book|market quote|media release|revocation|server image|sdk digest|permission contract|database|sqlite|traceback|persistent operation storage|storage backend|provider|websocket|transport negotiation|ice candidate|jwt|media epoch|membership lease|stack trace|internal server/i.test(message)) {
      return "Group calls are temporarily unavailable. Please try again later.";
    }
    if (code === "GROUP_SUBSCRIPTION_REQUIRED") {
      return "The room owner needs an active 30-day group plan before starting this call.";
    }
    if (/failed to fetch|networkerror|network request failed|timed out/i.test(message)) return fallback;
    // Only short, plain-text messages are allowed through. Stack traces, raw
    // provider payloads and opaque error objects are kept out of the workspace.
    if (!message || message.length > 180 || /[{}\[\]<>`]|\n|\r/.test(message)) return fallback;
    return message;
  }

  function api(path, payload = {}) {
    const bridge = API();
    if (!bridge || !bridge.ready()) throw new Error("NESS Voice identity is not ready.");
    return bridge.post(path, payload, { timeoutMs: 9000 });
  }

  function element(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }


  function setSubscriptionStatus(message, kind = "info") {
    const node = $("conference-subscription-status");
    if (!node) return;
    node.textContent = String(message || "");
    node.dataset.state = kind;
  }

  function syncWorkspaceAvailability() {
    // Conference governance is independently testable on phones/browsers even
    // before media infrastructure is released. Do not hide create/join/lobby
    // controls merely because live audio is not yet available.
    const controlPlaneReady = groupSubscriptionStatus?.control_plane_available === true;
    const mediaReady = groupSubscriptionStatus?.media_release_ready === true;
    const active = Boolean(groupSubscriptionStatus?.active && Number(groupSubscriptionStatus?.expires_at || 0) > Date.now() / 1000);
    const createGrid = $("conference-create-grid");
    const joinGrid = $("conference-join-grid");
    const planPanel = $("conference-subscription-panel");
    const availabilityNote = $("conference-availability-note");
    const create = $("conference-create-button");
    const join = $("conference-join-button");
    const refresh = $("conference-refresh-list");
    const resume = $("conference-resume-button");
    if (createGrid) createGrid.hidden = !controlPlaneReady;
    if (joinGrid) joinGrid.hidden = !controlPlaneReady;
    if (planPanel) planPanel.hidden = !(controlPlaneReady || active);
    if (availabilityNote) {
      availabilityNote.hidden = mediaReady || !controlPlaneReady;
      availabilityNote.textContent = controlPlaneReady
        ? "You can create rooms, invite people, manage admission and moderate participants now. Live group audio will become available separately."
        : "Your group room space is temporarily unavailable. Your private NESS Voice calls remain available.";
    }
    if (create) create.disabled = !controlPlaneReady;
    if (join) join.disabled = !controlPlaneReady;
    if (refresh) refresh.disabled = !initialized || !controlPlaneReady;
    if (resume) resume.disabled = !initialized || !controlPlaneReady;
    const service = $("conference-service-state");
    if (service && initialized) service.textContent = mediaReady ? "Audio available" : (controlPlaneReady ? "Rooms available" : "Unavailable");
    if (!activeConferenceId) {
      if (mediaReady) status("Group calls are ready. Create a room or join with an invitation.", "success");
      else if (controlPlaneReady) status("Your group rooms are ready. Create a room or join with an invitation; live audio is not available yet.", "notice");
      else if (groupSubscriptionStatus) status("Your group room space is temporarily unavailable. Your private NESS Voice calls remain available.", "warning");
    }
    return mediaReady;
  }

  async function refreshGroupSubscription() {
    const result = await api("/api/voip/group-subscription/status", {});
    if (!result || result.success !== true || !result.subscription) {
      throw new Error("Your group plan could not be refreshed. Please try again.");
    }
    groupSubscriptionStatus = result.subscription;
    const dynamicNch = String(result.subscription.price_nch || "");
    const hasDynamicNch = /^\d+$/.test(dynamicNch) && !/^0+$/.test(dynamicNch);
    const expiry = Number(result.subscription.expires_at || 0);
    const active = Boolean(result.subscription.active && expiry > Date.now() / 1000);
    const expiryText = expiry > 0 ? new Date(expiry * 1000).toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" }) : "";
    const mediaReady = result.subscription.media_release_ready === true;
    const salesAvailable = result.subscription.sales_available === true;
    const payerText = result.billing?.payer === "initiator_only"
      ? "Only the room owner pays for the plan. Guests and moderators join free." : "";
    const planText = hasDynamicNch
      ? `Current 30-day plan price: ${compactNch(dynamicNch)} NCH.`
      : "Current 30-day NCH price is unavailable.";
    const paymentText = salesAvailable && mediaReady && hasDynamicNch
      ? "This amount is fixed for this payment request and will not change."
      : mediaReady
        ? "Subscription purchasing is temporarily unavailable. Please try again later."
        : "The monthly NCH price is shown for reference. Subscription activation will open when live group audio is available.";
    const subscriptionText = active
      ? `Your group plan is active until ${expiryText}.`
      : `${planText} ${paymentText}`;
    setSubscriptionStatus([subscriptionText, payerText].filter(Boolean).join(" "), active ? "success" : "notice");
    const buy = $("conference-subscription-buy");
    if (buy) buy.disabled = !(salesAvailable && hasDynamicNch && mediaReady);
    const checkout = $("conference-subscription-checkout");
    if (checkout && groupSubscriptionIntent) checkout.hidden = false;
    const startButton = $("conference-start-button");
    if (startButton && activeState) {
      const isOwner = activeState.member && activeState.member.role === "owner";
      startButton.hidden = !isOwner || activeState.conference?.state !== "lobby" || !mediaReady;
      startButton.disabled = !(active && mediaReady);
    }
    syncWorkspaceAvailability();
    return result;
  }

  async function createGroupSubscriptionCheckout() {
    const key = stableOperationId("ness_voice_group_subscription_checkout_v1");
    const result = await api("/api/voip/group-subscription/intent", { checkout_key: key });
    if (!result || result.success !== true || !result.intent_id || !result.pay_address) {
      const error = new Error(result?.error || "Could not create the monthly subscription checkout.");
      error.status = result?.status || 0;
      throw error;
    }
    groupSubscriptionIntent = {
      intent_id: result.intent_id,
      pay_address: result.pay_address,
      amount_nch: result.amount_nch,
      expires_at: result.expires_at
    };
    try { localStorage.setItem("ness_voice_group_subscription_intent_v1", JSON.stringify(groupSubscriptionIntent)); } catch (_) {}
    $("conference-subscription-address").value = result.pay_address;
    const expires = Number(result.expires_at || 0);
    const expiresText = expires > 0 ? new Date(expires * 1000).toLocaleString() : "soon";
    const planText = "30-day group plan.";
    setGroupAmount(result.amount_nch);
    $("conference-subscription-amount").textContent += ` Expires: ${expiresText}.`;
    $("conference-subscription-checkout").hidden = false;
    setSubscriptionStatus("Payment address reserved. Send the exact amount and verify using the transaction ID. Do not pay a second time if a verification retry is needed.", "notice");
  }

  async function restoreGroupSubscriptionCheckout() {
    try {
      const raw = localStorage.getItem("ness_voice_group_subscription_intent_v1");
      const saved = raw ? JSON.parse(raw) : null;
      if (saved && typeof saved.intent_id === "string" && typeof saved.pay_address === "string") {
        groupSubscriptionIntent = saved;
        $("conference-subscription-address").value = saved.pay_address;
        const savedPlan = "Existing 30-day group plan payment request.";
        const savedExpiry = Number(saved.expires_at || 0);
        const savedExpiryText = savedExpiry > 0 ? new Date(savedExpiry * 1000).toLocaleString() : "see payment status";
        setGroupAmount(saved.amount_nch || 0);
        $("conference-subscription-amount").textContent += ` Expires: ${savedExpiryText}.`;
        $("conference-subscription-checkout").hidden = false;
      }
    } catch (_) { groupSubscriptionIntent = null; }
  }

  async function verifyGroupSubscriptionPayment() {
    if (!groupSubscriptionIntent?.intent_id) throw new Error("Create or restore a subscription checkout first.");
    const txHash = String($("conference-subscription-txid").value || "").trim();
    if (!txHash) throw new Error("Enter the NCH transaction ID.");
    const checkout = window.NessPaymentCheckout;
    if (!checkout || typeof checkout.verifyWithRetry !== "function") {
      throw new Error("Payment verification is temporarily unavailable. Refresh this page and try again.");
    }
    const result = await checkout.verifyWithRetry(
      () => api("/api/voip/group-subscription/verify", {
        intent_id: groupSubscriptionIntent.intent_id,
        tx_hash: txHash
      }),
      {
        maxAttempts: 3,
        onAttempt: (attempt, maxAttempts) => {
          setSubscriptionStatus(`Checking your transfer (${attempt}/${maxAttempts})… Keep this page open and do not pay again.`, "notice");
        }
      }
    );
    if (!result || result.success !== true || !result.subscription) {
      const error = new Error(result?.error || result?.error_code || "Payment verification failed.");
      error.status = result?.status || 0;
      throw error;
    }
    try {
      localStorage.removeItem("ness_voice_group_subscription_intent_v1");
      localStorage.removeItem("ness_voice_group_subscription_checkout_v1");
    } catch (_) {}
    groupSubscriptionIntent = null;
    $("conference-subscription-checkout").hidden = true;
    $("conference-subscription-txid").value = "";
    const expiry = new Date(Number(result.subscription.expires_at) * 1000).toLocaleString();
    setSubscriptionStatus(`Monthly group subscription activated. Valid until ${expiry}. Only the initiator is charged; invitees remain free.`, "success");
    await refreshGroupSubscription();
  }

  function actionButton(label, handler, variant = "button-quiet", disabled = false) {
    const button = element("button", `button ${variant} button-sm`, label);
    button.type = "button";
    button.disabled = Boolean(disabled);
    button.addEventListener("click", async () => {
      button.disabled = true;
      try { await handler(); }
      catch (error) { status(userFacingError(error), "error"); }
      finally { button.disabled = false; }
    });
    return button;
  }

  function shortId(value) {
    const id = String(value || "");
    return id.length > 24 ? `${id.slice(0, 10)}…${id.slice(-8)}` : id;
  }

  function stableOperationId(storageKey) {
    if (!window.crypto || typeof window.crypto.getRandomValues !== "function") {
      throw new Error("Secure random generation is unavailable; this operation cannot be made idempotent.");
    }
    try {
      const saved = localStorage.getItem(storageKey) || "";
      if (/^[A-Za-z0-9_-]{32,96}$/.test(saved)) return saved;
      const bytes = new Uint8Array(32);
      window.crypto.getRandomValues(bytes);
      let binary = "";
      for (const byte of bytes) binary += String.fromCharCode(byte);
      const created = btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/g, "");
      localStorage.setItem(storageKey, created);
      if (localStorage.getItem(storageKey) !== created) throw new Error("Persistent operation key could not be verified.");
      return created;
    } catch (error) {
      throw new Error(`Persistent operation storage is unavailable: ${error.message || "storage denied"}`);
    }
  }

  function clearOperationId(storageKey) {
    try { localStorage.removeItem(storageKey); } catch (_) { /* Reusing the key only rotates the previous secret safely. */ }
  }

  function clearIdempotencyKeyAfterPermanentFailure(storageKey, error) {
    const code = Number(error && error.status);
    if (code >= 400 && code < 500 && code !== 429 && code !== 408) clearOperationId(storageKey);
  }

  function persistActive(id) {
    activeConferenceId = id || null;
    window.NessVoiceConferenceActiveId = activeConferenceId;
    if (!activeConferenceId) window.NessVoiceConferenceActiveGeneration = 0;
    try {
      if (activeConferenceId) localStorage.setItem(ACTIVE_KEY, activeConferenceId);
      else localStorage.removeItem(ACTIVE_KEY);
      // Clear the older tab-scoped copy after migrating to durable, non-secret room identity.
      sessionStorage.removeItem(ACTIVE_KEY);
    } catch (_) { /* In-memory room state still works when storage is unavailable. */ }
  }

  function readActive() {
    try {
      const value = localStorage.getItem(ACTIVE_KEY) || sessionStorage.getItem(ACTIVE_KEY) || "";
      return /^[A-Za-z0-9_-]{20,64}$/.test(value) ? value : null;
    } catch (_) { return null; }
  }

  async function copyText(value) {
    const text = String(value || "");
    if (!text) throw new Error("There is nothing to copy.");
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return;
    }
    const input = element("textarea");
    input.value = text;
    input.setAttribute("readonly", "readonly");
    input.style.position = "fixed";
    input.style.opacity = "0";
    document.body.appendChild(input);
    input.select();
    const copied = document.execCommand("copy");
    input.remove();
    if (!copied) throw new Error("Clipboard access is unavailable on this device.");
  }

  function stopTimers() {
    if (pollingTimer) clearInterval(pollingTimer);
    if (heartbeatTimer) clearInterval(heartbeatTimer);
    pollingTimer = heartbeatTimer = null;
  }

  function startTimers() {
    stopTimers();
    if (!activeConferenceId) return;
    pollingTimer = setInterval(() => {
      if (!document.hidden) refreshActiveRoom(false).catch(() => {});
    }, POLL_MS);
    heartbeatTimer = setInterval(() => {
      const media = window.NessVoiceConferenceMedia;
      const mediaConnected = Boolean(media && media.state && media.state.connected);
      // Android WebView may be backgrounded while a foreground media session is
      // active. Keep the NESS membership lease alive in that case; the native
      // foreground lease expires independently if this JS timer is suspended.
      if (!document.hidden || mediaConnected) sendHeartbeat().catch(() => {});
      if (mediaConnected && media && typeof media.renewNativeLease === "function") {
        media.renewNativeLease().catch(() => {});
      }
      // Background WebViews do not run the foreground polling loop. Continue
      // reading authoritative NESS state while media is connected so a server
      // mute, epoch rotation, expired subscription or degraded SFU disconnects
      // this client instead of leaving remote audio alive on a stale room.
      if (mediaConnected && document.hidden) refreshActiveRoom(false).catch(() => {});
    }, HEARTBEAT_MS);
  }

  async function refreshRoomList() {
    const result = await api("/api/voip/conferences/list", {});
    roomList = Array.isArray(result.conferences) ? result.conferences : [];
    const box = $("conference-room-list");
    box.replaceChildren();
    $("conference-room-count").textContent = String(roomList.length);
    if (!roomList.length) {
      box.appendChild(element("div", "empty-state", "Your group rooms will appear here."));
      return;
    }
    for (const room of roomList) {
      const row = element("div", "conference-room-row");
      const main = element("div", "conference-room-row-main");
      main.append(element("strong", "", room.title || "NESS Voice conference"));
      main.append(element("small", "", `${room.state} · ${room.role} · ${room.member_state} · ${shortId(room.conference_id)}`));
      const open = actionButton(room.is_archive ? "View archive" : "Open", () => openRoom(room.conference_id), "button-secondary");
      row.append(main, open);
      box.appendChild(row);
    }
  }

  async function createRoom() {
    const title = $("conference-title-input")?.value.trim() || "NESS Voice conference";
    const maximum = Number(document.querySelector('input[name="conference-capacity"]:checked')?.value || 4);
    const displayName = $("conference-display-name").value.trim() || "Host";
    const opKey = "ness_voice_conference_create_request_v1";
    const requestId = stableOperationId(opKey);
    let result;
    try {
      result = await api("/api/voip/conferences/create", {
        request_id: requestId, title, max_participants: maximum, display_name: displayName
      });
      clearOperationId(opKey);
    } catch (error) {
      clearIdempotencyKeyAfterPermanentFailure(opKey, error);
      throw error;
    }
    currentInviteToken = result.invite && result.invite.token ? result.invite.token : "";
    activeConferenceId = result.conference.conference_id;
    persistActive(result.conference.conference_id);
    showNewInvite(currentInviteToken);
    status(result.replayed
      ? "The existing room was recovered. Its previous creation invitation was revoked and replaced."
      : "Your group is ready. Share the private invitation link; guests can join with one tap.", "success");
    await refreshRoomList();
    await openRoom(result.conference.conference_id, true);
  }

  function showNewInvite(token) {
    currentInviteToken = String(token || "");
    const panel = $("conference-new-invite");
    const field = $("conference-new-invite-token");
    if (!panel || !field) return;
    const inviteUrl = currentInviteToken && activeConferenceId
      ? `${location.origin}${location.pathname}#ness-group-invite=${encodeURIComponent(JSON.stringify({ conference_id: activeConferenceId, token: currentInviteToken }))}`
      : currentInviteToken;
    field.value = inviteUrl;
    panel.hidden = !inviteUrl;
  }

  async function createInvite() {
    if (!activeConferenceId) return;
    const opKey = `ness_voice_conference_invite_request_v1_${activeConferenceId}`;
    const requestId = stableOperationId(opKey);
    let result;
    try {
      result = await api("/api/voip/conferences/invites/create", {
        conference_id: activeConferenceId,
        request_id: requestId,
        max_uses: Number($("conference-invite-uses").value),
        ttl_seconds: Number($("conference-invite-ttl").value)
      });
      clearOperationId(opKey);
    } catch (error) {
      clearIdempotencyKeyAfterPermanentFailure(opKey, error);
      throw error;
    }
    showNewInvite(result.invite.token);
    status(result.replayed
      ? "The previous invitation response was recovered. Its old token was revoked and replaced."
      : "Invitation link created. Share it with your guests.", "success");
    await refreshInvites();
  }

  async function joinRoom() {
    const conferenceId = $("conference-join-id").value.trim();
    const token = $("conference-join-token").value.trim();
    const displayName = $("conference-display-name").value.trim() || "Guest";
    if (!/^[A-Za-z0-9_-]{20,64}$/.test(conferenceId)) throw new Error("Enter a valid conference ID.");
    if (!/^[A-Za-z0-9_-]{32,96}$/.test(token)) throw new Error("Enter a valid invitation token.");
    const result = await api("/api/voip/conferences/join", {
      conference_id: conferenceId, invite_token: token, display_name: displayName
    });
    $("conference-join-token").value = "";
    persistActive(conferenceId);
    status(result.member_state === "waiting" ? "Admission requested. Waiting for a moderator." : "Conference session restored.", "success");
    await refreshRoomList();
    await openRoom(conferenceId, true);
  }

  async function resumePreviousRoom() {
    const id = activeConferenceId || readActive();
    if (!id) throw new Error("There is no saved room session on this tab.");
    const displayName = $("conference-display-name").value.trim() || "Guest";
    const result = await api("/api/voip/conferences/join", { conference_id: id, display_name: displayName });
    status(result.session_resumed ? "Previous room session restored. Your microphone remains muted." : "Room session is active.", "success");
    await refreshRoomList();
    await openRoom(id, true);
  }

  async function openRoom(conferenceId, noRecovery = false) {
    if (!/^[A-Za-z0-9_-]{20,64}$/.test(String(conferenceId || ""))) throw new Error("Invalid conference ID.");
    persistActive(conferenceId);
    stopTimers();
    $("conference-active-room").hidden = false;
    try {
      await refreshActiveRoom(true);
    } catch (error) {
      if (!noRecovery && (error.status === 403 || error.status === 409)) {
        try {
          await resumePreviousRoom();
          return;
        } catch (resumeError) {
          status(userFacingError(resumeError, "This room session cannot be resumed. Use a valid invitation token."), "warning");
        }
      }
      throw error;
    }
    startTimers();
  }

  function renderParticipants(participants, member) {
    const box = $("conference-participant-list");
    box.replaceChildren();
    const list = Array.isArray(participants) ? participants : [];
    $("conference-participant-count").textContent = String(list.length);
    if (!list.length) box.appendChild(element("div", "empty-state", "No active or waiting participants."));
    const ownRole = member && member.role;
    const isOwner = ownRole === "owner";
    const isMod = isOwner || ownRole === "moderator";
    for (const person of list) {
      const isMe = member && person.wallet_id === member.wallet_id;
      const row = element("div", "conference-participant-row");
      row.dataset.memberState = person.member_state;
      const main = element("div", "conference-participant-main");
      const name = `${person.display_name || "Participant"}${isMe ? " (You)" : ""}`;
      main.append(element("strong", "", name));
      const tags = [person.role, person.member_state, person.hand_raised ? "hand raised" : "", person.is_muted ? "muted" : "unmuted"].filter(Boolean).join(" · ");
      main.append(element("small", "", `${tags} · ${shortId(person.wallet_id)}`));
      row.append(main);
      const actions = element("div", "conference-participant-actions");
      if (!isMe && isMod && !$("conference-active-room").dataset.archiveReadOnly) {
        const protectedTarget = person.role === "owner" || person.role === "moderator";
        const canManage = isOwner || !protectedTarget;
        if (canManage && person.member_state === "waiting") {
          actions.append(actionButton("Admit", () => moderate("admit", person.wallet_id), "button-primary"));
          actions.append(actionButton("Deny", () => moderate("deny", person.wallet_id), "button-quiet"));
        } else if (canManage && person.member_state === "active") {
          if (person.role === "listener") actions.append(actionButton("Grant floor", () => moderate("grant_speaker", person.wallet_id), "button-primary"));
          if (person.role === "speaker") actions.append(actionButton("Revoke floor", () => moderate("revoke_speaker", person.wallet_id)));
          if (person.role === "speaker" || person.role === "moderator") {
            actions.append(actionButton(person.is_muted ? "Unmute" : "Mute", () => moderate(person.is_muted ? "unmute" : "mute", person.wallet_id)));
          } else if (person.role === "listener" && !person.is_muted) {
            actions.append(actionButton("Mute", () => moderate("mute", person.wallet_id)));
          }
          if (isOwner && person.role === "listener" || isOwner && person.role === "speaker") {
            actions.append(actionButton("Make moderator", () => moderate("promote_moderator", person.wallet_id)));
          }
          if (isOwner && person.role === "moderator") {
            actions.append(actionButton("Demote", () => moderate("demote_moderator", person.wallet_id)));
            actions.append(actionButton("Transfer owner", () => moderate("transfer_owner", person.wallet_id), "button-secondary"));
          }
          actions.append(actionButton("Kick", () => moderate("kick", person.wallet_id, { reason: "Removed by room moderation." }), "button-quiet"));
          actions.append(actionButton("Ban", () => moderate("ban", person.wallet_id, {
            reason: "Banned by room moderation.", ban_duration_seconds: Number($("conference-ban-duration")?.value || 0)
          }), "button-danger"));
        }
      }
      row.append(actions);
      box.append(row);
    }
  }

  async function moderate(action, targetWalletId, extra = {}) {
    if (!activeConferenceId) return;
    const result = await api(`/api/voip/conferences/${encodeURIComponent(activeConferenceId)}/moderate`, {
      action, ...(targetWalletId ? { target_wallet_id: targetWalletId } : {}), ...extra
    });
    status("Moderation settings updated.", "success");
    await refreshActiveRoom(true);
  }

  async function refreshActiveRoom(refreshMetadata = false) {
    if (!activeConferenceId || stateInFlight) return;
    stateInFlight = true;
    try {
      const data = await api(`/api/voip/conferences/${encodeURIComponent(activeConferenceId)}/state`, {});
      activeState = data;
      const conf = data.conference || {};
      const member = data.member || {};
      window.NessVoiceConferenceActiveId = activeConferenceId;
      window.NessVoiceConferenceActiveGeneration = Number(conf.media_generation || 0);
      if (window.NessVoiceConferenceMedia && typeof window.NessVoiceConferenceMedia.onState === "function") {
        Promise.resolve(window.NessVoiceConferenceMedia.onState(data)).catch(() => {});
      }
      const archive = Boolean(data.archive_read_only);
      $("conference-active-room").dataset.archiveReadOnly = archive ? "1" : "";
      $("conference-active-title").textContent = conf.title || "Conference";
      $("conference-active-id").textContent = conf.conference_id || activeConferenceId;
      $("conference-active-state").textContent = String(conf.state || "unknown").toUpperCase();
      $("conference-active-state").dataset.state = conf.state || "unknown";
      $("conference-active-role").textContent = `Role: ${member.role || "—"}`;
      $("conference-active-member-state").textContent = `Member: ${member.member_state || "—"}`;
      $("conference-active-capacity").textContent = `Capacity: ${conf.max_participants || "—"}`;
      const isMod = ["owner", "moderator"].includes(member.role) && !archive;
      const isOwner = member.role === "owner" && !archive;
      $("conference-owner-toolbar").hidden = !isMod;
      const startButton = $("conference-start-button");
      if (startButton) {
        const mediaReady = groupSubscriptionStatus?.media_release_ready === true;
        startButton.hidden = !isOwner || conf.state !== "lobby" || !mediaReady;
        startButton.disabled = !(groupSubscriptionStatus && groupSubscriptionStatus.active && mediaReady);
      }
      $("conference-end-button").hidden = !isOwner;
      $("conference-cancel-button").hidden = !isOwner || conf.state !== "lobby";
      $("conference-lock-button").textContent = conf.is_locked ? "Unlock room" : "Lock room";
      $("conference-hand-button").disabled = archive || member.member_state !== "active" || !["speaker", "listener"].includes(member.role);
      $("conference-hand-button").textContent = member.hand_raised ? "Lower hand" : "Raise hand";
      $("conference-leave-button").hidden = member.role === "owner" || archive;
      $("conference-waiting-note").hidden = member.member_state !== "waiting";
      $("conference-invitation-panel").hidden = !isMod || !["lobby", "live"].includes(conf.state);
      $("conference-ban-panel").hidden = !isOwner;
      $("conference-audit-panel").hidden = !isMod && !archive;
      renderParticipants(data.participants || [], member);
      status(archive ? "This room is closed. You can review its history." : (member.member_state === "waiting" ? "Your request is waiting for the host or a moderator." : (conf.media_available ? "Your room is ready. Connect audio whenever you are ready." : "Your room is ready for invitations and moderation. Live audio is not available yet.")), archive ? "warning" : (conf.media_available ? "success" : "notice"));
      const mediaStatus = $("conference-media-status");
      const mediaConnect = $("conference-media-connect");
      if (mediaStatus && !conf.media_available) {
        mediaStatus.textContent = "Room management is ready. Live audio will be available when the service is ready.";
        mediaStatus.dataset.state = "notice";
      }
      if (mediaConnect) mediaConnect.disabled = archive || conf.media_available !== true;
      if (refreshMetadata || Date.now() - lastMetaRefresh > META_REFRESH_MS) {
        lastMetaRefresh = Date.now();
        if (isMod) {
          const jobs = [refreshAudit(true)];
          if (["lobby", "live"].includes(conf.state)) jobs.push(refreshInvites());
          if (isOwner) jobs.push(refreshBans());
          await Promise.all(jobs);
        } else if (archive) await refreshAudit(true);
      }
      return data;
    } finally {
      stateInFlight = false;
    }
  }

  async function sendHeartbeat() {
    if (!activeConferenceId || heartbeatInFlight || !API()?.ready()) return;
    heartbeatInFlight = true;
    const media = window.NessVoiceConferenceMedia;
    const suspendMedia = async (reason) => {
      if (media && typeof media.suspendForAuthorityFailure === "function") {
        try { await media.suspendForAuthorityFailure(reason); } catch (_) {}
      } else if (media && typeof media.disconnect === "function") {
        try { await media.disconnect({ manual: false, reason }); } catch (_) {}
      }
    };
    try {
      await api(`/api/voip/conferences/${encodeURIComponent(activeConferenceId)}/heartbeat`, {});
    } catch (error) {
      // No audio may continue on an unconfirmed membership lease. Even a
      // transient 429/5xx/network failure is fail-closed; the polling loop may
      // reconnect only after a fresh NESS room-state response reports ready.
      await suspendMedia(error.status === 409 ? "session_conflict" : "authority_unavailable");
      if (error.status === 409) {
        try {
          const result = await api("/api/voip/conferences/join", { conference_id: activeConferenceId, display_name: $("conference-display-name").value.trim() || "Guest" });
          status(result.session_resumed ? "Session recovered on this device. Microphone remains muted." : "Conference session refreshed.", "success");
          await refreshActiveRoom(true);
        } catch (resumeError) {
          const mediaController = window.NessVoiceConferenceMedia;
          if (mediaController && typeof mediaController.reset === "function") {
            try { await mediaController.reset(); } catch (_) {}
          }
          status(userFacingError(resumeError, "Session expired. Use a valid room invitation to rejoin."), "warning");
          stopTimers();
        }
      } else if (error.status === 401 || error.status === 403 || error.status === 404) {
        const mediaController = window.NessVoiceConferenceMedia;
        if (mediaController && typeof mediaController.reset === "function") {
          try { await mediaController.reset(); } catch (_) {}
        }
        status("This room session is no longer authorized. Refresh your room list or use a valid invitation.", "warning");
        stopTimers();
      } else {
        status(userFacingError(error, "Your room connection needs attention. Refresh the room and reconnect audio."), "error");
      }
    } finally { heartbeatInFlight = false; }
  }

  async function refreshInvites() {
    if (!activeConferenceId) return;
    const result = await api(`/api/voip/conferences/${encodeURIComponent(activeConferenceId)}/invites/list`, {});
    const box = $("conference-invite-list");
    box.replaceChildren();
    const items = result.invites || [];
    if (!items.length) box.append(element("div", "empty-state", "No invitations recorded."));
    for (const invite of items) {
      const row = element("div", "conference-compact-row");
      const main = element("div", "conference-compact-main");
      main.append(element("strong", "", `${invite.status} · ${invite.uses_count}/${invite.max_uses} uses`));
      main.append(element("small", "", `ID ${shortId(invite.invite_id)} · expires ${new Date(invite.expires_at * 1000).toLocaleString()}`));
      row.append(main);
      if (invite.status === "active") row.append(actionButton("Revoke", async () => {
        await api(`/api/voip/conferences/${encodeURIComponent(activeConferenceId)}/invites/revoke`, { invite_id: invite.invite_id });
        status("Invitation revoked.", "success");
        await refreshInvites();
      }, "button-danger"));
      box.append(row);
    }
  }

  async function refreshBans() {
    if (!activeConferenceId) return;
    const result = await api(`/api/voip/conferences/${encodeURIComponent(activeConferenceId)}/bans/list`, {});
    const box = $("conference-ban-list");
    box.replaceChildren();
    const items = result.bans || [];
    if (!items.length) box.append(element("div", "empty-state", "No active bans."));
    for (const ban of items) {
      const row = element("div", "conference-compact-row");
      const main = element("div", "conference-compact-main");
      const label = ban.display_name || shortId(ban.wallet_id);
      const expiry = ban.expires_at ? new Date(ban.expires_at * 1000).toLocaleString() : "permanent";
      main.append(element("strong", "", `${label} · ${expiry}`));
      main.append(element("small", "", `${ban.reason || "No reason recorded"} · ID ${shortId(ban.wallet_id)}`));
      row.append(main, actionButton("Unban", async () => {
        await api(`/api/voip/conferences/${encodeURIComponent(activeConferenceId)}/unban`, { target_wallet_id: ban.wallet_id });
        status("Participant ban revoked. A fresh invitation is still required to rejoin.", "success");
        await refreshBans();
        await refreshActiveRoom(true);
      }, "button-secondary"));
      box.append(row);
    }
  }

  async function refreshAudit(reset = true) {
    if (!activeConferenceId || auditLoading) return;
    if (reset) {
      auditCursor = null;
      auditHasMore = false;
      $("conference-audit-list").replaceChildren();
    }
    auditLoading = true;
    const button = $("conference-audit-load-more");
    if (button) button.disabled = true;
    try {
      const previousCursor = auditCursor;
      const result = await api(`/api/voip/conferences/${encodeURIComponent(activeConferenceId)}/audit`, { before: auditCursor, limit: 100 });
      const box = $("conference-audit-list");
      const items = result.events || [];
      if (reset && !items.length) box.append(element("div", "empty-state", "No audit events."));
      for (const event of items) {
        const row = element("div", "conference-audit-row");
        const main = element("div", "conference-compact-main");
        main.append(element("span", "conference-audit-action", event.action));
        main.append(element("small", "", `${new Date(event.created_at * 1000).toLocaleString()} · actor ${shortId(event.actor_wallet_id)}${event.target_wallet_id ? ` · target ${shortId(event.target_wallet_id)}` : ""}`));
        row.append(main);
        box.append(row);
      }
      auditCursor = Number(result.next_cursor || auditCursor);
      auditHasMore = Boolean(result.has_more) && (previousCursor === null || auditCursor < previousCursor);
      if (button) {
        button.hidden = !auditHasMore;
        button.disabled = false;
      }
    } finally {
      auditLoading = false;
      if (button) button.disabled = false;
    }
  }

  function bindEvents() {
    $("conference-subscription-refresh").addEventListener("click", () => refreshGroupSubscription().catch((error) => setSubscriptionStatus(userFacingError(error, "Your group plan could not be refreshed."), "warning")));
    $("conference-subscription-buy").addEventListener("click", async (event) => {
      const button = event.currentTarget;
      button.disabled = true;
      try { await createGroupSubscriptionCheckout(); }
      catch (error) { setSubscriptionStatus(userFacingError(error, "The group plan checkout could not be created."), "warning"); }
      finally { button.disabled = !(groupSubscriptionStatus?.sales_available && groupSubscriptionStatus?.media_release_ready === true && hasPositiveNch(groupSubscriptionStatus?.price_nch)); }
    });
    $("conference-subscription-copy-address").addEventListener("click", () => copyText($("conference-subscription-address").value).then(() => setSubscriptionStatus("Payment address copied.", "success")).catch(() => setSubscriptionStatus("The address could not be copied. Select and copy it manually.", "warning")));
    $("conference-subscription-verify").addEventListener("click", async (event) => {
      const button = event.currentTarget;
      button.disabled = true;
      try { await verifyGroupSubscriptionPayment(); }
      catch (error) { setSubscriptionStatus(userFacingError(error, "Payment could not be verified. Check the transaction ID and try again."), "warning"); }
      finally { button.disabled = false; }
    });
    $("conference-create-button").addEventListener("click", async (event) => {
      const button = event.currentTarget;
      if (button.disabled) return;
      button.disabled = true;
      try { await createRoom(); } catch (error) { status(userFacingError(error, "The room could not be created. Please try again."), "error"); }
      finally { button.disabled = false; }
    });
    $("conference-join-button").addEventListener("click", async () => {
      try { await joinRoom(); } catch (error) { status(userFacingError(error, "You could not join this room. Check the invitation and try again."), "error"); }
    });
    $("conference-resume-button").addEventListener("click", async () => {
      try { await resumePreviousRoom(); } catch (error) { status(userFacingError(error, "Your previous room could not be restored."), "warning"); }
    });
    $("conference-refresh-list").addEventListener("click", () => refreshRoomList().catch((error) => status(userFacingError(error, "Your rooms could not be refreshed."), "error")));
    $("conference-refresh-state").addEventListener("click", () => refreshActiveRoom(true).catch((error) => status(userFacingError(error, "Your room could not be refreshed."), "error")));
    $("conference-create-invite").addEventListener("click", async (event) => {
      const button = event.currentTarget;
      if (button.disabled) return;
      button.disabled = true;
      try { await createInvite(); }
      catch (error) { status(userFacingError(error), "error"); }
      finally { button.disabled = false; }
    });
    $("conference-copy-invite").addEventListener("click", () => copyText(currentInviteToken).then(() => status("Invitation copied. Share it only with the people you invited.", "success")).catch(() => status("The invitation could not be copied. Select and copy it manually.", "warning")));
    $("conference-start-button").addEventListener("click", async (event) => {
      const button = event.currentTarget;
      button.disabled = true;
      try {
        if (!activeConferenceId) throw new Error("No active conference selected.");
        const result = await api(`/api/voip/conferences/${encodeURIComponent(activeConferenceId)}/start`, {});
        if (!result || result.success !== true || result.state !== "live") {
          throw new Error(result?.error || result?.reason || result?.error_code || "Conference media provisioning failed.");
        }
        status("Your room is ready. Connect audio when you are ready; your microphone starts off.", "success");
        await refreshRoomList();
        await refreshActiveRoom(true);
      } catch (error) {
        status(userFacingError(error, "The group call could not be started. Please try again."), "error");
      } finally {
        const owner = activeState?.member?.role === "owner";
        button.hidden = !owner || activeState?.conference?.state !== "lobby" || groupSubscriptionStatus?.media_release_ready !== true;
        button.disabled = !(groupSubscriptionStatus?.active && groupSubscriptionStatus?.media_release_ready === true);
      }
    });
    $("conference-lock-button").addEventListener("click", async () => {
      try {
        const action = activeState?.conference?.is_locked ? "unlock" : "lock";
        await moderate(action);
      } catch (error) { status(userFacingError(error), "error"); }
    });
    $("conference-end-button").addEventListener("click", async () => {
      if (!activeConferenceId || !window.confirm("End this room and revoke all outstanding invitations?")) return;
      try {
        if (window.NessVoiceConferenceMedia) await window.NessVoiceConferenceMedia.reset();
        await moderate("end");
        stopTimers();
        await refreshRoomList();
        await refreshActiveRoom(true);
      } catch (error) { status(userFacingError(error), "error"); }
    });
    $("conference-cancel-button").addEventListener("click", async () => {
      if (!activeConferenceId || !window.confirm("Cancel this lobby, revoke invitations and release all pending members?")) return;
      try {
        await moderate("cancel");
        stopTimers();
        await refreshRoomList();
      } catch (error) { status(userFacingError(error), "error"); }
    });
    $("conference-mute-all-button").addEventListener("click", async () => {
      try { await moderate("mute_all"); } catch (error) { status(userFacingError(error), "error"); }
    });
    $("conference-hand-button").addEventListener("click", async () => {
      try {
        const raised = !(activeState?.member?.hand_raised);
        await api(`/api/voip/conferences/${encodeURIComponent(activeConferenceId)}/heartbeat/raise-hand`, { raised });
        await refreshActiveRoom(true);
      } catch (error) { status(userFacingError(error), "error"); }
    });
    $("conference-leave-button").addEventListener("click", async () => {
      try {
        if (window.NessVoiceConferenceMedia) await window.NessVoiceConferenceMedia.reset();
        await api(`/api/voip/conferences/${encodeURIComponent(activeConferenceId)}/leave`, {});
        persistActive(null); stopTimers(); $("conference-active-room").hidden = true;
        status("You left the room. A fresh invitation is required to join again.", "success");
        await refreshRoomList();
      } catch (error) { status(userFacingError(error), "error"); }
    });
    $("conference-refresh-bans").addEventListener("click", () => refreshBans().catch((error) => status(userFacingError(error), "error")));
    $("conference-refresh-audit").addEventListener("click", () => refreshAudit(true).catch((error) => status(userFacingError(error), "error")));
    $("conference-audit-load-more").addEventListener("click", () => refreshAudit(false).catch((error) => status(userFacingError(error), "error")));
    document.addEventListener("visibilitychange", () => {
      const mediaConnected = Boolean(window.NessVoiceConferenceMedia?.state?.connected);
      if ((!document.hidden || mediaConnected) && activeConferenceId) {
        sendHeartbeat().catch(() => {});
        if (!document.hidden) refreshActiveRoom(true).catch(() => {});
      }
    });
    window.addEventListener("pagehide", stopTimers);
    window.addEventListener("pageshow", () => {
      if (activeConferenceId && !document.hidden) {
        startTimers();
        sendHeartbeat().catch(() => {});
        refreshActiveRoom(true).catch(() => {});
      }
    });
  }

  function stopIdentityPolling() {
    if (identityPollTimer !== null) {
      window.clearInterval(identityPollTimer);
      identityPollTimer = null;
    }
    identityWaitStartedAt = 0;
  }

  function waitForIdentityReady(restart = false) {
    if (initialized) return;
    if (restart) stopIdentityPolling();
    if (!identityWaitStartedAt) identityWaitStartedAt = Date.now();
    if (API()?.ready()) {
      stopIdentityPolling();
      initialize().catch(() => {
        $("conference-service-state").textContent = "Unavailable";
        status("Group calls could not be loaded. Please refresh the page and try again.", "warning");
      });
      return;
    }
    if (identityPollTimer !== null) return;
    identityPollTimer = window.setInterval(() => {
      if (initialized) { stopIdentityPolling(); return; }
      if (API()?.ready()) {
        stopIdentityPolling();
        initialize().catch(() => {
          $("conference-service-state").textContent = "Unavailable";
          status("Group calls could not be loaded. Please refresh the page and try again.", "warning");
        });
        return;
      }
      if (Date.now() - identityWaitStartedAt >= IDENTITY_WAIT_TIMEOUT_MS) {
        stopIdentityPolling();
        $("conference-service-state").textContent = "Connection issue";
        status("Your NESS Voice profile is taking longer than expected to load. Check your connection, then try again.", "warning");
        const retry = $("conference-identity-retry");
        if (retry) retry.hidden = false;
      }
    }, IDENTITY_POLL_MS);
  }

  async function initialize() {
    if (initialized) return;
    if (!API()?.ready()) { waitForIdentityReady(); return; }
    initialized = true;
    stopIdentityPolling();
    $("conference-service-state").textContent = "Connected";
    $("conference-status").textContent = "Your NESS Voice profile is ready.";
    $("conference-refresh-list").disabled = false;
    $("conference-resume-button").disabled = false;
    const retry = $("conference-identity-retry");
    if (retry) retry.hidden = true;
    bindEvents();
    try {
      const hash = String(location.hash || "");
      const marker = "#ness-group-invite=";
      if (hash.startsWith(marker)) {
        const payload = JSON.parse(decodeURIComponent(hash.slice(marker.length)));
        if (payload && /^[A-Za-z0-9_-]{20,64}$/.test(String(payload.conference_id || "")) && /^[A-Za-z0-9_-]{32,96}$/.test(String(payload.token || ""))) {
          $("conference-join-id").value = payload.conference_id;
          $("conference-join-token").value = payload.token;
          $("conference-join-grid").hidden = false;
          $("conference-join-button").disabled = false;
          $("conference-join-button").textContent = "Join group";
          $("conference-invite-ready-note").textContent = "You were invited to this group. Tap once to join.";
          history.replaceState(null, "", location.pathname + location.search);
        }
      }
    } catch (_) { status("This invitation link is invalid or incomplete. Ask the host for a new link.", "warning"); }
    await restoreGroupSubscriptionCheckout();
    refreshGroupSubscription().catch(() => {
      groupSubscriptionStatus = { control_plane_available: false, media_release_ready: false, active: false, sales_available: false };
      syncWorkspaceAvailability();
      setSubscriptionStatus("Your group plan could not be refreshed. Please try again.", "warning");
    });
    try {
      await refreshRoomList();
      const savedRoom = readActive();
      if (savedRoom && roomList.some((room) => room.conference_id === savedRoom)) {
        try { await openRoom(savedRoom); }
        catch (_) { status("Your previous room could not be restored. Refresh the room list or use a new invitation.", "warning"); }
      }
    } catch (_) {
      status("Your rooms could not be loaded. Check your connection and refresh the list.", "warning");
      $("conference-service-state").textContent = "Connection issue";
    }
  }

  window.addEventListener("ness-voice-identity-ready", () => waitForIdentityReady());
  window.addEventListener("pageshow", () => waitForIdentityReady());
  document.addEventListener("DOMContentLoaded", () => waitForIdentityReady());
  const identityRetry = $("conference-identity-retry");
  if (identityRetry) identityRetry.addEventListener("click", () => {
    identityRetry.hidden = true;
    $("conference-service-state").textContent = "Connecting…";
    status("Reconnecting your NESS Voice profile…", "info");
    waitForIdentityReady(true);
  });
  // Begin polling even if the identity-ready event was emitted before this module
  // finished loading or was missed during a browser restore.
  waitForIdentityReady();
})();
