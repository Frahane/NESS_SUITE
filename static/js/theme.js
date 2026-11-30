/* NESS Suite — one theme preference shared by every first-party service.
 * Load this small file in <head>, before stylesheets, to avoid theme flash.
 */
(function () {
  "use strict";

  var STORAGE_KEY = "ness_theme";
  var CHANNEL_NAME = "ness-suite-theme-v1";
  var channel = null;
  var currentTheme = "dark";

  function normalizeTheme(value) {
    return value === "light" ? "light" : "dark";
  }

  function readTheme() {
    try {
      var stored = localStorage.getItem(STORAGE_KEY);
      if (stored === "light" || stored === "dark") return stored;
    } catch (_) {
      // Storage can be disabled by a browser policy or an embedded context.
    }
    return currentTheme;
  }

  function updateControls(theme) {
    var buttons = document.querySelectorAll("#theme-toggle, [data-ness-theme-toggle]");
    buttons.forEach(function (button) {
      var target = theme === "light" ? "dark" : "light";
      button.setAttribute("aria-label", "Switch to " + target + " mode");
      button.setAttribute("title", "Switch to " + target + " mode");
      button.setAttribute("aria-pressed", theme === "light" ? "true" : "false");
    });
  }

  function applyTheme(value) {
    var theme = normalizeTheme(value);
    currentTheme = theme;
    var root = document.documentElement;

    if (theme === "light") root.setAttribute("data-theme", "light");
    else root.removeAttribute("data-theme");

    // Also themes native form controls and the mobile browser chrome.
    var themeColor = document.querySelector('meta[name="theme-color"]');
    if (themeColor) themeColor.setAttribute("content", theme === "light" ? "#f4f7f5" : "#080d12");

    updateControls(theme);
    try {
      document.dispatchEvent(new CustomEvent("ness:themechange", { detail: { theme: theme } }));
    } catch (_) {}
    return theme;
  }

  function saveTheme(value, broadcast) {
    var theme = normalizeTheme(value);
    try { localStorage.setItem(STORAGE_KEY, theme); } catch (_) {}
    applyTheme(theme);

    if (broadcast !== false && channel) {
      try { channel.postMessage({ type: "theme-change", theme: theme }); } catch (_) {}
    }
    return theme;
  }

  function toggleTheme() {
    return saveTheme(readTheme() === "light" ? "dark" : "light", true);
  }

  // Delegation supports all product templates without product-specific handlers.
  document.addEventListener("click", function (event) {
    var button = event.target && event.target.closest
      ? event.target.closest("#theme-toggle, [data-ness-theme-toggle]")
      : null;
    if (!button) return;
    event.preventDefault();
    toggleTheme();
  });

  // localStorage 'storage' events synchronize independent tabs and windows.
  window.addEventListener("storage", function (event) {
    if (event.key !== STORAGE_KEY) return;
    applyTheme(event.newValue);
  });

  // A page restored from the back/forward cache may have missed a cross-tab
  // message while frozen. Re-read the durable preference when it returns.
  window.addEventListener("pageshow", function () { applyTheme(readTheme()); });
  document.addEventListener("visibilitychange", function () {
    if (!document.hidden) applyTheme(readTheme());
  });

  // BroadcastChannel makes updates immediate in modern same-origin browsers;
  // the storage event remains the compatibility fallback.
  if (typeof window.BroadcastChannel === "function") {
    try {
      channel = new window.BroadcastChannel(CHANNEL_NAME);
      channel.addEventListener("message", function (event) {
        var data = event.data || {};
        if (data.type === "theme-change") applyTheme(data.theme);
      });
    } catch (_) { channel = null; }
  }

  // Expose a tiny stable API for future products; no product should reimplement it.
  window.NessTheme = Object.freeze({
    get: readTheme,
    set: saveTheme,
    toggle: toggleTheme,
    apply: applyTheme
  });

  // Execute synchronously while the parser is still in <head>, then refresh
  // labels after static page controls have been parsed.
  applyTheme(readTheme());
  document.addEventListener("DOMContentLoaded", function () { applyTheme(readTheme()); }, { once: true });
})();
