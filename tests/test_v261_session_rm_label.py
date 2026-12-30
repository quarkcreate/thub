"""v2.6.1：hub send 显示名唯一匹配（含 项目/label）+ hub rm --stop/--close 彻底关闭。"""
import contextlib
import io
import json
import os
import stat
import subprocess
import time
import unittest
from pathlib import Path

import util


class LabelBase(unittest.TestCase):
    def setUp(self):
        self.old = dict(os.environ)
        self.tmp, env = util.isolated_env()
        for k, v in env.items():
            os.environ[k] = str(v)
        self.h = util.load_hub(env)
        self.h.tmux = lambda *a, **k: subprocess.CompletedProcess(a, 1, "", "")
        self.h.INBOX.mkdir(parents=True, exist_ok=True)
        (self.h.HOME / "state").mkdir(parents=True, exist_ok=True)
        self.calls = []
        self.h.deliver_or_outbox = lambda project, to, msg, typed=False, sender=None: (
            self.calls.append((project, to, msg, typed)) or {"id": "m1", "_route": "outbox"})

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.old)
        util.safe_rmtree(self.tmp)

    def save_agents(self, agents, boss="boss"):
        self.h.save(self.h.AGENTS, {"boss": boss, "agents": agents})

    def send(self, args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.h.cmd_send(args)
        return out.getvalue()


class SendLabelSingleTest(LabelBase):
    def setUp(self):
        super().setUp()
        self.save_agents({
            "boss": {"kind": "claude", "cwd": str(self.tmp), "label": "总管显示"},
            "alice": {"kind": "claude", "cwd": str(self.tmp), "label": "前端"},
            "bob": {"kind": "codex", "cwd": str(self.tmp), "label": "后端"},
            "frontend": {"kind": "codex", "cwd": str(self.tmp), "label": "其他"},
            "carol": {"kind": "codex", "cwd": str(self.tmp), "label": "frontend"},
            "dave": {"kind": "codex", "cwd": str(self.tmp), "label": "boss"},
            "dup1": {"kind": "codex", "cwd": str(self.tmp), "label": "开发"},
            "dup2": {"kind": "codex", "cwd": str(self.tmp), "label": "开发"},
        })

    def test_label_unique_exact_name_and_boss_priority(self):
        self.send(["前端", "hello"])
        self.assertEqual(self.calls[-1][:3], (None, "alice", "hello"))
        self.send(["后端", "hi"])
        self.assertEqual(self.calls[-1][:3], (None, "bob", "hi"))
        # 精确底层 name 优先于其他会话的 label
        self.send(["frontend", "exact"])
        self.assertEqual(self.calls[-1][:3], (None, "frontend", "exact"))
        # boss 别名优先于 label=boss 的会话
        self.send(["boss", "to-boss"])
        self.assertEqual(self.calls[-1][:3], (None, "boss", "to-boss"))
        # 精确底层 name 直接命中
        self.send(["alice", "x"])
        self.assertEqual(self.calls[-1][:3], (None, "alice", "x"))
        # 代发后缀剥离后仍按 label 解析
        self.send(["前端" + self.h.OUTBOX_MARK, "relay"])
        self.assertEqual(self.calls[-1][:3], (None, "alice", "relay"))
        # 未命中底层名/ label：保持原行为按原字符串路由（不误匹配别人）
        self.send(["nobody", "unknown"])
        self.assertEqual(self.calls[-1][:3], (None, "nobody", "unknown"))

    def test_duplicate_label_rejected_with_underlying_ids(self):
        with self.assertRaises(SystemExit) as cm:
            self.send(["开发", "should-not-send"])
        msg = str(cm.exception)
        self.assertIn("开发", msg)
        self.assertIn("dup1", msg)
        self.assertIn("dup2", msg)
        self.assertEqual(self.calls, [])
        # 精确底层名仍可发送
        self.send(["dup1", "direct"])
        self.assertEqual(self.calls[-1][:3], (None, "dup1", "direct"))


class SendLabelMultiTest(unittest.TestCase):
    def setUp(self):
        self.old = dict(os.environ)
        self.root, env = util.isolated_root()
        self.env = {k: v for k, v in env.items() if v is not None}
        self.env["HUB_PROJECT"] = "hq"
        for k, v in self.env.items():
            os.environ[k] = str(v)
        for p in ("hq", "p1", "p2"):
            d = self.root / "projects" / p
            (d / "inbox").mkdir(parents=True, exist_ok=True)
            (d / "state").mkdir(parents=True, exist_ok=True)
        (self.root / "projects.json").write_text(json.dumps({"projects": {
            "hq": {"name": "hq", "title": "hq", "dir": str(self.root / "projects" / "hq"),
                   "session": "hub-hq", "status": "active"},
            "p1": {"name": "p1", "title": "p1", "dir": str(self.root / "projects" / "p1"),
                   "session": "hub-p1", "status": "active"},
            "p2": {"name": "p2", "title": "p2", "dir": str(self.root / "projects" / "p2"),
                   "session": "hub-p2", "status": "active"},
        }}, ensure_ascii=False))
        agents = {
            "hq": {"boss": "boss", "agents": {"boss": {"kind": "claude", "cwd": str(self.root)}}},
            "p1": {"boss": "boss", "agents": {
                "boss": {"kind": "claude", "cwd": str(self.root)},
                "w1": {"kind": "claude", "cwd": str(self.root), "label": "设计"},
                "w2": {"kind": "codex", "cwd": str(self.root), "label": "设计"},
                "w3": {"kind": "codex", "cwd": str(self.root), "label": "测试"},
            }},
            "p2": {"boss": "boss", "agents": {
                "boss": {"kind": "claude", "cwd": str(self.root)},
                "x1": {"kind": "claude", "cwd": str(self.root), "label": "设计"},
                "x2": {"kind": "codex", "cwd": str(self.root), "label": "测试"},
                "x3": {"kind": "codex", "cwd": str(self.root), "label": "独有"},
            }},
        }
        for p, data in agents.items():
            (self.root / "projects" / p / "agents.json").write_text(
                json.dumps(data, ensure_ascii=False), encoding="utf-8")
        self.h = util.load_hub(self.env)
        self.h.tmux = lambda *a, **k: subprocess.CompletedProcess(a, 1, "", "")
        self.calls = []
        self.h.deliver_or_outbox = lambda project, to, msg, typed=False, sender=None: (
            self.calls.append((project, to, msg)) or {"id": "m1", "_route": "outbox"})

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.old)
        util.safe_rmtree(self.root)

    def send(self, args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.h.cmd_send(args)
        return out.getvalue()

    def test_project_label_unique_ambiguous_and_no_cross_project(self):
        # p1/设计 同项目两个会话同 label：拒绝并列出底层 ID（不把 p2/x1 算进来）
        with self.assertRaises(SystemExit) as cm:
            self.send(["p1/设计", "no"])
        msg = str(cm.exception)
        self.assertIn("w1", msg)
        self.assertIn("w2", msg)
        self.assertNotIn("x1", msg)
        self.assertEqual(self.calls, [])
        # p2/设计 唯一命中 x1；不跨到 p1
        self.send(["p2/设计", "ok"])
        self.assertEqual(self.calls[-1], ("p2", "x1", "ok"))
        # 项目/测试 各自在自己的项目里匹配
        self.send(["p1/测试", "one"])
        self.assertEqual(self.calls[-1], ("p1", "w3", "one"))
        self.send(["p2/测试", "two"])
        self.assertEqual(self.calls[-1], ("p2", "x2", "two"))
        # p1/独有：p1 无此 label，绝不跨项目误匹配 p2/x3，按原字符串排队
        self.send(["p1/独有", "fallback"])
        self.assertEqual(self.calls[-1], ("p1", "独有", "fallback"))
        # 项目/底层名、项目/boss 优先
        self.send(["p1/w1", "named"])
        self.assertEqual(self.calls[-1], ("p1", "w1", "named"))
        self.send(["p2/boss", "b"])
        self.assertEqual(self.calls[-1], ("p2", "boss", "b"))

    def test_plain_label_only_matches_current_project(self):
        with self.h.use_project("p1"):
            self.send(["测试", "p1-only"])
            self.assertEqual(self.calls[-1], ("p1", "w3", "p1-only"))
            with self.assertRaises(SystemExit) as cm:
                self.send(["设计", "ambiguous-p1"])
            msg = str(cm.exception)
            self.assertIn("w1", msg)
            self.assertIn("w2", msg)
            self.assertNotIn("x1", msg)
            # p2 有“独有”，p1 没有：不回落到别的项目
            self.send(["独有", "no-cross"])
            self.assertEqual(self.calls[-1], ("p1", "独有", "no-cross"))


class RmStopCloseTest(LabelBase):
    def setUp(self):
        super().setUp()
        self.save_agents({
            "boss": {"kind": "claude", "cwd": str(self.tmp)},
            "cx": {"kind": "codex", "cwd": str(self.tmp)},
            "cy": {"kind": "codex", "cwd": str(self.tmp)},
            "cz": {"kind": "codex", "cwd": str(self.tmp)},
            "w2": {"kind": "codex", "cwd": str(self.tmp)},
        })

    def rm(self, args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.h.cmd_rm(args)
        return out.getvalue()

    def prepare_artifacts(self, name):
        self.h.inbox_write(name, [{"id": "q1", "from": "boss", "to": name,
                                   "ts": "2026-12-23 10:00:00", "text": "未送",
                                   "status": "queued", "tries": 0, "read": False}])
        qp = self.h.HOME / "state" / f"{name}.quota.json"
        qp.write_text(json.dumps({"name": name, "reset_at": 123}), encoding="utf-8")
        ob = self.h.HOME / "state" / "outbox.jsonl"
        entry = {"id": "a" * 12, "at": time.time(), "ts": self.h.NOW(), "from": "boss",
                 "project": "", "to": name, "text": f"给 {name} 的代发"}
        ob.write_text(json.dumps(entry, ensure_ascii=False) + "\n", encoding="utf-8")
        return qp

    def test_rm_without_flag_keeps_legacy_behavior(self):
        calls = []
        self.h.tmux = lambda *a, **k: (calls.append(a) or subprocess.CompletedProcess(a, 1, "", ""))
        qp = self.prepare_artifacts("cx")
        out = self.rm(["cx"])
        self.assertIn("已移除 cx", out)
        self.assertIn("窗口请手动关", out)
        self.assertEqual(calls, [])  # 不加参数不关窗口
        self.assertNotIn("cx", self.h.reg()["agents"])
        removed = self.h.INBOX / "removed"
        self.assertEqual(len([p for p in removed.glob("cx-*.jsonl")
                              if not p.name.endswith(".outbox.jsonl")]), 1)
        self.assertEqual(len(list(removed.glob("cx-*.quota.json"))), 1)
        self.assertEqual(len(list(removed.glob("cx-*.outbox.jsonl"))), 1)
        self.assertFalse(qp.exists())
        self.assertFalse((self.h.INBOX / "cx.jsonl").exists())
        self.assertEqual(self.h._outbox_read(), [])

    def test_rm_stop_and_close_kill_window_before_archiving(self):
        events = []
        self.h.tmux = lambda *a, **k: (
            events.append(("tmux", a)) or subprocess.CompletedProcess(a, 1, "", ""))
        orig_archive = self.h.archive_removed_inbox
        self.h.archive_removed_inbox = lambda name: (events.append(("archive", name)) or orig_archive(name))
        qp = self.prepare_artifacts("cx")
        out = self.rm(["--stop", "cx"])
        self.assertIn("已移除 cx", out)
        self.assertIn("已关闭", out)
        self.assertNotIn("窗口请手动关", out)
        tmux_calls = [e[1] for e in events if e[0] == "tmux"]
        self.assertEqual(tmux_calls, [("kill-window", "-t", f"{self.h.SESSION}:cx")])
        # 关窗口必须在归档/移除之前
        self.assertLess([e[0] for e in events].index("tmux"), [e[0] for e in events].index("archive"))
        self.assertNotIn("cx", self.h.reg()["agents"])
        removed = self.h.INBOX / "removed"
        self.assertEqual(len([p for p in removed.glob("cx-*.jsonl")
                              if not p.name.endswith(".outbox.jsonl")]), 1)
        self.assertEqual(len(list(removed.glob("cx-*.quota.json"))), 1)
        self.assertEqual(len(list(removed.glob("cx-*.outbox.jsonl"))), 1)
        self.assertFalse(qp.exists())
        # --close 也可放在名字后面
        events.clear()
        self.prepare_artifacts("cy")
        out2 = self.rm(["cy", "--close"])
        self.assertIn("已移除 cy", out2)
        self.assertIn("已关闭", out2)
        self.assertEqual([e[1] for e in events if e[0] == "tmux"],
                         [("kill-window", "-t", f"{self.h.SESSION}:cy")])
        self.assertNotIn("cy", self.h.reg()["agents"])
        # 两个 flag 同时给只关一次
        events.clear()
        out3 = self.rm(["--stop", "--close", "cz"])
        self.assertIn("已移除 cz", out3)
        self.assertEqual(len([e for e in events if e[0] == "tmux"]), 1)
        self.assertNotIn("cz", self.h.reg()["agents"])

    def test_rm_flag_validation_no_kill_on_missing_or_bad_args(self):
        calls = []
        self.h.tmux = lambda *a, **k: (calls.append(a) or subprocess.CompletedProcess(a, 1, "", ""))
        before = self.h.reg()
        for args in (["--stop", "missing"], ["--close", "missing"],
                     ["--bogus", "cx"], ["--stop"], ["cx", "cy"], ["cx", "--bogus"]):
            with self.assertRaises(SystemExit, msg=repr(args)):
                self.rm(args)
        self.assertEqual(calls, [])
        self.assertEqual(self.h.reg(), before)
        # 无效名字也拒绝且不关窗口
        with self.assertRaises(SystemExit):
            self.rm(["--stop", "../cx"])
        self.assertEqual(calls, [])
        self.assertEqual(self.h.reg(), before)


if __name__ == "__main__":
    unittest.main()
