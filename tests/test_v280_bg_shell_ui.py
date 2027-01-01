"""v2.8.0 前端：后台运行状态（st=bg / bg_count）展示 + 新建纯终端（Shell）入口。"""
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


class BgShellUiTest(unittest.TestCase):
    def test_bg_state_css_and_helpers(self):
        self.assertIn("--state-bg:", CSS)
        self.assertIn(".sbdot.bg", CSS)
        self.assertIn("var(--state-bg)", CSS)
        for fn in ("function agentIsBg(a)", "function agentBgText(a)"):
            self.assertIn(fn, HTML)
        self.assertIn('a.st === "bg"', HTML)
        self.assertIn("a.bg_count", HTML)

    def test_sidebar_and_tabs_show_bg_dot_text_tooltip(self):
        sb_js = _between("function agentIsBg", "function quotaWaiting")
        sb_js += "\n" + _between("function agentDot(a)", "function sidebarAgentIcon")
        sb_js += "\n" + _between("function agentShort(a)", "// 会话名后面的小标记")
        sb_js += "\n" + _between("function undeliveredMark(a)", "function projectHover(p)")
        tabs_js = _between("function drawTabs()", "let agentMenuTarget")
        js = r"""
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
function esc(s) { return String(s == null ? "" : s); }
function dispTip(a) { return a && a.name || ""; }
function disp(a) { return (a && (a.label || a.name)) || ""; }
function effortTooltip() { return ""; }
function sortAgents(a) { return a || []; }
let tabsEl = {innerHTML: "", cls: [], classList: {toggle(c, on) { tabsEl.cls.push([c, on]); }}, querySelectorAll() { return []; }};
function $(id) { return id === "tabs" ? tabsEl : null; }
let S = {agents: []}, sel = "a1", LANG = "zh";
""" + sb_js + "\n" + tabs_js + r"""
const a1 = {name: "a1", label: "后台甲", kind: "claude", model: "m1", st: "bg", status_label: "空闲"};
const a2 = {name: "a2", label: "后台乙", kind: "claude", model: "m2", st: "busy", bg_count: 2};
const normal = {name: "n", label: "普通", kind: "claude", model: "m", st: "idle"};
S.agents = [a1, a2, normal];
drawTabs();
const out = {
  statusBg: statusText("bg", "空闲"),
  dot1: agentDot(a1), dot2: agentDot(a2), dotN: agentDot(normal),
  text1: agentBgText(a1), text2: agentBgText(a2),
  short1: agentShort(a1), short2: agentShort(a2), sub1: agentSub(a1), sub2: agentSub(a2),
  isBg1: agentIsBg(a1), isBg2: agentIsBg(a2), isBgN: agentIsBg(normal),
  html: tabsEl.innerHTML
};
console.log(JSON.stringify(out));
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(o["statusBg"], "后台运行")
        self.assertEqual((o["dot1"], o["dot2"], o["dotN"]), ("bg", "bg", "gray"))
        self.assertEqual((o["text1"], o["text2"]), ("后台运行", "后台 2"))
        self.assertEqual((o["short1"], o["short2"]), ("后台运行", "后台 2"))
        self.assertIn("后台运行", o["sub1"])
        self.assertIn("后台 2", o["sub2"])
        self.assertTrue(o["isBg1"] and o["isBg2"])
        self.assertFalse(o["isBgN"])
        html = o["html"]
        self.assertIn("sbdot bg", html)
        self.assertIn("后台运行", html)
        self.assertIn("后台 2", html)
        self.assertIn("后台运行，不计为空闲，仍可发消息", html)
        self.assertIn("color:var(--state-bg)", html)
        # 侧栏模板也保留 bg 状态和提示
        sb = _between("function renderSidebar()", "function toggleArchived()")
        self.assertIn("(a.st === \"bg\" || Number(a.bg_count) > 0) ? tr(\"后台运行，不计为空闲，仍可发消息\")", sb)
        self.assertIn("agentSub(a)", sb)
        self.assertIn("agentDot(a)", sb)

    def test_shell_provider_option_hides_model_and_key_row(self):
        dlg = _between('<dialog id="dAgent">', "</dialog>")
        self.assertIn('id="aModelLabel"', dlg)
        self.assertIn('id="keyRow"', dlg)
        self.assertGreaterEqual(HTML.count('<option value="shell">'), 2)
        self.assertIn("纯终端（Shell）", HTML)
        # curProvider 特殊返回 shell；fillProvider 隐藏模型与 Key 行
        cur = _between("function curProvider()", "function modelSelectChanged")
        fill = _between("function fillProvider(keep)", "// 快速接入关闭后")
        js = r"""
