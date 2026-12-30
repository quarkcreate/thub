"""v2.3 C3：定时与事件自动化核心模块 hubsched.py 测试。"""
import json
import os
import stat
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import util

HS = util.load_module(util.ROOT / "hubsched.py")


def ts_of(y, m, d, hh, mm, ss=0):
    return time.mktime((y, m, d, hh, mm, ss, 0, 0, -1))


def base_rules():
    return [
        {"id": "d1", "kind": "daily_digest", "target": "project:p1", "time": "09:00",
         "action": "notify"},
        {"id": "n1", "kind": "nightly_regression", "target": "main", "time": "10:00",
         "action": "run_regression"},
        {"id": "f1", "kind": "failure_alert", "target": "session:w1", "action": "notify"},
        {"id": "t1", "kind": "task_done", "target": "task:1", "action": "send_message"},
    ]


class SchedBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="agenthub-sched-"))
        self.state_path = self.tmp / "state.json"

    def tearDown(self):
        for dirpath, dirnames, filenames in os.walk(self.tmp, topdown=True):
            try:
                os.chmod(dirpath, 0o700)
            except OSError:
                pass
            for fn in filenames:
                try:
                    os.chmod(os.path.join(dirpath, fn), 0o600)
                except OSError:
                    pass
        util.safe_rmtree(self.tmp)

    def make(self, rules=None, handlers=None, **kw):
        return HS.Scheduler({"rules": base_rules() if rules is None else rules},
                            self.state_path, handlers, **kw)

    def write_private(self, path, text):
        Path(path).write_text(text, encoding="utf-8")
        os.chmod(path, 0o600)
        return path


class TriggerAndPauseTest(SchedBase):
    def test_scheduled_daily_and_nightly_time_windows(self):
        calls = []

        def handler(ctx):
            calls.append(ctx)
            return {"status": "ok", "summary": f"ran {ctx['rule_id']} target={ctx['target']}"}

        s = self.make(handlers={"notify": handler, "run_regression": handler})
        # 08:59 未到 09:00
        self.assertEqual(s.tick(ts_of(2026, 12, 30, 8, 59)), [])
        out = s.tick(ts_of(2026, 12, 30, 9, 0))
        self.assertEqual([(e["rule_id"], e["status"]) for e in out], [("d1", "ok")])
        e = out[0]
        self.assertEqual((e["kind"], e["target"], e["action"]), ("daily_digest", "project:p1", "notify"))
        self.assertTrue(e["time"].startswith("2026-12-30 09:00"))
        self.assertIn("daily_digest", e["reason"])
        self.assertIn("2026-12-30", e["reason"])
        self.assertIn("ran d1", e["summary"])
        self.assertTrue(e["dedup_key"].startswith("sched:"))
        self.assertIn("d1", e["dedup_key"])
        self.assertIn("project:p1", e["dedup_key"])
        self.assertIn("2026-12-30T09:00", e["dedup_key"])
        # 同一时间窗内重复 tick 不重复执行
        self.assertEqual(s.tick(ts_of(2026, 12, 30, 9, 30)), [])
        self.assertEqual(len(calls), 1)
        # 次日新时间窗重新触发
        out2 = s.tick(ts_of(2026, 12, 31, 9, 0))
        self.assertEqual([x["rule_id"] for x in out2], ["d1"])
        self.assertNotEqual(out2[0]["dedup_key"], e["dedup_key"])
        # nightly_regression 10:00（同一天 09:30 尚未到点，10:00 触发一次）
        self.assertEqual(s.tick(ts_of(2026, 12, 30, 9, 59)), [])
        n = s.tick(ts_of(2026, 12, 30, 10, 0))
        self.assertEqual([(x["rule_id"], x["kind"]) for x in n], [("n1", "nightly_regression")])
        self.assertEqual(s.tick(ts_of(2026, 12, 30, 10, 30)), [])
        self.assertEqual(len(calls), 3)
        # 历史记录与状态均已持久化
        hist = s.history()
        self.assertEqual([h["rule_id"] for h in hist], ["d1", "d1", "n1"])
        self.assertEqual(len(s.state["history"]), 3)
        self.assertEqual(len(s.dedup_keys()), 3)

    def test_event_failure_alert_and_task_done_match_target_and_wildcard(self):
        rules = [
            {"id": "f1", "kind": "failure_alert", "target": "session:w1", "action": "notify"},
            {"id": "fw", "kind": "failure_alert", "target": "*", "action": "notify"},
            {"id": "t1", "kind": "task_done", "target": "task:1", "action": "send_message"},
        ]
        calls = []

        def handler(ctx):
            calls.append(ctx)
            return f"ok {ctx['rule_id']} {ctx.get('event_id')}"

        s = self.make(rules, handlers={"notify": handler, "send_message": handler})
        ev = {"kind": "failure_alert", "event_id": "ev-1", "target": "session:w1",
              "summary": "tests failed token=supersecret"}
        out = s.emit_event(ev, now=ts_of(2026, 12, 30, 10, 0))
        self.assertEqual([x["rule_id"] for x in out], ["f1", "fw"])
        self.assertTrue(all(x["status"] == "ok" for x in out))
        self.assertTrue(all(x["target"] == "session:w1" for x in out))
        self.assertTrue(all(x["event_id"] == "ev-1" for x in out))
        # 事件摘要脱敏后才交给 handler / 历史
        self.assertNotIn("supersecret", calls[0]["event_summary"])
        self.assertIn("[REDACTED]", calls[0]["event_summary"])
        for x in out:
            self.assertIn("ev-1", x["dedup_key"])
            self.assertIn("session:w1", x["dedup_key"])
            self.assertIn("failure_alert event ev-1", x["reason"])
        self.assertTrue(any("fw" in k for k in s.dedup_keys()))
        self.assertTrue(any("f1" in k for k in s.dedup_keys()))
        # 同规则 + 目标 + 事件 ID 重复投递不重复触发
        self.assertEqual(s.emit_event(ev), [])
        self.assertEqual(len(calls), 2)
        # 同事件 ID 不同目标：只匹配通配规则，去重键按实际目标区分
        ev2 = {"kind": "failure_alert", "event_id": "ev-1", "target": "session:w2"}
        out2 = s.emit_event(ev2)
        self.assertEqual([x["rule_id"] for x in out2], ["fw"])
        self.assertIn("session:w2", out2[0]["dedup_key"])
        # task_done 精确匹配
        done = {"kind": "task_done", "event_id": "done-1", "target": "task:1", "summary": "finished"}
        od = s.emit_event(done)
        self.assertEqual([(x["rule_id"], x["kind"]) for x in od], [("t1", "task_done")])
        self.assertEqual(s.emit_event(dict(done, target="task:2")), [])
        # 定时 kind 不是事件，必须拒绝且不改状态
        before = json.dumps(s.state, ensure_ascii=False)
        with self.assertRaises(HS.SchedError):
            s.emit_event({"kind": "daily_digest", "event_id": "x", "target": "project:p1"})
        self.assertEqual(json.dumps(s.state, ensure_ascii=False), before)

    def test_pause_resume_single_and_global_persist(self):
        calls = []

        def handler(ctx):
            calls.append(ctx["rule_id"])
            return "ok"

        s = self.make(handlers={"notify": handler, "run_regression": handler,
                                "send_message": handler})
        # 单条规则暂停：不触发、不占用去重、不写历史
        s.pause_rule("d1")
        self.assertEqual(s.tick(ts_of(2026, 12, 30, 9, 0)), [])
        self.assertEqual(s.history(), [])
        self.assertEqual(s.dedup_keys(), [])
        # 持久化暂停状态，重启仍暂停
        s2 = self.make(handlers={"notify": handler, "run_regression": handler,
                                 "send_message": handler})
        self.assertEqual(s2.paused_state(), {"global": False, "rules": ["d1"]})
        self.assertEqual(s2.tick(ts_of(2026, 12, 30, 9, 5)), [])
        # 恢复后同一时间窗可补触发一次
        s2.resume("d1")
        out = s2.tick(ts_of(2026, 12, 30, 9, 10))
        self.assertEqual([x["rule_id"] for x in out], ["d1"])
        self.assertEqual(s2.tick(ts_of(2026, 12, 30, 9, 20)), [])
        # 全局暂停：定时与事件都停，且不占用事件去重
        s2.pause()
        self.assertTrue(s2.paused_state()["global"])
        self.assertEqual(s2.tick(ts_of(2026, 12, 31, 9, 0)), [])
        ev = {"kind": "failure_alert", "event_id": "ev-p", "target": "session:w1"}
        self.assertEqual(s2.emit_event(ev), [])
        # 重启后全局暂停仍生效
        s3 = self.make(handlers={"notify": handler, "run_regression": handler,
                                 "send_message": handler})
        self.assertTrue(s3.paused_state()["global"])
        self.assertEqual(s3.tick(ts_of(2026, 12, 31, 9, 0)), [])
        # 恢复全局后未消耗的事件与定时可触发
        s3.resume_all()
        self.assertEqual([x["rule_id"] for x in s3.emit_event(ev)], ["f1"])
        self.assertEqual([x["rule_id"] for x in s3.tick(ts_of(2026, 12, 31, 9, 0))], ["d1"])
        # 未知规则暂停/恢复必须拒绝；enabled=False 的规则不触发
        with self.assertRaises(HS.SchedError):
            s3.pause_rule("missing")
        with self.assertRaises(HS.SchedError):
            s3.resume_rule("missing")
        rules = [{"id": "off", "kind": "failure_alert", "target": "session:w1",
                  "action": "notify", "enabled": False}]
        s4 = HS.Scheduler({"rules": rules}, self.tmp / "state-off.json", {"notify": handler})
        self.assertEqual(s4.emit_event({"kind": "failure_alert", "event_id": "x",
                                        "target": "session:w1"}), [])
        self.assertEqual(s4.history(), [])
        self.assertIn("d1", calls)


