"""v2.6.0 引擎轻量 UI 入口：检查器任务标签/按需 CI、新建/抽屉工作区与依赖、设置自动化折叠块。"""
import json
import subprocess
import unittest
from pathlib import Path

import util

ROOT = util.ROOT
HTML = (ROOT / "ui.html").read_text(encoding="utf-8")


class EnginesUiTest(unittest.TestCase):
    def test_static_markup_no_polling_and_fields(self):
        task_dlg = HTML[HTML.index('<dialog id="dTask">'):HTML.index('</dialog>', HTML.index('<dialog id="dTask">'))]
        self.assertIn('id="tWorkspace"', task_dlg)
        self.assertIn('name="workspace_mode"', task_dlg)
        self.assertIn('id="tDepends"', task_dlg)
        self.assertIn('name="depends_on"', task_dlg)
        for opt in ("default", "worktree", "shared", "readonly"):
            self.assertIn(f'value="{opt}"', task_dlg)
        self.assertIn("工作区模式", task_dlg)
        self.assertIn("前置依赖 ID", task_dlg)
        drawer = HTML[HTML.index('<aside id="drawer">'):HTML.index('</aside>', HTML.index('<aside id="drawer">'))]
        self.assertIn('id="cWorkspace"', drawer)
        self.assertIn('id="cDepends"', drawer)
        self.assertIn("工作区模式", drawer)
        self.assertIn("前置依赖 ID", drawer)
        self.assertIn('onclick="cardSaveMeta()"', drawer)
        dset = HTML[HTML.index('<dialog id="dSettings">'):HTML.index('</dialog>', HTML.index('<dialog id="dSettings">'))]
        self.assertIn('<details id="setAutomation" ontoggle="if(this.open) loadEngineStatus()">', dset)
        self.assertIn("<summary>自动化</summary>", dset)
        self.assertIn('id="autoRefreshBtn"', dset)
        self.assertIn('onclick="loadEngineStatus()"', dset)
        self.assertIn('id="autoEngines"', dset)
        self.assertIn('id="autoSched"', dset)
        open_settings = HTML[HTML.index("async function openSettings()"):HTML.index("async function saveConfig()")]
        self.assertIn('if (au) au.open = false;', open_settings)
        self.assertNotIn("loadEngineStatus(", open_settings)
        wb_block = HTML[HTML.index("// ---------- v2.2.0 B3 三栏工作台"):HTML.index("let cmdPaletteOpen = false", HTML.index("// ---------- v2.2.0 B3 三栏工作台"))]
        eng_block = HTML[HTML.index("let ENGINES_STATUS = null"):HTML.index("async function loadSettings(my)")]
        for blk in (wb_block, eng_block):
            self.assertNotIn("setInterval", blk)
        self.assertNotIn("setTimeout", eng_block)
        # 工作台不用轮询；只允许文件树筛选防抖和切项目后一次性加载两处 setTimeout
        self.assertEqual(wb_block.count("setTimeout("), 2)
        self.assertIn('wbTreeTimer = setTimeout(() => { wbTreeEnsureLoaded("", true); wbRender(); }, 180);', wb_block)
        self.assertIn('setTimeout(() => wbTreeEnsureLoaded(""), 0);', wb_block)
        add_task = HTML[HTML.index("async function addTask()"):HTML.index("function openCard(", HTML.index("async function addTask()"))]
        self.assertIn("workspace_mode: workspaceMode, depends_on: dependsOn", add_task)
        self.assertIn("wbParseDepsInput", add_task)
        self.assertIn("function cardSaveMeta()", HTML)
        self.assertIn("task_update", HTML)
        for id_ in ("wbInspector", "dTask", "drawer", "dSettings", "splitInput", "splitPane"):
            self.assertRegex(HTML, r'\bid="' + id_ + r'"')
        self.assertEqual(HTML.count("// PURE-BEGIN"), 1)
        self.assertEqual(HTML.count("// PURE-END"), 1)

    def test_inspector_task_tags_and_on_demand_ci(self):
        wb_block = HTML[HTML.index("// ---------- v2.2.0 B3 三栏工作台"):HTML.index("let cmdPaletteOpen = false", HTML.index("// ---------- v2.2.0 B3 三栏工作台"))]
        rv_block = HTML[HTML.index("function rvStripAb"):HTML.index("function rvTreeHtml")]
        js = r"""
function escRaw(s) { return String(s == null ? "" : s).replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c])); }
function L(s) { return String(s == null ? "" : s); }
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
function esc(s) { return escRaw(L(String(s == null ? "" : s))); }
function dispOwner(name) { return name || ""; }
function pcTaskCurrentRound(t) { for (const k of ["delivery_round","snapshot_gen","round"]) { const n=Number(t&&t[k]); if (n>0) return n; } return 1; }
const toasts = [];
function toast(m) { toasts.push(String(m)); }
const els = {};
function mkEl(id) {
  const classes = new Set();
  return els[id] = {id, innerHTML: "", textContent: "", style: {}, dataset: {}, attrs: {}, scrollTop: 0,
    classList: {toggle(c, on) { if (on) classes.add(c); else classes.delete(c); }, add(c) { classes.add(c); }, remove(c) { classes.delete(c); }, contains(c) { return classes.has(c); }},
    setAttribute(k, v) { this.attrs[k] = String(v); }, getAttribute(k) { return this.attrs[k]; }};
}
const tabs = ["tasks","files","diff"].map(t => { const e = mkEl("tab-"+t); e.dataset.wbtab = t; return e; });
const bodyEl = mkEl("wbInspectorBody"), panelEl = mkEl("wbInspector"), btnEl = mkEl("wbInspectorBtn"), countEl = mkEl("wbTaskCount");
const bodyClasses = new Set();
globalThis.document = {body: {classList: {toggle(c, on) { if (on) bodyClasses.add(c); else bodyClasses.delete(c); }, contains(c) { return bodyClasses.has(c); }}},
  querySelectorAll(sel) { return sel.includes(".wbtab") ? tabs : []; }};
globalThis.window = {innerWidth: 1280};
const $ = id => els[id] || null;
let HOME_VIEW = false, META = {project: "p1"}, CUR_PROJECT = "p1", HQ_STATE = null, splitOn = false;
let S = {project: "p1", agents: [{name: "w", label: "工人"}], tasks: [
  {id: 1, title: "引擎任务", owner: "w", status: "进行中", workspace_mode: "worktree",
   depends_on: [12, "#15", "12"], pr: 42},
  {id: 2, title: "普通任务", owner: "w", status: "待办", depends_on: "a, b", pr_url: "https://github.com/o/r/pull/7"},
  {id: 3, title: "无 PR", owner: "w", status: "待办"}
]};
const requests = [], pending = [];
function fetchJSON(url) { requests.push(url); return new Promise(resolve => pending.push({url, resolve})); }
async function flush() { await new Promise(r => setTimeout(r, 0)); }
""" + rv_block + "\n" + wb_block + r"""
(async () => {
  const out = {};
  out.pure = {
    ws: [wbWorkspaceValue("worktree"), wbWorkspaceValue("READONLY"), wbWorkspaceValue("weird"), wbWorkspaceValue("")],
    deps: wbParseDepsInput("12, #15; 12\n16，17"),
    taskDeps: wbTaskDeps({depends_on: ["#3", 4, "3", ""]}),
    pr: [wbTaskPr({pr_number: "#42"}), wbTaskPr({pr_url: "https://github.com/o/r/pull/7"}), wbTaskPr({pr: {number: 9}}), wbTaskPr({})]
  };
  toggleWorkbenchInspector(true);
  out.tasksHtml = bodyEl.innerHTML;
  out.requestsBeforeClick = requests.slice();
  out.hasWsTag = bodyEl.innerHTML.includes('data-wb-tag="workspace_mode"') && bodyEl.innerHTML.includes(">worktree<");
  out.hasDepTags = bodyEl.innerHTML.includes('data-wb-tag="depends_on"') && bodyEl.innerHTML.includes(">#12<") && bodyEl.innerHTML.includes(">#15<");
  out.hasCiBtn = bodyEl.innerHTML.includes('data-wb-ci-task="1"') && bodyEl.innerHTML.includes("CI 状态");
  const p = wbCheckTaskCi("1");
  out.ciReq = requests.slice();
  out.ciLoading = bodyEl.innerHTML.includes("查询中…");
  pending.shift().resolve({ok: true, data: {ok: true, ci_status: "failed", checks: {total: 3, passed: 1, failed: 1, running: 1, failure_summary: "unit failed"}}});
  await p;
  out.ciHtml = bodyEl.innerHTML;
  out.requestsAfterCi = requests.length;
  const p2 = wbCheckTaskCi("2");
  out.ciReq2 = requests[requests.length - 1];
  pending.shift().resolve({ok: true, data: {ok: true, pr: {number: 7}, checks: {status: "passed", total: 2, passed: 2}}});
  await p2;
  out.ciHtml2 = bodyEl.innerHTML;
  await wbCheckTaskCi("3");
  out.noPrRequests = requests.length;
  out.noPrToasts = toasts.slice();
  out.tasksHtml2 = bodyEl.innerHTML;
  console.log(JSON.stringify(out));
})().catch(e => { console.error(e); process.exit(1); });
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(o["pure"]["ws"], ["worktree", "readonly", "default", "default"])
        self.assertEqual(o["pure"]["deps"], ["12", "15", "16", "17"])
        self.assertEqual(o["pure"]["taskDeps"], ["3", "4"])
        self.assertEqual(o["pure"]["pr"], [42, 7, 9, 0])
        self.assertEqual(o["requestsBeforeClick"], [])
        self.assertTrue(o["hasWsTag"])
        self.assertTrue(o["hasDepTags"])
        self.assertTrue(o["hasCiBtn"])
        self.assertEqual(o["ciReq"], ["/api/task_ci?project=p1&pr=42"])
        self.assertTrue(o["ciLoading"])
        self.assertIn('data-wb-ci-result="1"', o["ciHtml"])
        self.assertIn('data-wb-ci-status="failed"', o["ciHtml"])
        self.assertIn("failed", o["ciHtml"])
        self.assertIn("unit failed", o["ciHtml"])
        self.assertEqual(o["requestsAfterCi"], 1)
        self.assertEqual(o["ciReq2"], "/api/task_ci?project=p1&pr=7")
        self.assertIn('data-wb-ci-status="passed"', o["ciHtml2"])
        self.assertIn("2/2", o["ciHtml2"])
        self.assertIn(">#a<", o["tasksHtml2"])
        self.assertIn(">#b<", o["tasksHtml2"])
        self.assertEqual(o["noPrRequests"], 2)
        self.assertIn("缺少 PR 编号", o["noPrToasts"])

    def test_settings_automation_status_and_sched_toggle(self):
        block = HTML[HTML.index("let ENGINES_STATUS = null"):HTML.index("async function loadSettings(my)")]
        js = r"""
