"""v2.4 C5 前端预算门禁：静态 DOM ID 唯一、JS 语法、ui.html/内联资源体积基线，以及 withProject/分屏占位回归。"""
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import util

ROOT = util.ROOT
UI = ROOT / "ui.html"
HTML = UI.read_text(encoding="utf-8")

# 预算基线（当前约 11937 行 / style 78.9KB / inline script 538.7KB），留少量余量防止继续膨胀
# 2027-01-01 c1 批准：行数 13900、脚本 660 KiB、合计 752 KiB；样式保持 90 KiB。
MAX_HTML_LINES = 13900
MAX_STYLE_BYTES = 90 * 1024
MAX_INLINE_SCRIPT_BYTES = 660 * 1024
MAX_TOTAL_INLINE_BYTES = 752 * 1024

KEY_IDS = (
    "sidebar", "sbHead", "sbScroll", "sbProjects", "sbQuota",
    "home", "homeLeft", "homeScroll", "hqInput", "hqRow",
    "projectView", "center", "centerBody", "mainPane", "midScroll", "screen", "input", "inputrow",
    "keys", "splitBtn", "splitResizer", "splitPane", "splitSelect", "splitMeta", "splitCloseBtn",
    "splitScreen", "splitInput", "splitSendBtn", "splitModeText", "splitModeTerm",
    "splitTermWrap", "splitTermHost", "splitTermNotice", "splitTermTakeover",
    "termWrap", "termHost", "termHint", "termNotice", "termAskBar", "termSearchBar",
    "hqTermWrap", "hqTermHost", "hqTermHint", "hqTermNotice",
    "wbInspector", "wbInspectorBtn", "wbInspectorBody", "wbInspectorBackdrop", "wbBackdrop",
    "wbTaskCount", "wbCloseBtn",
    "tasks", "board", "drawer", "diffBox", "reviewBox", "notes",
    "pendingCenterPop", "pendingCenterBtn", "cmdPalette", "cmdPaletteInput",
    "dAgent", "dTask", "dProject", "dLabel", "dWizard", "toast",
)


def _static_markup(html):
    h = re.sub(r"<style\b[^>]*>.*?</style>", "", html, flags=re.S | re.I)
    h = re.sub(r"<script\b[^>]*>.*?</script>", "", h, flags=re.S | re.I)
    h = re.sub(r"<!--.*?-->", "", h, flags=re.S)
    return h


def _inline_styles(html):
    return re.findall(r"<style\b[^>]*>(.*?)</style>", html, flags=re.S | re.I)


def _inline_scripts(html):
    # 只统计没有 src 的内联 script；外链 xterm 脚本不算入内联预算
    return re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, flags=re.S | re.I)