class DedupAndRestartTest(SchedBase):
    def test_dedup_survives_restart_and_history_trim(self):
        rules = [{"id": "fw", "kind": "failure_alert", "target": "*", "action": "notify"}]
        calls = []

        def handler(ctx):
            calls.append(ctx["event_id"])
            return "ok"

        s = self.make(rules, handlers={"notify": handler}, max_history=2)
        for i in range(1, 5):
            out = s.emit_event({"kind": "failure_alert", "event_id": f"e{i}",
                                "target": "session:w1"}, now=1000 + i)
            self.assertEqual(len(out), 1)
        self.assertEqual(len(s.history()), 2)
        self.assertEqual([h["event_id"] for h in s.history()], ["e3", "e4"])
        self.assertEqual(len(s.dedup_keys()), 4)
        # 重启加载持久化状态：历史裁剪掉的 e1 仍由独立去重表阻止重复触发
        s2 = self.make(rules, handlers={"notify": handler}, max_history=2)
        self.assertEqual(s2.emit_event({"kind": "failure_alert", "event_id": "e1",
                                        "target": "session:w1"}, now=1010), [])
        self.assertEqual(s2.emit_event({"kind": "failure_alert", "event_id": "e2",
                                        "target": "session:w1"}, now=1010), [])
        self.assertEqual(calls, ["e1", "e2", "e3", "e4"])
        out = s2.emit_event({"kind": "failure_alert", "event_id": "e5",
                             "target": "session:w1"}, now=2000)
        self.assertEqual(len(out), 1)
        self.assertEqual(len(s2.history()), 2)
        self.assertEqual([h["event_id"] for h in s2.history()], ["e4", "e5"])

    def test_scheduled_dedup_survives_restart(self):
        s = self.make(handlers={"notify": lambda c: "ok", "run_regression": lambda c: "ok"})
        t = ts_of(2026, 12, 30, 9, 0)
        self.assertEqual(len(s.tick(t)), 1)
        s2 = self.make(handlers={"notify": lambda c: "ok", "run_regression": lambda c: "ok"})
        self.assertEqual(s2.tick(ts_of(2026, 12, 30, 9, 15)), [])
        # 同日 10:00 nightly 尚未触发，触发一次后 23:00 不重复
        n = s2.tick(ts_of(2026, 12, 30, 10, 0))
        self.assertEqual([x["rule_id"] for x in n], ["n1"])
        self.assertEqual(s2.tick(ts_of(2026, 12, 30, 23, 0)), [])
        self.assertEqual(len(s2.history()), 2)
        self.assertEqual(len(s2.tick(ts_of(2026, 12, 31, 9, 0))), 1)
        self.assertEqual(len(s2.history()), 3)

    def test_dedup_persisted_before_handler_and_failure_paths(self):
        rules = [{"id": "f1", "kind": "failure_alert", "target": "session:w1", "action": "notify"}]
        observed = {}

        def inspect_handler(ctx):
            # handler 运行期间，去重键与 running 历史必须已在磁盘上
            on_disk = json.loads(self.state_path.read_text(encoding="utf-8"))
            observed["dedup"] = list(on_disk["dedup"].keys())
            observed["status"] = on_disk["history"][-1]["status"]
            observed["key"] = ctx["dedup_key"]
            raise ValueError("explode token=supersecret ghp_1234567890abc " + "x" * 1000)

        s = self.make(rules, handlers={"notify": inspect_handler})
        ev = {"kind": "failure_alert", "event_id": "ev-fail", "target": "session:w1"}
        out = s.emit_event(ev, now=1234)
        self.assertEqual(len(out), 1)
        entry = out[0]
        self.assertEqual(entry["status"], "failed")
        self.assertIn("handler error: ValueError", entry["summary"])
        self.assertNotIn("supersecret", entry["summary"])
        self.assertNotIn("ghp_1234567890abc", entry["summary"])
        self.assertIn("[REDACTED]", entry["summary"])
        self.assertLessEqual(len(entry["summary"]), HS.MAX_HISTORY_SUMMARY_CHARS)
        self.assertEqual(observed["status"], "running")
        self.assertEqual(observed["dedup"], [observed["key"]])
        # 失败的触发也保留去重，重启后同一事件不重复
        calls = []
        s2 = self.make(rules, handlers={"notify": lambda c: calls.append(c) or "ok"})
        self.assertEqual(s2.emit_event(ev, now=1235), [])
        self.assertEqual(calls, [])
        self.assertEqual(len(s2.history()), 1)
        # 其他 handler 返回形态
        for idx, (result, expect) in enumerate(((None, "ok"), ("done", "ok"), (123, "failed"),
                                                ({"status": "skipped", "summary": "skip"}, "skipped"),
                                                ({"status": "weird"}, "failed"))):
            rules2 = [{"id": "f2", "kind": "task_done", "target": "task:9", "action": "notify"}]
            eid = f"e-{expect}-{idx}"
            st_path = self.tmp / f"state-{eid}.json"
            sc = HS.Scheduler({"rules": rules2}, st_path, {"notify": lambda c, r=result: r})
            o = sc.emit_event({"kind": "task_done", "event_id": eid, "target": "task:9"})
            self.assertEqual(o[0]["status"], expect, result)
        # 返回 failed 的摘要同样脱敏
        sp = self.tmp / "state-redact.json"
        sc = HS.Scheduler({"rules": rules}, sp,
                          {"notify": lambda c: {"status": "failed", "summary": "password=hunter2"}})
        o = sc.emit_event(ev)
        self.assertEqual(o[0]["status"], "failed")
        self.assertNotIn("hunter2", o[0]["summary"])
        self.assertIn("[REDACTED]", o[0]["summary"])

    def test_dedup_cap_prunes_oldest(self):
        rules = [{"id": "fw", "kind": "failure_alert", "target": "*", "action": "notify"}]
        s = self.make(rules, handlers={"notify": lambda c: "ok"}, max_history=10,
                      max_event_dedup=3)
        for i in range(1, 6):
            s.emit_event({"kind": "failure_alert", "event_id": f"c{i}",
                          "target": "session:w1"}, now=1000 + i)
        keys = s.dedup_keys()
        self.assertEqual(len(keys), 3)
        self.assertTrue(any('"c5"' in k for k in keys))
        self.assertFalse(any('"c1"' in k for k in keys))
        # 一致性：被裁剪去重键对应的旧历史同步移除
        self.assertEqual([h["event_id"] for h in s.history()], ["c3", "c4", "c5"])
        self.assertTrue(all(h["dedup_key"] in s.state["dedup"] for h in s.history()))


