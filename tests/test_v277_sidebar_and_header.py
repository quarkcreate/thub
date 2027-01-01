"""v2.7.7 侧栏当前项目折叠/展开会话 + 顶栏降噪（去全部项目链接、自动提醒红框收进首页）。"""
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


class SidebarHeaderTest(unittest.TestCase):
    def test_header_no_all_projects_link_and_quiet_watchdog_pill(self):
        header = _between("<header>", "</header>")
        # 顶栏不再有「全部项目」链接，也没有常驻自动提醒红框
        self.assertNotIn("全部项目", header)
        self.assertNotIn('id="wdWarn"', header)
        self.assertNotIn("自动提醒已停止", header)
        # THub 标题可点击回首页
        h1 = _between("<h1", "</h1>", header)
        self.assertIn("location.hash='#/'", h1)
        self.assertIn("THub", h1)
        # 路由不再生成全部项目 crumb 链接，只显示当前项目名
        route = _between("function route()", "function pcMarkPendingRequestFailed")
        self.assertNotIn("<a href=\"#/\">", route)
        self.assertNotIn("tr(\"全部项目\")", route)
        self.assertIn("syncCrumb();", route)
        self.assertIn("projectDisplayName(CUR_PROJECT)", HTML)
        # 自动提醒提示仍保留原 DOM ID，移到首页/大总管页展示
        home = _between('<section id="home">', "</section>")
        self.assertIn('id="wdWarn"', home)
        self.assertIn("自动提醒已停止", home)
        self.assertIn('$("wdWarn")', HTML)
        self.assertIn('? "block" : "none"', HTML)
        # 其他顶栏 ID 保留
        for id_ in ("crumb", "backupWarn", "storageWarn", "taskSummary", "pendingCenterBtn",
                    "wbInspectorBtn", "moreBtn", "moreMenu"):
            self.assertIn(f'id="{id_}"', HTML, id_)

    def test_sidebar_collapse_markup_and_storage_key_not_colliding(self):
        sb = _between("function renderSidebar()", "function toggleArchived()")
        self.assertIn("sidebarCollapsedProjects", sb)
        self.assertIn("saveCollapsed", sb)
        self.assertIn("collapsedNow.includes(p.name)", sb)
        self.assertIn("isCur && !collapsed", sb)
        self.assertIn('${collapsed ? "▸" : "▾"}', sb)
        self.assertIn("n === cur", sb)
        self.assertIn("sidebarGo(n)", sb)
        # 原有整个侧栏收起键 sidebarCollapsed 不被覆盖
        self.assertIn('let sidebarCollapsed = localStorage.getItem("sidebarCollapsed") === "1";', HTML)
        self.assertIn('localStorage.setItem("sidebarCollapsed", sidebarCollapsed ? "1" : "0");', HTML)
        self.assertEqual(HTML.count("// PURE-BEGIN"), 1)
        self.assertEqual(HTML.count("// PURE-END"), 1)

    def test_sidebar_click_collapse_expand_persist_and_switch_expands(self):
        sb = _between("function renderSidebar()", "function toggleArchived()")
        js = r"""
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
function esc(s) { return String(s == null ? "" : s); }
function sortAgents(a) { return a || []; }
function disp(a) { return (a && (a.label || a.name)) || ""; }
function statusText() { return "idle"; }
function effortTooltip() { return ""; }
function agentVendorKey(a) { return a && a.kind || ""; }
function sidebarAgentIcon(a) { return ""; }
function agentDot() { return "green"; }
function quotaClockVisible() { return false; }
function quotaClockIcon() { return ""; }
function quotaClockTitle() { return ""; }
function agentSub(a) { return a && a.model || ""; }
function sidebarPending(p) { return p && p.pending || 0; }
function sidebarDot() { return "green"; }
function projectMatchesFilter() { return true; }
function renderProjectFilters() {}
function quotaTagInfo() { return null; }
function quotaTagParts() { return null; }
function quotaShortHtml() { return ""; }
function projectHover(p) { return p && p.name || ""; }
function projectMeta() { return ""; }
function projectTone() { return 0; }
function projectInitial(p) { return (p && p.name || "P").slice(0, 1); }
function sidebarArchived() { return []; }
function updateSidebarUnreadBadge() {}
function renderChiefUI() {}
function openAgentMenu() {}
function assignTo() {}
function pick() {}
function undeliveredMark() { return ""; }
let sel = "a1";
const goto = [];
function sidebarGo(n) { goto.push(n); }
const store = {};
globalThis.localStorage = {getItem(k) { return Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null; }, setItem(k, v) { store[k] = String(v); }};
const els = {};
function mk(id) { return els[id] = {id, innerHTML: "", textContent: "", style: {}, className: ""}; }
["sbProjects", "sbArchived", "sbHqDot", "sbHqPending", "sbHq", "projectFilters"].forEach(mk);
function $(id) { return els[id] || null; }
let projectEls = [], projectFilter = "all";
globalThis.document = {
  querySelectorAll(sel) {
    if (sel.includes("[data-project]")) {
      const names = [...els.sbProjects.innerHTML.matchAll(/data-project="([^"]+)"/g)].map(m => m[1]);
      projectEls = names.map(n => ({dataset: {project: n}, onclick: null}));
      return projectEls;
    }
    return [];
  }
};
let SIDEBAR = {multi: true, project: "p1", deliverd: [], hq: {}, projects: [
  {name: "p1", title: "P1", pending: 0, quota: 0, tasks: {}, agents: [
    {name: "a1", kind: "claude", model: "m1", st: "idle"}]},
  {name: "p2", title: "P2", pending: 0, quota: 0, tasks: {}, agents: [
    {name: "a2", kind: "claude", model: "m2", st: "idle"}]}
], archived: []};
let archOpen = false;
function html() { return els.sbProjects.innerHTML; }
function clickProject(name) {
  renderSidebar();
  const el = projectEls.find(x => x.dataset.project === name);
  if (!el || !el.onclick) throw new Error("missing click handler " + name);
  el.onclick();
}
""" + sb + r"""
const out = {};
renderSidebar();
out.initial = {html: html(), store: Object.assign({}, store)};
clickProject("p1");
out.collapsed = {html: html(), store: Object.assign({}, store), p1agents: html().includes('data-agent="a1"'),
  hasDown: html().includes("▾"), hasRight: html().includes("▸")};
clickProject("p1");
out.expanded = {html: html(), store: Object.assign({}, store), p1agents: html().includes('data-agent="a1"')};
// 持久化：切到别的项目再回来仍保持折叠状态
clickProject("p1");
SIDEBAR.project = "p2";
renderSidebar();
out.persistOther = {html: html(), p2agents: html().includes('data-agent="a2"'), p1agents: html().includes('data-agent="a1"')};
// 切回 p1（模拟重新进入）仍折叠
SIDEBAR.project = "p1";
renderSidebar();
out.reloadCollapsed = {p1agents: html().includes('data-agent="a1"'), caret: html().includes("▸")};
// p2 之前若在折叠集合里，点击切到 p2 会自动展开并移出集合
store.sidebarCollapsedProjects = JSON.stringify(["p1", "p2"]);
SIDEBAR.project = "p1";
renderSidebar();
clickProject("p2");
out.switchExpand = {store: Object.assign({}, store), goto: goto.slice(), hadP2: JSON.parse(store.sidebarCollapsedProjects).includes("p2")};
SIDEBAR.project = "p2";
renderSidebar();
out.switched = {p2agents: html().includes('data-agent="a2"'), caret: html().includes("▾")};
console.log(JSON.stringify(out));
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertIn('data-agent="a1"', o["initial"]["html"])
        self.assertIn("▾", o["initial"]["html"])
        col = o["collapsed"]
        self.assertFalse(col["p1agents"], "折叠后应隐藏当前项目所有会话")
        self.assertTrue(col["hasRight"])
        self.assertEqual(json.loads(col["store"]["sidebarCollapsedProjects"]), ["p1"])
        self.assertTrue(o["expanded"]["p1agents"], "再次点击当前项目应展开")
        self.assertEqual(json.loads(o["expanded"]["store"]["sidebarCollapsedProjects"]), [])
        self.assertTrue(o["persistOther"]["p2agents"])
        self.assertFalse(o["persistOther"]["p1agents"])
        self.assertFalse(o["reloadCollapsed"]["p1agents"])
        self.assertTrue(o["reloadCollapsed"]["caret"])
        sw = o["switchExpand"]
        self.assertEqual(sw["goto"], ["p2"])
        self.assertFalse(sw["hadP2"], "点击切换到其他项目时应自动展开并移出折叠集合")
        self.assertTrue(o["switched"]["p2agents"])
        self.assertTrue(o["switched"]["caret"])

    def test_dom_ids_pure_and_budget(self):
        for id_ in ("sidebar", "sbProjects", "sbHead", "sbNew", "sbNewAgent", "wdWarn", "tabs", "ahead",
                    "dTask", "cmdPalette", "wbInspector"):
            self.assertIn(f'id="{id_}"', HTML, id_)
        self.assertEqual(CSS.count("{"), CSS.count("}"))
        self.assertLessEqual(len(CSS.encode("utf-8")), MAX_STYLE_BYTES, "内联样式超预算")
        self.assertLessEqual(HTML.count("\n") + 1, MAX_HTML_LINES, "ui.html 行数超预算")


if __name__ == "__main__":
    unittest.main()
