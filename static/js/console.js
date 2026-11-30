/* NESS Suite Console — every service under its OSI layer, with live status and controls. */
(function () {
  "use strict";

  var LAYERS = [
    { id: "L1", label: "L1", name: "Physical",
      role: "An SBC in the user's hands: hardware, power and keys depend on no host. On a VPS the provider holds the physical layer — yellow light, \"hosted\".",
      gap: "Software cannot prove possession: a rented dedicated server looks like a physical machine. Cellular radio, Wi-Fi, Bluetooth and physical observation stay out of software's reach.",
      green: "SBC or physical machine detected (or declared with CONSOLE_MACHINE)",
      yellow: "virtual machine or VPS — the host holds the hardware" },
    { id: "L2", label: "L2 · 2.5", name: "Link · mesh",
      role: "LBRTYnet is the true layer-2: an offline-first mesh of SBC nodes (Wi-Fi, LoRa-sized frames, UDP peer discovery and hole punching) that keeps running with no internet and no telecom. Skywire adds the 2.5 overlay: multi-hop routes chosen by the user.",
      gap: "The mesh changes who carries the frames, not the browser's TLS fingerprint or application identifiers. Radio links are observable on the air; operator independence and stable peer identifiers must be checked route by route." },
    { id: "L3", label: "L3", name: "Network",
      role: "Yggdrasil provides end-to-end encrypted IPv6 addressing; I2P a garlic-routed overlay network.",
      gap: "Yggdrasil is not an anonymizer: the address derives from the key. I2P targets its internal destinations; exits to the public web go through separate outproxies." },
    { id: "L4", label: "L4", name: "Transport",
      role: "I2P streaming; TempMail's sovereign SMTP intake, with no bounce and no enumeration.",
      gap: "No layer defeats a global timing correlator. Inbound SMTP does not enforce STARTTLS or MTA-STS." },
    { id: "L5", label: "L5", name: "Session",
      role: "EmerSSL and EmerSSH authenticate with keys published in Emercoin NVS; single-use payment intents; Wormhole licences.",
      gap: "Context-invariant authority removes escalation, not misuse inside granted authority. Key custody remains the operating risk." },
    { id: "L6", label: "L6", name: "Presentation",
      role: "NessVault client-side encryption (Burn, Storage), Wormhole sealed pairs, SSH keys generated in the browser.",
      gap: "A compromised host, a malicious browser or an authorized field that encodes a secret stay outside the model." },
    { id: "L7", label: "L7", name: "Application",
      role: "TempMail, Burn, Pay, Storage, EmerDNS, Data Poisoner: blind services, opaque tokens, no choice data exported.",
      gap: "Logins, emails, payments and native app SDKs rejoin contexts. Recoverable noise erases no information." }
  ];
  var BEDROCK = {
    title: "L0 · Identity bedrock",
    role: "Green when an identity is loaded: a local user key and WORM object à la PrivateNess (PrivatenessTools), or a koad:io sovereign entity. Keys stay with the user; Emercoin NVS serves as the directory under the dpo:PrivateNESS.Network root, held by merged PoS + PoW consensus. Factors: Ed25519 key (forgery, computational) · Emercoin NVS directory (rewrite, economic) · BCAT bone-conduction token (replay and impersonation, physical).",
    gap: "A logical foundation, not an OSI layer. A loaded key is not yet a verified identity: the id: record in NVS, view freshness and key custody must still be proven for each flow. BCAT is physical: software cannot see it, so it is armed by hand. Chaos Keys are future work and not implemented."
  };
  // home = the column the service sits in; covers = every layer it lights
  var COMPONENTS = [
    { id: "machine", name: "Machine", home: "L1", covers: ["L1"], mono: "HW" },
    { id: "lbrtynet", name: "LBRTYnet", home: "L2", covers: ["L2"], mono: "LB", note: "offline-first mesh node (FRX)",
      src: "https://gitlab.com/FRXglobal/lbrtynet" },
    { id: "skywire", name: "Skywire", home: "L2", covers: ["L2"], logo: "skywire", src: "https://github.com/skycoin/skywire" },
    { id: "yggdrasil", name: "Yggdrasil", home: "L3", covers: ["L3"], mono: "Y", src: "https://github.com/yggdrasil-network/yggdrasil-go" },
    { id: "i2p", name: "I2P", home: "L3", covers: ["L3", "L4"], mono: "I2P", src: "https://github.com/PurpleI2P/i2pd" },
    { id: "tempmail", name: "TempMail", home: "L4", covers: ["L4", "L7"], logo: "ness", href: "/" },
    { id: "emerssl", name: "EmerSSL", home: "L5", covers: ["L5"], logo: "emercoin", src: "https://github.com/emercoin/emcssl" },
    { id: "emerssh", name: "EmerSSH", home: "L5", covers: ["L5", "L6", "L7"], logo: "emercoin", href: "/ssh-access",
      src: "https://github.com/NESS-Network/emcssh" },
    { id: "pay", name: "Pay", home: "L5", covers: ["L5", "L7"], logo: "ness", href: "/invoice" },
    { id: "burn", name: "Burn", home: "L6", covers: ["L6", "L7"], logo: "ness", href: "/burn" },
    { id: "storage", name: "Storage", home: "L6", covers: ["L6", "L7"], logo: "ness", href: "/storage" },
    { id: "wormhole", name: "Wormhole", home: "L6", covers: ["L5", "L6"], logo: "ness", href: "/wormhole" },
    { id: "emerdns", name: "EmerDNS", home: "L7", covers: ["L7"], logo: "emercoin", note: "runs inside Emercoin — start / stop it there",
      src: "https://github.com/emercoin/emercoin", links: [["Free SSL · PostMet", "https://postmet.com/csr"]] },
    { id: "poisoner", name: "Data Poisoner", home: "L7", covers: ["L7"], logo: "ness", note: "browser extension — arm it by hand" },
    { id: "identity", name: "PrivateNess identity", home: "L0", covers: ["L0"], logo: "ness",
      src: "https://github.com/NESS-Network/PrivatenessTools",
      links: [["NVS Exchange", "https://nvs.ness.cx"], ["Faucet", "https://faucet.ness.cx"], ["Explorer", "https://explorer.privateness.network"]] },
    { id: "koadio", name: "koad:io", home: "L0", covers: ["L0"], mono: "k:", src: "https://github.com/koad/io" },
    { id: "emercoin", name: "Emercoin NVS", home: "L0", covers: [], supports: ["L0"], also: "L0 directory · factor 2", logo: "emercoin",
      src: "https://github.com/emercoin/emercoin", links: [["NVS Exchange", "https://nvs.ness.cx"]] },
    { id: "bcat", name: "BCAT", home: "L0", covers: [], supports: ["L0"], also: "bone conduction · physical factor", mono: "B",
      note: "Bone-Conduction Authentication Token: signed key + NVS binding + live bone-conduction voiceprint, single-use nonce. The air-bone impedance mismatch makes the channel unreachable to replay. Physical — arm it by hand." },
    { id: "chaoskeys", name: "Chaos Keys", home: "L0", covers: [], supports: ["L0"], also: "physical events as proof", mono: "CK",
      note: "Irreversible physical events turned into authenticated digital proof." }
  ];
  // Not a running service: shown grey, never armed, never counted as down
  function isResearch(c) { return !!(detected[c.id] && detected[c.id].state === "research"); }
  function isAbsent(c) { return !!(detected[c.id] && detected[c.id].state === "absent"); }
  var CHAOS = ["#2fd3b0", "#3a9ff0", "#f2c230", "#f08a3a", "#f07070"];
  var GREEN = "#57e36b";
  var YELLOW = "#e3c157";
  var KIND_TAG = { sbc: "SBC", metal: "physical", hosted: "hosted" };
  var DARK = "#1c232a";

  var detected = {};   // id -> {state, via, kind?}
  var controls = {};   // id -> {start, stop, toggle, enabled, backend}
  var canControl = false;
  var override = {};   // id -> true | false (manual arming), absent = follow detection
  var probesOk = null;
  var suite = null;
  var holding = false;
  var busy = false;
  var pending = {};    // id -> action in flight
  var notes = {};      // id -> {ok, text} last action result
  var selected = null;
  var bays = [];
  var cards = {};
  var chaosTimer = null;
  var token = (document.querySelector('meta[name="ness-console-token"]') || {}).content || "";
  if (token.indexOf("{{") === 0) token = "";

  function $(id) { return document.getElementById(id); }
  function byId(id) { return COMPONENTS.filter(function (c) { return c.id === id; })[0]; }

  function isOn(c) {
    if (Object.prototype.hasOwnProperty.call(override, c.id)) return override[c.id];
    return isDetected(c);
  }
  function isDetected(c) { return !!(detected[c.id] && detected[c.id].state === "live"); }
  function isDisabled(c) { return !!(detected[c.id] && detected[c.id].state === "disabled"); }
  function coverers(layerId) { return COMPONENTS.filter(function (c) { return c.covers.indexOf(layerId) !== -1; }); }
  function isHosted(c) { return !!(detected[c.id] && detected[c.id].kind === "hosted"); }
  function layerHosted(layerId) {
    var on = coverers(layerId).filter(isOn);
    return !holding && on.length > 0 && on.every(isHosted);
  }
  function layerLocked(layerId) {
    return !holding && !layerHosted(layerId) && coverers(layerId).some(isOn);
  }
  function layerEngaged(layerId) { return coverers(layerId).some(isOn); }

  function names(list) { return list.map(function (c) { return c.name; }).join(", "); }

  // Hover tip: what lights this layer green / yellow, and when it is unmanaged.
  function tipFor(L) {
    var by = names(coverers(L.id));
    return [
      L.label + " · " + L.name,
      "Green: " + (L.green || "one of " + by + " is on — detected running here, or armed by hand"),
      "Yellow: " + (L.yellow || "not used on this layer (L1 only); a hand-armed service shows yellow"),
      "Blinking: not managed — " + by + " off, offline or cut"
    ].join("\n");
  }
  function bedrockTip() {
    return [
      BEDROCK.title,
      "Green: an identity is loaded — PrivateNess WORM user record + local key, or a koad:io master fingerprint",
      "Dark: no identity loaded (Emercoin NVS alone is only the directory; BCAT and Chaos Keys strengthen an identity, they do not replace it)",
      "Not an OSI layer: the foundation the other layers stand on"
    ].join("\n");
  }

  // ---- service cards -------------------------------------------------------

  // green | yellow | red | grey
  function colorOf(c) {
    if (isDisabled(c)) return "grey";
    var on = isOn(c), det = isDetected(c);
    if (on && det) return isHosted(c) ? "yellow" : "green";
    if (on) return "yellow";
    var st = detected[c.id] && detected[c.id].state;
    if (st === "unknown" || st === "research" || st === "absent" || !probesOk) return "grey";
    return "red";
  }
  function stateText(c) {
    var d = detected[c.id] || {};
    var on = isOn(c), det = isDetected(c);
    if (isDisabled(c)) return "disabled";
    if (isResearch(c)) return "future work — not implemented";
    if (on && det) return (d.kind ? KIND_TAG[d.kind] || "running" : "running") + (d.via ? " · " + d.via : "");
    if (on) return "armed by hand";
    if (det) return "cut (view)";
    if (d.state === "unknown") return "not detectable" + (d.via && d.via !== "not detectable" ? " · " + d.via : "");
    if (d.state === "absent") return "not installed" + (d.via && d.via.indexOf("not installed") !== 0 ? " · " + d.via : "");
    if (!probesOk) return "no detection";
    return (c.id === "identity" || c.id === "koadio" ? "not loaded" : "stopped") + (d.via ? " · " + d.via : "");
  }

  function makeCard(c) {
    var el = document.createElement("div");
    el.className = "svc";
    var also = c.covers.filter(function (l) { return l !== c.home; });
    if (c.also) also = also.concat([c.also]);
    else if (c.supports) also = also.concat(c.supports.map(function (l) { return l + " directory"; }));
    el.innerHTML =
      '<div class="svc-top"><span class="dot" aria-hidden="true"></span>' +
      (c.logo ? '<img class="svc-logo" src="/static/img/logos/' + c.logo + '.png" alt="" width="16" height="16">'
        : c.mono ? '<span class="svc-mono" aria-hidden="true">' + c.mono + "</span>" : "") +
      (c.href ? '<a class="svc-name" href="' + c.href + '">' + c.name + "</a>" : '<span class="svc-name">' + c.name + "</span>") +
      (c.src ? '<a class="svc-src" href="' + c.src + '" target="_blank" rel="noopener noreferrer" title="Source: ' + c.src + '">' +
        (c.src.indexOf("gitlab.com") !== -1 ? "GitLab" : "GitHub") + " ↗</a>" : "") +
      "</div>" +
      '<div class="svc-state"></div>' +
      (also.length ? '<div class="svc-also">also ' + also.join(", ") + "</div>" : "") +
      (c.links ? '<div class="svc-links">' + c.links.map(function (l) {
        return '<a href="' + l[1] + '" target="_blank" rel="noopener noreferrer" title="' + l[1] + '">' + l[0] + " ↗</a>";
      }).join("") + "</div>" : "") +
      '<div class="svc-ctl"></div>' +
      '<div class="svc-btns"></div>' +
      '<div class="svc-msg"></div>';
    cards[c.id] = el;
    return el;
  }

  function btn(label, title, cls, onClick, disabled) {
    var b = document.createElement("button");
    b.type = "button";
    b.className = "sb " + (cls || "");
    b.textContent = label;
    b.title = title;
    b.disabled = !!disabled;
    b.addEventListener("click", onClick);
    return b;
  }

  function renderCard(c) {
    var el = cards[c.id];
    var color = colorOf(c);
    el.className = "svc c-" + color + (pending[c.id] ? " busy" : "");
    el.title = c.name + " — " + stateText(c) + (c.note ? "\n" + c.note : "");
    el.querySelector(".svc-state").textContent = pending[c.id] ? pending[c.id] + "…" : stateText(c);

    var ctl = controls[c.id] || {};
    el.querySelector(".svc-ctl").textContent = canControl && ctl.backend ? "ctl: " + ctl.backend : "";
    var box = el.querySelector(".svc-btns");
    box.innerHTML = "";
    var running = isDetected(c);
    var p = !!pending[c.id];
    if (canControl && (ctl.start || ctl.stop)) {
      var via = ctl.backend ? " (" + ctl.backend + ")" : "";
      if (ctl.start) {
        box.appendChild(btn("Start", "Start " + c.name + via, "go", function () { act(c, "start"); },
          p || running || isDisabled(c)));
      }
      if (ctl.stop) {
        box.appendChild(btn("Stop", "Stop " + c.name + via, "halt", function () { act(c, "stop"); },
          p || !running));
      }
    }
    if (!isResearch(c)) box.appendChild(btn("Status", "Re-check " + c.name + " now", "", function () { checkOne(c); }, p));
    if (canControl && ctl.toggle) {
      var en = ctl.enabled !== false;
      box.appendChild(btn(en ? "Disable" : "Enable",
        en ? "Turn " + c.name + " off: its pages and API answer 503" : "Turn " + c.name + " back on",
        en ? "toggle" : "toggle off", function () { act(c, en ? "disable" : "enable"); }, p));
    }
    var manual = (detected[c.id] && detected[c.id].state === "unknown") || !probesOk;
    if (manual && !isDisabled(c) && !isResearch(c)) {
      box.appendChild(btn(isOn(c) ? "Disarm" : "Arm",
        "Not detectable from here: mark " + c.name + " as running by hand (yellow)", "", function () {
          if (busy) return;
          override[c.id] = !isOn(c);
          render();
        }, p));
    }
    var n = notes[c.id];
    var msg = el.querySelector(".svc-msg");
    msg.textContent = n ? n.text : (c.note || "");
    msg.className = "svc-msg" + (n ? (n.ok ? " ok" : " err") : "");
  }

  function buildRack() {
    var rack = $("rack");
    LAYERS.forEach(function (L, i) {
      var col = document.createElement("div");
      col.className = "col";
      col.setAttribute("role", "listitem");
      var b = document.createElement("button");
      b.type = "button";
      b.className = "bay";
      b.title = tipFor(L);
      b.innerHTML =
        '<span class="leds" aria-hidden="true">' + '<span class="led"></span>'.repeat(4) + "</span>" +
        '<span class="bay-id">' + L.label + "</span>" +
        '<span class="bay-name">' + L.name + "</span>";
      b.addEventListener("click", function () { select(i); });
      var list = document.createElement("div");
      list.className = "svc-list";
      COMPONENTS.filter(function (c) { return c.home === L.id; }).forEach(function (c) { list.appendChild(makeCard(c)); });
      col.appendChild(b);
      col.appendChild(list);
      rack.appendChild(col);
      bays.push(b);
    });
    var l0 = $("svc-L0");
    COMPONENTS.filter(function (c) { return c.home === "L0"; }).forEach(function (c) { l0.appendChild(makeCard(c)); });
    var bed = $("bedrock");
    bed.title = bedrockTip();
    bed.addEventListener("click", function () { select("L0"); });
  }

  function fmtUptime(s) {
    if (s < 60) return s + "s";
    if (s < 3600) return Math.floor(s / 60) + "m";
    if (s < 86400) return Math.floor(s / 3600) + "h " + Math.floor((s % 3600) / 60) + "m";
    return Math.floor(s / 86400) + "d " + Math.floor((s % 86400) / 3600) + "h";
  }

  function renderSuite() {
    var services = COMPONENTS.filter(function (c) { return c.id !== "machine" && c.home !== "L0" && !isAbsent(c); });
    var running = services.filter(isDetected).length;
    var meta;
    if (!probesOk) meta = "running · detection off (not on this machine)";
    else meta = "running · up " + fmtUptime(suite ? suite.uptime : 0) +
      (suite && suite.http_port ? " · http " + suite.http_port : "") +
      (canControl ? " · controls on" : " · controls off");
    $("suite-meta").textContent = meta;
    var dis = suite && suite.disabled ? suite.disabled.length : 0;
    $("suite-count").textContent = probesOk ? running + "/" + services.length + " services running" +
      (dis ? " · " + dis + " disabled" : "") : "";
  }

  function render() {
    var locked = 0;
    LAYERS.forEach(function (L, i) {
      var b = bays[i];
      var lk = layerLocked(L.id);
      var ho = layerHosted(L.id);
      b.classList.toggle("lock", lk);
      b.classList.toggle("hosted", ho);
      b.classList.toggle("eng", lk || ho || (holding && layerEngaged(L.id)));
      b.classList.toggle("sel", selected === i);
      b.setAttribute("aria-label", L.label + " " + L.name +
        (lk ? ", locked" : ho ? ", hosted" : ", not covered"));
      if (lk || ho) {
        if (lk) locked++;
        b.querySelectorAll(".led").forEach(function (d) { d.style.backgroundColor = lk ? GREEN : YELLOW; });
      }
    });
    var bed = $("bedrock");
    var bedOn = !holding && COMPONENTS.some(function (c) { return c.covers.indexOf("L0") !== -1 && isOn(c); });
    bed.classList.toggle("lock", bedOn);
    bed.setAttribute("aria-pressed", selected === "L0" ? "true" : "false");

    COMPONENTS.forEach(renderCard);
    renderSuite();

    var msg;
    if (holding) msg = "> engaging…";
    else {
      msg = "> " + locked + "/7 layers locked · L0 " + (bedOn ? "anchored" : "not anchored");
      if (layerHosted("L1")) msg += " · L1 hosted";
      if (locked === 7 && bedOn) msg += "  // full armour";
      if (probesOk === false) msg += "  · detection unavailable, manual mode";
    }
    $("readout").textContent = msg;
    if (selected !== null) renderDetail();
  }

  function chaos() {
    LAYERS.forEach(function (L, i) {
      if (layerLocked(L.id) || layerHosted(L.id)) return;
      bays[i].querySelectorAll(".led").forEach(function (d) {
        d.style.backgroundColor = Math.random() < 0.2 ? DARK : CHAOS[Math.floor(Math.random() * CHAOS.length)];
      });
    });
  }
  var reduce = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  function chaosSpeed(ms) {
    clearInterval(chaosTimer);
    chaosTimer = setInterval(chaos, reduce ? 1500 : ms);
  }

  function select(which) {
    selected = which;
    render();
    renderDetail();
  }

  function esc(s) {
    return String(s).replace(/[&<>"]/g, function (ch) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[ch];
    });
  }

  function renderDetail() {
    var title, role, gap, list;
    if (selected === "L0") {
      title = BEDROCK.title; role = BEDROCK.role; gap = BEDROCK.gap;
      list = coverers("L0").concat(COMPONENTS.filter(function (c) {
        return (c.supports || []).indexOf("L0") !== -1;
      }));
    } else {
      var L = LAYERS[selected];
      title = L.label + " · " + L.name; role = L.role; gap = L.gap; list = coverers(L.id);
    }
    $("detail-title").textContent = title;
    var chips = list.length
      ? list.map(function (c) {
          return '<span class="chip' + (isOn(c) ? " on" : "") + '">' + esc(c.name) + " · " + esc(stateText(c)) + "</span>";
        }).join("")
      : '<span class="chip">no component</span>';
    $("detail-body").innerHTML =
      '<div class="who">' + chips + "</div>" +
      "<h4>What holds the layer</h4><p>" + esc(role) + "</p>" +
      "<h4>Blind spot</h4><p>" + esc(gap) + "</p>";
  }

  function replay(el, cls) {
    el.classList.remove(cls);
    void el.offsetWidth;
    el.classList.add(cls);
  }

  function log(text, ok) {
    var el = $("ctl-log");
    el.textContent = text;
    el.className = "ctl-log " + (ok ? "ok" : "err");
  }

  // ---- actions -------------------------------------------------------------

  function ram() {
    if (busy) return;
    busy = true;
    $("btn-ram").disabled = true;
    COMPONENTS.forEach(function (c) { if (!isDisabled(c) && !isResearch(c)) override[c.id] = true; });
    holding = true;
    render();
    chaos();
    chaosSpeed(90);
    setTimeout(function () {
      holding = false;
      chaosSpeed(260);
      replay($("panel"), "jolt");
      replay($("flash"), "go");
      bays.forEach(function (b) { replay(b, "hit"); });
      busy = false;
      $("btn-ram").disabled = false;
      render();
    }, 1500);
  }

  function cut() {
    if (busy) return;
    COMPONENTS.forEach(function (c) { override[c.id] = false; });
    render();
    chaos();
  }

  function apply(data) {
    probesOk = !!data.probes;
    detected = data.components || {};
    controls = data.controls || {};
    canControl = !!data.control && !!token;
    suite = data.suite || null;
    $("probe-note").hidden = probesOk;
  }

  function fetchStatus(fresh) {
    return fetch("/api/console/status" + (fresh ? "?fresh=1" : ""),
      { headers: { Accept: "application/json" }, cache: "no-store" })
      .then(function (r) { return r.ok ? r.json() : { probes: false, components: {} }; })
      .catch(function () { return { probes: false, components: {} }; });
  }

  function probe(resetOverrides, fresh) {
    var b = $("btn-probe");
    b.disabled = true;
    return fetchStatus(fresh).then(function (data) {
      apply(data);
      if (resetOverrides) override = {};
      b.disabled = false;
      if (!busy) render();
      chaos();
    });
  }

  function checkOne(c) {
    pending[c.id] = "checking";
    renderCard(c);
    fetchStatus(true).then(function (data) {
      apply(data);
      delete override[c.id];
      delete pending[c.id];
      notes[c.id] = { ok: true, text: "checked " + new Date().toLocaleTimeString() };
      render();
      replay(cards[c.id], "pulse");
    });
  }

  var VERB = { start: "starting", stop: "stopping", enable: "enabling", disable: "disabling" };

  function act(c, action) {
    if (!token || pending[c.id]) return;
    pending[c.id] = VERB[action];
    renderCard(c);
    fetch("/api/console/control", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Console-Token": token, Accept: "application/json" },
      body: JSON.stringify({ id: c.id, action: action }),
      cache: "no-store"
    })
      .then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (j) {
          if (!r.ok && !j.message) j.message = j.error || ("HTTP " + r.status);
          return j;
        });
      })
      .catch(function () { return { ok: false, message: "suite unreachable" }; })
      .then(function (res) {
        notes[c.id] = { ok: !!res.ok, text: res.message || (res.ok ? "done" : "failed") };
        log("> " + c.name + " " + action + ": " + notes[c.id].text, !!res.ok);
        // services take a moment to bind their ports
        return new Promise(function (r) { setTimeout(r, action === "start" ? 1500 : 400); });
      })
      .then(function () { return fetchStatus(true); })
      .then(function (data) {
        apply(data);
        delete override[c.id];
        delete pending[c.id];
        render();
        chaos();
        replay(cards[c.id], "pulse");
      });
  }

  // ---- terminal drawer: live server output --------------------------------

  var term = { open: false, since: 0, timer: null, lines: 0 };
  var TERM_MAX = 800;

  function termClass(s) {
    if (/^\[CONSOLE\].*: ok /.test(s)) return "ok";
    if (/traceback|error|exception|failed|fatal|could not/i.test(s)) return "err";
    if (/warn|missing|disabled|skip/i.test(s)) return "warn";
    if (/^\[CONSOLE\].*: ok|listening|serving|running on|registered/i.test(s)) return "ok";
    if (/^\s*[=\-·]/.test(s)) return "dim";
    return "";
  }
  function termAppend(lines) {
    var out = $("term-out");
    var frag = document.createDocumentFragment();
    lines.forEach(function (l) {
      var row = document.createElement("div");
      var t = document.createElement("span");
      t.className = "t";
      t.textContent = new Date(l.t * 1000).toLocaleTimeString() + "  ";
      var s = document.createElement("span");
      s.className = termClass(l.s);
      s.textContent = l.s;
      row.appendChild(t);
      row.appendChild(s);
      frag.appendChild(row);
    });
    out.appendChild(frag);
    term.lines += lines.length;
    while (term.lines > TERM_MAX && out.firstChild) { out.removeChild(out.firstChild); term.lines--; }
    if ($("term-follow").checked) out.scrollTop = out.scrollHeight;
  }
  function termPoll() {
    if (!term.open) return;
    fetch("/api/console/log?since=" + term.since,
      { headers: { Accept: "application/json", "X-Console-Token": token }, cache: "no-store" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (j) {
        if (!j) { $("term-meta").textContent = "server unreachable"; return; }
        if (j.lines.length) termAppend(j.lines);
        term.since = j.last;
        $("term-meta").textContent = "live · " + term.lines + " lines";
      })
      .catch(function () { $("term-meta").textContent = "server unreachable"; });
  }
  function termSet(open) {
    term.open = open;
    $("term").classList.toggle("open", open);
    $("term-body").hidden = !open;
    $("term-toggle").setAttribute("aria-expanded", open ? "true" : "false");
    try { localStorage.setItem("ness_console_term", open ? "1" : "0"); } catch (e) {}
    clearInterval(term.timer);
    if (!open) { $("term-meta").textContent = term.lines ? term.lines + " lines · closed" : ""; return; }
    if (!token) {
      $("term-out").textContent = "Server output is only shown on this machine (127.0.0.1).";
      $("term-meta").textContent = "";
      return;
    }
    termPoll();
    term.timer = setInterval(function () { if (!document.hidden) termPoll(); }, 2000);
  }
  function bindTerm() {
    if (!$("term")) return;
    $("term-toggle").addEventListener("click", function () { termSet(!term.open); });
    $("term-clear").addEventListener("click", function () { $("term-out").textContent = ""; term.lines = 0; });
    var saved = null;
    try { saved = localStorage.getItem("ness_console_term"); } catch (e) {}
    termSet(saved === "1");
  }

  function boot() {
    bindTerm();
    buildRack();
    $("btn-ram").addEventListener("click", ram);
    $("btn-cut").addEventListener("click", cut);
    $("btn-probe").addEventListener("click", function () { notes = {}; probe(true, true); });
    chaos();
    chaosSpeed(260);
    render();
    probe(true, false);
    setInterval(function () {
      if (!busy && !document.hidden && !Object.keys(pending).length) probe(false, false);
    }, 20000);
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
  else boot();
})();