class ValidationSecurityTest(SchedBase):
    def test_config_validation_rejects_bad_configs_and_shell(self):
        valid = [
            {"id": "d", "kind": "daily_digest", "target": "p", "time": "00:00", "action": "notify"},
            {"id": "n", "kind": "nightly_regression", "target": "p", "time": "23:59",
             "action": "run_regression", "enabled": False},
            {"id": "f", "kind": "failure_alert", "target": "*", "action": "notify"},
            {"id": "t", "trigger": "task_done", "target": "task:1", "action": "send_message"},
        ]
        rules = HS.validate_config({"rules": valid})
        self.assertEqual([r["id"] for r in rules], ["d", "n", "f", "t"])
        self.assertEqual(HS.validate_config(valid), rules)
        bad_configs = [
            None, "cfg", 123, {}, {"rules": "bad"}, {"rules": [1]},
            {"rules": [{"id": "a/b", "kind": "task_done", "target": "t", "action": "notify"}]},
            {"rules": [{"id": "..", "kind": "task_done", "target": "t", "action": "notify"}]},
            {"rules": [{"id": "a", "kind": "bad_kind", "target": "t", "action": "notify"}]},
            {"rules": [{"id": "a", "kind": "task_done", "target": "", "action": "notify"}]},
            {"rules": [{"id": "a", "kind": "task_done", "target": " t", "action": "notify"}]},
            {"rules": [{"id": "a", "kind": "task_done", "target": "t\nx", "action": "notify"}]},
            {"rules": [{"id": "a", "kind": "task_done", "target": "x" * 201, "action": "notify"}]},
            {"rules": [{"id": "a", "kind": "task_done", "target": "t", "action": "sh -c id"}]},
            {"rules": [{"id": "a", "kind": "task_done", "target": "t", "action": "rm"}]},
            {"rules": [{"id": "a", "kind": "task_done", "target": "t", "action": ""}]},
            {"rules": [{"id": "a", "kind": "task_done", "target": "t", "action": "notify",
                        "command": "echo hi"}]},
            {"rules": [{"id": "a", "kind": "task_done", "target": "t", "action": "notify",
                        "shell": "sh"}]},
            {"rules": [{"id": "a", "kind": "daily_digest", "target": "t", "action": "notify"}]},
            {"rules": [{"id": "a", "kind": "daily_digest", "target": "t", "time": "24:00",
                        "action": "notify"}]},
            {"rules": [{"id": "a", "kind": "daily_digest", "target": "t", "time": "12:60",
                        "action": "notify"}]},
            {"rules": [{"id": "a", "kind": "nightly_regression", "target": "t", "time": "9:00",
                        "action": "notify"}]},
            {"rules": [{"id": "a", "kind": "nightly_regression", "target": "t", "time": 123,
                        "action": "notify"}]},
            {"rules": [{"id": "a", "kind": "failure_alert", "target": "t", "time": "09:00",
                        "action": "notify"}]},
            {"rules": [{"id": "a", "kind": "task_done", "target": "t", "action": "notify",
                        "enabled": "yes"}]},
            {"rules": [{"id": "a", "kind": "task_done", "target": "t", "action": "notify"},
                       {"id": "a", "kind": "task_done", "target": "t2", "action": "notify"}]},
        ]
        for cfg in bad_configs:
            with self.assertRaises(HS.SchedError, msg=repr(cfg)):
                HS.validate_config(cfg)

    def test_event_validation_and_invalid_now_fail_closed(self):
        s = self.make(handlers={"notify": lambda c: "ok", "run_regression": lambda c: "ok"})
        before = json.dumps(s.state, ensure_ascii=False)
        bad_events = [
            None, [], "x", {},
            {"kind": "daily_digest", "event_id": "1", "target": "t"},
            {"kind": "task_done", "target": "t"},
            {"kind": "task_done", "event_id": None, "target": "t"},
            {"kind": "task_done", "event_id": True, "target": "t"},
            {"kind": "task_done", "event_id": -1, "target": "t"},
            {"kind": "task_done", "event_id": 1.5, "target": "t"},
            {"kind": "task_done", "event_id": " t", "target": "t"},
            {"kind": "task_done", "event_id": "x" * 129, "target": "t"},
            {"kind": "task_done", "event_id": "e\n1", "target": "t"},
            {"kind": "task_done", "event_id": "e1", "target": ""},
            {"kind": "task_done", "event_id": "e1", "target": "*"},
            {"kind": "task_done", "event_id": "e1", "target": "t", "summary": 123},
        ]
        for ev in bad_events:
            with self.assertRaises(HS.SchedError, msg=repr(ev)):
                s.emit_event(ev)
            self.assertEqual(json.dumps(s.state, ensure_ascii=False), before)
        good = HS.validate_event({"kind": "failure_alert", "event_id": 7,
                                  "target": "session:w1", "summary": "x" * 1000})
        self.assertEqual(good["event_id"], "7")
        self.assertLessEqual(len(good["summary"]), HS.MAX_EVENT_SUMMARY_CHARS)
        # 非法时间 now 一律拒绝且不改状态
        for bad_now in ("bad", None if False else "2026", float("nan"), float("inf"), True, []):
            with self.assertRaises(HS.SchedError, msg=repr(bad_now)):
                s.tick(bad_now)
            with self.assertRaises(HS.SchedError, msg=repr(bad_now)):
                s.emit_event({"kind": "failure_alert", "event_id": "e1",
                              "target": "session:w1"}, now=bad_now)
        self.assertEqual(json.dumps(s.state, ensure_ascii=False), before)

    def test_missing_handler_and_registry_whitelist_fail_closed(self):
        rules = [{"id": "d1", "kind": "daily_digest", "target": "project:p1", "time": "09:00",
                  "action": "notify"}]
        s = self.make(rules, handlers={})
        before = json.dumps(s.state, ensure_ascii=False)
        with self.assertRaises(HS.SchedError):
            s.tick(ts_of(2026, 12, 30, 9, 0))
        self.assertEqual(json.dumps(s.state, ensure_ascii=False), before)
        with self.assertRaises(HS.SchedError):
            s.register_handler("evil", lambda c: "x")
        with self.assertRaises(HS.SchedError):
            s.register_handler("rm -rf", lambda c: "x")
        with self.assertRaises(HS.SchedError):
            s.register_handler("notify", "echo hacked")  # 字符串不是 handler
        with self.assertRaises(HS.SchedError):
            self.make(rules, handlers={"notify": "echo hacked"})
        with self.assertRaises(HS.SchedError):
            self.make(rules, handlers={"bad_action": lambda c: "x"})
        s.register_handler("notify", lambda c: "ok")
        out = s.tick(ts_of(2026, 12, 30, 9, 0))
        self.assertEqual([(x["rule_id"], x["status"]) for x in out], [("d1", "ok")])

    def test_corrupt_config_and_state_fail_closed(self):
        cfg = {"rules": base_rules()}
        bad_config_files = ["{broken", json.dumps({"rules": "bad"}), json.dumps([])]
        for i, text in enumerate(bad_config_files[:2]):
            p = self.tmp / f"badcfg{i}.json"
            self.write_private(p, text)
            with self.assertRaises(HS.SchedError):
                self.make(config_path=p, handlers={}) if False else HS.Scheduler(
                    config_path=p, state_path=self.tmp / f"s{i}.json")
        with self.assertRaises(HS.SchedError):
            HS.load_config(self.tmp / "missing.json")
        # 状态损坏的各种形态
        good_state = {"version": 1, "global_paused": False, "paused_rules": [],
                      "history": [], "dedup": {}}
        bad_states = [
            "{broken", json.dumps([]),
            json.dumps(dict(good_state, version=2)),
            json.dumps(dict(good_state, version=1.0)),
            json.dumps(dict(good_state, version=True)),
            json.dumps(dict(good_state, global_paused="no")),
            json.dumps(dict(good_state, paused_rules="x")),
            json.dumps(dict(good_state, paused_rules=["a", "a"])),
            json.dumps(dict(good_state, history={})),
            json.dumps(dict(good_state, history=[1])),
            json.dumps(dict(good_state, history=[{"ts": 1}])),
            json.dumps(dict(good_state, history=[{"ts": "x", "time": "t", "rule_id": "r",
                                                  "kind": "task_done", "target": "t",
                                                  "reason": "r", "status": "ok",
                                                  "summary": "", "dedup_key": "k"}])),
            json.dumps(dict(good_state, history=[{"ts": 1, "time": "t", "rule_id": "r",
                                                  "kind": "task_done", "target": "t",
                                                  "reason": "r", "status": "bogus",
                                                  "summary": "", "dedup_key": "k"}])),
            json.dumps(dict(good_state, dedup=[])),
            json.dumps(dict(good_state, dedup={"k": {"ts": 1, "rule_id": "r",
                                                      "kind": "bad", "target": "t"}})),
            json.dumps(dict(good_state, dedup={"": {"ts": 1, "rule_id": "r",
                                                     "kind": "task_done", "target": "t"}})),
        ]
        for i, text in enumerate(bad_states):
            p = self.tmp / f"badstate{i}.json"
            self.write_private(p, text)
            with self.assertRaises(HS.SchedError, msg=text[:80]):
                HS.Scheduler(cfg, p, {})
        # 状态路径是目录也拒绝
        d = self.tmp / "state-dir"
        d.mkdir()
        with self.assertRaises(HS.SchedError):
            HS.Scheduler(cfg, d, {})

    def test_symlink_and_permission_fail_closed(self):
        cfg = {"rules": base_rules()}
        cfg_file = self.tmp / "cfg.json"
        self.write_private(cfg_file, json.dumps(cfg))
        cfg_link = self.tmp / "cfg-link.json"
        os.symlink(str(cfg_file), str(cfg_link))
        with self.assertRaises(HS.SchedError):
            HS.load_config(cfg_link)
        # 父目录 symlink 也拒绝
        real_dir = self.tmp / "real-dir"
        real_dir.mkdir()
        dir_link = self.tmp / "dir-link"
        os.symlink(str(real_dir), str(dir_link))
        with self.assertRaises(HS.SchedError):
            HS.Scheduler(cfg, dir_link / "state.json", {})
        # 状态文件本身是 symlink：拒绝且不覆盖目标
        target = self.tmp / "target-state.json"
        self.write_private(target, json.dumps({"version": 1, "global_paused": False,
                                               "paused_rules": [], "history": [], "dedup": {}}))
        state_link = self.tmp / "state-link.json"
        os.symlink(str(target), str(state_link))
        with self.assertRaises(HS.SchedError):
            HS.Scheduler(cfg, state_link, {})
        self.assertEqual(json.loads(target.read_text(encoding="utf-8"))["history"], [])
        # 权限异常：目录不可写时初始化持久化状态 / 保存暂停状态 fail-closed
        if hasattr(os, "geteuid") and os.geteuid() != 0:
            ro = self.tmp / "ro-dir"
            ro.mkdir()
            try:
                os.chmod(ro, 0o500)
                with self.assertRaises(HS.SchedError):
                    HS.Scheduler(cfg, ro / "state.json", {})
            finally:
                os.chmod(ro, 0o700)
            s = HS.Scheduler(cfg, self.tmp / "perm-state.json",
                             {"notify": lambda c: "ok"})
            os.chmod(self.tmp, 0o500)
            try:
                with self.assertRaises(HS.SchedError):
                    s.pause_rule("d1")
            finally:
                os.chmod(self.tmp, 0o700)
            self.assertFalse((self.tmp / "perm-state.json").read_text(encoding="utf-8").find(
                '"paused_rules": ["d1"]') >= 0)
            # 配置文件不可读
            secret_cfg = self.tmp / "secret-cfg.json"
            self.write_private(secret_cfg, json.dumps(cfg))
            os.chmod(secret_cfg, 0)
            try:
                with self.assertRaises(HS.SchedError):
                    HS.load_config(secret_cfg)
            finally:
                os.chmod(secret_cfg, 0o600)


