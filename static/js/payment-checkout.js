/* NESS SUITE — durable, server-idempotent checkout continuity.
 * The browser key is created and persisted BEFORE any intent request. The
 * backend binds it to product + owner + commercial plan and atomically maps it
 * to one immutable intent. No payment address or intent is inferred client-side.
 */
(function (root) {
  "use strict";
  var PREFIX = "ness.payment.checkout.v1:";
  var KEY_RE = /^[A-Za-z0-9_-]{32,128}$/;
  var RETRYABLE_VERIFY_CODES = Object.freeze({
    transaction_not_found: true,
    transaction_status_unavailable: true,
    transaction_unconfirmed: true,
    transaction_inclusion_pending: true,
    confirmations_pending: true
  });
  var VERIFY_RETRY_DELAYS_MS = [1200, 2400];
  var catalogPriceCache = Object.create(null);

  function normalizeNchAmount(value) {
    var raw = String(value == null ? "" : value).trim().replace(/,/g, "");
    if (!/^\d+$/.test(raw)) return null;
    raw = raw.replace(/^0+(?=\d)/, "");
    return raw || "0";
  }

  function formatNchExact(value) {
    var raw = normalizeNchAmount(value);
    if (raw === null) return "—";
    return raw.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  }

  function formatNchCompact(value) {
    var raw = normalizeNchAmount(value);
    if (raw === null) return "—";
    var amount;
    try { amount = BigInt(raw); }
    catch (_) { return formatNchExact(raw); }
    var thousand = 1000n;
    var million = 1000000n;
    function scaled(divisor, decimals, suffix) {
      var factor = 10n ** BigInt(decimals);
      var rounded = (amount * factor + divisor / 2n) / divisor;
      var whole = rounded / factor;
      var fraction = (rounded % factor).toString().padStart(decimals, "0").replace(/0+$/, "");
      return whole.toString() + (fraction ? "." + fraction : "") + suffix;
    }
    if (amount >= million) return scaled(million, 2, "M");
    if (amount >= thousand) {
      var roundedThousands = (amount * 10n + 500n) / thousand;
      if (roundedThousands >= 10000n) return scaled(million, 2, "M");
      return scaled(thousand, 1, "K");
    }
    return formatNchExact(raw);
  }

  async function loadCatalogPrices(product) {
    product = String(product || "").trim().toLowerCase();
    if (!/^(mail|burn|storage|ssh|wormhole|burn_api|voip|ip_privacy|groups)$/.test(product)) {
      throw new Error("Unsupported NCH catalogue.");
    }
    var cached = catalogPriceCache[product];
    if (cached && Date.now() - cached.at < 8000) return cached.value;
    var response = await root.fetch("/api/catalog/nch-prices?product=" + encodeURIComponent(product), {
      method: "GET", credentials: "same-origin", cache: "no-store",
      headers: { "Accept": "application/json" }
    });
    var payload = await response.json();
    if (!response.ok || !payload || payload.success !== true || !payload.quotes) {
      throw new Error("Current NCH prices are temporarily unavailable.");
    }
    catalogPriceCache[product] = { at: Date.now(), value: payload.quotes };
    return payload.quotes;
  }

  async function copyAmountFromButton(button) {
    if (!button || button.disabled) return false;
    var targetId = button.getAttribute("data-copy-nch-from");
    var target = targetId && root.document && root.document.getElementById(targetId);
    var amount = target && target.getAttribute("data-amount-nch");
    amount = normalizeNchAmount(amount);
    if (!amount || amount === "0") return false;
    // Refuse stale intent data while a new checkout is loading. The visible
    // amount must match the exact integer currently stored on the amount node.
    var expected = formatNchExact(amount);
    var visible = String(target.textContent || "").trim();
    if (visible.slice(0, expected.length) !== expected ||
        !/^\s*NCH(?:\s|$)/.test(visible.slice(expected.length))) return false;
    var copied = false;
    try {
      if (root.navigator && root.navigator.clipboard && typeof root.navigator.clipboard.writeText === "function") {
        await root.navigator.clipboard.writeText(amount);
        copied = true;
      }
    } catch (_) {}
    if (!copied && root.document && root.document.body) {
      var field = root.document.createElement("textarea");
      field.value = amount;
      field.setAttribute("readonly", "readonly");
      field.style.position = "fixed";
      field.style.opacity = "0";
      root.document.body.appendChild(field);
      field.select();
      try { copied = root.document.execCommand("copy") === true; } catch (_) { copied = false; }
      field.remove();
    }
    if (copied) {
      var oldText = button.textContent;
      button.textContent = "Copied";
      button.setAttribute("aria-label", "Exact NCH amount copied");
      root.setTimeout(function () {
        button.textContent = oldText || "Copy amount";
        button.setAttribute("aria-label", "Copy exact NCH amount");
      }, 1600);
    }
    return copied;
  }

  if (root.document && !root.__nessNchCopyListenerInstalled) {
    root.__nessNchCopyListenerInstalled = true;
    root.document.addEventListener("click", function (event) {
      var button = event.target && event.target.closest && event.target.closest("[data-copy-nch-from]");
      if (button) copyAmountFromButton(button);
    });
  }

  function verificationResponseBody(error) {
    if (!error) return {};
    var data = error.data || error.responseData || null;
    return error.responseJSON || (data && (data.responseJSON || data.data)) || data || error;
  }

  function verificationErrorCode(error) {
    if (!error) return "";
    var body = verificationResponseBody(error);
    var code = error.code || error.error_code || body.error_code || body.code || body.error || "";
    if (!code && typeof error.responseText === "string") {
      try {
        var parsed = JSON.parse(error.responseText);
        code = parsed.error_code || parsed.code || parsed.error || "";
      } catch (_) {}
    }
    return String(code || "").trim().toLowerCase();
  }

  function isRetryableVerificationError(error) {
    if (!error || error.recovery_required === true) return false;
    var body = verificationResponseBody(error);
    if (body && (body.recovery_required === true || body.retryable === false)) return false;
    var code = verificationErrorCode(error);
    return Boolean(RETRYABLE_VERIFY_CODES[code]);
  }

  function verificationResultError(result) {
    if (!result || result.success !== false) return null;
    var error = new Error(String(result.message || result.error || "Payment verification failed."));
    error.code = result.error_code || result.code || result.error || "";
    error.retryable = result.retryable === true;
    error.recovery_required = result.recovery_required === true;
    error.data = result;
    return error;
  }

  function wait(ms) {
    return new Promise(function (resolve) {
      if (typeof root.setTimeout === "function") root.setTimeout(resolve, ms);
      else resolve();
    });
  }

  async function verifyFetch(url, init, options) {
    if (typeof root.fetch !== "function") throw new Error("Payment verification is unavailable in this browser.");
    return verifyWithRetry(async function () {
      var response = await root.fetch(url, init || {});
      var body = null;
      try { body = await response.json(); } catch (_) {}
      if (!response.ok || !body || body.success !== true) {
        var message = body && (body.message || body.error) || "Payment verification could not be completed.";
        var error = new Error(String(message));
        error.status = response.status;
        error.code = body && (body.error_code || body.code || body.error) || "";
        error.data = body;
        error.recovery_required = Boolean(body && body.recovery_required === true);
        throw error;
      }
      return body;
    }, options);
  }

  /*
   * A single user action may make at most three read-only chain-verification
   * attempts. Only explicit, pre-settlement index/confirmation states are
   * retried. Network timeouts, malformed responses, amount/address mismatches,
   * ownership conflicts and recovery_required responses are never retried.
   * The caller must close over the same intent_id and TXID for every attempt.
   */
  async function verifyWithRetry(operation, options) {
    if (typeof operation !== "function") throw new Error("Payment verification operation is unavailable.");
    options = options || {};
    var maxAttempts = Number(options.maxAttempts || 3);
    if (!Number.isFinite(maxAttempts)) maxAttempts = 3;
    maxAttempts = Math.max(1, Math.min(3, Math.floor(maxAttempts)));
    var delays = Array.isArray(options.delaysMs) ? options.delaysMs : VERIFY_RETRY_DELAYS_MS;
    var lastError = null;
    for (var attempt = 1; attempt <= maxAttempts; attempt++) {
      if (typeof options.onAttempt === "function") {
        try { options.onAttempt(attempt, maxAttempts); } catch (_) {}
      }
      try {
        var result = await operation(attempt, maxAttempts);
        var resultError = verificationResultError(result);
        if (resultError) throw resultError;
        return result;
      } catch (error) {
        if (error instanceof Error) {
          lastError = error;
        } else {
          var body = verificationResponseBody(error);
          lastError = new Error(String(body.message || body.error || error && error.statusText || "Payment verification failed."));
          lastError.data = body;
          lastError.responseJSON = body;
          lastError.responseText = error && error.responseText || "";
          lastError.status = Number(error && error.status || 0);
          lastError.code = error && error.code || body.error_code || body.code || body.error || "";
          lastError.retryable = body.retryable === true;
          lastError.recovery_required = body.recovery_required === true;
        }
        lastError.verificationAttempts = attempt;
        if (attempt >= maxAttempts || !isRetryableVerificationError(lastError)) throw lastError;
        var delay = Number(delays[attempt - 1]);
        if (!Number.isFinite(delay) || delay < 0) delay = VERIFY_RETRY_DELAYS_MS[attempt - 1] || 0;
        if (typeof options.onRetry === "function") {
          try { options.onRetry(attempt, maxAttempts, lastError, delay); } catch (_) {}
        }
        await wait(Math.min(delay, 5000));
      }
    }
    throw lastError || new Error("Payment verification could not be completed.");
  }

  function storageKey(product, scope, context) {
    product = String(product || "").toLowerCase();
    scope = String(scope || "default");
    context = String(context == null ? "" : context);
    if (!/^[a-z][a-z0-9_-]{1,31}$/.test(product) ||
        !/^[A-Za-z0-9:_-]{1,96}$/.test(scope) ||
        !/^[A-Za-z0-9:_-]{1,192}$/.test(context)) {
      throw new Error("Invalid payment checkout scope or resource context");
    }
    return PREFIX + product + ":" + scope + ":" + context;
  }

  function read(product, scope, context) {
    var normalizedProduct = String(product || "").toLowerCase();
    var normalizedScope = String(scope || "default");
    var normalizedContext = String(context == null ? "" : context);
    var key = storageKey(normalizedProduct, normalizedScope, normalizedContext);
    var raw;
    try { raw = root.localStorage.getItem(key); }
    catch (_) { throw new Error("Browser storage is unavailable. Enable site storage to preserve payment recovery."); }
    if (!raw) return null;
    try {
      var value = JSON.parse(raw);
      if (!value || value.v !== 1 || !KEY_RE.test(String(value.checkout_key || "")) ||
          value.product !== normalizedProduct || value.scope !== normalizedScope ||
          value.context !== normalizedContext) throw new Error("invalid");
      return value;
    } catch (_) {
      // A malformed record must not be silently treated as a new payment. That
      // could allocate another address while the previous one has been paid.
      throw new Error("A saved payment recovery record is damaged. Do not pay again; contact support.");
    }
  }

  function persist(record) {
    var key = storageKey(record.product, record.scope, record.context);
    try { root.localStorage.setItem(key, JSON.stringify(record)); }
    catch (_) { throw new Error("Could not persist the payment recovery key. No payment request was sent."); }
    return record;
  }

  function newKey() {
    var cryptoApi = root.crypto || root.msCrypto;
    if (!cryptoApi || typeof cryptoApi.getRandomValues !== "function") {
      throw new Error("Secure random generation is unavailable. Payment checkout is blocked.");
    }
    var bytes = new Uint8Array(32);
    cryptoApi.getRandomValues(bytes);
    var out = "";
    for (var i = 0; i < bytes.length; i++) out += bytes[i].toString(16).padStart(2, "0");
    return out;
  }

  function begin(product, scope, context) {
    var normalizedProduct = String(product || "").toLowerCase();
    var normalizedScope = String(scope || "default");
    var normalizedContext = String(context == null ? "" : context);
    // Context is part of the storage key. Different resources on the same plan
    // retain independent recovery pointers instead of overwriting one another.
    var existing = read(normalizedProduct, normalizedScope, normalizedContext);
    if (existing) return existing;
    return persist({
      v: 1,
      product: normalizedProduct,
      scope: normalizedScope,
      context: normalizedContext,
      checkout_key: newKey(),
      created_at: new Date().toISOString(),
      intent_id: null,
      amount_nch: null,
      plan: null,
      expires_at: null,
      pay_address: null,
      status: "not_created",
      tx_hash: ""
    });
  }

  function saveIntent(record, data) {
    if (!record || !KEY_RE.test(String(record.checkout_key || "")) || !data || !data.intent_id) {
      throw new Error("The server returned an invalid payment intent.");
    }
    var next = Object.assign({}, record, {
      intent_id: String(data.intent_id),
      amount_nch: data.amount_nch,
      plan: data.plan || data.package && data.package.id || record.plan || null,
      expires_at: data.expires_at || null,
      pay_address: data.pay_address || null,
      address_source: String(data.address_source || "unknown"),
      recoverable_after_expiry: data.recoverable_after_expiry === true,
      status: String(data.status || "pending"),
      resumed: !!data.resumed
    });
    return persist(next);
  }

  function saveTx(record, txHash) {
    if (!record) return null;
    var tx = String(txHash || "").trim();
    if (tx && !/^[0-9a-f]{64}$/i.test(tx)) return record;
    record.tx_hash = tx;
    return persist(record);
  }

  function clear(recordOrProduct, scope, context) {
    var product = typeof recordOrProduct === "string" ? recordOrProduct : recordOrProduct && recordOrProduct.product;
    var scoped = typeof recordOrProduct === "string" ? scope : recordOrProduct && recordOrProduct.scope;
    var resource = typeof recordOrProduct === "string" ? context : recordOrProduct && recordOrProduct.context;
    if (!product || !scoped || resource == null || String(resource) === "") return false;
    try { root.localStorage.removeItem(storageKey(product, scoped, resource)); return true; }
    catch (_) { return false; }
  }

  function state(dataOrRecord) {
    var status = String(dataOrRecord && dataOrRecord.status || "pending").toLowerCase();
    if (status === "paid" || status === "consumed") return "paid";
    if (status === "pending") return "pending";
    if (status === "expired" && dataOrRecord && dataOrRecord.recoverable_after_expiry === true) return "recover";
    return "closed";
  }

  root.NessPaymentCheckout = Object.freeze({
    begin: begin, read: read, saveIntent: saveIntent, saveTx: saveTx, clear: clear,
    state: state,
    verifyWithRetry: verifyWithRetry,
    verifyFetch: verifyFetch,
    isRetryableVerificationError: isRetryableVerificationError,
    formatNchExact: formatNchExact,
    formatNchCompact: formatNchCompact,
    loadCatalogPrices: loadCatalogPrices
  });
})(typeof window !== "undefined" ? window : this);
