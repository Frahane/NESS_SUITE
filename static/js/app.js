
function setPayBtnBusy($btn, busy, idleLabel) {
  if (!$btn || !$btn.length) return;
  if (busy) {
    if (!$btn.data("idleLabel")) $btn.data("idleLabel", $btn.text());
    $btn.prop("disabled", true).addClass("is-busy")
      .html('<span class="btn-spinner" aria-hidden="true"></span> Verifying…');
  } else {
    $btn.prop("disabled", false).removeClass("is-busy")
      .text(idleLabel || $btn.data("idleLabel") || "Verify");
  }
}

var pendingIntentId = null;
var pendingIntentAmount = null;
var pendingPaymentCheckout = null;
let currentMailboxToken = null;
let currentMailboxId = null; // deprecated — kept only to avoid hard crashes during hot reload
let currentPlanId = "free";
let selectedPlanId = "free";
let pendingUpgradePlan = null;
let timerInterval = null;
let pollTimer = null;
let inboxPage = 1;
const INBOX_PER_PAGE = 8;
let inboxPagination = null;

// ── Helpers ──────────────────────────────────────────────
function toast(msg, type) {
  type = type || "ok";
  const $t = $("<div>").addClass("toast " + type).text(msg);
  $("#toasts").append($t);
  setTimeout(() => $t.addClass("show"), 15);
  setTimeout(() => {
    $t.removeClass("show");
    setTimeout(() => $t.remove(), 280);
  }, 4000);
}

function escapeHtml(s) {
  return $("<div>").text(s || "").html();
}

function formatDuration(mins) {
  if (mins < 60) return mins + " min";
  if (mins < 24 * 60) return (mins / 60) + " h";
  const d = mins / (24 * 60);
  return d === 1 ? "1 day" : d + " days";
}

function compactNch(value) {
  return window.NessPaymentCheckout
    ? NessPaymentCheckout.formatNchCompact(value)
    : String(value == null ? "—" : value).replace(/\B(?=(\d{3})+(?!\d))/g, ",");
}

function exactNch(value) {
  return window.NessPaymentCheckout
    ? NessPaymentCheckout.formatNchExact(value)
    : String(value == null ? "—" : value).replace(/\B(?=(\d{3})+(?!\d))/g, ",");
}

function renderExactNchAmount(selector, value) {
  var raw = String(value == null ? "" : value).trim();
  if (!/^\d+$/.test(raw) || /^0+$/.test(raw)) throw new Error("Invalid exact NCH amount returned by payment service.");
  $(selector).attr("data-amount-nch", raw).html(exactNch(raw) + ' <span>NCH</span>');
}

function formatPrice(tier) {
  if (!tier || tier.is_paid !== true) return '<span class="free">Free</span>';
  if (tier.price_nch && /^\d+$/.test(String(tier.price_nch))) return compactNch(tier.price_nch) + " NCH";
  return '<span class="price-unavailable">NCH price unavailable</span>';
}

function loadMailCatalogPrices() {
  if (!window.NessPaymentCheckout) return Promise.resolve(false);
  Object.keys(TIERS || {}).forEach(function (id) { if (TIERS[id].is_paid) TIERS[id].price_nch_status = "loading"; });
  renderPlans();
  return NessPaymentCheckout.loadCatalogPrices("mail").then(function (quotes) {
    Object.keys(TIERS || {}).forEach(function (id) {
      var quote = quotes[id] || {};
      TIERS[id].price_nch = quote.status === "quoted" ? String(quote.amount_nch) : null;
      TIERS[id].price_nch_status = quote.status || "unavailable";
    });
    renderPlans();
    return true;
  }).catch(function () {
    Object.keys(TIERS || {}).forEach(function (id) { if (TIERS[id].is_paid) TIERS[id].price_nch_status = "unavailable"; });
    renderPlans();
    return false;
  });
}

// ── Plans UI ─────────────────────────────────────────────
function renderPlans() {
  const order = ["free", "flash", "session", "day", "week", "month"];
  let html = "";
  order.forEach(id => {
    const t = TIERS[id];
    if (!t) return;
    const rec = id === "day" ? " recommended" : "";
    const sel = id === selectedPlanId ? " selected" : "";
    const feats = [];
    feats.push("<strong>" + formatDuration(t.ttl_minutes) + "</strong> lifetime");
    feats.push("<strong>" + t.max_messages + "</strong> messages");
    if (t.custom_mode === "prefix") feats.push("Prefix custom");
    else if (t.custom_mode === "full") feats.push("Full custom");
    else feats.push("Random address");
    if (t.attachments) feats.push("Attach ≤ " + t.max_attachment_mb + " MB");
    if (t.priority) feats.push("Priority inbox");
    html += '<div class="plan' + sel + rec + '" data-plan="' + id + '" onclick="selectPlan(\'' + id + '\')">' +
      '<div class="plan-name">' + t.label + '</div>' +
      '<div class="plan-price">' + formatPrice(t) + '</div>' +
      '<div class="plan-meta">' + feats.join("<br>") + '</div>' +
    '</div>';
  });
  $("#plans").html(html);
  $("#domain-hint").text("@" + DOMAIN);
  updateCustomRow();
  updateCreateButton();
}

function selectPlan(id) {
  selectedPlanId = id;
  $(".plan").removeClass("selected");
  $('.plan[data-plan="' + id + '"]').addClass("selected");
  updateCustomRow();
  updateCreateButton();
  // Intelligent scroll: bring Create / Upgrade actions into view on mobile
  const $actions = $("#plan-actions");
  if ($actions.length) {
    const rect = $actions[0].getBoundingClientRect();
    const vh = window.innerHeight || document.documentElement.clientHeight;
    if (rect.bottom > vh - 24 || rect.top < 80) {
      $actions[0].scrollIntoView({ behavior: "smooth", block: "center" });
    }
  }
}

function updateCustomRow() {
  const t = TIERS[selectedPlanId];
  if (t && t.custom_address && currentMailboxToken === null) {
    $("#custom-row").addClass("visible");
    const ph = t.custom_mode === "prefix"
      ? "prefix (3–8 chars)"
      : "local-part (3–32 chars)";
    $("#custom-local").attr("placeholder", ph);
  } else {
    $("#custom-row").removeClass("visible");
  }
}

