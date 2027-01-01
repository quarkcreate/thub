"""#419 减少系统消息：有事才叫醒总管。"""
import contextlib
import io
import json
import os
import time
import unittest
from pathlib import Path

import util


def run(m, *argv):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        m.CMDS[argv[0]](list(argv[1:]))
    return buf.getvalue()


def stamp(ts):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))


class Watchdog419Base(unittest.TestCase):
    def setUp(self):
        self.tmp, env = util.isolated_env(HUB_WATCHDOG="1", HUB_NOTIFY="0",
                                          HUB_DELIVERD_AUTO="0")
        self.saved = dict(os.environ)
        for k, v in env.items():
            os.environ[k] = str(v)
        self.env = env
        self.h = util.load_hub(env)
        cfg = self.h.hubconfig.load()
        cfg["watchdog_recover_boss"] = False
        self.h.hubconfig.save(cfg)
        run(self.h, "add", "boss", "claude", "--model", "opus", "--boss")
        run(self.h, "add", "worker", "claude", "--model", "sonnet")
        self.roles = {"boss": "idle", "worker": "idle"}
        self.screens = {"boss": "────\n❯ \n────", "worker": "────\n❯ \n────"}
        self.sent = []
        self.h.pane_pids = lambda: {"boss": 1, "worker": 2}
        self.h.cli_running = lambda n, p=None: True
        self.h.detect_status = lambda n, a, p=None: (self.roles.get(n, "idle"), "", "")
        self.h._capture = lambda n, history=0: self.screens.get(n, "")
        self.h._capture_input = lambda n, history=0: self.screens.get(n, "")
        self._orig_sleep = self.h.time.sleep
        self.h.time.sleep = lambda s: None

        def _deliver(to, msg, sender=None, extra=None):
            self.sent.append((to, msg, sender, extra or {}))
            return self.h.inbox_append(to, sender or self.h.current_sender(), msg, extra=extra)
        self.h.deliver = _deliver

    def tearDown(self):
        self.h.time.sleep = self._orig_sleep
        os.environ.clear()
        os.environ.update(self.saved)
        util.safe_rmtree(self.tmp)

    def save_tasks(self, items):
        self.h.save(self.h.TASKS, {"next": 100, "items": items})

    def tasks(self):
        return self.h.load(self.h.TASKS, {"next": 1, "items": []})["items"]


