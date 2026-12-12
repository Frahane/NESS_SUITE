function compactNch(value) { return window.NessPaymentCheckout ? NessPaymentCheckout.formatNchCompact(value) : String(value == null ? "—" : value).replace(/\B(?=(\d{3})+(?!\d))/g, ","); }
function exactNch(value) { return window.NessPaymentCheckout ? NessPaymentCheckout.formatNchExact(value) : String(value == null ? "—" : value).replace(/\B(?=(\d{3})+(?!\d))/g, ","); }
/* NESS Wormhole — access gate + NCH payment (intent → verify → license) */
(function () {
  "use strict";

  function deviceId() {
    try {
      var id = localStorage.getItem("ness-device-id");
      if (id && /^[A-Za-z0-9_-]{16,64}$/.test(id)) return id;
      var chars = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-";
      id = "";
      var a = new Uint8Array(24);
      (window.crypto || window.msCrypto).getRandomValues(a);
      for (var i = 0; i < a.length; i++) id += chars[a[i] % chars.length];
      localStorage.setItem("ness-device-id", id);
      return id;
    } catch (e) {
      return "";
    }
  }

  function headers() {
    var h = {};
    var d = deviceId();
    if (d) h["X-Device-Id"] = d;
    return h;
  }

  function toast(msg, kind) {
    var root = document.getElementById("toasts");
    if (!root) return;
    var el = document.createElement("div");
    el.className = "toast " + (kind || "ok");
    el.textContent = msg;
    root.appendChild(el);
    setTimeout(function () {
      try { el.remove(); } catch (e) {}
    }, 4200);
  }

  function qs(sel, root) {
    return (root || document).querySelector(sel);
  }

  function toolFromPath() {
    var p = (location.pathname || "").replace(/\/+$/, "");
    if (p.indexOf("/wormhole/dpo") === 0) return "dpo";
    if (p.indexOf("/wormhole/offline") === 0) return "offline";
    return "";
  }

  function fmtExpiry(iso) {
    if (!iso) return "";
    try {
      var d = new Date(iso);
      if (isNaN(d.getTime())) return iso;
      return d.toLocaleString();
    } catch (e) {
      return iso;
    }
  }

  function setToolsVisible(on) {
    var gate = qs("#wh-pay-gate");
    var tools = qs("#wh-tool-body");
    if (gate) gate.style.display = on ? "none" : "";
    if (tools) tools.style.display = on ? "" : "none";
    document.querySelectorAll("[data-wh-requires-access]").forEach(function (el) {
      el.style.display = on ? "" : "none";
    });
  }

  function renderAccessMeta(data) {
    // Both the compact status area and the access gate show the same state.
    // Keep their IDs unique; duplicate IDs make DOM targeting nondeterministic.
    var labels = document.querySelectorAll("#wh-access-status-label, #wh-access-label");
    if (!labels.length) return;
    var text;
    if (data.free) {
      text = "Free access";
    } else if (data.allowed && data.expires_at) {
      text = "Licensed until " + fmtExpiry(data.expires_at);
    } else {
      text = "NCH payment · paid access license";
    }
    labels.forEach(function (label) {
      label.textContent = text;
    });
  }

  var pendingIntent = null;
  var pendingCheckout = null;
  var currentTool = toolFromPath();
  var wormholeNchQuotes = null;

  function loadWormholeNchQuotes() {
    if (wormholeNchQuotes) return Promise.resolve(wormholeNchQuotes);
    if (!window.NessPaymentCheckout) return Promise.reject(new Error("NCH pricing unavailable"));
    return NessPaymentCheckout.loadCatalogPrices("wormhole").then(function (quotes) {
      wormholeNchQuotes = quotes || {};
      return wormholeNchQuotes;
    });
  }

  function renderWormholeCardPrices(quotes) {
    document.querySelectorAll(".suite-product-card[data-tool]").forEach(function (card) {
      var tool = card.getAttribute("data-tool");
      var node = card.querySelector(".spc-price");
      var q = quotes && quotes[tool];
      if (!node || node.textContent === "Free") return;
      node.textContent = q && q.status === "quoted" ? compactNch(q.amount_nch) + " NCH" : "NCH price unavailable";
    });
  }

  function openPay(tool) {
    currentTool = tool || currentTool;
    if (!currentTool) return;
    var modal = qs("#wh-pay-modal");
    var amountNode = qs("#wh-pay-amount");
    if (amountNode) {
      amountNode.removeAttribute("data-amount-nch");
      amountNode.textContent = "Preparing exact NCH amount…";
    }
    if (modal) modal.style.display = "flex";
    try {
      if (!window.NessPaymentCheckout) throw new Error("Payment recovery module unavailable");
      pendingCheckout = NessPaymentCheckout.begin("wormhole", "tool_" + currentTool, currentTool);
    } catch (e) { toast(e.message || "Payment recovery storage unavailable", "err"); if (modal) modal.style.display = "none"; return; }
    var txNode = qs("#wh-tx-hash");
    if (txNode) {
      txNode.value = pendingCheckout.tx_hash || "";
      txNode.oninput = function () { try { NessPaymentCheckout.saveTx(pendingCheckout, this.value); } catch (e) {} };
    }
    var btn = qs("#wh-btn-verify");
    if (btn) {
      btn.disabled = true;
      btn.classList.add("busy");
    }
    var fd = new FormData();
    fd.append("tool", currentTool);
    fd.append("checkout_key", pendingCheckout.checkout_key);
    fetch("/api/wormhole/intent", { method: "POST", headers: headers(), body: fd, credentials: "same-origin" })
      .then(function (r) { return r.json().then(function (j) { return { ok: r.ok, j: j }; }); })
      .then(function (res) {
        if (btn) {
          btn.disabled = false;
          btn.classList.remove("busy");
        }
        if (!res.j || !res.j.success) {
          toast("We couldn't prepare your payment right now. Please try again shortly.", "err");
          if (modal) modal.style.display = "none";
          return;
        }
        if (typeof res.j.pay_address !== "string" || !res.j.pay_address.trim()) {
          toast("We couldn't prepare your payment right now. Please try again shortly.", "err");
          if (modal) modal.style.display = "none";
          return;
        }
        pendingCheckout = NessPaymentCheckout.saveIntent(pendingCheckout, res.j);
        pendingIntent = res.j;
        if (txNode) txNode.value = pendingCheckout.tx_hash || "";
        var checkoutState = NessPaymentCheckout.state(res.j);
        if (btn) {
          btn.disabled = checkoutState === "closed";
          btn.textContent = checkoutState === "paid" ? "Recover access" : checkoutState === "recover" ? "Recover payment" : checkoutState === "closed" ? "Verification unavailable" : "Verify & unlock";
        }
        var addr = qs("#wh-pay-address");
        var amt = qs("#wh-pay-amount");
        if (addr) addr.textContent = res.j.pay_address;
        var rawAmount = String(res.j.amount_nch == null ? "" : res.j.amount_nch);
        if (!/^\d+$/.test(rawAmount) || /^0+$/.test(rawAmount)) throw new Error("Invalid exact NCH amount returned by payment service.");
        if (amt) { amt.setAttribute("data-amount-nch", rawAmount); amt.textContent = exactNch(rawAmount) + " NCH"; }
        var sub = qs("#wh-pay-sub");
        if (sub) {
          sub.textContent = checkoutState === "paid"
            ? "Already settled. Paste the SAME original TXID and verify to recover the exact access result. Do not pay again."
            : checkoutState === "recover"
              ? "Expired for new transfers. The original xPub address remains bound to this intent. Submit the SAME TXID if you already paid. Do not send another payment."
              : checkoutState === "closed"
                ? "This address cannot be safely recovered. Do not pay again; contact support with the original transaction details."
                : "Send exactly " + exactNch(res.j.amount_nch) + " NCH, then paste the transaction hash. Access lasts " +
                  (res.j.ttl_minutes >= 1440 ? Math.round(res.j.ttl_minutes / 1440) + " day(s)" : res.j.ttl_minutes + " min") + ".";
        }
      })
      .catch(function () {
        if (btn) {
          btn.disabled = false;
          btn.classList.remove("busy");
        }
        toast("We couldn't prepare your payment right now. Please try again shortly.", "err");
        if (modal) modal.style.display = "none";
      });
  }

  function verifyPay() {
    var txEl = qs("#wh-tx-hash");
    var tx = (txEl && txEl.value || "").trim();
    if (!tx || tx.length < 16) {
      toast("Paste a valid transaction hash", "warn");
      return;
    }
    if (!pendingIntent || !pendingIntent.intent_id) {
      try {
        pendingCheckout = NessPaymentCheckout.read("wormhole", "tool_" + currentTool, String(currentTool));
        if (pendingCheckout) pendingIntent = { intent_id: pendingCheckout.intent_id, amount_nch: pendingCheckout.amount_nch, expires_at: pendingCheckout.expires_at, tool: currentTool };
      } catch (e) {}
    }
    if (!pendingIntent || !pendingIntent.intent_id) {
      toast("Start payment again — intent missing", "warn");
      openPay(currentTool);
      return;
    }
    var btn = qs("#wh-btn-verify");
    if (btn) {
      btn.disabled = true;
      btn.classList.add("busy");
      btn.textContent = "Verifying…";
    }
    var fd = new FormData();
    try { NessPaymentCheckout.saveTx(pendingCheckout, tx); } catch (e) {}
    fd.append("tool", currentTool);
    fd.append("tx_hash", tx);
    fd.append("intent_id", pendingIntent.intent_id);
    NessPaymentCheckout.verifyFetch("/api/wormhole/verify", {
      method: "POST", headers: headers(), body: fd, credentials: "same-origin"
    }, {
      maxAttempts: 3,
      onAttempt: function (attempt, maxAttempts) {
        if (btn) btn.textContent = "Checking transfer (" + attempt + "/" + maxAttempts + ")…";
      }
    })
      .then(function (j) {
        if (btn) {
          btn.disabled = false;
          btn.classList.remove("busy");
          btn.textContent = "Verify & unlock";
        }
        j = j || {};
        try { NessPaymentCheckout.clear(pendingCheckout); } catch (e) {}
        pendingCheckout = null;
        try { sessionStorage.removeItem("ness_pay_intent_wormhole_" + currentTool); } catch (e) {}
        pendingIntent = null;
        var modal = qs("#wh-pay-modal");
        if (modal) modal.style.display = "none";
        toast("Access unlocked", "ok");
        setToolsVisible(true);
        renderAccessMeta(j);
        // Hub: enable product cards
        document.querySelectorAll(".suite-product-card[data-tool]").forEach(function (a) {
          if (a.getAttribute("data-tool") === currentTool || !currentTool) {
            a.classList.remove("is-locked");
          }
        });
        checkAccess(currentTool);
      })
      .catch(function (error) {
        if (btn) {
          btn.disabled = false;
          btn.classList.remove("busy");
          btn.textContent = "Verify & unlock";
        }
        toast((error && error.message) || "Payment verification could not be completed. Keep the same TXID.", "err");
      });
  }

  function checkAccess(tool) {
    tool = tool || currentTool;
    if (!tool) {
      // Hub: check both
      Promise.all([loadWormholeNchQuotes(), Promise.all(["dpo", "offline"].map(function (t) {
        return fetch("/api/wormhole/access?tool=" + encodeURIComponent(t), {
          headers: headers(),
          credentials: "same-origin",
        }).then(function (r) { return r.json(); }).then(function (j) {
          return { tool: t, j: j };
        });
      }))]).then(function (results) {
        var quotes = results[0] || {};
        var rows = results[1] || [];
        renderWormholeCardPrices(quotes);
        rows.forEach(function (row) {
          var card = qs('.suite-product-card[data-tool="' + row.tool + '"]');
          if (!card) return;
          var j = row.j || {};
          var badge = card.querySelector(".spc-price");
          if (badge && j.free) badge.textContent = "Free";
          if (j.allowed) {
            card.classList.remove("is-locked");
            card.setAttribute("href", card.getAttribute("data-href") || card.href);
          } else {
            card.classList.add("is-locked");
          }
        });
      }).catch(function () {});
      return;
    }
    fetch("/api/wormhole/access?tool=" + encodeURIComponent(tool), {
      headers: headers(),
      credentials: "same-origin",
    })
      .then(function (r) { return r.json(); })
      .then(function (j) {
        if (!j || !j.success) {
          setToolsVisible(false);
          return;
        }
        renderAccessMeta(j);
        loadWormholeNchQuotes().then(renderWormholeCardPrices).catch(function () {});
        if (j.allowed) {
          setToolsVisible(true);
        } else {
          setToolsVisible(false);
          var priceEl = qs("#wh-gate-price");
          if (priceEl) {
            loadWormholeNchQuotes().then(function (quotes) {
              var quote = quotes[tool] || {};
              priceEl.textContent = quote.status === "quoted" ? compactNch(quote.amount_nch) + " NCH" : "NCH price unavailable";
            }).catch(function () { priceEl.textContent = "NCH price unavailable"; });
          }
          var ttlEl = qs("#wh-gate-ttl");
          if (ttlEl && j.ttl_minutes) {
            ttlEl.textContent = j.ttl_minutes >= 1440
              ? Math.round(j.ttl_minutes / 1440) + " day access"
              : j.ttl_minutes + " min access";
          }
        }
      })
      .catch(function () {
        setToolsVisible(false);
        toast("Could not check access", "err");
      });
  }

  function bindUi() {
    deviceId();
    var copyBtn = qs("#wh-btn-copy-pay");
    if (copyBtn) {
      copyBtn.addEventListener("click", function () {
        var addr = (qs("#wh-pay-address") || {}).textContent || "";
        if (!addr || addr === "—") return;
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(addr).then(function () { toast("Address copied", "ok"); });
        } else {
          toast("Copy manually", "warn");
        }
      });
    }
    var closeBtn = qs("#wh-pay-close");
    if (closeBtn) {
      closeBtn.addEventListener("click", function () {
        var modal = qs("#wh-pay-modal");
        if (modal) modal.style.display = "none";
      });
    }
    var verifyBtn = qs("#wh-btn-verify");
    if (verifyBtn) verifyBtn.addEventListener("click", verifyPay);
    var unlockBtn = qs("#wh-btn-unlock");
    if (unlockBtn) {
      unlockBtn.addEventListener("click", function () {
        openPay(currentTool || unlockBtn.getAttribute("data-tool"));
      });
    }
    // Hub cards: intercept locked
    document.querySelectorAll(".suite-product-card[data-tool]").forEach(function (a) {
      a.setAttribute("data-href", a.getAttribute("href") || "");
      a.addEventListener("click", function (e) {
        if (!a.classList.contains("is-locked")) return;
        e.preventDefault();
        currentTool = a.getAttribute("data-tool");
        openPay(currentTool);
      });
    });
    checkAccess(currentTool);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bindUi);
  } else {
    bindUi();
  }
})();