function updateCreateButton() {
  const t = TIERS[selectedPlanId];
  if (!t) return;
  if (currentMailboxToken === null) {
    $("#btn-create").show().text(
      t.is_paid === true
        ? "Create · Pay in NCH"
        : "Create free mailbox"
    );
    $("#btn-upgrade").hide();
  } else {
    // Already have a mailbox — button becomes upgrade if higher tier
    $("#btn-create").hide();
    if (Number(t.price_nch || 0) > Number((TIERS[currentPlanId] || {}).price_nch || 0)) {
      $("#btn-upgrade").show().text("Upgrade to " + t.label + " · Pay in NCH");
    } else {
      $("#btn-upgrade").hide();
    }
  }
}

function showPlansForUpgrade() {
  $("#plans-card").show();
  $("html, body").animate({ scrollTop: $("#plans-card").offset().top - 20 }, 280);
}

// ── Create mailbox ───────────────────────────────────────
function createMailbox() {
  const t = TIERS[selectedPlanId];
  if (!t) return;

  // Paid plans require payment first when creating fresh
  if (t.is_paid === true && currentMailboxToken === null) {
    if (!t.price_nch) { toast("The current NCH price is unavailable. Please retry shortly.", "warn"); return; }
    pendingUpgradePlan = selectedPlanId;
    openPayModal(t);
    return;
  }

  const payload = { plan: selectedPlanId };
  if (t.custom_address) {
    const local = ($("#custom-local").val() || "").trim().toLowerCase();
    if (local) payload.custom_local = local;
  }

  $.post("/api/mailbox", payload)
    .done(function (data) {
      if (!data.success) {
        toast(data.error || "Could not create mailbox", "err");
        return;
      }
      activateMailboxUI(data);
      toast("Mailbox ready · " + data.address, "ok");
    })
    .fail(function () {
      toast("Network error while creating mailbox", "err");
    });
}

const SESSION_KEY = "ness-tempmail-session";
const DEVICE_KEY = "ness-device-id";
const DEVICE_KEY_LEGACY = ["ness-tempmail-device", "ness_device_id"];

function getDeviceId() {
  try {
    let id = localStorage.getItem(DEVICE_KEY);
    if (!id) {
      for (let i = 0; i < DEVICE_KEY_LEGACY.length; i++) {
        const v = localStorage.getItem(DEVICE_KEY_LEGACY[i]);
        if (v) { id = v; break; }
      }
    }
    if (id && /^[A-Za-z0-9_\-]{16,64}$/.test(id)) return id;
    // 18 bytes → ~24 url-safe chars
    const arr = new Uint8Array(18);
    if (!window.crypto || typeof crypto.getRandomValues !== "function") return "anon";
    crypto.getRandomValues(arr);
    let s = "";
    for (let i = 0; i < arr.length; i++) s += String.fromCharCode(arr[i]);
    id = btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/g, "");
    localStorage.setItem(DEVICE_KEY, id);
    try { localStorage.setItem("ness-tempmail-device", id); } catch (e) {}
    try { localStorage.setItem("ness_device_id", id); } catch (e) {}
    return id;
  } catch (e) {
    return "anon";
  }
}

// Attach device id to every API call (header preferred)
$.ajaxSetup({
  beforeSend: function (xhr) {
    try {
      xhr.setRequestHeader("X-Device-Id", getDeviceId());
    } catch (e) {}
  },
});

function saveSession(data) {
  if (window.__NESS_SUITE_VAULT_ORPHANED) return;
  (async function () {
    try {
      const payload = {
        token: data.token,
        address: data.address,
        plan: data.plan,
        plan_label: data.plan_label,
        badge_class: data.badge_class,
        max_messages: data.max_messages,
        expires_at: data.expires_at,
      };
      if (window.NessVault && !NessVault.isUnlocked()) {
        await NessVault.ensureVault();
      }
      if (window.NessVault && NessVault.isUnlocked()) {
        const sealed = await NessVault.encryptJson(payload);
        localStorage.setItem(SESSION_KEY, JSON.stringify({ v: 2, enc: true, sealed: sealed }));
      }
      // Fail closed if vault unavailable — mailbox token stays only in memory
    } catch (e) {}
  })();
}

function clearSession() {
  try { localStorage.removeItem(SESSION_KEY); } catch (e) {}
}

function loadSession() {
  // Sync path cannot decrypt — returns null; restoreSession uses loadSessionAsync
  try {
    const raw = localStorage.getItem(SESSION_KEY);
    if (!raw) return null;
    const sess = JSON.parse(raw);
    if (sess && sess.enc && sess.sealed) return null;
    // Legacy plaintext: wipe
    if (sess && sess.token && !sess.enc) {
      try { localStorage.removeItem(SESSION_KEY); } catch (e2) {}
    }
    return null;
  } catch (e) {
    return null;
  }
}

async function loadSessionAsync() {
  try {
    const raw = localStorage.getItem(SESSION_KEY);
    if (!raw) return null;
    const sess = JSON.parse(raw);
    if (sess && sess.enc && sess.sealed) {
      if (!localStorage.getItem("ness_vault_meta_v1")) {
        if (window.NESS_SUITE_REPORT_STORAGE_ISSUE) NESS_SUITE_REPORT_STORAGE_ISSUE("NESS TempMail", "An encrypted mailbox session exists, but its local vault metadata is absent in this app context. The session was preserved, not deleted. Reopen the original browser profile or restore its encrypted vault backup.");
        return null;
      }
      if (window.NessVault && !NessVault.isUnlocked()) {
        const unlocked = await NessVault.ensureVault();
        if (!unlocked || !unlocked.ok || !NessVault.isUnlocked()) {
          if (window.NESS_SUITE_REPORT_STORAGE_ISSUE) NESS_SUITE_REPORT_STORAGE_ISSUE("NESS TempMail", "The local vault could not be unlocked. The encrypted mailbox session was preserved. Do not clear site data or create a replacement vault.");
          return null;
        }
      }
      if (window.NessVault && NessVault.isUnlocked()) return await NessVault.decryptJson(sess.sealed);
      if (window.NESS_SUITE_REPORT_STORAGE_ISSUE) NESS_SUITE_REPORT_STORAGE_ISSUE("NESS TempMail", "The vault is unavailable in this browser context. The encrypted mailbox session was preserved.");
      return null;
    }
    if (sess && sess.token && !sess.enc) {
      // Legacy plaintext capabilities are deliberately removed.
      try { localStorage.removeItem(SESSION_KEY); } catch (e2) {}
    }
    return null;
  } catch (e) {
    if (window.NESS_SUITE_REPORT_STORAGE_ISSUE) NESS_SUITE_REPORT_STORAGE_ISSUE("NESS TempMail", "The saved session could not be decrypted, parsed, or read. Its stored bytes were not deleted.");
    return null;
  }
}

