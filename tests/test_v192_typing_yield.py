"""v1.9.2 输入避让：hubpty 用户输入节流写 typing-<session>.ts，投递器 user_typing_recently 5s 内避让。"""
import contextlib
import io
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import util

ROOT = util.ROOT
PTY = util.load_module(ROOT / "hubpty.py")


class TypingYieldTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="v192-typing-", dir=str(util.TMPBASE)))
        self.addCleanup(util.safe_rmtree, self.tmp)
        self.state = self.tmp / "state"

    def test_recent_within_5s_and_timeout(self):
        self.assertFalse(PTY.user_typing_recently(self.state, "worker", now=1000.0))
        p = self.state / "typing-worker.ts"
        self.state.mkdir(parents=True, exist_ok=True)
        p.write_text("998.0\n", encoding="utf-8")
        self.assertTrue(PTY.user_typing_recently(self.state, "worker", 5.0, now=1000.0))
        p.write_text("995.0\n", encoding="utf-8")
        self.assertTrue(PTY.user_typing_recently(self.state, "worker", 5.0, now=1000.0))
        p.write_text("994.99\n", encoding="utf-8")
        self.assertFalse(PTY.user_typing_recently(self.state, "worker", 5.0, now=1000.0))
        # 也支持 JSON 格式与毫秒时间戳
        p.write_text(json.dumps({"ts": 999.0}), encoding="utf-8")
        self.assertTrue(PTY.user_typing_recently(self.state, "worker", 5.0, now=1000.0))
        base = 1_700_000_000.0
        p.write_text(str(int((base - 1.0) * 1000)), encoding="utf-8")
        self.assertTrue(PTY.user_typing_recently(self.state, "worker", 5.0, now=base))

    def test_recent_default_now(self):
        self.state.mkdir(parents=True, exist_ok=True)
        p = self.state / "typing-worker.ts"
        p.write_text(str(time.time() - 1.0), encoding="utf-8")
        self.assertTrue(PTY.user_typing_recently(self.state, "worker"))
        p.write_text(str(time.time() - 10.0), encoding="utf-8")
        self.assertFalse(PTY.user_typing_recently(self.state, "worker"))

    def test_corrupted_file_fail_open(self):
        self.state.mkdir(parents=True, exist_ok=True)
        p = self.state / "typing-worker.ts"
        for bad in ("", "not-a-number", "{bad json", "{}", "null", "nan", "true", "[]"):
            p.write_text(bad, encoding="utf-8")
            self.assertFalse(PTY.user_typing_recently(self.state, "worker", now=1000.0), bad)

    def test_mark_throttle_atomic_and_safe_names(self):
        self.assertTrue(PTY.mark_user_typing(self.state, "worker", now=1000.0))
        p = self.state / "typing-worker.ts"
        self.assertTrue(p.is_file())
        self.assertAlmostEqual(float(p.read_text(encoding="utf-8")), 1000.0)
        self.assertEqual([x.name for x in self.state.iterdir()], ["typing-worker.ts"])
        # 0.5s 内节流不写盘
        self.assertFalse(PTY.mark_user_typing(self.state, "worker", now=1000.2))
        self.assertAlmostEqual(float(p.read_text(encoding="utf-8")), 1000.0)
        # 超过 0.5s 再写新时间戳
        self.assertTrue(PTY.mark_user_typing(self.state, "worker", now=1000.55))
        self.assertAlmostEqual(float(p.read_text(encoding="utf-8")), 1000.55)
        self.assertTrue(PTY.user_typing_recently(self.state, "worker", 5.0, now=1004.0))
        self.assertFalse(PTY.user_typing_recently(self.state, "worker", 5.0, now=1006.0))
        # 非法/穿越名字一律不写不读
        for bad in ("../evil", "a/b", "a\\b", "..", ".", "", "x" * 33, "/" + "x" * 10):
            self.assertIsNone(PTY.typing_marker_path(self.state, bad), bad)
            self.assertFalse(PTY.mark_user_typing(self.state, bad, now=2000.0), bad)
            self.assertFalse(PTY.user_typing_recently(self.state, bad, now=2000.0), bad)
        self.assertFalse((self.tmp / "evil.ts").exists())
        self.assertFalse((self.tmp / "typing-..ts").exists())
        self.assertEqual([x.name for x in self.state.iterdir()], ["typing-worker.ts"])

    def test_input_allowed_writes_marker_and_throttles(self):
        ws = SimpleNamespace(sock=None, send_json=lambda *a, **k: True)
        conn = PTY.PtyConnection(ws, "p1", "worker", "hub-p1", "worker", [], 80, 24,
                                 state_dir=self.state)
        conn._write_pty = lambda data: True
        with mock.patch.object(PTY.time, "time", return_value=2000.0):
            self.assertTrue(conn._input_allowed(b"a"))
        p = self.state / "typing-worker.ts"
        self.assertTrue(p.is_file())
        self.assertAlmostEqual(float(p.read_text(encoding="utf-8")), 2000.0)
        # 0.5s 内再输入：节流不重写
        with mock.patch.object(PTY.time, "time", return_value=2000.1):
            self.assertTrue(conn._input_allowed(b"b"))
        self.assertAlmostEqual(float(p.read_text(encoding="utf-8")), 2000.0)
        with mock.patch.object(PTY.time, "time", return_value=2000.6):
            self.assertTrue(conn._input_allowed(b"c"))
        self.assertAlmostEqual(float(p.read_text(encoding="utf-8")), 2000.6)
        # 写 PTY 失败不记用户输入
        conn._write_pty = lambda data: False
        with mock.patch.object(PTY.time, "time", return_value=2010.0):
            self.assertFalse(conn._input_allowed(b"x"))
        self.assertAlmostEqual(float(p.read_text(encoding="utf-8")), 2000.6)
        # 只读状态不写标记
        ro_conn = PTY.PtyConnection(ws, "p1", "ro", "hub-p1", "ro", [], 80, 24,
                                    readonly_fn=lambda: True, state_dir=self.state)
        ro_conn._write_pty = lambda data: True
        self.assertFalse(ro_conn._input_allowed(b"x"))
        self.assertFalse((self.state / "typing-ro.ts").exists())

    def test_default_state_dir_resolution(self):
        with mock.patch.dict(os.environ, {"HUB_HOME": str(self.tmp / "single")}, clear=False):
            os.environ.pop("TMUXHUB_ROOT", None)
            os.environ.pop("AGENTHUB_ROOT", None)
            self.assertEqual(PTY._default_state_dir("p1"), self.tmp / "single" / "state")
        env = {"TMUXHUB_ROOT": str(self.tmp / "root")}
        with mock.patch.dict(os.environ, env, clear=False):
            os.environ.pop("HUB_HOME", None)
            os.environ.pop("AGENTHUB_ROOT", None)
            self.assertEqual(PTY._default_state_dir("p1"),
                             self.tmp / "root" / "projects" / "p1" / "state")


