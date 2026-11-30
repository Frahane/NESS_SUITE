/* Shared suite navigation — products + companion tools (identical on every page) */
(function () {
  var POISONER_REPO = "https://github.com/Jeff-Bouchard/privateness-data-poisoner";
  /* Archive of default branch (master) — verified downloadable */
  var POISONER_ZIP =
    "https://github.com/Jeff-Bouchard/privateness-data-poisoner/archive/refs/heads/master.zip";

  function ensureNav() {
    if (document.getElementById("suite-root")) return;

    const root = document.createElement("div");
    root.id = "suite-root";
    root.innerHTML =
      '<button type="button" class="suite-burger" id="suite-burger" aria-label="Open suite menu" aria-controls="suite-drawer" aria-expanded="false">' +
        '<span></span><span></span><span></span>' +
      "</button>" +
      '<div class="suite-backdrop" id="suite-backdrop" hidden></div>' +
      '<nav class="suite-drawer" id="suite-drawer" aria-label="NESS Suite" aria-hidden="true">' +
        '<div class="suite-drawer-scroll" id="suite-drawer-scroll">' +
        '<div class="suite-drawer-head">NESS SUITE</div>' +
        '<a class="suite-link" data-suite="suite" href="/suite"><svg class="suite-nav-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M3.5 10.5 12 3.8l8.5 6.7v9.1a1.4 1.4 0 0 1-1.4 1.4H4.9a1.4 1.4 0 0 1-1.4-1.4z"/><path d="M9 21v-6.4h6V21"/></svg><span>Home</span></a>' +
        '<a class="suite-link" data-suite="mail" href="/"><svg class="suite-nav-icon" viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="5" width="18" height="14" rx="2"/><path d="m4 7 8 6 8-6"/></svg><span>NESS TempMail</span></a>' +
        '<a class="suite-link" data-suite="burn" href="/burn"><svg class="suite-nav-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3.5c1.7 2.8 4.4 4.4 4.4 8.1a4.4 4.4 0 1 1-8.8 0c0-1.6.7-3.1 2-4.5.1 2 1 2.7 1.7 3.1.7-2.4.9-4.5.7-6.7Z"/></svg><span>NESS Burn <span class="suite-link-hint">· notes / files / voice</span></span></a>' +
        '<a class="suite-link" data-suite="invoice" href="/invoice"><svg class="suite-nav-icon" viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="5" width="18" height="14" rx="2"/><path d="M7 10h10M7 14h4"/></svg><span>NESS Pay</span></a>' +
        '<a class="suite-link" data-suite="storage" href="/storage"><svg class="suite-nav-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M4 7.5 12 3l8 4.5v9L12 21l-8-4.5z"/><path d="m4.3 7.7 7.7 4.4 7.7-4.4M12 12.1V21"/></svg><span>NESS Storage</span></a>' +
        '<a class="suite-link" data-suite="wormhole" href="/wormhole"><svg class="suite-nav-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M8 8.5 5.5 6A3.2 3.2 0 0 0 1 10.5l4.3 4.3a3.2 3.2 0 0 0 4.5 0l2.4-2.4m3.8 3.1 2.5 2.5a3.2 3.2 0 0 0 4.5-4.5l-4.3-4.3a3.2 3.2 0 0 0-4.5 0l-2.4 2.4"/></svg><span>NESS Wormhole</span></a>' +
        '<a class="suite-link" data-suite="ssh" href="/ssh-access"><svg class="suite-nav-icon" viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="4.5" width="18" height="15" rx="2"/><path d="m7 9 3 3-3 3m5 0h5"/></svg><span>EmerSSH <span class="suite-link-hint">· SSH Access</span></span></a>' +
        '<a class="suite-link" data-suite="voip" href="/voip"><svg class="suite-nav-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M7.1 4.4 9.4 7.7 7.8 9.3c1.1 2.2 2.8 3.9 5 5l1.6-1.6 3.3 2.3-.6 3.1c-.2.8-1 1.3-1.8 1.2C8.7 18.4 5.6 15.3 4.7 8.7c-.1-.8.4-1.6 1.2-1.8l1.2-.3Z"/></svg><span>NESS Voice <span class="suite-link-hint">· private calls</span></span></a>' +
        '<a class="suite-link" data-suite="console" href="/console"><svg class="suite-nav-icon" viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="4" width="18" height="16" rx="2"/><path d="M7 8h3M7 12h3M7 16h3M14 8h3M14 12h3M14 16h3"/></svg><span>NESS Suite Console <span class="suite-link-hint">· OSI L0 → L7</span></span></a>' +
        '<div class="suite-sep" role="separator" aria-hidden="true"></div>' +
        '<div class="suite-section-label">Companion</div>' +
        '<button type="button" class="suite-link suite-link-ext suite-link-btn" data-suite="poisoner" id="suite-poisoner-btn" ' +
          'aria-haspopup="dialog" ' +
          'aria-label="Install Data Poisoner browser extension, free beta">' +
          '<span class="suite-link-row">' +
            '<span class="suite-link-main">Data Poisoner</span>' +
            '<span class="suite-badge" title="Free browser extension, beta">Free · Beta</span>' +
          '</span>' +
          '<span class="suite-link-hint">Browser extension · offensive privacy</span>' +
        '</button>' +
        '<p class="suite-drawer-note">Offensive privacy, not only defense.</p>' +
        '<button type="button" class="suite-drawer-theme" data-ness-theme-toggle aria-label="Switch theme" title="Switch theme"><svg class="icon-moon" viewBox="0 0 24 24" aria-hidden="true"><path d="M20.5 14.2A8.3 8.3 0 0 1 9.8 3.5 8.7 8.7 0 1 0 20.5 14.2Z"/></svg><svg class="icon-sun" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M4.93 4.93l1.4 1.4m11.34 11.34 1.4 1.4M2 12h2m16 0h2M4.93 19.07l1.4-1.4M17.67 6.33l1.4-1.4"/></svg><span>Switch appearance</span></button>' +
        '<p class="suite-drawer-foot">PrivateNess Network</p>' +
        '</div>' +
      "</nav>";
    document.body.appendChild(root);

    // Keep the 36px tile separate from the SVG viewport. Putting padding and
    // borders on the SVG itself caused visual optical-centering differences.
    root.querySelectorAll("svg.suite-nav-icon").forEach(function (icon) {
      const tile = document.createElement("span");
      tile.className = "suite-icon-tile";
      tile.setAttribute("aria-hidden", "true");
      icon.parentNode.insertBefore(tile, icon);
      tile.appendChild(icon);
    });

    const path = location.pathname || "/";
    let active = "mail";
    if (path === "/suite") active = "suite";
    else if (path === "/console" || path.indexOf("/console/") === 0) active = "console";
    else if (path.indexOf("/burn") === 0) active = "burn";
    else if (path.indexOf("/invoice") === 0) active = "invoice";
    else if (path.indexOf("/storage") === 0) active = "storage";
    else if (path.indexOf("/wormhole") === 0) active = "wormhole";
    else if (path.indexOf("/ssh") === 0) active = "ssh";
    else if (path.indexOf("/voip") === 0) active = "voip";
    root.querySelectorAll(".suite-link[data-suite]").forEach(function (a) {
      const id = a.getAttribute("data-suite");
      if (id === active) {
        a.classList.add("is-active");
        a.setAttribute("aria-current", "page");
      }
    });

    const burger = document.getElementById("suite-burger");
    const drawer = document.getElementById("suite-drawer");
    const backdrop = document.getElementById("suite-backdrop");

    // Drawer clicks intentionally stop bubbling to the document. Bind the
    // appearance control directly so the shared theme controller always runs.
    const drawerThemeButton = drawer.querySelector("[data-ness-theme-toggle]");
    if (drawerThemeButton && drawerThemeButton.dataset.themeBound !== "1") {
      drawerThemeButton.dataset.themeBound = "1";
      drawerThemeButton.addEventListener("click", function (event) {
        event.preventDefault();
        if (window.NessTheme && typeof window.NessTheme.toggle === "function") {
          window.NessTheme.toggle();
        }
      });
    }

    var previousFocus = null;

    function open() {
      if (drawer.classList.contains("open")) return;
      previousFocus = document.activeElement;
      drawer.classList.add("open");
      backdrop.hidden = false;
      document.body.classList.add("suite-nav-open");
      requestAnimationFrame(function () { backdrop.classList.add("open"); });
      burger.setAttribute("aria-expanded", "true");
      burger.setAttribute("aria-label", "Close suite menu");
      burger.setAttribute("title", "Close suite menu");
      drawer.setAttribute("aria-hidden", "false");
      var firstLink = drawer.querySelector(".suite-link");
      if (firstLink) firstLink.focus();
    }
    function close(restoreFocus) {
      if (!drawer.classList.contains("open")) return;
      drawer.classList.remove("open");
      backdrop.classList.remove("open");
      document.body.classList.remove("suite-nav-open");
      burger.setAttribute("aria-expanded", "false");
      burger.setAttribute("aria-label", "Open suite menu");
      burger.setAttribute("title", "Open suite menu");
      drawer.setAttribute("aria-hidden", "true");
      setTimeout(function () {
        if (!drawer.classList.contains("open")) backdrop.hidden = true;
      }, 220);
      if (restoreFocus !== false) {
        try { (previousFocus && previousFocus.focus ? previousFocus : burger).focus(); } catch (_) {}
      }
    }

    burger.addEventListener("click", function (e) {
      e.preventDefault();
      e.stopPropagation();
      if (drawer.classList.contains("open")) close();
      else open();
    });
    backdrop.addEventListener("click", function (e) {
      e.preventDefault();
      e.stopPropagation();
      close();
    });
    drawer.addEventListener("click", function (e) {
      e.stopPropagation();
    });
    document.addEventListener("keydown", function (e) {
      if (drawer.classList.contains("open") && e.key === "Tab") {
        var focusable = Array.prototype.slice.call(
          drawer.querySelectorAll('a[href], button:not([disabled]), [tabindex]:not([tabindex="-1"])')
        ).filter(function (element) {
          return !element.hidden && element.getAttribute("aria-hidden") !== "true" && element.getClientRects().length > 0;
        });
        if (focusable.length) {
          var first = focusable[0];
          var last = focusable[focusable.length - 1];
          if (e.shiftKey && (document.activeElement === first || !drawer.contains(document.activeElement))) {
            e.preventDefault();
            last.focus();
          } else if (!e.shiftKey && (document.activeElement === last || !drawer.contains(document.activeElement))) {
            e.preventDefault();
            first.focus();
          }
        } else {
          e.preventDefault();
        }
        return;
      }
      if (e.key !== "Escape") return;
      if (document.getElementById("poisoner-guide-overlay")) return;
      close(true);
    });

    drawer.addEventListener("click", function (event) {
      var link = event.target && event.target.closest ? event.target.closest("a.suite-link") : null;
      if (link) close(false);
    });

    var poisonBtn = document.getElementById("suite-poisoner-btn");
    if (poisonBtn) {
      poisonBtn.addEventListener("click", function (e) {
        e.preventDefault();
        e.stopPropagation();
        close();
        // After drawer starts closing so backdrop does not cover the guide
        setTimeout(function () {
          openPoisonerGuide();
        }, 180);
      });
    }
  }

  function openPoisonerGuide() {
    var existing = document.getElementById("poisoner-guide-overlay");
    if (existing) {
      existing.classList.add("open");
      return;
    }

    var overlay = document.createElement("div");
    overlay.id = "poisoner-guide-overlay";
    // Visibility is governed by the external shared stylesheet so strict CSP
    // pages never require an inline style attribute.
    overlay.className = "poisoner-guide-overlay open";
    overlay.setAttribute("role", "dialog");
    overlay.setAttribute("aria-modal", "true");
    overlay.setAttribute("aria-labelledby", "poisoner-guide-title");

    overlay.innerHTML =
      '<div class="modal poisoner-guide-modal">' +
        '<h3 id="poisoner-guide-title">Data Poisoner</h3>' +
        '<p class="poisoner-lead">Free browser extension (beta). It reduces tracking and can feed trackers synthetic data — on your device.</p>' +
        '<p class="poisoner-honest">Browsers do not allow websites to install extensions with one click. Install once with these steps:</p>' +
        '<ol class="poisoner-steps">' +
          '<li><strong>Download</strong> the extension folder (ZIP).</li>' +
          '<li><strong>Unpack</strong> the ZIP on your computer.</li>' +
          '<li>Open <strong>brave://extensions</strong> or <strong>chrome://extensions</strong> (paste in the address bar).</li>' +
          '<li>Turn on <strong>Developer mode</strong>.</li>' +
          '<li>Click <strong>Load unpacked</strong> and select the unpacked folder.</li>' +
        '</ol>' +
        '<div class="modal-actions poisoner-actions">' +
          '<a class="btn" id="poisoner-dl" href="' + POISONER_ZIP + '" target="_blank" rel="noopener noreferrer">Download ZIP</a>' +
          '<a class="btn btn-ghost" id="poisoner-gh" href="' + POISONER_REPO + '" target="_blank" rel="noopener noreferrer">Open on GitHub</a>' +
          '<button type="button" class="btn btn-ghost" id="poisoner-close">Close</button>' +
        '</div>' +
        '<p class="poisoner-foot">After install: choose a mode on the options page (Baseline, Moderate, or Strict + Data Poisoning).</p>' +
      '</div>';

    document.body.appendChild(overlay);

    function dismiss() {
      try { overlay.remove(); } catch (e) {}
      document.removeEventListener("keydown", onKey);
    }
    function onKey(e) {
      if (e.key === "Escape") dismiss();
    }
    document.addEventListener("keydown", onKey);

    overlay.addEventListener("click", function (e) {
      if (e.target === overlay) dismiss();
    });
    var closeBtn = document.getElementById("poisoner-close");
    if (closeBtn) closeBtn.addEventListener("click", dismiss);

    // Prefer primary ZIP; if user hits 404 on ness-network, GitHub button still works
    var dl = document.getElementById("poisoner-dl");
    if (dl) {
      dl.addEventListener("click", function () {
        /* keep default navigation; fallback documented in GitHub link */
      });
    }

    var focusEl = document.getElementById("poisoner-dl") || closeBtn;
    if (focusEl) {
      try { focusEl.focus(); } catch (e) {}
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", ensureNav);
  } else {
    ensureNav();
  }
})();
