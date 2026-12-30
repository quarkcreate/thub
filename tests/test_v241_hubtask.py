"""v2.4.1 C5-step1：纯任务轮次/验收判定/旧结论冻结模块 hubtask.py 测试。"""
import ast
import contextlib
import io
import os
import unittest
from pathlib import Path

import util

HT = util.load_module(util.ROOT / "hubtask.py")


class RoundTest(unittest.TestCase):
    def test_task_round_priority_and_fallback(self):
        self.assertEqual(HT.task_round({"delivery_round": "3", "round": 2}), 3)
        self.assertEqual(HT.task_round({"delivery_round": "x", "round": 2}), 2)
        self.assertEqual(HT.task_round({"delivery_round": 0, "round": -1, "snapshot_gen": "4"}), 4)
        self.assertEqual(HT.task_round({"reviews": [
            {"round": 2}, {"gen": 5}, {"round": "bad", "gen": 0}, "x"]}), 5)
        self.assertEqual(HT.task_round({}), 1)
        self.assertEqual(HT.task_round({"reviews": None}), 1)
        self.assertEqual(HT.task_round({"delivery_round": None, "snapshot_gen": None}), 1)

    def test_delivered_round(self):
        self.assertEqual(HT.delivered_round({"delivery_round": "2", "snapshot_gen": 3}), 2)
        self.assertEqual(HT.delivered_round({"delivery_round": 0, "snapshot_gen": 4}), 4)
        self.assertEqual(HT.delivered_round({"done_ts": "2026-12-29 10:00:00"}), 1)
        self.assertEqual(HT.delivered_round({}), 0)
        self.assertEqual(HT.delivered_round({"snapshot_gen": "bad", "done_ts": ""}), 0)

    def test_review_round_max_and_latest(self):
        self.assertEqual(HT.review_round({"round": "2", "gen": 5}), 2)
        self.assertEqual(HT.review_round({"round": 0, "gen": 3}), 3)
        self.assertEqual(HT.review_round({"round": "x", "gen": "x"}), 1)
        self.assertEqual(HT.review_round({}), 1)
        with self.assertRaises(AttributeError):
            HT.review_round(None)
        self.assertEqual(HT.max_review_round({"reviews": [
            {"round": 1}, {"gen": 4}, "x", {"round": 0}]}), 4)
        self.assertEqual(HT.max_review_round({}), 0)
        t = {"delivery_round": 2, "reviews": [
            {"round": 1, "verdict": "accept", "id": "old"},
            {"round": 2, "verdict": "rework", "id": "r2a"},
            {"round": 2, "verdict": "accept", "id": "r2b"},
        ]}
        self.assertEqual(HT.latest_review(t)["id"], "r2b")
        self.assertIsNone(HT.latest_review({"delivery_round": 3, "reviews": t["reviews"]}))
        self.assertIsNone(HT.latest_review({"reviews": None}))


