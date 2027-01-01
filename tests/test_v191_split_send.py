"""v1.9.1 A2：分屏发送防连击、按 project+session 保存草稿、迟到响应不覆盖新草稿。"""
import json
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
UI_HTML = ROOT / "ui.html"


class TestV191SplitSend(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = UI_HTML.read_text(encoding="utf-8")

    def test_split_send_static_guards_and_draft_hooks(self):
        # #splitInput 是紧凑单行高度 textarea（保留换行，不被浏览器吞成空格）
        self.assertIn('<textarea id="splitInput" rows="1" placeholder="发送" aria-label="发送" autocomplete="off" autocorrect="off" autocapitalize="off" spellcheck="false"></textarea>', self.html)
        self.assertNotIn('<input id="splitInput"', self.html)
        css = self.html[self.html.index(".split-input-row textarea"):self.html.index("#splitBtn.on")]
        self.assertIn("resize:none", css)
        self.assertIn("height:29px; min-height:29px; max-height:29px", css)
        init_all = self.html[self.html.index("function initSplitPane()"):self.html.index("function initSplitPane()") + 1200]
        self.assertIn('if (e.key === "Enter" && !e.shiftKey && !e.isComposing && e.keyCode !== 229)', init_all)
        self.assertIn("Shift+Enter 不拦截", init_all)
        split = self.html[self.html.index("let splitOn = false"):self.html.index("function initSplitPane()")]
        self.assertIn("const SPLIT_DRAFTS = new Map();", split)
        self.assertIn("function splitDraftKey(project, name)", split)
        self.assertIn("function splitDraftGet(project, name)", split)
        self.assertIn("function splitDraftSet(project, name, text)", split)
        self.assertIn("let splitProject = \"\", splitSending = false;", split)
        # 切目标前保存旧草稿、切换后恢复对应 project+session 草稿
        self.assertIn("function setSplitName(next)", split)
        self.assertIn("saveSplitDraft();  // 切走前把旧目标输入框内容存入 project+session 草稿", split)
        self.assertIn("splitName = name;", split)
        self.assertIn("loadSplitDraft();  // 切回时恢复对应草稿", split)
        # 输入即写入草稿
        init = self.html[self.html.index("function initSplitPane()"):self.html.index("function initSplitPane()") + 1200]
        self.assertIn('inp.addEventListener("input", () => {', init)
        self.assertIn("splitDraftSet(splitCurrentProject(), splitName, inp.value)", init)
        self.assertIn("setSplitName(ss.value || \"\")", init)
        # 请求期间禁用按钮 + splitSending 防连击
        send = split[split.index("async function sendSplit()"):]
        self.assertIn("if (!splitOn || !splitName || !inp || splitSending) return false;", send)
        self.assertIn("splitSending = true;", send)
        self.assertIn("if (btn) btn.disabled = true;", send)
        self.assertIn("splitSending = false;", send)
        self.assertIn("if (btn) btn.disabled = false;", send)
        # 迟到响应不按目标/新输入清屏；失败按目标恢复原稿
        self.assertIn("const stillSame = splitOn && splitName === to && splitCurrentProject() === project;", send)
        self.assertIn("splitDraftSet(project, to, \"\");", send)
        self.assertIn("const replyMsg = r && (r.msg || r.text);  // actRes 返回的提示在 msg 字段", send)
        self.assertIn("if (replyMsg) toast(L(replyMsg));", send)
        self.assertIn("toast(replyMsg ? L(replyMsg) : tr(\"操作失败\"));", send)
        self.assertIn("const merged = now ? raw + \"\\n\" + now : raw;", send)
        self.assertIn("const old = splitDraftGet(project, to);", send)
        # 成功分支不再出现旧的“清空输入框”逻辑（清空发生在请求发出前，且不再碰后续新字）
        ok_body = send[send.index("if (ok) {"):send.index("} else {", send.index("if (ok) {"))]
        self.assertNotIn("inp.value =", ok_body)

    def test_split_send_behavior_with_interleaved_requests(self):
        start = self.html.index("let splitOn = false")
        end = self.html.index("function initSplitPane()")
        block = self.html[start:end]
        js = r"""
const elements = {};
const input = {value: "", tagName: "TEXTAREA", listeners: {}, focused: false, focus() { this.focused = true; }, fitHeight() {},
  addEventListener(t, fn) { (this.listeners[t] = this.listeners[t] || []).push(fn); }};
const btn = {disabled: false};
const selEl = {innerHTML: "", value: "", dataset: {}, addEventListener() {}};
const screenEl = {textContent: "", scrollHeight: 0, scrollTop: 0, clientHeight: 0};
const metaEl = {textContent: ""};
const paneEl = {style: {}, addEventListener() {}};
const resizerEl = {style: {}, dataset: {}, addEventListener() {}};
const splitBtnEl = {setAttribute() {}, classList: {add() {}, remove() {}}};
Object.assign(elements, {splitInput: input, splitSendBtn: btn, splitSelect: selEl, splitScreen: screenEl,
  splitMeta: metaEl, splitPane: paneEl, splitResizer: resizerEl, splitBtn: splitBtnEl,
  centerBody: {getBoundingClientRect() { return {right: 600, width: 600}; }}});
function $(id) { return elements[id] || null; }
function tr(s) { return s; }
function esc(s) { return String(s); }
function disp(a) { return (a && (a.label || a.name)) || ""; }
function sortAgents(a) { return a || []; }
function L(s) { return String(s == null ? "" : s); }
const toasts = [];
function toast(m) { toasts.push(String(m)); }
let CUR_PROJECT = "p1", HOME_VIEW = false, S = {project: "p1", agents: [{name: "A"}, {name: "B"}, {name: "C"}]};
let sel = "main";
let pendingRes = null, reqCount = 0, lastReq = null;
async function actRes(d, opts) {
  reqCount++;
  lastReq = d;
  return await new Promise(res => { pendingRes = res; });
}
function fetchT() { return Promise.resolve({ok: false}); }
function learned(x) { return x; }
""" + block + r"""
(async () => {
  const out = {};
  // 1) 按 project+session 保存/恢复草稿
  splitOn = true; splitProject = "p1"; splitName = "A"; input.value = "A draft";
  setSplitName("B");
  out.switchEmptyB = input.value;
  input.value = "B draft"; splitDraftSet("p1", "B", input.value);
  setSplitName("A");
  out.restoreA = input.value;
  setSplitName("B");
  out.restoreB = input.value;
  splitProject = "p2"; splitName = "A"; input.value = "";
  loadSplitDraft();
  out.p2A = input.value;
  out.keysDiffer = splitDraftKey("p1", "A") !== splitDraftKey("p2", "A");
  splitProject = "p1"; SPLIT_DRAFTS.clear(); splitName = "A"; input.value = ""; splitSending = false; btn.disabled = false;

  // 2) 请求期间防连击（第二下不发请求），且 A 新打的字不被迟到成功清掉
  input.value = "A1";
  const p1 = sendSplit();
  out.disabledDuring = btn.disabled;
  input.value = "A2"; splitDraftSet("p1", "A", "A2");
  const second = await sendSplit();
  out.secondBlocked = second === false && reqCount === 1;
  pendingRes({ok: true, text: "ok"});
  out.p1Ok = await p1;
  out.btnAfter = btn.disabled;
  out.newTextKept = input.value;
  out.newDraftKept = splitDraftGet("p1", "A");
  out.request = lastReq;

  // 3) A 请求迟到成功，不覆盖切到 B 后新打的 B 草稿
  SPLIT_DRAFTS.clear(); splitName = "A"; input.value = "A1"; btn.disabled = false;
  const pa = sendSplit();
  setSplitName("B");
  input.value = "B1"; splitDraftSet("p1", "B", "B1");
  pendingRes({ok: true, text: "ok"});
  await pa;
  out.lateKeepsBInput = input.value;
  out.lateKeepsBDraft = splitDraftGet("p1", "B");
  out.lateADraft = splitDraftGet("p1", "A");

  // 4) 失败保留原稿：同目标时原稿 + 新打的字（含 textarea Shift+Enter 换行）；切到 B 时只恢复 A 草稿不碰 B
  SPLIT_DRAFTS.clear(); splitName = "A"; input.value = "orig"; btn.disabled = false;
  const pf1 = sendSplit();
  input.value = "new\nline2"; splitDraftSet("p1", "A", "new\nline2");
  pendingRes({ok: false, msg: "fail-msg", text: "fail-text"});
  await pf1;
  out.failSameInput = input.value;
  out.failSameDraft = splitDraftGet("p1", "A");
  out.failDisabled = btn.disabled;
  out.failToast = toasts[toasts.length - 1];
  toasts.length = 0;

  SPLIT_DRAFTS.clear(); splitName = "A"; input.value = "origA"; btn.disabled = false;
  const pf2 = sendSplit();
  setSplitName("B");
  input.value = "draftB"; splitDraftSet("p1", "B", "draftB");
  pendingRes({ok: false, text: "failed"});
  await pf2;
  out.failOtherInput = input.value;
  out.failOtherBDraft = splitDraftGet("p1", "B");
  out.failRestoredA = splitDraftGet("p1", "A");

  // 5) 关闭再切回可恢复草稿
  SPLIT_DRAFTS.clear(); splitName = "A"; input.value = "keep me"; saveSplitDraft();
  closeSplitPane();
  splitOn = true; splitProject = "p1"; splitName = "B";
  setSplitName("A");
  out.reopenRestored = input.value;

  // 6) 成功提示优先读 actRes 的 msg 字段（回退 r.text）
  SPLIT_DRAFTS.clear(); splitName = "A"; input.value = "msgtest"; btn.disabled = false; toasts.length = 0;
  const pm = sendSplit();
  pendingRes({ok: true, msg: "server-msg", text: "fallback-text"});
  await pm;
  out.successToast = toasts[toasts.length - 1];
  SPLIT_DRAFTS.clear(); splitName = "A"; input.value = "msgfallback"; btn.disabled = false; toasts.length = 0;
  const pm2 = sendSplit();
  pendingRes({ok: true, text: "text-only"});
  await pm2;
  out.successToastFallback = toasts[toasts.length - 1];

  console.log(JSON.stringify(out));
})().catch(e => { console.error(e); process.exit(1); });
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        out = json.loads(r.stdout.strip())
        self.assertEqual(out["switchEmptyB"], "")
        self.assertEqual(out["restoreA"], "A draft")
        self.assertEqual(out["restoreB"], "B draft")
        self.assertEqual(out["p2A"], "")
        self.assertTrue(out["keysDiffer"])
        self.assertTrue(out["disabledDuring"])
        self.assertTrue(out["secondBlocked"])
        self.assertTrue(out["p1Ok"])
        self.assertFalse(out["btnAfter"])
        self.assertEqual(out["newTextKept"], "A2")
        self.assertEqual(out["newDraftKept"], "A2")
        self.assertEqual(out["request"], {"act": "send", "project": "p1", "name": "A", "text": "A1"})
        self.assertEqual(out["lateKeepsBInput"], "B1")
        self.assertEqual(out["lateKeepsBDraft"], "B1")
        self.assertEqual(out["lateADraft"], "")
        self.assertEqual(out["failSameInput"], "orig\nnew\nline2")
        self.assertEqual(out["failSameDraft"], "orig\nnew\nline2")
        self.assertIn("\n", out["failSameInput"])
        self.assertFalse(out["failDisabled"])
        self.assertEqual(out["failToast"], "fail-msg")
        self.assertEqual(out["failOtherInput"], "draftB")
        self.assertEqual(out["failOtherBDraft"], "draftB")
        self.assertEqual(out["failRestoredA"], "origA")
        self.assertEqual(out["reopenRestored"], "keep me")
        self.assertEqual(out["successToast"], "server-msg")
        self.assertEqual(out["successToastFallback"], "text-only")


if __name__ == "__main__":
    unittest.main()
