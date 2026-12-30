"""v2.1 B6：任务依赖与自动编排核心模块 hubdeps.py 测试。"""
import json
import tempfile
import unittest
from pathlib import Path

import util

HD = util.load_module(util.ROOT / "hubdeps.py")


def make_task(tid, deps=None, assignee="worker", reviewer="qa", max_retries=None):
    t = {"id": tid, "title": f"task-{tid}"}
    if deps is not None:
        t["depends_on"] = list(deps)
    if assignee is not None:
        t["assignee"] = assignee
    if reviewer is not None:
        t["reviewer"] = reviewer
    if max_retries is not None:
        t["max_retries"] = max_retries
    return t


def accepted(task, reviewer=None):
    """直接写入一条当前轮次结构化 accept 记录（用于 ready 依赖测试）。"""
    rv = reviewer if reviewer is not None else (task.get("reviewer") or "qa")
    rnd = HD.current_round(task)
    task.setdefault("reviews", []).append(
        {"round": rnd, "gen": rnd, "reviewer": rv, "verdict": "accept",
         "reason": "ok", "ts": "2026-12-30 10:00:00"})
    return task


class DependencyGraphTest(unittest.TestCase):
    def test_linear_and_diamond_topological_order_and_ready(self):
        a = make_task("a")
        b = make_task("b", ["a"])
        c = make_task("c", ["a"])
        d = make_task("d", ["b", "c"])
        tasks = [a, b, c, d]
        deps = HD.validate_dependencies(tasks)
        self.assertEqual(deps["a"], [])
        self.assertEqual(deps["d"], ["b", "c"])
        order = HD.topological_order(tasks)
        self.assertLess(order.index("a"), order.index("b"))
        self.assertLess(order.index("a"), order.index("c"))
        self.assertLess(order.index("b"), order.index("d"))
        self.assertLess(order.index("c"), order.index("d"))
        self.assertEqual([t["id"] for t in HD.ready_tasks(tasks)], ["a"])
        accepted(a)
        self.assertEqual([t["id"] for t in HD.ready_tasks(tasks)], ["b", "c"])
        accepted(b)
        self.assertEqual([t["id"] for t in HD.ready_tasks(tasks)], ["c"])
        accepted(c)
        self.assertEqual([t["id"] for t in HD.ready_tasks(tasks)], ["d"])
        accepted(d)
        # accepted 的任务自身不再可派发
        self.assertEqual(HD.ready_tasks(tasks), [])
        self.assertEqual(HD.ready_task_ids(tasks), [])

    def test_self_dependency_rejected_with_path(self):
        t = make_task("a", ["a"])
        with self.assertRaises(HD.DependencyCycleError) as cm:
            HD.validate_dependencies([t])
        e = cm.exception
        self.assertEqual(e.path, ["a", "a"])
        self.assertTrue(e.self_dependency)
        self.assertIn("self dependency", str(e))
        self.assertIn("a -> a", str(e))

    def test_cycles_two_long_and_leading_node_path_reported(self):
        a = make_task("a", ["b"])
        b = make_task("b", ["a"])
        with self.assertRaises(HD.DependencyCycleError) as cm:
            HD.validate_dependencies([a, b])
        self.assertEqual(cm.exception.path, ["a", "b", "a"])
        self.assertIn("a -> b -> a", str(cm.exception))

        x = make_task("x", ["a"])
        a = make_task("a", ["b"])
        b = make_task("b", ["c"])
        c = make_task("c", ["a"])
        with self.assertRaises(HD.DependencyCycleError) as cm:
            HD.topological_order([x, a, b, c])
        self.assertEqual(cm.exception.path, ["a", "b", "c", "a"])
        self.assertNotIn("x", cm.exception.path)
        self.assertIn("a -> b -> c -> a", str(cm.exception))

        four = [make_task("1", ["2"]), make_task("2", ["3"]),
                make_task("3", ["4"]), make_task("4", ["1"])]
        with self.assertRaises(HD.DependencyCycleError) as cm:
            HD.validate_dependencies(four)
        self.assertEqual(len(cm.exception.path), 5)
        self.assertEqual(cm.exception.path[0], cm.exception.path[-1])

    def test_long_chain_and_long_cycle_without_recursion_limit(self):
        n = 1200
        chain = [make_task("n0")]
        for i in range(1, n):
            chain.append(make_task(f"n{i}", [f"n{i - 1}"]))
        deps = HD.validate_dependencies(chain)
        self.assertEqual(deps[f"n{n - 1}"], [f"n{n - 2}"])
        order = HD.topological_order(chain)
        self.assertEqual(order[0], "n0")
        self.assertEqual(order[-1], f"n{n - 1}")
        # 闭合成长环：环路径必须完整报出而不是递归溢出
        cyclic = list(chain)
        cyclic[0] = make_task("n0", [f"n{n - 1}"])
        with self.assertRaises(HD.DependencyCycleError) as cm:
            HD.validate_dependencies(cyclic)
        self.assertEqual(len(cm.exception.path), n + 1)
        self.assertEqual(cm.exception.path[0], "n0")
        self.assertEqual(cm.exception.path[-1], "n0")
        self.assertEqual(cm.exception.path[1], f"n{n - 1}")

    def test_unknown_dependency_duplicate_id_and_bad_deps(self):
        with self.assertRaises(HD.DepsError):
            HD.validate_dependencies([make_task("a", ["missing"])])
        with self.assertRaises(HD.DepsError):
            HD.validate_dependencies([make_task("a"), make_task("a")])
        with self.assertRaises(HD.DepsError):
            HD.validate_dependencies([make_task("a", {"b": 1})])
        with self.assertRaises(HD.DepsError):
            HD.validate_dependencies([make_task("a", [True])])
        with self.assertRaises(HD.DepsError):
            HD.validate_dependencies([{"id": ""}])
        # 单值依赖与 deps 别名支持且去重
        t = make_task("b")
        t["deps"] = "a"
        a = make_task("a")
        self.assertEqual(HD.validate_dependencies([a, t]), {"a": [], "b": ["a"]})
        dup = make_task("c", ["a", "a"])
        self.assertEqual(HD.validate_dependencies([a, dup])["c"], ["a"])

    def test_ready_respects_dependency_rework_and_partial_acceptance(self):
        a = make_task("a")
        b = make_task("b", ["a"])
        c = make_task("c")  # 独立任务始终可派发
        tasks = [a, b, c]
        self.assertEqual([t["id"] for t in HD.ready_tasks(tasks)], ["a", "c"])
        # a 验收后又被返工：b 必须重新阻塞
        accepted(a)
        self.assertEqual([t["id"] for t in HD.ready_tasks(tasks)], ["b", "c"])
        a["reviews"].append({"round": 1, "gen": 1, "reviewer": "qa", "verdict": "rework",
                             "reason": "fix", "ts": "2026-12-30 11:00:00"})
        self.assertFalse(HD.task_accepted(a))
        # 返工任务自身重新可派发，但下游 b 仍被阻塞
        self.assertEqual([t["id"] for t in HD.ready_tasks(tasks)], ["a", "c"])
        # 返工后新交付进入第 2 轮，旧轮 accept 恢复也无用
        a["delivery_round"] = 2
        a["reviews"].append({"round": 1, "gen": 1, "reviewer": "qa", "verdict": "accept",
                             "reason": "old", "ts": "2026-12-30 11:30:00"})
        self.assertFalse(HD.task_accepted(a))
        self.assertEqual([t["id"] for t in HD.ready_tasks(tasks)], ["a", "c"])
        accepted(a)
        self.assertTrue(HD.task_accepted(a))
        self.assertEqual([t["id"] for t in HD.ready_tasks(tasks)], ["b", "c"])


