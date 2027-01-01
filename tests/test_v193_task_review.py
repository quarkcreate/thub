"""v1.9.3 A4：结构化任务验收（reviews/轮次/返工重审/历史兼容）。"""
import contextlib
import io
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import util


def run(m, *argv):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        m.CMDS[argv[0]](list(argv[1:]))
    return buf.getvalue()


class TaskReviewTest(unittest.TestCase):
    def setUp(self):
        self.tmp, self.env = util.isolated_env()
        self.old = dict(os.environ)
        os.environ.update({k: str(v) for k, v in self.env.items()})
        os.environ["HUB_AGENT"] = "worker"
        self.m = util.load_hub(self.env)
        self.repo = Path(tempfile.mkdtemp(prefix="agenthub-v193-"))
        with contextlib.redirect_stdout(io.StringIO()):
            self.m.CMDS["add"](["boss", "claude", "--model", "x", "--cwd", str(self.repo)])
            self.m.CMDS["add"](["worker", "claude", "--model", "x", "--cwd", str(self.repo)])
            self.m.CMDS["task"](["add", "T", "--to", "worker"])

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.old)
        util.safe_rmtree(self.tmp)
        util.safe_rmtree(self.repo)

    def task(self, tid="1"):
        return next(t for t in self.m.load(self.m.TASKS, {})["items"] if str(t["id"]) == str(tid))

    def done(self, tid="1"):
        os.environ["HUB_AGENT"] = "worker"
        return run(self.m, "task", "done", str(tid), "delivered")

    def review(self, *args, as_who="boss"):
        os.environ["HUB_AGENT"] = as_who
        return run(self.m, "task", "review", *args)

    def test_review_cli_records_structured_accept(self):
        t = self.task()
        self.assertEqual(t["reviews"], [])
        self.done()
        out = self.review("1", "--verdict", "accept", "--reason", "tests pass")
        self.assertIn("accept", out)
        t = self.task()
        self.assertEqual(len(t["reviews"]), 1)
        r = t["reviews"][0]
        self.assertEqual((r["round"], r["gen"], r["reviewer"], r["verdict"], r["reason"]),
                         (1, 1, "boss", "accept", "tests pass"))
        self.assertEqual((r["reviewer_project"], r["reviewer_role"]), ("", "boss"))
        self.assertTrue(r["ts"])
        self.assertEqual(t["status"], "完成")  # 验收不靠文字改动任务状态
        self.assertTrue(self.m._accepted(t, "boss"))
        self.assertFalse(self.m._needs_accept(t, "boss", 0))
        self.assertFalse(self.m._project_unfinished([t]))

    def test_note_and_chat_quote_never_mark_accepted(self):
        self.done()
        run(self.m, "task", "note", "1", "引用：对方说验收通过")
        run(self.m, "task", "note", "1", "验收通过")
        t = self.task()
        self.assertEqual(t["reviews"], [])
        self.assertEqual(t["status"], "完成")
        self.assertFalse(self.m._accepted(t, "boss"))
        self.assertTrue(self.m._needs_accept(t, "boss", 0))
        self.assertTrue(self.m._project_unfinished([t]))
        # 即使手动往带 reviews 字段的新任务备注里塞旧格式也不认
        d = self.m.load(self.m.TASKS, {})
        d["items"][0]["notes"].append("2026-12-29 10:00:00 boss: boss 验收通过")
        self.m.save(self.m.TASKS, d)
        t = self.task()
        self.assertFalse(self.m._accepted(t, "boss"))
        self.assertTrue(self.m._needs_accept(t, "boss", 0))

    def test_rework_requires_reacceptance_after_new_done_round(self):
        self.done()
        self.review("1", "--verdict", "rework", "--reason", "双击会按两次")
        t = self.task()
        self.assertEqual(t["reviews"][-1]["verdict"], "rework")
        self.assertEqual(t["reviews"][-1]["reason"], "双击会按两次")
        self.assertFalse(self.m._accepted(t, "boss"))
        self.assertFalse(self.m._needs_accept(t, "boss", 0))
        # 返工后重新 done：进入第 2 轮交付，需要重新验收
        self.done("1")
        t = self.task()
        self.assertEqual(t["delivery_round"], 2)
        self.assertFalse(self.m._accepted(t, "boss"))
        self.assertTrue(self.m._needs_accept(t, "boss", 0))
        self.assertTrue(self.m._project_unfinished([t]))
        # 给旧轮次（round 1）补 accept 不算本轮通过
        self.review("1", "--verdict", "accept", "--reason", "old round", "--round", "1")
        t = self.task()
        self.assertEqual(t["reviews"][-1]["round"], 1)
        self.assertFalse(self.m._accepted(t, "boss"))
        self.assertTrue(self.m._needs_accept(t, "boss", 0))
        # 第 2 轮 accept 才通过
        self.review("1", "--verdict", "accept", "--reason", "fixed")
        t = self.task()
        self.assertEqual(t["reviews"][-1]["round"], 2)
        self.assertEqual(t["reviews"][-1]["gen"], 2)
        self.assertTrue(self.m._accepted(t, "boss"))
        self.assertFalse(self.m._needs_accept(t, "boss", 0))

    def test_review_validation_and_owner_self_accept_ignored(self):
        self.done()
        with self.assertRaises(SystemExit):
            self.review("1", "--verdict", "maybe")
        with self.assertRaises(SystemExit):
            self.review("1", "--verdict", "accept", "--round", "0")
        with self.assertRaises(SystemExit):
            self.review("1", "--verdict", "accept", "--round", "abc")
        self.assertEqual(self.task()["reviews"], [])
        # 执行者自审（accept/rework）都必须报错拒绝且不落记录
        for v in ("accept", "rework"):
            with self.assertRaises(SystemExit):
                self.review("1", "--verdict", v, "--reason", "self", as_who="worker")
        self.assertEqual(self.task()["reviews"], [])
        # 手写一条执行者自审记录也不计入通过
        d = self.m.load(self.m.TASKS, {})
        d["items"][0]["reviews"] = [{"round": 1, "gen": 1, "reviewer": "worker",
                                       "verdict": "accept", "ts": "2026-12-29 10:00:00", "reason": "self"}]
        self.m.save(self.m.TASKS, d)
        t = self.task()
        self.assertFalse(self.m._accepted(t, "boss"))
        self.assertTrue(self.m._needs_accept(t, "boss", 0))

    def test_review_identity_permissions(self):
        self.done()
        with contextlib.redirect_stdout(io.StringIO()):
            self.m.CMDS["add"](["qa", "claude", "--model", "x", "--cwd", str(self.repo)])
        # 未登记身份与非总管普通会话都不能验收
        for who in ("other", "qa"):
            with self.assertRaises(SystemExit):
                self.review("1", "--verdict", "accept", as_who=who)
        self.assertEqual(self.task()["reviews"], [])
        # 人类面板用户允许验收
        util.panel_secret(self.m.HOME)
        self.m._PANEL_OK = True
        try:
            self.review("1", "--verdict", "accept", "--reason", "panel ok", as_who="worker")
        finally:
            self.m._PANEL_OK = False
        t = self.task()
        self.assertEqual(t["reviews"][-1]["reviewer"], "我")
        self.assertTrue(self.m._accepted(t, "boss"))
        self.assertFalse(self.m._needs_accept(t, "boss", 0))
        # 大总管也允许（多项目下按 hq boss 识别）
        with mock.patch.object(self.m, "_chief_boss_name", lambda: "chief"):
            self.assertTrue(self.m._reviewer_allowed({"owner": "worker"}, "chief", "boss"))
            self.assertFalse(self.m._reviewer_allowed({"owner": "chief"}, "chief", "boss"))

    def test_review_round_must_be_actually_delivered(self):
        # 未交付前不能验收
        for args in (("--verdict", "accept"), ("--verdict", "accept", "--round", "1")):
            with self.assertRaises(SystemExit):
                self.review("1", *args)
        self.assertEqual(self.task()["reviews"], [])
        self.done()
        # 只交付了第 1 轮，未来轮次必须拒绝
        with self.assertRaises(SystemExit):
            self.review("1", "--verdict", "accept", "--round", "2")
        with self.assertRaises(SystemExit):
            self.review("1", "--verdict", "accept", "--round", "9")
        self.assertEqual(self.task()["reviews"], [])
        self.review("1", "--verdict", "accept", "--round", "1")
        self.assertEqual(self.task()["reviews"][-1]["round"], 1)
        # rework 后重交 done，实际交付轮次递增到 2
        self.review("1", "--verdict", "rework", "--reason", "redo")
        self.done()
        t = self.task()
        self.assertEqual(t["delivery_round"], 2)
        with self.assertRaises(SystemExit):
            self.review("1", "--verdict", "accept", "--round", "3")
        self.review("1", "--verdict", "accept", "--round", "2")
        self.assertEqual(self.task()["reviews"][-1]["round"], 2)

    def test_unified_boss_check_in_acceptance_helpers(self):
        self.done()
        d = self.m.load(self.m.TASKS, {})
        d["items"][0]["reviews"] = [{"round": 1, "gen": 1, "reviewer": "qa",
                                       "verdict": "accept", "ts": "2026-12-29 10:00:00", "reason": ""}]
        self.m.save(self.m.TASKS, d)
        t = self.task()
        self.assertFalse(self.m._accepted(t, "boss"))
        self.assertTrue(self.m._needs_accept(t, "boss", 0))
        self.assertTrue(self.m._project_unfinished([t], "boss"))
        self.assertTrue(self.m._project_unfinished([t]))
        d = self.m.load(self.m.TASKS, {})
        d["items"][0]["reviews"][0]["reviewer"] = "boss"
        self.m.save(self.m.TASKS, d)
        t = self.task()
        self.assertTrue(self.m._accepted(t, "boss"))
        self.assertFalse(self.m._needs_accept(t, "boss", 0))
        self.assertFalse(self.m._project_unfinished([t], "boss"))
        self.assertFalse(self.m._project_unfinished([t]))

    def test_watchdog_text_guides_structured_review_cli(self):
        self.done()
        os.environ["HUB_WATCHDOG"] = "1"
        self.m.pane_pids = lambda: {"boss": 1, "worker": 2}
        self.m.cli_running = lambda n, p=None: True
        self.m.detect_status = lambda n, a, p=None: ("idle", "", "")
        self.m.deliver = lambda to, msg, sender=None: self.m.inbox_append(
            to, sender or self.m.current_sender(), msg)
        self.m.watchdog_tick(now=time.time())
        text = "\n".join(e["text"] for e in self.m.inbox_read("boss"))
        self.assertIn("待验收：#1", text)
        # #419：系统提醒只写事实，不再重复操作说明
        self.assertNotIn("hub task review <id> --verdict accept|rework", text)
        self.assertNotIn("请验收", text)

    def test_review_identity_requires_project_and_static_role(self):
        with mock.patch.object(self.m, "_chief_boss_name", lambda: "chief"):
            self.assertEqual(self.m._reviewer_role_for("boss", "p1", "p1", "boss"), "boss")
            # 其他项目同名 boss 不能验收本项目任务
            self.assertEqual(self.m._reviewer_role_for("boss", "p2", "p1", "boss"), "")
            # hq 总管只在 hq 身份下生效；同名在其他项目只算普通 boss/拒绝
            self.assertEqual(self.m._reviewer_role_for("chief", "hq", "p1", "boss"), "chief")
            self.assertEqual(self.m._reviewer_role_for("chief", "p1", "p1", "boss"), "")
            self.assertEqual(self.m._reviewer_role_for("chief", "p1", "p1", "chief"), "boss")
            self.assertEqual(self.m._reviewer_role_for("我", "p1", "p1", "boss"), "user")
            self.assertEqual(self.m._reviewer_role_for("终端", "p1", "p1", "boss"), "user")
        self.done()
        # 同一名字但 caller 项目不一致：CLI 必须拒绝
        with mock.patch.object(self.m, "caller", lambda: ("p2", "boss")):
            with self.assertRaises(SystemExit):
                self.review("1", "--verdict", "accept")
        self.assertEqual(self.task()["reviews"], [])
        # 大总管身份带 hq project 写盘并固化角色
        with mock.patch.object(self.m, "caller", lambda: ("hq", "chief")), \
                mock.patch.object(self.m, "_chief_boss_name", lambda: "chief"):
            self.review("1", "--verdict", "accept", "--reason", "chief ok")
        t = self.task()
        r = t["reviews"][-1]
        self.assertEqual((r["reviewer"], r["reviewer_project"], r["reviewer_role"]),
                         ("chief", "hq", "chief"))
        self.assertTrue(self.m._accepted(t, "boss", ""))
        # 其他项目同名 boss 的历史记录即使伪造角色也会被 project 校验挡住
        bad = dict(t, reviews=[dict(r, reviewer="boss", reviewer_project="p2", reviewer_role="boss")])
        self.assertFalse(self.m._accepted(bad, "boss", ""))

    def test_same_name_chief_cross_project_allowed_same_project_still_rejected(self):
        self.done()
        # 任务属于 p1、执行者是 worker；hq 大总管也叫 worker：不同项目同名，不是自审
        with mock.patch.object(self.m, "_current_project_key", lambda: "p1"), \
                mock.patch.object(self.m, "_chief_boss_name", lambda: "worker"), \
                mock.patch.object(self.m, "caller", lambda: ("hq", "worker")):
            self.review("1", "--verdict", "accept", "--reason", "hq chief")
        t = self.task("1")
        r = t["reviews"][-1]
        self.assertEqual((r["reviewer"], r["reviewer_project"], r["reviewer_role"]),
                         ("worker", "hq", "chief"))
        self.assertTrue(self.m._accepted(t, "boss", "p1"))
        # 同一项目里同名 worker 就是执行者自审：写入拒绝，历史记录也不认
        run(self.m, "task", "add", "T2", "--to", "worker")
        self.done("2")
        with mock.patch.object(self.m, "_current_project_key", lambda: "p1"), \
                mock.patch.object(self.m, "_chief_boss_name", lambda: "worker"), \
                mock.patch.object(self.m, "caller", lambda: ("p1", "worker")):
            with self.assertRaises(SystemExit):
                self.review("2", "--verdict", "accept")
        self.assertEqual(self.task("2")["reviews"], [])
        fake_self = dict(t, reviews=[dict(r, reviewer="worker", reviewer_project="p1",
                                          reviewer_role="boss")])
        self.assertFalse(self.m._accepted(fake_self, "boss", "p1"))

    def test_historical_frozen_role_survives_boss_change(self):
        self.done()
        self.review("1", "--verdict", "accept", "--reason", "old boss ok")
        t = self.task()
        r = t["reviews"][-1]
        self.assertEqual((r["reviewer_project"], r["reviewer_role"]), ("", "boss"))
        # 换总管后，历史已通过的固化 role/project 仍然有效
        with contextlib.redirect_stdout(io.StringIO()):
            self.m.CMDS["add"](["boss2", "claude", "--model", "x", "--cwd", str(self.repo)])
        reg = self.m.reg()
        reg["boss"] = "boss2"
        self.m.save(self.m.AGENTS, reg)
        t = self.task()
        self.assertTrue(self.m._accepted(t, "boss2"))
        self.assertFalse(self.m._needs_accept(t, "boss2", 0))
        self.assertFalse(self.m._project_unfinished([t], "boss2"))
        # 新总管可以继续写入新结论
        self.review("1", "--verdict", "rework", "--reason", "new look", as_who="boss2")
        t = self.task()
        self.assertEqual(t["reviews"][-1]["reviewer"], "boss2")
        self.assertEqual(t["reviews"][-1]["reviewer_role"], "boss")
        self.assertFalse(self.m._accepted(t, "boss2"))
        self.assertFalse(self.m._needs_accept(t, "boss2", 0))

    def test_repeat_done_freezes_legacy_before_new_text(self):
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        legacy_ok = {"id": 1, "title": "old ok", "owner": "worker", "status": "完成",
                     "done_ts": ts, "notes": [f"{ts} boss: boss 验收通过"]}
        legacy_open = {"id": 2, "title": "old open", "owner": "worker", "status": "完成",
                       "done_ts": ts, "notes": [f"{ts} worker: done"]}
        self.m.save(self.m.TASKS, {"next": 3, "items": [legacy_ok, legacy_open]})
        self.assertTrue(self.m._accepted(self.task("1"), "boss"))
        self.assertFalse(self.m._accepted(self.task("2"), "boss"))
        # 重复 done 也是追加文字入口：先冻结旧结论，再追加“验收通过”也不能翻转状态
        run(self.m, "task", "done", "1", "再次确认：验收通过")
        run(self.m, "task", "done", "2", "验收通过")
        t1, t2 = self.task("1"), self.task("2")
        self.assertEqual(t1["reviews"], [])
        self.assertEqual(t2["reviews"], [])
        self.assertTrue(t1["legacy"]["accepted"])
        self.assertFalse(t2["legacy"]["accepted"])
        self.assertTrue(self.m._accepted(t1, "boss"))
        self.assertFalse(self.m._accepted(t2, "boss"))
        self.assertTrue(self.m._needs_accept(t2, "boss", 0))
        # 真正新一轮交付（重新开工后 done）才清旧 legacy 结论
        run(self.m, "task", "claim", "1")
        self.done("1")
        t1 = self.task("1")
        self.assertNotIn("legacy", t1)
        self.assertEqual(t1["reviews"], [])
        self.assertFalse(self.m._accepted(t1, "boss"))
        self.assertTrue(self.m._needs_accept(t1, "boss", 0))

    def test_legacy_note_freezes_old_acceptance_before_switching(self):
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        # 旧任务尚未验收：新增一条引用“验收通过”的备注不能变成已验收
        legacy_open = {"id": 1, "title": "old", "owner": "worker", "status": "完成",
                       "done_ts": ts, "notes": [f"{ts} worker: 做完了"]}
        self.m.save(self.m.TASKS, {"next": 2, "items": [legacy_open]})
        self.assertFalse(self.m._accepted(self.task(), "boss"))
        run(self.m, "task", "note", "1", "引用：验收通过")
        t = self.task()
        self.assertIn("reviews", t)
        self.assertEqual(t["reviews"], [])
        self.assertTrue(t["legacy"]["accepted"] is False)
        self.assertEqual(t["legacy"]["round"], 1)
        self.assertFalse(self.m._accepted(t, "boss"))
        self.assertTrue(self.m._needs_accept(t, "boss", 0))
        # 旧任务原本已验收：冻结为 legacy.accepted=True，新备注仍保持已验收结论
        legacy_ok = {"id": 2, "title": "old ok", "owner": "worker", "status": "完成",
                     "done_ts": ts, "notes": [f"{ts} boss: boss 验收通过"]}
        self.m.save(self.m.TASKS, {"next": 3, "items": [legacy_ok]})
        self.assertTrue(self.m._accepted(self.task("2"), "boss"))
        run(self.m, "task", "note", "2", "再补一句验收通过引用")
        t2 = self.task("2")
        self.assertEqual(t2["reviews"], [])
        self.assertTrue(t2["legacy"]["accepted"])
        self.assertTrue(self.m._accepted(t2, "boss"))
        self.assertFalse(self.m._needs_accept(t2, "boss", 0))

    def test_legacy_task_without_reviews_remains_compatible(self):
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        legacy = {"id": 9, "title": "old", "owner": "worker", "status": "完成",
                  "done_ts": ts, "notes": [f"{ts} boss: boss 验收通过"]}
        self.assertNotIn("reviews", legacy)
        self.assertTrue(self.m._accepted(legacy, "boss"))
        self.assertFalse(self.m._needs_accept(legacy, "boss", 0))
        self.assertFalse(self.m._project_unfinished([legacy]))
        # 旧任务一旦写入结构化 review，就按新版规则判断（旧备注不再覆盖结构化结论）
        self.m.save(self.m.TASKS, {"next": 10, "items": [legacy]})
        self.review("9", "--verdict", "rework", "--reason", "needs another look")
        t = self.task("9")
        self.assertEqual(t["reviews"][-1]["round"], 1)
        self.assertEqual(t["reviews"][-1]["verdict"], "rework")
        self.assertFalse(self.m._accepted(t, "boss"))


if __name__ == "__main__":
    unittest.main()