function activateMailboxUI(data, opts) {
  opts = opts || {};
  currentMailboxToken = data.token;
  currentMailboxId = null;
  currentPlanId = data.plan;
  selectedPlanId = data.plan;
  inboxPage = 1;

  $("#email-address").text(data.address);
  $("#plan-badge")
    .text(data.plan_label)
    .attr("class", "badge " + data.badge_class);
  $("#cap-label").text(data.max_messages + " msg capacity");
  $("#mailbox-card").show();
  $("#inbox-card").show();
  startTimer(data.expires_at);
  startPolling();
  renderPlans();
  updateCreateButton();
  saveSession(data);

  // Scroll only on fresh activation, not on page restore
  if (!opts.silent) {
    requestAnimationFrame(function () {
      const el = document.getElementById("mailbox-card");
      if (el) el.scrollIntoView({ behavior: "smooth", block: "start" });
    });
  }
}

function restoreSession() {
  loadSessionAsync().then(function (sess) {
    if (!sess || !sess.token) return;
    _restoreSessionFrom(sess);
  }).catch(function () {
    if (window.NESS_SUITE_REPORT_STORAGE_ISSUE) NESS_SUITE_REPORT_STORAGE_ISSUE("NESS TempMail", "The mailbox session could not be restored. Its encrypted storage was preserved.");
  });
}

function _restoreSessionFrom(sess) {
  if (!sess || !sess.token) return;

  // Optimistic UI from cache while we validate with the server
  if (sess.expires_at && new Date(sess.expires_at).getTime() <= Date.now()) {
    clearSession();
    return;
  }

  $.getJSON("/api/mailbox/" + encodeURIComponent(sess.token))
    .done(function (data) {
      if (!data.success) {
        clearSession();
        return;
      }
      // Pre-notification mailboxes can be bound once to the restoring device.
      // A mailbox already owned by another device is never transferred. This
      // request is non-blocking: the owner may still open the existing inbox.
      if (data.notification_binding === "legacy_unbound") {
        $.ajax({
          url: "/api/mailbox/" + encodeURIComponent(sess.token) + "/claim-device",
          method: "POST",
          dataType: "json",
          headers: { "X-Requested-With": "XMLHttpRequest" }
        }).fail(function (xhr) {
          if (!xhr || (xhr.status !== 409 && xhr.status !== 429)) {
            console.warn("[NESS TempMail] Legacy notification binding unavailable; mailbox access remains intact.");
          }
        });
      }
      activateMailboxUI(data, { silent: true });
    })
    .fail(function (xhr) {
      // 404 / 410 → mailbox gone or expired
      clearSession();
      if (xhr && (xhr.status === 410 || xhr.status === 404)) {
        toast("Previous mailbox expired or was removed", "warn");
      }
    });
}

// ── Timer ────────────────────────────────────────────────
function startTimer(expiresAt) {
  if (timerInterval) clearInterval(timerInterval);
  const end = new Date(expiresAt).getTime();
  function tick() {
    const diff = end - Date.now();
    const $el = $("#timer");
    if (diff <= 0) {
      clearInterval(timerInterval);
      $el.text("EXPIRED").addClass("critical");
      $("#email-address").text("(mailbox expired)");
      clearSession();
      currentMailboxToken = null;
      currentMailboxId = null;
      return;
    }
    const totalSec = Math.floor(diff / 1000);
    const h = Math.floor(totalSec / 3600);
    const m = Math.floor((totalSec % 3600) / 60);
    const s = totalSec % 60;
    let str;
    if (h > 0) {
      str = h + "h " + String(m).padStart(2, "0") + "m";
    } else {
      str = String(m).padStart(2, "0") + ":" + String(s).padStart(2, "0");
    }
    $el.text(str);
    $el.toggleClass("critical", diff < 120000);
  }
  tick();
  timerInterval = setInterval(tick, 1000);
}

// ── Inbox list + pagination ──────────────────────────────
function formatBytes(n) {
  n = Number(n) || 0;
  if (n < 1024) return n + " B";
  if (n < 1024 * 1024) return (n / 1024).toFixed(1) + " KB";
  return (n / (1024 * 1024)).toFixed(1) + " MB";
}

function formatMsgTime(iso) {
  try {
    const d = new Date(iso);
    const now = new Date();
    const sameDay = d.toDateString() === now.toDateString();
    if (sameDay) {
      return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    }
    return d.toLocaleDateString([], { month: "short", day: "numeric" }) +
      " · " + d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  } catch (e) {
    return iso || "";
  }
}

function renderInbox(data) {
  const list = data.messages || [];
  const pg = data.pagination || {};
  inboxPagination = pg;

  if (pg.total > 0) {
    $("#inbox-count").text(pg.total + (pg.total === 1 ? " message" : " messages"));
  } else {
    $("#inbox-count").text("");
  }

  if (!list.length) {
    $("#msg-list").html(
      '<div class="empty">' +
        '<svg class="empty-icon" viewBox="0 0 24 24"><path d="M4 4h16c1.1 0 2 .9 2 2v12c0 1.1-.9 2-2 2H4c-1.1 0-2-.9-2-2V6c0-1.1.9-2 2-2z"/><polyline points="22,6 12,13 2,6"/></svg>' +
        "Waiting for messages…" +
      "</div>"
    );
    $("#pager").hide();
    return;
  }

  let html = "";
  list.forEach(function (msg) {
    const clip = msg.attachment_count > 0
      ? '<div class="msg-meta"><span class="msg-attach">' +
          '<svg viewBox="0 0 24 24"><path d="M21.44 11.05l-9.19 9.19a6 6 0 0 1-8.49-8.49l9.19-9.19a4 4 0 0 1 5.66 5.66l-9.2 9.19a2 2 0 0 1-2.83-2.83l8.49-8.48"/></svg>' +
          msg.attachment_count + (msg.attachment_count === 1 ? " file" : " files") +
        "</span></div>"
      : "";
    html +=
      '<div class="msg" role="button" tabindex="0" onclick="openMessage(' + msg.id + ')">' +
        '<div class="msg-top">' +
          '<span class="msg-from">' + escapeHtml(msg.sender || "") + "</span>" +
          '<span class="msg-time">' + formatMsgTime(msg.received_at) + "</span>" +
        "</div>" +
        '<div class="msg-subj">' + escapeHtml(msg.subject || "(no subject)") + "</div>" +
        '<div class="msg-preview">' + escapeHtml(msg.preview || "") + "</div>" +
        clip +
      "</div>";
  });
  $("#msg-list").html(html);

  if (pg.total_pages > 1) {
    $("#pager").show();
    $("#pager-info").text(pg.page + " / " + pg.total_pages);
    $("#pager-prev").prop("disabled", !pg.has_prev);
    $("#pager-next").prop("disabled", !pg.has_next);
  } else {
    $("#pager").hide();
  }
}