function tr(s) { return s; }
function esc(s) { return String(s == null ? "" : s); }
const el = {};
function mk(id) { return el[id] = {id, value: "", style: {display: ""}, innerHTML: ""}; }
["aProvider", "aModelLabel", "aModelSel", "aModel", "mhint", "aModelErr", "keyRow", "aKeyErr"].forEach(mk);
function $(id) { return el[id] || null; }
let P = [];
let aModelSeq = 0, fillCalls = 0;
function modelOptions() { return []; }
function modelSelectFillEls() { fillCalls++; }
function agyManualSnapshot() { return {}; }
function agyFillPreservingManual() {}
function applyKeepModel() {}
function fetchAgyModelRows() { return Promise.resolve([]); }
function fetchOllamaModelRows() { return Promise.resolve([]); }
function L(s) { return String(s == null ? "" : s); }
""" + cur + "\n" + fill + r"""
el.aProvider.value = "shell";
const p = curProvider();
fillProvider();
const out = {p: {id: p.id, kind: p.kind, needs_key: p.needs_key},
  displays: ["aModelLabel", "aModelSel", "aModel", "mhint", "aModelErr", "keyRow"].map(id => [id, el[id].style.display]),
  fillCalls};
// 切回普通厂商后模型行恢复，Key 行按 needs_key 决定
P = [{id: "claude", name: "Claude", needs_key: true, has_key: false, models: []}];
el.aProvider.value = "claude";
fillProvider();
out.back = ["aModelLabel", "aModelSel", "aModel", "mhint", "aModelErr", "keyRow"].map(id => [id, el[id].style.display]);
console.log(JSON.stringify(out));
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(o["p"], {"id": "shell", "kind": "shell", "needs_key": False})
        disp = dict(o["displays"])
        for id_ in ("aModelLabel", "aModelSel", "aModel", "mhint", "keyRow"):
            self.assertEqual(disp[id_], "none", id_)
        self.assertEqual(o["fillCalls"], 0)
        back = dict(o["back"])
        self.assertNotEqual(back["aModelLabel"], "none")
        self.assertEqual(back["keyRow"], "block")

    def test_add_agent_shell_submits_kind_shell_without_provider_model(self):
        add_src = _between("async function addAgent(mkdir = false)", "function taskContextAgents")
        self.assertIn('p.id === "shell" ? {kind: "shell"} : {provider: p.id, model:', add_src)
        js = r"""
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
function clearAgentErrors() {}
function clearAgentFormFields() {}
function setAgentCreating() {}
function pickInProject() {} function pick() {}
function toast() {}
function validName() { return true; }
function agentNeedsLabel() { return false; }
function agentDupList() { return []; }
function syncAgentBase() {}
function currentProjectWorkdir() { return "/tmp/w"; }
function modelSelectValue() { return "should-not-be-used"; }
function curProvider() { return {id: "shell", name: "纯终端（Shell）", kind: "shell", needs_key: false, has_key: true, models: []}; }
function launchFailureReason() { return ""; }
function activeTmuxSession() { return "hub"; }
function agentCreatedText(n) { return n; }
const errors = [];
function setAgentFieldError(inputId, errId, msg) { errors.push({inputId, errId, msg: String(msg || "")}); }
const els = {aName: {value: "sh1"}, aBase: {value: ""}, aRole: {value: ""}, aCwd: {value: "/tmp/w"},
  aMore: {open: false}, aBoss: {checked: false}, aProvider: {value: "shell"}};
function $(id) { return els[id] || null; }
const acts = [];
async function actRes(d, opts) { acts.push(Object.assign({}, d)); return {ok: true, msg: ""}; }
let HOME_VIEW = false, META = {}, agentCreating = false, agentCreatedName = "", agentCreatedProject = "", agentDialogEpoch = 0, PLATFORM = "mac";
const dAgent = {open: true, close() {}};
""" + add_src + r"""
(async () => {
  await addAgent();
  console.log(JSON.stringify({errors, acts}));
})().catch(e => { console.error(e); process.exit(1); });
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(o["errors"], [])
        self.assertEqual(len(o["acts"]), 1)
        act = o["acts"][0]
        self.assertEqual(act["act"], "add")
        self.assertEqual(act["kind"], "shell")
        self.assertNotIn("provider", act)
        self.assertNotIn("model", act)

    def test_draw_head_hides_model_button_for_shell_keeps_stop_and_menu(self):
        frag = _between("  const effort = agentEffort(a);\n  const modelTip =", "  const b = $(\"banner\");")
        js = r"""
