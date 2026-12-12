/* NESS Storage — private vault; plan-first; encrypted drafts; no restore after intentional clear */
function compactNch(value) { return window.NessPaymentCheckout ? NessPaymentCheckout.formatNchCompact(value) : String(value == null ? "—" : value).replace(/\B(?=(\d{3})+(?!\d))/g, ","); }
function exactNch(value) { return window.NessPaymentCheckout ? NessPaymentCheckout.formatNchExact(value) : String(value == null ? "—" : value).replace(/\B(?=(\d{3})+(?!\d))/g, ","); }
function renderStorageExactAmount(value) { var raw=String(value == null ? "" : value).trim(); if(!/^\d+$/.test(raw) || /^0+$/.test(raw)) throw new Error("Invalid exact NCH amount returned by payment service."); el("pay-amount").setAttribute("data-amount-nch", raw); el("pay-amount").innerHTML = exactNch(raw) + " <span>NCH</span>"; }
(function () {
  "use strict";

  var PLAN_ORDER = ["spark", "flash", "day", "week", "month"];
  var selectedPlanId = "spark";
  var selectedFiles = [];
  var pendingIntentId = null;
  var pendingIntentAmount = null;
  var activePaymentCheckout = null;
  var STG_DRAFT_KEY = "ness_stg_draft_v1";
  var STG_IDB_NAME = "ness_stg_idb";
  var STG_IDB_STORE = "files";
  var STG_INTENT_KEY = "ness_pay_intent_storage";
  var draftRestoring = false;

  function el(id) { return document.getElementById(id); }

  function setPayBtnBusy(btn, busy, idleLabel) {
    if (!btn) return;
    if (busy) {
      if (!btn.getAttribute("data-idle-label")) btn.setAttribute("data-idle-label", btn.textContent);
      btn.disabled = true;
      btn.classList.add("is-busy");
      btn.innerHTML = '<span class="btn-spinner" aria-hidden="true"></span> Verifying…';
    } else {
      btn.disabled = false;
      btn.classList.remove("is-busy");
      btn.textContent = idleLabel || btn.getAttribute("data-idle-label") || "Verify & store";
    }
  }



  function toast(msg, type) {
    type = type || "ok";
    var root = el("toasts");
    if (!root) return;
    var node = document.createElement("div");
    node.className = "toast " + type;
    node.textContent = msg;
    root.appendChild(node);
    requestAnimationFrame(function () { node.classList.add("show"); });
    setTimeout(function () {
      node.classList.remove("show");
      setTimeout(function () { if (node.parentNode) node.parentNode.removeChild(node); }, 280);
    }, 3800);
  }

  function escapeHtml(s) {
    return String(s || "")
      .replace(/&/g, "&amp;").replace(/</g, "&lt;")
      .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }

  function formatBytes(n) {
    n = Number(n) || 0;
    if (n < 1024) return n + " B";
    if (n < 1024 * 1024) return (n / 1024).toFixed(1) + " KB";
    return (n / (1024 * 1024)).toFixed(2) + " MB";
  }

  function formatQuotaMb(mb) {
    mb = Number(mb) || 0;
    if (mb >= 1024) return (mb / 1024).toFixed(mb % 1024 === 0 ? 0 : 1) + " GB";
    return mb + " MB";
  }

  function formatPrice(tier) {
    if (!tier || tier.is_paid !== true) return "Free";
    return tier.price_nch && /^\d+$/.test(String(tier.price_nch))
      ? compactNch(tier.price_nch) + " NCH" : "NCH price unavailable";
  }

  function loadStorageCatalogPrices() {
    if (!window.NessPaymentCheckout) return Promise.resolve(false);
    Object.keys(TIERS || {}).forEach(function (id) { if (TIERS[id].is_paid) TIERS[id].price_nch_status = "loading"; });
    renderPlans();
    return NessPaymentCheckout.loadCatalogPrices("storage").then(function (quotes) {
      Object.keys(TIERS || {}).forEach(function (id) {
        var quote=quotes[id] || {};
        TIERS[id].price_nch = quote.status === "quoted" ? String(quote.amount_nch) : null;
        TIERS[id].price_nch_status = quote.status || "unavailable";
      });
      renderPlans(); return true;
    }).catch(function () {
      Object.keys(TIERS || {}).forEach(function (id) { if (TIERS[id].is_paid) TIERS[id].price_nch_status = "unavailable"; });
      renderPlans(); return false;
    });
  }

  function formatRemain(iso) {
    if (!iso) return "—";
    var ms = new Date(iso).getTime() - Date.now();
    if (ms <= 0) return "Expired";
    var s = Math.floor(ms / 1000), m = Math.floor(s / 60), h = Math.floor(m / 60), d = Math.floor(h / 24);
    if (d > 0) return d + "d " + (h % 24) + "h";
    if (h > 0) return h + "h " + (m % 60) + "m";
    return (m % 60) + "m";
  }

  function deviceId() {
    if (window.NessVault && NessVault.deviceId) return NessVault.deviceId();
    try {
      var id = localStorage.getItem("ness-device-id");
      if (id && /^[A-Za-z0-9_\-]{16,64}$/.test(id)) return id;
      if (!window.crypto || typeof crypto.getRandomValues !== "function") return "anon";
      var bytes = new Uint8Array(24);
      crypto.getRandomValues(bytes);
      id = Array.prototype.map.call(bytes, function (b) { return b.toString(16).padStart(2, "0"); }).join("");
      localStorage.setItem("ness-device-id", id);
      return id;
    } catch (e) { return "anon"; }
  }

  function ajaxHeaders() {
    return { "X-Device-Id": deviceId(), "X-Requested-With": "XMLHttpRequest" };
  }

  function ensureVault() {
    if (window.__NESS_SUITE_VAULT_ORPHANED) return Promise.reject(new Error("An existing encrypted NESS SUITE vault could not be unlocked in this storage context. Restore it before creating new encrypted data."));
    if (!window.NessVault) return Promise.reject(new Error("Vault unavailable"));
    return NessVault.ensureVault().then(function (r) {
      if (r && r.ok === false && r.needPassphrase) {
        throw new Error("Unlock your NESS vault to use private storage");
      }
      if (!NessVault.isUnlocked()) throw new Error("Vault locked");
      return r;
    });
  }

  function showOnly(id) {
    ["plans-card", "compose-card", "library-card"].forEach(function (c) {
      var n = el(c);
      if (n) n.style.display = c === id ? "" : "none";
    });
  }

  function orderedPlanIds() {
    var ids = PLAN_ORDER.filter(function (id) { return TIERS[id]; });
    Object.keys(TIERS || {}).forEach(function (id) {
      if (ids.indexOf(id) < 0) ids.push(id);
    });
    return ids;
  }

  function renderPlans() {
    var root = el("plans");
    if (!root || typeof TIERS === "undefined") return;
    root.innerHTML = "";
    orderedPlanIds().forEach(function (id) {
      var t = TIERS[id];
      var btn = document.createElement("button");
      btn.type = "button";
      btn.className = "plan" + (id === selectedPlanId ? " selected" : "");
      btn.setAttribute("data-plan", id);
      btn.innerHTML =
        '<span class="badge ' + escapeHtml(t.badge_class || "") + '">' + escapeHtml(t.label || id) + "</span>" +
        '<span class="plan-price">' + escapeHtml(formatPrice(t)) + "</span>" +
        '<span class="plan-meta">' + escapeHtml(formatQuotaMb(t.max_size_mb)) + (Number(t.max_objects) > 0 ? " · " + escapeHtml(String(t.max_objects)) + " objects" : " · unlimited files") + "</span>" +
        '<span class="plan-tag">' + escapeHtml(t.tagline || "") + "</span>";
      btn.addEventListener("click", function () {
        selectedPlanId = id;
        renderPlans();
      });
      root.appendChild(btn);
    });
  }

  /* ── IndexedDB encrypted file draft (mirrors Burn rules) ── */
  function idbOpen() {
    return new Promise(function (resolve) {
      if (!window.indexedDB) return resolve(null);
      var req = indexedDB.open(STG_IDB_NAME, 1);
      req.onupgradeneeded = function () {
        var db = req.result;
        if (!db.objectStoreNames.contains(STG_IDB_STORE)) {
          db.createObjectStore(STG_IDB_STORE);
        }
      };
      req.onsuccess = function () { resolve(req.result); };
      req.onerror = function () { resolve(null); };
    });
  }

  async function idbSaveFiles(files) {
    var db = await idbOpen();
    if (!db) return;
    if (window.NessVault && !NessVault.isUnlocked()) await NessVault.ensureVault();
    var payloads = [];
    for (var i = 0; i < files.length; i++) {
      var f = files[i];
      var buf = await f.arrayBuffer();
      if (!window.NessVault || !NessVault.isUnlocked()) continue;
      var sealed = await NessVault.encryptArrayBuffer(buf);
      payloads.push({
        name: f.name,
        type: f.type || "application/octet-stream",
        lastModified: f.lastModified || Date.now(),
        sealed: sealed,
      });
    }
    return new Promise(function (resolve) {
      var tx = db.transaction(STG_IDB_STORE, "readwrite");
      tx.objectStore(STG_IDB_STORE).put({ v: 1, enc: true, files: payloads }, "draft_files");
      tx.oncomplete = function () { resolve(); };
      tx.onerror = function () { resolve(); };
    });
  }

  async function idbLoadFiles() {
    var db = await idbOpen();
    if (!db) return [];
    if (window.NessVault && !NessVault.isUnlocked()) await NessVault.ensureVault();
    return new Promise(function (resolve) {
      var tx = db.transaction(STG_IDB_STORE, "readonly");
      var req = tx.objectStore(STG_IDB_STORE).get("draft_files");
      req.onsuccess = async function () {
        var row = req.result;
        if (!row || !row.files || !row.files.length) return resolve([]);
        var out = [];
        for (var i = 0; i < row.files.length; i++) {
          var item = row.files[i];
          try {
            var buf = await NessVault.decryptToArrayBuffer(item.sealed);
            out.push(new File([buf], item.name, {
              type: item.type || "application/octet-stream",
              lastModified: item.lastModified || Date.now(),
            }));
          } catch (e) {}
        }
        resolve(out);
      };
      req.onerror = function () { resolve([]); };
    });
  }

  async function idbClearFiles() {
    var db = await idbOpen();
    if (!db) return;
    return new Promise(function (resolve) {
      var tx = db.transaction(STG_IDB_STORE, "readwrite");
      tx.objectStore(STG_IDB_STORE).delete("draft_files");
      tx.oncomplete = function () { resolve(); };
      tx.onerror = function () { resolve(); };
    });
  }

  function clearStorageDraft() {
    try { localStorage.removeItem(STG_DRAFT_KEY); } catch (e) {}
    idbClearFiles().catch(function () {});
  }

  function saveStorageDraft() {
    if (draftRestoring || window.__NESS_SUITE_VAULT_ORPHANED) return;
    (async function () {
      try {
        if (window.NessVault && !NessVault.isUnlocked()) {
          await NessVault.ensureVault();
        }
        var label = (el("obj-label") && el("obj-label").value) || "";
        var hasContent = selectedFiles.length > 0 || (label && label.trim());
        // Only persist when there is meaningful content (Burn I-3 pattern)
        if (!hasContent) {
          clearStorageDraft();
          return;
        }
        var payload = {
          plan: selectedPlanId,
          label: label,
          stage: "compose",
          saved_at: Date.now(),
        };
        if (window.NessVault && NessVault.isUnlocked()) {
          var sealed = await NessVault.encryptJson(payload);
          localStorage.setItem(STG_DRAFT_KEY, JSON.stringify({ v: 1, enc: true, sealed: sealed }));
        }
        await idbSaveFiles(selectedFiles);
      } catch (e) {}
    })();
  }

  async function restoreStorageDraft() {
    var draft = null;
    try {
      var raw = JSON.parse(localStorage.getItem(STG_DRAFT_KEY) || "null");
      if (raw && raw.enc && raw.sealed) {
        if (!localStorage.getItem("ness_vault_meta_v1")) {
          if (window.NESS_SUITE_REPORT_STORAGE_ISSUE) NESS_SUITE_REPORT_STORAGE_ISSUE("NESS Storage", "An encrypted draft exists, but this app context does not contain its vault metadata. The draft was preserved.");
          return false;
        }
        if (window.NessVault && !NessVault.isUnlocked()) {
          var unlocked = await NessVault.ensureVault();
          if (!unlocked || !unlocked.ok || !NessVault.isUnlocked()) {
            if (window.NESS_SUITE_REPORT_STORAGE_ISSUE) NESS_SUITE_REPORT_STORAGE_ISSUE("NESS Storage", "The local vault could not be unlocked. The encrypted draft and files were preserved.");
            return false;
          }
        }
        if (window.NessVault && NessVault.isUnlocked()) draft = await NessVault.decryptJson(raw.sealed);
      }
    } catch (e) {
      if (window.NESS_SUITE_REPORT_STORAGE_ISSUE) NESS_SUITE_REPORT_STORAGE_ISSUE("NESS Storage", "An encrypted draft could not be unlocked. Its stored bytes were preserved.");
      draft = null;
    }
    if (!draft || !draft.plan || !TIERS[draft.plan]) return false;

    var files = [];
    try { files = await idbLoadFiles(); } catch (e) { files = []; }
    var label = draft.label || "";
    var hasContent = (files && files.length) || (label && String(label).trim());
    if (!hasContent) {
      clearStorageDraft();
      return false;
    }

    draftRestoring = true;
    selectedPlanId = draft.plan;
    selectedFiles = files || [];
    renderPlans();
    if (el("obj-label")) el("obj-label").value = label;
    var t = TIERS[selectedPlanId] || {};
    if (el("compose-plan-hint")) {
      el("compose-plan-hint").textContent =
        (t.label || selectedPlanId) + " · " + (t.max_size_mb || 0) + " MB · " + formatPrice(t);
    }
    renderFileList();
    showOnly("compose-card");
    draftRestoring = false;
    return true;
  }

  function renderFileList() {
    var ul = el("file-list");
    if (!ul) return;
    ul.innerHTML = "";
    selectedFiles.forEach(function (f, i) {
      var li = document.createElement("li");
      li.innerHTML =
        '<span class="file-name">' + escapeHtml(f.name) + "</span>" +
        '<span class="file-size">' + escapeHtml(formatBytes(f.size)) + "</span>" +
        '<button type="button" class="btn btn-ghost btn-sm rm" data-i="' + i + '" aria-label="Remove">×</button>';
      ul.appendChild(li);
    });
    ul.querySelectorAll(".rm").forEach(function (btn) {
      btn.addEventListener("click", function () {
        selectedFiles.splice(parseInt(btn.getAttribute("data-i"), 10), 1);
        renderFileList();
        saveStorageDraft();
      });
    });
    var pub = el("btn-publish");
    if (pub) pub.disabled = !selectedFiles.length;
  }

  function addFiles(list) {
    var t = TIERS[selectedPlanId] || {};
    var maxN = Number(t.max_objects);
    if (!maxN || maxN < 0 || !isFinite(maxN)) maxN = Infinity;
    var maxBytes = (Number(t.max_size_mb) || 5) * 1024 * 1024;
    var total = selectedFiles.reduce(function (s, f) { return s + f.size; }, 0);
    Array.prototype.forEach.call(list || [], function (f) {
      if (selectedFiles.length >= maxN) {
        toast("At most " + maxN + " file(s) for this plan", "warn");
        return;
      }
      if (total + f.size > maxBytes) {
        toast("Exceeds " + t.max_size_mb + " MB", "warn");
        return;
      }
      selectedFiles.push(f);
      total += f.size;
    });
    renderFileList();
    saveStorageDraft();
  }

  function loadLibrary() {
    fetch("/api/storage/mine", { headers: ajaxHeaders(), credentials: "same-origin" })
      .then(function (r) { return r.json(); })
      .then(function (data) {
        var items = (data && data.items) || [];
        var ul = el("library-list");
        var empty = el("library-empty");
        if (!ul) return;
        ul.innerHTML = "";
        if (!items.length) {
          if (empty) empty.style.display = "";
          return;
        }
        if (empty) empty.style.display = "none";
        items.forEach(function (it) {
          var li = document.createElement("li");
          var names = (it.files || []).map(function (f) { return f.filename; }).join(", ");
          li.innerHTML =
            '<div class="lib-main">' +
              '<span class="file-name">' + escapeHtml(it.label || names || it.token) + "</span>" +
              '<span class="file-size">' + escapeHtml(formatBytes(it.total_bytes)) +
                " · " + escapeHtml(formatRemain(it.expires_at)) + "</span>" +
            "</div>" +
            '<button type="button" class="btn btn-sm lib-dl" data-token="' + escapeHtml(it.token) + '">Download</button>' +
            '<button type="button" class="btn btn-ghost btn-sm lib-renew" data-token="' + escapeHtml(it.token) + '" data-plan="' + escapeHtml(it.plan || "") + '">Renew</button>' +
            '<button type="button" class="btn btn-ghost btn-sm lib-del" data-token="' + escapeHtml(it.token) + '" aria-label="Delete">Delete</button>';
          ul.appendChild(li);
        });
        ul.querySelectorAll(".lib-dl").forEach(function (btn) {
          btn.addEventListener("click", function () { downloadObject(btn.getAttribute("data-token")); });
        });
        ul.querySelectorAll(".lib-renew").forEach(function (btn) {
          btn.addEventListener("click", function () {
            openRenewFlow(btn.getAttribute("data-token"), btn.getAttribute("data-plan"));
          });
        });
        ul.querySelectorAll(".lib-del").forEach(function (btn) {
          btn.addEventListener("click", function () { deleteObject(btn.getAttribute("data-token")); });
        });
      })
      .catch(function () {});
  }

  function fileToEncryptedBlob(file) {
    return file.arrayBuffer().then(function (buf) {
      return NessVault.encryptArrayBuffer(buf).then(function (payload) {
        var envelope = JSON.stringify({
          v: 1, name: file.name, type: file.type || "application/octet-stream", enc: payload,
        });
        return new Blob([envelope], { type: "application/json" });
      });
    });
  }

  function buildEncryptedForm(extra) {
    return ensureVault().then(function () {
      return Promise.all(selectedFiles.map(function (f) {
        return fileToEncryptedBlob(f).then(function (blob) {
          return { name: f.name + ".ness", blob: blob };
        });
      })).then(function (parts) {
        var fd = new FormData();
        fd.append("plan", selectedPlanId);
        var label = (el("obj-label") && el("obj-label").value) || "";
        if (label) fd.append("label", label.trim().slice(0, 120));
        parts.forEach(function (p) { fd.append("files", p.blob, p.name); });
        if (extra) Object.keys(extra).forEach(function (k) { fd.append(k, extra[k]); });
        return fd;
      });
    });
  }

  function afterSuccessfulStore() {
    selectedFiles = [];
    clearStorageDraft();
    try { sessionStorage.removeItem(STG_INTENT_KEY); } catch (e) {}
    pendingIntentId = null;
    pendingIntentAmount = null;
    showOnly("library-card");
    loadLibrary();
  }

  function storeFree() {
    var btn = el("btn-publish");
    if (btn) btn.disabled = true;
    buildEncryptedForm()
      .then(function (fd) {
        return fetch("/api/storage/create", {
          method: "POST", headers: ajaxHeaders(), body: fd, credentials: "same-origin",
        });
      })
      .then(function (r) { return r.json(); })
      .then(function (data) {
        if (btn) btn.disabled = false;
        if (!data || !data.success) {
          toast((data && data.error) || "Store failed", "err");
          return;
        }
        toast("Stored privately", "ok");
        afterSuccessfulStore();
      })
      .catch(function (e) {
        if (btn) btn.disabled = false;
        toast(e.message || "Store failed", "err");
      });
  }

  function openPay() {
    var selected = TIERS[selectedPlanId] || {};
    if (!TIERS[selectedPlanId] || TIERS[selectedPlanId].is_paid !== true || !/^\d+$/.test(String(selected.price_nch || "")) || /^0+$/.test(String(selected.price_nch || ""))) {
      toast("A current NCH price is unavailable for this plan. Please retry shortly.", "warn");
      renewToken = null;
      return;
    }
    pendingIntentId = null;
    pendingIntentAmount = null;
    var t = TIERS[selectedPlanId] || {};
    el("pay-title").textContent = "Activate " + (t.label || "plan");
    el("pay-sub").textContent = "Preparing payment…";
    el("pay-address").textContent = "Generating unique payment address…";
    el("pay-amount").innerHTML = "…";
    el("tx-hash").value = "";
    el("pay-modal").style.display = "flex";
    // Persist compose before leaving to pay
    saveStorageDraft();
    try {
      if (!window.NessPaymentCheckout) throw new Error("Payment recovery module unavailable");
      activePaymentCheckout = NessPaymentCheckout.begin("storage", "purchase_" + selectedPlanId, "new");
    } catch (e) { toast(e.message || "Payment recovery storage unavailable", "err"); el("pay-modal").style.display = "none"; return; }
    var savedTx = activePaymentCheckout.tx_hash || "";
    el("tx-hash").value = savedTx;
    el("tx-hash").oninput = function () {
      try { NessPaymentCheckout.saveTx(activePaymentCheckout, this.value); } catch (e) {}
    };
    var fd = new FormData();
    fd.append("product", "storage");
    fd.append("plan", selectedPlanId);
    fd.append("checkout_key", activePaymentCheckout.checkout_key);
    fetch("/api/payment/intent", { method: "POST", headers: ajaxHeaders(), body: fd, credentials: "same-origin" })
      .then(function (r) { return r.json(); })
      .then(function (data) {
        if (!data || !data.success) {
          toast("We couldn't prepare your payment right now. Please try again shortly.", "err");
          el("pay-modal").style.display = "none";
          return;
        }
        if (typeof data.pay_address !== "string" || !data.pay_address.trim()) throw new Error("We couldn't prepare your payment right now. Please try again shortly.");
        activePaymentCheckout = NessPaymentCheckout.saveIntent(activePaymentCheckout, data);
        pendingIntentId = data.intent_id;
        pendingIntentAmount = data.amount_nch;
        el("tx-hash").value = activePaymentCheckout.tx_hash || savedTx;
        var checkoutState = NessPaymentCheckout.state(data);
        var verifyButton = el("btn-pay-confirm");
        if (verifyButton) {
          verifyButton.disabled = checkoutState === "closed";
          verifyButton.textContent = checkoutState === "paid" ? "Recover storage" : checkoutState === "recover" ? "Recover payment" : checkoutState === "closed" ? "Verification unavailable" : "Verify & store";
        }
        if (checkoutState === "paid") {
          el("pay-sub").textContent = "This intent is already settled. Paste the SAME original transaction hash and verify to retrieve the exact storage result. Do not send another payment.";
        } else if (checkoutState === "recover") {
          el("pay-sub").textContent = "This request expired for new transfers. Its original xPub address remains bound to this intent. If you already paid, paste the SAME TXID to recover it. Do not send another payment.";
        } else if (checkoutState === "closed") {
          el("pay-sub").textContent = "This request cannot be safely recovered. Do not pay again. Contact support with the original transaction details.";
        } else {
          el("pay-sub").textContent = "Send exactly " + exactNch(data.amount_nch) + " NCH to the address below, then paste the transaction hash.";
        }
        el("pay-address").textContent = data.pay_address;
        renderStorageExactAmount(data.amount_nch);
      })
      .catch(function () {
        toast("We couldn't prepare your payment right now. Please try again shortly.", "err");
        el("pay-modal").style.display = "none";
      });
  }

  function storePaid(tx) {
    if (!activePaymentCheckout) {
      try { activePaymentCheckout = NessPaymentCheckout.read("storage", "purchase_" + selectedPlanId, "new"); } catch (e) {}
    }
    if (!pendingIntentId && activePaymentCheckout) {
      pendingIntentId = activePaymentCheckout.intent_id;
      pendingIntentAmount = activePaymentCheckout.amount_nch;
    }
    if (!pendingIntentId) {
      toast("Payment session expired — reopen payment", "warn");
      return;
    }
    var btn = el("btn-pay-confirm");
    try { NessPaymentCheckout.saveTx(activePaymentCheckout, tx); } catch (e) {}
    setPayBtnBusy(btn, true);
    if (NessPaymentCheckout.state(activePaymentCheckout) === "paid") {
      var replayForm = new FormData();
      replayForm.append("plan", selectedPlanId);
      replayForm.append("tx_hash", tx);
      replayForm.append("intent_id", pendingIntentId);
      fetch("/api/storage/pay", { method: "POST", headers: ajaxHeaders(), body: replayForm, credentials: "same-origin" })
        .then(function (r) { return r.json(); })
        .then(function (data) {
          setPayBtnBusy(btn, false, "Recover storage");
          if (!data || !data.success) { toast((data && data.error) || "Storage recovery failed", "err"); return; }
          try { NessPaymentCheckout.clear(activePaymentCheckout); } catch (e) {}
          activePaymentCheckout = null;
          el("pay-modal").style.display = "none";
          toast("Previously verified storage result recovered", "ok");
          afterSuccessfulStore();
        })
        .catch(function () { setPayBtnBusy(btn, false, "Recover storage"); toast("Storage recovery is temporarily unavailable. Keep the same TXID.", "err"); });
      return;
    }
    buildEncryptedForm({ tx_hash: tx, intent_id: pendingIntentId })
      .then(function (fd) {
        // Keep large encrypted uploads single-shot. Chain pre-verification and
        // bounded retries belong on a lightweight endpoint, not this upload.
        return fetch("/api/storage/pay", {
          method: "POST", headers: ajaxHeaders(), body: fd, credentials: "same-origin",
        }).then(function (response) { return response.json(); });
      })
      .then(function (data) {
        setPayBtnBusy(btn, false, "Verify & store");
        if (!data || !data.success) {
          toast((data && data.error) || "Payment failed", "err");
          return;
        }
        try { NessPaymentCheckout.clear(activePaymentCheckout); } catch (e) {}
        activePaymentCheckout = null;
        el("pay-modal").style.display = "none";
        try { sessionStorage.removeItem(STG_INTENT_KEY); } catch (e) {}
        toast("Payment verified · stored privately", "ok");
        afterSuccessfulStore();
      })
      .catch(function (e) {
        setPayBtnBusy(btn, false, "Verify & store");
        toast(e.message || "Store failed", "err");
      });
  }

  function downloadObject(token) {
    ensureVault()
      .then(function () {
        return fetch("/api/storage/" + encodeURIComponent(token), {
          headers: ajaxHeaders(), credentials: "same-origin",
        }).then(function (r) { return r.json(); });
      })
      .then(function (meta) {
        if (!meta || !meta.success) throw new Error((meta && meta.error) || "Not found");
        var chain = Promise.resolve();
        (meta.files || []).forEach(function (f, idx) {
          chain = chain.then(function () {
            return fetch("/api/storage/" + encodeURIComponent(token) + "/file/" + idx, {
              headers: ajaxHeaders(), credentials: "same-origin",
            }).then(function (r) {
              if (!r.ok) throw new Error("Download failed");
              return r.text();
            }).then(function (text) {
              var env = JSON.parse(text);
              if (!env.enc) throw new Error("Not an encrypted NESS object");
              return NessVault.decryptToArrayBuffer(env.enc).then(function (buf) {
                var blob = new Blob([buf], { type: env.type || "application/octet-stream" });
                var a = document.createElement("a");
                a.href = URL.createObjectURL(blob);
                a.download = env.name || f.filename || "file.bin";
                document.body.appendChild(a);
                a.click();
                a.remove();
              });
            });
          });
        });
        return chain;
      })
      .then(function () { toast("Decrypted on this device", "ok"); })
      .catch(function (e) { toast(e.message || "Download failed", "err"); });
  }

  function deleteObject(token) {
    var run = function () {
      fetch("/api/storage/" + encodeURIComponent(token), {
        method: "DELETE", headers: ajaxHeaders(), credentials: "same-origin",
      }).then(function (r) { return r.json(); }).then(function (data) {
        if (!data || !data.success) toast((data && data.error) || "Delete failed", "err");
        else { toast("Deleted", "ok"); loadLibrary(); }
      });
    };
    if (typeof nessConfirm === "function") {
      nessConfirm({
        title: "Delete private object?",
        message: "Removes ciphertext from the server. Cannot be undone.",
        confirmLabel: "Delete",
        danger: true,
      }).then(function (ok) { if (ok) run(); });
    } else if (window.confirm("Delete this private object?")) {
      run();
    }
  }

  function goPlansClearingDraft(confirmIfContent) {
    var go = function () {
      selectedFiles = [];
      if (el("obj-label")) el("obj-label").value = "";
      clearStorageDraft();
      renderFileList();
      showOnly("plans-card");
    };
    if (confirmIfContent && selectedFiles.length && typeof nessConfirm === "function") {
      nessConfirm({
        title: "Discard draft?",
        message: "Selected files will be cleared from this form.",
        confirmLabel: "Discard",
        danger: true,
      }).then(function (ok) { if (ok) go(); });
    } else {
      go();
    }
  }


  var renewToken = null;

  function openRenewFlow(token, plan) {
    renewToken = token;
    selectedPlanId = plan && TIERS[plan] ? plan : selectedPlanId;
    if (!TIERS[selectedPlanId] || TIERS[selectedPlanId].is_paid !== true || !TIERS[selectedPlanId].price_nch) {
      // Prefer first paid plan for free objects
      var ids = orderedPlanIds();
      for (var i = 0; i < ids.length; i++) {
        var candidateAmount = String(TIERS[ids[i]].price_nch || "");
        if (TIERS[ids[i]].is_paid === true && /^\d+$/.test(candidateAmount) && !/^0+$/.test(candidateAmount)) { selectedPlanId = ids[i]; break; }
      }
    }
    var selectedRenewAmount = String((TIERS[selectedPlanId] || {}).price_nch || "");
    if (!TIERS[selectedPlanId] || TIERS[selectedPlanId].is_paid !== true || !/^\d+$/.test(selectedRenewAmount) || /^0+$/.test(selectedRenewAmount)) {
      toast("No paid storage plan has a current NCH quote. Please retry shortly.", "warn");
      renewToken = null;
      return;
    }
    pendingIntentId = null;
    pendingIntentAmount = null;
    var t = TIERS[selectedPlanId] || {};
    el("pay-title").textContent = "Renew · " + (t.label || "plan");
    el("pay-sub").textContent = "Remaining time is kept and the new plan duration is added.";
    el("pay-address").textContent = "Generating unique payment address…";
    el("pay-amount").innerHTML = "…";
    el("tx-hash").value = "";
    el("pay-modal").style.display = "flex";
    try {
      activePaymentCheckout = NessPaymentCheckout.begin("storage", "renew_" + selectedPlanId, String(renewToken || ""));
    } catch (e) { toast(e.message || "Payment recovery storage unavailable", "err"); el("pay-modal").style.display = "none"; renewToken = null; return; }
    var savedRenewTx = activePaymentCheckout.tx_hash || "";
    el("tx-hash").value = savedRenewTx;
    el("tx-hash").oninput = function () {
      try { NessPaymentCheckout.saveTx(activePaymentCheckout, this.value); } catch (e) {}
    };
    var fd = new FormData();
    fd.append("product", "storage");
    fd.append("plan", selectedPlanId);
    fd.append("checkout_key", activePaymentCheckout.checkout_key);
    fetch("/api/payment/intent", { method: "POST", headers: ajaxHeaders(), body: fd, credentials: "same-origin" })
      .then(function (r) { return r.json(); })
      .then(function (data) {
        if (!data || !data.success) {
          toast("We couldn't prepare your payment right now. Please try again shortly.", "err");
          el("pay-modal").style.display = "none";
          renewToken = null;
          return;
        }
        if (typeof data.pay_address !== "string" || !data.pay_address.trim()) throw new Error("We couldn't prepare your payment right now. Please try again shortly.");
        activePaymentCheckout = NessPaymentCheckout.saveIntent(activePaymentCheckout, data);
        pendingIntentId = data.intent_id;
        pendingIntentAmount = data.amount_nch;
        el("tx-hash").value = activePaymentCheckout.tx_hash || savedRenewTx;
        var checkoutState = NessPaymentCheckout.state(data);
        var verifyButton = el("btn-pay-confirm");
        if (verifyButton) {
          verifyButton.disabled = checkoutState === "closed";
          verifyButton.textContent = checkoutState === "paid" ? "Recover renewal" : checkoutState === "recover" ? "Recover payment" : checkoutState === "closed" ? "Verification unavailable" : "Renew storage";
        }
        if (checkoutState === "paid") {
          el("pay-sub").textContent = "This renewal is already settled. Paste the SAME original transaction hash and verify to recover its exact result. Do not send another payment.";
        } else if (checkoutState === "recover") {
          el("pay-sub").textContent = "This request expired for new transfers. Its original xPub address remains bound to this renewal. If you already paid, paste the SAME TXID to recover it. Do not send another payment.";
        } else if (checkoutState === "closed") {
          el("pay-sub").textContent = "This renewal cannot be safely recovered. Do not pay again. Contact support with the original transaction details.";
        } else {
          el("pay-sub").textContent = "Send exactly " + exactNch(data.amount_nch) + " NCH. Remaining time will be added to the new period.";
        }
        el("pay-address").textContent = data.pay_address;
        renderStorageExactAmount(data.amount_nch);
      })
      .catch(function () {
        toast("We couldn't prepare your payment right now. Please try again shortly.", "err");
        el("pay-modal").style.display = "none";
        renewToken = null;
      });
  }

  function confirmRenew(tx) {
    if (!activePaymentCheckout) {
      try { activePaymentCheckout = NessPaymentCheckout.read("storage", "renew_" + selectedPlanId, String(renewToken || "")); } catch (e) {}
    }
    if (!renewToken && activePaymentCheckout && activePaymentCheckout.context) renewToken = activePaymentCheckout.context;
    if (!pendingIntentId && activePaymentCheckout) pendingIntentId = activePaymentCheckout.intent_id;
    if (!renewToken || !pendingIntentId) {
      toast("Renew session expired — try again", "warn");
      return;
    }
    var btn = el("btn-pay-confirm");
    try { NessPaymentCheckout.saveTx(activePaymentCheckout, tx); } catch (e) {}
    setPayBtnBusy(btn, true);
    if (btn) btn.innerHTML = '<span class="btn-spinner" aria-hidden="true"></span> Renewing…';
    var fd = new FormData();
    fd.append("plan", selectedPlanId);
    fd.append("tx_hash", tx);
    fd.append("intent_id", pendingIntentId);
    NessPaymentCheckout.verifyFetch("/api/storage/" + encodeURIComponent(renewToken) + "/renew", {
      method: "POST", headers: ajaxHeaders(), body: fd, credentials: "same-origin",
    }, {
      maxAttempts: 3,
      onAttempt: function (attempt, maxAttempts) {
        if (btn) btn.textContent = "Checking transfer (" + attempt + "/" + maxAttempts + ")…";
      }
    })
      .then(function (data) {
        setPayBtnBusy(btn, false, "Verify & store");
        if (!data || !data.success) {
          toast((data && data.error) || "Renew failed", "err");
          return;
        }
        el("pay-modal").style.display = "none";
        try { NessPaymentCheckout.clear(activePaymentCheckout); } catch (e) {}
        activePaymentCheckout = null;
        renewToken = null;
        pendingIntentId = null;
        try { sessionStorage.removeItem(STG_INTENT_KEY); } catch (e) {}
        toast("Renewed · time remaining was kept", "ok");
        loadLibrary();
      })
      .catch(function () {
        if (btn) btn.disabled = false;
        toast("Renew failed", "err");
      });
  }

  function bind() {
    renderPlans();
    loadStorageCatalogPrices();

    var vaultBoot = Promise.resolve();
    vaultBoot.then(function () {
      return restoreStorageDraft();
    }).then(function (restored) {
      if (!restored) showOnly("plans-card");
    }).catch(function () {
      showOnly("plans-card");
    });

    el("btn-continue-plan").addEventListener("click", function () {
      var t = TIERS[selectedPlanId] || {};
      el("compose-plan-hint").textContent =
        (t.label || selectedPlanId) + " · " + (t.max_size_mb || 0) + " MB · " + formatPrice(t);
      // Keep existing files if same session; only reset when empty
      if (!selectedFiles.length && el("obj-label")) {
        /* leave label */
      }
      renderFileList();
      showOnly("compose-card");
      // Do not save empty draft on mere plan continue
    });

    el("btn-back-plans").addEventListener("click", function () {
      goPlansClearingDraft(true);
    });

    el("btn-view-library").addEventListener("click", function () {
      showOnly("library-card");
      loadLibrary();
    });
    el("btn-back-from-lib").addEventListener("click", function () {
      showOnly("plans-card");
    });
    el("btn-add-from-lib").addEventListener("click", function () {
      showOnly("plans-card");
    });

    var dz = el("dropzone"), fin = el("file-input");
    if (dz && fin) {
      dz.addEventListener("click", function () { fin.click(); });
      dz.addEventListener("dragover", function (e) { e.preventDefault(); dz.classList.add("drag"); });
      dz.addEventListener("dragleave", function () { dz.classList.remove("drag"); });
      dz.addEventListener("drop", function (e) {
        e.preventDefault(); dz.classList.remove("drag"); addFiles(e.dataTransfer.files);
      });
      fin.addEventListener("change", function () { addFiles(fin.files); fin.value = ""; });
    }

    if (el("obj-label")) {
      el("obj-label").addEventListener("blur", function () { saveStorageDraft(); });
    }

    el("btn-publish").addEventListener("click", function () {
      if (!selectedFiles.length) { toast("Add a file", "warn"); return; }
      saveStorageDraft();
      var t = TIERS[selectedPlanId] || {};
      if (t.is_paid === true) {
        if (!t.price_nch) { toast("The current NCH price is unavailable. Please retry shortly.", "warn"); return; }
        openPay();
      } else storeFree();
    });

    el("btn-pay-cancel").addEventListener("click", function () {
      el("pay-modal").style.display = "none";
      // Keep draft — user may retry payment
    });
    el("btn-pay-confirm").addEventListener("click", function () {
      var tx = (el("tx-hash").value || "").trim();
      if (tx.length < 16) { toast("Paste a valid tx hash", "warn"); return; }
      if (renewToken) confirmRenew(tx);
      else storePaid(tx);
    });
    el("btn-copy-pay").addEventListener("click", function () {
      var a = el("pay-address").textContent;
      if (navigator.clipboard) navigator.clipboard.writeText(a).then(function () { toast("Address copied", "ok"); });
    });
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", bind);
  else bind();
})();
