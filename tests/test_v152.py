"""v1.5.2：#332 思考强度（effort）与 deliverd enter_stuck 死锁根治。"""
import contextlib
import io
import json
import os
import time
import unittest

import util


def run(m, *argv):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        m.CMDS[argv[0]](list(argv[1:]))
    return buf.getvalue()


class ProvidersEffortConfigTest(unittest.TestCase):
    def test_effort_metadata_and_codex_has_no_effort_slash(self):
        p = json.loads((util.ROOT / "providers.json").read_text())
        self.assertEqual(p["claude"]["efforts"], ["low", "medium", "high"])
        self.assertEqual(p["claude"]["effort_mode"], "slash")
        self.assertEqual(p["codex"]["efforts"], ["low", "medium", "high"])
        self.assertEqual(p["codex"]["effort_mode"], "codex_config")
        self.assertEqual(p["agy"]["efforts"], ["low", "medium", "high"])
        self.assertEqual(p["agy"]["effort_mode"], "model_suffix")
        # codex 实测不认 /effort：命令列表里也绝不能出现
        codex_cmds = [c.get("cmd") for c in p.get("slash_commands", {}).get("codex", [])]
        self.assertNotIn("/effort", codex_cmds)


class EffortBase(unittest.TestCase):
    def setUp(self):
        self.tmp, self.env = util.isolated_env(HUB_DELIVERD_AUTO="0")
        self.saved_env = dict(os.environ)
        self.saved_home = os.environ.get("HOME")
        self.home = self.tmp / "home"
        self.home.mkdir()
        os.environ["HOME"] = str(self.home)
        for k, v in self.env.items():
            os.environ[k] = str(v)
        self.h = util.load_hub(self.env)
        with contextlib.redirect_stdout(io.StringIO()):
            self.h.cmd_add(["c1", "claude", "--model", "sonnet", "--cwd", str(self.tmp)])
            self.h.cmd_add(["x1", "codex", "--model", "gpt-6.3-astra", "--cwd", str(self.tmp)])
        self.h.pane_pids = lambda: {}
        self.h.cli_running = lambda n, p=None: False

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.saved_env)
        if self.saved_home is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = self.saved_home
        util.safe_rmtree(self.tmp)

    def set_running(self, names, status="idle"):
        pids = {n: 100 + i for i, n in enumerate(names)}
        self.h.pane_pids = lambda: dict(pids)
        self.h.cli_running = lambda n, p=None: n in pids
        self.h._switch_status = lambda n, a, p=None: status
        self.h.detect_status = lambda n, a, p=None: (status, "", "")