function fetchInbox(page) {
  if (!currentMailboxToken) return;
  if (page) inboxPage = page;
  $.getJSON("/api/messages/" + encodeURIComponent(currentMailboxToken), {
    page: inboxPage,
    per_page: INBOX_PER_PAGE,
  })
    .done(function (data) {
      if (!data.success) {
        if (data.error) toast(data.error, "err");
        return;
      }
      // If current page emptied (e.g. after expiry edge), step back
      if ((!data.messages || !data.messages.length) && data.pagination && data.pagination.page > 1) {
        inboxPage = data.pagination.page - 1;
        fetchInbox(inboxPage);
        return;
      }
      renderInbox(data);
    });
}

function inboxPrev() {
  if (inboxPagination && inboxPagination.has_prev) fetchInbox(inboxPage - 1);
}
function inboxNext() {
  if (inboxPagination && inboxPagination.has_next) fetchInbox(inboxPage + 1);
}

function startPolling() {
  if (pollTimer) clearTimeout(pollTimer);
  function poll() {
    if (!currentMailboxToken) return;
    fetchInbox();
    pollTimer = setTimeout(poll, 5000);
  }
  poll();
}

// ── Message reader ───────────────────────────────────────
function openMessage(messageId) {
  if (!currentMailboxToken || !messageId) return;
  $("#reader-body").html('<p class="reader-loading">Loading…</p>');
  $("#reader-overlay").addClass("open");
  $("body").css("overflow", "hidden");

  $.getJSON("/api/messages/" + encodeURIComponent(currentMailboxToken) + "/" + messageId)
    .done(function (data) {
      if (!data.success || !data.message) {
        $("#reader-body").html('<p class="reader-loading">Message unavailable.</p>');
        return;
      }
      renderReader(data.message);
    })
    .fail(function () {
      $("#reader-body").html('<p class="reader-loading">Failed to load message.</p>');
    });
}

function closeReader() {
  $("#reader-overlay").removeClass("open");
  $("body").css("overflow", "");
}

function substituteCidImages(container, attachments) {
  const map = {};
  (attachments || []).forEach(function (a) {
    if (a.content_id) map[a.content_id] = a;
  });
  container.querySelectorAll('img[src^="cid:"]').forEach(function (img) {
    const cid = (img.getAttribute("src") || "").substring(4).replace(/^<|>$/g, "");
    const att = map[cid];
    if (att && att.data_b64) {
      img.src = "data:" + (att.content_type || "image/png") + ";base64," + att.data_b64;
    }
  });
}

function renderReader(msg) {
  let meta =
    '<div class="reader-meta">' +
      '<div class="reader-meta-row"><span class="reader-meta-label">From</span><span class="reader-meta-val">' + escapeHtml(msg.sender || "") + "</span></div>" +
      '<div class="reader-meta-row"><span class="reader-meta-label">To</span><span class="reader-meta-val">' + escapeHtml(msg.recipient || "") + "</span></div>" +
      '<div class="reader-meta-row"><span class="reader-meta-label">Date</span><span class="reader-meta-val">' + escapeHtml(formatMsgTime(msg.received_at)) + "</span></div>" +
    "</div>";

  const atts = msg.attachments || [];
  const plain = (msg.body || "").trim();
  const hasHtml = !!(msg.body_html && String(msg.body_html).trim());

  let bodyHtml;
  if (hasHtml) {
    const cleaned = sanitizeHtml(msg.body_html);
    bodyHtml = '<div class="reader-content html-body">' + cleaned + "</div>";
  } else if (plain) {
    bodyHtml = '<div class="reader-content">' + escapeHtml(msg.body || "") + "</div>";
  } else {
    bodyHtml =
      '<div class="reader-empty">' +
        '<span class="reader-empty-label">No message body</span>' +
        '<span class="reader-empty-hint">This mail has no text or HTML content.</span>' +
      "</div>";
  }

  // File attachments only — pure cid: inline images are rendered in the body
  const fileAtts = [];
  atts.forEach(function (a, idx) {
    if (a && a.content_id && (a.content_type || "").indexOf("image/") === 0) {
      return; // shown inline after cid substitution
    }
    fileAtts.push({ att: a, idx: idx });
  });

  let attachHtml = "";
  if (fileAtts.length) {
    attachHtml =
      '<div class="attach-section">' +
        "<h4>Attachments · " + fileAtts.length + "</h4>" +
        '<div class="attach-list">';
    fileAtts.forEach(function (item) {
      const a = item.att;
      attachHtml +=
        '<div class="attach-item">' +
          '<div class="attach-icon"><svg viewBox="0 0 24 24"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/></svg></div>' +
          '<div class="attach-info">' +
            '<div class="attach-name">' + escapeHtml(a.filename || "file") + "</div>" +
            '<div class="attach-size">' + formatBytes(a.size) + " · " + escapeHtml((a.content_type || "").split(";")[0]) + "</div>" +
          "</div>" +
          '<button type="button" class="btn btn-ghost btn-sm" data-att-idx="' + item.idx + '">Download</button>' +
        "</div>";
    });
    attachHtml += "</div></div>";
  }

  const subjectText = msg.subject || "(no subject)";
  $("#reader-body").html(
    '<div class="reader-subject" id="reader-subject">' + escapeHtml(subjectText) + "</div>" +
    '<button type="button" class="reader-subject-toggle" id="reader-subject-toggle">Show full subject</button>' +
    meta + bodyHtml + attachHtml
  );

  // Long-subject affordance: clamp by default, expand on demand
  requestAnimationFrame(function () {
    const subj = document.getElementById("reader-subject");
    const btn = document.getElementById("reader-subject-toggle");
    if (!subj || !btn) return;
    const clamped = subj.scrollHeight > subj.clientHeight + 2;
    if (clamped) {
      btn.classList.add("is-visible");
      btn.onclick = function () {
        const open = subj.classList.toggle("is-expanded");
        btn.textContent = open ? "Show less" : "Show full subject";
      };
    }
  });

  const readerEl = document.getElementById("reader-body");
  if (readerEl) {
    // Resolve cid: → data: then neutralize broken external imgs under CSP
    substituteCidImages(readerEl, atts);
    readerEl.querySelectorAll("img").forEach(function (img) {
      img.addEventListener("error", function () {
        if (img.dataset.broken === "1") return;
        img.dataset.broken = "1";
        img.classList.add("img-blocked");
        img.alt = img.alt || "Image unavailable";
      });
    });
  }

  $("#reader-body").find("button[data-att-idx]").each(function () {
    const idx = parseInt($(this).attr("data-att-idx"), 10);
    const att = atts[idx];
    if (!att || !att.data_b64) return;
    $(this).on("click", function (e) {
      e.stopPropagation();
      downloadBase64(att.data_b64, att.filename || "download", att.content_type || "application/octet-stream");
    });
  });
}