class ReviewerTest(unittest.TestCase):
    def test_reviewer_role_for_all_identities_and_lazy_context(self):
        calls = {"boss": 0, "chief": 0}

        def boss():
            calls["boss"] += 1
            return "boss1"

        def chief():
            calls["chief"] += 1
            return "chief1"

        def role(name, cp, tp, pb=None):
            return HT.reviewer_role_for(name, cp, tp, pb, current_boss_fn=boss, chief_fn=chief)

        self.assertEqual(role("", "p1", "p1"), "")
        self.assertEqual(role("我", "p2", "p1"), "user")
        self.assertEqual(role("终端", "p2", "p1"), "user")
        self.assertEqual(HT.reviewer_role_for(" 我 ", "p2", "p1"), "user")
        self.assertEqual(calls, {"boss": 0, "chief": 0})
        self.assertEqual(role("chief1", "hq", "p1"), "chief")
        self.assertEqual(calls["chief"], 1)
        self.assertEqual(role("chief1", "p1", "p1"), "")
        self.assertEqual(role("boss1", "p1", "p1"), "boss")
        self.assertEqual(role("boss1", "p2", "p1"), "")
        self.assertEqual(role("boss2", "p1", "p1", "boss2"), "boss")
        self.assertEqual(role("boss1", "p1", "p1", ""), "")
        self.assertEqual(HT.reviewer_role_for("boss1", "p1", "p1", "", current_boss_fn=boss), "")
        self.assertEqual(HT.reviewer_role_for("x", "p1", "p1", None,
                                              current_boss_fn=lambda: "x"), "boss")
        self.assertEqual(HT.reviewer_role_for("u", "p1", "p1", user="u", terminal="t"), "user")
        self.assertEqual(HT.reviewer_role_for("t", "p1", "p1", user="u", terminal="t"), "user")

    def test_reviewer_allowed_self_review_project_name_semantics(self):
        calls = {"pk": 0, "boss": 0, "chief": 0}

        def pk():
            calls["pk"] += 1
            return "p1"

        def boss():
            calls["boss"] += 1
            return "boss1"

        def chief():
            calls["chief"] += 1
            return "chief1"

        ctx = dict(project_key_fn=pk, current_boss_fn=boss, chief_fn=chief)
        # 空验收者 / 自审 (project, name) 判定优先于后续角色
        self.assertFalse(HT.reviewer_allowed({"owner": "alice"}, "", **ctx))
        self.assertEqual(calls, {"pk": 0, "boss": 0, "chief": 0})
        t = {"owner": "alice"}
        self.assertFalse(HT.reviewer_allowed(t, "alice", caller_project="p1",
                                             task_project="p1", **ctx))
        self.assertEqual(calls, {"pk": 0, "boss": 0, "chief": 0})
        # 同名但 reviewer_project 与任务项目不同：不算自审，可按本项目 boss 验收
        self.assertTrue(HT.reviewer_allowed(t, "alice", boss="alice", caller_project="p1",
                                            task_project="p1", reviewer_project="p2", **ctx))
        self.assertTrue(HT.reviewer_allowed(t, "alice", caller_project="hq", task_project="p1",
                                            reviewer_project="p2",
                                            chief_fn=lambda: "alice", current_boss_fn=boss))
        # 默认 project key 注入，调用两次（caller/task）
        calls["boss"] = calls["chief"] = 0
        self.assertFalse(HT.reviewer_allowed({"owner": "w"}, "x", boss="boss1", **ctx))
        self.assertEqual(calls["pk"], 2)
        calls["pk"] = calls["boss"] = calls["chief"] = 0
        self.assertTrue(HT.reviewer_allowed({"owner": "w"}, "我", **ctx))
        self.assertEqual(calls["pk"], 2)
        # 用户/终端不依赖 boss/chief
        self.assertFalse(calls["boss"] or calls["chief"])
        # boss：仅当前项目 (cp==tp)，boss 参数优先于 current_boss_fn
        t2 = {"owner": "w"}
        self.assertTrue(HT.reviewer_allowed(t2, "boss1", caller_project="p1",
                                            task_project="p1", **ctx))
        self.assertEqual(calls["boss"], 1)
        self.assertTrue(HT.reviewer_allowed(t2, "bossX", boss="bossX", caller_project="p1",
                                            task_project="p1", **ctx))
        self.assertFalse(HT.reviewer_allowed(t2, "boss1", caller_project="p2",
                                             task_project="p1", **ctx))
        self.assertFalse(HT.reviewer_allowed(t2, "boss1", boss="", caller_project="p1",
                                             task_project="p1", **ctx))
        # chief：仅 hq 调用方或 caller_project 未指定；cp 非 hq 时拒绝
        calls["chief"] = 0
        self.assertTrue(HT.reviewer_allowed(t2, "chief1", caller_project="hq", **ctx))
        self.assertTrue(HT.reviewer_allowed(t2, "chief1", **ctx))
        self.assertFalse(HT.reviewer_allowed(t2, "chief1", caller_project="p2",
                                             task_project="p2", **ctx))
        self.assertEqual(calls["chief"], 3)
        self.assertEqual(HT.reviewer_allowed(t2, "chief1", caller_project="p2", chief_fn=""), False)

    def test_review_authorized_record_fixed_roles_and_legacy(self):
        ctx = dict(project_key_fn=lambda: "p1", current_boss_fn=lambda: "boss1",
                   chief_fn=lambda: "chief1")
        t = {"owner": "w"}
        self.assertFalse(HT.review_authorized_record(t, None, **ctx))
        self.assertFalse(HT.review_authorized_record(t, {"reviewer": ""}, **ctx))
        # 自审按 (reviewer_project, reviewer) == (task_project, owner)
        self.assertFalse(HT.review_authorized_record(t, {"reviewer": "w"},
                                                     **ctx))
        self.assertFalse(HT.review_authorized_record(
            t, {"reviewer": "w", "reviewer_project": "p1"}, **ctx))
        # 固化角色
        self.assertTrue(HT.review_authorized_record(
            {"owner": "w"}, {"reviewer": "any", "reviewer_role": "user"}, **ctx))
        self.assertFalse(HT.review_authorized_record(
            {"owner": "w"}, {"reviewer": "any", "reviewer_role": "User" if False else "nope"},
            **ctx))
        self.assertTrue(HT.review_authorized_record(
            {"owner": "w"}, {"reviewer": "any", "reviewer_role": " BOSS ",
                             "reviewer_project": "p1"}, **ctx))
        self.assertFalse(HT.review_authorized_record(
            {"owner": "w"}, {"reviewer": "any", "reviewer_role": "boss",
                             "reviewer_project": "p2"}, **ctx))
        self.assertTrue(HT.review_authorized_record(
            {"owner": "w"}, {"reviewer": "any", "reviewer_role": "chief",
                             "reviewer_project": "hq"}, **ctx))
        self.assertFalse(HT.review_authorized_record(
            {"owner": "w"}, {"reviewer": "any", "reviewer_role": "chief",
                             "reviewer_project": "p1"}, **ctx))
        # 无固化角色：有 reviewer_project 用其作为 caller_project，无则用 task_project
        self.assertTrue(HT.review_authorized_record(
            t, {"reviewer": "boss1", "reviewer_project": "p1"}, **ctx))
        self.assertFalse(HT.review_authorized_record(
            t, {"reviewer": "boss1", "reviewer_project": "p2"}, **ctx))
        self.assertTrue(HT.review_authorized_record(
            t, {"reviewer": "boss1"}, **ctx))
        self.assertTrue(HT.review_authorized_record(
            t, {"reviewer": "chief1", "reviewer_project": "hq"}, **ctx))
        self.assertFalse(HT.review_authorized_record(
            t, {"reviewer": "chief1", "reviewer_project": "p2"}, **ctx))