class Watchdog419Test(Watchdog419Base):
    def test_idle_two_hours_sends_zero_messages(self):
        self.save_tasks([{"id": 1, "title": "T", "owner": "", "status": "待办", "notes": []}])
        now = time.time()
        for i in range(13):
            self.h.watchdog_tick(now=now + i * 600)
        self.assertEqual(self.sent, [])
        self.assertEqual(self.h.inbox_read("boss"), [])
        cfg = self.h.hubconfig.load()
        cfg["watchdog_recover_boss"] = False
        self.h.hubconfig.save(cfg)

    def test_accept_reminds_once_per_task_round_across_restart(self):
        now = time.time()
        self.save_tasks([{"id": 1, "title": "T", "owner": "worker", "status": "完成",
                          "done_ts": stamp(now), "notes": [], "delivery_round": 1}])
        self.h.watchdog_tick(now=now)
        self.h.watchdog_tick(now=now + 11 * 60)
        self.h.watchdog_tick(now=now + 22 * 60)
        acc = [m for to, m, s, e in self.sent if to == "boss" and "待验收" in m]
        self.assertEqual(len(acc), 1, self.sent)
        self.assertLessEqual(len(acc[0]), 80)
        self.assertNotIn("请验收", acc[0])
        self.assertEqual(int(self.tasks()[0].get("accept_reminded_round") or 0), 1)
        # 投递程序重启后（重新加载模块、沿用同一数据目录）不重发
        env2 = dict(self.env, HUB_WATCHDOG="1", HUB_NOTIFY="0", HUB_DELIVERD_AUTO="0")
        h2 = util.load_module(util.ROOT / "hub", env2)
        sent2 = []
        h2.pane_pids = lambda: {"boss": 1, "worker": 2}
        h2.cli_running = lambda n, p=None: True
        h2.detect_status = lambda n, a, p=None: ("idle", "", "")
        h2._capture = lambda n, history=0: "────\n❯ \n────"
        h2.time.sleep = lambda s: None
        h2.deliver = lambda to, msg, sender=None, extra=None: sent2.append((to, msg, extra))
        h2.watchdog_tick(now=now + 33 * 60)
        self.assertFalse(any(to == "boss" and "待验收" in m for to, m, e in sent2), sent2)
        # 重新提交新一轮，再补催一次
        items = self.tasks()
        items[0]["delivery_round"] = 2
        items[0]["done_ts"] = stamp(now + 40 * 60)
        self.save_tasks(items)
        h2.watchdog_tick(now=now + 44 * 60)
        acc2 = [m for to, m, e in sent2 if to == "boss" and "待验收" in m]
        self.assertEqual(len(acc2), 1, sent2)
        h2.watchdog_tick(now=now + 60 * 60)
        self.assertEqual(len([m for to, m, e in sent2 if to == "boss" and "待验收" in m]), 1)

    def test_unread_reminds_once_per_batch(self):
        now = time.time()
        e = self.h.inbox_append("boss", "worker", "hello")
        es = self.h.inbox_read("boss")
        es[-1].update(status="delivered", ts=stamp(now - 1000), read=False)
        self.h.inbox_write("boss", es)
        self.h.watchdog_tick(now=now)
        self.h.watchdog_tick(now=now + 30)
        self.h.watchdog_tick(now=now + 11 * 60)
        msgs = [m for to, m, s, e in self.sent if to == "boss" and "未读通知" in m]
        self.assertEqual(len(msgs), 1, self.sent)
        self.assertLessEqual(len(msgs[0]), 80)
        # 新的一条未读出现 -> 再提醒一次
        self.h.inbox_append("boss", "worker", "second")
        es = self.h.inbox_read("boss")
        for x in es:
            if x.get("text") == "second":
                x.update(status="delivered", ts=stamp(now - 500), read=False)
        self.h.inbox_write("boss", es)
        self.h.watchdog_tick(now=now + 12 * 60)
        msgs = [m for to, m, s, e in self.sent if to == "boss" and "未读通知" in m]
        self.assertEqual(len(msgs), 2, self.sent)

    def test_stale_reminds_owner_once_new_note_resets_no_boss_repeat(self):
        now = time.time()
        self.save_tasks([{"id": 1, "title": "T", "owner": "worker", "status": "进行中",
                          "created": stamp(now - 3600), "notes": []}])
        self.h.watchdog_tick(now=now)
        self.h.watchdog_tick(now=now + 30)
        self.h.watchdog_tick(now=now + 11 * 60)
        owner_msgs = [m for to, m, s, e in self.sent if to == "worker" and "进行中超过" in m]
        boss_msgs = [m for to, m, s, e in self.sent if to == "boss" and "进行中超过" in m]
        self.assertEqual(len(owner_msgs), 1, self.sent)
        self.assertEqual(boss_msgs, [])
        self.assertLessEqual(len(owner_msgs[0]), 80)
        self.assertNotIn("请汇报进度", owner_msgs[0])
        # 有新备注重新计时
        note_now = stamp(now + 11 * 60)
        items = self.tasks()
        items[0]["notes"].append(note_now + " worker: 新进展")
        self.save_tasks(items)
        self.h.watchdog_tick(now=now + 20 * 60)
        self.assertEqual(len([m for to, m, s, e in self.sent
                              if to == "worker" and "进行中超过" in m]), 1)
        self.h.watchdog_tick(now=now + 50 * 60)
        self.assertEqual(len([m for to, m, s, e in self.sent
                              if to == "worker" and "进行中超过" in m]), 2)

    def test_ask_immediate_short_and_changed_box_again(self):
        self.roles["worker"] = "ask"
        self.roles["boss"] = "busy"
        dlg_a = "Do you want to proceed?\n❯ 1. Yes\n  2. No\nenter to confirm"
        dlg_b = "Do you trust the files in this folder?\n❯ 1. No, exit\n  2. Yes, I trust this folder"
        self.screens["worker"] = dlg_a
        now = time.time()
        self.h.watchdog_tick(now=now)
        asks = [m for to, m, s, e in self.sent if to == "boss" and "卡在确认框" in m]
        self.assertEqual(len(asks), 1, self.sent)
        self.assertIn("先 hub ask-info worker", asks[0])
        self.assertLessEqual(len(asks[0]), 80)
        self.h.watchdog_tick(now=now + 5)
        self.assertEqual(len([m for to, m, s, e in self.sent
                              if to == "boss" and "卡在确认框" in m]), 1)
        self.screens["worker"] = dlg_b
        self.h.watchdog_tick(now=now + 10)
        self.assertEqual(len([m for to, m, s, e in self.sent
                              if to == "boss" and "卡在确认框" in m]), 2)

    def test_blocked_immediate_while_boss_busy_and_short(self):
        self.roles["boss"] = "busy"
        self.save_tasks([{"id": 1, "title": "T", "owner": "worker", "status": "受阻",
                          "notes": []}])
        self.h.watchdog_tick(now=time.time())
        msgs = [m for to, m, s, e in self.sent if to == "boss" and "受阻" in m]
        self.assertEqual(len(msgs), 1, self.sent)
        self.assertLessEqual(len(msgs[0]), 80)
        self.assertNotIn("请验收", msgs[0])