function sanitizeHtml(html) {
  const doc = new DOMParser().parseFromString(html, "text/html");
  doc.querySelectorAll("script, iframe, object, embed, form, link[rel=import], meta, base").forEach(function (n) {
    n.remove();
  });
  doc.querySelectorAll("*").forEach(function (el) {
    Array.from(el.attributes).forEach(function (attr) {
      const n = attr.name.toLowerCase();
      const v = (attr.value || "").trim().toLowerCase();
      if (n.startsWith("on")) {
        el.removeAttribute(attr.name);
        return;
      }
      if (
        (n === "href" || n === "src" || n === "xlink:href" || n === "action") &&
        (v.startsWith("javascript:") ||
          v.startsWith("vbscript:") ||
          v.startsWith("data:text/html"))
      ) {
        el.removeAttribute(attr.name);
        if (n === "href" && el.tagName === "A") {
          el.setAttribute("href", "#");
          el.setAttribute("title", "Blocked unsafe link");
        }
      }
    });
  });
  return doc.body.innerHTML;
}

function downloadBase64(b64, filename, mime) {
  try {
    const bin = atob(b64);
    const arr = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
    const blob = new Blob([arr], { type: mime });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(function () { URL.revokeObjectURL(url); }, 2000);
  } catch (e) {
    toast("Could not download file", "err");
  }
}

// Close reader on Escape
$(document).on("keydown", function (e) {
  if (e.key === "Escape") closeReader();
});

// ── Payment ──────────────────────────────────────────────
function openPayForSelected() {
  const t = TIERS[selectedPlanId];
  if (!t || t.is_paid !== true || !t.price_nch) { toast("The current NCH price is unavailable. Please retry shortly.", "warn"); return; }
  pendingUpgradePlan = selectedPlanId;
  openPayModal(t);
}

function openPayModal(tier) {
  pendingIntentId = null;
  pendingIntentAmount = null;
  pendingPaymentCheckout = null;
  $("#pay-title").text("Activate " + tier.label);
  $("#pay-sub").text("Preparing payment…");
  $("#pay-address").text("Generating unique payment address…");
  $("#pay-amount").html("…");
  $("#tx-hash").val("");
  $("#btn-copy-pay").removeClass("copied");
  // Invalidate any in-flight QR render from the previous checkout session.
  paymentQrRequestSequence += 1;
  paymentQrRenderPromise = null;
  paymentQrRenderedAddress = "";
  // Keep the frame and status nodes mounted; the renderer owns only the frame.
  $("#pay-qr-frame").empty().attr("aria-busy", "false");
  $("#pay-qr-status").text("A scannable payment code will appear when the address is ready.");
  $("#pay-qr-wrap").removeClass("open");
  $("#btn-qr-toggle").text("Show QR code").attr("aria-expanded", "false");
  // Design system: .overlay.open { display:flex }. Must set class so closePay can hide it.
  $("#pay-modal").addClass("open").css("display", "flex");
  const mailPlan = tier.id || selectedPlanId || pendingUpgradePlan;
  const mailScope = (mailRenewMode ? "renew_" : "purchase_") + mailPlan;
  const mailContext = mailRenewMode && currentMailboxToken ? String(currentMailboxToken) : "new";
  try {
    if (!window.NessPaymentCheckout) throw new Error("Payment recovery module unavailable");
    pendingPaymentCheckout = NessPaymentCheckout.begin("mail", mailScope, mailContext);
  } catch (e) {
    toast(e.message || "Payment recovery storage is unavailable. No payment was created.", "err");
    closePay();
    return;
  }
  $("#tx-hash").off("input.paymentResume").on("input.paymentResume", function () {
    try { NessPaymentCheckout.saveTx(pendingPaymentCheckout, this.value); } catch (e) {}
  });
  $.post("/api/payment/intent", { product: "mail", plan: mailPlan, checkout_key: pendingPaymentCheckout.checkout_key })
    .done(function (data) {
      if (!data || !data.success) {
        toast("We couldn't prepare your payment right now. Please try again shortly.", "err");
        closePay();
        return;
      }
      if (typeof data.pay_address !== "string" || !data.pay_address.trim()) {
        toast("We couldn't prepare your payment right now. Please try again shortly.", "err");
        closePay();
        return;
      }
      pendingPaymentCheckout = NessPaymentCheckout.saveIntent(pendingPaymentCheckout, data);
      pendingIntentId = data.intent_id;
      pendingIntentAmount = data.amount_nch;
      $("#tx-hash").val(pendingPaymentCheckout.tx_hash || "");
      var checkoutState = NessPaymentCheckout.state(data);
      var $verify = $("#btn-pay-confirm");
      $verify.prop("disabled", checkoutState === "closed");
      if (checkoutState === "paid") {
        $verify.text("Recover mailbox");
        $("#pay-sub").text("This intent is already settled. Paste the SAME original transaction hash and verify to retrieve the exact mailbox result. Do not send another payment.");
      } else if (checkoutState === "recover") {
        $verify.text("Recover payment");
        $("#pay-sub").text("This request expired for new transfers. Its original xPub address is still bound to this intent. If you already paid, paste the SAME TXID to recover it. Do not send another payment.");
      } else if (checkoutState === "closed") {
        $verify.text("Verification unavailable");
        $("#pay-sub").text("This payment request is closed and its address cannot be safely recovered. Do not pay again. Contact support with the original transaction details.");
      } else {
        $verify.text("Verify payment");
        $("#pay-sub").text("Send exactly " + exactNch(data.amount_nch) + " NCH to the PrivateNess payment address below, then paste the transaction hash.");
      }
      $("#pay-address").text(data.pay_address);
      renderExactNchAmount("#pay-amount", data.amount_nch);
      renderPayQr(data.pay_address);
    })
    .fail(function (xhr) {
      // Never surface backend exception text or infrastructure diagnostics to customers.
      var msg = xhr && xhr.status === 429
        ? "Please wait a moment before trying again."
        : "We couldn't prepare your payment right now. Please try again shortly.";
      toast(msg, "err");
      closePay();
    });
}


