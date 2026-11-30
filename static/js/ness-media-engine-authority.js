/* NESS Voice media-engine single-owner guard.
 *
 * One call in this JavaScript realm may own exactly one media engine. The
 * server-side claim is the durable per-participant guard; this module closes
 * local races before a PeerConnection is constructed. It never authorizes a
 * call, signs signaling payloads, or affects NCH billing.
 */
(function (global) {
  "use strict";

  if (global.NessMediaEngineAuthority) return;

  const CALL_ID_RE = /^[A-Za-z0-9_-]{20,80}$/;
  const ENGINES = new Set(["web", "native"]);
  let active = null;
  let pending = null;

  function valid(callId, engine) {
    return typeof callId === "string" && CALL_ID_RE.test(callId) && ENGINES.has(engine);
  }

  function acquire(callId, engine, claimServer) {
    if (!valid(callId, engine) || typeof claimServer !== "function") {
      return Promise.reject(new Error("invalid_media_engine_claim"));
    }
    if (active) {
      if (active.callId === callId && active.engine === engine) {
        return Promise.resolve({ callId, engine, alreadyOwned: true });
      }
      return Promise.reject(new Error("media_engine_already_owned"));
    }
    if (pending) {
      if (pending.callId === callId && pending.engine === engine) return pending.promise;
      return Promise.reject(new Error("media_engine_claim_in_progress"));
    }

    const record = { callId, engine, promise: null };
    record.promise = Promise.resolve().then(claimServer).then((result) => {
      if (!result || result.success !== true || result.engine !== engine || result.locked !== true) {
        throw new Error("media_engine_server_claim_not_confirmed");
      }
      if (pending !== record) throw new Error("media_engine_claim_superseded");
      active = { callId, engine };
      return { callId, engine, alreadyOwned: false };
    }).finally(() => {
      if (pending === record) pending = null;
    });
    pending = record;
    return record.promise;
  }

  function owns(callId, engine) {
    return Boolean(active && active.callId === callId && active.engine === engine);
  }

  function release(callId, engine) {
    if (!valid(callId, engine)) return false;
    if (owns(callId, engine)) {
      active = null;
      return true;
    }
    // A call can end while the authenticated server claim is still in flight.
    // Detach the pending owner so a late response can never acquire local media.
    if (pending && pending.callId === callId && pending.engine === engine) {
      pending = null;
      return true;
    }
    return false;
  }

  function snapshot() {
    return Object.freeze({
      active: active ? Object.freeze({ callId: active.callId, engine: active.engine }) : null,
      pending: pending ? Object.freeze({ callId: pending.callId, engine: pending.engine }) : null
    });
  }

  global.NessMediaEngineAuthority = Object.freeze({ acquire, owns, release, snapshot });
})(window);
