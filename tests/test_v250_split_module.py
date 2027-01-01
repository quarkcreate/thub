"""v2.5 C5-step2：分屏控制边界收拢到 SPLIT_MOD 工厂命名空间，保留薄封装与既有事件/DOM 兼容。"""
import json
import re
import subprocess
import unittest
from pathlib import Path

import util

ROOT = util.ROOT
UI = ROOT / "ui.html"
HTML = UI.read_text(encoding="utf-8")


class SplitModuleTest(unittest.TestCase):
    def test_split_mod_factory_namespace_and_thin_wrappers(self):
        self.assertIn("function createSplitModule() {", HTML)
        self.assertIn("const SPLIT_MOD = createSplitModule();", HTML)
        factory = HTML[HTML.index("function createSplitModule() {"):HTML.index("const SPLIT_MOD = createSplitModule();")]
        # 工厂内部只提供状态/计算操作，不绑定任何 DOM 事件（严禁双绑）
        self.assertNotIn("addEventListener", factory)
        self.assertNotIn("onchange =", factory)
        self.assertNotIn("new WebSocket", factory)
        self.assertNotIn("/api/pty", factory)
        for method in ("draftKey", "draftGet", "draftSet", "saveDraft", "loadDraft", "currentProject",
                       "otherAgents", "validTarget", "targetValid", "termTargetInvalid", "planSync",
                       "drawSelect", "stopTimer", "startTimer", "refreshScreen", "canWrite",
                       "pasteContextOk", "parseModePref", "normalizeMode"):
            self.assertRegex(factory, r"\b" + method + r"\b", f"SPLIT_MOD 缺少 {method}")
        # 全局函数保留为薄封装，供内联事件/旧测试调用
        for line in (
            'function splitDraftKey(project, name) { return SPLIT_MOD.draftKey(project, name); }',
            'function splitDraftGet(project, name) { return SPLIT_MOD.draftGet(project, name); }',
            'function splitDraftSet(project, name, text) { return SPLIT_MOD.draftSet(project, name, text); }',
            'function splitCurrentProject() { return SPLIT_MOD.currentProject(); }',
            'function saveSplitDraft() { return SPLIT_MOD.saveDraft(); }',
            'function loadSplitDraft() { return SPLIT_MOD.loadDraft(); }',
            'function splitOtherAgents() { return SPLIT_MOD.otherAgents(); }',
            'function drawSplitSelect(keepMissing) { return SPLIT_MOD.drawSelect(keepMissing); }',
            'function stopSplitTimer() { return SPLIT_MOD.stopTimer(); }',
            'function startSplitTimer() { return SPLIT_MOD.startTimer(); }',
            'async function refreshSplitScreen() { return SPLIT_MOD.refreshScreen(); }',
            'function splitValidTarget() { return SPLIT_MOD.validTarget(); }',
            'function sptyTargetValid(project, name) { return SPLIT_MOD.targetValid(project, name); }',
            'function sptyCanWrite(ws) { return SPLIT_MOD.canWrite(ws); }',
            'function sptyPasteContextOk(seq, ws, project, name) { return SPLIT_MOD.pasteContextOk(seq, ws, project, name); }',
        ):
            self.assertIn(line, HTML, line)
        # 偏好解析也收拢进 SPLIT_MOD，spty 段保留薄包装/既有 key 字面量
        self.assertIn("SPLIT_MOD.parseModePref(localStorage.getItem(SPLIT_MODE_KEY))", HTML)
        self.assertIn("SPLIT_MOD.normalizeMode(mode)", HTML)

    def test_dom_ids_inline_events_and_pure_markers_preserved(self):
        for id_ in ("splitPane", "splitResizer", "splitSelect", "splitMeta", "splitCloseBtn",
                    "splitScreen", "splitSendBtn", "splitInput", "splitModeText", "splitModeTerm",
                    "splitTermWrap", "splitTermHost", "splitTermNotice", "splitTermTakeover",
                    "splitBtn", "centerBody", "mainPane"):
            self.assertRegex(HTML, r'\bid="' + id_ + r'"', id_)
        self.assertIn('<textarea id="splitInput" rows="1" placeholder="发送" aria-label="发送" autocomplete="off" autocorrect="off" autocapitalize="off" spellcheck="false"></textarea>', HTML)
        for ev in ("onclick=\"setSplitMode('text')\"", "onclick=\"setSplitMode('term')\"",
                   'onclick="toggleSplitPane(false)"', 'onclick="sendSplit()"',
                   'onclick="toggleSplitPane()"', 'onclick="sptyTakeoverClick()"'):
            self.assertIn(ev, HTML, ev)
        # PURE 区块完整保留且分屏模块没有混进 PURE 标记里
        self.assertEqual(HTML.count("// PURE-BEGIN"), 1)
        self.assertEqual(HTML.count("// PURE-END"), 1)
        self.assertLess(HTML.index("// PURE-BEGIN"), HTML.index("// PURE-END"))
        self.assertTrue(HTML.index("// ---------- v1.7.0 双终端分屏对照") > HTML.index("// PURE-END"))

    def test_split_mod_behavior_drafts_targets_polling_gate(self):
        block = HTML[HTML.index("let splitOn = false"):HTML.index("function initSplitPane()")]
        js = r"""
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
function esc(s) { return String(s == null ? "" : s); }
function disp(a) { return (a && (a.label || a.name)) || ""; }
function sortAgents(a) { return a || []; }
function L(s) { return String(s == null ? "" : s); }
function toast() {}
let HOME_VIEW = false, CUR_PROJECT = "p1", sel = "A";
let S = {project: "p1", agents: [{name: "A", label: "甲"}, {name: "B", label: "乙"}, {name: "C", label: "丙"}]};
let sptyReady = false, sptyState = "idle", sptyWs = null, sptyReadonly = false, sptySeq = 0, sptyTarget = null;
globalThis.WebSocket = {OPEN: 1};
globalThis.document = {body: {classList: {add() {}, remove() {}}}};
const els = {};
function mk(id) {
  const classes = new Set();
  els[id] = {id, innerHTML: "", textContent: "", value: "", style: {}, dataset: {},
    classList: {add(c) { classes.add(c); }, remove(c) { classes.delete(c); }, toggle(c, on) { if (on) classes.add(c); else classes.delete(c); }, contains(c) { return classes.has(c); }},
    fitHeight() {}, scrollHeight: 0, scrollTop: 0, clientHeight: 100};
  return els[id];
}
["splitSelect","splitScreen","splitMeta","splitInput","splitPane","splitResizer","splitBtn"].forEach(mk);
function $(id) { return els[id] || null; }
const intervals = new Map(); let nextInterval = 1;
globalThis.setInterval = (fn, ms) => { const id = nextInterval++; intervals.set(id, {fn, ms}); return id; };
globalThis.clearInterval = id => intervals.delete(id);
const fetches = [];
async function fetchT(url) { fetches.push(url); return {ok: true, status: 200, json: async () => ({text: "SCREEN:" + url})}; }
function learned(x) { return x; }
function flush() { return new Promise(r => setTimeout(r, 0)); }
""" + block + r"""
(async () => {
  const out = {};
  out.methods = Object.keys(SPLIT_MOD).filter(k => typeof SPLIT_MOD[k] === "function").sort();
  out.draftsShared = SPLIT_MOD.drafts === SPLIT_DRAFTS;
  SPLIT_MOD.draftSet("p1", "B", "draft text");
  out.draftGet = SPLIT_MOD.draftGet("p1", "B");
  out.wrapperDraft = splitDraftGet("p1", "B");
  out.draftKey = SPLIT_MOD.draftKey("p1", "B");
  out.currentProject = SPLIT_MOD.currentProject();

  // 目标和失效占位
  splitOn = true; splitProject = "p1"; splitName = "B"; splitMode = "text"; splitModeNote = "";
  out.other = SPLIT_MOD.otherAgents().map(a => a.name);
  out.validB = (SPLIT_MOD.validTarget() || {}).name;
  out.planKeep = SPLIT_MOD.planSync();
  S.agents = [{name: "A"}, {name: "C"}];
  out.planMissing = SPLIT_MOD.planSync();
  out.termInvalidText = SPLIT_MOD.termTargetInvalid("B");
  splitMode = "term";
  out.termInvalidRemoved = SPLIT_MOD.termTargetInvalid("B");
  S.agents = [{name: "A"}, {name: "B", st: "off"}, {name: "C"}];
  out.termInvalidOff = SPLIT_MOD.termTargetInvalid("B");
  out.targetValidOff = SPLIT_MOD.targetValid("p1", "B");
  S.agents[1].st = "run"; S.agents[1].stopped = true;
  out.targetValidStopped = SPLIT_MOD.targetValid("p1", "B");
  S.agents[1].stopped = false;
  out.targetValidOk = SPLIT_MOD.targetValid("p1", "B");
  out.targetValidWrongProject = SPLIT_MOD.targetValid("p2", "B");
  out.validBStopped = (() => { S.agents[1].stopped = true; const r = SPLIT_MOD.validTarget() || null; S.agents[1].stopped = false; return r; })();

  // 文本轮询辅助
  splitOn = true; splitName = "B"; splitMode = "text"; splitProject = "p1";
  out.beforeTimer = {timer: splitTimer, intervals: intervals.size, seq: splitSeq};
  SPLIT_MOD.startTimer();
  out.started = {timer: splitTimer !== 0, intervals: intervals.size, fetches: fetches.slice()};
  await flush(); await flush();
  out.screenText = els.splitScreen.textContent;
  out.metaText = els.splitMeta.textContent;
  SPLIT_MOD.stopTimer();
  out.stopped = {timer: splitTimer, intervals: intervals.size};

  // 可写门禁 / 粘贴上下文
  splitMode = "term"; splitName = "B"; splitProject = "p1"; CUR_PROJECT = "p1";
  S.agents = [{name: "A"}, {name: "B", st: "run"}, {name: "C"}];
  sptySeq = 7; sptyTarget = {project: "p1", name: "B", key: "p1|B"};
  sptyReady = true; sptyState = "open"; sptyReadonly = false; sptyWs = {readyState: 1};
  out.gate = {
    ok: SPLIT_MOD.canWrite(),
    okWs: SPLIT_MOD.canWrite(sptyWs),
    wrongWs: SPLIT_MOD.canWrite({readyState: 1}),
    notReady: (() => { sptyReady = false; const v = SPLIT_MOD.canWrite(); sptyReady = true; return v; })(),
    conflict: (() => { sptyState = "conflict"; const v = SPLIT_MOD.canWrite(); sptyState = "open"; return v; })(),
    readonly: (() => { sptyReadonly = true; const v = SPLIT_MOD.canWrite(); sptyReadonly = false; return v; })(),
    wsClosed: (() => { sptyWs.readyState = 0; const v = SPLIT_MOD.canWrite(); sptyWs.readyState = 1; return v; })()
  };
  out.paste = {
    ok: SPLIT_MOD.pasteContextOk(7, sptyWs, "p1", "B"),
    seq: SPLIT_MOD.pasteContextOk(6, sptyWs, "p1", "B"),
    project: SPLIT_MOD.pasteContextOk(7, sptyWs, "p2", "B"),
    name: SPLIT_MOD.pasteContextOk(7, sptyWs, "p1", "C"),
    notReady: (() => { sptyReady = false; const v = SPLIT_MOD.pasteContextOk(7, sptyWs, "p1", "B"); sptyReady = true; return v; })()
  };
  CUR_PROJECT = "p2";
  out.pasteSwitchProject = SPLIT_MOD.pasteContextOk(7, sptyWs, "p1", "B");
  CUR_PROJECT = "p1";

  // 偏好解析
  out.modePref = [SPLIT_MOD.parseModePref("term"), SPLIT_MOD.parseModePref("x"),
                  SPLIT_MOD.normalizeMode("term"), SPLIT_MOD.normalizeMode("x")];
  console.log(JSON.stringify(out));
  process.exit(0);
})().catch(e => { console.error(e); process.exit(1); });
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = json.loads(r.stdout.strip().splitlines()[-1])
        for m in ("draftKey", "draftGet", "draftSet", "saveDraft", "loadDraft", "currentProject",
                  "otherAgents", "validTarget", "targetValid", "termTargetInvalid", "planSync",
                  "drawSelect", "stopTimer", "startTimer", "refreshScreen", "canWrite",
                  "pasteContextOk", "parseModePref", "normalizeMode"):
            self.assertIn(m, o["methods"])
        self.assertTrue(o["draftsShared"])
        self.assertEqual(o["draftGet"], "draft text")
        self.assertEqual(o["wrapperDraft"], "draft text")
        self.assertEqual(o["draftKey"], "p1|B")
        self.assertEqual(o["currentProject"], "p1")
        self.assertEqual(o["other"], ["B", "C"])
        self.assertEqual(o["validB"], "B")
        self.assertEqual(o["planKeep"], {"before": "B", "others": [{"name": "B", "label": "乙"}, {"name": "C", "label": "丙"}],
                                          "keep": True, "beforeKnown": True, "missingPlaceholder": False, "nextName": "B"})
        pm = o["planMissing"]
        self.assertTrue(pm["missingPlaceholder"])
        self.assertFalse(pm["keep"])
        self.assertFalse(pm["beforeKnown"])
        self.assertEqual(pm["nextName"], "B")
        self.assertEqual(o["termInvalidText"], False)
        self.assertTrue(o["termInvalidRemoved"])
        self.assertTrue(o["termInvalidOff"])
        self.assertFalse(o["targetValidOff"])
        self.assertFalse(o["targetValidStopped"])
        self.assertTrue(o["targetValidOk"])
        self.assertFalse(o["targetValidWrongProject"])
        self.assertIsNone(o["validBStopped"])
        self.assertFalse(o["beforeTimer"]["timer"])
        self.assertTrue(o["started"]["timer"])
        self.assertEqual(o["started"]["intervals"], 1)
        self.assertTrue(o["started"]["fetches"])
        self.assertIn("name=B", o["started"]["fetches"][0])
        self.assertEqual(o["screenText"], "SCREEN:/api/screen?name=B")
        self.assertIn("只读", o["metaText"])
        self.assertEqual(o["stopped"], {"timer": 0, "intervals": 0})
        self.assertEqual(o["gate"], {"ok": True, "okWs": True, "wrongWs": False, "notReady": False,
                                     "conflict": False, "readonly": False, "wsClosed": False})
        self.assertEqual(o["paste"], {"ok": True, "seq": False, "project": False, "name": False, "notReady": False})
        self.assertFalse(o["pasteSwitchProject"])
        self.assertEqual(o["modePref"], ["term", "text", "term", "text"])

    def test_init_split_pane_never_double_binds_listeners(self):
        split_block = HTML[HTML.index("let splitOn = false"):HTML.index("function initSplitPane()")]
        init_block = HTML[HTML.index("function initSplitPane()"):HTML.index("// ---------- v1.7.0 后台原生通知")]
        js = r"""
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
function esc(s) { return String(s == null ? "" : s); }
function disp(a) { return (a && (a.label || a.name)) || ""; }
function sortAgents(a) { return a || []; }
function L(s) { return String(s == null ? "" : s); }
function toast() {}
let HOME_VIEW = false, CUR_PROJECT = "p1", sel = "A";
let S = {project: "p1", agents: [{name: "A"}, {name: "B"}]};
globalThis.document = {body: {classList: {add() {}, remove() {}}}};
const els = {};
let onchangeSets = 0;
function mk(id) {
  const listeners = {};
  const el = {id, dataset: {}, style: {}, value: "", innerHTML: "", textContent: "", disabled: false,
    listeners, addEventListener(t, fn) { (listeners[t] = listeners[t] || []).push(fn); },
    fitHeight() {}, focus() {}, getBoundingClientRect() { return {right: 600, width: 600}; },
    classList: {add() {}, remove() {}}, setAttribute() {}};
  if (id === "splitSelect") {
    let oc = null;
    Object.defineProperty(el, "onchange", {get() { return oc; }, set(fn) { oc = fn; onchangeSets++; }});
  }
  els[id] = el; return el;
}
["splitInput","splitSendBtn","splitSelect","splitScreen","splitMeta","splitResizer","splitPane","centerBody"].forEach(mk);
function $(id) { return els[id] || null; }
function splitDraftSet() {}
function splitDraftGet() { return ""; }
function setSplitName() {}
function sendSplit() {}
function startSplitTimer() {}
function stopSplitTimer() {}
function splitCurrentProject() { return "p1"; }
let splitName = "B", splitMode = "text", splitOn = true;
""" + init_block + r"""
initSplitPane();
initSplitPane();
initSplitPane();
const count = (el, t) => ((el.listeners[t] || []).length);
console.log(JSON.stringify({
  input: {input: count(els.splitInput, "input"), keydown: count(els.splitInput, "keydown"), bound: els.splitInput.dataset.bound},
  select: {onchangeSets, bound: els.splitSelect.dataset.bound},
  resizer: {pointerdown: count(els.splitResizer, "pointerdown"), pointermove: count(els.splitResizer, "pointermove"),
            pointerup: count(els.splitResizer, "pointerup"), pointercancel: count(els.splitResizer, "pointercancel"),
            dblclick: count(els.splitResizer, "dblclick"), bound: els.splitResizer.dataset.bound}
}));
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(o["input"], {"input": 1, "keydown": 1, "bound": "1"})
        self.assertEqual(o["select"], {"onchangeSets": 1, "bound": "1"})
        self.assertEqual(o["resizer"], {"pointerdown": 1, "pointermove": 1, "pointerup": 1,
                                        "pointercancel": 1, "dblclick": 1, "bound": "1"})


if __name__ == "__main__":
    unittest.main()
