"""v1.5.3 前端：Orca 风格极薄底栏 + 两级额度浮层 + 侧栏厂商 CLI 内联 SVG 图标。"""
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


class V153UiTest(unittest.TestCase):
    def test_inline_svg_icons_for_four_vendors_and_fallback(self):
        self.assertIn("function vendorIconSvg(key, size)", HTML)
        for key, color in (("claude", "#D97757"), ("agy", "linearGradient"), ("codex", "#10A37F"), ("ollama", "circle")):
            self.assertIn(f'if (k === "{key}")', HTML)
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node")
        tmp = Path(tempfile.mkdtemp(prefix="v153-icons-", dir=str(util.TMPBASE)))
        try:
            js = tmp / "check.js"
            js.write_text(r'''
const fs = require("fs");
const html = fs.readFileSync(process.argv[2], "utf8");
const li = html.match(/\/\/ I18N-BEGIN[\s\S]*?\/\/ I18N-END/);
eval(li[0]);
const m = html.match(/\/\/ PURE-BEGIN[\s\S]*?\/\/ PURE-END/);
eval(m[0]);
LANG = "zh";
const out = {};
out.icons = {};
for (const k of ["claude", "agy", "codex", "ollama"]) {
  const s = vendorIconSvg(k, 16);
  out.icons[k] = {svg: s.includes("<svg"), cls: s.includes("vsvg-" + k), path: /<(path|circle)/.test(s)};
}
out.fallback = vendorIconSvg("unknown", 16).includes("vsvg-default");
out.usedMax = vendorUsedPct({windows: [{used_pct: 20}, {used_pct: 99}]});
out.usedQuota = vendorUsedPct({state: "quota", windows: []});
out.usedBalance = vendorUsedPct({balance: {available: true, remaining: 25, allowance: 100}});
out.tones = [quotaUsedTone(10), quotaUsedTone(60), quotaUsedTone(84), quotaUsedTone(85), quotaUsedTone(null)];
const now = new Date(2026, 11, 29, 12, 0, 0).getTime();
const r = Math.floor(now / 1000) + 2 * 86400 + 4 * 3600 + 600;
out.countdown = vendorCountdownText(r, now);
out.countdownPast = vendorCountdownText(Math.floor(now / 1000) - 10, now);
out.summary = vendorRowSummary({windows: [
  {name: "5h", family_label: "Gemini", used_pct: 43, resets_at: r},
  {name: "weekly", family_label: "Claude", used_pct: 80, resets_at: r}]}, now);
out.agentKeys = [agentVendorKey({kind: "claude"}), agentVendorKey({provider: "agy"}), agentVendorKey({kind: "x"})];
out.sideIcon = sidebarAgentIcon({kind: "codex"}).includes("vsvg-codex");
console.log(JSON.stringify(out));
''', encoding="utf-8")
            rj = subprocess.run([node, str(js), str(ROOT / "ui.html")], capture_output=True, text=True, timeout=30)
            self.assertEqual(rj.returncode, 0, rj.stderr[-1200:])
            got = json.loads(rj.stdout.strip().splitlines()[-1])
            for k in ("claude", "agy", "codex", "ollama"):
                self.assertTrue(got["icons"][k]["svg"], k)
                self.assertTrue(got["icons"][k]["cls"], k)
                self.assertTrue(got["icons"][k]["path"], k)
            self.assertTrue(got["fallback"])
            self.assertEqual(got["usedMax"], 99)
            self.assertEqual(got["usedQuota"], 100)
            self.assertEqual(got["usedBalance"], 75)
            self.assertEqual(got["tones"], ["ok", "warn", "warn", "danger", "unknown"])
            self.assertEqual(got["countdown"], "2天4小时")
            self.assertEqual(got["countdownPast"], "即将重置")
            self.assertTrue(got["summary"].startswith("Gemini/Claude · "))
            self.assertEqual(got["agentKeys"], ["claude", "agy", ""])
            self.assertTrue(got["sideIcon"])
        finally:
            util.safe_rmtree(tmp)

    def test_sidebar_icons_keep_status_text_and_sbdot(self):
        self.assertIn("function sidebarAgentIcon(a)", HTML)
        self.assertIn("function agentVendorKey(a)", HTML)
        sb = HTML.split("function renderSidebar()", 1)[1].split("function toggleArchived()", 1)[0]
        self.assertIn("sidebarAgentIcon(a)", sb)
        self.assertRegex(sb, r'<span class="sbcli[^"]*"[^>]*>\$\{sidebarAgentIcon\(a\)\}<span class="sbdot \$\{agentDot\(a\)\}"></span></span>')
        # 右侧状态文案保留（agentSub/statusText 仍在会话行）
        self.assertIn("${esc(agentSub(a))}", sb)
        self.assertIn("statusText(a.st, a.status_label)", sb)
        self.assertRegex(HTML, r"\.sbcli\s*>\s*\.sbdot\s*\{[^}]*position:\s*absolute;")
        self.assertRegex(HTML, r"\.sbcli\s*\{[^}]*position:\s*relative;")

    def test_thin_bottom_quota_strip_structure(self):
        self.assertIn("function renderTermQuotaStrip(bar)", HTML)
        strip = HTML.split("function renderTermQuotaStrip(bar)", 1)[1].split("function refreshQuotaStrip()", 1)[0]
        self.assertIn("vendorIconSvg(k, 13)", strip)
        self.assertIn('class="qstrip"', strip)
        self.assertIn("openQuotaPop()", strip)
        self.assertIn("tr(\"已用\")", strip)
        self.assertIn(">↻</button>", strip)
        self.assertIn("function refreshQuotaStrip()", HTML)
        # 终端视图底栏压到 ~28px（14px 按键栏 + 14px 额度条）
        self.assertRegex(HTML, r"body\.view-term #keys\s*\{[^}]*padding:\s*0 10px;")
        self.assertRegex(HTML, r"body\.view-term #keys button\s*\{[^}]*padding:\s*0 5px;")
        self.assertRegex(HTML, r"body\.view-term #statusbar\s*\{[^}]*padding:\s*0 10px;")
        # 旧 #statusbar / #vendorPop 保留
        self.assertIn('id="statusbar"', HTML)
        self.assertIn('id="vendorPop"', HTML)
        self.assertIn("function renderVendorBar(vendors)", HTML)
        self.assertIn("function openVendorPop(key)", HTML)

    def test_two_level_quota_popovers_and_close(self):
        self.assertIn('id="quotaPop" class="qpop"', HTML)
        self.assertIn('id="quotaDetail" class="qdetail"', HTML)
        self.assertIn("function quotaRowHtml(k, v)", HTML)
        self.assertIn("function quotaDetailHtml(key, v)", HTML)
        self.assertIn("function openQuotaPop(keepKey)", HTML)
        self.assertIn("function openQuotaDetail(key)", HTML)
        self.assertIn("function closeQuotaPop()", HTML)
        row = HTML.split("function quotaRowHtml(k, v)", 1)[1].split("function quotaDetailHtml", 1)[0]
        self.assertIn("vendorIconSvg(k, 18)", row)
        self.assertIn("class=\"qbarline\"", row)
        self.assertIn("class=\"qpct\"", row)
        self.assertIn("class=\"qarrow\">›", row)
        detail = HTML.split("function quotaDetailHtml(key, v)", 1)[1].split("function markQuotaRow", 1)[0]
        self.assertIn("vendorIconSvg(key, 18)", detail)
        self.assertIn("vendorWindowName(w.name)", detail)
        self.assertIn("quotaUsedTone(u)", detail)
        self.assertIn("vendorCountdownText(w.resets_at", detail)
        self.assertIn("tr(\"已用\")", detail)
        self.assertIn("vendorAgeText(v.as_of", detail)
        self.assertIn("qdrefresh", detail)
        self.assertIn("↻", detail)
        op = HTML.split("function openQuotaDetail(key)", 1)[1].split("function closeQuotaPop()", 1)[0]
        self.assertIn("row.onclick", op)
        self.assertIn("row.onmouseenter", op)
        self.assertIn("positionQuotaDetail()", op)
        pos = HTML.split("function positionQuotaDetail()", 1)[1].split("function openQuotaDetail(key)", 1)[0]
        self.assertIn("pr.right + 6", pos)
        self.assertIn("pr.bottom + 6", pos)
        self.assertIn("let left = pr.right + 6", pos)
        self.assertIn("top = Math.min(vh - dh - 8, pr.bottom + 6)", pos)
        # 点外部 / Esc 关闭
        self.assertRegex(HTML, r'document\.addEventListener\("click", e => \{[\s\S]*?if \(!quotaPopOpen\) return;[\s\S]*?closeQuotaPop\(\);')
        self.assertRegex(HTML, r'document\.addEventListener\("keydown", e => \{[\s\S]*?closeVendorPop\(\);[\s\S]*?if \(quotaPopOpen\) \{ closeQuotaPop\(\); return; \}')
        # 浅/深色走主题变量
        self.assertIn(".qpop { position: fixed; z-index: 66;", HTML)
        self.assertIn("background: var(--panel); border: 1px solid var(--line);", HTML)

    def test_new_v153_strings_have_english(self):
        for k in ("已用", "点击查看额度详情", "额度详情", "模型家族额度", "即将重置", "{}天{}小时", "{}小时{}分", "{}分钟"):
            self.assertTrue(EN.get(k), k)
            self.assertNotRegex(EN[k], HAN, k)
        for k, n in (("{}天{}小时", 2), ("{}小时{}分", 2), ("{}分钟", 1)):
            self.assertEqual(len(re.findall(r"\{\}", k)), n, k)
            self.assertEqual(len(re.findall(r"\{\}", EN[k])), n, k)

    def test_inline_script_parses(self):
        scripts = re.findall(r"<script(?:\s[^>]*)?>(.*?)</script>", HTML, re.S)
        self.assertGreaterEqual(len(scripts), 3)
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node")
        tmp = Path(tempfile.mkdtemp(prefix="v153-ui-js-", dir=str(util.TMPBASE)))
        try:
            p = tmp / "ui-inline.js"
            p.write_text(scripts[-1], encoding="utf-8")
            r = subprocess.run([node, "--check", str(p)], capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 0, r.stderr[-1000:])
        finally:
            util.safe_rmtree(tmp)


if __name__ == "__main__":
    unittest.main()