class PersistenceAndHistoryTest(SchedBase):
    def test_state_file_fields_atomic_and_history_redaction(self):
        calls = []

        def handler(ctx):
            calls.append(ctx)
            return {"status": "ok", "summary": "Authorization: Bearer abcdefSECRET "
                                               "token=ghp_1234567890abcdef " + "z" * 2000}

        s = self.make(handlers={"notify": handler, "run_regression": handler})
        out = s.tick(ts_of(2026, 12, 30, 9, 0))
        self.assertEqual(len(out), 1)
        e = out[0]
        self.assertIn("[REDACTED]", e["summary"])
        self.assertNotIn("abcdefSECRET", e["summary"])
        self.assertNotIn("ghp_1234567890abcdef", e["summary"])
        self.assertLessEqual(len(e["summary"]), HS.MAX_HISTORY_SUMMARY_CHARS)
        raw = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(raw["version"], 1)
        self.assertFalse(raw["global_paused"])
        self.assertEqual(raw["paused_rules"], [])
        self.assertEqual(len(raw["history"]), 1)
        h = raw["history"][0]
        for key in ("ts", "time", "rule_id", "kind", "target", "action", "reason",
                    "status", "summary", "dedup_key"):
            self.assertIn(key, h)
        self.assertEqual(h["status"], "ok")
        self.assertEqual(h["dedup_key"], e["dedup_key"])
        self.assertIn(e["dedup_key"], raw["dedup"])
        self.assertEqual([x for x in self.tmp.iterdir() if x.name.endswith(".tmp")], [])
        # 重启后历史与去重一致
        s2 = self.make(handlers={"notify": lambda c: "ok", "run_regression": lambda c: "ok"})
        self.assertEqual(s2.history(), s.history())
        self.assertEqual(s2.dedup_keys(), s.dedup_keys())

    def test_history_cap_and_handler_context(self):
        rules = [{"id": "fw", "kind": "failure_alert", "target": "*", "action": "notify"}]
        contexts = []

        def handler(ctx):
            contexts.append(ctx)
            return "ok"

        s = self.make(rules, handlers={"notify": handler}, max_history=3, max_dedup=100)
        for i in range(1, 6):
            s.emit_event({"kind": "failure_alert", "event_id": f"e{i}",
                          "target": "session:w1", "summary": f"summary {i}"},
                         now=ts_of(2026, 12, 30, 10, i))
        self.assertEqual(len(s.history()), 3)
        self.assertEqual([h["event_id"] for h in s.history()], ["e3", "e4", "e5"])
        self.assertEqual(len(contexts), 5)
        ctx = contexts[-1]
        for key in ("rule_id", "kind", "action", "target", "reason", "dedup_key",
                    "now", "time", "event_id", "event_kind", "event_summary"):
            self.assertIn(key, ctx)
        self.assertEqual((ctx["rule_id"], ctx["kind"], ctx["target"], ctx["event_id"]),
                         ("fw", "failure_alert", "session:w1", "e5"))
        # 历史文件持久化也是裁剪后的 3 条
        raw = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(len(raw["history"]), 3)