class AcceptedTest(unittest.TestCase):
    def ctx(self, boss="boss1", chief="chief1", project="p1"):
        return dict(project_key_fn=lambda: project, current_boss_fn=lambda: boss,
                    chief_fn=lambda: chief)

    def test_accepted_structured_reviews_and_legacy(self):
        ctx = self.ctx()
        t = {"owner": "w", "delivery_round": 1, "reviews": [
            {"round": 1, "reviewer": "boss1", "verdict": "accept", "reviewer_project": "p1"}]}
        self.assertTrue(HT.accepted(t, "boss1", **ctx))
        # 最新结论 rework 覆盖旧 accept
        t["reviews"].append({"round": 1, "reviewer": "boss1", "verdict": "rework",
                             "reviewer_project": "p1"})
        self.assertFalse(HT.accepted(t, "boss1", **ctx))
        # 自审/未知 verdict / 旧轮次都不算
        self.assertFalse(HT.accepted({"owner": "w", "reviews": [
            {"round": 1, "reviewer": "w", "verdict": "accept"}]}, "boss1", **ctx))
        self.assertFalse(HT.accepted({"owner": "w", "reviews": [
            {"round": 1, "reviewer": "boss1", "verdict": "ACCEPT?"}]}, "boss1", **ctx))
        self.assertFalse(HT.accepted({"owner": "w", "delivery_round": 2, "reviews": [
            {"round": 1, "reviewer": "boss1", "verdict": "accept"}]}, "boss1", **ctx))
        # reviews 字段存在但当前轮无 review：仅看匹配轮次的 legacy
        self.assertTrue(HT.accepted({"owner": "w", "reviews": [],
                                     "legacy": {"round": 1, "accepted": True}},
                                    "boss1", **ctx))
        self.assertFalse(HT.accepted({"owner": "w", "delivery_round": 2, "reviews": [],
                                      "legacy": {"round": 1, "accepted": True}},
                                     "boss1", **ctx))
        self.assertFalse(HT.accepted({"owner": "w", "reviews": [],
                                      "legacy": {"accepted": False}}, "boss1", **ctx))
        self.assertFalse(HT.accepted({"owner": "w", "reviews": [], "legacy": "bad"},
                                     "boss1", **ctx))
        # 显式非法 legacy round 保持原异常语义
        with self.assertRaises(ValueError):
            HT.accepted({"owner": "w", "reviews": [], "legacy": {"round": "x"}}, "boss1", **ctx)
        # 结构化 reviews 存在时绝不看 notes
        self.assertFalse(HT.accepted({"owner": "w", "reviews": [],
                                      "notes": ["2026-12-29 10:00:00 boss1: 验收通过"]},
                                     "boss1", **ctx))

    def test_accepted_legacy_notes_exact_regex_and_self_rules(self):
        ctx = self.ctx()
        self.assertTrue(HT.accepted({"owner": "w", "notes": [
            "2026-12-29 10:00:00 boss1: 验收通过"]}, "boss1", **ctx))
        self.assertTrue(HT.accepted({"owner": "w", "notes": [
            "2026-12-29 10:00:00 boss1: ACCEPTED"]}, "boss1", **ctx))
        self.assertFalse(HT.accepted({"owner": "w", "notes": [
            "2026-12-29 10:00:00 boss1: ACCEPTED?"]}, "boss1", **ctx))
        self.assertFalse(HT.accepted({"owner": "w", "notes": [
            "2026-12-29 10:00:00 boss1: not ACCEPTED"]}, "boss1", **ctx))
        # 执行者自审被忽略
        self.assertFalse(HT.accepted({"owner": "w", "notes": [
            "2026-12-29 10:00:00 w: 验收通过"]}, "boss1", **ctx))
        self.assertFalse(HT.accepted({"owner": "w", "notes": [
            "2026-12-29 10:00:00 w: ACCEPTED"]}, "boss1", **ctx))
        # 原实现：owner==boss 时自己的备注也算；无前缀的“验收通过”也算
        self.assertTrue(HT.accepted({"owner": "boss1", "notes": [
            "2026-12-29 10:00:00 boss1: 验收通过"]}, "boss1", **ctx))
        self.assertTrue(HT.accepted({"owner": "w", "notes": ["验收通过"]}, "boss1", **ctx))
        self.assertFalse(HT.accepted({"owner": "w", "notes": ["普通备注"]}, "boss1", **ctx))


