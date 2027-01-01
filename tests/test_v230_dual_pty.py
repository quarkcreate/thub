"""v2.3.0 B4 双真实 PTY 独立终端窗格：懒加载、焦点/事件隔离、完整清理、布局偏好回退。"""
import json
import re
import subprocess
import unittest
from pathlib import Path

import util

ROOT = util.ROOT
HTML = (ROOT / "ui.html").read_text(encoding="utf-8")


class DualPtyTest(unittest.TestCase):
    def test_dom_ids_mode_toggle_and_default_lazy_text(self):
        # 保留既有分屏/主终端 DOM ID 与 #splitInput
        for id_ in ("splitPane", "splitResizer", "splitSelect", "splitMeta", "splitCloseBtn",
                    "splitScreen", "splitSendBtn", "splitInput", "splitBtn", "centerBody",
                    "mainPane", "termWrap", "termHost", "hqTermWrap", "hqTermHost"):
            self.assertIn(f'id="{id_}"', HTML, id_)
        self.assertIn('<textarea id="splitInput" rows="1" placeholder="发送" aria-label="发送" autocomplete="off" autocorrect="off" autocapitalize="off" spellcheck="false"></textarea>', HTML)
        # 模式切换：默认文本；交互终端按钮/懒加载容器
        self.assertIn('id="splitModeText"', HTML)
        self.assertIn('id="splitModeTerm"', HTML)
        self.assertIn('onclick="setSplitMode(\'text\')"', HTML)
        self.assertIn('onclick="setSplitMode(\'term\')"', HTML)
        self.assertIn('>文本</button>', HTML)
        self.assertIn('>交互终端</button>', HTML)
        self.assertIn('id="splitTermWrap" class="split-term-wrap" style="display:none"', HTML)
        self.assertIn('id="splitTermHost" class="term-host split-term-host"', HTML)
        self.assertIn('id="splitTermNotice"', HTML)
        self.assertIn('id="splitTermTakeover"', HTML)
        self.assertIn('let splitMode = "text", splitModeNote = "";', HTML)
        self.assertIn(".split-pane.interactive .split-input-row { display: none; }", HTML)
        self.assertIn(".split-term-host .xterm { height: 100%; width: 100%; }", HTML)
        # 既有文本分屏块里仍然没有直接创建第二路 WS/终端（代码在独立的 B4 段）
        split = HTML.split("// ---------- v1.7.0 双终端分屏对照", 1)[1].split("// ---------- v1.7.0 后台原生通知", 1)[0]
        for bad in ("new WebSocket", "/api/pty", "new window.Terminal", "ptyEnsureOpen", "ptyStart", "ptyTicket"):
            self.assertNotIn(bad, split, bad)
        # 默认不自动进入交互模式；只在 setSplitMode('term')/恢复偏好时懒加载
        self.assertIn("function sptyConnect(project, name)", HTML)
        init_split = HTML[HTML.index("function initSplitPane()"):HTML.index("// ---------- v1.7.0 后台原生通知")]
        self.assertNotIn("sptyConnect(", init_split)
        self.assertNotIn("new window.Terminal", init_split)

    def test_isolation_static_guards(self):
        start = HTML.index("// ---------- v2.3.0 B4 双真实 PTY")
        end = HTML.index("// ---------- v1.6.0 全局命令面板", start)
        blk = HTML[start:end]
        # 第二路状态/WS/xterm 全部独立命名，不引用主终端全局
        for forbidden in ("ptyTerm", "ptyWs", "ptyTarget", "ptyReadonly", "ptyWriteText", "ptyWriteBytes",
                          "ptySentCols", "ptySentRows", "ptyFit", "ptyRo", "ptyDebounceTimer",
                          "ptyLayoutFitTimer", "ptyConnectTimer", "ptyTicket", "ptyEnsureOpen", "ptyStart",
                          "ptyHostPaste", "ptyHostKeydown"):
            self.assertIsNone(re.search(r"\b" + forbidden + r"\b", blk), forbidden)
        for needed in ("sptyTerm", "sptyWs", "sptyFit", "sptyRo", "sptyDebounce", "sptyLayoutFitTimer",
                       "sptyConnectTimer", "sptyHostHandlers", "sptyWriteText", "new window.Terminal",
                       "new WebSocket(url)", 'sptyWs.send(JSON.stringify({type: "resize", cols, rows}))',
                       "sptyTerm.onData", "term.dispose()", "ws.close(1000)", "sptyRo.disconnect()",
                       "removeEventListener", "splitModePref", "localStorage.getItem(SPLIT_MODE_KEY)",
                       "localStorage.setItem(SPLIT_MODE_KEY", "setSplitMode", "splitFallbackToText"):
            self.assertIn(needed, blk, needed)
        # 交互终端不新增轮询定时器
        self.assertNotIn("setInterval", blk)
        # 全局确认键转发遇到终端焦点直接放行，splitTermHost 复用 .term-host 隔离
        self.assertIn('ae.closest(".term-host")', HTML)
        # splitSelect 切换目标、关闭分屏、回退都调用完整 dispose
        self.assertIn("if (wasTerm && typeof sptyDispose === \"function\") sptyDispose();", HTML)
        self.assertIn("if (typeof sptyDispose === \"function\") sptyDispose();", HTML)
        close = HTML.split("function closeSplitPane()", 1)[1].split("async function sendSplit()", 1)[0]
        self.assertIn("sptyDispose()", close)
        self.assertIn("splitMode = \"text\"", close)
        # 交互终端样式沿用既有主题变量
        css = HTML[HTML.index("/* v2.3.0 B4 双真实 PTY"):HTML.index("</style>")]
        self.assertIn("background: var(--bg);", css)
        self.assertIn("border: 1px solid var(--line);", css)
        self.assertIn("color: var(--muted);", css)

    def test_dual_pty_lazy_connect_isolation_cleanup_and_preference(self):
        split_block = HTML[HTML.index("let splitOn = false"):HTML.index("function initSplitPane()")]
        spty_block = HTML[HTML.index("// ---------- v2.3.0 B4 双真实 PTY"):HTML.index("// ---------- v1.6.0 全局命令面板")]
        js = r"""
const store = {};
globalThis.localStorage = {getItem(k) { return Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null; },
  setItem(k, v) { store[k] = String(v); }};
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
function escRaw(s) { return String(s == null ? "" : s); }
function esc(s) { return escRaw(s); }
function L(s) { return String(s == null ? "" : s); }
function disp(a) { return (a && (a.label || a.name)) || ""; }
function sortAgents(a) { return a || []; }
function shellQuote(s) { return "'" + String(s) + "'"; }
function attachFileOk() { return true; }
function learned(x) { return x; }
function netProblem() {}
const toasts = [];
function toast(m) { toasts.push(String(m)); }
const ptyTheme = () => ({background: "#fff"});
function ptyOpenExternalLink() {}
function ptyClampCols(v) { const n = Math.round(Number(v) || 0); return Math.max(20, Math.min(400, n || 100)); }
function ptyClampRows(v) { const n = Math.round(Number(v) || 0); return Math.max(5, Math.min(200, n || 30)); }
function isLowMemMode() { return false; }
const PTY_SCRIPTS_OK = true;
let HOME_VIEW = false, CUR_PROJECT = "p1", sel = "A";
let S = {project: "p1", agents: [{name: "A", label: "甲"}, {name: "B", label: "乙"}, {name: "C", label: "丙"}]};
// 主终端哨兵：验证第二路完全不碰主终端状态
const mainSent = [];
let ptyTerm = {id: "main-term", dispose() { mainSent.push("dispose"); }};
let ptyWs = {id: "main-ws", readyState: 1, sent: [], send(d) { mainSent.push(d); }, close() { mainSent.push("close"); }};
let ptyTarget = {project: "p1", name: "A", key: "p1|A"};
let ptyReadonly = false, ptySentCols = 80, ptySentRows = 24, ptyFit = {fit() {}}, ptyRo = {disconnect() { mainSent.push("ro"); }};
let ptyDebounceTimer = 0, ptyLayoutFitTimer = 0, ptyConnectTimer = 0;
const intervals = new Map(); let nextInterval = 1;
globalThis.setInterval = (fn, ms) => { const id = nextInterval++; intervals.set(id, {fn, ms}); return id; };
globalThis.clearInterval = id => intervals.delete(id);
const els = {};
function mkEl(id) {
  const classes = new Set();
  const listeners = new Map();
  const el = {
    id, innerHTML: "", textContent: "", value: "", style: {}, dataset: {}, attrs: {}, listeners,
    children: [], offsetParent: {}, clientWidth: 800, clientHeight: 400, scrollHeight: 0, scrollTop: 0, clientHeight: 400,
    classList: {toggle(c, on) { if (on === undefined) { if (classes.has(c)) classes.delete(c); else classes.add(c); } else if (on) classes.add(c); else classes.delete(c); },
      add(c) { classes.add(c); }, remove(c) { classes.delete(c); }, contains(c) { return classes.has(c); }},
    setAttribute(k, v) { this.attrs[k] = String(v); }, getAttribute(k) { return this.attrs[k]; },
    addEventListener(t, fn, cap) { if (!listeners.has(t)) listeners.set(t, []); listeners.get(t).push({fn, cap: !!cap}); },
    removeEventListener(t, fn, cap) { const a = listeners.get(t) || []; listeners.set(t, a.filter(x => !(x.fn === fn && x.cap === !!cap))); },
    fitHeight() {}, focus() { el.focused = true; }, getBoundingClientRect() { return {right: 600, width: 600, top: 0, bottom: 400}; },
  };
  els[id] = el; return el;
}
["splitPane","splitScreen","splitMeta","splitSelect","splitInput","splitSendBtn","splitResizer","splitBtn",
 "splitTermWrap","splitTermHost","splitTermNotice","splitTermNoticeText","splitTermTakeover","splitModeText",
 "splitModeTerm","splitCloseBtn"].forEach(mkEl);
function $(id) { return els[id] || null; }
mkEl("splitPane").classList.add("split-pane");
els.splitMeta.textContent = "";
const inputRow = mkEl("splitInputRow");
const bodyCls = new Set();
globalThis.document = {
  body: {classList: {add(c) { bodyCls.add(c); }, remove(c) { bodyCls.delete(c); }, toggle(c, on) { if (on) bodyCls.add(c); else bodyCls.delete(c); }}},
  querySelector(sel) { return sel === "#splitPane .split-input-row" ? inputRow : null; },
  querySelectorAll() { return []; },
  addEventListener() {}, removeEventListener() {},
};
globalThis.window = {innerWidth: 1280, Terminal: null, FitAddon: null, WebLinksAddon: null};
globalThis.location = {protocol: "http:", host: "127.0.0.1:8765"};
globalThis.navigator = {clipboard: {writeText() { return Promise.resolve(); }}};
globalThis.getComputedStyle = () => ({paddingTop: "0px", paddingBottom: "0px"});
globalThis.requestAnimationFrame = () => 0;
const terminalInstances = [], fitInstances = [], roInstances = [], wsInstances = [];
let terminalDisposed = 0, fitDisposed = 0, roDisconnected = 0, wsClosed = 0;
class FakeFit {
  constructor() { this.disposed = false; fitInstances.push(this); }
  fit() {}
  dispose() { this.disposed = true; fitDisposed++; }
}
class FakeTerminal {
  constructor(opts) {
    this.opts = opts; this.cols = opts.cols; this.rows = opts.rows; this.disposed = false;
    this.dataCb = null; this.binaryCb = null; this.keyHandler = null; this.written = [];
    this.addons = []; terminalInstances.push(this);
  }
  loadAddon(a) { this.addons.push(a); }
  open(host) { this.openedHost = host; host.children.push(this); host.innerHTML = "xterm"; }
  attachCustomKeyEventHandler(fn) { this.keyHandler = fn; }
  onData(cb) { this.dataCb = cb; }
  onBinary(cb) { this.binaryCb = cb; }
  registerLinkProvider() {}
  getSelection() { return ""; }
  focus() {}
  resize(c, r) { this.cols = c; this.rows = r; }
  write(d) { this.written.push(d); }
  dispose() { this.disposed = true; terminalDisposed++; }
}
window.Terminal = FakeTerminal;
window.FitAddon = {FitAddon: FakeFit};
class FakeRO {
  constructor(cb) { this.cb = cb; this.observed = []; this.disconnected = false; roInstances.push(this); }
  observe(el) { this.observed.push(el); }
  disconnect() { this.disconnected = true; roDisconnected++; }
}
globalThis.ResizeObserver = FakeRO;
class FakeWS {
  constructor(url) {
    this.url = url; this.readyState = 1; this.sent = []; this.closed = false; this.closeArgs = [];
    this.onopen = this.onmessage = this.onerror = this.onclose = null; wsInstances.push(this);
  }
  send(d) { this.sent.push(d); }
  close(code) { this.closed = true; this.closeArgs.push(code); this.readyState = 3; wsClosed++; }
}
globalThis.WebSocket = FakeWS;
let ticketSeq = 0, tickets = [];
const uploadCalls = [];
let uploadGate = null;
const fetchCalls = [];
async function fetchT(url, opts = {}) {
  fetchCalls.push([url, opts]);
  if (url.startsWith("/api/screen")) return {ok: true, status: 200, json: async () => ({text: "TEXT:" + url})};
  if (url === "/api/pty/info") return {ok: true, status: 200, json: async () => ({available: true, max_sessions: 16})};
  if (url === "/api/pty/ticket") {
    const body = JSON.parse(opts.body || "{}");
    tickets.push(body);
    ticketSeq++;
    return {ok: true, status: 200, json: async () => ({ticket: "tk" + ticketSeq, project: body.project, name: body.name})};
  }
  if (url.startsWith("/api/upload")) {
    const name = (opts.body && opts.body.name) || "shot.png";
    uploadCalls.push({url, name});
    if (uploadGate) return await uploadGate(url, opts);
    return {ok: true, status: 200, json: async () => ({ok: true, path: "/tmp/" + name})};
  }
  return {ok: false, status: 404, json: async () => ({})};
}
function flush() { return new Promise(r => setTimeout(r, 0)); }
__SPLIT_BLOCK__
__SPTY_BLOCK__
function listenersOn(el, type) { return ((el.listeners && el.listeners.get(type)) || []).length; }
(async () => {
  const out = {};
  // 1) 默认文本模式打开分屏：不创建第二路 xterm / WS / ResizeObserver
  toggleSplitPane(true);
  out.defaultMode = splitMode;
  out.defaultOpen = splitOn;
  out.defaultInteractive = els.splitPane.classList.contains("interactive");
  out.defaultWrapDisplay = els.splitTermWrap.style.display;
  out.defaultTerminals = terminalInstances.length;
  out.defaultWS = wsInstances.length;
  out.defaultTickets = tickets.length;
  out.defaultListeners = listenersOn(els.splitTermHost, "paste") + listenersOn(els.splitTermHost, "keydown");
  out.defaultIntervals = intervals.size;

  // 2) 切到交互终端：懒加载独立 xterm + ticket + WS；停止文本轮询
  const okTerm = setSplitMode("term");
  out.termReturn = okTerm;
  out.prefAfterTerm = localStorage.getItem("splitMode");
  await flush(); await flush(); await flush();
  out.termMode = splitMode;
  out.termInteractive = els.splitPane.classList.contains("interactive");
  out.termWrapDisplay = els.splitTermWrap.style.display;
  out.termInputRowDisplay = inputRow.style.display;
  out.termTerminals = terminalInstances.length;
  out.termFits = fitInstances.length;
  out.termRO = roInstances.length;
  out.termObservedHost = roInstances[0] && roInstances[0].observed[0] === els.splitTermHost;
  out.termListeners = listenersOn(els.splitTermHost, "paste") + listenersOn(els.splitTermHost, "keydown");
  out.termIntervals = intervals.size;
  out.tickets = tickets.slice();
  out.wsCount = wsInstances.length;
  out.wsUrl = wsInstances[0] && wsInstances[0].url;
  out.splitTickets = tickets.map(x => x.name);
  const term = terminalInstances[0], ws = wsInstances[0], ro = roInstances[0];
  out.termHostOpened = term.openedHost === els.splitTermHost;
  ws.onopen && ws.onopen();
  ws.onmessage && ws.onmessage({data: JSON.stringify({type: "ready", readonly: false})});
  out.ready = {sptyReady, sptyState, meta: els.splitMeta.textContent};

  // 3) 输入/中文/粘贴隔离：只写到第二路 WS，不碰主终端哨兵
  term.dataCb && term.dataCb("中文输入");
  out.splitSentAfterData = ws.sent.map(x => x instanceof Uint8Array ? Array.from(x) : x);
  out.mainSentAfterData = mainSent.slice();
  ws.sent.length = 0;
  // 图片粘贴：走独立 paste listener -> upload -> 写第二路 WS
  const pasteEv = {clipboardData: {files: [{name: "shot.png", type: "image/png"}], items: []},
    preventDefault() { this.prevented = true; }, stopPropagation() { this.stopped = true; }};
  const pasteFn = els.splitTermHost.listeners.get("paste")[0].fn;
  pasteFn(pasteEv);
  await flush(); await flush();
  out.paste = {prevented: !!pasteEv.prevented, stopped: !!pasteEv.stopped,
    splitSent: ws.sent.map(x => x instanceof Uint8Array ? Array.from(x) : x), mainSent: mainSent.slice()};

  // 4) resize 隔离：只给第二路 WS 发 resize，不同步影响主 WS
  term.cols = 123; term.rows = 37;
  sptyFitNow(sptySeq);
  out.resizeSent = ws.sent.filter(x => typeof x === "string").map(x => JSON.parse(x));
  out.mainSentAfterResize = mainSent.slice();

  // 5) 切换分屏目标：先完整 dispose 旧 xterm/WS/ResizeObserver/事件监听，再为新目标重建
  const beforeSwitchWs = ws, beforeSwitchTerm = term;
  const oldPasteFn = els.splitTermHost.listeners.get("paste")[0].fn;
  const oldKeyFn = els.splitTermHost.listeners.get("keydown")[0].fn;
  setSplitName("C");
  await flush(); await flush(); await flush();
  out.switch = {
    oldTermDisposed: beforeSwitchTerm.disposed, oldWsClosed: beforeSwitchWs.closed, oldWsCloseArg: beforeSwitchWs.closeArgs[0],
    oldRoDisconnected: ro.disconnected, oldListeners: listenersOn(els.splitTermHost, "paste") + listenersOn(els.splitTermHost, "keydown"),
    newListeners: listenersOn(els.splitTermHost, "paste") + listenersOn(els.splitTermHost, "keydown"),
    oldHandlersRemoved: els.splitTermHost.listeners.get("paste").every(x => x.fn !== oldPasteFn) &&
                        els.splitTermHost.listeners.get("keydown").every(x => x.fn !== oldKeyFn),
    terminals: terminalInstances.length, ws: wsInstances.length, tickets: tickets.map(x => x.name),
    mode: splitMode, currentTermOk: sptyTerm === terminalInstances[1], currentWsOk: sptyWs === wsInstances[1],
  };

  // 6) 关闭分屏：dispose 当前终端/WS/RO/监听，清理模式 UI；偏好仍保留 term
  const curTerm = terminalInstances[1], curWs = wsInstances[1], curRo = roInstances[1];
  closeSplitPane();
  out.close = {termDisposed: curTerm.disposed, wsClosed: curWs.closed, wsCloseArg: curWs.closeArgs[0],
    roDisconnected: curRo.disconnected, listeners: listenersOn(els.splitTermHost, "paste") + listenersOn(els.splitTermHost, "keydown"),
    splitOn, splitMode, pref: localStorage.getItem("splitMode"),
    hostHtml: els.splitTermHost.innerHTML, termNull: sptyTerm === null, wsNull: sptyWs === null};

  // 7) 关闭后重开恢复交互终端偏好（重新懒加载第二路）
  toggleSplitPane(true);
  await flush(); await flush(); await flush();
  out.reopen = {mode: splitMode, terminals: terminalInstances.length, ws: wsInstances.length,
    tickets: tickets.map(x => x.name), pref: localStorage.getItem("splitMode")};

  // 8) 切回文本模式：dispose 并记住偏好 text
  const t3 = terminalInstances[2], w3 = wsInstances[2], r3 = roInstances[2];
  setSplitMode("text");
  out.toText = {termDisposed: t3.disposed, wsClosed: w3.closed, roDisconnected: r3.disconnected,
    listeners: listenersOn(els.splitTermHost, "paste") + listenersOn(els.splitTermHost, "keydown"),
    mode: splitMode, pref: localStorage.getItem("splitMode"), inputRowDisplay: inputRow.style.display};
  // 默认文本重开不再创建第二路
  closeSplitPane(); toggleSplitPane(true);
  out.textReopen = {mode: splitMode, terminals: terminalInstances.length, ws: wsInstances.length,
    tickets: tickets.length, interactive: els.splitPane.classList.contains("interactive")};

  // 9) 失效会话安全回退文本：保存 pref=term，但目标会话被移除/停止
  localStorage.setItem("splitMode", "term");
  S.agents = [{name: "A", label: "甲"}];
  closeSplitPane(); toggleSplitPane(true);
  out.invalidPref = {mode: splitMode, pref: localStorage.getItem("splitMode"),
    terminals: terminalInstances.length, ws: wsInstances.length, tickets: tickets.length,
    interactive: els.splitPane.classList.contains("interactive"), inputRowDisplay: inputRow.style.display};

  // 10) WS 断开回退：恢复有效目标、进入交互终端，模拟 close -> 自动回退文本并完整清理
  S.agents = [{name: "A", label: "甲"}, {name: "B", label: "乙"}];
  closeSplitPane(); toggleSplitPane(true);
  await flush(); await flush(); await flush();
  const t4 = terminalInstances[terminalInstances.length - 1], w4 = wsInstances[wsInstances.length - 1], r4 = roInstances[roInstances.length - 1];
  w4.onclose && w4.onclose({code: 1006});
  out.wsFallback = {mode: splitMode, termDisposed: t4.disposed, roDisconnected: r4.disconnected,
    listeners: listenersOn(els.splitTermHost, "paste") + listenersOn(els.splitTermHost, "keydown"),
    termNull: sptyTerm === null, wsNull: sptyWs === null, interactive: els.splitPane.classList.contains("interactive")};
  out.mainUntouched = {term: ptyTerm.id === "main-term" && !ptyTerm.disposed, ws: ptyWs.id === "main-ws" && mainSent.length === 0,
    target: ptyTarget.name === "A", readonly: ptyReadonly === false};

  // 11) 失效目标：stopped/off 或被移除后状态刷新立即回退文本、清理旧资源，不改连其它会话 C
  S.agents = [{name: "A", label: "甲"}, {name: "B", label: "乙"}, {name: "C", label: "丙"}];
  localStorage.setItem("splitMode", "term");
  closeSplitPane(); toggleSplitPane(true);
  await flush(); await flush(); await flush();
  const tOff = terminalInstances[terminalInstances.length - 1], wOff = wsInstances[wsInstances.length - 1], rOff = roInstances[roInstances.length - 1];
  const nTermBeforeOff = terminalInstances.length, nWsBeforeOff = wsInstances.length, nTicketsBeforeOff = tickets.length;
  S.agents.find(x => x.name === "B").st = "off";
  syncSplitPane();
  out.offFallback = {
    mode: splitMode, splitName, termDisposed: tOff.disposed, wsClosed: wOff.closed, roDisconnected: rOff.disconnected,
    listeners: listenersOn(els.splitTermHost, "paste") + listenersOn(els.splitTermHost, "keydown"),
    terminals: terminalInstances.length - nTermBeforeOff, ws: wsInstances.length - nWsBeforeOff,
    tickets: tickets.length - nTicketsBeforeOff, selectValue: els.splitSelect.value,
    hostHtml: els.splitTermHost.innerHTML, termNull: sptyTerm === null, wsNull: sptyWs === null
  };
  // 移除已连目标：也绝不自动切到 C
  S.agents.find(x => x.name === "B").st = "run";
  setSplitMode("term");
  await flush(); await flush(); await flush();
  const tRem = terminalInstances[terminalInstances.length - 1], wRem = wsInstances[wsInstances.length - 1], rRem = roInstances[roInstances.length - 1];
  const nTermBeforeRem = terminalInstances.length, nWsBeforeRem = wsInstances.length, nTicketsBeforeRem = tickets.length;
  S.agents = S.agents.filter(x => x.name !== "B");
  syncSplitPane();
  out.removedFallback = {
    mode: splitMode, splitName, termDisposed: tRem.disposed, wsClosed: wRem.closed, roDisconnected: rRem.disconnected,
    listeners: listenersOn(els.splitTermHost, "paste") + listenersOn(els.splitTermHost, "keydown"),
    terminals: terminalInstances.length - nTermBeforeRem, ws: wsInstances.length - nWsBeforeRem,
    tickets: tickets.length - nTicketsBeforeRem, selectValue: els.splitSelect.value,
    selectHasC: (els.splitSelect.innerHTML || "").includes(">丙</option>"),
    selectMissingKept: (els.splitSelect.innerHTML || "").includes('value="B"'),
    targetC: tickets.slice(nTicketsBeforeRem).some(x => x.name === "C")
  };
  // 申请票据前拦截 st=off/stopped（不发出 ticket 请求）
  S.agents = [{name: "A"}, {name: "B"}, {name: "C"}];
  S.agents.find(x => x.name === "B").st = "off";
  splitMode = "term"; splitName = "B";
  const nTicketsBeforeGuard = tickets.length, nFetchBeforeGuard = fetchCalls.length;
  const tkGuard = await sptyTicket(sptySeq, "p1", "B");
  out.ticketGuard = {ok: tkGuard.ok, tickets: tickets.length - nTicketsBeforeGuard,
    fetches: fetchCalls.length - nFetchBeforeGuard};
  splitMode = "text";

  // 12) 统一可写门禁：ready/open/WS.OPEN/!readonly 才允许输入与图片上传
  S.agents = [{name: "A"}, {name: "B"}, {name: "C"}];
  S.agents.find(x => x.name === "B").st = "run";
  setSplitMode("term");
  await flush(); await flush(); await flush();
  const tGate = terminalInstances[terminalInstances.length - 1], wGate = wsInstances[wsInstances.length - 1];
  const gatePasteFn = els.splitTermHost.listeners.get("paste")[0].fn;
  const mkPaste = name => ({clipboardData: {files: [{name, type: "image/png"}], items: []},
    preventDefault() {}, stopPropagation() {}});
  const uploadsBeforeGate = uploadCalls.length;
  const wsSentBeforeGate = wGate.sent.length;
  // ready 之前：输入与图片上传都必须被拦截
  out.gateBeforeReady = {write: sptyWriteText("PRE"), sent: wGate.sent.length - wsSentBeforeGate};
  gatePasteFn(mkPaste("pre.png"));
  await flush(); await flush();
  out.gateBeforeReady.uploads = uploadCalls.length - uploadsBeforeGate;
  out.gateBeforeReady.sentAfterPaste = wGate.sent.length - wsSentBeforeGate;
  wGate.onopen && wGate.onopen();
  wGate.onmessage && wGate.onmessage({data: JSON.stringify({type: "ready", readonly: false})});
  const gateResults = {};
  const gateProbe = (name) => {
    const before = wGate.sent.length;
    const ok = sptyWriteText("G_" + name);
    gateResults[name] = {ret: ok, sent: wGate.sent.length - before};
  };
  gateProbe("afterReady");
  wGate.sent.length = 0;
  for (const [name, mutate, restore] of [
    ["notReady", () => { sptyReady = false; }, () => { sptyReady = true; }],
    ["conflict", () => { sptyState = "conflict"; }, () => { sptyState = "open"; }],
    ["taken", () => { sptyState = "taken"; }, () => { sptyState = "open"; }],
    ["readonly", () => { sptyReadonly = true; }, () => { sptyReadonly = false; }],
    ["wsClosed", () => { wGate.readyState = 0; }, () => { wGate.readyState = 1; }],
  ]) {
    mutate();
    const before = wGate.sent.length;
    const ok = sptyWriteText("X");
    const uploadsBefore = uploadCalls.length;
    gatePasteFn(mkPaste(name + ".png"));
    await flush(); await flush();
    gateResults[name] = {ret: ok, sent: wGate.sent.length - before, uploads: uploadCalls.length - uploadsBefore};
    restore();
  }
  out.gate = gateResults;

  // 13) 多图粘贴固定原项目 + 每张上传前复核：切项目/切目标后不得把后续图片或路径串到新项目
  CUR_PROJECT = "p1"; splitProject = "p1";
  uploadCalls.length = 0; wGate.sent.length = 0;
  gatePasteFn({clipboardData: {files: [{name: "a.png", type: "image/png"}, {name: "b.png", type: "image/png"}], items: []},
    preventDefault() {}, stopPropagation() {}});
  await flush(); await flush(); await flush();
  out.multiValid = {uploads: uploadCalls.slice(),
    sent: wGate.sent.map(x => x instanceof Uint8Array ? Buffer.from(x).toString("utf8") : x)};
  // 切项目发生在第 1 张上传途中：第 2 张不得上传，也不得把第 1 张路径写进新项目
  uploadCalls.length = 0; wGate.sent.length = 0;
  let pendingUpload = null, uploadCount = 0;
  uploadGate = async (url, opts) => {
    uploadCount++;
    if (uploadCount === 1) return await new Promise(res => { pendingUpload = {url, resolve: res}; });
    return {ok: true, status: 200, json: async () => ({ok: true, path: "/tmp/late.png"})};
  };
  gatePasteFn({clipboardData: {files: [{name: "one.png", type: "image/png"}, {name: "two.png", type: "image/png"}], items: []},
    preventDefault() {}, stopPropagation() {}});
  await flush(); await flush();
  const firstUploadUrl = uploadCalls[0] && uploadCalls[0].url;
  CUR_PROJECT = "p2"; splitProject = "p2";
  pendingUpload && pendingUpload.resolve({ok: true, status: 200, json: async () => ({ok: true, path: "/tmp/one.png"})});
  await flush(); await flush(); await flush();
  uploadGate = null;
  const splitMultiSwitch = {uploads: uploadCalls.length, firstUploadUrl,
    sent: wGate.sent.length, mode: splitMode, pref: localStorage.getItem("splitMode")};
  out.splitMultiSwitch = splitMultiSwitch;
  CUR_PROJECT = "p1"; splitProject = "p1";
  console.log(JSON.stringify(out));
  process.exit(0);
})().catch(e => { console.error(e); process.exit(1); });
"""
        js = js.replace("__SPLIT_BLOCK__", split_block).replace("__SPTY_BLOCK__", spty_block)
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(o["defaultMode"], "text")
        self.assertTrue(o["defaultOpen"])
        self.assertFalse(o["defaultInteractive"])
        self.assertEqual(o["defaultWrapDisplay"], "none")
        self.assertEqual((o["defaultTerminals"], o["defaultWS"], o["defaultTickets"]), (0, 0, 0))
        self.assertEqual(o["defaultListeners"], 0)
        # 切到交互终端
        self.assertTrue(o["termReturn"])
        self.assertEqual(o["prefAfterTerm"], "term")
        self.assertEqual(o["termMode"], "term")
        self.assertTrue(o["termInteractive"])
        self.assertEqual(o["termWrapDisplay"], "flex")
        self.assertEqual(o["termInputRowDisplay"], "none")
        self.assertEqual((o["termTerminals"], o["termFits"], o["termRO"], o["termListeners"]), (1, 1, 1, 2))
        self.assertTrue(o["termObservedHost"])
        self.assertEqual(o["termIntervals"], 0)
        self.assertEqual(o["tickets"], [{"project": "p1", "name": "B"}])
        self.assertEqual(o["wsCount"], 1)
        self.assertIn("/api/pty?ticket=tk1&cols=", o["wsUrl"])
        self.assertEqual(o["splitTickets"], ["B"])
        self.assertTrue(o["termHostOpened"])
        self.assertTrue(o["ready"]["sptyReady"])
        self.assertEqual(o["ready"]["sptyState"], "open")
        self.assertIn("已连接", o["ready"]["meta"])
        # 输入隔离
        self.assertEqual(o["splitSentAfterData"], [list("中文输入".encode("utf-8"))])
        self.assertEqual(o["mainSentAfterData"], [])
        self.assertTrue(o["paste"]["prevented"] and o["paste"]["stopped"])
        self.assertEqual(o["paste"]["mainSent"], [])
        self.assertTrue(any(isinstance(x, list) and "/tmp/shot.png" in bytes(x).decode("utf-8") for x in o["paste"]["splitSent"]))
        # resize 隔离
        self.assertTrue(any(x.get("type") == "resize" for x in o["resizeSent"]))
        self.assertEqual(o["mainSentAfterResize"], [])
        # 切目标清理旧 + 重建新
        sw = o["switch"]
        self.assertTrue(sw["oldTermDisposed"])
        self.assertTrue(sw["oldWsClosed"])
        self.assertEqual(sw["oldWsCloseArg"], 1000)
        self.assertTrue(sw["oldRoDisconnected"])
        self.assertTrue(sw["oldHandlersRemoved"])
        self.assertEqual(sw["oldListeners"], 2)
        self.assertEqual(sw["newListeners"], 2)
        self.assertEqual((sw["terminals"], sw["ws"]), (2, 2))
        self.assertEqual(sw["tickets"], ["B", "C"])
        self.assertEqual(sw["mode"], "term")
        self.assertTrue(sw["currentTermOk"] and sw["currentWsOk"])
        # 关闭分屏清理
        cl = o["close"]
        self.assertTrue(cl["termDisposed"])
        self.assertTrue(cl["wsClosed"])
        self.assertEqual(cl["wsCloseArg"], 1000)
        self.assertTrue(cl["roDisconnected"])
        self.assertEqual(cl["listeners"], 0)
        self.assertFalse(cl["splitOn"])
        self.assertEqual(cl["splitMode"], "text")
        self.assertEqual(cl["pref"], "term")
        self.assertEqual(cl["hostHtml"], "")
        self.assertTrue(cl["termNull"] and cl["wsNull"])
        # 重开恢复
        ro = o["reopen"]
        self.assertEqual(ro["mode"], "term")
        self.assertEqual((ro["terminals"], ro["ws"]), (3, 3))
        self.assertEqual(ro["tickets"], ["B", "C", "B"])
        self.assertEqual(ro["pref"], "term")
        # 切回文本
        tt = o["toText"]
        self.assertTrue(tt["termDisposed"] and tt["wsClosed"] and tt["roDisconnected"])
        self.assertEqual(tt["listeners"], 0)
        self.assertEqual(tt["mode"], "text")
        self.assertEqual(tt["pref"], "text")
        self.assertEqual(tt["inputRowDisplay"], "")
        tr_ = o["textReopen"]
        self.assertEqual(tr_["mode"], "text")
        self.assertEqual((tr_["terminals"], tr_["ws"], tr_["tickets"]), (3, 3, 3))
        self.assertFalse(tr_["interactive"])
        # 失效会话：偏好仍 term 但安全回退文本、不创建终端/WS
        inv = o["invalidPref"]
        self.assertEqual(inv["mode"], "text")
        self.assertEqual(inv["pref"], "term")
        self.assertEqual((inv["terminals"], inv["ws"], inv["tickets"]), (3, 3, 3))
        self.assertFalse(inv["interactive"])
        self.assertEqual(inv["inputRowDisplay"], "")
        # WS 断开回退清理
        wf = o["wsFallback"]
        self.assertEqual(wf["mode"], "text")
        self.assertTrue(wf["termDisposed"] and wf["roDisconnected"])
        self.assertEqual(wf["listeners"], 0)
        self.assertTrue(wf["termNull"] and wf["wsNull"])
        self.assertFalse(wf["interactive"])
        self.assertEqual(o["mainUntouched"], {"term": True, "ws": True, "target": True, "readonly": True})
        # 失效目标：off 立即回退文本、清理旧资源，不改连 C
        off = o["offFallback"]
        self.assertEqual(off["mode"], "text")
        self.assertEqual(off["splitName"], "B")
        self.assertTrue(off["termDisposed"] and off["wsClosed"] and off["roDisconnected"])
        self.assertEqual(off["listeners"], 0)
        self.assertEqual((off["terminals"], off["ws"], off["tickets"]), (0, 0, 0))
        self.assertEqual(off["selectValue"], "B")
        self.assertEqual(off["hostHtml"], "")
        self.assertTrue(off["termNull"] and off["wsNull"])
        # 已连目标被移除：同样回退文本，不自动改连其它会话 C
        rem = o["removedFallback"]
        self.assertEqual(rem["mode"], "text")
        self.assertEqual(rem["splitName"], "B")
        self.assertTrue(rem["termDisposed"] and rem["wsClosed"] and rem["roDisconnected"])
        self.assertEqual(rem["listeners"], 0)
        self.assertEqual((rem["terminals"], rem["ws"], rem["tickets"]), (0, 0, 0))
        self.assertFalse(rem["targetC"])
        self.assertEqual(rem["selectValue"], "B")
        self.assertTrue(rem["selectMissingKept"])
        self.assertTrue(rem["selectHasC"])
        # 票据前拦截 st=off：不发 ticket 请求
        self.assertEqual(o["ticketGuard"], {"ok": False, "tickets": 0, "fetches": 0})
        # 统一可写门禁：ready 前、conflict/taken、只读、WS 非 OPEN 都拦截输入和图片上传
        self.assertEqual(o["gateBeforeReady"], {"write": False, "sent": 0, "uploads": 0, "sentAfterPaste": 0})
        self.assertEqual(o["gate"]["afterReady"], {"ret": True, "sent": 1})
        for blocker in ("notReady", "conflict", "taken", "readonly", "wsClosed"):
            self.assertEqual(o["gate"][blocker], {"ret": False, "sent": 0, "uploads": 0}, blocker)
        # 多图粘贴显式带原项目、每张上传前复核；切项目后不继续上传也不写入新项目
        mv = o["multiValid"]
        self.assertEqual([x["url"] for x in mv["uploads"]], ["/api/upload?project=p1", "/api/upload?project=p1"])
        self.assertEqual(len(mv["sent"]), 1)
        self.assertIn("/tmp/a.png", mv["sent"][0])
        self.assertIn("/tmp/b.png", mv["sent"][0])
        ms = o["splitMultiSwitch"]
        self.assertEqual(ms["firstUploadUrl"], "/api/upload?project=p1")
        self.assertEqual(ms["uploads"], 1)
        self.assertEqual(ms["sent"], 0)

    def test_main_paste_pins_project_and_rechecks_each_image(self):
        block = HTML[HTML.index("function ptyPasteStillOk"):HTML.index("function ptyHostKeydown")]
        js = r"""
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
function learned(x) { return x; }
function attachFileOk() { return true; }
function shellQuote(s) { return "'" + String(s) + "'"; }
function toast() {}
let ptyConnSeq = 1, ptyWs = null, ptyReadonly = false;
let ptyTarget = {home: false, project: "p1", name: "B", key: "p1|B"};
let HOME_VIEW = false, CUR_PROJECT = "p1", S = {project: "p1"};
const writes = [];
function ptyWriteText(t) { writes.push(String(t)); return true; }
let uploads = [], uploadHook = null;
async function fetchT(url, opts = {}) {
  const name = (opts.body && opts.body.name) || "x.png";
  uploads.push({url, name});
  if (uploadHook) return await uploadHook(url, opts);
  return {ok: true, status: 200, json: async () => ({ok: true, path: "/tmp/" + name})};
}
let connSeq = 1;
function resetConn() {
  ptyConnSeq = ++connSeq; ptyWs = {readyState: 1}; ptyReadonly = false;
  ptyTarget = {home: false, project: "p1", name: "B", key: "p1|B"};
  HOME_VIEW = false; CUR_PROJECT = "p1"; S = {project: "p1"};
}
function mkPaste(files) {
  return {clipboardData: {files: files.map(name => ({name, type: "image/png"})), items: []},
    preventDefault() { this.prevented = true; }, stopPropagation() { this.stopped = true; }};
}
function flush() { return new Promise(r => setTimeout(r, 0)); }
""" + block + r"""
(async () => {
  const out = {};
  // 正常多图：每张都显式带原项目参数
  resetConn(); writes.length = 0; uploads = [];
  ptyHostPaste(mkPaste(["a.png", "b.png"]), false);
  await flush(); await flush(); await flush();
  out.valid = {uploads: uploads.slice(), writes: writes.slice()};
  // 第一张上传途中切项目：第二张不得上传，第一张路径也不得写入新连接
  resetConn(); writes.length = 0; uploads = [];
  let pending = null;
  uploadHook = async (url, opts) => await new Promise(res => { pending = {url, opts, resolve: res}; });
  ptyHostPaste(mkPaste(["one.png", "two.png"]), false);
  await flush(); await flush();
  const firstUrl = uploads[0] && uploads[0].url;
  CUR_PROJECT = "p2";
  pending && pending.resolve({ok: true, status: 200, json: async () => ({ok: true, path: "/tmp/one.png"})});
  await flush(); await flush(); await flush();
  out.switchProject = {uploads: uploads.length, firstUrl, writes: writes.slice()};
  uploadHook = null;
  // 粘贴开始前项目已经切换：连第一张都不上传
  resetConn(); writes.length = 0; uploads = [];
  CUR_PROJECT = "p2";
  ptyHostPaste(mkPaste(["pre.png"]), false);
  await flush(); await flush();
  out.preSwitched = {uploads: uploads.length, writes: writes.slice()};
  // 上传途中连接/序号切换：不得上传后续或写入新连接
  resetConn(); writes.length = 0; uploads = [];
  let pend2 = null;
  uploadHook = async () => await new Promise(res => { pend2 = res; });
  ptyHostPaste(mkPaste(["z.png", "zz.png"]), false);
  await flush(); await flush();
  ptyConnSeq++;
  ptyWs = {readyState: 1};
  pend2 && pend2({ok: true, status: 200, json: async () => ({ok: true, path: "/tmp/z.png"})});
  await flush(); await flush(); await flush();
  out.switchConn = {uploads: uploads.length, writes: writes.slice()};
  console.log(JSON.stringify(out));
  process.exit(0);
})().catch(e => { console.error(e); process.exit(1); });
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = json.loads(r.stdout.strip().splitlines()[-1])
        v = o["valid"]
        self.assertEqual([x["url"] for x in v["uploads"]],
                         ["/api/upload?project=p1", "/api/upload?project=p1"])
        self.assertEqual(v["writes"], ["'/tmp/a.png' '/tmp/b.png' "])
        sw = o["switchProject"]
        self.assertEqual(sw["firstUrl"], "/api/upload?project=p1")
        self.assertEqual(sw["uploads"], 1)
        self.assertEqual(sw["writes"], [])
        self.assertEqual(o["preSwitched"], {"uploads": 0, "writes": []})
        self.assertEqual(o["switchConn"], {"uploads": 1, "writes": []})

    def test_split_focus_cmd_f_and_escape_do_not_touch_main(self):
        # 静态契约：Cmd/Ctrl+F 在 split 焦点直接返回；搜索条关闭时按来源恢复焦点，不抢回主终端
        handler = HTML[HTML.index('if (lk === "f") {'):HTML.index('if (k === "\\\\" || e.code === "Backslash")')]
        self.assertIn("if (splitPaneHasFocus()) { e.preventDefault(); e.stopPropagation(); return; }", handler)
        self.assertLess(handler.index("if (splitPaneHasFocus()) { e.preventDefault(); e.stopPropagation(); return; }"),
                        handler.index('if (otherDialog || cmdPaletteOpen || !ptyTerm || !ptySearchAddon) return;'))
        self.assertIn("ptySearchReturnSplit = splitPaneHasFocus();", HTML)
        close_fn = HTML[HTML.index("function ptySearchClose(returnFocus)"):HTML.index("function ptyInitSearchBar")]
        self.assertIn("if (!ptySearchReturnSplit && !splitPaneHasFocus()) {", close_fn)
        self.assertIn("if (returnFocus && ptySearchReturnSplit && typeof sptyTerm !== \"undefined\" && sptyTerm)", close_fn)
        # 行为：split 有焦点时 Esc 不 focus 主终端；搜索从 split 打开时回 split；普通主搜索仍回主终端
        block = HTML[HTML.index("function splitPaneHasFocus()"):HTML.index("function ptySearchPosition()")]
        fn = HTML[HTML.index("function ptySearchClose(returnFocus)"):HTML.index("function ptyInitSearchBar")]
        js = r"""