class DeliverTypingYieldTest(unittest.TestCase):
    def setUp(self):
        self.tmp, self.env = util.isolated_env(HUB_DELIVERD_AUTO="0")
        self.saved = dict(os.environ)
        for k, v in self.env.items():
            os.environ[k] = str(v)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(self.saved)))
        self.addCleanup(util.safe_rmtree, self.tmp)
        self.h = util.load_hub(self.env)
        self.h.INBOX.mkdir(parents=True, exist_ok=True)
        with contextlib.redirect_stdout(io.StringIO()):
            self.h.cmd_add(["a", "claude", "--model", "x", "--cwd", str(self.tmp)])
        self.h.pane_pids = lambda: {"a": 1}
        self.h.cli_running = lambda n, p=None: True
        self.h.detect_status = lambda n, a, p=None: ("idle", "", "")
        self.h._capture = lambda n, history=0: "────\n❯ \n────"
        self.pastes = []
        self.h._paste = lambda to, e: (self.pastes.append((to, e["id"])), True)[1]
        self.h._post_enter_check = lambda to, e, allow_placeholder=False: "ok"

    def test_deliver_pass_yields_when_user_typing_recently(self):
        entry = self.h.inbox_append("a", "tester", "hello")
        self.assertTrue(self.h.hubpty.mark_user_typing(self.h.HOME / "state", "a"))
        for _ in range(3):  # 连续多轮都跳过，仍留队列且不计失败/重试
            res = self.h.deliver_pass(confirm_sec=0)
            self.assertFalse(any(r[1] == "failed" for r in res), res)
        ent = {x["id"]: x for x in self.h.inbox_read("a")}[entry["id"]]
        self.assertEqual(ent["status"], "queued")
        self.assertEqual(ent.get("tries", 0), 0)
        self.assertNotIn("sent_ts", ent)
        self.assertEqual(self.pastes, [])

    def test_deliver_pass_resumes_after_typing_timeout(self):
        entry = self.h.inbox_append("a", "tester", "hello")
        state = self.h.HOME / "state"
        state.mkdir(parents=True, exist_ok=True)
        (state / "typing-a.ts").write_text(str(time.time() - 10.0), encoding="utf-8")
        res = self.h.deliver_pass(confirm_sec=0)
        ent = {x["id"]: x for x in self.h.inbox_read("a")}[entry["id"]]
        self.assertEqual(len(self.pastes), 1)
        self.assertEqual(self.pastes[0][0], "a")
        self.assertEqual(ent.get("tries"), 1)
        self.assertTrue(ent.get("sent_ts"))
        self.assertTrue(any(r[1] == "sent" for r in res), res)
        # 投递器确实按 STATE/name/within_sec=5.0 调用纯函数
        hub_src = (ROOT / "hub").read_text(encoding="utf-8")
        self.assertIn('hubpty.user_typing_recently(HOME / "state", to, within_sec=5.0)', hub_src)


if __name__ == "__main__":
    unittest.main()