class NeedsAcceptTest(unittest.TestCase):
    def test_structured_and_legacy_rounds(self):
        ctx = dict(project_key_fn=lambda: "p1", current_boss_fn=lambda: "boss1",
                   chief_fn=lambda: "chief1")

        def needs(t, since=100, parse_ts=None):
            kw = dict(ctx)
            if parse_ts is not None:
                kw["parse_ts"] = parse_ts
            return HT.needs_accept(t, "boss1", since, **kw)

        self.assertFalse(needs({"status": "进行中"}))
        self.assertFalse(needs({"status": "完成", "reviews": [], "legacy": {
            "round": 1, "accepted": True}}))
        # 已退回 (rework) 且验收者合法：不再催验收
        self.assertFalse(needs({"status": "完成", "delivery_round": 1, "reviews": [
            {"round": 1, "reviewer": "boss1", "verdict": "rework",
             "reviewer_project": "p1"}]}))
        # rework 未授权（自审）：按完成时间判断
        t = {"status": "完成", "delivery_round": 1, "done_ts": "2026-12-30 10:00:00",
             "reviews": [{"round": 1, "reviewer": "w", "verdict": "rework"}]}
        ts = lambda s: 1000 if s == "2026-12-30 10:00:00" else 0
        self.assertTrue(needs(t, since=500, parse_ts=ts))
        self.assertTrue(needs(t, since=1000, parse_ts=ts))  # done >= since 仍催
        self.assertFalse(needs(t, since=1001, parse_ts=ts))
        # 当前轮无 review，legacy accepted=false needs_accept=true
        t2 = {"status": "完成", "reviews": [], "legacy": {"round": 1, "needs_accept": True}}
        self.assertTrue(needs(t2))
        t2["legacy"]["round"] = 2
        self.assertTrue(needs(t2))  # legacy 轮次不匹配，回退 done_ts 未知 -> 催
        t2["done_ts"] = "2026-12-30 10:00:00"
        self.assertFalse(needs(t2, since=1001, parse_ts=ts))
        # 当前轮有 review 非 rework：完成时间未知照样催；早于 since 不催
        self.assertTrue(needs({"status": "完成", "reviews": [
            {"round": 1, "reviewer": "boss1", "verdict": "accept",
             "reviewer_project": "p1"}]}) is False)
        self.assertTrue(needs({"status": "完成", "reviews": [
            {"round": 1, "reviewer": "boss1", "verdict": "pending",
             "reviewer_project": "p1"}]}))
        t3 = {"status": "完成", "done_ts": "2026-12-30 10:00:00",
              "reviews": [{"round": 1, "reviewer": "w", "verdict": "pending"}]}
        self.assertTrue(needs(t3, since=500, parse_ts=ts))
        self.assertTrue(needs(t3, since=1000, parse_ts=ts))
        self.assertFalse(needs(t3, since=1001, parse_ts=ts))

    def test_legacy_notes_done_ts_and_rework_regex(self):
        ctx = dict(project_key_fn=lambda: "p1", current_boss_fn=lambda: "boss1",
                   chief_fn=lambda: "chief1")

        def needs(t, since, parse_ts):
            return HT.needs_accept(t, "boss1", since, **ctx, parse_ts=parse_ts)

        def ts(s):
            return {"2026-12-30 10:00:00": 1000, "2026-12-30 11:00:00": 1500,
                    "2026-12-30 09:00:00": 500}.get(str(s)[:19], 0)

        # done 未知 -> 催
        self.assertTrue(needs({"status": "完成"}, since=999, parse_ts=ts))
        # done >= since -> 催；早于 since 不催
        t = {"status": "完成", "done_ts": "2026-12-30 10:00:00"}
        self.assertTrue(needs(t, since=1000, parse_ts=ts))
        self.assertFalse(needs(t, since=1001, parse_ts=ts))
        # 返工备注：别人写且时间 >= done_ts 才免催
        t_note = dict(t, notes=["2026-12-30 11:00:00 boss1: 返工：改一下"])
        self.assertFalse(needs(t_note, since=1000, parse_ts=ts))
        t_note_old = dict(t, notes=["2026-12-30 09:00:00 boss1: 返工: 旧"])
        self.assertTrue(needs(t_note_old, since=1000, parse_ts=ts))
        # 执行者自己写返工不算（owner != boss），owner==boss 时自己写算
        t_self = dict(t, owner="w", notes=["2026-12-30 11:00:00 w: 返工：我自己"])
        self.assertTrue(needs(t_self, since=1000, parse_ts=ts))
        t_boss = dict(t, owner="boss1", notes=["2026-12-30 11:00:00 boss1: 返工：自己改"])
        self.assertFalse(needs(t_boss, since=1000, parse_ts=ts))
        # 英文 REWORK 两种形式
        for body in ("boss1: REWORK: fix", "boss1: boss1 REWORK：fix"):
            self.assertFalse(needs(dict(t, notes=[f"2026-12-30 11:00:00 {body}"]),
                                   since=1000, parse_ts=ts))