class ReminderRules419Test(Watchdog419Base):
    def test_replacement_expiry_resolved_and_user_msgs_untouched(self):
        now = time.time()
        c = self.h.inbox_append
        c("boss", "看门狗", "[看门狗] 任务 #1 进行中超过 30 分钟无备注",
          extra={"sys_kind": "stale", "sys_role": "watchdog", "sys_ref": "1"})
        c("boss", "看门狗", "[看门狗] 任务 #2 进行中超过 30 分钟无备注",
          extra={"sys_kind": "stale", "sys_role": "watchdog", "sys_ref": "2"})
        queued = [e for e in self.h.inbox_read("boss") if e.get("status") == "queued"]
        self.assertEqual(len(queued), 1)
        self.assertIn("#2", queued[0]["text"])
        # 会话/用户消息同名同内容不替换、不丢弃
        c("boss", "worker", "same")
        c("boss", "worker", "same")
        c("boss", "boss", "same")
        same = [e for e in self.h.inbox_read("boss")
                if e.get("from") in ("worker", "boss") and e.get("text") == "same"]
        self.assertEqual(len(same), 3)
        # 看门狗排队超过 30 分钟丢弃；投递失败通知不因超时丢弃
        old = stamp(now - 1801)
        c("boss", "看门狗", "[看门狗] 受阻：#1", ts=old,
          extra={"sys_kind": "blocked", "sys_role": "watchdog"})
        c("boss", "投递器", "给 worker 的消息 abc 投递失败（x）", ts=old,
          extra={"sys_kind": "deliver_failed", "sys_role": "deliverer",
                 "sys_target": "worker"})
        agents = self.h.reg()["agents"]
        kept, drops = self.h._filter_system_reminders(
            "boss", [e for e in self.h.inbox_read("boss") if e.get("status") == "queued"],
            now, agents)
        self.assertTrue(any("expired" == v for v in drops.values()), drops)
        self.assertFalse(any(e["text"].startswith("给 worker 的消息 abc")
                             and e["id"] in drops for e in kept), drops)
        es = self.h.inbox_read("boss")
        exp = next(e for e in es if "受阻：#1" in e["text"])
        self.assertEqual(exp["status"], "cancelled")
        fail = next(e for e in es if "投递失败" in e["text"])
        self.assertEqual(fail["status"], "queued")
        # 已解决：待验收/受阻/未读/确认框
        now = time.time()
        self.save_tasks([
            {"id": 1, "title": "T1", "owner": "worker", "status": "完成",
             "done_ts": stamp(now), "notes": [], "reviews": [
                 {"round": 1, "gen": 1, "reviewer": "boss", "reviewer_project": "",
                  "reviewer_role": "boss", "verdict": "accept", "ts": stamp(now),
                  "reason": "ok"}]},
            {"id": 2, "title": "T2", "owner": "worker", "status": "完成", "notes": []}])
        c("boss", "看门狗", "[看门狗] 待验收：#1",
          extra={"sys_kind": "accept", "sys_role": "watchdog", "sys_refs": ["1"]})
        c("boss", "看门狗", "[看门狗] 受阻：#2",
          extra={"sys_kind": "blocked", "sys_role": "watchdog", "sys_refs": ["2"]})
        c("boss", "看门狗", "[看门狗] 确认框 #1",
          extra={"sys_kind": "ask", "sys_role": "watchdog", "sys_ref": "worker",
                 "sys_fp": "oldfp"})
        u = c("boss", "worker", "待读")
        es = self.h.inbox_read("boss")
        for x in es:
            if x.get("id") == u["id"]:
                x.update(status="delivered", read=True)
        self.h.inbox_write("boss", es)
        c("boss", "看门狗", "[看门狗] 有 1 条未读通知",
          extra={"sys_kind": "unread", "sys_role": "watchdog", "sys_refs": [u["id"]]})
        self.screens["worker"] = "普通输出\n────\n❯ \n────"
        q = [e for e in self.h.inbox_read("boss") if e.get("status") == "queued"]
        kept2, drops2 = self.h._filter_system_reminders("boss", q, now, agents)
        self.assertEqual(set(drops2.values()), {"resolved"}, drops2)
        kinds = {e.get("sys_kind") for e in kept2}
        self.assertNotIn("accept", kinds)
        self.assertNotIn("blocked", kinds)
        self.assertNotIn("ask", kinds)
        self.assertNotIn("unread", kinds)