class AcceptanceAndRolesTest(unittest.TestCase):
    def test_ready_requires_structured_acceptance_not_notes_or_booleans(self):
        a = make_task("a")
        b = make_task("b", ["a"])
        a["notes"] = ["2026-12-30 10:00:00 boss: 验收通过",
                      "2026-12-30 10:01:00 boss: ACCEPTED"]
        a["accepted"] = True
        a["legacy"] = {"round": 1, "accepted": True}
        a["delivery_round"] = 1
        self.assertFalse(HD.task_accepted(a))
        self.assertEqual([t["id"] for t in HD.ready_tasks([a, b])], ["a"])
        # 空 reviews / 非本轮 / 自审 / 配置验收者不符都不算
        for bad in (
            [{"round": 1, "reviewer": "worker", "verdict": "accept"}],
            [{"round": 1, "reviewer": "other", "verdict": "accept"}],
            [{"round": 1, "reviewer": "", "verdict": "accept"}],
            [{"round": 1, "reviewer": "qa", "verdict": "rework"}],
            [{"round": 2, "reviewer": "qa", "verdict": "accept"}],
        ):
            a["reviews"] = list(bad)
            self.assertFalse(HD.task_accepted(a), bad)
            self.assertEqual([t["id"] for t in HD.ready_tasks([a, b])], ["a"])
        a["reviews"] = [{"round": 1, "gen": 1, "reviewer": "qa", "verdict": "accept"}]
        self.assertTrue(HD.task_accepted(a))
        self.assertEqual([t["id"] for t in HD.ready_tasks([a, b])], ["b"])

    def test_explicit_delivery_round_strict_positive_int(self):
        # 显式 delivery_round 非法必须直接拒绝，不能回退到 reviews 或截断成 1
        for bad in (0, -1, 1.5, 1.9, True, False, "2", None):
            t = make_task("a")
            t["delivery_round"] = bad
            with self.assertRaises(HD.DepsError):
                HD.current_round(t)
            with self.assertRaises(HD.DepsError):
                HD.latest_review(t)
            with self.assertRaises(HD.DepsError):
                HD.task_accepted(t)
            with self.assertRaises(HD.DepsError):
                HD.ready_tasks([t])
        # 合法的显式轮次按原值生效，不截断也不串轮
        t = make_task("b")
        t["delivery_round"] = 2
        t["reviews"] = [{"round": 1, "reviewer": "qa", "verdict": "accept"}]
        self.assertEqual(HD.current_round(t), 2)
        self.assertIsNone(HD.latest_review(t))
        self.assertFalse(HD.task_accepted(t))
        t["reviews"].append({"round": 2, "reviewer": "qa", "verdict": "accept"})
        self.assertTrue(HD.task_accepted(t))
        # 其余显式轮次字段同样严格
        for key in ("round", "snapshot_gen"):
            bad_task = make_task("c")
            bad_task[key] = 1.5
            with self.assertRaises(HD.DepsError):
                HD.current_round(bad_task)

    def test_owner_compat_and_executor_separation(self):
        t = {"id": "a", "owner": "worker", "reviewer": "qa"}
        self.assertEqual(HD.executor_of(t), "worker")
        self.assertFalse(HD.task_accepted(dict(t, reviews=[
            {"round": 1, "reviewer": "worker", "verdict": "accept"}])))
        self.assertTrue(HD.task_accepted(dict(t, reviews=[
            {"round": 1, "reviewer": "qa", "verdict": "accept"}])))
        # reviewer 等于 owner 也是自审
        self.assertFalse(HD.task_accepted({"id": "a", "owner": "qa", "assignee": "worker",
                                           "reviews": [{"round": 1, "reviewer": "qa",
                                                        "verdict": "accept"}]}))
        with self.assertRaises(HD.DepsError):
            HD.validate_roles({"id": "a", "owner": "qa", "assignee": "qa", "reviewer": "qa"})

    def test_set_roles_and_dispatch_strict_separation(self):
        t = make_task("t", assignee=None, reviewer=None)
        with self.assertRaises(HD.DepsError):
            HD.set_roles(t, "a", "a")
        with self.assertRaises(HD.DepsError):
            HD.set_roles(t, "", "qa")
        with self.assertRaises(HD.DepsError):
            HD.set_roles(t, "worker", "")
        HD.set_roles(t, "worker", "qa")
        self.assertEqual(HD.validate_roles(t), ("worker", "qa"))
        # 等角色任务 dispatch 报错；且同批其他任务不能被半派发
        good = make_task("good")
        bad = make_task("bad")
        bad["assignee"] = "same"
        bad["reviewer"] = "same"  # 与 assignee 相同
        with self.assertRaises(HD.DepsError):
            HD.dispatch_ready([good, bad])
        self.assertNotIn("dispatch_key", good)
        self.assertNotIn("generation", good)
        self.assertEqual(good.get("dispatch_state"), None)
        # 缺 reviewer 也拒绝
        missing = make_task("m", reviewer=None)
        with self.assertRaises(HD.DepsError):
            HD.dispatch_ready([missing])
        # active dispatch 时不能改角色
        HD.dispatch_ready([t])
        with self.assertRaises(HD.DepsError):
            HD.set_roles(t, "other", "qa2")

    def test_review_rejects_invalid_explicit_round_and_empty_executor(self):
        # 显式非法 round/gen 直接拒绝，绝不回退到 1 被当成第 1 轮 accept
        for bad in (0, -1, True, 1.5, "1", None):
            t = make_task("a")
            t["reviews"] = [{"round": bad, "reviewer": "qa", "verdict": "accept"}]
            with self.assertRaises(HD.DepsError):
                HD.task_accepted(t)
            with self.assertRaises(HD.DepsError):
                HD.latest_review(t)
            with self.assertRaises(HD.DepsError):
                HD.current_round(t)
        t = make_task("a")
        t["reviews"] = [{"round": 1, "gen": 0, "reviewer": "qa", "verdict": "accept"}]
        with self.assertRaises(HD.DepsError):
            HD.task_accepted(t)
        # 执行者为空时绝不能通过分离检查
        no_exec = {"id": "x", "reviewer": "qa",
                   "reviews": [{"round": 1, "reviewer": "qa", "verdict": "accept"}]}
        self.assertFalse(HD.task_accepted(no_exec))
        with self.assertRaises(HD.DepsError):
            HD.validate_roles(no_exec)
        # record_review 显式 round=0 或缺失同样直接拒绝
        t2 = make_task("t2")
        rec = HD.dispatch_ready([t2])[0]
        HD.submit_delivery(t2, rec["dispatch_key"], rec["generation"])
        for kw in ({"round": 0}, {"round": -1}, {"round": True}, {}, {"expected_round": 0}):
            with self.assertRaises(HD.DepsError):
                HD.record_review(t2, "qa", "accept", **kw)
        self.assertIsNone(t2.get("reviews"))

    def test_record_review_requires_delivery_and_separation(self):
        t = make_task("t", assignee="worker", reviewer="qa")
        # 未交付不能验收
        with self.assertRaises(HD.DepsError):
            HD.record_review(t, "qa", "accept")
        recs = HD.dispatch_ready([t])
        self.assertEqual(len(recs), 1)
        key, gen = recs[0]["dispatch_key"], recs[0]["generation"]
        # 未交付不能验收
        with self.assertRaises(HD.DepsError):
            HD.record_review(t, "qa", "accept")
        HD.submit_delivery(t, key, gen)
        self.assertEqual(t["delivery_round"], 1)
        with self.assertRaises(HD.DepsError):
            HD.record_review(t, "qa", "accept")  # 必须绑定预期 round
        with self.assertRaises(HD.DepsError):
            HD.record_review(t, "worker", "accept", round=1)  # 执行者自审
        with self.assertRaises(HD.DepsError):
            HD.record_review(t, "other", "accept", round=1)   # 与配置验收者不符
        with self.assertRaises(HD.DepsError):
            HD.record_review(t, "qa", "maybe", round=1)
        self.assertEqual(t.get("reviews"), None)
        self.assertFalse(HD.task_accepted(t))
        rec = HD.record_review(t, "qa", "accept", reason="tests pass", round=1)
        self.assertEqual((rec["round"], rec["gen"], rec["reviewer"], rec["verdict"],
                          rec["reason"]), (1, 1, "qa", "accept", "tests pass"))
        self.assertTrue(HD.task_accepted(t))
        self.assertEqual(t["dispatch_state"], "accepted")
        with self.assertRaises(HD.DepsError):
            HD.submit_delivery(t, key, gen)
        self.assertEqual(HD.ready_tasks([t]), [])