function explorerFailMessage(d) {
  if (typeof navigator !== "undefined" && navigator.onLine === false) {
    return "No internet connection — verify your network and try again";
  }
  if (d && d.connectivity === "offline") {
    return d.error || "No internet connection — verify your network and try again";
  }
  if (d && d.connectivity === "explorer_down") {
    return (d.error || "PrivateNess explorer is down") + " — payments cannot be verified right now";
  }
  if (d && d.error) return d.error;
  return "PrivateNess explorer is down — payments cannot be verified right now";
}

function closePay() {
  // Always clear both class and inline display (open path used to set display:flex only).
  $("#pay-modal").removeClass("open").stop(true, true).hide().css("display", "none");
  paymentQrRequestSequence += 1;
  paymentQrRenderPromise = null;
  paymentQrRenderedAddress = "";
  pendingUpgradePlan = null;
  mailRenewMode = false;
  pendingIntentId = null;
  pendingIntentAmount = null;
}

function copyPayAddress() {
  const addr = ($("#pay-address").text() || "").trim();
  if (!addr || addr === "—") return;
  function markBtn() {
    const $b = $("#btn-copy-pay");
    $b.addClass("copied");
    setTimeout(function () { $b.removeClass("copied"); }, 1600);
  }
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(addr).then(function () {
      toast("Payment address copied", "ok");
      markBtn();
    }).catch(function () {
      fallbackCopy(addr);
      markBtn();
    });
  } else {
    fallbackCopy(addr);
    markBtn();
  }
}

function fallbackCopy(text) {
  const $tmp = $("<textarea>").val(text).css({ position: "fixed", left: "-9999px" }).appendTo("body");
  $tmp[0].select();
  try { document.execCommand("copy"); toast("Payment address copied", "ok"); }
  catch (e) { toast("Could not copy", "err"); }
  $tmp.remove();
}

let paymentQrRenderedAddress = "";
let paymentQrRenderPromise = null;
let paymentQrRequestSequence = 0;

function setPaymentQrStatus(message, state) {
  const $status = $("#pay-qr-status");
  if (!$status.length) return;
  $status.text(String(message || ""));
  $status.attr("data-state", state || "info");
}