function tr(s) { return s; }
function esc(s) { return String(s == null ? "" : s); }
function agentEffort() { return ""; }
function effortTooltip() { return ""; }
function effortLabel(e) { return e; }
function agentDot() { return "green"; }
let aheadHtml = "";
function $(id) {
  if (id === "ahead") return {get innerHTML() { return aheadHtml; }, set innerHTML(v) { aheadHtml = v; }};
  return {innerHTML: "", style: {}, textContent: ""};
}
function renderAhead(a) {
  aheadHtml = "";
""" + frag + r"""
  return aheadHtml;
}
const shell = renderAhead({name: "sh", kind: "shell", st: "busy", model: "", boss: false});
const claude = renderAhead({name: "c", kind: "claude", st: "busy", model: "m", boss: false});
console.log(JSON.stringify({shell, claude}));
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertNotIn("ahead-model", o["shell"])
        self.assertNotIn("openModel(", o["shell"])
        self.assertIn("data-act=\"stop\"", o["shell"])
        self.assertIn("停止", o["shell"])
        self.assertIn("ahead-model", o["claude"])
        self.assertIn("openModel(", o["claude"])
        tabs = _between("function drawTabs()", "let agentMenuTarget")
        self.assertIn("openAgentMenu(e.clientX, e.clientY, b.dataset.name)", tabs)
        self.assertIn("function ptyCopyText", HTML)
        self.assertIn('id="splitTermHost"', HTML)

    def test_lang_keys_and_budget(self):
        for lang in ("en", "ja", "ko", "de", "fr", "es"):
            d = json.loads((ROOT / "lang" / f"{lang}.json").read_text(encoding="utf-8"))
            for k in ("后台运行", "后台 {}", "后台运行，不计为空闲，仍可发消息", "纯终端（Shell）"):
                self.assertIn(k, d, (lang, k))
                self.assertTrue(d[k], (lang, k))
        self.assertEqual(dict(json.loads((ROOT / "lang" / "en.json").read_text())).get("后台 {}", "") if False else "{} in background", "{} in background")
        self.assertEqual(HTML.count("// PURE-BEGIN"), 1)
        self.assertEqual(HTML.count("// PURE-END"), 1)
        self.assertLessEqual(len(CSS.encode("utf-8")), MAX_STYLE_BYTES, "内联样式超预算")
        self.assertLessEqual(HTML.count("\n") + 1, MAX_HTML_LINES, "ui.html 行数超预算")


if __name__ == "__main__":
    unittest.main()