class DeliveryEvidence419Test(Watchdog419Base):
    def setUp(self):
        super().setUp()
        r = self.h.reg()
        r["agents"]["worker"]["session_id"] = "11111111-2222-3333-4444-555555555555"
        r["agents"]["worker"]["kind"] = "claude"
        self.h.save(self.h.AGENTS, r)

    def _entry(self, text="hello"):
        return self.h.inbox_append("worker", "tester", text)

    def test_input_only_marker_is_not_evidence(self):
        e = self._entry()
        marker = self.h._marker(e)
        self.screens["worker"] = f"────\n❯ [来自 tester] hello {marker}\n────"
        res = self.h._mark_failed_or_evidence("worker", e, "3 次未确认送达")
        self.assertEqual(res, "failed")
        self.assertEqual(self.h.inbox_read("worker")[-1]["status"], "failed")

    def test_marker_outside_input_is_evidence(self):
        e = self._entry()
        marker = self.h._marker(e)
        self.screens["worker"] = f"回复内容 {marker}\n────\n❯ \n────"
        res = self.h._mark_failed_or_evidence("worker", e, "err")
        self.assertEqual(res, "delivered")
        ent = next(x for x in self.h.inbox_read("worker") if x["id"] == e["id"])
        self.assertEqual(ent["status"], "delivered")
        self.assertTrue(ent.get("read"))

    def test_transcript_full_id_or_marker_is_evidence_but_partial_is_not(self):
        sid = "11111111-2222-3333-4444-555555555555"
        tdir = self.tmp / ".claude" / "projects" / "proj"
        tdir.mkdir(parents=True, exist_ok=True)
        tfile = tdir / f"{sid}.jsonl"

        def user_rec(text):
            return json.dumps({"type": "user", "message": {"role": "user", "content": text}},
                              ensure_ascii=False) + "\n"

        # 只出现内容/半截编号不算证据
        e1 = self._entry("same-content")
        tfile.write_text(user_rec("same-content #" + e1["id"][:3]))
        self.assertEqual(self.h._mark_failed_or_evidence("worker", e1, "err1"), "failed")
        # 完整短码（用户输入记录）算证据
        e2 = self._entry("second")
        tfile.write_text(user_rec("got " + self.h._marker(e2)))
        self.assertEqual(self.h._mark_failed_or_evidence("worker", e2, "err2"), "delivered")
        # 完整消息编号也算证据
        e3 = self._entry("third")
        tfile.write_text(user_rec([{"type": "text", "text": "id " + e3["id"]}]))
        self.assertEqual(self.h._mark_failed_or_evidence("worker", e3, "err3"), "delivered")
        # 助手回复、工具输出（含查收件箱带出编号）都不算证据
        e4 = self._entry("fourth")
        tfile.write_text(
            json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "text", "text": self.h._marker(e4)}]}}) + "\n" +
            json.dumps({"type": "user", "message": {"role": "user", "content": [
                {"type": "tool_result", "content": "inbox " + self.h._marker(e4)}]}}) + "\n")
        self.assertEqual(self.h._mark_failed_or_evidence("worker", e4, "err4"), "failed")
        e5 = self._entry("fifth")
        tfile.write_text(
            json.dumps({"type": "response_item", "payload": {
                "type": "function_call_output", "output": self.h._marker(e5)}}) + "\n" +
            json.dumps({"type": "response_item", "payload": {
                "type": "message", "role": "assistant",
                "content": [{"type": "output_text", "text": self.h._marker(e5)}]}}) + "\n")
        self.assertEqual(self.h._mark_failed_or_evidence("worker", e5, "err5"), "failed")
        # codex 用户输入记录算证据
        e6 = self._entry("sixth")
        tfile.write_text(json.dumps({"type": "response_item", "payload": {
            "type": "message", "role": "user",
            "content": [{"type": "input_text", "text": self.h._marker(e6)}]}}) + "\n")
        self.assertEqual(self.h._mark_failed_or_evidence("worker", e6, "err6"), "delivered")

    def test_failures_same_recipient_merge_within_10min(self):
        now = time.time()
        self.h._record_delivery_failure("boss", "worker", "id1", "原因甲", now=now)
        self.h._record_delivery_failure("boss", "worker", "id2", "原因乙", now=now + 60)
        self.h._record_delivery_failure("boss", "worker", "id3", "原因丙", now=now + 120)
        notices = [e for e in self.h.inbox_read("boss")
                   if e.get("sys_kind") == "deliver_failed"]
        self.assertEqual(len(notices), 1, notices)
        txt = notices[0]["text"]
        self.assertIn("3 条", txt)
        self.assertIn("worker", txt)
        self.assertIn("原因甲", txt)
        self.assertIn("原因丙", txt)
        self.assertLessEqual(len(txt), 80)
        # 超过 30 分钟也不会因超时被丢
        kept, drops = self.h._filter_system_reminders(
            "boss", self.h.inbox_read("boss"), now + 3600, self.h.reg()["agents"])
        self.assertFalse(drops)
        self.assertTrue(any(e is not None and e.get("sys_kind") == "deliver_failed" for e in kept))