class DispatchRetryTest(unittest.TestCase):
    def test_dispatch_idempotent_and_persisted_restart(self):
        t = make_task("t")
        r1 = HD.dispatch_ready([t], now="2026-12-30 12:00:00")
        self.assertEqual(len(r1), 1)
        rec = r1[0]
        self.assertEqual((rec["task_id"], rec["generation"], rec["assignee"], rec["reviewer"]),
                         ("t", 1, "worker", "qa"))
        key1 = rec["dispatch_key"]
        self.assertTrue(key1.startswith("dsp-t-g1-"))
        # 重复调用不重复派单
        self.assertEqual(HD.dispatch_ready([t]), [])
        self.assertEqual((t["dispatch_key"], t["generation"], t["dispatch_state"]),
                         (key1, 1, "dispatched"))
        self.assertEqual(len(t["dispatch_history"]), 1)
        # 过期 ack 拒绝
        with self.assertRaises(HD.DepsError):
            HD.ack_dispatch(t, "wrong", 1)
        with self.assertRaises(HD.DepsError):
            HD.ack_dispatch(t, key1, 2)
        HD.ack_dispatch(t, key1, 1)
        self.assertEqual(t["dispatch_state"], "running")
        self.assertEqual(HD.dispatch_ready([t]), [])
        # 重启：JSON 落盘再读回，不重复派单、key/generation 不变
        tmp = Path(tempfile.mkdtemp(prefix="agenthub-deps-"))
        try:
            path = tmp / "tasks.json"
            HD.save_tasks_atomic(path, [t])
            loaded = HD.load_tasks(path)
            self.assertEqual(json.dumps(loaded, ensure_ascii=False),
                             json.dumps([t], ensure_ascii=False))
            self.assertEqual(HD.dispatch_ready(loaded), [])
            self.assertEqual((loaded[0]["dispatch_key"], loaded[0]["generation"]), (key1, 1))
            recovered = HD.recover_dispatches(loaded)
            self.assertEqual(len(recovered), 1)
            self.assertEqual((recovered[0]["dispatch_key"], recovered[0]["generation"],
                              recovered[0]["state"]), (key1, 1, "running"))
            # 损坏 key/generation 一律 fail-closed
            loaded[0]["dispatch_key"] = "dsp-t-g1-deadbeef"
            with self.assertRaises(HD.DepsError):
                HD.dispatch_ready(loaded)
            with self.assertRaises(HD.DepsError):
                HD.recover_dispatches(loaded)
        finally:
            util.safe_rmtree(tmp)

    def test_dispatch_state_history_generation_consistency_fail_closed(self):
        t = make_task("t")
        HD.dispatch_ready([t])
        self.assertEqual(t["generation"], 1)
        # 仅丢失 dispatch_state、历史已有 dispatched：必须 fail-closed，绝不重派 g2
        lost = json.loads(json.dumps(t))
        del lost["dispatch_state"]
        for fn in (HD.dispatch_ready, HD.recover_dispatches, HD.ready_tasks):
            with self.assertRaises(HD.DepsError):
                fn([lost])
        self.assertEqual(lost["generation"], 1)
        self.assertEqual(len(lost["dispatch_history"]), 1)
        # 显式 state 与最新 history status 不一致也拒绝
        for state in ("pending", "running", "review", "accepted", "needs_human"):
            bad = json.loads(json.dumps(t))
            bad["dispatch_state"] = state
            with self.assertRaises(HD.DepsError):
                HD.validate_dispatch_state([bad])
            with self.assertRaises(HD.DepsError):
                HD.dispatch_ready([bad])
            self.assertEqual(bad["generation"], 1)
        # generation/key 与历史最新记录不一致也拒绝
        bad = json.loads(json.dumps(t))
        bad["generation"] = 2
        bad["dispatch_key"] = HD._dispatch_key_for("t", 2)
        with self.assertRaises(HD.DepsError):
            HD.validate_dispatch_state([bad])
        # 正常流转的状态与历史保持一致时可通过
        t2 = make_task("t2")
        rec = HD.dispatch_ready([t2])[0]
        HD.ack_dispatch(t2, rec["dispatch_key"], rec["generation"])
        HD.validate_dispatch_state([t2])
        HD.submit_delivery(t2, rec["dispatch_key"], rec["generation"])
        HD.validate_dispatch_state([t2])
        HD.record_review(t2, "qa", "accept", round=1)
        HD.validate_dispatch_state([t2])

    def test_dispatch_only_ready_tasks_and_accept_unblocks_downstream(self):
        a = make_task("a")
        b = make_task("b", ["a"])
        r = HD.dispatch_ready([a, b])
        self.assertEqual([x["task_id"] for x in r], ["a"])
        self.assertNotIn("dispatch_key", b)
        key = r[0]["dispatch_key"]
        HD.ack_dispatch(a, key, r[0]["generation"])
        HD.submit_delivery(a, key, r[0]["generation"])
        HD.record_review(a, "qa", "accept", round=1)
        r2 = HD.dispatch_ready([a, b])
        self.assertEqual([x["task_id"] for x in r2], ["b"])
        self.assertEqual(r2[0]["generation"], 1)
        # a 不会再被重复派发
        self.assertEqual(a["generation"], 1)
        self.assertEqual(HD.ready_tasks([a, b]), [])
        rec = HD.recover_dispatches([a, b])
        self.assertEqual([x["task_id"] for x in rec], ["b"])

    def test_ack_and_failure_require_current_dispatch_callback_manual_independent(self):
        t = make_task("t", max_retries=2)
        rec = HD.dispatch_ready([t])[0]
        key, gen = rec["dispatch_key"], rec["generation"]
        # ack_dispatch 必须带当前 dispatch_key + generation
        for args in ((), (key,), (None, gen), (key, None), (key, str(gen)),
                     (key, True), ("wrong", gen), (key, gen + 1)):
            with self.assertRaises(HD.DepsError):
                HD.ack_dispatch(t, *args)
        self.assertEqual((t["dispatch_state"], t["dispatch_key"], t["generation"]),
                         ("dispatched", key, gen))
        HD.ack_dispatch(t, key, gen)
        self.assertEqual(t["dispatch_state"], "running")
        # record_failure 同样必须带当前 dispatch_key + generation，失败不得改状态
        before = json.dumps(t, ensure_ascii=False)
        for args in ((), (key,), (None, gen), (key, None), (key, str(gen)),
                     (key, True), ("wrong", gen), (key, gen + 1)):
            with self.assertRaises(HD.DepsError):
                HD.record_failure(t, "x", *args)
        self.assertEqual(json.dumps(t, ensure_ascii=False), before)
        f = HD.record_failure(t, "boom", key, gen)
        self.assertEqual((f["action"], t["retry_count"], t["failure_count"]), ("retry", 1, 1))
        # 人工操作 independent：mark_needs_human 不需要 dispatch 回调参数
        t2 = make_task("t2")
        HD.dispatch_ready([t2])
        HD.mark_needs_human(t2, "manual stop")
        self.assertEqual((t2["dispatch_state"], t2["needs_human"], t2["human_exit_reason"]),
                         ("needs_human", True, "manual stop"))
        t3 = make_task("t3")
        HD.mark_needs_human(t3, "manual pending")
        self.assertEqual((t3["dispatch_state"], t3["needs_human"]), ("needs_human", True))

    def test_submit_delivery_requires_current_dispatch_and_review_binds_round(self):
        t = make_task("t")
        rec = HD.dispatch_ready([t])[0]
        key, gen = rec["dispatch_key"], rec["generation"]
        # 自动回调 submit_delivery 必带当前 dispatch_key/generation
        for args in ((), (key,), (None, gen), (key, None)):
            with self.assertRaises(HD.DepsError):
                HD.submit_delivery(t, *args)
        with self.assertRaises(HD.DepsError):
            HD.submit_delivery(t, "wrong", gen)
        with self.assertRaises(HD.DepsError):
            HD.submit_delivery(t, key, gen + 1)
        with self.assertRaises(HD.DepsError):
            HD.submit_delivery(t, key, str(gen))
        self.assertEqual(t["dispatch_state"], "dispatched")
        HD.submit_delivery(t, key, gen)
        self.assertEqual((t["dispatch_state"], t["delivery_round"]), ("review", 1))
        # 第 1 轮验收后返工，重新派发到第 2 轮；迟到的第 1 轮 accept 必须拒绝，
        # 不能悄悄记成第 2 轮 accept
        HD.record_review(t, "qa", "rework", reason="fix", round=1)
        rec2 = HD.dispatch_ready([t])[0]
        self.assertEqual(rec2["generation"], 2)
        HD.submit_delivery(t, rec2["dispatch_key"], rec2["generation"])
        self.assertEqual((t["delivery_round"], t["dispatch_state"]), (2, "review"))
        for kw in ({"round": 1}, {"expected_round": 1}):
            with self.assertRaises(HD.DepsError):
                HD.record_review(t, "qa", "accept", **kw)
        self.assertEqual(len(t["reviews"]), 1)
        self.assertEqual(t["reviews"][0]["verdict"], "rework")
        self.assertFalse(HD.task_accepted(t))
        HD.record_review(t, "qa", "accept", reason="ok", expected_round=2)
        self.assertEqual(t["reviews"][-1]["round"], 2)
        self.assertTrue(HD.task_accepted(t))

    def test_retry_limit_manual_exit_and_stale_callbacks(self):
        t = make_task("t", max_retries=2)
        rec = HD.dispatch_ready([t])[0]
        key1, gen1 = rec["dispatch_key"], rec["generation"]
        # 过期/错误回调拒绝
        with self.assertRaises(HD.DepsError):
            HD.record_failure(t, "x", dispatch_key="bad", generation=gen1)
        with self.assertRaises(HD.DepsError):
            HD.record_failure(t, "x", dispatch_key=key1, generation=gen1 + 1)
        f1 = HD.record_failure(t, "fail1", dispatch_key=key1, generation=gen1)
        self.assertEqual((f1["action"], f1["retry_count"], f1["max_retries"],
                          f1["failure_count"]), ("retry", 1, 2, 1))
        self.assertEqual((t["dispatch_state"], t["needs_human"], t["retry_count"]),
                         ("pending", False, 1))
        self.assertFalse(HD.task_accepted(t))
        self.assertEqual([x["id"] for x in HD.ready_tasks([t])], ["t"])
        # 重试派发：generation/key 必须更新；旧 key 回调拒绝
        rec2 = HD.dispatch_ready([t])[0]
        key2, gen2 = rec2["dispatch_key"], rec2["generation"]
        self.assertEqual((gen2, key2 != key1), (2, True))
        with self.assertRaises(HD.DepsError):
            HD.ack_dispatch(t, key1, gen1)
        with self.assertRaises(HD.DepsError):
            HD.record_failure(t, "stale", dispatch_key=key1, generation=gen1)
        f2 = HD.record_failure(t, "fail2", dispatch_key=key2, generation=gen2)
        self.assertEqual((f2["action"], f2["retry_count"]), ("retry", 2))
        rec3 = HD.dispatch_ready([t])[0]
        key3, gen3 = rec3["dispatch_key"], rec3["generation"]
        self.assertEqual(gen3, 3)
        f3 = HD.record_failure(t, "fail3", dispatch_key=key3, generation=gen3)
        self.assertEqual(f3["action"], "needs_human")
        self.assertEqual(f3["reason"], "retries_exhausted")
        self.assertEqual((t["dispatch_state"], t["needs_human"], t["human_exit_reason"],
                          t["failure_count"]), ("needs_human", True, "retries_exhausted", 3))
        # 达到上限后不再可派发/重试
        self.assertEqual(HD.ready_tasks([t]), [])
        self.assertEqual(HD.dispatch_ready([t]), [])
        self.assertEqual(t["generation"], 3)
        with self.assertRaises(HD.DepsError):
            HD.record_failure(t, "late", dispatch_key=key3, generation=gen3)
        self.assertEqual(HD.recover_dispatches([t]), [])
        self.assertEqual([h["generation"] for h in t["dispatch_history"]], [1, 2, 3])

    def test_retry_limit_zero(self):
        t = make_task("t")
        rec = HD.dispatch_ready([t])[0]
        f = HD.record_failure(t, "boom", rec["dispatch_key"], rec["generation"])
        self.assertEqual((f["action"], f["max_retries"], f["retry_count"]),
                         ("needs_human", 0, 0))
        self.assertTrue(t["needs_human"])
        self.assertEqual(HD.ready_tasks([t]), [])
        self.assertEqual(HD.dispatch_ready([t]), [])

    def test_restart_pending_retry_does_not_duplicate(self):
        t = make_task("t", max_retries=1)
        rec = HD.dispatch_ready([t])[0]
        HD.record_failure(t, "first", rec["dispatch_key"], rec["generation"])
        tmp = Path(tempfile.mkdtemp(prefix="agenthub-deps-"))
        try:
            path = tmp / "tasks.json"
            HD.save_tasks_atomic(path, [t])
            loaded = HD.load_tasks(path)
            self.assertEqual(loaded[0]["dispatch_state"], "pending")
            self.assertEqual(HD.ready_task_ids(loaded), ["t"])
            r2 = HD.dispatch_ready(loaded)
            self.assertEqual(len(r2), 1)
            self.assertEqual(r2[0]["generation"], 2)
            self.assertNotEqual(r2[0]["dispatch_key"], rec["dispatch_key"])
            # 再次重启/重复调用不重复派单
            HD.save_tasks_atomic(path, loaded)
            loaded2 = HD.load_tasks(path)
            self.assertEqual(HD.dispatch_ready(loaded2), [])
            self.assertEqual((loaded2[0]["generation"], loaded2[0]["dispatch_state"]), (2, "dispatched"))
            f = HD.record_failure(loaded2[0], "second", r2[0]["dispatch_key"], 2)
            self.assertEqual(f["action"], "needs_human")
            self.assertEqual(loaded2[0]["dispatch_history"][0]["status"], "failed_retry")
            self.assertEqual(loaded2[0]["dispatch_history"][1]["status"], "needs_human")
        finally:
            util.safe_rmtree(tmp)

    def test_manual_needs_human_and_ack_states(self):
        t = make_task("t")
        rec = HD.dispatch_ready([t])[0]
        key, gen = rec["dispatch_key"], rec["generation"]
        HD.ack_dispatch(t, key, gen)
        with self.assertRaises(HD.DepsError):
            HD.ack_dispatch(t, key, gen)  # 已 running 不能重复 ack
        with self.assertRaises(HD.DepsError):
            HD.mark_needs_human(t, "manual stop", dispatch_key="wrong", generation=gen)
        HD.mark_needs_human(t, "manual stop", dispatch_key=key, generation=gen)
        self.assertEqual((t["dispatch_state"], t["needs_human"], t["human_exit_reason"]),
                         ("needs_human", True, "manual stop"))
        self.assertEqual(HD.ready_tasks([t]), [])
        self.assertEqual(HD.dispatch_ready([t]), [])
        with self.assertRaises(HD.DepsError):
            HD.record_failure(t, "late", dispatch_key=key, generation=gen)
        # 已验收的终态不能再转人工
        done = make_task("d")
        accepted(done)
        done["dispatch_state"] = "accepted"
        with self.assertRaises(HD.DepsError):
            HD.mark_needs_human(done, "x")

    def test_rework_creates_next_round_and_generation(self):
        t = make_task("t")
        rec1 = HD.dispatch_ready([t])[0]
        k1, g1 = rec1["dispatch_key"], rec1["generation"]
        HD.submit_delivery(t, k1, g1)
        self.assertEqual((t["delivery_round"], t["dispatch_state"]), (1, "review"))
        HD.record_review(t, "qa", "rework", reason="修一下", round=1)
        self.assertEqual((t["dispatch_state"], t["rework_reason"]), ("rework", "修一下"))
        self.assertFalse(HD.task_accepted(t))
        self.assertEqual([x["id"] for x in HD.ready_tasks([t])], ["t"])
        rec2 = HD.dispatch_ready([t])[0]
        k2, g2 = rec2["dispatch_key"], rec2["generation"]
        self.assertEqual((g2, k2 != k1), (2, True))
        # 返工后旧 dispatch 回调拒绝
        with self.assertRaises(HD.DepsError):
            HD.submit_delivery(t, k1, g1)
        HD.submit_delivery(t, k2, g2)
        self.assertEqual((t["delivery_round"], t["dispatch_state"]), (2, "review"))
        # 第 1 轮补 accept 不影响第 2 轮
        t["reviews"].append({"round": 1, "gen": 1, "reviewer": "qa", "verdict": "accept",
                             "reason": "old", "ts": "2026-12-30 12:00:00"})
        self.assertFalse(HD.task_accepted(t))
        HD.record_review(t, "qa", "accept", reason="好了", round=2)
        self.assertEqual((t["reviews"][-1]["round"], t["reviews"][-1]["verdict"]), (2, "accept"))
        self.assertTrue(HD.task_accepted(t))
        self.assertEqual(t["dispatch_state"], "accepted")
        with self.assertRaises(HD.DepsError):
            HD.submit_delivery(t, k2, g2)

    def test_rework_without_redispatch_rejects_old_dispatch(self):
        t = make_task("t")
        rec = HD.dispatch_ready([t])[0]
        HD.submit_delivery(t, rec["dispatch_key"], rec["generation"])
        HD.record_review(t, "qa", "rework", reason="redo", round=1)
        # 返工后必须重新派单；旧 dispatch 回调/缺参数都拒绝
        with self.assertRaises(HD.DepsError):
            HD.submit_delivery(t, rec["dispatch_key"], rec["generation"])
        with self.assertRaises(HD.DepsError):
            HD.submit_delivery(t)
        self.assertEqual((t["delivery_round"], t["dispatch_state"]), (1, "rework"))
        rec2 = HD.dispatch_ready([t])[0]
        self.assertEqual(rec2["generation"], 2)
        HD.submit_delivery(t, rec2["dispatch_key"], rec2["generation"])
        self.assertEqual((t["delivery_round"], t["dispatch_state"]), (2, "review"))


