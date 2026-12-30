"""v1.7.0 前端：双终端分屏对照（Cmd+\\ / 只读副屏 2s 刷新）+ 后台原生通知（hidden 时非 ask -> ask）。"""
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


class V170UiTest(unittest.TestCase):
    def test_split_pane_dom_and_comfortable_layout(self):
        keys = HTML.split('<div id="keys">', 1)[1].split("</div>", 1)[0]
        self.assertIn('id="splitBtn"', keys)
        self.assertIn('onclick="toggleSplitPane()"', keys)
        self.assertIn('aria-pressed="false"', keys)
        self.assertIn('title="分屏对照终端"', keys)
        self.assertIn(">分屏</button>", keys)
        self.assertIn('<aside id="splitPane" class="split-pane"', HTML)
        self.assertIn('id="splitSelect"', HTML)
        self.assertIn('id="splitScreen"', HTML)
        self.assertIn('id="splitResizer"', HTML)
        self.assertIn('id="splitCloseBtn"', HTML)
        self.assertIn('id="centerBody"', HTML)
        self.assertIn('id="mainPane"', HTML)
        self.assertLess(HTML.index('id="midScroll"'), HTML.index('id="splitPane"'))
        # 主屏和副屏 flex 并排，默认 50/50，可拖拽
        self.assertRegex(HTML, r"#centerBody\s*\{[^}]*display:\s*flex;[^}]*flex-direction:\s*row;")
        self.assertRegex(HTML, r"#mainPane\s*\{[^}]*flex:\s*1 1 0px;")
        self.assertRegex(HTML, r"\.split-pane\s*\{[^}]*flex:\s*0 0 50%;")
        self.assertRegex(HTML, r"\.split-screen\s*\{[^}]*overflow:\s*auto;")
        self.assertRegex(HTML, r"#splitResizer\s*\{[^}]*cursor:\s*col-resize;")

    def test_split_toggle_shortcut_readonly_poll_and_cleanup(self):
        split = HTML.split("// ---------- v1.7.0 双终端分屏对照", 1)[1].split("// ---------- v1.7.0 后台原生通知", 1)[0]
        self.assertIn("function toggleSplitPane(force)", split)
        self.assertIn("function closeSplitPane()", split)
        self.assertIn("function refreshSplitScreen()", split)
        self.assertIn("function startSplitTimer()", split)
        self.assertIn("function stopSplitTimer()", split)
        self.assertIn("function syncSplitPane()", split)
        # 只读副屏：仅 /api/screen?name=...，2 秒刷新，绝不抢主终端 WS/ticket
        self.assertIn('fetchT("/api/screen?name=" + encodeURIComponent(name))', split)
        self.assertIn("setInterval(refreshSplitScreen, 2000)", split)
        self.assertIn("clearInterval(splitTimer)", split)
        self.assertNotIn("new WebSocket", split)
        self.assertNotIn("/api/pty", split)
        self.assertNotIn("ptyEnsureOpen", split)
        self.assertNotIn("ptyStart", split)
        self.assertNotIn("ptyTicket", split)
        # 选任意其他会话（排除当前主会话），下拉内容经 esc 转义
        self.assertIn("function splitOtherAgents()", split)
        self.assertIn("a.name !== sel", split)
        self.assertIn('const selEl = $("splitSelect")', split)
        self.assertIn("esc(a.name)", split)
        self.assertIn("esc(disp(a))", split)
        # 关闭清干净：隐藏面板、aria-pressed false、清空副屏与定时器
        close = split.split("function closeSplitPane()", 1)[1].split("function initSplitPane()", 1)[0]
        self.assertIn("splitOn = false; splitName = \"\";", close)
        self.assertIn("stopSplitTimer();", close)
        for part in ('$("splitPane")', '$("splitResizer")', '$("splitBtn")', '$("splitScreen")'):
            self.assertIn(part, close)
        self.assertIn('btn.setAttribute("aria-pressed", "false")', close)
        # 拖动/双击回 50/50
        drag = split.split("function initSplitPane()", 1)[1]
        self.assertIn('addEventListener("pointerdown"', drag)
        self.assertIn('addEventListener("pointermove"', drag)
        self.assertIn("Math.max(25, Math.min(75", drag)
        self.assertIn('addEventListener("dblclick", () => { splitPct = 50; pane.style.flexBasis = "50%"; });', drag)
        # Cmd+\ / Ctrl+\ 开关；切会话/刷新/关闭项目同步副屏
        glob = HTML.split('if (k === "\\\\" || e.code === "Backslash") {', 1)[1].split("toggleSplitPane();", 1)[0]
        self.assertIn("if (otherDialog || cmdPaletteOpen || HOME_VIEW) return;", glob)
        self.assertIn("e.preventDefault(); e.stopPropagation();", glob)
        self.assertIn("toggleSplitPane();", HTML)
        self.assertIn("syncSplitPane();", HTML.split("async function refresh()", 1)[1].split("async function refreshAgyUsage", 1)[0])
        self.assertIn("syncSplitPane();", HTML.split("function pick(n)", 1)[1].split("async function key(", 1)[0])
        self.assertIn("closeSplitPane();", HTML.split("function resetProjectUI()", 1)[1].split("function route()", 1)[0])

    def test_background_ask_notification_logic(self):
        nt = HTML.split("// ---------- v1.7.0 后台原生通知", 1)[1].split("// ---------- v1.6.0 全局命令面板", 1)[0]
        self.assertIn("function trackAskTransitions(project, agents)", nt)
        self.assertIn("function notifyAskAgent(project, a)", nt)
        self.assertIn("function pollHiddenAskNotifications()", nt)
        track = nt.split("function trackAskTransitions(project, agents)", 1)[1].split("async function pollHiddenAskNotifications", 1)[0]
        self.assertIn("const isAsk = a.st === \"ask\";", track)
        self.assertIn("const was = prev.get(a.name);", track)
        self.assertIn("next.set(a.name, isAsk);", track)
        self.assertIn("was === false && isAsk && document.hidden && notifySupported() && Notification.permission === \"granted\"", track)
        self.assertIn("notifyAskAgent(pn, a);", track)
        notify = nt.split("function notifyAskAgent(project, a)", 1)[1].split("function trackAskTransitions", 1)[0]
        self.assertIn('Notification.permission !== "granted" || !document.hidden', notify)
        self.assertIn("new Notification(askNotifyTitle(a),", notify)
        self.assertIn("body: askNotifyBody(a)", notify)
        self.assertIn('tag: "tmuxhub-ask:"', notify)
        self.assertIn("n.onclick = () => {", notify)
        self.assertIn("window.focus()", notify)
        self.assertIn("cmdPaletteGoSession({project, name: a.name});", notify)
        # 后台 hidden 低频轮询，只有已授权才查 /api/state；不触发前台重绘
        poll = nt.split("async function pollHiddenAskNotifications()", 1)[1]
        self.assertIn("!document.hidden", poll)
        self.assertIn('Notification.permission !== "granted"', poll)
        self.assertIn('"/api/state?poll_agy_usage=0"', poll)
        self.assertIn("trackAskTransitions(", poll)
        self.assertIn("if (document.hidden) pollHiddenAskNotifications();", HTML)
        # 刷新和首页状态更新都会记录转场
        self.assertIn("trackAskTransitions(S.project != null ? S.project : (CUR_PROJECT || \"\"), S.agents);", HTML)
        self.assertIn('trackAskTransitions("hq", HQ_STATE && HQ_STATE.agents);', HTML)

    def test_notification_permission_optional_and_no_prompt_loop(self):
        self.assertIn('id="notifyMenuBtn"', HTML)
        self.assertIn('onclick="moreMenuAct(\'notify\')"', HTML)
        self.assertIn('else if (which === "notify") requestAskNotifyPermission();', HTML)
        self.assertIn("function requestAskNotifyPermission()", HTML)
        perm = HTML.split("function requestAskNotifyPermission()", 1)[1].split("function askNotifyTitle", 1)[0]
        self.assertIn("Notification.requestPermission(done)", perm)
        self.assertIn('Notification.permission === "denied"', perm)
        self.assertIn("浏览器已禁用通知，请在浏览器设置中允许", perm)
        # 只有菜单点击这一处会请求权限，启动/visibilitychange 绝不自动弹权限框
        self.assertEqual(HTML.count("Notification.requestPermission("), 1)
        boot = HTML.split("async function boot()", 1)[1].split("function resetProjectUI()", 1)[0]
        self.assertNotIn("requestPermission", boot)
        vis = boot.split('document.addEventListener("visibilitychange"', 1)[1].split("});", 1)[0]
        self.assertNotIn("requestPermission", vis)
        self.assertIn("syncNotifyMenuLabel();", vis)
        self.assertIn("syncNotifyMenuLabel();", boot)
        self.assertIn("function syncNotifyMenuLabel()", HTML)
        self.assertIn("桌面通知：已开启", HTML)
        self.assertIn("桌面通知：已关闭", HTML)
        self.assertIn("桌面通知：不可用", HTML)

    def test_new_v170_strings_have_english(self):
        keys = ("分屏", "分屏对照终端", "拖动调整分屏宽度", "分屏对照", "选择副屏会话", "关闭分屏",
                "只读 · 每 2 秒刷新", "没有其他会话可对照", "开启桌面通知", "桌面通知：已开启",
                "桌面通知：已关闭", "桌面通知：不可用", "已开启桌面通知", "当前环境不支持桌面通知",
                "浏览器已禁用通知，请在浏览器设置中允许", "{} 等你确认", "点击切换到该会话")
        for k in keys:
            self.assertIn(k, HTML, k)
            self.assertTrue(EN.get(k), k)
            self.assertNotRegex(EN[k], HAN, k)
        self.assertEqual(EN["{} 等你确认"].count("{}"), 1)

    def test_inline_script_parses(self):
        scripts = re.findall(r"<script(?:\s[^>]*)?>(.*?)</script>", HTML, re.S)
        self.assertGreaterEqual(len(scripts), 3)
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node")
        tmp = Path(tempfile.mkdtemp(prefix="v170-ui-js-", dir=str(util.TMPBASE)))
        try:
            p = tmp / "ui-inline.js"
            p.write_text(scripts[-1], encoding="utf-8")
            r = subprocess.run([node, "--check", str(p)], capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 0, r.stderr[-1000:])
        finally:
            util.safe_rmtree(tmp)


if __name__ == "__main__":
    unittest.main()
