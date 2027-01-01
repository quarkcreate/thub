"""v2.7.1 单一顶栏：左 #tabs 横向滚动 + 右 #ahead 固定模型胶囊/停止；合并后保留既有 DOM ID 与右键菜单。"""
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


def _blocks(selector, css=CSS):
    out = []
    for m in re.finditer(r"(?m)^  " + re.escape(selector) + r"\s*\{([^}]*)\}", css):
        out.append(m.group(1))
    if not out:
        raise AssertionError(f"找不到 CSS 规则：{selector}")
    return out


def _block(selector):
    return _blocks(selector)[0]


def _between(start, end, text=HTML):
    i = text.index(start)
    j = text.index(end, i + len(start))
    return text[i:j]


class SingleHeaderTest(unittest.TestCase):
    def test_single_row_dom_order_and_existing_ids(self):
        line = _between('<div id="sessionLine">', '<section id="center">')
        self.assertIn('id="tabs"', line)
        self.assertIn('id="ahead"', line)
        self.assertIn('id="queuedBox"', line)
        self.assertLess(line.index('id="tabs"'), line.index('id="ahead"'), "#tabs 应在左，#ahead 固定右侧")
        center = _between('<section id="center">', "</section>")
        self.assertNotIn('id="tabs"', center, "#tabs 已从 #center 移出，不再单独占一行")
        for id_ in ("ahead", "tabs", "queuedBox", "banner", "rawTag", "center", "sessionLine", "dModel",
                    "mProv", "mModelSel", "mEffort", "statusbar", "keys", "splitPane"):
            self.assertIn(f'id="{id_}"', HTML, id_)
        self.assertEqual(HTML.count("// PURE-BEGIN"), 1)
        self.assertEqual(HTML.count("// PURE-END"), 1)

    def test_left_tabs_scroll_and_right_actions_fixed_in_one_row(self):
        line = _block("#sessionLine")
        for decl in ("display:flex", "align-items:center", "min-width:0", "padding-right:8px", "border-bottom:1px solid var(--line)"):
            self.assertIn(decl, line, decl)
        tabs = _block("#tabs")
        for decl in ("flex: 1;", "min-width: 0;", "overflow-x: auto;", "overflow-y: hidden;",
                     "white-space: nowrap;", "border-bottom: 0;"):
            self.assertIn(decl, tabs, decl)
        self.assertIn("scroll-behavior: smooth", tabs)
        self.assertIn("#tabs.on { display: flex; }", CSS)
        ahead_blocks = _blocks("#ahead")
        self.assertTrue(any("padding: 3px 10px;" in b for b in ahead_blocks))
        self.assertTrue(any("flex-shrink: 0;" in b and "flex-wrap: nowrap;" in b for b in ahead_blocks))
        self.assertTrue(any("border-bottom: 0;" in b for b in ahead_blocks))
        self.assertTrue(any("flex: 0 0 auto;" in b for b in ahead_blocks))
        self.assertIn("flex:none; white-space:nowrap;", _block("#ahead > *"))
        self.assertIn("flex: 0 0 auto;", _block(".tab"))
        self.assertIn("white-space: nowrap;", _block(".tab"))
        # 模型胶囊单行省略，悬停中性反馈，不把右侧操作挤到第二行
        model = _block(".ahead-model")
        self.assertIn("display:inline-flex", model)
        self.assertIn("max-width:220px", model)
        self.assertIn("min-width:0", model)
        self.assertIn("white-space:nowrap", model)
        self.assertIn("overflow:hidden", _block(".ahead-model .ahead-mname"))
        self.assertIn("text-overflow:ellipsis", _block(".ahead-model .ahead-mname"))
        self.assertNotIn("--accent", _block(".ahead-model:hover"))

    def test_draw_head_uses_model_chip_stop_and_no_duplicate_name(self):
        head = _between("function drawHead()", "\nfunction drawTabs()")
        # 不再重复显示当前会话名字；名字由左侧 #tabs 选中项负责
        for forbidden in ('class="t"', "disp(a)", "dispTip(a)", '<span style="flex:1"></span>'):
            self.assertNotIn(forbidden, head, forbidden)
        for token in ('class="ahead-model"', 'onclick="openModel(this.dataset.name)"',
                      'aria-label="${esc(tr("切换模型"))}"', "a.kind", "a.model", "▾",
                      'data-act="stop"', 'tr("停止")', 'data-act="up"', 'tr("恢复")',
                      'data-act="boss"', 'data-act="stop"', "actNamed(this)"):
            self.assertIn(token, head, token)
        # 原有思考强度提示与测试钩子保持兼容
        self.assertIn('title="${esc(effortTooltip(a))}">${esc(tr("思考强度"))} ${esc(effortLabel(effort))}', head)
        self.assertIn("function openModel(name)", HTML)
        # 原有标签右键菜单 / 点击切换 / 圆点 / 星标 / 未送达标记保留
        tabs = _between("function drawTabs()", "let agentMenuTarget")
        self.assertIn("b.oncontextmenu = e => { e.preventDefault(); openAgentMenu(e.clientX, e.clientY, b.dataset.name); };", tabs)
        self.assertIn("b.onclick = () => pick(b.dataset.name);", tabs)
        self.assertNotIn("×", tabs)
        for token in ("sbdot", "star", "tabname", "smark", "undeliveredMark", "el.classList.toggle(\"on\""):
            self.assertIn(token, tabs, token)

    def test_runtime_model_chip_and_stop_markup(self):
        start = HTML.index('  const effort = agentEffort(a);\n  const modelTip =')
        end = HTML.index('  const b = $("banner");', start)
        snippet = HTML[start:end]
        js = r"""
function tr(s) { return s; }
function esc(s) { return String(s == null ? "" : s); }
function agentEffort(a) { return a.effort || ""; }
function effortTooltip(a) { return a.effort ? "effort " + a.effort : ""; }
function effortLabel(e) { return e; }
function agentDot(a) { return a.st === "idle" ? "green" : "red"; }
const out = {};
const $ = id => out[id] || (out[id] = {innerHTML: ""});
""" + "function renderAhead(a) {\n" + snippet + "\n  return $(\"ahead\").innerHTML;\n}\n" + r"""
const running = renderAhead({name: "gem2", label: "总经理", kind: "claude", model: "claude-sonnet",
  st: "idle", effort: "high", role: "总管", boss: true});
const stopped = renderAhead({name: "worker", label: "工人", kind: "codex", model: "gpt-5",
  st: "off", role: "", boss: false});
console.log(JSON.stringify({running, stopped}));
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = json.loads(r.stdout.strip().splitlines()[-1])
        running, stopped = o["running"], o["stopped"]
        for token in ("ahead-model", "切换模型", "openModel(this.dataset.name)",
                      "data-name=\"gem2\"", "data-act=\"stop\"", "停止", "思考强度 high", "effort high"):
            self.assertIn(token, running, token)
        # 可见文本里不重复当前显示名
        self.assertNotIn(">总经理<", running)
        self.assertNotIn(">gem2<", running)
        self.assertIn('data-act="up"', stopped)
        self.assertIn("恢复", stopped)
        self.assertNotIn('data-act="stop"', stopped)
        self.assertNotIn(">工人<", stopped)

    def test_top_header_compressed_for_terminal_height(self):
        header = _block("header")
        for decl in ("display: flex", "align-items: center", "padding: 6px 13px"):
            self.assertIn(decl, header, decl)
        self.assertIn("line-height: 1.2", _block("header h1"))
        btn = _block("header button")
        for decl in ("padding: 4px 9px", "min-height: 0", "font-size: 12.5px", "line-height: 1.35",
                     "display: inline-flex", "align-items: center", "justify-content: center"):
            self.assertIn(decl, btn, decl)
        # 次要按钮仍保持降噪样式，窄屏 header 也紧凑
        self.assertIn("background: transparent", _block("header button:not(.primary)"))
        self.assertIn("padding: 6px 8px", CSS[CSS.index("@media (max-width: 899px)"):])

    def test_style_budget_guard_for_header_merge(self):
        self.assertEqual(CSS.count("{"), CSS.count("}"))
        self.assertLessEqual(len(CSS.encode("utf-8")), MAX_STYLE_BYTES, "内联样式超预算")
        self.assertLessEqual(HTML.count("\n") + 1, MAX_HTML_LINES, "ui.html 行数超预算")


if __name__ == "__main__":
    unittest.main()
