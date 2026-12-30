"""v2.0.1：顶部确认卡预览至少完整显示 4 个选项；PTY 断线重连 2 次（1s、2s 退避）。"""
import json
import subprocess
import unittest
from pathlib import Path

import util

ROOT = util.ROOT
HTML = (ROOT / "ui.html").read_text(encoding="utf-8")


class V201UiTest(unittest.TestCase):
    def test_confirmation_preview_has_room_for_four_options(self):
        # 顶部确认卡（#banner / #hqBanner）和待确认卡片统一 8 行预览，足够完整显示 4 项
        self.assertIn("#pendingBox .pendcard > pre.short, pre.askbox.short { overflow:clip; max-height:8lh; box-sizing:content-box; }", HTML)
        self.assertIn("#banner pre.askbox.short { max-height:8lh; }", HTML)
        self.assertNotIn("#banner pre.askbox.short { max-height:4lh; }", HTML)
        shorten = HTML[HTML.index("function shorten()"):HTML.index("new MutationObserver(shorten)")]
        self.assertIn("const maxH = lineH * 8 + parseFloat(css.paddingTop) + parseFloat(css.paddingBottom);", shorten)
        self.assertNotIn("lineH * 6", shorten)
        # 典型 4 选项确认框在 8 行内能完整显示到第 4 项
        spec = util.load_module(ROOT / "hubstate.py")
        dialog = spec.dialog_text((ROOT / "tests" / "sample_ask_agy.txt").read_text(encoding="utf-8"))
        lines = dialog.splitlines()
        self.assertLessEqual(len(lines), 8)
        self.assertTrue(any("4. No" in line for line in lines[-1:]))

    def test_red_badges_count_only_ask_and_review(self):
        # 红点只统计 ask + review；blocked/quota/failed 不进入红点（弹层内仍可筛选全部五类）
        self.assertIn("function pendingRedCountFor(projectName, fallback)", HTML)
        self.assertIn("it.category === \"ask\" || it.category === \"review\"", HTML)
        self.assertIn("const n = pendingRedCount();", HTML)
        self.assertIn("el.textContent = n ? String(n) : \"\";", HTML)
        self.assertIn("el.style.display = n ? \"inline-block\" : \"none\";", HTML)
        self.assertIn("PC_CATS = [\"ask\", \"review\", \"blocked\", \"quota\", \"failed\"]", HTML)
        js = r"""
const fs = require("fs");
const html = fs.readFileSync(process.argv[1], "utf8");
const i18n = html.match(/\/\/ I18N-BEGIN[\s\S]*?\/\/ I18N-END/)[0];
const pure = html.match(/\/\/ PURE-BEGIN[\s\S]*?\/\/ PURE-END/)[0];
eval(i18n); LANG = "zh"; eval(pure);
const redSrc = html.slice(html.indexOf("function pendingRedCount()"), html.indexOf("function updatePendingBadges()"));
globalThis.PENDING_CENTER = {loaded: true, counts: {ask: 2, review: 1, blocked: 3, quota: 1, failed: 1},
  pending: [
    {project: "p1", category: "ask"}, {project: "p1", category: "review"},
    {project: "p1", category: "blocked"}, {project: "p1", category: "quota"}, {project: "p1", category: "failed"},
    {project: "p2", category: "review"}
  ]};
eval(redSrc);
const out = {
  red: pendingRedCount(),
  p1: sidebarPending({name: "p1", pending: 7}),
  p2: sidebarPending({name: "p2", pending: 0}),
  p3: sidebarPending({name: "p3", pending: 3}),
  p1dot: sidebarDot({name: "p1", pending: 7, statuses: ["idle"]}),
  p3dot: sidebarDot({name: "p3", pending: 3, statuses: ["idle"]}),
  waiting: projectCounts([{name: "p1", pending: 7, statuses: ["idle"]},
                          {name: "p3", pending: 3, statuses: ["idle"]}]).waiting,
  filterWaiting: [{name: "p1"}, {name: "p3"}].filter(p => projectMatchesFilter(p, "waiting")).map(p => p.name)
};
console.log(JSON.stringify(out));
"""
        r = subprocess.run(["node", "-e", js, str(ROOT / "ui.html")], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(o, {"red": 3, "p1": 2, "p2": 1, "p3": 0, "p1dot": "red", "p3dot": "gray",
                             "waiting": 1, "filterWaiting": ["p1"]})

    def test_pty_reconnect_two_attempts_one_and_two_second_backoff(self):
        # 源码契约：2 次退避 1s/2s；关闭/失败都走 ptyScheduleRetry，成功 ready 重置计数
        self.assertIn("const PTY_RETRY_DELAYS = [1000, 2000];", HTML)
        on_close = HTML[HTML.index("function ptyOnClose("):HTML.index("function ptyOpenWs(")]
        self.assertIn('ptyState === "open" || ptyRetryActive(key)', on_close)
        self.assertIn("ptyScheduleRetry(seq, home, key)", on_close)
        self.assertIn("ptyScheduleRetry(seq, home, key)", HTML[HTML.index("async function ptyStart("):HTML.index("function ptyEnsureOpen(")])
        ready = HTML[HTML.index('if (m.type === "ready")'):HTML.index('} else if (m.type === "conflict")')]
        self.assertIn("ptyResetRetry()", ready)

        js = r"""
const fs = require("fs");
const html = fs.readFileSync(process.argv[1], "utf8");
const constSrc = html.match(/const PTY_RETRY_DELAYS = \[[^\]]+\];/)[0];
const helperSrc = html.slice(html.indexOf("function ptyResetRetry("), html.indexOf("function ptyStop("));
const onCloseSrc = html.slice(html.indexOf("function ptyOnClose("), html.indexOf("function ptyOpenWs("));
let viewMode = "term", ptyTarget = null, ptyConnSeq = 7, ptyReady = false, ptyState = "open";
let ptyWs = null, ptyConnectTimer = 0, ptyRetryKey = "", ptyRetryTimer = 0, ptyRetryCount = 0;
const timers = [], starts = [], fallbacks = [];
let timerSeq = 0;
function setTimeout(fn, ms) { timers.push({id: ++timerSeq, fn, ms}); return timerSeq; }
function clearTimeout(id) { const t = timers.find(x => x.id === id); if (t) t.cleared = true; }
function syncTermAskBar() {}
function tr(s) { return s; }
function ptyCurrentKey() { return "p1|w"; }
function ptyStart(seq, project, name, home) { starts.push({seq, project, name, home}); }
function ptyFallback(seq, home, reason) { fallbacks.push(reason); ptyResetRetry(); }
eval(constSrc + "\n" + helperSrc + "\n" + onCloseSrc);
ptyTarget = {key: "p1|w", project: "p1", name: "w", home: false};
ptyWs = {close() {}};
ptyState = "open";
ptyOnClose(7, false, null);
const first = {delays: timers.filter(t => !t.cleared).map(t => t.ms), count: ptyRetryCount, state: ptyState};
timers.filter(t => !t.cleared)[0].fn();
ptyState = "connecting";
ptyOnClose(7, false, null);
const second = {delays: timers.filter(t => !t.cleared).map(t => t.ms), count: ptyRetryCount, state: ptyState};
timers.filter(t => !t.cleared)[1].fn();
ptyState = "connecting";
ptyOnClose(7, false, null);
const third = {count: ptyRetryCount, fallbacks: fallbacks.length};
// ready 后重新计时：再次断开又能重试 2 次
ptyResetRetry();
ptyState = "open"; ptyRetryCount = 0;
const afterReady = {active: ptyRetryActive("p1|w")};
console.log(JSON.stringify({first, second, third, afterReady, starts, delays: timers.filter(t => !t.cleared).map(t => t.ms)}));
"""
        r = subprocess.run(["node", "-e", js, str(ROOT / "ui.html")], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(o["first"], {"delays": [1000], "count": 1, "state": "connecting"})
        self.assertEqual(o["second"], {"delays": [1000, 2000], "count": 2, "state": "connecting"})
        self.assertEqual(o["third"], {"count": 0, "fallbacks": 1})
        self.assertEqual(o["afterReady"], {"active": False})
        self.assertEqual([s["project"] for s in o["starts"]], ["p1", "p1"])
        self.assertEqual([s["name"] for s in o["starts"]], ["w", "w"])
        self.assertEqual([t for t in o["delays"] if t], [1000, 2000])


if __name__ == "__main__":
    unittest.main()