class RetryFieldPrevalidationTest(unittest.TestCase):
    def test_retry_count_must_match_failed_retry_history(self):
        t = make_task("t", max_retries=2)
        rec = HD.dispatch_ready([t])[0]
        key, gen = rec["dispatch_key"], rec["generation"]
        f = HD.record_failure(t, "f1", key, gen)
        self.assertEqual((f["action"], t["retry_count"]), ("retry", 1))
        self.assertEqual(t["dispatch_history"][0]["status"], "failed_retry")
        # 删掉 retry_count 后不能继续派发/恢复（防止绕过上限）
        lost = json.loads(json.dumps(t))
        del lost["retry_count"]
        before = json.dumps(lost, ensure_ascii=False)
        for fn in (HD.dispatch_ready, HD.recover_dispatches, HD.ready_tasks,
                   HD.validate_dispatch_state):
            with self.assertRaises(HD.DepsError):
                fn([lost])
        self.assertEqual(json.dumps(lost, ensure_ascii=False), before)
        self.assertEqual(lost["generation"], 1)
        self.assertEqual(len(lost["dispatch_history"]), 1)
        # retry_count 与 failed_retry 条数不一致同样 fail-closed
        for bad in (0, 2, -1, True, 1.5, "1", None):
            tainted = json.loads(json.dumps(t))
            tainted["retry_count"] = bad
            with self.assertRaises(HD.DepsError):
                HD.dispatch_ready([tainted])
            with self.assertRaises(HD.DepsError):
                HD.recover_dispatches([tainted])
            self.assertEqual((tainted["generation"], len(tainted["dispatch_history"])), (1, 1))
        # 一致时才能重派下一轮；重派后再删 retry_count 仍拒绝
        rec2 = HD.dispatch_ready([t])[0]
        self.assertEqual((rec2["generation"], t["retry_count"]), (2, 1))
        lost2 = json.loads(json.dumps(t))
        del lost2["retry_count"]
        with self.assertRaises(HD.DepsError):
            HD.dispatch_ready([lost2])
        self.assertEqual(lost2["generation"], 2)
        # 用尽两次重试后进入 needs_human；历史有 2 条 failed_retry，删除计数仍拒绝
        key2, gen2 = rec2["dispatch_key"], rec2["generation"]
        HD.record_failure(t, "f2", key2, gen2)
        rec3 = HD.dispatch_ready([t])[0]
        HD.record_failure(t, "f3", rec3["dispatch_key"], rec3["generation"])
        self.assertEqual((t["dispatch_state"], t["retry_count"]), ("needs_human", 2))
        self.assertEqual([h["status"] for h in t["dispatch_history"]],
                         ["failed_retry", "failed_retry", "needs_human"])
        lost3 = json.loads(json.dumps(t))
        del lost3["retry_count"]
        with self.assertRaises(HD.DepsError):
            HD.recover_dispatches([lost3])
        HD.validate_dispatch_state([t])

    def test_dispatch_and_recover_prevalidate_max_retries_and_retry_count(self):
        for bad in (-1, True, 1.5, "1", None):
            t = make_task("t")
            t["max_retries"] = bad
            before = json.dumps(t, ensure_ascii=False)
            for fn in (HD.dispatch_ready, HD.recover_dispatches):
                with self.assertRaises(HD.DepsError):
                    fn([t])
            self.assertEqual(json.dumps(t, ensure_ascii=False), before)
        for bad in (-1, True, 1.5, "1", None, 3):
            t = make_task("t", max_retries=2)
            t["retry_count"] = bad
            before = json.dumps(t, ensure_ascii=False)
            for fn in (HD.dispatch_ready, HD.recover_dispatches):
                with self.assertRaises(HD.DepsError):
                    fn([t])
            self.assertEqual(json.dumps(t, ensure_ascii=False), before)
        # failure_count 非法或与 retry_count 矛盾也拒绝
        for bad in (-1, True, 1.5, "1", None, 0):
            t = make_task("t", max_retries=2)
            t["retry_count"] = 1
            t["failure_count"] = bad
            before = json.dumps(t, ensure_ascii=False)
            for fn in (HD.dispatch_ready, HD.recover_dispatches):
                with self.assertRaises(HD.DepsError):
                    fn([t])
            self.assertEqual(json.dumps(t, ensure_ascii=False), before)
        # 合法配置正常派单与恢复
        ok = make_task("ok", max_retries=2)
        rec = HD.dispatch_ready([ok])
        self.assertEqual(len(rec), 1)
        self.assertEqual(ok["generation"], 1)
        self.assertEqual(len(HD.recover_dispatches([ok])), 1)


