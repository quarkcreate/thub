"""v2.7.2 顶栏与侧栏统一「新建项目 + 新会话」：移除顶栏新任务大蓝按钮，保留 #dTask/⌘K/检查器能力。"""
import re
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


class TopbarActionsTest(unittest.TestCase):
    def test_header_has_compact_new_project_and_primary_new_session_only(self):
        header = _between("<header>", "</header>")
        # 顶栏不再有「+ 新任务」大蓝按钮
        self.assertNotIn("openTask()", header)
        self.assertNotIn("＋ 新任务", header)
        # 顶栏两个清晰入口：紧凑新建项目 + 主色新会话
        self.assertIn('id="topNewProjectBtn"', header)
        self.assertIn('onclick="openProject()"', header)
        self.assertIn("＋ 新建项目", header)
        self.assertIn('id="topNewAgentBtn"', header)
        self.assertIn('onclick="openAgent()"', header)
        self.assertIn("＋ 新会话", header)
        proj_btn = header[header.index('id="topNewProjectBtn"'):header.index('id="topNewAgentBtn"')]
        self.assertNotIn("primary", proj_btn, "新建项目应为紧凑次按钮")
        self.assertRegex(header, r'<button[^>]*id="topNewAgentBtn"[^>]*class="primary"[^>]*onclick="openAgent\(\)"', "新会话应为主色按钮")
        # 原有检查器/任务板入口仍在
        for id_ in ("taskSummary", "pendingCenterBtn", "wbInspectorBtn", "moreBtn"):
            self.assertIn(f'id="{id_}"', header, id_)
        # 顶栏按钮继续使用紧凑样式（#371）
        btn = re.search(r"(?m)^  header button\s*\{([^}]*)\}", CSS).group(1)
        for decl in ("padding: 4px 9px", "min-height: 0", "font-size: 12.5px"):
            self.assertIn(decl, btn, decl)

    def test_sidebar_keeps_both_new_project_and_new_session(self):
        side = _between('<aside id="sidebar">', "</aside>")
        self.assertIn('id="sbNew"', side)
        self.assertIn('onclick="openProject()"', side)
        self.assertIn("＋ 新建项目", side)
        self.assertIn('id="sbNewAgent"', side)
        self.assertIn('onclick="openAgent()"', side)
        self.assertIn("＋ 新会话", side)
        self.assertIn('id="sbNewAgent" class="primary" onclick="openAgent()"', side)
        # 空项目/空会话的原动态入口也保留
        self.assertIn('class="hint sbempty sbnosession"', HTML)
        empty_row = HTML[HTML.index('class="hint sbempty sbnosession"'):]
        self.assertIn("openAgent()", empty_row[:400])
        css = CSS[CSS.index("#sbNew {"):]
        self.assertIn("#sbNewAgent { margin: 0 9px 8px; }", css)
        self.assertIn("body.sidebar-collapsed #sbNewAgent { display: none; }", css)

    def test_new_task_capabilities_still_available(self):
        # #dTask 弹窗、openTask、⌘K 命令面板、检查器底层能力保留
        task_dlg = _between('<dialog id="dTask">', "</dialog>")
        for id_ in ("tTitle", "tTo", "tWorkspace", "tDepends"):
            self.assertIn(f'id="{id_}"', task_dlg, id_)
        self.assertIn("function openTask()", HTML)
        self.assertIn('add("new-task", tr("＋ 新任务"), () => openTask());', HTML)
        self.assertIn('add("new-agent", tr("＋ 新会话"), () => openAgent());', HTML)
        self.assertIn('id="cmdPalette"', HTML)
        self.assertIn('id="cmdPaletteInput"', HTML)
        self.assertIn("function cmdPaletteActionItems()", HTML)
        self.assertIn('id="wbInspector"', HTML)
        self.assertIn("function toggleWorkbenchInspector", HTML)
        # 任务 API 入口未动（ui.py 不在本次改动范围内）
        self.assertIn("openTask", HTML)
        self.assertIn("/api/act", HTML)

    def test_dom_ids_pure_markers_and_budget_intact(self):
        self.assertEqual(HTML.count("// PURE-BEGIN"), 1)
        self.assertEqual(HTML.count("// PURE-END"), 1)
        for id_ in ("screen", "home", "homeLeft", "sidebar", "header", "dTask", "dAgent", "dSettings",
                    "dModel", "cmdPalette", "wbInspector", "tabs", "ahead", "sbNew", "sbNewAgent",
                    "topNewProjectBtn", "topNewAgentBtn", "toast"):
            if id_ == "header":
                self.assertIn("<header>", HTML)
            else:
                self.assertIn(f'id="{id_}"', HTML, id_)
        self.assertEqual(CSS.count("{"), CSS.count("}"), "CSS 花括号不平衡")
        self.assertLessEqual(len(CSS.encode("utf-8")), MAX_STYLE_BYTES, "内联样式超预算")
        self.assertLessEqual(HTML.count("\n") + 1, MAX_HTML_LINES, "ui.html 行数超预算")


if __name__ == "__main__":
    unittest.main()
