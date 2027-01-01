"""v2.7.3 页内确认框：THub.app/原生 WebView 不再依赖 window.confirm()，右键停止/删除走 uiConfirm。"""
import json
import re
import subprocess
import unittest
from pathlib import Path

import util
from test_v240_ui_budget import MAX_HTML_LINES, MAX_STYLE_BYTES

ROOT = util.ROOT
HTML = (ROOT / "ui.html").read_text(encoding="utf-8")
CSS = re.search(r"<style\b[^>]*>(.*?)</style>", HTML, flags=re.S | re.I).group(1)


def _between(start, end, text=HTML):
    i = text.index(start)
    j = text.index(end, i + len(start))
    return text[i:j]


class InPageConfirmTest(unittest.TestCase):
    def test_dialog_markup_and_danger_style(self):
        dlg = _between('<dialog id="dConfirm"', "</dialog>")
        self.assertIn('id="dConfirmTitle"', dlg)
        self.assertIn('id="dConfirmMsg"', dlg)
        self.assertIn('id="dConfirmCancel"', dlg)
        self.assertIn('id="dConfirmOk"', dlg)
        # Esc / 遮罩 / 关闭事件都返回 false
        self.assertIn('oncancel="event.preventDefault();confirmFinish(false)"', dlg)
        self.assertIn('onclick="if(event.target===this)confirmFinish(false)"', dlg)
        self.assertIn('onclose="confirmFinish(false,true)"', dlg)
        self.assertIn('onclick="confirmFinish(true)"', dlg)
        self.assertIn('onclick="confirmFinish(false)"', dlg)
        self.assertIn("confirm-danger", CSS)
        self.assertIn("var(--state-danger)", CSS[CSS.index("#dConfirm .confirm-danger"):])
        # 既有 DOM ID 与 PURE 标记保留
        for id_ in ("dConfirm", "dConfirmOk", "dConfirmCancel", "dLabel", "agentMenu", "tabs", "sidebar",
                    "wbInspector", "drawer", "dTask", "dModel"):
            self.assertIn(f'id="{id_}"', HTML, id_)
        self.assertEqual(HTML.count("// PURE-BEGIN"), 1)
        self.assertEqual(HTML.count("// PURE-END"), 1)

    def test_stop_and_delete_use_ui_confirm_twice_and_no_native_confirm(self):
        block = _between("async function stopAgentFromMenu()", "function openLabel(name)")
        self.assertNotIn("window.confirm", block)
        self.assertIsNone(re.search(r"(?<![\w.])confirm\s*\(", block), "停止/删除不应再调用原生 confirm()")
        # stop 走一次 uiConfirm
        stop = _between("async function stopAgentFromMenu()", "async function deleteAgentFromMenu()")
        self.assertIn("await uiConfirm(tr(\"停止 {}？对话已存盘，之后点恢复可接上\", n)", stop)
        self.assertIn('title: tr("停止")', stop)
        self.assertIn('okText: tr("停止")', stop)
        self.assertIn("danger: true", stop)
        # delete 保持两次确认，且显示名 + 底层 ID
        delete = _between("async function deleteAgentFromMenu()", "function openLabel(name)")
        self.assertEqual(delete.count("await uiConfirm("), 2)
        self.assertIn("删除会话：显示名「{}」 · 会话 ID「{}」？", delete)
        self.assertIn("再次确认：删除显示名「{}」（会话 ID「{}」）？将先停止会话，再移除登记并归档相关消息，不可恢复。", delete)
        self.assertIn("const shown = a.label || n;", delete)
        self.assertIn('title: tr("删除")', delete)
        self.assertIn('okText: tr("删除")', delete)
        self.assertIn("danger: true", delete)
        self.assertIn("session_delete", delete)

    def test_ui_confirm_runtime_true_false_escape_backdrop_and_focus(self):
        block = _between("let confirmResolve = null;", "function openAgentMenu(x, y, name)")
        js = r"""
function tr(s) { return s; }
const els = {};
function mk(id) {
  return els[id] = {id, textContent: "", className: "", style: {}, open: false, attrs: {}, focusCount: 0,
    showModal() { if (this.open) throw new Error("already open"); this.open = true; shown++; },
    close() { this.open = false; closed++; },
    setAttribute(k, v) { this.attrs[k] = String(v); },
    focus() { this.focusCount++; }};
}
["dConfirm", "dConfirmTitle", "dConfirmMsg", "dConfirmOk", "dConfirmCancel"].forEach(mk);
function $(id) { return els[id] || null; }
let shown = 0, closed = 0, nativeConfirms = 0;
function confirm(m) { nativeConfirms++; return true; }
""" + block + r"""
(async () => {
  const out = {};
  const p1 = uiConfirm("删除会话？", {title: "删除", okText: "删除", danger: true});
  out.open = {shown, closed, open: els.dConfirm.open, title: els.dConfirmTitle.textContent,
    titleDisplay: els.dConfirmTitle.style.display, msg: els.dConfirmMsg.textContent,
    okText: els.dConfirmOk.textContent, okClass: els.dConfirmOk.className,
    cancelText: els.dConfirmCancel.textContent, focus: els.dConfirmCancel.focusCount};
  confirmFinish(true);
  out.okResult = await p1;
  out.afterOk = {open: els.dConfirm.open, closed};

  const p2 = uiConfirm("要继续吗？");
  out.defaults = {okText: els.dConfirmOk.textContent, okClass: els.dConfirmOk.className,
    titleDisplay: els.dConfirmTitle.style.display, msg: els.dConfirmMsg.textContent};
  confirmFinish(false);
  out.cancelResult = await p2;

  // Esc / 遮罩由 dialog 内联事件调用 confirmFinish(false)
  const p3 = uiConfirm("Esc 取消");
  confirmFinish(false);
  out.escResult = await p3;

  // 连续调用：前一个自动 false，后一个等用户决定
  const p4 = uiConfirm("第一个");
  const p5 = uiConfirm("第二个");
  out.first = await p4;
  out.secondMsg = els.dConfirmMsg.textContent;
  confirmFinish(true);
  out.second = await p5;
  out.nativeConfirms = nativeConfirms;
  out.shown = shown;
  console.log(JSON.stringify(out));
})().catch(e => { console.error(e); process.exit(1); });
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = json.loads(r.stdout.strip().splitlines()[-1])
        op = o["open"]
        self.assertTrue(op["open"])
        self.assertEqual((op["shown"], op["closed"]), (1, 0))
        self.assertEqual(op["title"], "删除")
        self.assertEqual(op["titleDisplay"], "")
        self.assertEqual(op["msg"], "删除会话？")
        self.assertEqual(op["okText"], "删除")
        self.assertEqual(op["okClass"], "confirm-danger")
        self.assertEqual(op["cancelText"], "取消")
        self.assertEqual(op["focus"], 1, "危险确认默认聚焦取消")
        self.assertTrue(o["okResult"])
        self.assertEqual(o["afterOk"], {"open": False, "closed": 1})
        self.assertEqual(o["defaults"]["okText"], "OK")
        self.assertEqual(o["defaults"]["okClass"], "primary")
        self.assertEqual(o["defaults"]["titleDisplay"], "none")
        self.assertEqual(o["defaults"]["msg"], "要继续吗？")
        self.assertFalse(o["cancelResult"])
        self.assertFalse(o["escResult"])
        self.assertFalse(o["first"])
        self.assertEqual(o["secondMsg"], "第二个")
        self.assertTrue(o["second"])
        self.assertEqual(o["nativeConfirms"], 0, "页内 dialog 存在时绝不调用原生 confirm")

    def test_menu_stop_delete_call_ui_confirm_with_danger_options(self):
        block = _between("async function stopAgentFromMenu()", "function openLabel(name)")
        js = r"""
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
function toast(m) { toasts.push(String(m)); }
const toasts = [];
const els = {agentMenu: {style: {}}};
function $(id) { return els[id] || null; }
function closeAgentMenu() {}
let currentProj = "p1";
function currentProjectName() { return currentProj; }
function stateProject() { return currentProj; }
let S = {project: "p1", agents: [{name: "worker", label: "工人"}]};
let sel = "worker";
const store = {sel: "worker"};
globalThis.localStorage = {removeItem(k) { delete store[k]; }, getItem(k) { return store[k] || null; }};
let nativeConfirms = 0;
function confirm(m) { nativeConfirms++; return false; }
const calls = [], acts = [];
let q = [];
async function uiConfirm(msg, opts) { calls.push({msg: String(msg), opts: opts || {}}); return q.length ? q.shift() : true; }
async function actRes(d, opts) { acts.push(Object.assign({}, d)); return {httpOk: true, ok: true, msg: "done"}; }
function refresh() {} function loadPending() {} function loadSidebar() {}
let ptyStopped = 0, ptyTarget = {name: "worker", home: false};
function ptyStop() { ptyStopped++; }
let agentMenuTarget = "worker", agentMenuProject = "p1";
""" + block + r"""
(async () => {
  const out = {};
  calls.length = 0; acts.length = 0; q = [false];
  await stopAgentFromMenu();
  out.stopCancel = {calls: calls.slice(), acts: acts.slice()};
  calls.length = 0; q = [true];
  await stopAgentFromMenu();
  out.stopOk = {calls: calls.slice(), acts: acts.slice()};

  calls.length = 0; acts.length = 0; q = [true, false];
  await deleteAgentFromMenu();
  out.delSecondCancel = {calls: calls.slice(), acts: acts.slice()};
  calls.length = 0; acts.length = 0; q = [true, true];
  await deleteAgentFromMenu();
  out.delOk = {calls: calls.slice(), acts: acts.slice(), sel, store, ptyStopped};
  out.nativeConfirms = nativeConfirms;
  console.log(JSON.stringify(out));
})().catch(e => { console.error(e); process.exit(1); });
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(o["nativeConfirms"], 0)
        sc = o["stopCancel"]
        self.assertEqual(len(sc["calls"]), 1)
        self.assertEqual(sc["calls"][0]["msg"], "停止 worker？对话已存盘，之后点恢复可接上")
        self.assertEqual(sc["calls"][0]["opts"], {"title": "停止", "okText": "停止", "danger": True})
        self.assertEqual(sc["acts"], [])
        so = o["stopOk"]
        self.assertEqual(so["acts"], [{"act": "stop", "project": "p1", "name": "worker"}])
        dc = o["delSecondCancel"]
        self.assertEqual(len(dc["calls"]), 2)
        self.assertIn("工人", dc["calls"][0]["msg"])
        self.assertIn("worker", dc["calls"][0]["msg"])
        self.assertIn("工人", dc["calls"][1]["msg"])
        self.assertIn("worker", dc["calls"][1]["msg"])
        for c in dc["calls"]:
            self.assertEqual(c["opts"], {"title": "删除", "okText": "删除", "danger": True})
        self.assertEqual(dc["acts"], [])
        do = o["delOk"]
        self.assertEqual(len(do["calls"]), 2)
        self.assertEqual(do["acts"], [{"act": "session_delete", "project": "p1", "name": "worker"}])
        self.assertIsNone(do["sel"])
        self.assertNotIn("sel", do["store"])
        self.assertEqual(do["ptyStopped"], 1)

    def test_budget_guard(self):
        self.assertEqual(CSS.count("{"), CSS.count("}"))
        self.assertLessEqual(len(CSS.encode("utf-8")), MAX_STYLE_BYTES, "内联样式超预算")
        self.assertLessEqual(HTML.count("\n") + 1, MAX_HTML_LINES, "ui.html 行数超预算")


if __name__ == "__main__":
    unittest.main()