class TaskNotify419Test(Watchdog419Base):
    def test_done_and_block_summaries_keep_full_note(self):
        self.save_tasks([{"id": 1, "title": "T", "owner": "worker", "status": "已分配",
                          "notes": []}])
        os.environ["HUB_AGENT"] = "worker"
        long_done = "结" * 300
        run(self.h, "task", "done", "1", long_done)
        t = self.tasks()[0]
        self.assertIn(long_done, t["notes"][-1])
        boss_es = [e for e in self.h.inbox_read("boss") if e.get("sys_kind") == "task_done"]
        self.assertEqual(len(boss_es), 1, self.h.inbox_read("boss"))
        txt = boss_es[0]["text"]
        self.assertIn("完成", txt)
        self.assertIn("worker", txt)
        self.assertIn("结" * 200, txt)
        self.assertNotIn("结" * 201, txt)
        self.assertIn("全文：hub task show 1", txt)
        os.environ["HUB_AGENT"] = "worker"
        long_block = "阻" * 500
        run(self.h, "task", "block", "1", long_block)
        t = self.tasks()[0]
        self.assertIn(long_block, t["notes"][-1])
        blocked = [e for e in self.h.inbox_read("boss") if e.get("sys_kind") == "task_blocked"]
        self.assertEqual(len(blocked), 1, self.h.inbox_read("boss"))
        txt = blocked[0]["text"]
        self.assertIn("受阻", txt)
        self.assertIn("阻" * 400, txt)
        self.assertNotIn("阻" * 401, txt)
        self.assertIn("全文：hub task show 1", txt)

    def test_review_rework_notifies_owner_and_keeps_400_chars(self):
        now = time.time()
        self.save_tasks([{"id": 1, "title": "T", "owner": "worker", "status": "完成",
                          "done_ts": stamp(now), "delivery_round": 1, "notes": [],
                          "reviews": []}])
        os.environ["HUB_AGENT"] = "boss"
        reason = "退" * 500
        run(self.h, "task", "review", "1", "--verdict", "rework", "--reason", reason)
        t = self.tasks()[0]
        self.assertEqual(t["reviews"][-1]["reason"], reason)
        ws = [e for e in self.h.inbox_read("worker") if e.get("sys_kind") == "task_rework"]
        self.assertEqual(len(ws), 1, self.h.inbox_read("worker"))
        txt = ws[0]["text"]
        self.assertIn("退回", txt)
        self.assertIn("#1", txt)
        self.assertIn("退" * 400, txt)
        self.assertNotIn("退" * 401, txt)
        self.assertIn("全文：hub task show 1", txt)


class FakeBatchTmux:
    def __init__(self, state):
        self.state = state

    def result(self, rc=0, out="", err=""):
        return type("R", (), {"returncode": rc, "stdout": out, "stderr": err})()

    def __call__(self, *a, **k):
        if a and a[0] == "display-message":
            return self.result(out="%1\t0\t\t0")
        if a and a[0] == "load-buffer":
            if self.state.get("fail_load"):
                return self.result(1, "", "load failed")
            self.state["loaded"] = k.get("inp", "")
            return self.result()
        if a and a[0] == "paste-buffer":
            self.state["paste"] = self.state.get("paste", 0) + 1
            self.state.setdefault("pastes", []).append(self.state.get("loaded", ""))
            if "on_paste" in self.state:
                self.state["on_paste"](self.state.get("loaded", ""))
            return self.result()
        if a and a[0] == "send-keys":
            if a[-1] == "Enter":
                self.state["enter"] = self.state.get("enter", 0) + 1
                if "on_enter" in self.state:
                    self.state["on_enter"](self.state.get("loaded", ""))
            return self.result()
        return self.result()


