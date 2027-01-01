"""v2.2.0 B3 三栏工作台：右侧可收起检查器（任务/文件/差异快照）、⌘I、窄屏覆盖抽屉。"""
import json
import re
import subprocess
import unittest
from pathlib import Path

import util

ROOT = util.ROOT
HTML = (ROOT / "ui.html").read_text(encoding="utf-8")


class WorkbenchTest(unittest.TestCase):
    def test_dom_ids_and_default_collapsed(self):
        # 现有 DOM ID 全部保留
        for id_ in ("sidebar", "projectView", "center", "centerBody", "mainPane", "splitPane", "splitResizer",
                    "splitBtn", "splitScreen", "splitInput", "drawer", "diffBox", "reviewBox", "tasks", "board",
                    "input", "inputrow", "screen", "cmdPalette", "pendingCenterPop"):
            self.assertIn(f'id="{id_}"', HTML, id_)
        # 新检查器与顶栏按钮
        self.assertIn('<aside id="wbInspector" aria-label="检查器" aria-hidden="true">', HTML)
        self.assertIn('id="wbInspectorBtn"', HTML)
        self.assertIn('aria-expanded="false"', HTML[HTML.index('id="wbInspectorBtn"'):HTML.index('id="wbInspectorBtn"') + 260])
        self.assertIn('onclick="toggleWorkbenchInspector()"', HTML)
        self.assertIn('title="检查器（⌘I）"', HTML)
        self.assertIn('id="wbInspectorBody"', HTML)
        for tab in ("tasks", "files", "diff"):
            self.assertIn(f'data-wbtab="{tab}"', HTML)
        self.assertIn('onclick="wbSetTab(\'tasks\')"', HTML)
        self.assertIn('onclick="wbSetTab(\'files\')"', HTML)
        self.assertIn('onclick="wbSetTab(\'diff\')"', HTML)
        # 默认收起：body 初始没有 wb-open，面板由 CSS 隐藏
        self.assertIn("#wbInspector { grid-column: 3; grid-row: 3;", HTML)
        self.assertIn("body.wb-open #wbInspector { display: flex; }", HTML)
        self.assertNotIn("localStorage.wbOpen", HTML)
        self.assertIn("let wbOpen = false, wbTab = \"tasks\"", HTML)

    def test_shortcut_split_exclusion_and_zero_polling(self):
        # ⌘I / Ctrl+I 切换检查器
        kb = HTML.split('String(e.key || "").toLowerCase() === "i"', 1)[1].split("const mac =", 1)[0]
        self.assertIn("toggleWorkbenchInspector();", kb)
        self.assertIn("e.preventDefault(); e.stopPropagation();", kb)
        self.assertIn("otherWbDialog || cmdPaletteOpen", kb)
        # 与分屏互斥：开检查器关分屏；开分屏关检查器
        wb_toggle = HTML.split("function toggleWorkbenchInspector(force)", 1)[1].split("function wbResetForProject", 1)[0]
        self.assertIn("splitOn", wb_toggle)
        self.assertIn("closeSplitPane()", wb_toggle)
        split = HTML.split("function toggleSplitPane(force)", 1)[1].split("function closeSplitPane()", 1)[0]
        self.assertIn("toggleWorkbenchInspector(false)", split)
        # 复用现有 S.tasks 与 /api/task_diff 快照数据；检查器代码不新增 setInterval/setTimeout 轮询
        wb_block = HTML.split("// ---------- v2.2.0 B3 三栏工作台", 1)[1].split("let cmdPaletteOpen = false", 1)[0]
        self.assertIn("function wbTasks()", wb_block)
        self.assertIn("S && S.tasks", wb_block)
        self.assertIn('"/api/task_diff?id="', wb_block)
        self.assertIn('"&snapshot_only=1&gen="', wb_block)
        self.assertNotIn("setInterval", wb_block)
        # 工作台不用轮询；只允许文件树筛选防抖和切项目后一次性加载两处 setTimeout
        self.assertEqual(wb_block.count("setTimeout("), 2)
        self.assertIn('wbTreeTimer = setTimeout(() => { wbTreeEnsureLoaded("", true); wbRender(); }, 180);', wb_block)
        self.assertIn('setTimeout(() => wbTreeEnsureLoaded(""), 0);', wb_block)
        self.assertNotIn("/api/wb", wb_block)
        self.assertNotIn("WebSocket", wb_block)

    def test_theme_vars_and_narrow_overlay_css(self):
        wb_css = HTML[HTML.index("/* v2.2.0 B3 三栏工作台"):HTML.index("</style>")]
        # 浅/深色走现有主题变量
        for var in ("var(--panel)", "var(--bg)", "var(--line)", "var(--text)", "var(--muted)", "var(--accent)",
                    "var(--idle)", "var(--quota)", "var(--surface-hover)", "var(--shadow)"):
            self.assertIn(var, wb_css)
        # 三栏布局与窄屏覆盖抽屉
        self.assertIn("body.wb-open { grid-template-columns: var(--sidebar-w) minmax(0,1fr) var(--wb-w); }", wb_css)
        narrow = wb_css[wb_css.index("@media (max-width: 1060px)"):]
        self.assertIn("body.wb-open { grid-template-columns: var(--sidebar-w) minmax(0, 1fr); }", narrow)
        self.assertIn("position: fixed", narrow)
        self.assertIn("width: min(360px, 90vw)", narrow)
        self.assertIn("bottom: 0", narrow)
        self.assertIn("box-shadow: var(--shadow)", narrow)
        # 中栏仍是单滚动区 + 输入行固定不压缩（既有约束不变）
        self.assertIn("#center { display: flex; flex-direction: column; position: relative; overflow: hidden; }", HTML)
        self.assertIn("#inputrow, #statusbar, #newHint, #inputImgHint, #inputAttach { flex: none; }", HTML)

    def test_inspector_behavior_tabs_diff_and_stale_errors(self):
        wb_block = HTML[HTML.index("// ---------- v2.2.0 B3 三栏工作台"):HTML.index("let cmdPaletteOpen = false")]
        rv_block = HTML[HTML.index("function rvStripAb"):HTML.index("function rvTreeHtml")]
        js = r"""
function escRaw(s) { return String(s == null ? "" : s).replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c])); }
function L(s) { return String(s == null ? "" : s); }
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
function esc(s) { return escRaw(L(String(s == null ? "" : s))); }
function dispOwner(name) { return name || ""; }
function pcTaskCurrentRound(t) {
  for (const k of ["delivery_round", "snapshot_gen", "round"]) { const n = Number(t && t[k]); if (n > 0) return n; }
  return 1;
}
function diffTruncLabel(d) { return d && d.truncated ? "TRUNC" : ""; }
function toast(m) { toasts.push(String(m)); }
const toasts = [];
const els = {};
function mkEl(id) {
  const classes = new Set();
  return els[id] = {id, innerHTML: "", textContent: "", style: {}, dataset: {}, attrs: {}, scrollTop: 0,
    classList: {toggle(c, on) { if (on) classes.add(c); else classes.delete(c); }, add(c) { classes.add(c); }, remove(c) { classes.delete(c); }, contains(c) { return classes.has(c); }},
    setAttribute(k, v) { this.attrs[k] = String(v); }, getAttribute(k) { return this.attrs[k]; }};
}
const tabs = ["tasks", "files", "diff"].map(t => { const e = mkEl("tab-" + t); e.dataset.wbtab = t; return e; });
const bodyEl = mkEl("wbInspectorBody");
const panelEl = mkEl("wbInspector");
const btnEl = mkEl("wbInspectorBtn");
const countEl = mkEl("wbTaskCount");
const bodyClasses = new Set();
const doc = {
  body: {classList: {toggle(c, on) { if (on) bodyClasses.add(c); else bodyClasses.delete(c); }, contains(c) { return bodyClasses.has(c); }}},
  querySelectorAll(sel) { return sel.includes(".wbtab") ? tabs : []; }
};
globalThis.document = doc;
globalThis.window = {innerWidth: 1280};
const $ = id => els[id] || null;
let HOME_VIEW = false, META = {project: "p1"}, CUR_PROJECT = "p1";
let S = {project: "p1", agents: [{name: "w", label: "工人"}], tasks: [
  {id: 1, title: "任务一", owner: "w", status: "完成", delivery_round: 2, snapshot_gen: 2,
   delivery_snapshot: {gen: 2}, done_ts: "2026-12-30 10:00:00"},
  {id: 2, title: "任务二", owner: "w", status: "进行中"}
]};
let HQ_STATE = null;
let splitOn = true, splitClosed = 0;
function closeSplitPane() { splitClosed++; splitOn = false; }
const requests = [];
const pending = [];
function fetchJSON(url) {
  requests.push(url);
  return new Promise(resolve => pending.push({url, resolve}));
}
async function flush() { await new Promise(r => setTimeout(r, 0)); }
""" + rv_block + "\n" + wb_block + r"""
(async () => {
  const out = {};
  // 1) 默认收起；点开显示任务页，复用 S.tasks；打开时关闭分屏
  out.initialOpen = wbOpen;
  out.initialBodyClass = bodyClasses.has("wb-open");
  toggleWorkbenchInspector();
  out.opened = wbOpen;
  out.openedBodyClass = bodyClasses.has("wb-open");
  out.btnExpanded = btnEl.attrs["aria-expanded"];
  out.panelHidden = panelEl.attrs["aria-hidden"];
  out.splitClosed = splitClosed;
  out.tabsOpen = tabs.find(t => t.dataset.wbtab === "tasks").classList.contains("on");
  out.taskHtml = bodyEl.innerHTML;
  out.taskCount = countEl.textContent;
  out.noPollingRequests = requests.length;

  // 2) 文件/差异标签：选中有快照的任务，严格 snapshot_only=1&gen=2，只发一次请求
  wbSetTab("files");
  out.filesReq = requests.slice();
  out.loadingHtml = bodyEl.innerHTML;
  const r = pending.shift();
  const treeReq = pending.shift();
  r.resolve({ok: true, data: {
    snapshot: true, source: "snapshot", snapshot_gen: 2, cwd: "/repo", has_more: false, truncated: false,
    files: [{path: "src/a.py", added: 2, deleted: 1}, {path: "docs/new.md", added: 1, deleted: 0}],
    untracked: ["docs/new.md"],
    diff: "diff --git a/src/a.py b/src/a.py\n--- a/src/a.py\n+++ b/src/a.py\n@@ -1,1 +1,2 @@\n-old\n+new\n+add\ndiff --git a/docs/new.md b/docs/new.md\nnew file mode 100644\n--- /dev/null\n+++ b/docs/new.md\n@@ -0,0 +1,1 @@\n+hello\n"
  }});
  treeReq.resolve({ok: true, data: {ok: true, root_name: "repo", items: []}});
  await flush();
  out.filesHtml = bodyEl.innerHTML;
  out.requestsAfterFiles = requests.length;
  // 切到差异页复用缓存，不再请求
  wbSetTab("diff");
  await flush();
  out.diffHtml = bodyEl.innerHTML;
  out.requestsAfterDiff = requests.length;
  // 切回文件页/任务页/再切 diff 仍不重复轮询
  wbSetTab("tasks"); wbSetTab("diff");
  await flush();
  out.requestsAfterTabs = requests.length;

  // 3) 点文件筛选：只显示该文件并停在差异页；清除恢复全部
  wbSelectFile("docs/new.md");
  out.selectedFileHtml = bodyEl.innerHTML;
  wbClearFile();
  out.clearedHtml = bodyEl.innerHTML;

  // 4) 无快照/缺快照任务：错误明确提示，不回退渲染 current diff
  S.tasks.push({id: 3, title: "缺快照", owner: "w", status: "完成", done_ts: "2026-12-30 11:00:00"});
  wbSelectTask(3);
  out.task3Req = requests[requests.length - 1];
  pending.shift().resolve({ok: true, data: {snapshot: true, source: "snapshot", snapshot_gen: 1,
    snapshot_missing: true, error: "快照缺失，不能显示当前目录代替", diff: "LIVE-SHOULD-NOT-SHOW", files: []}});
  await flush();
  out.missingHtml = bodyEl.innerHTML;

  // 5) 任务卡点击后切到差异标签，选中态/任务标题更新
  wbSetTab("tasks");
  out.stillTaskCount = countEl.textContent;
  wbSelectTask(2);
  out.task2Req = requests[requests.length - 1];
  out.task2DiffTab = wbTab;
  pending.shift().resolve({ok: true, data: {snapshot: false, source: "current", cwd: "/w", diff: "diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\n", files: [{path: "x", added: 1, deleted: 1}], untracked: []}});
  await flush();
  out.task2Html = bodyEl.innerHTML;

  // 6) 窄屏判断与关闭
  window.innerWidth = 1060;
  out.narrow1060 = wbIsNarrow();
  window.innerWidth = 1061;
  out.narrow1061 = wbIsNarrow();
  toggleWorkbenchInspector(false);
  out.closed = wbOpen;
  out.closedBodyClass = bodyClasses.has("wb-open");
  out.closedAria = btnEl.attrs["aria-expanded"];
  console.log(JSON.stringify(out));
})().catch(e => { console.error(e); process.exit(1); });
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertFalse(o["initialOpen"])
        self.assertFalse(o["initialBodyClass"])
        self.assertTrue(o["opened"])
        self.assertTrue(o["openedBodyClass"])
        self.assertEqual(o["btnExpanded"], "true")
        self.assertEqual(o["panelHidden"], "false")
        self.assertEqual(o["splitClosed"], 1)
        self.assertTrue(o["tabsOpen"])
        self.assertIn("任务一", o["taskHtml"])
        self.assertIn("任务二", o["taskHtml"])
        self.assertEqual(o["taskCount"], "2")
        self.assertEqual(o["noPollingRequests"], 0)
        self.assertEqual(o["filesReq"], ["/api/task_diff?id=1&snapshot_only=1&gen=2", "/api/tree?path=&project=p1"])
        # 文件页已改为项目文件树，加载态显示在树区域
        self.assertIn("加载中…", o["loadingHtml"])
        self.assertIn("筛选文件", o["loadingHtml"])
        self.assertIn("src/a.py", o["filesHtml"])
        self.assertIn("docs/new.md", o["filesHtml"])
        self.assertIn("+2", o["filesHtml"])
        self.assertEqual(o["requestsAfterFiles"], 2)
        self.assertIn("dline add", o["diffHtml"])
        self.assertIn("dline del", o["diffHtml"])
        self.assertIn("new", o["diffHtml"])
        self.assertIn("快照 #2", o["diffHtml"])
        self.assertEqual(o["requestsAfterDiff"], 2)
        self.assertEqual(o["requestsAfterTabs"], 2)
        self.assertIn("docs/new.md", o["selectedFileHtml"])
        self.assertNotIn("src/a.py", o["selectedFileHtml"])
        self.assertIn("src/a.py", o["clearedHtml"])
        self.assertEqual(o["task3Req"], "/api/task_diff?id=3&snapshot_only=1&gen=1")
        self.assertIn("wb-error", o["missingHtml"])
        self.assertIn("快照缺失", o["missingHtml"])
        self.assertNotIn("LIVE-SHOULD-NOT-SHOW", o["missingHtml"])
        self.assertIn("任务二", o["taskHtml"])
        self.assertEqual(o["stillTaskCount"], "3")
        self.assertEqual(o["task2Req"], "/api/task_diff?id=2")
        self.assertEqual(o["task2DiffTab"], "diff")
        self.assertIn("dline add", o["task2Html"])
        self.assertIn("当前目录（实时）", o["task2Html"])
        self.assertTrue(o["narrow1060"])
        self.assertFalse(o["narrow1061"])
        self.assertFalse(o["closed"])
        self.assertFalse(o["closedBodyClass"])
        self.assertEqual(o["closedAria"], "false")


if __name__ == "__main__":
    unittest.main()