class UiBudgetTest(unittest.TestCase):
    def test_static_dom_ids_unique_and_key_ids_present(self):
        markup = _static_markup(HTML)
        ids = re.findall(r'\bid="([^"]+)"', markup)
        self.assertGreater(len(ids), 200, "静态 DOM ID 数量异常")
        seen, dups = set(), []
        for i in ids:
            self.assertTrue(i and not re.search(r"\s", i), f"非法静态 ID: {i!r}")
            if i in seen:
                dups.append(i)
            seen.add(i)
        self.assertEqual(dups, [], f"存在重复静态 DOM ID：{dups}")
        # 少量 ID 可能只在动态模板中生成；关键静态 ID 必须都在标记里
        missing = [k for k in KEY_IDS if k not in seen and k not in ("wbInspectorBackdrop",)]
        self.assertEqual(missing, [], f"缺少关键静态 DOM ID：{missing}")

    def test_inline_script_syntax_passes(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node")
        scripts = [s for s in _inline_scripts(HTML) if s.strip()]
        self.assertGreaterEqual(len(scripts), 1, "找不到内联 script")
        tmp = Path(tempfile.mkdtemp(prefix="ui240-syntax-", dir=str(util.TMPBASE)))
        try:
            for idx, code in enumerate(scripts):
                p = tmp / f"inline-{idx}.js"
                p.write_text(code, encoding="utf-8")
                r = subprocess.run([node, "--check", str(p)], capture_output=True, text=True, timeout=30)
                self.assertEqual(r.returncode, 0, f"内联 script #{idx} 语法错误:\n{(r.stderr or r.stdout)[-1800:]}")
        finally:
            util.safe_rmtree(tmp)

    def test_size_budget_baseline(self):
        lines = HTML.count("\n") + 1
        style_bytes = sum(len(x.encode("utf-8")) for x in _inline_styles(HTML))
        script_bytes = sum(len(x.encode("utf-8")) for x in _inline_scripts(HTML))
        total_inline = style_bytes + script_bytes
        self.assertLessEqual(lines, MAX_HTML_LINES, f"ui.html 行数超预算：{lines} > {MAX_HTML_LINES}")
        self.assertLessEqual(style_bytes, MAX_STYLE_BYTES, f"内联 style 超预算：{style_bytes} > {MAX_STYLE_BYTES}")
        self.assertLessEqual(script_bytes, MAX_INLINE_SCRIPT_BYTES,
                             f"内联 script 超预算：{script_bytes} > {MAX_INLINE_SCRIPT_BYTES}")
        self.assertLessEqual(total_inline, MAX_TOTAL_INLINE_BYTES,
                             f"内联资源合计超预算：{total_inline} > {MAX_TOTAL_INLINE_BYTES}")
        # 防止测试本身变成空壳：当前文件规模应处于合理范围
        self.assertGreater(lines, 9000)
        self.assertGreater(script_bytes, 400 * 1024)

    def test_with_project_does_not_duplicate_project_query(self):
        block = HTML[HTML.index("function withProject(url)"):HTML.index("function fetchT(url", HTML.index("function withProject(url)"))]
        js = "let CUR_PROJECT = 'p1';\n" + block + r"""
const out = {
  plain: withProject("/api/x"),
  query: withProject("/api/x?a=1"),
  existing: withProject("/api/upload?project=p2"),
  existingEmpty: withProject("/api/upload?project="),
  otherName: withProject("/api/x?myproject=1"),
  hash: withProject("/api/x?a=1#frag"),
  hashOnly: withProject("/api/x#frag"),
  emptyQuery: withProject("/api/x?"),
  encodedProject: withProject("/api/x?project=p1&project=p2")
};
CUR_PROJECT = "";
out.noProject = withProject("/api/x");
console.log(JSON.stringify(out));
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(o["plain"], "/api/x?project=p1")
        self.assertEqual(o["query"], "/api/x?a=1&project=p1")
        self.assertEqual(o["existing"], "/api/upload?project=p2")
        self.assertEqual(o["existingEmpty"], "/api/upload?project=")
        self.assertEqual(o["otherName"], "/api/x?myproject=1&project=p1")
        self.assertEqual(o["hash"], "/api/x?a=1&project=p1#frag")
        self.assertEqual(o["hashOnly"], "/api/x?project=p1#frag")
        self.assertEqual(o["emptyQuery"], "/api/x?project=p1")
        self.assertEqual(o["encodedProject"], "/api/x?project=p1&project=p2")
        self.assertEqual(o["noProject"], "/api/x")

    def test_removed_split_target_keeps_placeholder_and_never_auto_picks_c(self):
        split_block = HTML[HTML.index("let splitOn = false"):HTML.index("function initSplitPane()")]
        js = r"""
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
function esc(s) { return String(s == null ? "" : s); }
function disp(a) { return (a && (a.label || a.name)) || ""; }
function sortAgents(a) { return a || []; }
function L(s) { return String(s == null ? "" : s); }
function toast() {}
let HOME_VIEW = false, CUR_PROJECT = "p1", sel = "A";
let S = {project: "p1", agents: [{name: "A", label: "甲"}, {name: "C", label: "丙"}]};
const els = {};
function mk(id) {
  const classes = new Set();
  els[id] = {id, innerHTML: "", textContent: "", value: "", style: {}, dataset: {},
    classList: {add(c) { classes.add(c); }, remove(c) { classes.delete(c); }, toggle(c, on) { if (on) classes.add(c); else classes.delete(c); }, contains(c) { return classes.has(c); }},
    setAttribute() {}, fitHeight() {}};
  return els[id];
}
["splitSelect","splitScreen","splitMeta","splitInput","splitPane","splitResizer","splitBtn"].forEach(mk);
function $(id) { return els[id] || null; }
globalThis.document = {body: {classList: {add() {}, remove() {}}}};
const intervals = new Map(); let nextInterval = 1;
globalThis.setInterval = (fn, ms) => { const id = nextInterval++; intervals.set(id, {fn, ms}); return id; };
globalThis.clearInterval = id => intervals.delete(id);
const fetches = [];
async function fetchT(url) {
  fetches.push(url);
  return {ok: true, status: 200, json: async () => ({text: "SCREEN:" + url})};
}
function flush() { return new Promise(r => setTimeout(r, 0)); }
""" + split_block + r"""
(async () => {
  const out = {};
  splitOn = true; splitProject = "p1"; splitName = "B"; splitMode = "text"; splitModeNote = "";
  syncSplitPane();
  out.first = {splitName, selectValue: els.splitSelect.value, selectHtml: els.splitSelect.innerHTML,
    intervals: intervals.size, fetches: fetches.slice()};
  // 下一轮刷新仍保持 B 占位，不自动改选 C
  syncSplitPane();
  out.second = {splitName, selectValue: els.splitSelect.value, selectHtml: els.splitSelect.innerHTML,
    intervals: intervals.size, fetches: fetches.slice()};
  await flush();
  out.afterFlush = {splitName, selectValue: els.splitSelect.value, fetches: fetches.slice()};
  // 直接触发文本刷新也只会查原目标 B，不会查 C
  await refreshSplitScreen();
  out.refresh = {splitName, fetches: fetches.slice(), screen: els.splitScreen.textContent};
  // 用户手选 C 才可以切换（需用户手选）
  setSplitName("C");
  syncSplitPane();
  out.manualC = {splitName, selectValue: els.splitSelect.value, fetches: fetches.slice()};
  console.log(JSON.stringify(out));
  process.exit(0);
})().catch(e => { console.error(e); process.exit(1); });
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = json.loads(r.stdout.strip().splitlines()[-1])
        first, second = o["first"], o["second"]
        self.assertEqual(first["splitName"], "B")
        self.assertEqual(first["selectValue"], "B")
        self.assertIn('value="B"', first["selectHtml"])
        self.assertIn('value="C"', first["selectHtml"])
        self.assertEqual(first["intervals"], 0)
        self.assertEqual(first["fetches"], [])
        self.assertEqual(second["splitName"], "B")
        self.assertEqual(second["selectValue"], "B")
        self.assertIn('value="B"', second["selectHtml"])
        self.assertEqual(second["intervals"], 0)
        self.assertEqual(second["fetches"], [])
        self.assertEqual(o["afterFlush"]["splitName"], "B")
        self.assertEqual(o["afterFlush"]["fetches"], [])
        self.assertEqual(o["refresh"]["splitName"], "B")
        self.assertTrue(o["refresh"]["fetches"])
        self.assertTrue(all("name=B" in u for u in o["refresh"]["fetches"]))
        self.assertFalse(any("name=C" in u for u in o["refresh"]["fetches"]))
        self.assertEqual(o["manualC"]["splitName"], "C")
        self.assertEqual(o["manualC"]["selectValue"], "C")


if __name__ == "__main__":
    unittest.main()