function escRaw(s) { return String(s == null ? "" : s).replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c])); }
function L(s) { return String(s == null ? "" : s); }
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
function esc(s) { return escRaw(L(String(s == null ? "" : s))); }
const toasts = [];
function toast(m) { toasts.push(String(m)); }
const els = {};
function mk(id) { return els[id] = {id, innerHTML: "", textContent: "", style: {}, dataset: {}, attrs: {},
  setAttribute(k, v) { this.attrs[k] = String(v); }}; }
["autoStatus","autoEngines","autoSched","autoErr"].forEach(mk);
function $(id) { return els[id] || null; }
let META = {project: "p1"};
function currentProjectName() { return "p1"; }
const fetchCalls = [];
let pendingFetch = null;
function fetchJSON(url) { fetchCalls.push(url); return new Promise(resolve => { pendingFetch = {url, resolve}; }); }
const actCalls = [];
async function actRes(d, opts) { actCalls.push(d); return {httpOk: true, ok: true, msg: ""}; }
""" + block + r"""
const STATUS = {ok: true, project: "p1", engines: {
  worktree: {available: true, summary: "git worktree ready"},
  deps: {available: true, summary: "DAG ok"},
  ci: {available: false, reason: "gh missing"},
  sched: {available: true, summary: "cron ready", paused_state: {global: false, rules: ["d1"]}, rules: [
    {id: "d1", kind: "daily_digest", target: "project:p1", action: "notify"},
    {id: "f1", kind: "failure_alert", target: "session:w1", action: "notify"}
  ]}
}};
(async () => {
  const out = {};
  const p = loadEngineStatus();
  out.statusLoading = els.autoStatus.textContent;
  pendingFetch.resolve({ok: true, data: STATUS});
  await p;
  out.fetchCalls = fetchCalls.slice();
  out.enginesHtml = els.autoEngines.innerHTML;
  out.schedHtml = els.autoSched.innerHTML;
  out.err = els.autoErr.textContent;
  // 规则 d1 初始暂停 -> 点击恢复（paused:false + rule_id）
  await schedToggle("d1", false);
  out.act1 = actCalls[0];
  out.schedAfterRule = els.autoSched.innerHTML;
  // 全局暂停（paused:true，不带 rule_id）
  await schedToggle("global", true);
  out.act2 = actCalls[1];
  out.schedAfterGlobal = els.autoSched.innerHTML;
  out.fetchAfterToggles = fetchCalls.length;
  // 状态读取失败
  const pe = loadEngineStatus();
  pendingFetch.resolve({ok: false, status: 500, data: {error: "status boom"}});
  await pe;
  out.err2 = els.autoErr.textContent;
  console.log(JSON.stringify(out));
})().catch(e => { console.error(e); process.exit(1); });
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(o["fetchCalls"], ["/api/engines/status?project=p1"])
        self.assertEqual(o["statusLoading"], "加载中…")
        for eng in ("worktree", "deps", "ci", "sched"):
            self.assertIn(f'data-engine="{eng}"', o["enginesHtml"])
        self.assertIn("git worktree ready", o["enginesHtml"])
        self.assertIn("gh missing", o["enginesHtml"])
        self.assertIn("不可用", o["enginesHtml"])
        self.assertIn("全局暂停", o["schedHtml"])
        self.assertIn('data-sched-rule="d1"', o["schedHtml"])
        self.assertIn('data-sched-rule="f1"', o["schedHtml"])
        self.assertIn("daily_digest", o["schedHtml"])
        self.assertIn("恢复", o["schedHtml"])
        self.assertEqual(o["act1"], {"act": "sched_toggle", "project": "p1", "paused": False, "rule_id": "d1"})
        self.assertIn('data-sched-rule-btn="d1" data-sched-paused="0"', o["schedAfterRule"])
        self.assertEqual(o["act2"], {"act": "sched_toggle", "project": "p1", "paused": True})
        self.assertIn("恢复全部", o["schedAfterGlobal"])
        self.assertIn('data-sched-scope="global" data-sched-paused="1"', o["schedAfterGlobal"])
        self.assertIn("已暂停", o["schedAfterGlobal"])
        self.assertEqual(o["fetchAfterToggles"], 1)  # 用户操作后本地更新，不自动轮询
        self.assertIn("status boom", o["err2"])


if __name__ == "__main__":
    unittest.main()
