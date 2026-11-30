"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");

const source = fs.readFileSync(path.join(__dirname, "../static/js/theme.js"), "utf8");
const sharedStorage = new Map([["ness_theme", "dark"]]);
const channels = new Set();

class FakeBroadcastChannel {
  constructor(name) {
    this.name = name;
    this.listeners = new Map();
    channels.add(this);
  }
  addEventListener(type, callback) {
    const list = this.listeners.get(type) || [];
    list.push(callback);
    this.listeners.set(type, list);
  }
  postMessage(data) {
    for (const peer of channels) {
      if (peer !== this && peer.name === this.name) {
        for (const callback of peer.listeners.get("message") || []) callback({ data });
      }
    }
  }
}

class FakeCustomEvent {
  constructor(type, init) { this.type = type; this.detail = (init && init.detail) || {}; }
}

function makePage(blockedStorage = false) {
  const documentHandlers = new Map();
  const windowHandlers = new Map();
  const attributes = new Map();
  const buttonAttributes = new Map();
  const button = {
    setAttribute(name, value) { buttonAttributes.set(name, String(value)); },
    closest() { return this; }
  };
  const themeMeta = { content: "#080d12", setAttribute(name, value) { if (name === "content") this.content = value; } };
  const root = {
    style: {},
    setAttribute(name, value) { attributes.set(name, String(value)); },
    removeAttribute(name) { attributes.delete(name); },
    getAttribute(name) { return attributes.has(name) ? attributes.get(name) : null; }
  };
  const document = {
    documentElement: root,
    readyState: "loading",
    addEventListener(type, callback) {
      const list = documentHandlers.get(type) || [];
      list.push(callback);
      documentHandlers.set(type, list);
    },
    dispatchEvent(event) { this.lastEvent = event; return true; },
    querySelector(selector) { return selector === 'meta[name="theme-color"]' ? themeMeta : null; },
    querySelectorAll(selector) { return selector.includes("theme-toggle") ? [button] : []; },
    _handlers: documentHandlers,
    _buttonAttributes: buttonAttributes,
    _themeMeta: themeMeta
  };
  const window = {
    BroadcastChannel: FakeBroadcastChannel,
    addEventListener(type, callback) {
      const list = windowHandlers.get(type) || [];
      list.push(callback);
      windowHandlers.set(type, list);
    },
    _handlers: windowHandlers
  };
  const localStorage = {
    getItem(key) {
      if (blockedStorage) throw new Error("Storage access denied");
      return sharedStorage.has(key) ? sharedStorage.get(key) : null;
    },
    setItem(key, value) {
      if (blockedStorage) throw new Error("Storage access denied");
      sharedStorage.set(key, String(value));
    }
  };
  const context = { window, document, localStorage, BroadcastChannel: FakeBroadcastChannel, CustomEvent: FakeCustomEvent, Object, console };
  vm.runInNewContext(source, context, { filename: "theme.js" });
  return { window, document, context, button, root, themeMeta };
}

function fire(list, event) { for (const callback of list || []) callback(event); }

const pageA = makePage();
const pageB = makePage();
assert.equal(pageA.root.getAttribute("data-theme"), null, "dark is the default theme");
assert.equal(pageB.root.getAttribute("data-theme"), null, "second service begins in dark mode");

// Clicking the theme toggle on one page updates local storage and every peer tab.
let prevented = false;
fire(pageA.document._handlers.get("click"), {
  target: { closest() { return pageA.button; } },
  preventDefault() { prevented = true; }
});
assert.equal(prevented, true);
assert.equal(sharedStorage.get("ness_theme"), "light");
assert.equal(pageA.root.getAttribute("data-theme"), "light");
assert.equal(pageB.root.getAttribute("data-theme"), "light", "BroadcastChannel synchronizes open services");
assert.equal(pageA.themeMeta.content, "#f4f7f5");
assert.equal(pageA.document._buttonAttributes.get("aria-label"), "Switch to dark mode");

// Storage events cover browsers without BroadcastChannel.
sharedStorage.set("ness_theme", "dark"); // Browser commits the new value before firing storage.
fire(pageB.window._handlers.get("storage"), { key: "ness_theme", newValue: "dark" });
assert.equal(pageB.root.getAttribute("data-theme"), null);

// pageshow rehydrates a page that may have been frozen in the back/forward cache.
sharedStorage.set("ness_theme", "light");
fire(pageB.window._handlers.get("pageshow"), {});
assert.equal(pageB.root.getAttribute("data-theme"), "light");

// DOM-ready refresh updates controls parsed after the synchronous <head> script.
fire(pageA.document._handlers.get("DOMContentLoaded"), {});
assert.equal(pageA.document._buttonAttributes.get("aria-label"), "Switch to dark mode");

// Even when storage is blocked, the current document must still be able to toggle.
const privatePage = makePage(true);
fire(privatePage.document._handlers.get("click"), {
  target: { closest() { return privatePage.button; } },
  preventDefault() {}
});
assert.equal(privatePage.root.getAttribute("data-theme"), "light");
fire(privatePage.document._handlers.get("click"), {
  target: { closest() { return privatePage.button; } },
  preventDefault() {}
});
assert.equal(privatePage.root.getAttribute("data-theme"), null);

// Native control chrome is handled by the page's external stylesheet, not
// by inline CSSOM writes (which would conflict with the strict /voip CSP).
const voiceCss = fs.readFileSync(path.join(__dirname, "../static/css/voip.css"), "utf8");
assert.match(voiceCss, /:root\s*\{[^}]*color-scheme:\s*dark/s);
assert.match(voiceCss, /:root\[data-theme="light"\]\s*\{[^}]*color-scheme:\s*light/s);
console.log("Theme synchronization tests passed.");
