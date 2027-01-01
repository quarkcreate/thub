"""v1.9.0 终端确认框快捷操作条 #termAskBar：结构、显示条件、按键函数、后端 ask_sig 核验与 inline JS 语法。"""
import json
import os
import re
import subprocess
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import util

ROOT = util.ROOT
UI_HTML = ROOT / "ui.html"


class TestV190AskBar(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = UI_HTML.read_text(encoding="utf-8")
        cls.en = json.loads((ROOT / "lang" / "en.json").read_text(encoding="utf-8"))

    def test_term_ask_bar_structure_under_term_notice(self):
        # 位于项目终端 #termNotice 正下方
        self.assertEqual(self.html.count('id="termAskBar"'), 1)
        notice_i = self.html.index('id="termNotice"')
        bar_i = self.html.index('id="termAskBar"')
        host_i = self.html.index('id="termHost"')
        self.assertLess(notice_i, bar_i)
        self.assertLess(bar_i, host_i)
        block = self.html[bar_i:self.html.index("</div>", self.html.index('<div id="termAskBar"'))]
        self.assertIn('class="term-askbar"', block)
        self.assertIn('role="group"', block)
        self.assertIn('aria-label="等你确认"', block)
        self.assertIn("等你确认", self.en)
        for key, label in (("1", "1"), ("2", "2"), ("4", "4"), ("ctrll", "↻")):
            self.assertIn(f'data-key="{key}"', block)
            self.assertIn(f"askBarSend('{key}')", block)
            self.assertIn(f">{label}</button>", block)
        self.assertIn('title="Ctrl+L"', block)
        self.assertIn('aria-label="Ctrl+L"', block)
        self.assertIn(".term-askbar { display:none;", self.html)
        # 大总管终端没有这个条
        self.assertNotIn("hqTermAskBar", self.html)

    def test_visibility_conditions_and_sync_points(self):
        fn = self.html[self.html.index("function termAskBarVisible()"):self.html.index("function hideTermAskBarNow()")]
        self.assertIn('if (viewMode !== "term" || HOME_VIEW) return false;', fn)
        self.assertIn('if (!ptyReady || ptyState !== "open") return false;', fn)
        self.assertIn('if (!ptyTarget || ptyTarget.home || ptyTarget.name !== sel) return false;', fn)
        self.assertIn("if (!a || a.st !== \"ask\") return false;", fn)
        self.assertIn("if (ptyReadonly) return false;", fn)
        self.assertIn("conflict|taken|readonly", fn)
        self.assertIn("notice.style.display !== \"none\"", fn)
        sync = self.html[self.html.index("function syncTermAskBar()"):self.html.index("async function askBarSend(")]
        self.assertIn("termAskBarVisible()", sync)
        self.assertIn("sig: String(a.ask_sig || \"\")", sync)
        self.assertIn("bar.dataset.project = binding.project;", sync)
        self.assertIn("bar.dataset.name = binding.name;", sync)
        self.assertIn("bar.dataset.sig = binding.sig;", sync)
        self.assertIn('bar.style.display = "flex";', sync)
        # ptyReady 只在服务端 ready 消息后置 true；WS onopen 不算就绪
        self.assertIn("let ptyReady = false;", self.html)
        self.assertEqual(len(re.findall(r"\bptyReady = true;", self.html)), 1)
        ready = self.html[self.html.index('if (m.type === "ready")'):self.html.index('} else if (m.type === "conflict")')]
        self.assertIn("ptyReady = true;", ready)
        ws = self.html[self.html.index("function ptyOpenWs("):self.html.index("async function ptyStart(")]
        self.assertIn("ptyReady = false;", ws)
        self.assertNotIn("ptyReady = true", ws)
        self.assertIn("ptyState = \"open\";  // 只是 WS 打开，仍需等待服务端 ready 消息才算就绪", ws)
        close = self.html[self.html.index("function ptyCloseTransport()"):self.html.index("function ptyStop()")]
        self.assertIn("ptyReady = false;", close)
        # 关键状态变化处都会同步
        for anchor in ("function ptyClearNotice(home)", "function ptyShowNotice(home",
                       "function drawHead()", "function syncTermComposerUI()", "function ptyCloseTransport()"):
            start = self.html.index(anchor)
            end = self.html.find("\nfunction ", start + 1)
            chunk = self.html[start:end if end != -1 else start + 1500]
            self.assertIn("syncTermAskBar", chunk, anchor)
        hide = self.html[self.html.index("function ptyHideTerm(home)"):self.html.index("function ptyArmTimeout")]
        self.assertTrue("syncTermAskBar" in hide or 'id="termAskBar"' in hide or '"termAskBar"' in hide)
        msg = self.html[self.html.index("function ptyOnMessage("):self.html.index("function ptyOnClose(")]
        self.assertGreaterEqual(msg.count("syncTermAskBar"), 2)

    def test_ask_bar_send_uses_actres_ask_sig_and_ctrl_l_only_via_pty(self):
        start = self.html.index("async function askBarSend(k)")
        end = self.html.index("\n}", start) + 2
        send_fn = self.html[start:end]
        # 已移除无效的 key(k) 回退；1/2/4 不盲写 PTY，走后台带 ask_sig 的 key 接口
        self.assertNotIn("key(", send_fn)
        self.assertNotIn("ptyWriteText(String", send_fn)
        self.assertIn("if (!termAskBarVisible() || ptyReadonly || !ptyTerm || ptyState !== \"open\" ||", send_fn)
        self.assertIn("!ptyTarget || ptyTarget.name !== sel", send_fn)
        self.assertIn("actRes({act: \"key\", project, name, key: String(k), ask_sig: sig})", send_fn)
        self.assertIn('if (k === "ctrll")', send_fn)
        self.assertIn("if (!ptyReady || ptyReadonly || !ptyWriteText(\"\\x0c\"))", send_fn)
        block = self.html[self.html.index("function ptyWriteText(text)"):end]
        js = """
let viewMode = "term", HOME_VIEW = false, sel = "w1", CUR_PROJECT = "p1";
let S = {project: "p1", agents: [{name: "w1", st: "ask", ask_sig: "sigA"}]};
let ptyReadonly = false, ptyState = "open", ptyTerm = {}, ptyReady = true;
let ptyTarget = {home: false, name: "w1"};
const writes = [], actions = [];
let ptyWs = {readyState: 1, send(b) { writes.push(new TextDecoder().decode(b)); }};
let actReply = {httpOk: true, ok: true};
async function actRes(d, opts) { actions.push(d); return actReply; }
const bars = {termAskBar: {style: {display: "none"}, dataset: {}}, termNotice: null};
function $(id) { return bars[id] || null; }
""" + block + """
(async () => {
  const out = {};
  syncTermAskBar();
  out.bound = {project: bars.termAskBar.dataset.project, name: bars.termAskBar.dataset.name,
    sig: bars.termAskBar.dataset.sig, disp: bars.termAskBar.style.display};
  out.ok1 = await askBarSend("1");
  out.ok2 = await askBarSend("2");
  out.ok4 = await askBarSend("4");
  out.actions = actions.slice();
  out.writesAfterDigits = writes.slice();
  out.okl = await askBarSend("ctrll");
  out.writes = writes.slice();
  async function guard(mut, key) {
    bars.termAskBar.style.display = "flex"; bars.termAskBar.dataset.sig = "sigA";
    mut();
    const a0 = actions.length, w0 = writes.length;
    const ret = await askBarSend(key || "1");
    return {ret, disp: bars.termAskBar.style.display, actions: actions.length - a0,
      writes: writes.length - w0, sig: bars.termAskBar.dataset.sig || ""};
  }
  out.notReady = await guard(() => { ptyReady = false; });
  ptyReady = true;
  out.connecting = await guard(() => { ptyState = "connecting"; });
  ptyState = "open";
  out.wrongTarget = await guard(() => { ptyTarget = {home: false, name: "other"}; });
  ptyTarget = {home: false, name: "w1"};
  out.readonly = await guard(() => { ptyReadonly = true; });
  ptyReadonly = false;
  out.noTerm = await guard(() => { ptyTerm = null; });
  ptyTerm = {};
  out.notAsk = await guard(() => { S.agents[0].st = "idle"; });
  S.agents[0].st = "ask";
  out.ctrlLNotReady = await guard(() => { ptyReady = false; }, "ctrll");
  ptyReady = true;
  out.ctrlLReadonly = await guard(() => { ptyReadonly = true; }, "ctrll");
  ptyReadonly = false;
  out.ctrlLClosed = await guard(() => { ptyWs = {readyState: 3, send() {}}; }, "ctrll");
  ptyWs = {readyState: 1, send(b) { writes.push(new TextDecoder().decode(b)); }};
  syncTermAskBar();
  actReply = {httpOk: true, ok: false, code: "ask_gone"};
  out.rejected = await guard(() => {}, "1");
  console.log(JSON.stringify(out));
})().catch(e => { console.error(e); process.exit(1); });
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        out = json.loads(r.stdout.strip())
        self.assertEqual(out["bound"], {"project": "p1", "name": "w1", "sig": "sigA", "disp": "flex"})
        self.assertTrue(out["ok1"] and out["ok2"] and out["ok4"] and out["okl"])
        self.assertEqual(out["actions"], [
            {"act": "key", "project": "p1", "name": "w1", "key": "1", "ask_sig": "sigA"},
            {"act": "key", "project": "p1", "name": "w1", "key": "2", "ask_sig": "sigA"},
            {"act": "key", "project": "p1", "name": "w1", "key": "4", "ask_sig": "sigA"}])
        self.assertEqual(out["writesAfterDigits"], [])
        self.assertEqual(out["writes"], ["\x0c"])
        for name in ("notReady", "connecting", "wrongTarget", "readonly", "noTerm", "notAsk",
                     "ctrlLNotReady", "ctrlLReadonly", "ctrlLClosed"):
            self.assertFalse(out[name]["ret"], name)
            self.assertEqual(out[name]["disp"], "none", name)
            self.assertEqual(out[name]["actions"], 0, name)
            self.assertEqual(out[name]["writes"], 0, name)
            self.assertEqual(out[name]["sig"], "", name)
        # 后台核验拒绝（ask_gone）时收起操作条，不再发键
        self.assertFalse(out["rejected"]["ret"])
        self.assertEqual(out["rejected"]["disp"], "none")
        self.assertEqual(out["rejected"]["actions"], 1)
        self.assertEqual(out["rejected"]["writes"], 0)
        self.assertEqual(out["rejected"]["sig"], "")


class BackendAskSigTest(unittest.TestCase):
    html = UI_HTML.read_text(encoding="utf-8")

    def setUp(self):
        saved = dict(os.environ)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(saved)))
        self.tmp, self.env = util.isolated_env(HUB_DELIVERD_AUTO="0")
        self.addCleanup(util.safe_rmtree, self.tmp)
        for k, v in self.env.items():
            os.environ[k] = str(v)
        self.ui = util.load_module(util.ROOT / "ui.py", self.env)
        self.shown, self.sent = "", []
        for name, fn in (("screen", lambda n, h=0, fresh=False: self.shown), ("tmux", self.tmux),
                         ("known_agent", lambda n: True)):
            p = mock.patch.object(self.ui, name, fn)
            p.start()
            self.addCleanup(p.stop)

    def tmux(self, *a, **kw):
        if "send-keys" in a:
            self.sent.append(a[-1])
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    def press(self, key, **extra):
        return self.ui.action(dict({"act": "key", "name": "w", "key": key}, **extra))

    def test_digit_keys_require_same_ask_sig_inside_lock(self):
        H = self.ui.hubstate
        A = (ROOT / "tests" / "sample_ask_claude_trust.txt").read_text()
        B = (ROOT / "tests" / "sample_ask_codex.txt").read_text()
        normal_input = "回复内容\n" + "─" * 80 + "\n❯ \n" + "─" * 80 + "\n  ⏵⏵ auto mode on (shift+tab to cycle)"
        sigA = H.dialog_id(H.dialog_text(A))
        self.shown = A
        for k in ("1", "2", "4"):
            self.press(k, ask_sig=sigA)
        self.assertEqual(self.sent, ["1", "2", "4"])
        del self.sent[:]
        # A -> B（换成了另一个确认框）：旧 ask_sig 必须拒绝且不发键
        self.shown = B
        r = self.press("1", ask_sig=sigA)
        self.assertEqual((r.code, str(r)), ("ask_gone", "确认框已经变了，这次没按"))
        self.assertEqual(self.sent, [])
        # A -> 普通输入框：同样拒绝且不发键
        self.shown = normal_input
        r = self.press("2", ask_sig=sigA)
        self.assertEqual((r.code, str(r)), ("ask_gone", "确认框已经变了，这次没按"))
        self.assertEqual(self.sent, [])
        # 过期/缺失 ask_sig 一律拒绝
        self.shown = A
        for key, extra in (("4", {}), ("1", {"ask_sig": "expired"}), ("2", {"ask_sig": ""})):
            r = self.press(key, **extra)
            self.assertEqual((r.code, str(r)), ("ask_gone", "确认框已经变了，这次没按"))
        self.assertEqual(self.sent, [])
        self.assertIn('ASK_SIG_REQUIRED_KEYS = ("1", "2", "4")', (ROOT / "ui.py").read_text())

    def test_inline_js_syntax(self):
        scripts = []
        pos = 0
        while True:
            s = self.html.find("<script", pos)
            if s == -1:
                break
            gt = self.html.find(">", s)
            e = self.html.find("</script>", gt)
            if e == -1:
                break
            if "src=" not in self.html[s:gt]:
                scripts.append(self.html[gt + 1:e])
            pos = e + 9
        self.assertTrue(scripts)
        r = subprocess.run(["node", "--check"], input="\n".join(scripts), capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()