class PersistenceTest(unittest.TestCase):
    def test_save_load_atomic_list_and_wrapper(self):
        tmp = Path(tempfile.mkdtemp(prefix="agenthub-deps-persist-"))
        try:
            p = tmp / "state" / "tasks.json"
            tasks = [make_task("任务1"), make_task("b", ["任务1"])]
            HD.save_tasks_atomic(p, tasks)
            self.assertEqual(HD.load_tasks(p), tasks)
            self.assertEqual([x for x in p.parent.iterdir() if x.name.endswith(".tmp")], [])
            wrapped = {"items": tasks, "meta": {"v": 1}}
            HD.save_tasks_atomic(p, wrapped, wrapper=wrapped)
            self.assertEqual(json.loads(p.read_text(encoding="utf-8")), wrapped)
            p.write_text("{broken", encoding="utf-8")
            with self.assertRaises(HD.DepsError):
                HD.load_tasks(p)
            p.write_text(json.dumps({"no_items": []}), encoding="utf-8")
            with self.assertRaises(HD.DepsError):
                HD.load_tasks(p)
            with self.assertRaises(HD.DepsError):
                HD.load_tasks(tmp / "missing.json")
        finally:
            util.safe_rmtree(tmp)

    def test_corrupt_dispatch_history_or_duplicate_keys_fail_closed(self):
        t = make_task("t")
        HD.dispatch_ready([t])
        bad = json.loads(json.dumps(t))
        bad["dispatch_history"][0]["dispatch_key"] = "bogus"
        with self.assertRaises(HD.DepsError):
            HD.validate_dispatch_state([bad])
        bad2 = json.loads(json.dumps(t))
        bad2["dispatch_history"].append(dict(bad2["dispatch_history"][0]))
        with self.assertRaises(HD.DepsError):
            HD.validate_dispatch_state([bad2])
        t2 = make_task("t2")
        HD.dispatch_ready([t2])
        t2["dispatch_key"] = t["dispatch_key"]
        with self.assertRaises(HD.DepsError):
            HD.validate_dispatch_state([t, t2])
        # needs_human 标志与状态不一致 fail-closed
        t3 = make_task("t3")
        t3["needs_human"] = True
        t3["dispatch_state"] = "pending"
        with self.assertRaises(HD.DepsError):
            HD.validate_dispatch_state([t3])


if __name__ == "__main__":
    unittest.main()