let activeInSplit = true;
globalThis.document = {activeElement: {closest(sel) { return sel === "#splitPane" && activeInSplit ? {} : null; }}};
let ptySearchOpen = true, ptySearchReturnSplit = false, ptySearchAddon = null;
let mainFocus = 0, splitFocus = 0;
const ptyTerm = {focus() { mainFocus++; }};
const sptyTerm = {focus() { splitFocus++; }};
function $() { return {style: {}}; }
""" + block + "\n" + fn + r"""
const out = {};
ptySearchReturnSplit = false; ptySearchOpen = true; activeInSplit = true;
ptySearchClose(true);
out.inSplit = {mainFocus, splitFocus};
ptySearchReturnSplit = true; ptySearchOpen = true; activeInSplit = false;
ptySearchClose(true);
out.fromSplit = {mainFocus, splitFocus};
ptySearchReturnSplit = false; ptySearchOpen = true; activeInSplit = false;
ptySearchClose(true);
out.fromMain = {mainFocus, splitFocus};
console.log(JSON.stringify(out));
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(o["inSplit"], {"mainFocus": 0, "splitFocus": 0})
        self.assertEqual(o["fromSplit"], {"mainFocus": 0, "splitFocus": 1})
        self.assertEqual(o["fromMain"], {"mainFocus": 1, "splitFocus": 1})



if __name__ == "__main__":
    unittest.main()