class ModelEffortTest(EffortBase):
    def test_effort_validation_and_persistence(self):
        for bad in ("ultra", "HIGHEST", "1"):
            with self.assertRaises(SystemExit):
                run(self.h, "model", "c1", "--effort", bad)
        with self.assertRaises(SystemExit):
            run(self.h, "model", "c1", "--effort")
        a = self.h.reg()["agents"]["c1"]
        self.assertEqual(a.get("effort", ""), "")
        # 未运行也会记住 effort，并把 /effort 放进队列，启动后送达
        run(self.h, "model", "c1", "--effort", "high")
        a = self.h.reg()["agents"]["c1"]
        self.assertEqual(a["effort"], "high")
        self.assertEqual([e["text"] for e in self.h.inbox_read("c1")], ["/effort high"])
        # 空字符串清空，不再追加命令
        run(self.h, "model", "c1", "--effort", "")
        a = self.h.reg()["agents"]["c1"]
        self.assertEqual(a["effort"], "")
        self.assertEqual([e["text"] for e in self.h.inbox_read("c1")], ["/effort high"])

    def test_claude_effort_only_sends_slash_without_restart(self):
        self.set_running(["c1"])
        delivered, restarted = [], []
        self.h.deliver_pass = lambda: delivered.append(1)
        self.h._restart_with = lambda *a, **k: restarted.append((a, k))
        run(self.h, "model", "c1", "--effort", "high")
        a = self.h.reg()["agents"]["c1"]
        self.assertEqual(a["effort"], "high")
        self.assertEqual([e["text"] for e in self.h.inbox_read("c1")], ["/effort high"])
        self.assertEqual(delivered, [1])
        self.assertEqual(restarted, [])

    def test_codex_effort_uses_start_arg_and_never_sends_effort_slash(self):
        self.set_running(["x1"])
        restarted = []
        self.h.deliver_pass = lambda: self.fail("codex effort must not use slash delivery")
        self.h._restart_with = lambda name, a, old=None, **k: restarted.append((name, dict(a), old))
        run(self.h, "model", "x1", "--effort", "high")
        a = self.h.reg()["agents"]["x1"]
        self.assertEqual(a["effort"], "high")
        self.assertEqual(self.h.inbox_read("x1"), [])  # 绝不发 /effort
        self.assertEqual(len(restarted), 1)
        self.assertEqual(restarted[0][1]["effort"], "high")
        cmd = self.h.start_cmd("x1", a)
        self.assertIn("-c model_reasoning_effort=high", cmd)
        self.assertNotIn("/effort", cmd)
        # 带 session_id 的 resume 命令同样带配置参数
        a2 = dict(a, session_id="0199aaaa-bbbb-cccc-dddd-eeeeeeeeeeee")
        cmd2 = self.h.start_cmd("x1", a2)
        self.assertIn("-c model_reasoning_effort=high", cmd2)
        self.assertNotIn("/effort", cmd2)
        # 清空 effort 后启动参数不再带 model_reasoning_effort
        run(self.h, "model", "x1", "--effort", "")
        a3 = self.h.reg()["agents"]["x1"]
        self.assertEqual(a3["effort"], "")
        self.assertNotIn("model_reasoning_effort", self.h.start_cmd("x1", a3))
        self.assertEqual(self.h.inbox_read("x1"), [])

    def test_busy_codex_effort_pending_then_apply(self):
        self.set_running(["x1"], status="busy")
        restarted = []
        self.h._restart_with = lambda name, a, old=None, **k: restarted.append((name, dict(a), k))
        run(self.h, "model", "x1", "--effort", "medium")
        a = self.h.reg()["agents"]["x1"]
        self.assertEqual(a["pending_provider"], "codex")
        self.assertEqual(a["pending_effort"], "medium")
        self.assertEqual(a.get("effort", ""), "")  # 等空闲真正重启后再生效
        self.assertEqual(restarted, [])
        self.set_running(["x1"], status="idle")
        self.h.apply_pending_switches()
        a = self.h.reg()["agents"]["x1"]
        self.assertNotIn("pending_provider", a)
        self.assertNotIn("pending_effort", a)
        self.assertEqual(a["effort"], "medium")
        self.assertEqual(a["model"], "gpt-6.3-astra")
        self.assertEqual(len(restarted), 1)
        self.assertEqual(restarted[0][1]["effort"], "medium")
        self.assertIn("-c model_reasoning_effort=medium", self.h.start_cmd("x1", a))

    def test_agy_prefers_model_suffix_and_falls_back_to_effort_slash(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.h.cmd_add(["g1", "agy", "--model", "gemini-helium-medium", "--cwd", str(self.tmp)])
            self.h.cmd_add(["g2", "agy", "--model", "gemini-pro", "--cwd", str(self.tmp)])
        run(self.h, "model", "g1", "--effort", "high")
        g1 = self.h.reg()["agents"]["g1"]
        self.assertEqual(g1["model"], "gemini-helium-high")
        self.assertEqual(g1["effort"], "high")
        self.assertEqual(self.h.inbox_read("g1"), [])
        # 没有后缀的模型：回退 /effort
        run(self.h, "model", "g2", "--effort", "low")
        g2 = self.h.reg()["agents"]["g2"]
        self.assertEqual(g2["model"], "gemini-pro")
        self.assertEqual(g2["effort"], "low")
        self.assertEqual([e["text"] for e in self.h.inbox_read("g2")], ["/effort low"])

    def test_agy_uses_cached_suffix_variant_when_base_has_no_suffix(self):
        self.h.HOME.joinpath("state").mkdir(parents=True, exist_ok=True)
        self.h.HOME.joinpath("state", "agy-models.json").write_text(json.dumps({
            "models": [{"id": "gemini-pro-low", "name": "Gemini Pro Low"}]}))
        with contextlib.redirect_stdout(io.StringIO()):
            self.h.cmd_add(["g3", "agy", "--model", "gemini-pro", "--cwd", str(self.tmp)])
        run(self.h, "model", "g3", "--effort", "low")
        g3 = self.h.reg()["agents"]["g3"]
        self.assertEqual(g3["model"], "gemini-pro-low")
        self.assertEqual(g3["effort"], "low")
        self.assertEqual(self.h.inbox_read("g3"), [])


class InboxCancelForceTest(EffortBase):
    def _entry(self, text):
        return self.h.inbox_append("c1", "tester", text, extra={"via": "hub"})

    def test_cancel_without_force_still_blocks_stuck_but_force_clears(self):
        e1 = self._entry("stuck-sent")
        e2 = self._entry("normal-queued")
        es = self.h.inbox_read("c1")
        es[0].update(status="queued", input_pending=True, enter_stuck=True, enter_retries=2,
                     sent_ts=time.time() - 100, tries=2)
        self.h.inbox_write("c1", es)
        out = run(self.h, "inbox", "c1", "cancel", e1["id"])
        self.assertIn("无法取消", out)
        es = self.h.inbox_read("c1")
        self.assertEqual(es[0]["status"], "queued")
        self.assertTrue(es[0].get("enter_stuck"))
        out = run(self.h, "inbox", "c1", "cancel", e1["id"], "--force")
        self.assertIn("已作废 1 条", out)
        es = {x["id"]: x for x in self.h.inbox_read("c1")}
        self.assertEqual(es[e1["id"]]["status"], "cancelled")
        self.assertIn("cancelled_ts", es[e1["id"]])
        for k in ("input_pending", "enter_stuck", "enter_retries", "sent_ts"):
            self.assertNotIn(k, es[e1["id"]])
        self.assertEqual(es[e2["id"]]["status"], "queued")

    def test_force_cancels_sending_stuck_entry_and_clears_markers(self):
        e1 = self._entry("sending-stuck")
        es = self.h.inbox_read("c1")
        es[0].update(status="sending", input_pending=True, enter_stuck=True, sent_ts=time.time(),
                     sending_since=time.time())
        self.h.inbox_write("c1", es)
        out = run(self.h, "inbox", "c1", "cancel", "--force", e1["id"])
        self.assertIn("已作废 1 条", out)
        e = self.h.inbox_read("c1")[0]
        self.assertEqual(e["status"], "cancelled")
        self.assertNotIn("input_pending", e)
        self.assertNotIn("enter_stuck", e)
        self.assertNotIn("sending_since", e)
        self.assertNotIn("sent_ts", e)


class FakeTmux:
    def __init__(self, state):
        self.state = state

    def result(self, rc=0, out="", err=""):
        return type("R", (), {"returncode": rc, "stdout": out, "stderr": err})()

    def __call__(self, *a, **k):
        self.state.setdefault("calls", []).append(a)
        if a and a[0] == "load-buffer":
            self.state["loaded"] = k.get("inp", "")
            return self.result()
        if a and a[0] == "paste-buffer":
            self.state["paste"] = self.state.get("paste", 0) + 1
            if "on_paste" in self.state:
                self.state["on_paste"](self.state.get("loaded", ""))
            return self.result()
        if a and a[0] == "send-keys":
            if a[-1] == "Enter":
                self.state["enter"] = self.state.get("enter", 0) + 1
                if "on_enter" in self.state:
                    self.state["on_enter"](self.state["enter"])
            return self.result()
        return self.result()


class DeliveryBase(unittest.TestCase):
    def setUp(self):
        self.tmp, env = util.isolated_env(HUB_DELIVERD_AUTO="0")
        self.saved = dict(os.environ)
        for k, v in env.items():
            os.environ[k] = str(v)
        self.h = util.load_hub(env)
        self.h.INBOX.mkdir(parents=True, exist_ok=True)
        with contextlib.redirect_stdout(io.StringIO()):
            self.h.cmd_add(["a", "claude", "--model", "x", "--cwd", str(self.tmp)])
        self.h.pane_pids = lambda: {"a": 1}
        self.h.cli_running = lambda n, p=None: True
        self.h.detect_status = lambda n, a, p=None: ("idle", "", "")
        self.state = {"screen": self.prompt_with("")}
        self.h._capture = lambda n, history=0: self.state["screen"]
        self.h.tmux = FakeTmux(self.state)
        self._orig_sleep = self.h.time.sleep
        self.h.time.sleep = lambda s: None

    def tearDown(self):
        self.h.time.sleep = self._orig_sleep
        os.environ.clear()
        os.environ.update(self.saved)
        util.safe_rmtree(self.tmp)

    def queue(self, text="hello", **kw):
        return self.h.inbox_append("a", "tester", text, **kw)

    def prompt_with(self, text):
        return f"────\n❯ {text}\n────"

    def output_clear(self, text=""):
        return f"{text}\n────\n❯ \n────"


class EnterStuckReleaseTest(DeliveryBase):
    def test_enter_stuck_retry_limit_marks_failed_and_releases_next(self):
        e1 = self.queue("stuck-old")
        e2 = self.queue("next-message")
        es = self.h.inbox_read("a")
        es[0].update(sent_ts=time.time() - 100, tries=1, enter_retries=3,
                     input_pending=True, enter_stuck=True)
        self.h.inbox_write("a", es)
        self.state["on_paste"] = lambda t: self.state.__setitem__("screen", self.prompt_with(t))
        self.state["on_enter"] = lambda n: self.state.__setitem__("screen", self.output_clear(""))
        res = self.h.deliver_pass(confirm_sec=0)
        es = {x["id"]: x for x in self.h.inbox_read("a")}
        first = es[e1["id"]]
        self.assertEqual(first["status"], "failed")
        self.assertIn("回车重试", first.get("last_error", ""))
        self.assertNotIn("input_pending", first)
        self.assertNotIn("enter_stuck", first)
        self.assertTrue(any(r[1] == "failed" for r in res), res)
        # 后续消息在同一轮就被放行投递，不再被卡死项永久挡住
        self.assertEqual(self.state.get("paste"), 1)
        self.assertEqual(es[e2["id"]].get("tries"), 1)
        self.assertIn("sent_ts", es[e2["id"]])

    def test_unrecognized_command_after_enter_marks_failed(self):
        util.panel_secret(self.h.HOME)
        e = self.h.inbox_append("a", "我", "/effort high", extra=util.FROM_PANEL)
        self.state["on_paste"] = lambda t: self.state.__setitem__("screen", self.prompt_with(t))
        self.state["on_enter"] = lambda n: self.state.__setitem__(
            "screen", "Unrecognized command '/effort'\n" + self.prompt_with(""))
        res = self.h.deliver_pass(confirm_sec=0)
        ent = self.h.inbox_read("a")[0]
        self.assertEqual(ent["status"], "failed")
        self.assertIn("Unrecognized command", ent.get("last_error", ""))
        self.assertNotIn("input_pending", ent)
        self.assertNotIn("enter_stuck", ent)
        self.assertTrue(any(r[1] == "failed" for r in res), res)

    def test_unrecognized_echo_on_stuck_entry_marks_failed_and_releases_next(self):
        e1 = self.queue("stuck-cmd")
        e2 = self.queue("after-error")
        es = self.h.inbox_read("a")
        es[0].update(sent_ts=time.time() - 100, tries=1, enter_retries=1,
                     input_pending=True, enter_stuck=True)
        self.h.inbox_write("a", es)
        self.state["screen"] = "Unrecognized command '/effort'\n" + self.prompt_with("")
        self.state["on_paste"] = lambda t: self.state.__setitem__("screen", self.prompt_with(t))
        self.state["on_enter"] = lambda n: self.state.__setitem__("screen", self.output_clear(""))
        res = self.h.deliver_pass(confirm_sec=0)
        es = {x["id"]: x for x in self.h.inbox_read("a")}
        first = es[e1["id"]]
        self.assertEqual(first["status"], "failed")
        self.assertIn("Unrecognized command", first.get("last_error", ""))
        self.assertNotIn("input_pending", first)
        self.assertNotIn("enter_stuck", first)
        self.assertTrue(any(r[1] == "failed" for r in res), res)
        self.assertEqual(self.state.get("paste"), 1)
        self.assertEqual(es[e2["id"]].get("tries"), 1)


class UIModelEffortTest(unittest.TestCase):
    def setUp(self):
        self.tmp, env = util.isolated_env(HUB_DELIVERD_AUTO="0")
        self.env = env
        self.saved = dict(os.environ)
        for k, v in env.items():
            os.environ[k] = str(v)
        self.ui = util.load_module(util.ROOT / "ui.py", self.env)
        self.ui.known_agent = lambda n: True

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.saved)
        util.safe_rmtree(self.tmp)

    def test_model_switch_action_passes_effort_even_when_empty(self):
        calls = []
        self.ui.sh = lambda *a, **k: (calls.append(a), "ok")[1]
        self.assertEqual(self.ui.action({"act": "model_switch", "name": "c1",
                                         "provider": "claude", "model": "opus",
                                         "effort": "high"}), "ok")
        args = calls[-1]
        self.assertEqual(args[1:5], ("model", "c1", "--provider", "claude"))
        self.assertEqual(args[args.index("--model") + 1], "opus")
        self.assertEqual(args[args.index("--effort") + 1], "high")
        self.assertEqual(self.ui.action({"act": "model_switch", "name": "c1",
                                         "provider": "claude", "model": "opus",
                                         "effort": ""}), "ok")
        args = calls[-1]
        self.assertEqual(args[args.index("--effort") + 1], "")
        # 没带 effort 字段的旧前端不额外传参
        self.assertEqual(self.ui.action({"act": "model_switch", "name": "c1",
                                         "provider": "claude", "model": "opus"}), "ok")
        self.assertNotIn("--effort", calls[-1])


if __name__ == "__main__":
    unittest.main()