class Batch419Test(Watchdog419Base):
    def setUp(self):
        super().setUp()
        self.state = {"screen": "────\n❯ \n────"}
        self.h._capture = lambda n, history=0: self.state["screen"]
        self.h._capture_input = lambda n, history=0: self.state["screen"]
        self.h.tmux = FakeBatchTmux(self.state)
        # 恢复真实 deliver_pass 投递（Watchdog419Base 里 deliver 被替换，仅测队列/看门狗用）
        self.h.reg()  # 确保 reg 可用
        self.h.detect_status = lambda n, a, p=None: (self.roles.get(n, "idle"), "", "")

    def _prompt(self, text):
        return f"────\n❯ {text}\n────"

    def _deliver_loop(self):
        for _ in range(8):
            self.h.deliver_pass(confirm_sec=0)
            if all(e.get("status") != "queued" for e in self.h.inbox_read("boss")):
                break

    def test_batch_system_reminders_and_task_notices_when_boss_idle(self):
        self.save_tasks([{"id": 1, "title": "T", "owner": "worker", "status": "受阻",
                          "notes": []}])
        a = self.h.inbox_append("boss", "worker", "任务 #1 完成（worker）：一",
                                extra={"sys_role": "task", "sys_kind": "task_done", "sys_ref": "1"})
        u = self.h.inbox_append("boss", "worker2", "用户消息")
        b = self.h.inbox_append("boss", "worker", "任务 #2 完成（worker）：二",
                                extra={"sys_role": "task", "sys_kind": "task_done", "sys_ref": "2"})
        s = self.h.inbox_append("boss", "worker3", "其他会话消息")
        c = self.h.inbox_append("boss", "看门狗", "[看门狗] 受阻：#1",
                                extra={"sys_role": "watchdog", "sys_kind": "blocked",
                                       "sys_refs": ["1"]})
        self.roles["boss"] = "busy"
        self.h.deliver_pass(confirm_sec=0)
        self.assertEqual(self.state.get("paste", 0), 0)
        self.roles["boss"] = "idle"

        def on_paste(t):
            self.state["screen"] = self._prompt(t)

        def on_enter(t):
            self.state["screen"] = f"{t}\n────\n❯ \n────"
        self.state["on_paste"] = on_paste
        self.state["on_enter"] = on_enter
        self._deliver_loop()
        pastes = self.state.get("pastes") or []
        batch = [p for p in pastes if "任务 #1 完成" in p]
        self.assertEqual(len(batch), 1, pastes)
        combined = batch[0]
        self.assertIn("任务 #1 完成", combined)
        self.assertIn("任务 #2 完成", combined)
        self.assertIn("受阻：#1", combined)
        for e in (a, b, c):
            self.assertIn(self.h._marker(e), combined)
        self.assertEqual(len(combined.splitlines()), 3, combined)
        # 用户和其他会话消息单独送，不并入合并消息
        self.assertNotIn("用户消息", combined)
        self.assertNotIn("其他会话消息", combined)
        self.assertTrue(any("用户消息" in p and "其他会话消息" not in p
                            and "任务 #1 完成" not in p for p in pastes), pastes)
        self.assertTrue(any("其他会话消息" in p and "用户消息" not in p
                            and "任务 #1 完成" not in p for p in pastes), pastes)
        # 每条原消息都各自记已送达
        es = {e["id"]: e for e in self.h.inbox_read("boss")}
        for e in (a, u, b, s, c):
            self.assertEqual(es[e["id"]]["status"], "delivered", es[e["id"]])

    def test_batch_failure_marks_none_delivered(self):
        a = self.h.inbox_append("boss", "worker", "任务 #1 完成（worker）：一",
                                extra={"sys_role": "task", "sys_kind": "task_done", "sys_ref": "1"})
        b = self.h.inbox_append("boss", "worker", "任务 #2 完成（worker）：二",
                                extra={"sys_role": "task", "sys_kind": "task_done", "sys_ref": "2"})
        self.state["fail_load"] = True
        self.h.deliver_pass(confirm_sec=0)
        es = {e["id"]: e for e in self.h.inbox_read("boss")}
        self.assertNotEqual(es[a["id"]].get("status"), "delivered")
        self.assertNotEqual(es[b["id"]].get("status"), "delivered")
        self.assertEqual(es[a["id"]]["status"], es[b["id"]]["status"])
        self.assertFalse(any(e.get("delivered_ts") for e in es.values()))

    def _mknotice(self, i):
        return self.h.inbox_append(
            "boss", "worker", f"任务 #{i} 完成（worker）：第{i}条",
            extra={"sys_role": "task", "sys_kind": "task_done", "sys_ref": str(i)})

    def test_batch_late_new_message_not_marked_and_not_stuck(self):
        self.h.ENTER_RETRY_INTERVAL = 0
        a, b = self._mknotice(1), self._mknotice(2)
        self.state["on_paste"] = lambda t: self.state.__setitem__("screen", self._prompt(t))
        # 第一次回车没被收下；之后来了 #3；随后屏幕出现固定批次的正文
        self.state["on_enter"] = lambda t: None
        self.h.deliver_pass(confirm_sec=0)
        c = self._mknotice(3)
        self.state["screen"] = (self.state.get("pastes") or [""])[-1] + "\n────\n❯ \n────"
        for _ in range(6):
            self.h.deliver_pass(confirm_sec=0)
        es = {e["id"]: e for e in self.h.inbox_read("boss")}
        self.assertEqual(es[a["id"]]["status"], "delivered")
        self.assertEqual(es[b["id"]]["status"], "delivered")
        self.assertTrue(all(e.get("batch_id") for e in (es[a["id"]], es[b["id"]])))
        self.assertEqual(es[a["id"]].get("batch_members"), [a["id"], b["id"]])
        self.assertNotIn(c["text"], es[a["id"]].get("batch_text") or "")
        pastes = "\n".join(self.state.get("pastes") or [])
        for e in (a, b):
            self.assertEqual(pastes.count(self.h._marker(e)), 1)
        if es[c["id"]]["status"] == "delivered":
            self.assertEqual(pastes.count(self.h._marker(c)), 1)

    def test_batch_restart_continues_fixed_batch_and_new_goes_next(self):
        self.h.ENTER_RETRY_INTERVAL = 0
        a, b = self._mknotice(1), self._mknotice(2)
        self.state["on_paste"] = lambda t: self.state.__setitem__("screen", self._prompt(t))
        self.state["on_enter"] = lambda t: None
        self.h.deliver_pass(confirm_sec=0)
        self.save_tasks([])
        # 固定批次已写进收件箱
        es = {e["id"]: e for e in self.h.inbox_read("boss")}
        bid = es[a["id"]].get("batch_id")
        self.assertTrue(bid)
        self.assertEqual(es[a["id"]].get("batch_members"), [a["id"], b["id"]])
        self.assertEqual(es[a["id"]].get("batch_text"), es[b["id"]].get("batch_text"))
        fixed = es[a["id"]]["batch_text"]
        c = self._mknotice(3)
        # 重启投递程序（重新加载模块）后接上固定批次；新来的 #3 不加入
        env2 = dict(self.env, HUB_WATCHDOG="1", HUB_NOTIFY="0", HUB_DELIVERD_AUTO="0")
        h2 = util.load_module(util.ROOT / "hub", env2)
        h2.ENTER_RETRY_INTERVAL = 0
        h2.ENTER_SETTLE_SEC = 0
        h2.PASTE_CONFIRM_TIMEOUT = 0
        h2.PASTE_CONFIRM_POLL = 0.01
        h2.time.sleep = lambda s: None
        h2.pane_pids = lambda: {"boss": 1, "worker": 2}
        h2.cli_running = lambda n, p=None: True
        h2.detect_status = lambda n, a2, p=None: ("idle", "", "")
        h2._capture = lambda n, history=0: self.state["screen"]
        h2._capture_input = lambda n, history=0: self.state["screen"]
        h2.tmux = FakeBatchTmux(self.state)
        self.state["screen"] = fixed + "\n────\n❯ \n────"
        for _ in range(6):
            h2.deliver_pass(confirm_sec=0)
        es2 = {e["id"]: e for e in h2.inbox_read("boss")}
        self.assertEqual(es2[a["id"]]["status"], "delivered")
        self.assertEqual(es2[b["id"]]["status"], "delivered")
        self.assertEqual(es2[a["id"]].get("batch_id"), bid)
        self.assertEqual(es2[a["id"]].get("batch_text"), fixed)
        if es2[c["id"]]["status"] == "delivered":
            pastes = "\n".join(self.state.get("pastes") or [])
            self.assertEqual(pastes.count(c["text"]), 1)

    def test_batch_members_verified_individually_outsider_not_marked(self):
        # #424：整批一次粘贴一次回车，看到任一成员编号就整批收尾；批次外的新消息不标
        a, b = self._mknotice(1), self._mknotice(2)
        self.state["on_paste"] = lambda t: self.state.__setitem__("screen", self._prompt(t))
        self.state["on_enter"] = lambda t: None
        self.h.deliver_pass(confirm_sec=0)
        c = self._mknotice(3)
        # 屏幕只出现批次成员 #1 的编号：A+B 整批记送达，#3 仍排队
        self.state["screen"] = (
            f"输出 {self.h._marker(a)}\n────\n❯ \n────")
        self.h.deliver_pass(confirm_sec=0)
        es = {e["id"]: e for e in self.h.inbox_read("boss")}
        self.assertEqual(es[a["id"]]["status"], "delivered")
        self.assertEqual(es[b["id"]]["status"], "delivered")
        self.assertEqual(es[c["id"]]["status"], "queued")
        self.assertEqual(self.state.get("paste"), 1)
        # 即使屏幕出现批次外 #3 的编号，也不会把它标送达
        self.state["screen"] = (
            f"输出 {self.h._marker(b)} {self.h._marker(c)}\n────\n❯ \n────")
        self.h.deliver_pass(confirm_sec=0)
        es = {e["id"]: e for e in self.h.inbox_read("boss")}
        self.assertEqual(es[c["id"]]["status"], "queued")

    def test_batch_any_member_in_user_transcript_marks_whole_batch(self):
        a, b = self._mknotice(1), self._mknotice(2)
        self.state["on_paste"] = lambda t: self.state.__setitem__("screen", self._prompt(t))
        self.state["on_enter"] = lambda t: None
        self.h.deliver_pass(confirm_sec=0)
        c = self._mknotice(3)
        r = self.h.reg()
        sid = "abcdef00-2222-3333-4444-555555555555"
        r["agents"]["boss"]["session_id"] = sid
        r["agents"]["boss"]["kind"] = "claude"
        self.h.save(self.h.AGENTS, r)
        tdir = self.tmp / ".claude" / "projects" / "proj"
        tdir.mkdir(parents=True, exist_ok=True)
        (tdir / f"{sid}.jsonl").write_text(json.dumps({
            "type": "user", "message": {"role": "user",
                                        "content": "收到 " + self.h._marker(b)}}) + "\n")
        self.state["screen"] = "────\n❯ \n────"
        self.h.deliver_pass(confirm_sec=0)
        es = {e["id"]: e for e in self.h.inbox_read("boss")}
        self.assertEqual(es[a["id"]]["status"], "delivered")
        self.assertEqual(es[b["id"]]["status"], "delivered")
        self.assertEqual(es[c["id"]]["status"], "queued")
        self.assertEqual(self.state.get("paste"), 1)

    def test_partial_delivered_old_batch_closes_without_repaste(self):
        self.h.ENTER_RETRY_INTERVAL = 0
        a, b = self._mknotice(1), self._mknotice(2)
        self.state["on_paste"] = lambda t: self.state.__setitem__("screen", self._prompt(t))
        self.state["on_enter"] = lambda t: None
        self.h.deliver_pass(confirm_sec=0)
        # 旧数据/中途重启：A 已送达，B 还在排队
        es = self.h.inbox_read("boss")
        for e in es:
            if e["id"] == a["id"]:
                e["status"] = "delivered"
                e["delivered_ts"] = self.h.NOW()
                e["read"] = True
            if e["id"] == b["id"]:
                e["status"] = "queued"
                e.pop("delivered_ts", None)
                e.pop("read", None)
        self.h.inbox_write("boss", es)
        self.state["screen"] = "────\n❯ \n────"
        self.h.deliver_pass(confirm_sec=0)
        es = {e["id"]: e for e in self.h.inbox_read("boss")}
        self.assertEqual(es[a["id"]]["status"], "delivered")
        self.assertEqual(es[b["id"]]["status"], "delivered")
        self.assertEqual(self.state.get("paste"), 1)

    def test_batch_terminal_failure_marks_all_members(self):
        self.h.ENTER_RETRY_INTERVAL = 0
        a, b = self._mknotice(1), self._mknotice(2)
        self.state["on_paste"] = lambda t: self.state.__setitem__("screen", self._prompt(t))
        self.state["on_enter"] = lambda t: None
        for _ in range(6):
            self.h.deliver_pass(confirm_sec=0)
        es = {e["id"]: e for e in self.h.inbox_read("boss")}
        self.assertEqual(es[a["id"]]["status"], "failed")
        self.assertEqual(es[b["id"]]["status"], "failed")

    def test_pasted_batch_member_not_removed_by_same_kind_replacement(self):
        self.save_tasks([])
        a = self.h.inbox_append("boss", "看门狗", "[看门狗] 任务 #1 进行中超过 30 分钟无备注",
                                extra={"sys_kind": "stale", "sys_role": "watchdog", "sys_ref": "1"})
        b = self._mknotice(2)
        self.state["on_paste"] = lambda t: self.state.__setitem__("screen", self._prompt(t))
        self.state["on_enter"] = lambda t: None
        self.h.deliver_pass(confirm_sec=0)
        old = {e["id"]: e for e in self.h.inbox_read("boss")}
        self.assertTrue(old.get(a["id"], {}).get("batch_id") or old.get(a["id"], {}).get("sent_ts"))
        c = self.h.inbox_append("boss", "看门狗", "[看门狗] 任务 #3 进行中超过 30 分钟无备注",
                                extra={"sys_kind": "stale", "sys_role": "watchdog", "sys_ref": "3"})
        cur = {e["id"]: e for e in self.h.inbox_read("boss")}
        # 已贴出的旧提醒不能被同类替换删掉
        self.assertIn(a["id"], cur)
        self.assertTrue(cur[a["id"]].get("batch_id") or cur[a["id"]].get("sent_ts"))
        self.assertIn(c["id"], cur)
        self.assertIn(b["id"], cur)

    def test_raw_task_notice_text_is_batchable(self):
        self.assertTrue(self.h._is_batchable_system(
            {"from": "worker", "text": "任务 #9 完成（worker）：ok"}))
        self.assertFalse(self.h._is_batchable_system({"from": "worker", "text": "普通会话消息"}))


