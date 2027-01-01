// 面板终端自动比对/恢复：输出停下后独立做一次本地整屏重绘，并比对 xterm 可见行与服务端 tmux 可见屏；
// 不一致时让 tmux 重画一次（同一画面最多 2 次），并把差异与最近 64 KB 输出落本机诊断。
(function () {
  "use strict";
  function newState() {
    return { timer: 0, dirty: false, seq: 0, lastActivity: 0, burstStart: 0, lastCompare: 0, pending: null,
      redrawSig: "", redrawCount: 0, redrawTimes: [], lastDiagAt: 0, awaitRedraw: false, recent: [], recentBytes: 0,
      repaintTimer: 0, repaintPending: false, lastRepaint: 0 };
  }
  var TR = { pty: newState(), spty: newState() };
  var composing = false, lastWheelAt = 0, captureSeq = 0;

  function currentTerm(mode) { try { return mode === "pty" ? ptyTerm : sptyTerm; } catch (e) { return null; } }
  function currentWs(mode) { try { return mode === "pty" ? ptyWs : sptyWs; } catch (e) { return null; } }
  function currentSeq(mode) { try { return mode === "pty" ? ptyConnSeq : sptySeq; } catch (e) { return 0; } }
  function resetState(st, seq) {
    clearTimeout(st.timer); st.timer = 0; clearTimeout(st.repaintTimer); st.repaintTimer = 0;
    st.dirty = false; st.seq = seq; st.pending = null;
    st.redrawSig = ""; st.redrawCount = 0; st.redrawTimes = []; st.lastDiagAt = 0; st.awaitRedraw = false; st.recent = []; st.recentBytes = 0;
    st.lastActivity = 0; st.burstStart = 0; st.lastCompare = 0; st.repaintPending = false; st.lastRepaint = Date.now();
  }
  function syncState(mode, st) {
    var seq = currentSeq(mode);
    if (st.seq !== seq) resetState(st, seq);
  }
  function toU8(data) {
    try {
      if (typeof data === "string") return new TextEncoder().encode(data);
      if (data instanceof ArrayBuffer) return new Uint8Array(data.slice(0));
      if (ArrayBuffer.isView(data)) return new Uint8Array(data.buffer.slice(data.byteOffset, data.byteOffset + data.byteLength));
    } catch (e) {}
    return new Uint8Array(0);
  }
  function appendRecent(st, data) {
    var u8 = toU8(data); if (!u8.length) return;
    st.recent.push(u8); st.recentBytes += u8.length;
    while (st.recentBytes > 65536 && st.recent.length) {
      var first = st.recent[0], over = st.recentBytes - 65536;
      if (first.length <= over) { st.recent.shift(); st.recentBytes -= first.length; }
      else { st.recent[0] = first.slice(over); st.recentBytes -= over; }
    }
  }
  function recentB64(st) {
    try {
      var total = 0, i, j, out = "";
      for (i = 0; i < st.recent.length; i++) total += st.recent[i].length;
      var merged = new Uint8Array(total), off = 0;
      for (i = 0; i < st.recent.length; i++) { merged.set(st.recent[i], off); off += st.recent[i].length; }
      for (i = 0; i < merged.length; i += 8192) {
        var s = "";
        for (j = i; j < Math.min(merged.length, i + 8192); j++) s += String.fromCharCode(merged[j]);
        out += s;
      }
      return btoa(out);
    } catch (e) { return ""; }
  }
  function visibleLines(term) {
    var b = term && term.buffer && term.buffer.active; if (!b) return [];
    var out = [];
    for (var y = 0; y < term.rows; y++) {
      var l = b.getLine(b.viewportY + y);
      out.push((l ? l.translateToString(true) : "").replace(/\s+$/, ""));
    }
    return out;
  }
  function captureLines(text) {
    var s = String(text || "").replace(/\r/g, "");
    if (s.endsWith("\n")) s = s.slice(0, -1);
    return s.split("\n").map(function (l) { return l.replace(/\s+$/, ""); });
  }
  function linesEqual(a, b) {
    if (a.length !== b.length) return false;
    for (var i = 0; i < a.length; i++) if (a[i] !== b[i]) return false;
    return true;
  }
  function busyContext(term) {
    if (composing) return true;
    if (Date.now() - lastWheelAt < 2500) return true;
    try { if (term && typeof term.hasSelection === "function" && term.hasSelection()) return true; } catch (e) {}
    try {
      var b = term && term.buffer && term.buffer.active;
      if (b && b.viewportY < b.baseY) return true;
    } catch (e) {}
    return false;
  }
  function schedule(mode, st, delay, force) {
    if (st.timer && !force) return;
    if (st.timer) clearTimeout(st.timer);
    st.timer = setTimeout(function () { st.timer = 0; runCompare(mode); }, delay);
  }
  function localRepaint(mode, term) {
    try {
      if (mode === "pty" && typeof ptyWebglRefresh === "function") ptyWebglRefresh(term);
      else if (typeof term.refresh === "function") term.refresh(0, Math.max(0, term.rows - 1));
    } catch (e) {}
  }
  function activeRenderer(mode) {
    try { if (mode === "pty" && ptyWebglAddon) return "webgl"; } catch (e) {}
    return "dom";
  }
  function rendererPref() {
    try { return localStorage.termRenderer || "auto"; } catch (e) { return "auto"; }
  }
  function pageUptime() {
    try { return Math.round((window.performance && performance.now) ? performance.now() : Date.now() - (window.__termRepairStart || 0)); }
    catch (e) { return 0; }
  }
  function sendDiag(mode, term, xLines, tmLines, st, ws) {
    try {
      var diffs = [], n = Math.max(xLines.length, tmLines.length);
      for (var i = 0; i < n; i++) if ((xLines[i] || "") !== (tmLines[i] || "")) diffs.push({row: i + 1, xterm: xLines[i] || "", tmux: tmLines[i] || ""});
      var payload = {type: "diag", data: {
        mode: mode, ts: Date.now(), cols: term.cols, rows: term.rows, redraw_count: st.redrawCount,
        renderer: activeRenderer(mode), renderer_pref: rendererPref(),
        dpr: Number(window.devicePixelRatio) || 1, uptime_ms: pageUptime(),
        diff: diffs.slice(0, 200), diff_count: diffs.length,
        xterm_lines: xLines, tmux_lines: tmLines,
        recent_b64: recentB64(st), recent_bytes: st.recentBytes
      }};
      ws.send(JSON.stringify(payload));
    } catch (e) {}
  }
  function scheduleStopRepaint(mode, st) {
    if (st.repaintTimer) clearTimeout(st.repaintTimer);
    st.repaintTimer = setTimeout(function () { st.repaintTimer = 0; doLocalRepaint(mode, false); }, 600);
  }
  function doLocalRepaint(mode, force) {
    var st = TR[mode]; syncState(mode, st);
    var term = currentTerm(mode);
    if (!term) return false;
    var now = Date.now();
    if (!force && busyContext(term)) {
      st.repaintPending = true;
      if (now - lastWheelAt < 2500 && !st.repaintTimer) {
        st.repaintTimer = setTimeout(function () { st.repaintTimer = 0; doLocalRepaint(mode, false); }, 2500 - (now - lastWheelAt) + 50);
      }
      return false;
    }
    if (!force && st.lastRepaint && now - st.lastRepaint < 280) {
      if (!st.repaintTimer) {
        st.repaintTimer = setTimeout(function () { st.repaintTimer = 0; doLocalRepaint(mode, false); }, 280 - (now - st.lastRepaint));
      }
      return false;
    }
    localRepaint(mode, term);
    st.lastRepaint = Date.now();
    st.repaintPending = false;
    return true;
  }
  function resumeAfterBusy(mode, st, term) {
    if (busyContext(term)) return;
    if (st.repaintPending) scheduleStopRepaint(mode, st);
    if (st.dirty && !st.pending) schedule(mode, st, 600, true);
  }
  function noteOutput(mode, term) {
    var st = TR[mode]; syncState(mode, st);
    var now = Date.now(), prev = st.lastActivity;
    st.lastActivity = now;
    if (!st.burstStart || now - prev > 600) st.burstStart = now;
    st.dirty = true;
    st.repaintPending = true;
    if (composing) return;
    // 本地整屏重绘独立触发：持续输出每 5 秒最多一次；输出停下 600 毫秒后再做一次
    if (st.lastRepaint && now - st.lastRepaint >= 5000) {
      if (st.repaintTimer) { clearTimeout(st.repaintTimer); st.repaintTimer = 0; }
      doLocalRepaint(mode, false);
    } else {
      scheduleStopRepaint(mode, st);
    }
    // 比对：每次新输出都把“停下 600 毫秒后比对”重置；持续输出满 5 秒最多比一次
    clearTimeout(st.timer);
    st.timer = setTimeout(function () { st.timer = 0; runCompare(mode); }, 600);
    if (now - st.burstStart >= 5000 && now - st.lastCompare >= 5000 && !st.pending) {
      if (st.timer) { clearTimeout(st.timer); st.timer = 0; }
      runCompare(mode);
    }
  }
  function runCompare(mode) {
    var st = TR[mode]; syncState(mode, st);
    var term = currentTerm(mode), ws = currentWs(mode);
    if (!term || !ws || ws.readyState !== 1 || st.pending) return;
    if (!st.dirty) return;
    var now = Date.now();
    if (busyContext(term)) {
      if (now - lastWheelAt < 2500) schedule(mode, st, 2500 - (now - lastWheelAt) + 50, false);
      return;
    }
    var xLines = visibleLines(term);
    if (!xLines.length) return;
    if (st.awaitRedraw) st.awaitRedraw = false;
    st.dirty = false;
    st.lastCompare = now;
    var id = ++captureSeq;
    st.pending = {id: id};
    try { ws.send(JSON.stringify({type: "capture", id: id})); }
    catch (e) { st.pending = null; st.dirty = true; }
  }
  function onCapture(mode, seq, m) {
    var st = TR[mode]; syncState(mode, st);
    if (seq !== currentSeq(mode)) return;
    if (!st.pending || (m.id != null && st.pending.id !== m.id)) return;
    st.pending = null;
    var term = currentTerm(mode), ws = currentWs(mode);
    if (!term || !ws || ws.readyState !== 1) return;
    if (m.copy_mode) { st.dirty = true; return; }
    // 别的客户端（如 iTerm）把窗口改成不同大小时，不比对、不重画、不写诊断，只做本地重绘
    var ww = Number(m.window_width) || 0, wh = Number(m.window_height) || 0;
    if (ww > 0 && wh > 0 && (ww !== term.cols || wh !== term.rows)) {
      st.awaitRedraw = false; st.redrawSig = ""; st.redrawCount = 0; st.dirty = false;
      if (st.repaintPending && !st.repaintTimer) doLocalRepaint(mode, false);
      return;
    }
    if (st.dirty) { schedule(mode, st, 600, false); return; }
    var text = String(m.text || ""); if (!text) return;
    var tmLines = captureLines(text), xLines = visibleLines(term);
    if (linesEqual(xLines, tmLines)) {
      st.awaitRedraw = false; st.redrawSig = ""; st.redrawCount = 0; st.dirty = false;
      return;
    }
    var sig = xLines.join("\u001f") + "\u001f" + tmLines.join("\u001f");
    if (sig === st.redrawSig) st.redrawCount++;
    else { st.redrawSig = sig; st.redrawCount = 1; }
    var now = Date.now();
    st.redrawTimes = (st.redrawTimes || []).filter(function (t) { return now - t < 60000; });
    if (st.redrawCount <= 2 && st.redrawTimes.length < 4) {
      try { ws.send(JSON.stringify({type: "redraw"})); } catch (e) {}
      st.redrawTimes.push(now);
      st.dirty = true; st.awaitRedraw = true;
      schedule(mode, st, 1200, true);
    }
    localRepaint(mode, term);
    st.lastRepaint = now;
    st.repaintPending = false;
    // 先让 tmux 重画，诊断（含最近 64KB）稍后再落盘，避免拖慢恢复；同一连接 10 分钟最多 1 份
    if (!st.lastDiagAt || now - st.lastDiagAt >= 600000) {
      st.lastDiagAt = now;
      setTimeout(function () { sendDiag(mode, term, xLines, tmLines, st, ws); }, 50);
    }
  }
  function attachTerm(mode, term) {
    if (!term || term.__termRepairAttached) return;
    term.__termRepairAttached = true;
    var st = TR[mode];
    resetState(st, currentSeq(mode));
    if (typeof term.write === "function") {
      var origWrite = term.write.bind(term);
      term.write = function (data, cb) {
        var s = TR[mode]; syncState(mode, s);
        appendRecent(s, data);
        var ret = origWrite(data, cb);
        noteOutput(mode, term);
        return ret;
      };
    }
    if (typeof term.onSelectionChange === "function") {
      term.onSelectionChange(function () {
        var s = TR[mode]; syncState(mode, s);
        var has = false;
        try { has = typeof term.hasSelection === "function" && term.hasSelection(); } catch (e) {}
        if (!has) resumeAfterBusy(mode, s, term);
      });
    }
    if (typeof term.onScroll === "function") {
      term.onScroll(function () {
        var s = TR[mode]; syncState(mode, s);
        resumeAfterBusy(mode, s, term);
      });
    }
  }
  function wrapCreate(name, mode) {
    var orig = window[name];
    if (typeof orig !== "function" || orig.__termRepairWrapped) return;
    var w = function () {
      var ret = orig.apply(this, arguments);
      var term = (ret && typeof ret === "object") ? ret : currentTerm(mode);
      if (term && typeof term === "object") attachTerm(mode, term);
      return ret;
    };
    w.__termRepairWrapped = true;
    window[name] = w;
  }
  function wrapOnMessage(name, mode) {
    var orig = window[name];
    if (typeof orig !== "function" || orig.__termRepairWrapped) return;
    var w = function () {
      var args = arguments, data = mode === "pty" ? args[2] : args[1];
      if (typeof data === "string") {
        try {
          var m = JSON.parse(data);
          if (m && m.type === "capture") { onCapture(mode, args[0], m); return; }
        } catch (e) {}
      }
      return orig.apply(this, args);
    };
    w.__termRepairWrapped = true;
    window[name] = w;
  }
  function termRepairManual() {
    ["pty", "spty"].forEach(function (mode) {
      var st = TR[mode]; syncState(mode, st);
      var term = currentTerm(mode), ws = currentWs(mode);
      if (!term || !ws || ws.readyState !== 1) return;
      clearTimeout(st.timer); st.timer = 0; clearTimeout(st.repaintTimer); st.repaintTimer = 0;
      st.pending = null; st.dirty = false; st.awaitRedraw = false;
      doLocalRepaint(mode, true);
      try { ws.send(JSON.stringify({type: "redraw"})); } catch (e) {}
      st.awaitRedraw = true; st.dirty = true; schedule(mode, st, 1200, true);
    });
    return true;
  }
  function initTitles() {
    ["termRedrawBtn", "hqTermRedrawBtn"].forEach(function (id) {
      var b = document.getElementById(id); if (!b) return;
      var t = "重画终端";
      try { if (typeof tr === "function") t = tr("重画终端"); } catch (e) {}
      b.title = t; b.setAttribute("aria-label", t);
    });
  }
  function init() {
    wrapCreate("ptyCreateTerminal", "pty");
    wrapCreate("sptyCreateTerminal", "spty");
    wrapOnMessage("ptyOnMessage", "pty");
    wrapOnMessage("sptyOnMessage", "spty");
    initTitles();
    window.addEventListener("compositionstart", function () { composing = true; }, true);
    window.addEventListener("compositionend", function () {
      composing = false;
      ["pty", "spty"].forEach(function (mode) {
        var st = TR[mode], term = currentTerm(mode);
        if (!term) return;
        if ((st.dirty || st.repaintPending) && !busyContext(term)) {
          if (st.repaintPending) scheduleStopRepaint(mode, st);
          if (st.dirty && !st.pending) schedule(mode, st, 600, true);
        }
      });
    }, true);
    window.addEventListener("wheel", function () { lastWheelAt = Date.now(); }, {capture: true, passive: true});
  }
  window.__termRepairStart = Date.now();
  window.termRepairManual = termRepairManual;
  window.addEventListener("DOMContentLoaded", init);
  setTimeout(init, 0);
})();