function _parseGeneratedPaymentQrSvg(svgText) {
  if (typeof DOMParser === "undefined") throw new Error("SVG parsing is unavailable");
  const parsed = new DOMParser().parseFromString(String(svgText || ""), "image/svg+xml");
  if (!parsed || parsed.querySelector("parsererror")) throw new Error("QR SVG could not be parsed");
  const source = parsed.documentElement;
  if (!source || String(source.localName).toLowerCase() !== "svg") {
    throw new Error("QR renderer returned an invalid image");
  }

  // qrcode 1.5.3 emits one SVG root and path elements only. Keep this strict
  // allow-list so no active/external SVG content can enter the payment DOM.
  const rootAttrs = new Set(["xmlns", "width", "height", "viewBox", "shape-rendering"]);
  const pathAttrs = new Set(["fill", "stroke", "d"]);
  for (const attr of Array.from(source.attributes || [])) {
    if (!rootAttrs.has(attr.name)) throw new Error("Unexpected QR SVG root attribute");
  }
  const children = Array.from(source.children || []);
  if (!children.length || children.some(node => String(node.localName).toLowerCase() !== "path")) {
    throw new Error("Unexpected QR SVG content");
  }
  for (const path of children) {
    for (const attr of Array.from(path.attributes || [])) {
      if (!pathAttrs.has(attr.name)) throw new Error("Unexpected QR SVG path attribute");
      if (attr.name === "d" && !/^[0-9MmHhVvZz.,\s-]+$/.test(attr.value)) {
        throw new Error("Invalid QR path data");
      }
      if ((attr.name === "fill" || attr.name === "stroke") &&
          !/^(?:#[0-9a-fA-F]{3,8}|none)$/.test(attr.value)) {
        throw new Error("Invalid QR color");
      }
    }
  }
  const safe = document.importNode ? document.importNode(source, true) : source.cloneNode(true);
  safe.classList.add("payment-qr-ready");
  safe.setAttribute("role", "img");
  safe.setAttribute("aria-label", "Scannable QR code for the NESS payment address");
  return safe;
}

function renderPayQr(address) {
  const $frame = $("#pay-qr-frame");
  const addr = String(address || "").trim();
  if (!$frame.length || !addr || /generating|preparing|—/i.test(addr)) {
    setPaymentQrStatus("The payment address is not ready yet.", "error");
    return Promise.resolve(false);
  }
  if (paymentQrRenderedAddress === addr && $frame.find(".payment-qr-ready").length) {
    return Promise.resolve(true);
  }
  if (paymentQrRenderedAddress === addr && paymentQrRenderPromise) return paymentQrRenderPromise;

  const requestId = ++paymentQrRequestSequence;
  const isCurrent = () => requestId === paymentQrRequestSequence &&
    String($("#pay-address").text() || "").trim() === addr;
  paymentQrRenderedAddress = addr;
  $frame.empty().attr("aria-busy", "true");
  setPaymentQrStatus("Preparing a scannable payment code…", "loading");

  paymentQrRenderPromise = (async function () {
    if (!window.QRCode) throw new Error("The local QR generator did not load");
    const options = {
      width: 280,
      margin: 4,
      color: { dark: "#0A0A0A", light: "#FFFFFF" },
      errorCorrectionLevel: "H"
    };

    // Render the locally generated SVG inline. This avoids a data-URI image
    // load dependency that can stall in some installed mobile browser shells.
    if (typeof window.QRCode.toString === "function") {
      try {
        const svgText = await window.QRCode.toString(
          addr, Object.assign({ type: "svg" }, options)
        );
        if (!isCurrent()) return false;
        const safeSvg = _parseGeneratedPaymentQrSvg(svgText);
        $frame.empty().append(safeSvg).attr("aria-busy", "false");
        setPaymentQrStatus("Ready to scan. Confirm the receiving address in your wallet.", "ready");
        return true;
      } catch (_) {
        // Fall through to the local canvas renderer below.
      }
    }

    if (typeof window.QRCode.toCanvas === "function") {
      const canvas = document.createElement("canvas");
      canvas.setAttribute("role", "img");
      canvas.setAttribute("aria-label", "Scannable QR code for the NESS payment address");
      await window.QRCode.toCanvas(canvas, addr, options);
      if (!isCurrent()) return false;
      canvas.classList.add("payment-qr-ready");
      $frame.empty().append(canvas).attr("aria-busy", "false");
      setPaymentQrStatus("Ready to scan. Confirm the receiving address in your wallet.", "ready");
      return true;
    }
    throw new Error("No supported local QR renderer is available");
  })().catch(function () {
    if (!isCurrent()) return false;
    $frame.empty().attr("aria-busy", "false");
    paymentQrRenderedAddress = "";
    setPaymentQrStatus("The payment code could not be displayed. You can still copy the address above.", "error");
    return false;
  }).finally(function () {
    if (requestId === paymentQrRequestSequence) paymentQrRenderPromise = null;
  });
  return paymentQrRenderPromise;
}

function togglePayQr() {
  const $wrap = $("#pay-qr-wrap");
  const $button = $("#btn-qr-toggle");
  if ($wrap.hasClass("open")) {
    $wrap.removeClass("open");
    $button.text("Show QR code").attr("aria-expanded", "false");
    return;
  }
  const addr = String($("#pay-address").text() || "").trim();
  if (!addr || /generating|preparing|—/i.test(addr)) {
    setPaymentQrStatus("The payment address is still being prepared.", "loading");
    toast("Your payment address is not ready yet. Please wait a moment.", "warn");
    return;
  }
  $wrap.addClass("open");
  $button.text("Hide QR code").attr("aria-expanded", "true");
  renderPayQr(addr);
}

// Bind the payment QR control directly after its markup has been parsed.
// This keeps the action independent of inline handlers and event-target quirks.
(function bindPaymentQrControl() {
  const button = document.getElementById("btn-qr-toggle");
  if (!button || button.dataset.paymentQrBound === "1") return;
  button.dataset.paymentQrBound = "1";
  button.addEventListener("click", function (event) {
    event.preventDefault();
    togglePayQr();
  });
})();

function paymentVerificationFailureMessage(xhr) {
  const status = Number(xhr && xhr.status) || 0;
  // navigator.onLine is only a hint. A real HTTP response always wins: some
  // Android/browser combinations report offline while a service/proxy still
  // returns an HTTP business status such as 402.
  if (status === 0) {
    const offline = typeof navigator !== "undefined" && navigator.onLine === false;
    return offline
      ? "No internet connection. Check your connection and retry with the same transaction hash. Do not send another payment."
      : "NESS Pay could not reach the payment service. Keep the same transaction hash and retry shortly.";
  }

  let body = xhr && xhr.responseJSON && typeof xhr.responseJSON === "object"
    ? xhr.responseJSON : null;
  if (!body && xhr && typeof xhr.responseText === "string" && xhr.responseText) {
    try {
      const parsed = JSON.parse(xhr.responseText);
      if (parsed && typeof parsed === "object") body = parsed;
    } catch (error) { /* A non-JSON HTTP response is handled by status below. */ }
  }

  if (body) {
    if (body.explorer_ok === false) return explorerFailMessage(body);
    if (body.error === "payment_verification_unavailable" && typeof body.message === "string") {
      const reference = body.reference ? " Reference: " + String(body.reference).slice(0, 24) : "";
      return body.message + reference;
    }
    if (typeof body.message === "string" && body.message.trim()) return body.message.trim();
    const known = {
      transaction_not_found: "We couldn't find this transfer on the network yet. Check that your wallet broadcast it and retry with the same transaction hash.",
      transaction_status_unavailable: "The network has not confirmed the status of this transfer yet. Keep the same transaction hash and try again shortly.",
      transaction_unconfirmed: "Your transfer has been found but is not confirmed yet. Keep the same transaction hash and retry after confirmation.",
      transaction_inclusion_pending: "The network has not completed the confirmation record for this transfer yet. Keep the same transaction hash and retry shortly.",
      confirmations_pending: "Your transfer has not reached the required confirmation depth. Keep the same transaction hash and retry later.",
      payment_address_mismatch: "This transfer does not show a payment to the address created for this order. Check the destination before making another transfer.",
      payment_amount_insufficient: "The amount received is below the amount required for this order. Keep this transaction hash and contact support before paying again.",
      payment_amount_mismatch: "The amount in this transfer does not match this order. Keep this transaction hash and contact support before paying again."
    };
    const code = String(body.code || body.error || "");
    if (known[code]) return known[code];
    if (code === "payment_verification_unavailable") {
      return "We couldn't verify this transfer yet. Keep the same transaction hash; do not send another payment. Please retry shortly.";
    }
  }

  if (status === 402) {
    return "This transfer has not met the payment requirements yet. Keep the same transaction hash and review the confirmation details before trying again. Do not send another payment.";
  }
  if (status === 404) {
    return "We couldn't find this transfer on the network yet. Check that your wallet broadcast it and retry with the same transaction hash.";
  }
  if (status === 409) {
    return "This transaction has already been used for a payment. Do not send another transfer; contact support if you believe this is incorrect.";
  }
  if (status === 410) {
    return "This payment request has expired. Keep your transaction hash and contact support before creating another payment.";
  }
  if (status === 429) {
    return "Too many verification attempts. Wait briefly, then retry with the same transaction hash.";
  }
  if (status >= 500) {
    return "We couldn't verify this transfer right now. Keep the same transaction hash; do not send another payment. Please retry shortly.";
  }
  return "The payment details could not be accepted. Check the transaction hash and payment request.";
}

function confirmPay() {
  const tx = ($("#tx-hash").val() || "").trim();
  if (!/^[0-9a-f]{64}$/i.test(tx)) {
    toast("Enter the complete 64-character transaction hash from your wallet.", "warn");
    $("#tx-hash").trigger("focus");
    return;
  }
  if (mailRenewMode && currentMailboxToken) {
    if (!pendingIntentId) {
      toast("Payment session expired — reopen payment", "warn");
      return;
    }
    const planId = selectedPlanId || currentPlanId;
    const $btn = $("#pay-modal .modal-actions .btn:not(.btn-ghost)");
    const prevLabel = $btn.text();
    try { NessPaymentCheckout.saveTx(pendingPaymentCheckout, tx); } catch (e) {}
    setPayBtnBusy($btn, true); $btn.html('<span class="btn-spinner" aria-hidden="true"></span> Renewing…');
    NessPaymentCheckout.verifyWithRetry(function () {
      return $.post("/api/mailbox/renew", {
        token: currentMailboxToken,
        plan: planId,
        tx_hash: tx,
        intent_id: pendingIntentId,
      });
    }, {
      maxAttempts: 3,
      onAttempt: function (attempt, maxAttempts) {
        $btn.text("Checking transfer (" + attempt + "/" + maxAttempts + ")…");
      }
    }).then(function (data) {
      setPayBtnBusy($btn, false, prevLabel);
      if (!data || !data.success) {
        toast((data && data.error) || "Renew failed", "err");
        return;
      }
      mailRenewMode = false;
      try { NessPaymentCheckout.clear(pendingPaymentCheckout); } catch (e) {}
      pendingPaymentCheckout = null;
      closePay();
      if (data.expires_at) startTimer(data.expires_at);
      if (data.plan) {
        currentPlanId = data.plan;
        selectedPlanId = data.plan;
        var t = TIERS[data.plan];
        if (t) {
          $("#plan-badge").text(t.label).attr("class", "badge " + t.badge_class);
        }
      }
      toast("Mailbox renewed · remaining time kept", "ok");
      try { sessionStorage.removeItem("ness_pay_intent_mail"); } catch (e) {}
    }).catch(function (xhr) {
      setPayBtnBusy($btn, false, prevLabel);
      toast(paymentVerificationFailureMessage(xhr), "err");
    });
    return;
  }
  const planId = pendingUpgradePlan || selectedPlanId;
  const tier = TIERS[planId];
  if (!tier) {
    toast("Invalid plan", "err");
    return;
  }

  const $btn = $("#pay-modal .modal-actions .btn:not(.btn-ghost)");
  const prevLabel = $btn.text();
  setPayBtnBusy($btn, true);

  if (!pendingPaymentCheckout) {
    try {
      const _scope = (mailRenewMode ? "renew_" : "purchase_") + planId;
      const _context = mailRenewMode && currentMailboxToken ? String(currentMailboxToken) : "new";
      pendingPaymentCheckout = NessPaymentCheckout.read("mail", _scope, _context);
    } catch (e) {}
  }
  if (!pendingIntentId && pendingPaymentCheckout) {
    pendingIntentId = pendingPaymentCheckout.intent_id;
    pendingIntentAmount = pendingPaymentCheckout.amount_nch;
  }
  if (!pendingIntentId) {
    toast("Payment session expired — reopen the payment dialog", "warn");
    setPayBtnBusy($btn, false, prevLabel);
    return;
  }
  const payload = {
    plan: planId,
    tx_hash: tx,
    amount: pendingIntentAmount || 0,
    intent_id: pendingIntentId,
  };
  if (currentMailboxToken) {
    payload.token = currentMailboxToken;
  }
  if (tier.custom_address) {
    const local = ($("#custom-local").val() || "").trim().toLowerCase();
    if (local) payload.custom_local = local;
  }
  try { NessPaymentCheckout.saveTx(pendingPaymentCheckout, tx); } catch (e) {}

  NessPaymentCheckout.verifyWithRetry(
    function () { return $.post("/api/payment/verify", payload); },
    {
      maxAttempts: 3,
      onAttempt: function (attempt, maxAttempts) {
        $btn.text("Checking transfer (" + attempt + "/" + maxAttempts + ")…");
      }
    }
  )
    .then(function (data) {
      setPayBtnBusy($btn, false, prevLabel);
      if (!data.success) {
        if (data.explorer_ok === false) {
          toast(explorerFailMessage(data), "err");
        } else {
          toast(data.error || "Payment verification failed", "err");
        }
        return;
      }
      try { NessPaymentCheckout.clear(pendingPaymentCheckout); } catch (e) {}
      pendingPaymentCheckout = null;
      closePay();
      try { sessionStorage.removeItem("ness_pay_intent_mail"); } catch (e) {}
      toast("Payment verified on-chain · " + compactNch(data.hours_received || pendingIntentAmount || 0) + " NCH", "ok");
      if (data.token && !currentMailboxToken) {
        activateMailboxUI(data);
      } else {
        currentPlanId = data.plan;
        selectedPlanId = data.plan;
        if (data.token) currentMailboxToken = data.token;
        $("#plan-badge")
          .text(data.plan_label)
          .attr("class", "badge " + data.badge_class);
        $("#cap-label").text(data.max_messages + " msg capacity");
        if (data.address) $("#email-address").text(data.address);
        startTimer(data.expires_at);
        renderPlans();
        updateCreateButton();
        saveSession({
          token: currentMailboxToken,
          address: data.address || $("#email-address").text(),
          plan: data.plan,
          plan_label: data.plan_label,
          badge_class: data.badge_class,
          max_messages: data.max_messages,
          expires_at: data.expires_at,
        });
      }
    })
    .catch(function (xhr) {
      setPayBtnBusy($btn, false, prevLabel);
      const msg = paymentVerificationFailureMessage(xhr);
      toast(msg, "err");
    });
}

// ── Copy ─────────────────────────────────────────────────
function copyAddress() {
  const t = $("#email-address").text();
  if (!t || t.startsWith("(")) return;
  if (navigator.clipboard) {
    navigator.clipboard.writeText(t).then(() => toast("Address copied", "ok"));
  } else {
    const $tmp = $("<input>").val(t).appendTo("body").select();
    document.execCommand("copy");
    $tmp.remove();
    toast("Address copied", "ok");
  }
}

// ── Status ───────────────────────────────────────────────
function refreshStatus() {
  $.getJSON("/api/status")
    .done(function (d) {
      if (d.smtp_enabled) {
        $("#smtp-dot").removeClass("offline").addClass("online");
        $("#smtp-label").text("Reception online · " + d.domain);
      } else {
        $("#smtp-dot").removeClass("online").addClass("offline");
        $("#smtp-label").text("Reception offline (SMTP not installed)");
      }
    })
    .fail(function () {
      $("#smtp-label").text("Status unavailable");
    });
}

// ── Boot ─────────────────────────────────────────────────
$(function () {
  renderPlans();
  loadMailCatalogPrices();
  refreshStatus();
  setInterval(refreshStatus, 30000);

  // Restore active mailbox after refresh / navigation
  restoreSession();
});


/* ── Renew mailbox (remaining + plan TTL) ── */
var mailRenewMode = false;
$(document).on("click", "#btn-renew-mail", function () {
  if (!currentMailboxToken) {
    toast("No active mailbox", "warn");
    return;
  }
  var planId = currentPlanId || selectedPlanId;
  var tier = TIERS[planId];
  if (!tier || tier.is_paid !== true || !tier.price_nch) {
    tier = null;
    Object.keys(TIERS).forEach(function (k) {
      var candidate = TIERS[k];
      if (candidate && candidate.is_paid === true && /^\d+$/.test(String(candidate.price_nch || "")) &&
          (!tier || BigInt(candidate.price_nch) < BigInt(tier.price_nch))) {
        planId = k; tier = candidate;
      }
    });
  }
  if (!tier || tier.is_paid !== true || !tier.price_nch) {
    toast("Renew requires a paid plan", "warn");
    return;
  }
  selectedPlanId = planId;
  mailRenewMode = true;
  openPayModal(tier);
});

// Hook confirmPay for renew — patch after confirmPay definition