class DeliveryFailPath419Test(Watchdog419Base):
    def setUp(self):
        super().setUp()
        self.roles = {"boss": "idle", "worker": "idle"}
        self.h.ENTER_RETRY_INTERVAL = 0
        self.h.ENTER_SETTLE_SEC = 0
        self.h.PASTE_CONFIRM_TIMEOUT = 0
        self.h.PASTE_CONFIRM_POLL = 0.01
        self.state = {"screen": "────\n❯ \n────"}
        self.h._capture = lambda n, history=0: self.state["screen"]
        self.h._capture_input = lambda n, history=0: self.state["screen"]
        self.h.tmux = FakeBatchTmux(self.state)

        def on_paste(t):
            self.state["screen"] = f"────\n❯ {t}\n────"
        self.state["on_paste"] = on_paste
        # 这里测失败核对，不真发消息给 boss；只让投递目标 worker 跑
        self.h.reg()  # noqa

    def _queue_worker(self, text):
        return self.h.inbox_append("worker", "tester", text)

    def _run_until_done(self):
        for _ in range(6):
            self.h.deliver_pass(confirm_sec=0)
            es = {e["id"]: e for e in self.h.inbox_read("worker")}
            if es and list(es.values())[0].get("status") != "queued":
                break

    def test_retry_fail_marks_failed_and_notifies_boss(self):
        e = self._queue_worker("stuck-msg")
        self._run_until_done()
        ent = next(x for x in self.h.inbox_read("worker") if x["id"] == e["id"])
        self.assertEqual(ent["status"], "failed")
        notices = [x for x in self.h.inbox_read("boss")
                   if x.get("sys_kind") == "deliver_failed"]
        self.assertTrue(notices, self.h.inbox_read("boss"))

    def test_retry_fail_with_transcript_evidence_marks_delivered_no_notice(self):
        e = self._queue_worker("delivered-msg")
        r = self.h.reg()
        sid = "abcdef00-1111-2222-3333-444444444444"
        r["agents"]["worker"]["session_id"] = sid
        r["agents"]["worker"]["kind"] = "claude"
        self.h.save(self.h.AGENTS, r)
        tdir = self.tmp / ".claude" / "projects" / "proj"
        tdir.mkdir(parents=True, exist_ok=True)
        (tdir / f"{sid}.jsonl").write_text(
            json.dumps({"type": "user", "message": {"role": "user",
                                                    "content": "received " + self.h._marker(e)}}) + "\n")
        self._run_until_done()
        ent = next(x for x in self.h.inbox_read("worker") if x["id"] == e["id"])
        self.assertEqual(ent["status"], "delivered")
        self.assertFalse(any(x.get("sys_kind") == "deliver_failed"
                             for x in self.h.inbox_read("boss")))


if __name__ == "__main__":
    unittest.main()
