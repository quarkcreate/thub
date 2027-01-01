"""#332 v1.5.2 前端：切换模型弹窗「思考强度」下拉（仅支持 efforts 的厂商显示）、effort 透传、状态栏/标签 tooltip、英文文案。"""
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import util

ROOT = util.ROOT
HTML = (ROOT / "ui.html").read_text(encoding="utf-8")
EN = json.loads((ROOT / "lang" / "en.json").read_text(encoding="utf-8"))
HAN = re.compile("[\u4e00-\u9fff]")


class V152UiTest(unittest.TestCase):
    def test_model_dialog_has_effort_select_default_hidden(self):
        dialog = HTML.split('<dialog id="dModel">', 1)[1].split("</dialog>", 1)[0]
        self.assertIn("思考强度", dialog)
        self.assertIn('id="mEffortRow"', dialog)
        self.assertRegex(dialog, r'id="mEffortRow"[^>]*style="display:\s*none"')
        sel = dialog.split('id="mEffort"', 1)[1].split("</select>", 1)[0]
        for val, label in (("", "默认"), ("low", "低"), ("medium", "中"), ("high", "高")):
            self.assertRegex(sel, rf'<option value="{val}"[^>]*>{label}</option>')

    def test_effort_helpers_only_show_supported_providers(self):
        self.assertIn("const EFFORT_LEVELS = [\"low\", \"medium\", \"high\"]", HTML)
        self.assertIn("function providerEfforts(provider)", HTML)
        self.assertIn("Array.isArray(raw)", HTML)
        self.assertIn("return raw === true ? EFFORT_LEVELS.slice() : [];", HTML)
        self.assertRegex(HTML, r"function fillModelEffort\(provider, current\) \{[\s\S]*?const levels = providerEfforts\(provider\);[\s\S]*?if \(!levels\.length\) \{[\s\S]*?row\.style\.display = \"none\";[\s\S]*?sel\.value = \"\";[\s\S]*?row\.style\.display = \"block\";")
        self.assertRegex(HTML, r"function fillModelEffort\(provider, current\) \{[\s\S]*?levels\.map\(v => `<option value=\"\$\{esc\(v\)\}\"\$\{v === cur \? \" selected\" : \"\"\}>")
        self.assertIn("fillModelEffort((P || []).find(x => x.id === $(\"mProv\").value) || {}, ae);", HTML)
        self.assertIn("fillModelEffort((P || []).find(x => x.id === $(\"mProv\").value) || {}, prevEffort);", HTML)

    def test_effort_value_submitted_and_status_tooltips(self):
        self.assertIn("const effort = providerEfforts(p).length && $(\"mEffort\") ? String($(\"mEffort\").value || \"\") : \"\";", HTML)
        self.assertIn('actRes({act: "model_switch", name, provider, model, effort}', HTML)
        self.assertIn("function agentEffort(a)", HTML)
        self.assertIn("function effortTooltip(a)", HTML)
        # 状态栏 + 顶部标签 + 标签页/侧栏 tooltip
        self.assertIn('if (effort) items.push(`${tr("思考强度")} ${esc(effortLabel(effort))}`);', HTML)
        self.assertIn('title="${esc(effortTooltip(a))}">${esc(tr("思考强度"))} ${esc(effortLabel(effort))}', HTML)
        self.assertIn("title=\"${esc([dispTip(a), disp(a), effortTooltip(a)].filter(Boolean).join(\"\\n\"))}\"", HTML)
        self.assertIn('effortTooltip(a) ? "\\n" + effortTooltip(a) : ""', HTML)
        self.assertIn('${ae ? " · " + effortTooltip(a) : ""}', HTML)

    def test_new_effort_strings_have_english(self):
        for k in ("思考强度", "思考强度：{}", "低", "中", "高", "默认"):
            self.assertTrue(EN.get(k), k)
            self.assertNotRegex(EN[k], HAN, k)
        self.assertEqual(EN["思考强度：{}"].count("{}"), 1)

    def test_terminal_wrapper_padding_and_fit_clamp(self):
        self.assertRegex(HTML, r"#termWrap,\s*#hqTermWrap\s*\{[^}]*padding:\s*6px 8px 8px")
        self.assertRegex(HTML, r"\.term-host\s*\{[^}]*padding:\s*0\s*;")
        fit = HTML.split("function ptyFitNow(seq)", 1)[1].split("function ptyFitAfterLayout(seq)", 1)[0]
        self.assertIn("ptyFit.fit()", fit)
        self.assertIn("e.host.clientHeight", fit)
        self.assertIn("paddingBottom", fit)
        self.assertIn("Math.floor(availH / cellH)", fit)
        self.assertRegex(fit, r"if \(ptyTerm\.cols > maxCols \|\| ptyTerm\.rows > maxRows\) \{[\s\S]*?"
                              r"ptyTerm\.resize\(Math\.min\(ptyTerm\.cols, maxCols\), Math\.min\(ptyTerm\.rows, maxRows\)\)")
        self.assertIn("ptyClampCols(ptyTerm.cols)", fit)
        self.assertIn("ptyClampRows(ptyTerm.rows)", fit)
        # 只有 cols/rows 变化才发 resize
        self.assertIn('(cols !== ptySentCols || rows !== ptySentRows)', fit)
        self.assertRegex(fit, r'ptyWs\.send\(JSON\.stringify\(\{type: "resize", cols, rows\}\)\)')

    def test_terminal_refit_after_fonts_and_ready_with_delay(self):
        self.assertIn("function ptyFitAfterLayout(seq)", HTML)
        helper = HTML.split("function ptyFitAfterLayout(seq)", 1)[1].split("function ptyCreateTerminal", 1)[0]
        self.assertIn("ptyFitNow(seq);", helper)
        self.assertRegex(helper, r"ptyLayoutFitTimer = setTimeout\(\(\) => \{[\s\S]*?ptyFitNow\(seq\);[\s\S]*?\}, 150\);")
        self.assertIn("clearTimeout(ptyLayoutFitTimer)", HTML)
        self.assertIn("document.fonts.ready.then(() => {", HTML)
        fonts = HTML.split("document.fonts.ready.then(() => {", 1)[1].split("});", 1)[0]
        self.assertIn("ptyFitAfterLayout(ptyConnSeq)", fonts)
        onmsg = HTML.split("function ptyOnMessage", 1)[1].split("function ptyOpenWs", 1)[0]
        self.assertIn("ptyFitAfterLayout(seq);", onmsg)
        # 不再在 ready 分支里只做一次同步 fit
        self.assertNotRegex(onmsg, r'ptyClearReadonlyNotice\(home\);\s*ptyFitNow\(seq\);')

    def test_terminal_shift_enter_sends_esc_cr(self):
        self.assertIn("term.attachCustomKeyEventHandler(ev => {", HTML)
        term = HTML.split("function ptyCreateTerminal", 1)[1].split("function ptyOnMessage", 1)[0]
        handler = term.split("term.attachCustomKeyEventHandler(ev => {", 1)[1].split("});", 1)[0]
        self.assertIn('ev.key === "Enter" && ev.shiftKey && !ev.ctrlKey && !ev.metaKey && !ev.altKey', handler)
        self.assertIn('if (ev.type === "keydown") {', handler)
        self.assertIn("ev.preventDefault();", handler)
        self.assertIn('ptyWriteText("\\x1b\\r")', handler)
        self.assertIn("return false;", handler)
        self.assertIn("if (ptyTerm === term && !ptyReadonly)", handler)
        self.assertIn("return true;", handler)

    def test_terminal_view_hides_duplicate_iterm_hint(self):
        self.assertIn("body.view-term #itermHint { display: none !important; }", HTML)
        # 默认/项目页的提示逻辑保留（#231），仅在真终端视图里用 CSS 隐藏重复入口
        self.assertIn("function renderItermHint(it)", HTML)
        self.assertIn('id="itermHeaderBtn"', HTML)

    def test_session_bar_and_tabs_tightened(self):
        self.assertRegex(HTML, r"#ahead\s*\{[^}]*padding:\s*3px 10px;")
        self.assertRegex(HTML, r"#tabs\s*\{[^}]*padding:\s*3px 10px;")
        self.assertRegex(HTML, r"\.tab\s*\{[^}]*padding:\s*2px 8px;")
        # 矮屏覆盖也不再恢复大 padding
        self.assertRegex(HTML, r"#ahead\s*\{\s*flex-wrap:\s*nowrap;\s*overflow-x:\s*auto;\s*padding:\s*3px 10px;\s*\}")
        self.assertNotIn("padding: 6px 12px", HTML)
        self.assertNotIn("#ahead { flex-wrap: nowrap; overflow-x: auto; padding: 6px 10px; }", HTML)

    def test_term_view_compact_bottom_bars(self):
        # 终端视图下 #keys 与 #statusbar 压成紧凑单行
        self.assertRegex(HTML, r"body\.view-term #keys\s*\{[^}]*flex-wrap:\s*nowrap;")
        self.assertRegex(HTML, r"body\.view-term #keys\s*\{[^}]*padding:\s*1px 10px;")
        self.assertRegex(HTML, r"body\.view-term #keys button\s*\{[^}]*padding:\s*1px 6px;")
        self.assertRegex(HTML, r"body\.view-term #statusbar\s*\{[^}]*flex-wrap:\s*nowrap;")
        self.assertRegex(HTML, r"body\.view-term #statusbar\s*\{[^}]*white-space:\s*nowrap;")
        self.assertRegex(HTML, r"body\.view-term #statusbar\s*\{[^}]*padding:\s*0 10px 1px;")

    def test_term_view_statusbar_minimal_quota_and_title(self):
        # 极简额度徽章：不带恢复时间；完整明细放 title；agy 刷新额度保留为 ↻
        self.assertIn("function statusQuotaItems(a, th)", HTML)
        quota = HTML.split("function statusQuotaItems(a, th)", 1)[1].split("function statusTitleText", 1)[0]
        self.assertIn("limitHtml(label, 100 - v.used, null)", quota)
        self.assertIn("limitHtml(label, b.remaining, null)", quota)
        self.assertIn("balanceItems(bal, th, true)", quota)
        self.assertIn("function statusTitleText(items)", HTML)
        rs = HTML.split("function renderStatus(a, target, thresholds)", 1)[1].split("function setDeliverd", 1)[0]
        self.assertIn('const tid = target || "statusbar";', rs)
        self.assertIn('if (tid === "statusbar" && viewMode === "term")', rs)
        self.assertIn("statusQuotaItems(a, th)", rs)
        self.assertIn("statusTitleText(items)", rs)
        self.assertIn("bar.title = full", rs)
        self.assertIn("refreshAgyUsage()", rs)
        self.assertIn(">↻</button>", rs)
        # 对话/原始视图保留完整明细渲染
        self.assertIn('bar.innerHTML = items.map(x => `<span>${x}</span>`).join(\'<span class="sep">·</span>\');', rs)
        self.assertIn("bar.removeAttribute(\"title\")", rs)
        # 切视图会立即重排状态栏内容
        av = HTML.split("function applyViewMode(m, home)", 1)[1].split("function setView(m)", 1)[0]
        self.assertIn("renderStatus(selectedStatusAgent(S.agents, sel));", av)
        self.assertIn("function setView(m) {\n  return applyViewMode(m, false);\n}", HTML)
        self.assertIn("limitHtml(label, b.remaining, compact ? null : b.reset)", HTML)
        self.assertIn("limitHtml(`${tr(\"余额\")} ${bal.remaining} ${bal.currency || \"\"}`, pct, compact ? null : bal.resets_at)", HTML)

    def test_inline_script_parses(self):
        scripts = re.findall(r"<script(?:\s[^>]*)?>(.*?)</script>", HTML, re.S)
        self.assertGreaterEqual(len(scripts), 3)
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node")
        tmp = Path(tempfile.mkdtemp(prefix="v152-ui-js-", dir=str(util.TMPBASE)))
        try:
            p = tmp / "ui-inline.js"
            p.write_text(scripts[-1], encoding="utf-8")
            r = subprocess.run([node, "--check", str(p)], capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 0, r.stderr[-1000:])
        finally:
            util.safe_rmtree(tmp)


if __name__ == "__main__":
    unittest.main()