class FreezeAndStaleTest(unittest.TestCase):
    def test_freeze_legacy_acceptance_exact_fields_and_boundaries(self):
        # 已有 reviews 字段直接不动
        t0 = {"owner": "w", "reviews": []}
        HT.freeze_legacy_acceptance(t0, current_boss_fn=lambda: "boss1",
                                    boss_since_fn=lambda: 100, now_fn=lambda: 999,
                                    stamp_fn=lambda: "STAMP")
        self.assertEqual(t0, {"owner": "w", "reviews": []})
        # 旧任务未验收：冻结 legacy 并切到结构化空列表
        t = {"owner": "w", "status": "完成", "done_ts": "2026-12-30 10:00:00"}
        ts = lambda s: 1000 if s == "2026-12-30 10:00:00" else 0
        HT.freeze_legacy_acceptance(
            t, current_boss_fn=lambda: "boss1", boss_since_fn=lambda: 500,
            now_fn=lambda: 999999, stamp_fn=lambda: "2026-12-30 12:00:00",
            parse_ts=ts, project_key_fn=lambda: "p1", chief_fn=lambda: "chief1",
            user="我", terminal="终端")
        self.assertEqual(t["reviews"], [])
        self.assertEqual(t["legacy"], {
            "round": 1, "accepted": False, "needs_accept": True,
            "frozen_ts": "2026-12-30 12:00:00"})
        # 旧任务备注已验收：accepted=true -> needs_accept=false
        t2 = {"owner": "w", "status": "完成", "delivery_round": 2,
              "notes": ["2026-12-30 10:00:00 boss1: 验收通过"]}
        HT.freeze_legacy_acceptance(
            t2, current_boss_fn=lambda: "boss1", boss_since_fn=lambda: 500,
            now_fn=lambda: 999999, stamp_fn=lambda: "S", parse_ts=ts,
            project_key_fn=lambda: "p1", chief_fn=lambda: "chief1")
        self.assertEqual(t2["legacy"], {"round": 2, "accepted": True,
                                        "needs_accept": False, "frozen_ts": "S"})
        # boss_since 缺失/异常/非法时回退 now - ACCEPT_FALLBACK_SEC
        for bad_fn in (lambda: None, lambda: 0,
                       lambda: (_ for _ in ()).throw(RuntimeError("x")),
                       lambda: "not-a-number"):
            t3 = {"owner": "w", "status": "完成", "done_ts": "2026-12-30 10:00:00"}
            HT.freeze_legacy_acceptance(
                t3, current_boss_fn=lambda: "boss1", boss_since_fn=bad_fn,
                now_fn=lambda: 10 * 86400, stamp_fn=lambda: "S",
                parse_ts=lambda s: 8 * 86400 if s == "2026-12-30 10:00:00" else 0,
                project_key_fn=lambda: "p1", chief_fn=lambda: "chief1")
            # since = 10d - 3d = 7d；done 8d >= since -> 需要验收
            self.assertTrue(t3["legacy"]["needs_accept"])
        # 未完成旧任务：needs_accept 恒 False
        t4 = {"owner": "w", "status": "进行中"}
        HT.freeze_legacy_acceptance(t4, current_boss_fn=lambda: "boss1",
                                    boss_since_fn=lambda: 1, now_fn=lambda: 2,
                                    stamp_fn=lambda: "S", parse_ts=ts,
                                    project_key_fn=lambda: "p1", chief_fn=lambda: "c")
        self.assertEqual(t4["legacy"]["accepted"], False)
        self.assertEqual(t4["legacy"]["needs_accept"], False)

    def test_stale_exact_boundary_and_sources(self):
        ts = lambda s: {"2026-12-30 10:00:00": 1000,
                        "2026-12-30 09:00:00": 500}.get(str(s)[:19], 0)
        self.assertFalse(HT.stale({"status": "完成"}, 30, 9999, parse_ts=ts))
        self.assertFalse(HT.stale({"status": "进行中"}, 30, 9999, parse_ts=ts))
        t = {"status": "进行中", "notes": ["2026-12-30 10:00:00 a: x"]}
        # 3000 - 1000 == 30*60，严格大于才算 stale
        self.assertFalse(HT.stale(t, 30, 2800, parse_ts=ts))
        self.assertTrue(HT.stale(t, 30, 2801, parse_ts=ts))
        # 无有效 notes 时回退 created
        t2 = {"status": "进行中", "created": "2026-12-30 09:00:00",
              "notes": ["bad", "2026-12-30 10:00:00 old"]}
        self.assertFalse(HT.stale(t2, 30, 2800, parse_ts=ts))
        self.assertTrue(HT.stale(t2, 30, 2801, parse_ts=ts))
        self.assertFalse(HT.stale({"status": "进行中", "notes": []}, 30, 999999, parse_ts=ts))


