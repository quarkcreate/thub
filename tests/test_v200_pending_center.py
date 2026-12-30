"""v2.0.0 B5 统一待处理中心：五类聚合、按项目/轮次去重、筛选、定位数据与来源过期。"""
import contextlib
import io
import json
import os
import subprocess
import time
import unittest
from pathlib import Path

import util

ROOT = util.ROOT
HTML = (ROOT / "ui.html").read_text(encoding="utf-8")


def stamp(ts):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))


class PendingCenterTest(unittest.TestCase):
    def setUp(self):
        self.root, env = util.isolated_root()
        self.saved_env = dict(os.environ)
        for k, v in env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = str(v)
        self.addCleanup(self._restore)
        self.addCleanup(util.safe_rmtree, self.root)
        self.h = util.load_hub(env)
        with contextlib.redirect_stdout(io.StringIO()):
            self.h.ensure_hq()
            self.h.cmd_project(["new", "p1", "--title", "项目一"])
            self.h.cmd_project(["new", "p2", "--title", "项目二"])
        self.ui = util.load_module(ROOT / "ui.py", env)
        self.ui.pending_cached = lambda ttl=2.0: []
        self.now = time.time() + 50000

    def _restore(self):
        os.environ.clear()
        os.environ.update(self.saved_env)

    def pdir(self, name):
        return self.root / "projects" / name

    def write_json(self, path, obj):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")

    def add_agents(self, project, **extra):
        p = self.pdir(project)
        agents = {
            "boss": {"kind": "claude", "provider": "claude", "model": "x", "cwd": str(self.root)},
            "worker": {"kind": "claude", "provider": "claude", "model": "y", "cwd": str(self.root),
                       "session_id": f"{project}-worker-session"},
        }
        for k, v in extra.items():
            agents[k] = v
        self.write_json(p / "agents.json", {"boss": "boss", "agents": agents})

    def add_tasks(self, project, tasks):
        self.write_json(self.pdir(project) / "tasks.json", {"next": max([t["id"] for t in tasks] or [0]) + 1, "items": tasks})

    def snapshot(self, project, tid, rnd, meta=None):
        p = self.pdir(project)
        self.write_json(p / "state" / "task_snapshots" / f"{tid}-r{rnd}.json",
                        {"task_id": tid, "gen": rnd, "diff": "snap-" + project + str(rnd)})
        return meta or {"mode": "git", "gen": rnd, "ts": stamp(self.now - 10), "diff_chars": 10}

    def review_task(self, project, tid=1, rnd=1, reviews=None, status="完成", owner="worker"):
        snap = self.snapshot(project, tid, rnd)
        t = {"id": tid, "title": f"任务{tid}", "owner": owner, "status": status,
             "created": stamp(self.now - 1000), "done_ts": stamp(self.now - 100),
             "delivery_round": rnd, "snapshot_gen": rnd, "delivery_snapshot": snap,
             "notes": [f"{stamp(self.now - 100)} worker: 第 {rnd} 轮交付"],
             "reviews": list(reviews or [])}
        return t

    def blocked_task(self, project, tid=2, notes=None, status="受阻"):
        return {"id": tid, "title": f"阻塞{tid}", "owner": "worker", "status": status,
                "created": stamp(self.now - 1000),
                "notes": list(notes or [f"{stamp(self.now - 50)} worker: 等接口确认"])}

    def quota_file(self, project, name="worker", first_seen=None, reset_at=None, **extra):
        d = {"fingerprint": "fp-" + project, "first_seen": first_seen or (self.now - 100),
             "reset_at": reset_at if reset_at is not None else self.now + 3600,
             "attempted_at": None, "auto_resume": True}
        d.update(extra)
        self.write_json(self.pdir(project) / "state" / f"{name}.quota.json", d)
        return d

    def failed_inbox(self, project, name="worker", mid="m1", **extra):
        e = {"id": mid, "from": "boss", "to": name, "ts": stamp(self.now - 30),
             "text": f"投递内容 {mid}", "status": "failed", "tries": 3,
             "last_error": "3 次未确认送达", "last_error_ts": stamp(self.now - 20)}
        e.update(extra)
        p = self.pdir(project) / "inbox" / f"{name}.jsonl"
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps(e, ensure_ascii=False) + "\n")
        return e

    def ask(self, project, name="worker", sig="sig1", text="Do you want to proceed?\n❯ 1. Yes\n  2. No"):
        return {"project": project, "name": name, "label": "工人", "ask_text": text,
                "ask_choice": "ok", "ask_sig": sig, "ask_raw_sig": "",
                "kind": "claude", "action": "allow", "reason": "操作路径都在允许范围", "risk": "low"}

    def compute(self, now=None):
        self.ui.invalidate_pending_cache()
        return self.ui.pending_center_items(now=self.now if now is None else now)

    def test_two_projects_same_name_and_task_all_five_categories(self):
        for p in ("p1", "p2"):
            self.add_agents(p)
            tasks = [
                self.review_task(p, tid=1),
                self.blocked_task(p, tid=2),
            ]
            self.add_tasks(p, tasks)
            self.quota_file(p)
            self.failed_inbox(p, mid="m-" + p)
        self.ui.pending_cached = lambda ttl=2.0: [self.ask("p1"), self.ask("p2")]
        d = self.compute()
        self.assertEqual(d["counts"]["ask"], 2)
        self.assertEqual(d["counts"]["review"], 2)
        self.assertEqual(d["counts"]["blocked"], 2)
        self.assertEqual(d["counts"]["quota"], 2)
        self.assertEqual(d["counts"]["failed"], 2)
        self.assertEqual(d["counts"]["total"], 10)
        counts_by_project = {p["name"]: p["count"] for p in d["projects"]}
        self.assertEqual(counts_by_project["p1"], 5)
        self.assertEqual(counts_by_project["p2"], 5)
        self.assertEqual(counts_by_project.get("hq", 0), 0)
        self.assertEqual(len(d["items"]), 10)
        self.assertEqual(len(d["pending"]), 10)
        # 授权置顶，同项目同名会话/同号任务分开
        self.assertTrue(all(it["category"] == "ask" for it in d["items"][:2]))
        ids = [it["id"] for it in d["items"]]
        self.assertEqual(len(ids), len(set(ids)))
        for cat in ("ask", "review", "blocked", "quota", "failed"):
            rows = [it for it in d["items"] if it["category"] == cat]
            self.assertTrue(all("project" in it and "locate" in it and "first_seen" in it for it in rows))
            self.assertEqual(len({it["project"] for it in rows}), 2)
            self.assertTrue(all(it["dedupe_key"].startswith(cat + "|") for it in rows))
        ask_items = [it for it in d["items"] if it["category"] == "ask"]
        self.assertTrue(all(it["kind"] == "claude" and "ask_text" in it for it in ask_items))
        # 重复扫描仍是同一批事项
        d2 = self.compute(now=self.now + 10)
        self.assertEqual([it["id"] for it in d2["items"]], ids)
        ask_ids_2 = [it["id"] for it in d2["items"] if it["category"] == "ask"]
        self.assertEqual(ask_ids_2, [it["id"] for it in ask_items])

    def test_review_accept_rework_resubmit_and_self_review_ignored(self):
        p = "p1"
        self.add_agents(p)
        self.add_tasks(p, [self.review_task(p, tid=1, rnd=1)])
        self.assertEqual(self.compute()["counts"]["review"], 1)
        # 执行者自己写 accept 不算通过
        self.add_tasks(p, [self.review_task(p, reviews=[
            {"round": 1, "gen": 1, "reviewer": "worker", "reviewer_project": p,
             "reviewer_role": "boss", "verdict": "accept", "ts": stamp(self.now - 1), "reason": "self"}])])
        self.assertEqual(self.compute()["counts"]["review"], 1)
        # 用户通过 -> 消失
        self.add_tasks(p, [self.review_task(p, reviews=[
            {"round": 1, "gen": 1, "reviewer": "我", "reviewer_project": "",
             "reviewer_role": "user", "verdict": "accept", "ts": stamp(self.now - 1), "reason": "ok"}])])
        self.assertEqual(self.compute()["counts"]["review"], 0)
        # 返工也消失；重交第 2 轮生成新项
        self.add_tasks(p, [self.review_task(p, reviews=[
            {"round": 1, "gen": 1, "reviewer": "boss", "reviewer_project": p,
             "reviewer_role": "boss", "verdict": "rework", "ts": stamp(self.now - 1), "reason": "改"}])])
        self.assertEqual(self.compute()["counts"]["review"], 0)
        self.add_tasks(p, [self.review_task(p, rnd=2)])
        d = self.compute()
        rows = [it for it in d["items"] if it["category"] == "review"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["round"], 2)
        self.assertEqual(rows[0]["snapshot"]["present"], True)
        rows[0]["snapshot"]["missing"] = False

    def test_review_missing_snapshot_is_explicit_and_no_current_dir(self):
        p = "p1"
        self.add_agents(p)
        t = self.review_task(p)
        (self.pdir(p) / "state" / "task_snapshots" / "1-r1.json").unlink()
        self.add_tasks(p, [t])
        d = self.compute()
        row = next(it for it in d["items"] if it["category"] == "review")
        self.assertTrue(row["snapshot_missing"])
        self.assertFalse(row["snapshot"]["present"])
        self.assertTrue("快照" in row["snapshot"]["error"] or "当前目录" in row["snapshot"]["error"])
        self.assertNotIn("snapshot", row.get("locate", {}))

    def test_blocked_same_round_reason_update_keeps_item_and_unblock_removes(self):
        p = "p1"
        self.add_agents(p)
        t = self.blocked_task(p)
        self.add_tasks(p, [t])
        d1 = self.compute()
        row1 = next(it for it in d1["items"] if it["category"] == "blocked")
        # 同一轮追加备注更新原因，仍是同一项
        t["notes"].append(f"{stamp(self.now - 10)} worker: 原因更新：等待数据库")
        self.add_tasks(p, [t])
        d2 = self.compute(now=self.now + 20)
        rows = [it for it in d2["items"] if it["category"] == "blocked"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["id"], row1["id"])
        self.assertIn("等待数据库", rows[0]["reason"])
        self.assertEqual(rows[0]["first_seen"], row1["first_seen"])
        # 解除阻塞消失，再阻塞是新的一项
        t["status"] = "进行中"
        self.add_tasks(p, [t])
        self.assertEqual(self.compute(now=self.now + 30)["counts"]["blocked"], 0)
        t["status"] = "受阻"
        t["notes"].append(f"{stamp(self.now + 40)} worker: 又卡住了")
        self.add_tasks(p, [t])
        d4 = self.compute(now=self.now + 60)
        rows4 = [it for it in d4["items"] if it["category"] == "blocked"]
        self.assertEqual(len(rows4), 1)
        self.assertNotEqual(rows4[0]["id"], row1["id"])

    def test_ask_reappears_counts_again_and_disappears_when_gone(self):
        p = "p1"
        self.add_agents(p)
        self.add_tasks(p, [])
        self.ui.pending_cached = lambda ttl=2.0: [self.ask(p)]
        d1 = self.compute()
        a1 = next(it for it in d1["items"] if it["category"] == "ask")
        self.ui.pending_cached = lambda ttl=2.0: []
        d2 = self.compute(now=self.now + 5)
        self.assertEqual(d2["counts"]["ask"], 0)
        self.ui.pending_cached = lambda ttl=2.0: [self.ask(p)]
        d3 = self.compute(now=self.now + 15)
        a3 = next(it for it in d3["items"] if it["category"] == "ask")
        self.assertNotEqual(a3["id"], a1["id"])
        self.assertEqual(a3["occurrence"], a1["occurrence"] + 1)
        self.assertGreater(a3["first_seen"], a1["first_seen"])

    def test_quota_reset_correction_recheck_and_removal(self):
        p = "p1"
        self.add_agents(p)
        self.add_tasks(p, [])
        self.quota_file(p, first_seen=self.now - 100, reset_at=self.now + 3600, correlation_id="q-1")
        d1 = self.compute()
        q1 = next(it for it in d1["items"] if it["category"] == "quota")
        self.assertFalse(q1["needs_recheck"])
        # 只修正预计恢复时间：还是同一项
        self.quota_file(p, first_seen=self.now - 100, reset_at=self.now + 1800, correlation_id="q-1")
        d2 = self.compute(now=self.now + 20)
        q2 = next(it for it in d2["items"] if it["category"] == "quota")
        self.assertEqual(q2["id"], q1["id"])
        self.assertEqual(q2["reset_at"], self.now + 1800)
        # 到点未确认：保留并标复核
        self.quota_file(p, first_seen=self.now - 100, reset_at=self.now - 5, correlation_id="q-1")
        d3 = self.compute(now=self.now + 40)
        q3 = next(it for it in d3["items"] if it["category"] == "quota")
        self.assertTrue(q3["needs_recheck"])
        self.assertIn("等待复核", q3["reason"])
        # 后端确认额度解除（usage_recovered）后消失
        self.quota_file(p, first_seen=self.now - 100, reset_at=self.now - 5,
                        usage_recovered={"source": "statusline", "ts": self.now})
        self.assertEqual(self.compute(now=self.now + 60)["counts"]["quota"], 0)

    def test_failure_sources_retry_success_and_explicit_correlation(self):
        p = "p1"
        self.add_agents(p)
        self.add_tasks(p, [])
        self.failed_inbox(p, mid="m1")
        self.write_json(self.pdir(p) / "state" / "backup.json",
                        {"since": self.now - 300, "ts": self.now - 20, "count": 2,
                         "reason": "备份盘未连接", "kind": "unavailable"})
        self.write_json(self.pdir(p) / "state" / "auto-start-worker.json",
                        {"last_attempt": self.now - 50, "failed": True, "running_seen": False})
        d = self.compute()
        rows = [it for it in d["items"] if it["category"] == "failed"]
        kinds = sorted(it["failure_kind"] for it in rows)
        self.assertEqual(kinds, ["backup", "delivery", "start"])
        # 重试成功 / 备份恢复 / 启动成功后各自消标
        e2 = self.failed_inbox(p, mid="m1")
        e2["status"] = "delivered"
        (self.pdir(p) / "inbox" / "worker.jsonl").write_text(json.dumps(e2, ensure_ascii=False) + "\n", encoding="utf-8")
        (self.pdir(p) / "state" / "backup.json").unlink()
        self.write_json(self.pdir(p) / "state" / "auto-start-worker.json",
                        {"last_attempt": self.now - 40, "failed": False, "running_seen": True})
        d2 = self.compute(now=self.now + 20)
        self.assertEqual(d2["counts"]["failed"], 0)
        self.assertTrue(d2["history"])
        # 明确关联编号：失败附在额度项下，不单独计数
        self.quota_file(p, correlation_id="q-corr")
        self.failed_inbox(p, mid="m2", quota_correlation_id="q-corr")
        d3 = self.compute(now=self.now + 30)
        self.assertEqual(d3["counts"]["failed"], 0)
        q = next(it for it in d3["items"] if it["category"] == "quota")
        self.assertEqual(len(q["related_failures"]), 1)

    def test_source_read_failure_keeps_stale_items_and_flags(self):
        p = "p1"
        self.add_agents(p)
        self.add_tasks(p, [self.review_task(p), self.blocked_task(p)])
        self.ui.pending_cached = lambda ttl=2.0: [self.ask(p)]
        d1 = self.compute()
        self.assertEqual(d1["counts"]["total"], 3)
        (self.pdir(p) / "tasks.json").write_text("{broken", encoding="utf-8")

        def boom(ttl=2.0):
            raise RuntimeError("screen timeout")

        self.ui.pending_cached = boom
        d2 = self.compute(now=self.now + 10)
        self.assertTrue(d2["stale"])
        self.assertFalse(d2["sources"]["review"]["ok"])
        self.assertFalse(d2["sources"]["blocked"]["ok"])
        self.assertFalse(d2["sources"]["ask"]["ok"])
        self.assertEqual(d2["counts"]["review"], 1)
        self.assertEqual(d2["counts"]["blocked"], 1)
        self.assertEqual(d2["counts"]["ask"], 1)
        for it in d2["items"]:
            self.assertTrue(it["stale"])
            self.assertFalse(it["can_act"])
            self.assertTrue(it["actions_disabled"])

    def test_reports_merge_by_task_round_and_do_not_add_pending_counts(self):
        p = "p1"
        self.add_agents(p)
        notes = [f"{stamp(self.now - 900 + i * 60)} worker: 进度 {i}" for i in range(10)]
        t = {"id": 3, "title": "汇报任务", "owner": "worker", "status": "进行中",
             "created": stamp(self.now - 1000), "notes": notes, "reviews": []}
        self.add_tasks(p, [t])
        d = self.compute()
        self.assertEqual(d["counts"]["total"], 0)
        self.assertEqual(d["report_count"], 1)
        self.assertEqual(d["reports"][0]["updates"], 10)
        self.assertEqual(d["reports"][0]["round"], 1)
        self.assertEqual(d["reports"][0]["entries"][0]["link"], "#task-3-note-0")
        self.assertEqual(d["reports"][0]["entries"][-1]["text"], "进度 9")

    def test_failure_close_by_item_id_keeps_history_and_sidebar_uses_same_counts(self):
        p = "p1"
        self.add_agents(p)
        self.add_tasks(p, [self.review_task(p), self.blocked_task(p)])
        self.quota_file(p)
        self.failed_inbox(p, mid="m-close")
        d = self.compute()
        fid = next(it["id"] for it in d["items"] if it["category"] == "failed")
        with self.ui.use_project(p):
            msg = self.ui.action({"act": "pending_failure_close", "project": p, "id": fid})
        self.assertIn("已结案", str(msg))
        d2 = self.compute(now=self.now + 10)
        self.assertEqual(d2["counts"]["failed"], 0)
        self.assertTrue(any(x.get("id") == fid and x.get("resolution") == "closed" for x in d2["history"]))
        # 左栏与聚合列表使用同一批去重结果
        self.ui.pending_cached = lambda ttl=2.0: [self.ask(p)]
        self.ui.pane_pids = lambda: {}
        self.ui.cli_running = lambda *a, **k: False
        self.ui.status = lambda *a, **k: ("idle", "空闲")
        self.ui.deliverd_running = lambda: True
        self.ui.invalidate_pending_cache()
        with self.ui.use_project(p):
            side = self.ui.sidebar_payload()
        row = next(x for x in side["projects"] if x["name"] == p)
        expected = self.compute(now=self.now + 20)["counts"]["total"]
        self.assertEqual(row["pending"], expected)
        self.assertEqual(side["pending_total"], expected)

    def test_approve_deny_and_escape_verify_ask_sig_inside_lock(self):
        p = "p1"
        self.add_agents(p)
        self.add_tasks(p, [])
        text = (ROOT / "tests" / "sample_ask_claude_trust.txt").read_text(encoding="utf-8")
        sent = []
        self.ui.screen = lambda n, h=0, fresh=False: text
        self.ui.agent_exited = lambda n: False

        def tmux(*a, **k):
            if "send-keys" in a:
                sent.append(a[-1])
            return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()

        self.ui.tmux = tmux
        H = self.ui.hubstate
        sig = H.dialog_id(H.dialog_text(text))
        with self.ui.use_project(p):
            r = self.ui.action({"act": "approve", "name": "worker"})
            self.assertEqual(getattr(r, "code", ""), "ask_gone")
            self.assertEqual(sent, [])
            r = self.ui.action({"act": "approve", "name": "worker", "ask_sig": "expired"})
            self.assertEqual(getattr(r, "code", ""), "ask_gone")
            self.assertEqual(sent, [])
            r = self.ui.action({"act": "deny", "name": "worker"})
            self.assertEqual(getattr(r, "code", ""), "ask_gone")
            self.assertEqual(sent, [])
            r = self.ui.action({"act": "key", "name": "worker", "key": "esc"})
            self.assertEqual(getattr(r, "code", ""), "ask_gone")
            self.assertEqual(sent, [])
            r = self.ui.action({"act": "deny", "name": "worker", "ask_sig": sig})
            self.assertEqual(getattr(r, "code", ""), "denied")
            self.assertEqual(sent, ["Escape"])

    def test_snapshot_only_requires_gen_and_never_falls_back_to_live_dir(self):
        p = "p1"
        self.add_agents(p)
        self.add_tasks(p, [{"id": 1, "title": "旧任务", "owner": "worker", "status": "完成",
                             "done_ts": stamp(self.now - 100), "reviews": [], "notes": []}])
        with self.ui.use_project(p):
            missing = self.ui.task_diff(1, snapshot_only=True)
            self.assertIn("缺少快照代次", missing["error"])
            no_snap = self.ui.task_diff(1, gen=1, snapshot_only=True)
            self.assertTrue(no_snap["snapshot_missing"])
            self.assertIn("不能显示当前目录代替", no_snap["error"])
            self.assertEqual(no_snap["diff"], "")
            # 有快照文件时必须带 gen，并把 gen 传给 hub；分页仍保留 snapshot_only
            self.add_tasks(p, [self.review_task(p, tid=1, rnd=1)])
            calls = []

            def fake_sh(*a, **k):
                calls.append(a)
                return json.dumps({"snapshot": True, "source": "snapshot", "snapshot_gen": 1,
                                   "diff": "page1", "files": [], "untracked": [],
                                   "has_more": True, "next_offset": 5, "truncated": False})

            self.ui.sh = fake_sh
            d = self.ui.task_diff(1, gen=1, snapshot_only=True)
            self.assertEqual(d["diff"], "page1")
            self.assertIn("--gen", calls[0])
            self.assertIn("1", calls[0])

    def test_invalid_utf8_sources_become_stale_not_resolved(self):
        p = "p1"
        self.add_agents(p)
        self.add_tasks(p, [self.review_task(p)])
        self.failed_inbox(p, mid="m1")
        d1 = self.compute()
        self.assertEqual(d1["counts"]["review"], 1)
        self.assertEqual(d1["counts"]["failed"], 1)
        (self.pdir(p) / "tasks.json").write_bytes(b"\xff\xfe{broken")
        (self.pdir(p) / "inbox" / "worker.jsonl").write_bytes(b"\xff\xfe{broken")
        d2 = self.compute(now=self.now + 10)
        self.assertTrue(d2["stale"])
        self.assertFalse(d2["sources"]["review"]["ok"])
        self.assertFalse(d2["sources"]["failed"]["ok"])
        self.assertEqual(d2["counts"]["review"], 1)
        self.assertEqual(d2["counts"]["failed"], 1)
        stale_rows = [it for it in d2["items"] if it["category"] in ("review", "failed")]
        self.assertEqual(len(stale_rows), 2)
        self.assertTrue(all(it["stale"] and it["actions_disabled"] for it in stale_rows))

    def test_list_payload_summaries_are_redacted_and_not_full_bodies(self):
        p = "p1"
        self.add_agents(p)
        secret = "sk-secret-1234567890"
        long_note = ("进度 token=" + secret + " " + "长正文" * 200)
        t = {"id": 3, "title": "汇报任务", "owner": "worker", "status": "受阻",
             "created": stamp(self.now - 1000), "reviews": [],
             "notes": [f"{stamp(self.now - 90)} worker: {long_note}"]}
        self.add_tasks(p, [t])
        self.failed_inbox(p, text="投递 token=" + secret + " " + "正文" * 500, last_error="api_key=" + secret)
        self.ui.pending_cached = lambda ttl=2.0: [self.ask(p, text="命令 token=" + secret + "\n" + "参数" * 3000)]
        d = self.compute()
        blob = json.dumps(d, ensure_ascii=False)
        self.assertNotIn(secret, blob)
        self.assertNotIn("正文" * 500, blob)
        self.assertNotIn("长正文" * 200, blob)
        self.assertNotIn("参数" * 3000, blob)
        ask_row = next(it for it in d["items"] if it["category"] == "ask")
        self.assertLessEqual(len(ask_row["ask_text"]), 4001)
        self.assertIn("***", ask_row["ask_text"])
        failed = next(it for it in d["items"] if it["category"] == "failed")
        self.assertNotIn("text", failed)
        self.assertIn("***", failed["summary"])
        self.assertLessEqual(len(failed["summary"]), 161)
        blocked = next(it for it in d["items"] if it["category"] == "blocked")
        self.assertIn("***", blocked["reason"])
        self.assertLessEqual(len(blocked["reason"]), 241)
        report = d["reports"][0]
        self.assertTrue(all(len(en["text"]) <= 201 for en in report["entries"]))
        self.assertNotIn(secret, report["entries"][0]["text"])

    def test_pending_request_failure_keeps_old_list_stale_disabled_and_sequence_safe(self):
        js = r"""
const html = require("fs").readFileSync(process.argv[1], "utf8");
const src = html.slice(html.indexOf("function pcMarkPendingRequestFailed("), html.indexOf("function pendingAskStale("));
let PENDING_CENTER = {pending: [{id: "a", category: "ask", stale: false}], counts: {total: 1}, reports: [], sources: {}, stale: false};
let pendingRequestSeq = 0, pendingRequestError = "", pcOpen = true;
const window = {_pendingItems: [{id: "a", category: "ask"}]};
let rendered = [], badges = 0, centers = 0;
function updatePendingBadges() { badges++; }
function renderPending(items) { rendered.push(items); window._pendingItems = items; }
function renderPendingCenter() { centers++; }
function applyPendingCenter(data, items, menus) {
  pendingRequestError = "";
  PENDING_CENTER = {pending: (data.pending || data.items || []).map(x => Object.assign({}, x)),
    counts: {total: (data.pending || data.items || []).length}, projects: [], reports: data.reports || [],
    sources: data.sources || {}, stale: !!data.stale};
  window._applied = {items, menus};
}
function verifyPendingAskCaches() {}
const resolvers = [];
function fetchJSON() { return new Promise(res => resolvers.push(res)); }
eval(src);
(async () => {
  const p1 = loadPending();                    // seq 1
  const p2 = loadPending();                    // seq 2
  resolvers[1]({ok: true, status: 200, data: {items: [{id: "b", category: "ask"}],
    pending: [{id: "b", category: "ask"}], sources: {}, stale: false}});
  await p2;
  const afterNew = {ids: PENDING_CENTER.pending.map(x => x.id), stale: PENDING_CENTER.stale};
  resolvers[0]({ok: false, status: 500, data: null});  // 旧请求晚失败：必须丢弃
  await p1;
  const afterOld = {ids: PENDING_CENTER.pending.map(x => x.id), stale: PENDING_CENTER.stale, error: pendingRequestError};
  const p3 = loadPending();                    // 最新请求失败：保留旧列表但标 stale
  resolvers[2]({ok: false, status: 500, data: null});
  await p3;
  const failed = {items: PENDING_CENTER.pending.map(x => ({id: x.id, stale: x.stale, disabled: x.actions_disabled})),
    stale: PENDING_CENTER.stale, source: PENDING_CENTER.sources.request,
    homeStale: window._pendingItems.every(x => x.stale && x.actions_disabled),
    rendered: rendered.length, badges, centers};
  const p4 = loadPending();                    // 下次成功恢复
  resolvers[3]({ok: true, status: 200, data: {items: [{id: "c", category: "ask"}],
    pending: [{id: "c", category: "ask"}], sources: {}, stale: false}});
  await p4;
  const recovered = {ids: PENDING_CENTER.pending.map(x => x.id), stale: PENDING_CENTER.stale,
    items: PENDING_CENTER.pending.map(x => ({id: x.id, stale: !!x.stale, disabled: !!x.actions_disabled})),
    error: pendingRequestError, homeStale: window._pendingItems.some(x => x.stale)};
  console.log(JSON.stringify({afterNew, afterOld, failed, recovered}));
})();
"""
        r = subprocess.run(["node", "-e", js, str(ROOT / "ui.html")], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(o["afterNew"], {"ids": ["b"], "stale": False})
        self.assertEqual(o["afterOld"], {"ids": ["b"], "stale": False, "error": ""})
        self.assertEqual(o["failed"]["stale"], True)
        self.assertTrue(all(x["stale"] and x["disabled"] for x in o["failed"]["items"]))
        self.assertTrue(o["failed"]["homeStale"])
        self.assertTrue(o["failed"]["source"]["ok"] is False)
        self.assertGreaterEqual(o["failed"]["rendered"], 1)
        self.assertGreaterEqual(o["failed"]["centers"], 1)
        self.assertEqual(o["recovered"], {"ids": ["c"], "stale": False,
                                          "items": [{"id": "c", "stale": False, "disabled": False}],
                                          "error": "", "homeStale": False})

    def test_focused_review_textarea_is_not_replaced_and_drawer_draft_key_has_round(self):
        js = r"""
const html = require("fs").readFileSync(process.argv[1], "utf8");
const draftSrc = html.slice(html.indexOf("function pcRememberReviewDraft("), html.indexOf("function pcOpenDetail("));
const keySrc = html.slice(html.indexOf("function drawerDraftKey("), html.indexOf("function drawerRememberReviewDraft("));
let pcDetailKey = "item1", pcReviewDrafts = {}, pcComposingEl = null;
const ta = {dataset: {pcid: "item1"}, value: "草稿中文"};
const document = {activeElement: null};
function $(id) { return id === "pcReviewReason" ? ta : null; }
eval(draftSrc);
const out = {};
out.initial = pcDetailTextareaActive(ta);
pcReviewFocus(ta);
out.focus = pcDetailTextareaActive(ta);
document.activeElement = ta;
out.active = pcDetailTextareaActive(ta);
document.activeElement = null;
out.inputMode = pcDetailTextareaActive(ta);
pcReviewInput(ta);
out.draft = pcReviewDrafts.item1;
pcReviewBlur(ta);
out.blurAfterInput = pcDetailTextareaActive(ta);
pcReviewFocus(ta);
pcReviewComposition(true, ta);
document.activeElement = null;
out.composing = {active: pcDetailTextareaActive(ta), flag: ta.dataset.composing, el: pcComposingEl === ta};
pcReviewComposition(false, ta);
out.afterComposition = {active: pcDetailTextareaActive(ta), flag: !!ta.dataset.composing, el: pcComposingEl};
pcCaptureReviewDraft();
out.captured = pcReviewDrafts.item1;
let drawerProject = "p1", drawerRound = 2;
function currentProjectName() { return "p1"; }
function pcTaskCurrentRound() { return 1; }
eval(keySrc);
out.keys = [drawerDraftKey({id: 5}, 1), drawerDraftKey({id: 5}, 2), drawerDraftKey({id: 5})];
console.log(JSON.stringify(out));
"""
        r = subprocess.run(["node", "-e", js, str(ROOT / "ui.html")], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(o["initial"], False)
        self.assertEqual(o["focus"], True)
        self.assertEqual(o["active"], True)
        self.assertEqual(o["inputMode"], True)
        self.assertEqual(o["draft"], "草稿中文")
        self.assertEqual(o["blurAfterInput"], False)
        self.assertEqual(o["composing"], {"active": True, "flag": "1", "el": True})
        self.assertEqual(o["afterComposition"], {"active": True, "flag": False, "el": None})
        self.assertEqual(o["captured"], "草稿中文")
        self.assertEqual(o["keys"], ["p1|5|1", "p1|5|2", "p1|5|2"])
        detail = HTML[HTML.index("function renderPendingCenterDetail()"):HTML.index("function openPendingCenter()")]
        self.assertIn("pcDetailTextareaActive(reviewTa)", detail)
        self.assertIn("det.innerHTML = h;", detail)
        self.assertLess(detail.index("pcDetailTextareaActive(reviewTa)"), detail.index("det.innerHTML = h;"))
        self.assertIn('oncompositionstart="pcReviewComposition(true,this)"', detail)
        self.assertIn('data-round="${esc(String(rnd))}"', HTML[HTML.index("function renderReviewBox("):HTML.index("async function cardReview(")])

    def test_frontend_pending_center_controls_and_i18n_keys_exist(self):
        for token in ('id="pendingCenterBtn"', 'id="pendingCenterPop"', 'id="sbPendingCenterBtn"',
                      "function applyPendingCenter", "function renderPendingCenter",
                      "function pcLocate(", "function pcSetProject(", "function pcSetKind(",
                      "function pcLocateTaskItem", "function pcOpenDetail",
                      'id="homePendingTabs"', "function pcFinishRoutePick",
                      "snapshot_only=1", "function renderReviewBox"):
            self.assertIn(token, HTML, token)
        # 返工 5 点：旧首页待确认按钮禁用 stale 并带 ask_sig；抽屉项目校验；snapshot_only 首屏带 gen、分页保留；草稿按 ID 保留
        seg = HTML[HTML.index("async function pendingAct"):HTML.index("// ---------- v2.0.0 B5")]
        self.assertIn("pendingAskStale(it)", seg)
        self.assertIn("ask_sig: it.ask_sig || \"\"", seg)
        self.assertIn("box.querySelectorAll('.pendcard[data-stale=\"1\"] button').forEach(b => { b.disabled = true; })", HTML)
        op = HTML[HTML.index("function openCard("):HTML.index("function reviewRoundOf")]
        self.assertIn("stateProject() !== wantProject", op)
        self.assertIn("drawerProject = wantProject", op)
        cr = HTML[HTML.index("async function cardReview("):HTML.index("async function cardOut(")]
        self.assertIn("drawerProjectValid(project, epoch)", cr)
        self.assertNotIn("CUR_PROJECT || (S && S.project)", cr)
        self.assertIn("stateProject()", HTML[HTML.index("function stateProject()"):HTML.index("async function refresh()")])
        self.assertIn("gotProj !== String(targetProject", HTML)
        self.assertIn('S = {agents: [], tasks: [], log: [], project: target}', HTML)
        ld = HTML[HTML.index("async function loadDiff("):HTML.index("async function openFile(")]
        self.assertIn('"&snapshot_only=1&gen=" + encodeURIComponent(gen)', ld)
        lm = HTML[HTML.index("async function loadMoreDiff("):HTML.index("async function loadDiff(")]
        self.assertIn('if (m.snapshotOnly) url += "&snapshot_only=1"', lm)
        pd = HTML[HTML.index("function pcOpenDetail("):HTML.index("function openPendingCenter(")]
        self.assertIn("pcCaptureReviewDraft()", pd)
        self.assertIn("pcReviewDrafts[String(it.id)]", pd)
        self.assertIn('oninput="pcReviewInput(this)"', pd)
        en = json.loads((ROOT / "lang" / "en.json").read_text(encoding="utf-8"))
        for k in ("待处理", "汇报", "授权", "验收", "阻塞", "额度", "失败", "定位", "来源读取失败，数据可能已过期",
                  "缺少快照代次"):
            self.assertIn(k, en)


if __name__ == "__main__":
    unittest.main()
