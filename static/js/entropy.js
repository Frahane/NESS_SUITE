/* NESS Console — client-side file entropy analyzer. Nothing leaves the browser.
 *
 * Metrics (streamed over the whole file in 4 MiB chunks):
 *  - Shannon entropy H (bits/byte, 0–8) and min-entropy H∞ = −log2(p_max)
 *  - chi-square vs uniform (255 dof) with p-value (Wilson–Hilferty)
 *  - arithmetic mean (127.5 ideal), serial correlation (0 ideal)
 *  - Monte Carlo π from 24-bit coordinate pairs (as in `ent`)
 *  - deflate compression gain on a sample (0% for random data)
 *  - entropy per block along the file, distinct byte values, known file signatures
 */
(function () {
  "use strict";

  var CHUNK = 4 * 1024 * 1024;
  var SAMPLE = 8 * 1024 * 1024;
  var MAX_BLOCKS = 256;
  // Bound CPU work on mobile browsers; analysis is local but still consumes resources.
  var ANALYZE_MAX = 256 * 1024 * 1024;

  function $(id) { return document.getElementById(id); }
  if (!$("ent-file")) return;

  var SIGNATURES = [
    { hex: "1f8b", name: "gzip", packed: true },
    { hex: "504b0304", name: "ZIP / Office / JAR", packed: true },
    { hex: "377abcaf271c", name: "7-Zip", packed: true },
    { hex: "526172211a07", name: "RAR", packed: true },
    { hex: "fd377a585a00", name: "xz", packed: true },
    { hex: "28b52ffd", name: "zstd", packed: true },
    { hex: "425a68", name: "bzip2", packed: true },
    { hex: "89504e47", name: "PNG", packed: true },
    { hex: "ffd8ff", name: "JPEG", packed: true },
    { hex: "52494646", name: "RIFF (WebP / WAV / AVI)", packed: true },
    { hex: "1a45dfa3", name: "Matroska / WebM", packed: true },
    { hex: "494433", name: "MP3", packed: true },
    { hex: "25504446", name: "PDF", packed: false },
    { hex: "4d5a", name: "Windows executable", packed: false },
    { hex: "7f454c46", name: "ELF executable", packed: false },
    { hex: "2d2d2d2d2d424547494e20504750", name: "PGP armour (text)", packed: false },
    { hex: "4c554b53babe", name: "LUKS encrypted volume", packed: true, crypto: true },
    { hex: "6167652d656e6372797074696f6e2e6f72672f", name: "age encrypted", packed: true, crypto: true },
    { hex: "53616c7465645f5f", name: "OpenSSL enc (Salted__)", packed: true, crypto: true }
  ];

  function hexOf(bytes, n) {
    var s = "";
    for (var i = 0; i < Math.min(n, bytes.length); i++) s += (bytes[i] < 16 ? "0" : "") + bytes[i].toString(16);
    return s;
  }
  function sniff(head) {
    var h = hexOf(head, 24);
    for (var i = 0; i < SIGNATURES.length; i++) {
      var sg = SIGNATURES[i];
      if (h.indexOf(sg.hex) === 0 && !(sg.weak && head.length < 2)) return sg;
    }
    var printable = 0, n = Math.min(head.length, 512);
    for (var j = 0; j < n; j++) {
      var b = head[j];
      if (b === 9 || b === 10 || b === 13 || (b >= 32 && b < 127)) printable++;
    }
    if (n && printable / n > 0.95) return { name: "text", packed: false, text: true };
    return null;
  }

  function entropyOf(counts, total) {
    if (!total) return 0;
    var h = 0;
    for (var i = 0; i < 256; i++) {
      if (counts[i]) { var p = counts[i] / total; h -= p * Math.log2(p); }
    }
    return h;
  }

  // Standard normal CDF (Abramowitz–Stegun 7.1.26 via erf)
  function phi(z) {
    var t = 1 / (1 + 0.3275911 * Math.abs(z) / Math.SQRT2);
    var y = 1 - (((((1.061405429 * t - 1.453152027) * t) + 1.421413741) * t - 0.284496736) * t + 0.254829592) * t *
      Math.exp(-z * z / 2);
    return z >= 0 ? (1 + y) / 2 : (1 - y) / 2;
  }
  // Upper-tail p-value of chi-square with k dof (Wilson–Hilferty)
  function chiP(x, k) {
    var z = (Math.pow(x / k, 1 / 3) - (1 - 2 / (9 * k))) / Math.sqrt(2 / (9 * k));
    return 1 - phi(z);
  }

  function compressGain(blob) {
    if (typeof CompressionStream === "undefined") return Promise.resolve(null);
    var sample = blob.slice(0, SAMPLE);
    try {
      var stream = sample.stream().pipeThrough(new CompressionStream("deflate-raw"));
      return new Response(stream).arrayBuffer().then(function (buf) {
        return sample.size ? 1 - buf.byteLength / sample.size : null;
      }).catch(function () { return null; });
    } catch (e) { return Promise.resolve(null); }
  }

  function analyze(file, onProgress, shouldCancel) {
    var counts = new Float64Array(256);
    var n = 0, sum = 0;
    // serial correlation
    var sccFirst = -1, sccLast = 0, sccUV = 0, sccU2 = 0;
    // Monte Carlo π: 6 bytes -> (x, y) 24-bit each
    var mc = new Uint8Array(6), mcFill = 0, mcIn = 0, mcTries = 0;
    var R = Math.pow(256, 3) - 1, R2 = R * R;
    // per-block entropy
    var blockSize = Math.max(4096, Math.ceil(file.size / MAX_BLOCKS));
    var bCounts = new Uint32Array(256), bFill = 0, blocks = [];
    var head = null;
    var offset = 0;

    function flushBlock() {
      if (!bFill) return;
      var h = 0;
      for (var i = 0; i < 256; i++) {
        if (bCounts[i]) { var p = bCounts[i] / bFill; h -= p * Math.log2(p); }
      }
      // normalise small trailing blocks against their own ceiling
      blocks.push({ h: h, max: Math.log2(Math.min(256, bFill)) });
      bCounts.fill(0);
      bFill = 0;
    }

    function step() {
      if (typeof shouldCancel === "function" && shouldCancel()) {
        return Promise.reject(new Error("analysis cancelled"));
      }
      if (offset >= file.size) return Promise.resolve();
      var end = Math.min(file.size, offset + CHUNK);
      return file.slice(offset, end).arrayBuffer().then(function (buf) {
        var a = new Uint8Array(buf);
        if (!head) head = a.slice(0, 64);
        for (var i = 0; i < a.length; i++) {
          var b = a[i];
          counts[b]++;
          sum += b;
          if (sccFirst < 0) sccFirst = b;
          else sccUV += sccLast * b;
          sccU2 += b * b;
          sccLast = b;

          mc[mcFill++] = b;
          if (mcFill === 6) {
            var x = (mc[0] << 16) | (mc[1] << 8) | mc[2];
            var y = (mc[3] << 16) | (mc[4] << 8) | mc[5];
            if (x * x + y * y <= R2) mcIn++;
            mcTries++;
            mcFill = 0;
          }

          bCounts[b]++;
          if (++bFill === blockSize) flushBlock();
        }
        n += a.length;
        offset = end;
        onProgress(offset / file.size);
        return step();
      });
    }

    return step().then(function () {
      flushBlock();
      var res = { n: n, counts: counts, blocks: blocks, blockSize: blockSize, head: head || new Uint8Array(0) };
      if (!n) return res;
      res.h = entropyOf(counts, n);
      var maxC = 0, distinct = 0;
      for (var i = 0; i < 256; i++) { if (counts[i] > maxC) maxC = counts[i]; if (counts[i]) distinct++; }
      res.hmin = -Math.log2(maxC / n);
      res.distinct = distinct;
      var exp = n / 256, chi = 0;
      for (var j = 0; j < 256; j++) { var d = counts[j] - exp; chi += d * d / exp; }
      res.chi = chi;
      res.chiP = chiP(chi, 255);
      res.mean = sum / n;
      sccUV += sccLast * sccFirst; // wrap around, as ent does
      var num = n * sccUV - sum * sum, den = n * sccU2 - sum * sum;
      res.scc = den === 0 ? null : num / den;
      res.pi = mcTries ? 4 * mcIn / mcTries : null;
      res.ceiling = Math.log2(Math.min(256, n));
      return compressGain(file).then(function (g) { res.gain = g; return res; });
    });
  }

  function fmtBytes(n) {
    var u = ["B", "KiB", "MiB", "GiB", "TiB"], i = 0;
    while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
    return (i ? n.toFixed(1) : n) + " " + u[i];
  }
  function pct(x) { return (x * 100).toFixed(x < 0.01 && x > -0.01 ? 2 : 1) + "%"; }

  // ok: "good" (green), "warn" (yellow), "bad" (red), "" neutral
  function grade(r, sig) {
    var m = [];
    var small = r.n < 4096;
    m.push({ k: "Shannon entropy", v: r.h.toFixed(4) + " bits/byte",
      s: "max " + r.ceiling.toFixed(2) + " for this size",
      ok: r.h >= 7.99 ? "good" : r.h >= 7.5 ? "warn" : "bad",
      tip: "Average information per byte. 8.0 means every byte value is equally likely. Encrypted or well-compressed data sits above 7.99; text sits near 4–5." });
    m.push({ k: "Min-entropy", v: r.hmin.toFixed(4) + " bits/byte",
      s: "worst-case guessability",
      ok: r.hmin >= 7.9 ? "good" : r.hmin >= 7 ? "warn" : "bad",
      tip: "−log2 of the most frequent byte's probability. This is the figure security proofs use: an attacker guesses the most likely value first. Lower than Shannon entropy whenever one byte dominates." });
    m.push({ k: "Chi-square", v: r.chi.toFixed(1),
      s: "p = " + (r.chiP < 0.0001 ? "< 0.0001" : r.chiP.toFixed(4)) + (small ? " · sample too small" : ""),
      ok: small ? "" : (r.chiP > 0.01 && r.chiP < 0.99 ? "good" : r.chiP > 0.001 && r.chiP < 0.999 ? "warn" : "bad"),
      tip: "Distance from a perfectly flat byte distribution (255 degrees of freedom, ~255 expected). The most sensitive test here: random data gives p between 0.01 and 0.99. Compressed files usually fail it even with entropy above 7.99." });
    m.push({ k: "Compression gain", v: r.gain == null ? "n/a" : pct(Math.max(0, r.gain)),
      s: "deflate on first " + fmtBytes(Math.min(r.n, SAMPLE)),
      ok: r.gain == null ? "" : r.gain < 0.005 ? "good" : r.gain < 0.05 ? "warn" : "bad",
      tip: "How much deflate can shrink the file. Random or encrypted data cannot be compressed (0%). Any real gain means exploitable structure." });
    m.push({ k: "Arithmetic mean", v: r.mean.toFixed(3),
      s: "ideal 127.5",
      ok: Math.abs(r.mean - 127.5) < 0.5 ? "good" : Math.abs(r.mean - 127.5) < 3 ? "warn" : "bad",
      tip: "Average byte value. Far from 127.5 means the data leans to low (text, zeros) or high values." });
    m.push({ k: "Serial correlation", v: r.scc == null ? "n/a" : r.scc.toFixed(5),
      s: "ideal 0",
      ok: r.scc == null ? "" : Math.abs(r.scc) < 0.005 ? "good" : Math.abs(r.scc) < 0.05 ? "warn" : "bad",
      tip: "Does each byte predict the next? Near 0 for random data; text and images show strong positive correlation." });
    if (r.pi != null) {
      var err = Math.abs(r.pi - Math.PI) / Math.PI;
      m.push({ k: "Monte Carlo π", v: r.pi.toFixed(6),
        s: "error " + pct(err),
        ok: small ? "" : err < 0.005 ? "good" : err < 0.03 ? "warn" : "bad",
        tip: "Bytes taken as 24-bit (x, y) points; the share inside a quarter circle estimates π. Error shrinks toward 0 for random data as the file grows." });
    }
    m.push({ k: "Distinct byte values", v: r.distinct + " / 256", s: "",
      ok: r.distinct === 256 ? "good" : r.distinct > 200 ? "warn" : "bad",
      tip: "How many of the 256 possible byte values appear at least once." });
    var lowBlocks = r.blocks.filter(function (b) { return b.max >= 7 && b.h < 7.5; }).length;
    m.push({ k: "Low-entropy blocks", v: lowBlocks + " / " + r.blocks.length,
      s: fmtBytes(r.blockSize) + " each, below 7.5",
      ok: lowBlocks === 0 ? "good" : lowBlocks <= 1 ? "warn" : "bad",
      tip: "Blocks that look structured. One at the start is usually a header; several in the middle mean plaintext regions inside the file." });
    m.push({ k: "Signature", v: sig ? sig.name : "none recognised", s: hexOf(r.head, 8) || "",
      ok: "", tip: "Magic bytes at the start of the file. A known compressed format explains high entropy without encryption." });
    return m;
  }

  function verdict(r, sig) {
    if (r.n < 64) return { t: "Too small to judge", c: "warn" };
    var flat = r.n >= 4096 ? r.chiP > 0.01 && r.chiP < 0.99 : r.h >= r.ceiling - 0.3;
    var noGain = r.gain == null || r.gain < 0.005;
    if (sig && sig.crypto) return { t: "Encrypted container (" + sig.name + ")", c: r.h >= 7.9 ? "good" : "warn" };
    if (r.h >= 7.99 && flat && noGain && !(sig && sig.packed && !sig.weak))
      return { t: "Indistinguishable from random — consistent with strong encryption", c: "good" };
    if (r.h >= 7.9 && sig && sig.packed) return { t: "Compressed (" + sig.name + ") — high entropy, not encryption", c: "warn" };
    if (r.h >= 7.9) return { t: "Near random but not uniform — compressed, or encrypted with a header", c: "warn" };
    if (r.h >= 6) return { t: "Partly structured — not uniformly encrypted", c: "bad" };
    return { t: "Structured / plaintext — not encrypted", c: "bad" };
  }

  function css(name, fallback) {
    var v = getComputedStyle(document.documentElement).getPropertyValue(name);
    return v && v.trim() ? v.trim() : fallback;
  }

  function drawHist(r) {
    var cv = $("ent-hist"), g = cv.getContext("2d");
    var W = cv.width, H = cv.height;
    g.clearRect(0, 0, W, H);
    var max = 0;
    for (var i = 0; i < 256; i++) if (r.counts[i] > max) max = r.counts[i];
    var exp = r.n / 256;
    var bw = W / 256;
    g.fillStyle = "#57e36b";
    for (var j = 0; j < 256; j++) {
      var h = max ? (r.counts[j] / max) * (H - 6) : 0;
      g.fillRect(j * bw, H - h, Math.max(1, bw - 0.5), h);
    }
    if (max) {
      var y = H - (exp / max) * (H - 6);
      g.strokeStyle = "#8b96a3";
      g.setLineDash([4, 4]);
      g.beginPath(); g.moveTo(0, y); g.lineTo(W, y); g.stroke();
      g.setLineDash([]);
    }
  }

  function drawBlocks(r) {
    var cv = $("ent-blocks"), g = cv.getContext("2d");
    var W = cv.width, H = cv.height;
    g.clearRect(0, 0, W, H);
    var n = r.blocks.length;
    if (!n) return;
    var bw = W / n;
    for (var i = 0; i < n; i++) {
      var b = r.blocks[i];
      var h = (b.h / 8) * H;
      g.fillStyle = b.h >= 7.9 ? "#57e36b" : b.h >= 7.5 ? "#e3c157" : "#f07070";
      g.fillRect(i * bw, H - h, Math.max(1, bw - (bw > 3 ? 1 : 0)), h);
    }
    $("ent-block-note").textContent = "(" + n + " blocks of " + fmtBytes(r.blockSize) + ", 0–8 bits/byte)";
  }

  // ---- Hashes -------------------------------------------------------------
  // SHA family through Web Crypto (needs the whole file in memory, so capped);
  // MD5 streamed in chunks with a small in-house implementation.
  // Web Crypto digest() requires the whole input buffer. Keep the bound low
  // enough to avoid multi-hundred-megabyte allocations on mobile devices.
  var SHA_MAX = 64 * 1024 * 1024;
  var MD5_S = [7, 12, 17, 22, 7, 12, 17, 22, 7, 12, 17, 22, 7, 12, 17, 22,
    5, 9, 14, 20, 5, 9, 14, 20, 5, 9, 14, 20, 5, 9, 14, 20,
    4, 11, 16, 23, 4, 11, 16, 23, 4, 11, 16, 23, 4, 11, 16, 23,
    6, 10, 15, 21, 6, 10, 15, 21, 6, 10, 15, 21, 6, 10, 15, 21];
  var MD5_K = new Int32Array(64);
  for (var ki = 0; ki < 64; ki++) MD5_K[ki] = Math.floor(Math.abs(Math.sin(ki + 1)) * 4294967296) | 0;

  function Md5() {
    this.h = new Int32Array([0x67452301, 0xefcdab89 | 0, 0x98badcfe | 0, 0x10325476]);
    this.buf = new Uint8Array(64);
    this.bl = 0;
    this.len = 0;
    this.m = new Int32Array(16);
  }
  Md5.prototype.block = function (a8, off) {
    var m = this.m, h = this.h;
    for (var w = 0; w < 16; w++) {
      var o = off + w * 4;
      m[w] = a8[o] | (a8[o + 1] << 8) | (a8[o + 2] << 16) | (a8[o + 3] << 24);
    }
    var a = h[0], b = h[1], c = h[2], d = h[3], f, g, t;
    for (var i = 0; i < 64; i++) {
      if (i < 16) { f = (b & c) | (~b & d); g = i; }
      else if (i < 32) { f = (d & b) | (~d & c); g = (5 * i + 1) & 15; }
      else if (i < 48) { f = b ^ c ^ d; g = (3 * i + 5) & 15; }
      else { f = c ^ (b | ~d); g = (7 * i) & 15; }
      f = (f + a + MD5_K[i] + m[g]) | 0;
      a = d; d = c; c = b;
      t = MD5_S[i];
      b = (b + ((f << t) | (f >>> (32 - t)))) | 0;
    }
    h[0] = (h[0] + a) | 0; h[1] = (h[1] + b) | 0; h[2] = (h[2] + c) | 0; h[3] = (h[3] + d) | 0;
  };
  Md5.prototype.update = function (a8) {
    var i = 0, n = a8.length;
    this.len += n;
    if (this.bl) {
      while (i < n && this.bl < 64) this.buf[this.bl++] = a8[i++];
      if (this.bl < 64) return;
      this.block(this.buf, 0);
      this.bl = 0;
    }
    for (; i + 64 <= n; i += 64) this.block(a8, i);
    while (i < n) this.buf[this.bl++] = a8[i++];
  };
  Md5.prototype.hex = function () {
    var bits = this.len * 8;
    var pad = new Uint8Array(((this.bl < 56 ? 56 : 120) - this.bl) + 8);
    pad[0] = 0x80;
    var lo = bits % 4294967296, hi = Math.floor(bits / 4294967296), e = pad.length - 8;
    for (var j = 0; j < 4; j++) { pad[e + j] = (lo >>> (8 * j)) & 255; pad[e + 4 + j] = (hi >>> (8 * j)) & 255; }
    var len = this.len;
    this.update(pad);
    this.len = len;
    var s = "";
    for (var k = 0; k < 4; k++) {
      for (var q = 0; q < 4; q++) {
        var by = (this.h[k] >>> (8 * q)) & 255;
        s += (by < 16 ? "0" : "") + by.toString(16);
      }
    }
    return s;
  };

  function md5File(file, onProgress) {
    var md = new Md5(), off = 0;
    function step() {
      if (off >= file.size) return Promise.resolve(md.hex());
      var end = Math.min(file.size, off + CHUNK);
      return file.slice(off, end).arrayBuffer().then(function (buf) {
        md.update(new Uint8Array(buf));
        off = end;
        onProgress(off / file.size);
        return step();
      });
    }
    return step();
  }

  function hashFile(file, alg, onProgress) {
    if (alg === "MD5") return md5File(file, onProgress);
    if (!(window.crypto && crypto.subtle)) return Promise.reject(new Error("Web Crypto unavailable — open the console on 127.0.0.1 or over HTTPS"));
    if (file.size > SHA_MAX) return Promise.reject(new Error(alg + " in the browser is capped at " + fmtBytes(SHA_MAX) + " — use sha256sum / certutil for this file"));
    return file.arrayBuffer().then(function (buf) { return crypto.subtle.digest(alg, buf); }).then(function (d) {
      return hexOf(new Uint8Array(d), d.byteLength);
    });
  }

  var current = null, hashRun = 0;
  function selectedAlg() {
    var r = document.querySelector('input[name="ent-hash"]:checked');
    return r ? r.value : "SHA-256";
  }
  function runHash() {
    var alg = selectedAlg(), token = ++hashRun;
    var algEl = $("hash-alg"), val = $("hash-val"), copy = $("hash-copy");
    algEl.textContent = alg + (alg === "MD5" || alg === "SHA-1" ? " · collisions known, checksum use only" : "");
    algEl.className = "hash-alg" + (alg === "MD5" || alg === "SHA-1" ? " weak" : "");
    copy.disabled = true;
    if (!current) { val.textContent = "—"; return; }
    val.textContent = "hashing…";
    hashFile(current, alg, function (p) {
      if (token === hashRun) val.textContent = "hashing… " + Math.round(p * 100) + "%";
    }).then(function (hex) {
      if (token !== hashRun) return;
      val.textContent = hex;
      copy.disabled = false;
    }).catch(function (e) {
      if (token !== hashRun) return;
      val.textContent = (e && e.message) || "could not hash the file";
    });
  }
  Array.prototype.forEach.call(document.querySelectorAll('input[name="ent-hash"]'), function (r) {
    r.addEventListener("change", runHash);
  });
  $("hash-copy").addEventListener("click", function () {
    var t = $("hash-val").textContent, btn = this;
    if (!/^[0-9a-f]+$/.test(t) || !navigator.clipboard) return;
    navigator.clipboard.writeText(t).then(function () {
      btn.textContent = "Copied";
      setTimeout(function () { btn.textContent = "Copy"; }, 1200);
    });
  });

  function setState(c) {
    $("entropy").className = "l0-ent " + (c || "idle");
  }

  function esc(s) {
    return String(s).replace(/[&<>"]/g, function (ch) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[ch];
    });
  }

  var running = 0;
  function run(file) {
    var token = ++running;
    ++hashRun; // invalidate any digest still running for the previous selection
    current = file;
    if (file.size > ANALYZE_MAX) {
      setState("warn");
      $("ent-out").hidden = false;
      $("ent-name").textContent = file.name + " · " + fmtBytes(file.size);
      $("ent-progress").hidden = true;
      $("ent-verdict").textContent = "File exceeds the local analysis limit of " + fmtBytes(ANALYZE_MAX);
      $("ent-verdict").className = "ent-verdict warn";
      $("hash-val").textContent = "not analysed";
      $("hash-copy").disabled = true;
      $("ent-grid").innerHTML = "";
      return;
    }
    setState("idle");
    $("ent-out").hidden = false;
    $("ent-name").textContent = file.name + " · " + fmtBytes(file.size);
    $("ent-verdict").textContent = "analysing…";
    $("ent-verdict").className = "ent-verdict";
    $("hash-val").textContent = "waiting for analysis…";
    $("hash-copy").disabled = true;
    $("ent-grid").innerHTML = "";
    $("ent-progress").hidden = false;
    $("ent-bar").style.width = "0%";
    analyze(file, function (p) { if (token === running) $("ent-bar").style.width = (p * 100).toFixed(1) + "%"; },
      function () { return token !== running; })
      .then(function (r) {
        if (token !== running) return;
        $("ent-progress").hidden = true;
        runHash();
        if (!r.n) {
          $("ent-verdict").textContent = "Empty file";
          $("ent-verdict").className = "ent-verdict warn";
          setState("warn");
          return;
        }
        var sig = sniff(r.head);
        var v = verdict(r, sig);
        $("ent-verdict").textContent = v.t;
        $("ent-verdict").className = "ent-verdict " + v.c;
        setState(v.c);
        $("ent-grid").innerHTML = grade(r, sig).map(function (m) {
          return '<div class="metric ' + m.ok + '" title="' + esc(m.tip) + '">' +
            '<span class="m-k">' + esc(m.k) + "</span>" +
            '<span class="m-v">' + esc(m.v) + "</span>" +
            (m.s ? '<span class="m-s">' + esc(m.s) + "</span>" : "") + "</div>";
        }).join("");
        drawHist(r);
        drawBlocks(r);
      })
      .catch(function () {
        if (token !== running) return;
        $("ent-progress").hidden = true;
        $("ent-verdict").textContent = "Could not read the file";
        $("ent-verdict").className = "ent-verdict bad";
        setState("bad");
      });
  }

  var input = $("ent-file"), drop = $("ent-drop");
  input.addEventListener("change", function () { if (input.files[0]) run(input.files[0]); input.value = ""; });
  ["dragenter", "dragover"].forEach(function (ev) {
    drop.addEventListener(ev, function (e) { e.preventDefault(); drop.classList.add("over"); });
  });
  ["dragleave", "drop"].forEach(function (ev) {
    drop.addEventListener(ev, function (e) { e.preventDefault(); drop.classList.remove("over"); });
  });
  drop.addEventListener("drop", function (e) {
    var f = e.dataTransfer && e.dataTransfer.files[0];
    if (f) run(f);
  });
})();
