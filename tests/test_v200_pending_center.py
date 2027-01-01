"""v2.0.0 B5 统一待处理中心：五类聚合、按项目/轮次去重、筛选、定位数据与来源过期。"""
import contextlib
import io
import json
import os
import subprocess
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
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

    def test_pending_request_failure_keeps_old_list_stale_disabled_and_single_flight(self):
        js = r"""
const html = require("fs").readFileSync(process.argv[1], "utf8");
const src = html.slice(html.indexOf("function pcMarkPendingRequestFailed("), html.indexOf("function pendingAskStale("));
const helpers = html.slice(html.indexOf("var POLL_TIMEOUT_MS = 30000"), html.indexOf("function renderProjectFilters"));
let PENDING_CENTER = {pending: [{id: "a", category: "ask", stale: false}], counts: {total: 1}, reports: [], sources: {}, stale: false};
let pendingRequestError = "", pcOpen = true, CUR_PROJECT = "p1";
const window = {_pendingItems: [{id: "a", category: "ask"}]};
let rendered = [], badges = 0, centers = 0;
function tr(s, ...a) { let i = 0; return String(s).replace(/\{\}/g, () => a[i++]); }
function esc(s) { return String(s); }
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
const resolvers = [], fetches = [];
function fetchJSON(url) { fetches.push(url); return new Promise(res => resolvers.push(res)); }
eval(helpers + "\n" + src);
(async () => {
  const p1 = loadPending();
  const p2 = loadPending();                    // 上一次没回来：不再发，记一次补发
  await new Promise(r => setTimeout(r, 0));
  const afterQueue = {fetches: fetches.length, wait: fetches.length};
  resolvers[0]({ok: true, status: 200, data: {items: [{id: "a", category: "ask"}],
    pending: [{id: "a", category: "ask"}], sources: {}, stale: false}});
  await p1; await new Promise(r => setTimeout(r, 0));
  const afterFirst = {fetches: fetches.length, ids: PENDING_CENTER.pending.map(x => x.id),
    stale: PENDING_CENTER.stale};
  resolvers[1]({ok: true, status: 200, data: {items: [{id: "b", category: "ask"}],
    pending: [{id: "b", category: "ask"}], sources: {}, stale: false}});
  await p2;
  const afterSecond = {fetches: fetches.length, ids: PENDING_CENTER.pending.map(x => x.id),
    stale: PENDING_CENTER.stale, error: pendingRequestError};
  const p3 = loadPending(); await new Promise(r => setTimeout(r, 0));
  resolvers[2]({ok: false, status: 500, data: null});
  await p3;
  const failed = {items: PENDING_CENTER.pending.map(x => ({id: x.id, stale: x.stale, disabled: x.actions_disabled})),
    stale: PENDING_CENTER.stale, source: PENDING_CENTER.sources.request,
    homeStale: window._pendingItems.every(x => x.stale && x.actions_disabled),
    rendered: rendered.length, badges, centers};
  const p4 = loadPending(); await new Promise(r => setTimeout(r, 0));
  resolvers[3]({ok: true, status: 200, data: {items: [{id: "c", category: "ask"}],
    pending: [{id: "c", category: "ask"}], sources: {}, stale: false}});
  await p4;
  const recovered = {ids: PENDING_CENTER.pending.map(x => x.id), stale: PENDING_CENTER.stale,
    items: PENDING_CENTER.pending.map(x => ({id: x.id, stale: !!x.stale, disabled: !!x.actions_disabled})),
    error: pendingRequestError, homeStale: window._pendingItems.some(x => x.stale)};
  console.log(JSON.stringify({afterQueue, afterFirst, afterSecond, failed, recovered}));
})();
"""
        r = subprocess.run(["node", "-e", js, str(ROOT / "ui.html")], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(o["afterQueue"], {"fetches": 1, "wait": 1})
        self.assertEqual(o["afterFirst"], {"fetches": 2, "ids": ["a"], "stale": False})
        self.assertEqual(o["afterSecond"], {"fetches": 2, "ids": ["b"], "stale": False, "error": ""})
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

    def _failed_rows(self, project=None):
        rows = [it for it in self.compute()["items"] if it.get("category") == "failed"]
        if project is not None:
            rows = [it for it in rows if it.get("project") == project]
        return rows

    def _batch_close(self, items, project="p1"):
        with self.ui.use_project(project):
            return self.ui.action({"act": "pending_failure_close_batch", "project": project, "items": items})

    def test_failure_close_batch_delivery_only_snapshot_skips_and_inbox_untouched(self):
        p = "p1"
        self.add_agents(p)
        self.add_tasks(p, [])
        self.failed_inbox(p, mid="m1")
        self.failed_inbox(p, mid="m2")
        self.failed_inbox(p, mid="m3")
        self.write_json(self.pdir(p) / "state" / "backup.json",
                        {"since": self.now - 300, "ts": self.now - 20, "count": 2,
                         "reason": "备份盘未连接", "kind": "unavailable"})
        self.write_json(self.pdir(p) / "state" / "auto-start-worker.json",
                        {"last_attempt": self.now - 50, "failed": True, "running_seen": False})
        rows = self._failed_rows(p)
        delivery = {it["message_id"]: it["id"] for it in rows if it["failure_kind"] == "delivery"}
        start = next(it["id"] for it in rows if it["failure_kind"] == "start")
        backup = next(it["id"] for it in rows if it["failure_kind"] == "backup")
        self.assertEqual(sorted(delivery), ["m1", "m2", "m3"])
        inbox = self.pdir(p) / "inbox" / "worker.jsonl"
        before_bytes = inbox.read_bytes()
        # 点击那一刻页面上列出的只有 m1、m2；确认期间新来的 m3 不在这一份里
        listed = [{"project": p, "id": delivery["m1"]}, {"project": p, "id": delivery["m2"]}]
        # 混入启动/备份/不存在/格式合法但已不是失败的消息编号，都必须跳过
        # 先把 m3 改成 delivered 以外，另建一条先失败后已送达的 m4
        self.failed_inbox(p, mid="m4")
        self.failed_inbox(p, mid="m5")
        rows2 = self._failed_rows(p)
        dmap = {it["message_id"]: it["id"] for it in rows2 if it["failure_kind"] == "delivery"}
        lines = [json.loads(x) for x in inbox.read_text(encoding="utf-8").splitlines() if x.strip()]
        for e in lines:
            if e.get("id") == "m4":
                e["status"] = "delivered"
        inbox.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in lines), encoding="utf-8")
        before_bytes = inbox.read_bytes()
        # 快照固定为点击时的两条；确认期间到达的 m3/m5 不在请求里
        items = listed + [{"project": p, "id": start}, {"project": p, "id": backup},
                          {"project": p, "id": "missing-id"}, {"project": p, "id": dmap["m4"]}]
        msg = self._batch_close(items)
        self.assertIn("已结案 2 条", str(msg), msg)
        self.assertIn("跳过 4 条", str(msg), msg)
        # 收件箱逐字节没变
        self.assertEqual(inbox.read_bytes(), before_bytes)
        # 已结案的 m1/m2 消失；m3/m5、启动、备份仍在
        left = self._failed_rows(p)
        left_delivery_msgs = sorted(it.get("message_id") for it in left if it["failure_kind"] == "delivery")
        self.assertEqual(left_delivery_msgs, ["m3", "m5"])
        kinds = sorted(it["failure_kind"] for it in left)
        self.assertEqual(kinds, ["backup", "delivery", "delivery", "start"])
        ledger = json.loads((self.root / "state" / "pending_center.json").read_text(encoding="utf-8"))
        closed = ledger.get("closed_failures") or []
        self.assertEqual(sorted(x["id"] for x in closed), sorted([delivery["m1"], delivery["m2"]]))
        self.assertTrue(all(x.get("failure_kind") == "delivery" and x.get("resolution") == "closed" for x in closed))
        # 重复点击同一批：全部跳过，不重复登记，不碰收件箱
        msg2 = self._batch_close(items)
        self.assertIn("已结案 0 条", str(msg2), msg2)
        self.assertIn("跳过 6 条", str(msg2), msg2)
        ledger2 = json.loads((self.root / "state" / "pending_center.json").read_text(encoding="utf-8"))
        self.assertEqual(len(ledger2.get("closed_failures") or []), 2)
        self.assertEqual(inbox.read_bytes(), before_bytes)
        # 历史保留，待处理里只显示剩余失败
        self.assertTrue(any(x.get("id") == delivery["m1"] and x.get("resolution") == "closed"
                            for x in self.compute(now=self.now + 10)["history"]))

    def test_failure_close_batch_rejects_bad_format_and_writes_nothing(self):
        p = "p1"
        self.add_agents(p)
        self.add_tasks(p, [])
        self.failed_inbox(p, mid="m1")
        ledger_path = self.root / "state" / "pending_center.json"
        ledger_path.parent.mkdir(parents=True, exist_ok=True)
        seed = {"closed_failures": [{"project": p, "id": "seed", "failure_kind": "delivery",
                                     "dedupe_key": "failed|p1|delivery|seed", "resolution": "closed"}], "other": 1}
        ledger_path.write_text(json.dumps(seed, ensure_ascii=False), encoding="utf-8")
        before = ledger_path.read_bytes()
        bad_payloads = [
            {"act": "pending_failure_close_batch"},
            {"act": "pending_failure_close_batch", "items": "not-a-list"},
            {"act": "pending_failure_close_batch", "items": [{"project": p}]},
            {"act": "pending_failure_close_batch", "items": [{"project": p, "id": ""}]},
            {"act": "pending_failure_close_batch", "items": [{"project": p, "id": "bad id"}]},
            {"act": "pending_failure_close_batch", "items": [{"project": "../x", "id": "abc"}]},
            {"act": "pending_failure_close_batch", "items": ["x"]},
            {"act": "pending_failure_close_batch", "items": [{"project": p, "id": "abc"}] * 501},
        ]
        for payload in bad_payloads:
            with self.subTest(payload=str(payload)[:80]):
                with self.ui.use_project(p):
                    msg = self.ui.action(payload)
                self.assertIn("出错", str(msg), msg)
                self.assertEqual(ledger_path.read_bytes(), before)

    def test_failure_close_batch_keeps_active_ledger_entries_past_200_and_cleans_gone(self):
        p = "p1"
        self.add_agents(p)
        self.add_tasks(p, [])
        mids = [f"m{i}" for i in range(205)]
        for mid in mids:
            self.failed_inbox(p, mid=mid)
        rows = self._failed_rows(p)
        self.assertEqual(len(rows), 205)
        items = [{"project": p, "id": it["id"]} for it in rows]
        msg = self._batch_close(items)
        self.assertIn("已结案 205 条", str(msg), msg)
        self.assertIn("跳过 0 条", str(msg), msg)
        self.assertEqual(self.compute(now=self.now + 10)["counts"]["failed"], 0)
        ledger_path = self.root / "state" / "pending_center.json"
        ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
        closed = ledger.get("closed_failures") or []
        self.assertEqual(len(closed), 205, "原消息仍是 failed 的登记必须全部保留，不能被 200 条截断")
        closed_ids = {x["id"] for x in closed}
        self.assertTrue(all(it["id"] in closed_ids for it in rows))
        # 原消息已不存在的旧登记：下次登记时清理；仍 failed 的登记保留
        inbox = self.pdir(p) / "inbox" / "worker.jsonl"
        lines = [json.loads(x) for x in inbox.read_text(encoding="utf-8").splitlines() if x.strip()]
        gone_id = next(it["id"] for it in rows if it["message_id"] == "m0")
        inbox.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in lines if e.get("id") != "m0"),
                         encoding="utf-8")
        # 预先塞入一条原消息早就不存在的登记，验证会被清理
        stale_id = self.ui._pc_item_id("failed", p, "delivery", "gone-long-ago")
        ledger["closed_failures"].append({"project": p, "id": stale_id,
                                          "dedupe_key": f"failed|{p}|delivery|gone-long-ago",
                                          "category": "failed", "failure_kind": "delivery",
                                          "resolution": "closed"})
        ledger_path.write_text(json.dumps(ledger, ensure_ascii=False), encoding="utf-8")
        self.failed_inbox(p, mid="m-new")
        new_row = next(it for it in self._failed_rows(p) if it.get("message_id") == "m-new")
        msg2 = self._batch_close([{"project": p, "id": new_row["id"]}])
        self.assertIn("已结案 1 条", str(msg2), msg2)
        ledger2 = json.loads(ledger_path.read_text(encoding="utf-8"))
        closed2 = ledger2.get("closed_failures") or []
        closed2_ids = {x["id"] for x in closed2}
        self.assertNotIn(gone_id, closed2_ids)
        self.assertNotIn(stale_id, closed2_ids)
        self.assertIn(new_row["id"], closed2_ids)
        self.assertTrue(all(it["id"] in closed2_ids for it in rows if it["message_id"] != "m0"))
        self.assertEqual(len(closed2_ids), 205)
        # 旧失败不会因为登记被截断而重新出现在待处理
        self.assertEqual(self.compute(now=self.now + 20)["counts"]["failed"], 0)

    def _close_three_delivery(self, p="p1"):
        self.add_agents(p)
        self.add_tasks(p, [])
        for mid in ("m1", "m2", "m3"):
            self.failed_inbox(p, mid=mid)
        rows = self._failed_rows(p)
        msg = self._batch_close([{"project": p, "id": it["id"]} for it in rows])
        self.assertIn("已结案 3 条", str(msg), msg)
        ledger_path = self.root / "state" / "pending_center.json"
        ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
        ids = {x["id"] for x in ledger.get("closed_failures") or []}
        self.assertEqual(len(ids), 3)
        return ledger_path, ledger, ids

    def test_failure_close_trim_keeps_registrations_on_bad_bytes_or_bad_line(self):
        p = "p1"
        _, ledger, ids = self._close_three_delivery(p)
        inbox = self.pdir(p) / "inbox" / "worker.jsonl"
        good = inbox.read_bytes()
        try:
            # 收件箱有坏字节（无法 UTF-8 解码）不能当成消息已不存在
            inbox.write_bytes(good + b"\xff\xfe\n")
            kept = self.ui._pc_trim_closed_failures(ledger["closed_failures"])
            self.assertEqual({x["id"] for x in kept}, ids)
            # 坏行（无法解析 JSON）同样按读取失败算，登记原样保留
            inbox.write_bytes(good + b"not-a-json-line\n")
            kept2 = self.ui._pc_trim_closed_failures(ledger["closed_failures"])
            self.assertEqual({x["id"] for x in kept2}, ids)
            # 文件可读且消息仍在：仍 failed 的登记也保留
            inbox.write_bytes(good)
            kept3 = self.ui._pc_trim_closed_failures(ledger["closed_failures"])
            self.assertEqual({x["id"] for x in kept3}, ids)
        finally:
            inbox.write_bytes(good)

    def test_failure_close_trim_keeps_registrations_on_permission_error(self):
        p = "p1"
        _, ledger, ids = self._close_three_delivery(p)
        inbox = self.pdir(p) / "inbox" / "worker.jsonl"
        self.ui._JSONL_CACHE.clear()
        os.chmod(inbox, 0)
        try:
            kept = self.ui._pc_trim_closed_failures(ledger["closed_failures"])
            self.assertEqual({x["id"] for x in kept}, ids, "文件临时无权限时不能清掉结案登记")
        finally:
            os.chmod(inbox, 0o600)
        # 收件箱目录临时无权限也不能当成消息已不存在
        self.ui._JSONL_CACHE.clear()
        os.chmod(inbox.parent, 0)
        try:
            kept2 = self.ui._pc_trim_closed_failures(ledger["closed_failures"])
            self.assertEqual({x["id"] for x in kept2}, ids, "收件箱目录无权限时不能清掉结案登记")
        finally:
            os.chmod(inbox.parent, 0o755)

    def test_jsonl_cache_does_not_cache_read_errors_and_recovers(self):
        p = self.pdir("p1") / "inbox" / "cache-test.jsonl"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"id": "a", "status": "queued"}) + "\n", encoding="utf-8")
        try:
            rows, bad, err = self.ui._jsonl_file_cached(p)
            self.assertEqual((len(rows), bad, err), (1, False, ""))
            self.assertIn(str(p), self.ui._JSONL_CACHE)
            # 换成新文件（签名变了）但临时无权限：读取出错，不能写缓存，也要清掉旧条目
            p.unlink()
            p.write_text(json.dumps({"id": "b", "status": "queued"}) + "\n" + "\n", encoding="utf-8")
            os.chmod(p, 0)
            rows2, bad2, err2 = self.ui._jsonl_file_cached(p)
            self.assertEqual(rows2, [])
            self.assertTrue(err2)
            self.assertNotIn(str(p), self.ui._JSONL_CACHE, "读取错误不能写缓存，旧条目要清掉")
        finally:
            os.chmod(p, 0o600)
        rows3, bad3, err3 = self.ui._jsonl_file_cached(p)
        self.assertEqual((len(rows3), bad3, err3), (1, False, ""), "权限恢复后同 inode/mtime/size 也要重新读到")
        self.assertEqual(rows3[0].get("id"), "b")
        # 坏行仍是解析结果（可缓存），与读取错误分开
        p.write_text('{"id":"b","status":"queued"}\nnot-a-json\n', encoding="utf-8")
        rows4, bad4, err4 = self.ui._jsonl_file_cached(p)
        self.assertEqual((len(rows4), bad4, err4), (1, True, ""))

    def test_failure_close_trim_keeps_registrations_when_project_archived(self):
        p = "p1"
        _, ledger, ids = self._close_three_delivery(p)
        reg = self.h.projects.load()
        reg["projects"][p]["status"] = "archived"
        self.h.projects.save(reg)
        try:
            self.assertNotIn(p, [r["name"] for r in self.ui._pc_project_refs()])
            kept = self.ui._pc_trim_closed_failures(ledger["closed_failures"])
            self.assertEqual({x["id"] for x in kept}, ids, "项目已归档（不在活动列表）时登记原样保留")
        finally:
            reg = self.h.projects.load()
            reg["projects"][p]["status"] = "active"
            self.h.projects.save(reg)

    def test_failure_close_batch_http_requires_token_and_origin(self):
        p = "p1"
        self.add_agents(p)
        self.add_tasks(p, [])
        self.ui.TOKEN = "test-panel-token"
        srv = ThreadingHTTPServer(("127.0.0.1", 0), self.ui.H)
        self.ui.srv = srv
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            base = f"http://127.0.0.1:{srv.server_address[1]}"
            body = json.dumps({"act": "pending_failure_close_batch", "project": p,
                               "items": [{"project": p, "id": "missing-id"}]}).encode()
            def post(headers):
                req = urllib.request.Request(base + "/api/act", data=body, method="POST", headers=headers)
                try:
                    with urllib.request.urlopen(req, timeout=5) as r:
                        return r.status, r.read().decode("utf-8")
                except urllib.error.HTTPError as e:
                    text = e.read().decode("utf-8")
                    e.close()
                    return e.code, text
            code, _ = post({"Content-Type": "application/json", "Origin": base})
            self.assertEqual(code, 403, "没有口令必须拒绝")
            code, _ = post({"Content-Type": "application/json", "X-UI-Token": "test-panel-token",
                            "Origin": "http://evil.example"})
            self.assertEqual(code, 403, "来源不对必须拒绝")
            code, raw = post({"Content-Type": "application/json", "X-UI-Token": "test-panel-token",
                              "Origin": base})
            self.assertEqual(code, 200, raw)
            j = json.loads(raw)
            self.assertIn("已结案 0 条", j.get("msg") or "")
            self.assertIn("跳过 1 条", j.get("msg") or "")
        finally:
            try:
                srv.shutdown(); srv.server_close()
            except Exception:
                pass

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
                  "缺少快照代次", "全部结案", "投递失败", "编号格式不对", "一次最多结案 {} 条",
                  "已结案 {} 条，跳过 {} 条", "确定结案当前列出的 {} 条消息投递失败吗？\n只是不再显示，原记录保留，不会重发。"):
            self.assertIn(k, en)


if __name__ == "__main__":
    unittest.main()