class PurityAndHubIntegrationTest(unittest.TestCase):
    def test_hubtask_is_pure_no_io_locks_subprocess_or_paths(self):
        src = (util.ROOT / "hubtask.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        imports = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imports.update(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                imports.add(node.module or "")
        self.assertTrue(imports <= {"__future__", "re", "time"}, imports)
        for forbidden in ("hub", "ui", "subprocess", "fcntl", "threading", "os", "pathlib"):
            self.assertNotIn(forbidden, imports)
        for token in ("open(", "subprocess.", "fcntl.", "Path(", "__file__", "os."):
            self.assertNotIn(token, src)
        for attr in ("open", "os", "subprocess", "fcntl", "Path"):
            self.assertFalse(hasattr(HT, attr), attr)

    def test_hub_wrappers_match_hubtask_equivalently(self):
        old = dict(os.environ)
        tmp, env = util.isolated_env()
        os.environ.update({k: str(v) for k, v in env.items()})
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                h = util.load_hub(env)
                h.PROJECT = "p1"
                h.MULTI = False
                sample = {"owner": "w", "delivery_round": 2, "status": "完成",
                          "done_ts": "2026-12-30 10:00:00", "reviews": [
                              {"round": 2, "reviewer": "boss1", "verdict": "accept",
                               "reviewer_project": "p1"}]}
                self.assertEqual(h._task_round(sample), HT.task_round(sample))
                self.assertEqual(h._delivered_round(sample), HT.delivered_round(sample))
                self.assertEqual(h._latest_review(sample), HT.latest_review(sample))
                self.assertEqual(h._max_review_round(sample), HT.max_review_round(sample))
                self.assertEqual(h._reviewer_allowed(
                    {"owner": "w"}, "boss1", boss="boss1",
                    caller_project="p1", task_project="p1"),
                    HT.reviewer_allowed({"owner": "w"}, "boss1", boss="boss1",
                                        caller_project="p1", task_project="p1"))
                self.assertTrue(h._accepted(sample, "boss1", "p1"))
                self.assertFalse(h._needs_accept(sample, "boss1", 0, "p1"))
                self.assertEqual(h._current_project_key(), "p1")
        finally:
            os.environ.clear()
            os.environ.update(old)
            util.safe_rmtree(tmp)


if __name__ == "__main__":
    unittest.main()
