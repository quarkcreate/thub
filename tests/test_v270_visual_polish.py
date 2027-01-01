"""v2.7.0 发布前视觉打磨：字号层级、软化嵌套边框、统一交互/状态色、首页与空状态留白。"""
import json
import re
import subprocess
import unittest
from pathlib import Path

import util
from test_v240_ui_budget import MAX_STYLE_BYTES

ROOT = util.ROOT
HTML = (ROOT / "ui.html").read_text(encoding="utf-8")
CSS = re.search(r"<style\b[^>]*>(.*?)</style>", HTML, flags=re.S | re.I).group(1)


def _block(header, css=CSS):
    """按行首选择器抓取单个 CSS 规则块内容。"""
    m = re.search(r"(?m)^[ \t]*" + re.escape(header) + r"\s*\{([^}]*)\}", css)
    if not m:
        raise AssertionError(f"找不到 CSS 规则：{header}")
    return m.group(1)


def _between(start, end, text=HTML):
    i = text.index(start)
    j = text.index(end, i + len(start))
    return text[i:j]


class VisualPolishTest(unittest.TestCase):
    def test_font_hierarchy_css_variables_and_usage(self):
        root = _block(":root")
        for decl in (
            "--fs-title: 16px",
            "--fs-section: 15px",
            "--fs-body: 14px",
            "--fs-small: 13px",
            "--fs-aux: 12px",
            "--fs-micro: 11px",
            "--font-body: -apple-system, \"PingFang SC\", sans-serif",
            "--font-mono: var(--mono)",
        ):
            self.assertIn(decl, root, decl)
        # 正文 / 区块 / 弹窗 / 辅助说明均走变量
        self.assertIn("font: var(--fs-body)/1.5 var(--font-body)", _block("body"))
        self.assertIn("font-size: var(--fs-title)", _block("header h1"))
        self.assertIn("font-size: var(--fs-section)", _block("h2"))
        self.assertIn("font-size: var(--fs-title)", _block("dialog h3"))
        self.assertIn("font-size: var(--fs-title)", _block("dialog h2"))
        self.assertIn("font-size: var(--fs-section)", _block("#drawer h3"))
        self.assertIn("font-size: var(--fs-aux)", _block(".hint"))
        self.assertIn("font-size: var(--fs-aux)", _block(".field-err"))
        self.assertIn("font-size: var(--fs-body)", _block(".empty"))
        self.assertIn("font-size: var(--fs-aux)", _block(".wb-empty"))
        # 终端等宽 + 计数等宽数字保持不变
        mono_rule = _between("  #screen, #pinned, #hqScreen", ".sbnosession .sbnewbtn { margin-top: 0; }", CSS)
        self.assertIn("font-family: var(--font-mono)", mono_rule)
        num_rule = CSS[CSS.index("  .num, .sbcount"):]
        self.assertIn("font-variant-numeric: tabular-nums", num_rule)
        for sel in (".wb-count", ".wb-badge", ".wb-tid", ".wb-round", ".card", "#statusbar", "#hqStatusbar"):
            self.assertIn(sel, num_rule, sel)
        # 深色主题仍提供柔和背景层次
        dark = _between("@media (prefers-color-scheme: dark) {", "dialog, .vpop", CSS)
        self.assertIn("--surface-1:", dark)
        self.assertIn("--surface-2:", dark)
        self.assertIn("--surface-3:", dark)

    def test_nested_borders_replaced_by_surface_layers(self):
        root = _block(":root")
        for decl in ("--surface-1:", "--surface-2:", "--surface-3:", "color-mix(in srgb, var(--text) 3%, var(--panel))"):
            self.assertIn(decl, root, decl)
        # 弹窗：外层去边框，输入控件默认无描边，靠底色和聚焦环反馈
        self.assertIn("border: 0", _block("dialog"))
        inputs = CSS[CSS.index("  dialog input, dialog select, dialog textarea"):]
        inputs = inputs[:inputs.index("}") + 1]
        self.assertIn("border: 1px solid transparent", inputs)
        self.assertIn("background: var(--surface-1)", inputs)
        self.assertIn("dialog input:focus", CSS)
        self.assertIn("box-shadow: var(--focus-ring)", CSS)
        # 工作台 / 检查器 / 任务卡去掉重复描边与内层分隔线
        self.assertIn("border-bottom: 0", _block(".wb-head"))
        self.assertIn("border: 0", _block(".wb-tabs"))
        self.assertIn("border: 0", _block(".wb-close"))
        self.assertIn("var(--card-line)", _block(".wb-task"))
        self.assertIn("background: var(--card-bg)", _block(".wb-task"))
        self.assertIn("var(--card-line)", _block(".tcard"))
        self.assertIn("box-shadow: var(--shadow-xs)", _block(".wbtab.on"))
        self.assertIn("box-shadow: inset 3px 0 0 var(--accent)", _block(".wb-task.sel"))
        self.assertIn("box-shadow: inset 3px 0 0 var(--accent)", _block(".tcard.sel"))
        self.assertIn("var(--card-line)", _block(".wb-diff-head"))
        self.assertIn("var(--card-line)", _block(".wb-diff-box"))
        self.assertIn("border-bottom: 0", _block(".wb-diff-file"))
        self.assertIn("border: 0", _block(".wb-tag"))
        self.assertIn("border: 0", _block(".wb-error"))
        self.assertIn("var(--card-line)", _block(".card"))
        self.assertIn("var(--card-line)", _block(".pcard"))
        # 原有检查器/窄屏抽屉布局约束保持不变
        self.assertIn("#wbInspector { grid-column: 3; grid-row: 3;", HTML)
        self.assertIn("body.wb-open #wbInspector { display: flex; }", HTML)
        self.assertIn("body.wb-open { grid-template-columns: var(--sidebar-w) minmax(0,1fr) var(--wb-w); }", HTML)

    def test_interaction_feedback_and_fixed_state_colors(self):
        root = _block(":root")
        self.assertIn("--dur-fast: 120ms", root)
        self.assertIn("--state-ok: var(--idle)", root)
        self.assertIn("--state-warn: var(--ask)", root)
        self.assertIn("--state-danger: var(--quota)", root)
        self.assertIn("--state-info: var(--busy)", root)
        self.assertIn("--state-off: var(--off)", root)
        # 120ms 柔和过渡覆盖按钮与主要交互块
        btn = _block("button")
        self.assertIn("transition: background var(--dur-fast) var(--ease)", btn)
        trans = CSS[CSS.index("  .tab, .sbagent, .sbitem"):]
        trans = trans[:trans.index("}") + 1]
        for sel in (".wb-task", ".wb-file", ".wbtab", "input", "select", "textarea"):
            self.assertIn(sel, trans, sel)
        # hover 中性反馈；品牌色只突出主操作
        self.assertNotIn("--accent", _block("button:hover"))
        for sel in (".wb-task:hover", ".card:hover", ".pcard:hover", ".pcitem:hover", ".sbpendbtn:hover"):
            self.assertNotIn("--accent", _block(sel), sel)
        self.assertIn("var(--accent)", _block("button.primary"))
        self.assertIn("var(--accent)", _block("button.primary:hover"))
        self.assertIn("var(--accent)", _block(".sbempty button"))
        self.assertIn("var(--accent)", _block(".sbnosession .sbnewbtn"))
        # active / disabled / focus-visible 统一
        self.assertIn("button:active:not(:disabled)", CSS)
        self.assertIn(".wb-task:active", CSS)
        self.assertIn(".wb-file:active", CSS)
        self.assertIn(".wbtab:active", CSS)
        disabled = _block("button:disabled")
        self.assertIn("cursor: not-allowed", disabled)
        self.assertIn("dialog input:disabled", CSS)
        focus = CSS[CSS.index("  button:focus-visible"):]
        focus = focus[:focus.index("}") + 1]
        for token in ("button:focus-visible", ".tab:focus-visible", ".wbtab:focus-visible",
                      ".wb-task:focus-visible", ".wb-file:focus-visible", "input:focus-visible",
                      "select:focus-visible", "textarea:focus-visible"):
            self.assertIn(token, focus, token)
        # 状态色语义固定并落到关键提示
        self.assertIn("var(--state-danger)", _block(".field-err"))
        self.assertIn("var(--state-danger)", _block(".wb-error"))
        self.assertIn("var(--state-danger)", _block(".wb-task-ci.err"))
        self.assertIn("var(--state-ok)", _block(".wb-fstat.A"))
        self.assertIn("var(--state-danger)", _block(".wb-fstat.D"))
        self.assertIn("var(--state-warn)", _block(".wb-fstat.M"))
        self.assertIn("var(--state-warn)", _block(".lbl.ask"))
        self.assertIn(".lbl.quota { color: var(--state-danger); }", CSS)

    def test_home_and_empty_state_spacing_and_primary_guide(self):
        # 首页留白与柔和层次
        self.assertIn("padding: 16px 20px", _block("#homeLeft"))
        self.assertIn("padding: 14px 16px", _block("#hqScreen, #hqConv"))
        self.assertIn("var(--card-line)", _block("#hqScreen, #hqConv"))
        self.assertIn("background: var(--card-bg)", _block("#hqScreen, #hqConv"))
        self.assertIn("var(--card-line)", _block(".chief-hint-card"))
        self.assertIn("margin: 16px 0 8px", _block("#chiefHeadRow"))
        # 侧栏空项目/空会话引导用主操作色
        self.assertIn("background: var(--accent)", _block(".sbempty button"))
        self.assertIn("display: flex", _block(".sbnosession"))
        # 空状态排版与主操作按钮
        empty = _block(".empty")
        for decl in ("display: flex", "flex-direction: column", "min-height:", "gap: 10px",
                     "padding: 48px 24px", "font-size: var(--fs-body)"):
            self.assertIn(decl, empty, decl)
        self.assertIn("max-width: 46ch", _block(".empty .empty-msg"))
        actions = CSS[CSS.index("  .empty .empty-actions {"):]
        actions = actions[:actions.index("}") + 1]
        self.assertIn("justify-content: center", actions)
        self.assertIn("padding: 7px 18px", _block(".empty .empty-actions .primary"))
        # 静态首屏与 JS 运行时空状态都使用同一套引导结构
        static_screen = _between('<pre id="screen">', "</pre>", HTML)
        self.assertIn('class="empty empty-guide"', static_screen)
        self.assertIn('class="empty-msg"', static_screen)
        self.assertIn('class="empty-actions"', static_screen)
        self.assertIn('class="primary" onclick="openAgent()"', static_screen)
        for fn in ("emptyScreenHtml", "neverStartedHtml", "stoppedEmptyHtml", "runningEmptyHtml"):
            body = HTML[HTML.index("function " + fn):]
            body = body[:body.index("\n}", 0) + 1]
            self.assertIn("empty-guide", body, fn)
        self.assertIn('<div class="empty-actions" style="margin-top:10px"><button class="primary"', HTML)
        # 运行时 emptyScreenHtml 的轻量输出（不新增 i18n 键）
        m = re.search(r"function emptyScreenHtml\(msg\) \{.*?\n\}", HTML, flags=re.S)
        self.assertIsNotNone(m)
        js = r"""
function esc(s) { return String(s == null ? "" : s); }
function tr(s) { return s; }
""" + m.group(0) + r"""
console.log(JSON.stringify(emptyScreenHtml("这个项目还没有会话")));
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        out = json.loads(r.stdout.strip().splitlines()[-1])
        for token in ("empty-guide", "empty-msg", "empty-actions", 'class="primary"',
                      "这个项目还没有会话", "＋ 新会话", "openAgent()"):
            self.assertIn(token, out, token)

    def test_concentric_radii_theme_layers_topbar_terminal_and_title_tracking(self):
        root = _block(":root")
        for decl in ("--radius-card: 12px", "--radius-control: 8px", "--radius-badge: 6px",
                     "--tracking-title: -0.015em", "--bg: #f5f3ef", "--panel: #fff",
                     "--card-bg: #fff", "--card-line: color-mix(in srgb, var(--text) 7%, transparent)"):
            self.assertIn(decl, root, decl)
        dark = _between("@media (prefers-color-scheme: dark) {", "dialog, .vpop", CSS)
        for decl in ("--bg: #171718", "--card-bg: #27272c", "--card-line: rgba(255,255,255,.07)",
                     "inset 0 1px 0 rgba(255,255,255,.06)"):
            self.assertIn(decl, dark, decl)
        # 卡片 12px + 极淡描边 + 抬高层；按钮/输入 8px；徽章 6px
        for sel in (".card", ".pcard", ".pcitem", ".wb-task", ".tcard", ".wb-diff-head", ".wb-diff-box",
                    ".chief-hint-card", ".term-wrap", "#hqScreen, #hqConv"):
            block = _block(sel)
            self.assertIn("var(--radius-card)", block, sel)
            self.assertIn("var(--card-line)", block, sel)
            self.assertIn("var(--card-bg)", block, sel)
            self.assertIn("var(--card-shadow)", block, sel)
        self.assertIn("border-radius: var(--radius-control)", _block("button"))
        for decl in ("#input {", "#hqInput {", "#labelInput {", ".pcfilters select {", ".pcdetail textarea {"):
            seg = CSS[CSS.index("  " + decl):]
            seg = seg[:seg.index("}") + 1]
            self.assertIn("var(--radius-control)", seg, decl)
        for sel in (".tag", ".vstate", ".qstate", ".sbtag", ".pccat", ".wb-tag", ".wb-count, .wb-badge",
                    ".sbcount", ".pendcard .prisk", ".rv-badge-stale", ".slashitem .stag"):
            self.assertIn("var(--radius-badge)", _block(sel), sel)
        # 顶栏次要按钮降噪 + 主终端四周 10-12px 呼吸内边距
        header_btn = _block("header button:not(.primary)")
        self.assertIn("background: transparent", header_btn)
        self.assertIn("border-color: color-mix", header_btn)
        self.assertIn("background: var(--surface-hover)", _block("header button:not(.primary):hover"))
        self.assertRegex(CSS, r"#termWrap,\s*#hqTermWrap\s*\{[^}]*padding:\s*10px 12px")
        # 标题微负字距
        for sel in ("header h1", "h2", "dialog h2", "dialog h3", "#drawer h3"):
            self.assertIn("letter-spacing: var(--tracking-title)", _block(sel), sel)

    def test_dom_ids_pure_markers_and_style_budget_guards_intact(self):
        self.assertEqual(HTML.count("// PURE-BEGIN"), 1)
        self.assertEqual(HTML.count("// PURE-END"), 1)
        for id_ in ("screen", "home", "homeLeft", "wbInspector", "wbInspectorBody", "dTask", "dAgent",
                    "dSettings", "drawer", "splitPane", "tasks", "toast"):
            self.assertIn(f'id="{id_}"', HTML, id_)
        self.assertEqual(CSS.count("{"), CSS.count("}"), "CSS 花括号不平衡")
        self.assertLessEqual(len(CSS.encode("utf-8")), MAX_STYLE_BYTES, "内联样式超预算")
        # 防止变量只定义不落地：关键交互/布局规则必须引用新变量
        self.assertGreaterEqual(CSS.count("var(--fs-"), 80)
        self.assertGreater(CSS.count("var(--dur-fast)"), 10)
        self.assertGreater(CSS.count("var(--surface-"), 30)


if __name__ == "__main__":
    unittest.main()