class ConcurrencyAndInvariantTest(SchedBase):
    def test_cross_instance_flock_handler_outside_lock_and_merge(self):
        rules = [{"id": "d1", "kind": "daily_digest", "target": "project:p1", "time": "09:00",
                  "action": "notify"}]
        started = threading.Event()
        release = threading.Event()
        a_calls = []
        b_calls = []

        def a_handler(ctx):
            a_calls.append(ctx)
            started.set()
            if not release.wait(5):
                raise RuntimeError("handler release timeout")
            return "done-a"

        sa = HS.Scheduler({"rules": rules}, self.state_path, {"notify": a_handler})
        sb = HS.Scheduler({"rules": rules}, self.state_path,
                          {"notify": lambda c: b_calls.append(c) or "done-b"})
        t = ts_of(2026, 12, 30, 9, 0)
        out = {}

        def run_tick():
            try:
                out["result"] = sa.tick(t)
            except Exception as e:
                out["error"] = e

        th = threading.Thread(target=run_tick)
        th.start()
        self.assertTrue(started.wait(5), "handler did not start")
        # handler 在锁外执行：另一实例此时可以正常暂停、tick（看到已有去重不重复）
        sb.pause_rule("d1")
        self.assertIn("d1", sb.state["paused_rules"])
        self.assertEqual(sb.tick(ts_of(2026, 12, 30, 9, 5)), [])
        self.assertEqual(b_calls, [])
        release.set()
        th.join(5)
        self.assertFalse(th.is_alive(), "tick thread hung (lock held during handler?)")
        self.assertNotIn("error", out)
        self.assertEqual(len(out["result"]), 1)
        self.assertEqual(out["result"][0]["status"], "ok")
        self.assertEqual(out["result"][0]["summary"], "done-a")
        disk = json.loads(self.state_path.read_text(encoding="utf-8"))
        # A 完成时锁内合并结果，绝不覆盖 B 写入的暂停状态
        self.assertIn("d1", disk["paused_rules"])
        self.assertEqual(len(disk["history"]), 1)
        self.assertEqual(disk["history"][0]["status"], "ok")
        self.assertEqual(disk["history"][0]["summary"], "done-a")
        self.assertEqual(len(a_calls), 1)
        # 重启后的第三实例仍然看到暂停与历史
        sc = HS.Scheduler({"rules": rules}, self.state_path,
                          {"notify": lambda c: b_calls.append(c) or "ok"})
        self.assertIn("d1", sc.state["paused_rules"])
        self.assertEqual(len(sc.history()), 1)
        sc.resume_rule("d1")
        self.assertEqual(sc.tick(ts_of(2026, 12, 30, 9, 10)), [])  # 已执行过的时间窗不重发
        self.assertEqual(len(sc.tick(ts_of(2026, 12, 31, 9, 0))), 1)

    def test_pause_and_tick_write_failure_keep_memory_and_retry(self):
        rules = [{"id": "d1", "kind": "daily_digest", "target": "project:p1", "time": "09:00",
                  "action": "notify"}]
        calls = []
        s = self.make(rules, handlers={"notify": lambda c: calls.append(c) or "ok"})
        before = s.state
        disk_before = self.state_path.read_text(encoding="utf-8")
        with mock.patch.object(HS, "_secure_write_json", side_effect=HS.SchedError("disk full")):
            with self.assertRaises(HS.SchedError):
                s.pause_rule("d1")
        self.assertEqual(s.state, before)
        self.assertEqual(self.state_path.read_text(encoding="utf-8"), disk_before)
        # 未写盘成功前 handler 绝不能执行，内存状态保持
        with mock.patch.object(HS, "_secure_write_json", side_effect=HS.SchedError("disk full")):
            with self.assertRaises(HS.SchedError):
                s.tick(ts_of(2026, 12, 30, 9, 0))
        self.assertEqual(calls, [])
        self.assertEqual(s.state, before)
        self.assertEqual(self.state_path.read_text(encoding="utf-8"), disk_before)
        # 故障恢复后可重试
        self.assertEqual(s.paused_state(), {"global": False, "rules": []})
        self.assertEqual([x["rule_id"] for x in s.tick(ts_of(2026, 12, 30, 9, 0))], ["d1"])
        self.assertEqual(len(calls), 1)
        s.pause_rule("d1")
        self.assertEqual(s.paused_state()["rules"], ["d1"])

    def test_dedup_separate_pruning_protects_scheduled_and_event_ttl(self):
        rules = [
            {"id": "d1", "kind": "daily_digest", "target": "project:p1", "time": "09:00",
             "action": "notify"},
            {"id": "n1", "kind": "nightly_regression", "target": "main", "time": "09:05",
             "action": "notify"},
            {"id": "fw", "kind": "failure_alert", "target": "*", "action": "notify"},
        ]
        calls = []
        s = self.make(rules, handlers={"notify": lambda c: calls.append(c["dedup_key"]) or "ok"},
                      max_scheduled_dedup=1, max_event_dedup=1, event_dedup_ttl=60,
                      max_history=20)
        t0 = ts_of(2026, 12, 30, 9, 0)
        self.assertEqual(len(s.tick(t0)), 1)
        self.assertEqual([x["rule_id"] for x in s.tick(t0 + 300)], ["n1"])
        sched_keys = [k for k in s.dedup_keys() if k.startswith("sched:")]
        # 两个同日活跃时间窗都受保护（即使 max_scheduled_dedup=1）
        self.assertEqual(len(sched_keys), 2)
        self.assertEqual(s.tick(t0 + 600), [])
        # 大量事件不能挤掉定时去重；事件上限 1 生效且 TTL 到期清理
        for i in range(1, 5):
            s.emit_event({"kind": "failure_alert", "event_id": f"ev{i}",
                          "target": "session:w1"}, now=t0 + 1000 + i)
        self.assertEqual(len([k for k in s.dedup_keys() if k.startswith("sched:")]), 2)
        event_keys = [k for k in s.dedup_keys() if k.startswith("event:")]
        self.assertEqual(len(event_keys), 1)
        self.assertIn('"ev4"', event_keys[0])
        self.assertEqual(s.tick(t0 + 10000), [])  # 同日日报仍不重发
        # TTL 到期后旧事件键清理（除非仍在 running），并保持 history 与 dedup 一致
        s.emit_event({"kind": "failure_alert", "event_id": "ev5",
                      "target": "session:w1"}, now=t0 + 1000 + 60 + 10)
        event_keys = [k for k in s.dedup_keys() if k.startswith("event:")]
        self.assertEqual(len(event_keys), 1)
        self.assertIn('"ev5"', event_keys[0])
        self.assertTrue(all(h["dedup_key"] in s.state["dedup"] for h in s.history()))
        # TTL 内事件去重仍正常生效；超过 TTL 后才会重新触发
        n = len(calls)
        self.assertEqual(s.emit_event({"kind": "failure_alert", "event_id": "ev5",
                                        "target": "session:w1"},
                                       now=t0 + 1100), [])
        self.assertEqual(len(calls), n)
        self.assertEqual(len(s.emit_event({"kind": "failure_alert", "event_id": "ev5",
                                           "target": "session:w1"},
                                          now=t0 + 1200)), 1)

    def test_history_dedup_consistency_on_load(self):
        rules = [{"id": "fw", "kind": "failure_alert", "target": "*", "action": "notify"}]
        s = self.make(rules, handlers={"notify": lambda c: "ok"})
        s.emit_event({"kind": "failure_alert", "event_id": "e1", "target": "session:w1"})
        raw = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertTrue(raw["history"] and raw["dedup"])
        broken = dict(raw, dedup={})
        self.write_private(self.state_path, json.dumps(broken))
        with self.assertRaises(HS.SchedError):
            self.make(rules, handlers={"notify": lambda c: "ok"})
        # history 为空而 dedup 仍有记录是允许的（历史被裁剪）
        self.write_private(self.state_path, json.dumps(dict(raw, history=[])))
        s2 = self.make(rules, handlers={"notify": lambda c: "ok"})
        self.assertEqual(s2.history(), [])
        self.assertEqual(len(s2.dedup_keys()), 1)

    def test_quoted_json_redaction_and_strict_identifiers(self):
        raw = json.dumps({
            "token": "abc123SECRET", "password": "hunter2", "secret": "s3cr3tValue",
            "api_key": "key-999", "Authorization": "Bearer sk-live-abcdef",
        })
        red = HS.redact_text(raw, 500)
        for secret in ("abc123SECRET", "hunter2", "s3cr3tValue", "key-999", "sk-live-abcdef"):
            self.assertNotIn(secret, red)
        self.assertIn("[REDACTED]", red)
        self.assertNotIn("hunter2", HS.redact_text('{"password": "hunter2"}'))
        self.assertNotIn("abc123", HS.redact_text("token='abc123'"))
        # 严格 event_id / target 格式，且敏感值不能进入标识、键和历史
        valid_eids = ("ev-1", "ev_1.2:3-abc", "7")
        for eid in valid_eids:
            self.assertEqual(HS.validate_event({"kind": "failure_alert", "event_id": eid,
                                                  "target": "session:w1"})["event_id"], eid)
        for bad_eid in ("a b", "a/b", "a?b=1", "a\"b", "a'b", "a;b", " a", "a ",
                        "ghp_1234567890secret", "token=abc", "secret:abc", "x" * 129,
                        10 ** 130):
            with self.assertRaises(HS.SchedError, msg=repr(bad_eid)):
                HS.validate_event({"kind": "failure_alert", "event_id": bad_eid,
                                   "target": "session:w1"})
        # 128 位整数转字符串允许，129 位拒绝
        self.assertEqual(HS.validate_event({"kind": "failure_alert", "event_id": 10 ** 127,
                                             "target": "session:w1"})["event_id"],
                         str(10 ** 127))
        for bad_target in ("a b", "a/b\"c", "-bad", "session:..", "ghp_1234567890secret",
                           "token=abc", "secret:abc", "x" * 201):
            with self.assertRaises(HS.SchedError, msg=bad_target):
                HS.validate_event({"kind": "failure_alert", "event_id": "e1",
                                   "target": bad_target})
        with self.assertRaises(HS.SchedError):
            HS.validate_config({"rules": [{"id": "f", "kind": "failure_alert",
                                           "target": "token=leak", "action": "notify"}]})
        with self.assertRaises(HS.SchedError):
            HS.validate_config({"rules": [{"id": "ghp_1234567890secret", "kind": "failure_alert",
                                           "target": "t", "action": "notify"}]})
        # handler 返回的 JSON 摘要同样脱敏，敏感值不进历史/键
        rules = [{"id": "fw", "kind": "failure_alert", "target": "*", "action": "notify"}]
        s = self.make(rules, handlers={"notify": lambda c: '{"token": "leak123", "ok": true}'})
        out = s.emit_event({"kind": "failure_alert", "event_id": "e-safe",
                            "target": "session:w1", "summary": '{"secret": "evsecret"}'})
        self.assertEqual(out[0]["status"], "ok")
        self.assertNotIn("leak123", out[0]["summary"])
        self.assertNotIn("evsecret", out[0]["summary"])
        self.assertIn("[REDACTED]", out[0]["summary"])
        disk = self.state_path.read_text(encoding="utf-8")
        self.assertNotIn("leak123", disk)
        self.assertNotIn("evsecret", disk)

    def test_running_history_never_trimmed_with_max1_dedup_and_replay(self):
        rules = [{"id": "fw", "kind": "failure_alert", "target": "*", "action": "notify"}]
        started = threading.Event()
        release = threading.Event()
        a_calls, b_calls = [], []

        def a_handler(ctx):
            a_calls.append(ctx)
            started.set()
            if not release.wait(5):
                raise RuntimeError("timeout")
            return "ok-a"

        sa = HS.Scheduler({"rules": rules}, self.state_path, {"notify": a_handler},
                          max_history=1, max_event_dedup=1)
        sb = HS.Scheduler({"rules": rules}, self.state_path,
                          {"notify": lambda c: b_calls.append(c) or "ok-b"},
                          max_history=1, max_event_dedup=1)
        ev_a = {"kind": "failure_alert", "event_id": "ev-a", "target": "session:w1"}
        ev_b = {"kind": "failure_alert", "event_id": "ev-b", "target": "session:w1"}
        res = {}

        def run_a():
            try:
                res["out"] = sa.emit_event(ev_a, now=100)
            except Exception as e:
                res["err"] = e

        th = threading.Thread(target=run_a)
        th.start()
        self.assertTrue(started.wait(5))
        # A 仍在 running 时：同事件重放被去重拒绝；另一事件 B 完成导致裁剪
        self.assertEqual(sb.emit_event(ev_a, now=101), [])
        self.assertEqual(len(b_calls), 0)
        ob = sb.emit_event(ev_b, now=101)
        self.assertEqual([x["event_id"] for x in ob], ["ev-b"])
        disk = json.loads(self.state_path.read_text(encoding="utf-8"))
        # max_history=1 只裁已完成记录，A 的 running 条目必须保留
        statuses = {(h.get("event_id"), h.get("status")) for h in disk["history"]}
        self.assertIn(("ev-a", "running"), statuses)
        self.assertIn(("ev-b", "ok"), statuses)
        self.assertEqual(len([k for k in disk["dedup"] if "ev-a" in k]), 1)
        # 释放 A：锁内重读按 run_id 合并，结果不丢
        release.set()
        th.join(5)
        self.assertFalse(th.is_alive())
        self.assertNotIn("err", res)
        self.assertEqual([(x["event_id"], x["status"]) for x in res["out"]], [("ev-a", "ok")])
        self.assertEqual(res["out"][0]["summary"], "ok-a")
        final = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual([(h.get("event_id"), h.get("status")) for h in final["history"]],
                         [("ev-a", "ok")])
        self.assertTrue(all(h["dedup_key"] in final["dedup"] for h in final["history"]))
        # 重启后 ev-a 仍被去重，不会重复执行
        sc = HS.Scheduler({"rules": rules}, self.state_path,
                          {"notify": lambda c: a_calls.append(c) or "ok"},
                          max_history=1, max_event_dedup=1)
        self.assertEqual(sc.emit_event(ev_a, now=102), [])
        self.assertEqual(len(a_calls), 1)

    def test_event_ttl_expiry_pruned_before_dedup_check(self):
        rules = [{"id": "fw", "kind": "failure_alert", "target": "*", "action": "notify"}]
        calls = []
        s = self.make(rules, handlers={"notify": lambda c: calls.append(c) or "ok"},
                      max_history=10, max_event_dedup=10, event_dedup_ttl=5)
        ev = {"kind": "failure_alert", "event_id": "ttl-1", "target": "session:w1"}
        first = s.emit_event(ev, now=100)
        self.assertEqual([x["event_id"] for x in first], ["ttl-1"])
        self.assertEqual(len(calls), 1)
        # 无其他事件时，t=110 的 TTL 过期键也必须先清理再判重，能重新触发
        second = s.emit_event(ev, now=110)
        self.assertEqual([x["event_id"] for x in second], ["ttl-1"])
        self.assertEqual(len(calls), 2)
        self.assertEqual(second[0]["ts"], 110.0)
        self.assertEqual(len(s.history()), 1)
        self.assertEqual(len(s.dedup_keys()), 1)
        # 过期但未到 TTL 的时间点仍去重
        self.assertEqual(s.emit_event(ev, now=114), [])
        self.assertEqual(len(calls), 2)
        # tick 锁内也会先清理过期 event TTL 键（即使没有新定时触发）
        st = HS.Scheduler({"rules": rules}, self.tmp / "state-tick-ttl.json",
                          {"notify": lambda c: "ok"}, event_dedup_ttl=5)
        st.emit_event(ev, now=100)
        st.tick(150)  # t=150 > 100+5，锁内先清理过期键
        self.assertEqual(st.dedup_keys(), [])
        self.assertEqual(st.history(), [])

    def test_persistent_file_permissions_and_lock_safety(self):
        cfg = {"rules": base_rules()}
        cfg_path = self.tmp / "cfg.json"
        self.write_private(cfg_path, json.dumps(cfg))
        # 既有 state / config 非 0600 一律拒绝
        self.write_private(self.state_path, json.dumps({"version": 1, "global_paused": False,
                                                        "paused_rules": [], "history": [],
                                                        "dedup": {}}))
        os.chmod(self.state_path, 0o644)
        with self.assertRaises(HS.SchedError):
            HS.Scheduler(config_path=cfg_path, state_path=self.state_path)
        os.chmod(self.state_path, 0o600)
        os.chmod(cfg_path, 0o644)
        with self.assertRaises(HS.SchedError):
            HS.load_config(cfg_path)
        os.chmod(cfg_path, 0o600)
        # 合法 0600 state，但 lock 文件 symlink 或非 0600 也拒绝
        lock_path = self.tmp / "state.json.lock"
        if os.path.lexists(str(lock_path)):
            os.unlink(str(lock_path))
        target = self.tmp / "lock-target"
        self.write_private(target, "x")
        os.symlink(str(target), str(lock_path))
        with self.assertRaises(HS.SchedError):
            HS.Scheduler(config_path=cfg_path, state_path=self.state_path)
        lock_path.unlink()
        self.write_private(lock_path, "")
        os.chmod(lock_path, 0o644)
        with self.assertRaises(HS.SchedError):
            HS.Scheduler(config_path=cfg_path, state_path=self.state_path)
        os.chmod(lock_path, 0o600)
        # 写入前既有 state 被改成 0644：拒绝覆盖且内存不变
        s = HS.Scheduler(config_path=cfg_path, state_path=self.state_path,
                         handlers={"notify": lambda c: "ok"})
        before = s.state
        os.chmod(self.state_path, 0o644)
        with self.assertRaises(HS.SchedError):
            s.pause_rule("d1")
        self.assertEqual(s.state, before)
        self.assertEqual(stat.S_IMODE(os.stat(self.state_path).st_mode), 0o644)
        os.chmod(self.state_path, 0o600)
        s.pause_rule("d1")
        self.assertEqual(stat.S_IMODE(os.stat(self.state_path).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(lock_path).st_mode), 0o600)


if __name__ == "__main__":
    unittest.main()
