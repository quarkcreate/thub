"""v2.12.0 Wave 2 后端：hubtimeline + /api/timeline + timeline_read + task_add/task_update。"""
import json
import os
import stat
import threading
import time
import unittest
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import util

HT = util.load_module(util.ROOT / "hubtimeline.py")


class TimelineModuleTest(unittest.TestCase):
    def setUp(self):
        self.tmp, self.env = util.isolated_env()
        self.state = self.tmp / "state"

    def tearDown(self):
        util.safe_rmtree(self.tmp)

    def append(self, event=None, **kw):
        return HT.append_event(self.state, event, **kw)

    def test_append_fields_permissions_and_validation(self):
        self.assertFalse((self.state / "timeline.jsonl").exists())
        e1 = self.append(source="worker", kind="start", task_id=1, round=1, summary="开始")
        e2 = self.append({"source": "boss", "kind": "progress", "task_id": 1,
                          "round": 1, "summary": "进度"})
        self.assertNotEqual(e1["id"], e2["id"])
        for e in (e1, e2):
            for k in ("id", "ts", "source", "kind", "task_id", "round", "valid", "summary", "read"):
                self.assertIn(k, e)
            self.assertTrue(e["ts"])
            self.assertTrue(e["valid"])
            self.assertFalse(e["read"])
        self.assertEqual((e1["source"], e1["kind"], e1["task_id"], e1["summary"]),
                         ("worker", "start", 1, "开始"))
        p = self.state / "timeline.jsonl"
        self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o600)
        lock = self.state / ".timeline.lock"
        self.assertTrue(lock.exists())
        self.assertEqual(stat.S_IMODE(os.stat(lock).st_mode), 0o600)
        before = p.read_text(encoding="utf-8")
        with self.assertRaises(HT.TimelineError):
            self.append(kind="bogus", task_id=1, summary="bad")
        self.assertEqual(p.read_text(encoding="utf-8"), before)
        # 文件路径与目录路径都支持
        e3 = HT.append_event(state_dir=self.state) if False else None
        self.assertIsNone(e3)
        e4 = HT.append_event(p, source="w", kind="blocked", task_id=2, round=1, summary="卡住")
        self.assertEqual(len(HT.read_events(self.state)), 3)
        self.assertEqual(HT.read_events(self.state)[-1]["id"], e4["id"])

    def test_new_round_delivery_supersedes_old_deliver_only(self):
        d1 = self.append(source="w", kind="deliver", task_id=7, round=1, summary="v1")
        other = self.append(source="w", kind="deliver", task_id=8, round=1, summary="other")
        prog = self.append(source="w", kind="progress", task_id=7, round=2, summary="work")
        d2 = self.append(source="w", kind="deliver", task_id=7, round=2, summary="v2")
        evs = {e["id"]: e for e in HT.read_events(self.state)}
        self.assertFalse(evs[d1["id"]]["valid"])
        self.assertEqual(evs[d1["id"]]["superseded_by"], d2["id"])
        self.assertTrue(evs[d2["id"]]["valid"])
        self.assertTrue(evs[other["id"]]["valid"])
        self.assertTrue(evs[prog["id"]]["valid"])
        # 标记已读重写后 supersede 标记与失效状态仍保留
        self.assertEqual(HT.mark_read(self.state, d2["id"]), 1)
        evs2 = {e["id"]: e for e in HT.read_events(self.state)}
        self.assertFalse(evs2[d1["id"]]["valid"])
        self.assertEqual(evs2[d1["id"]]["superseded_by"], d2["id"])
        self.assertTrue(evs2[d2["id"]]["read"])
        # 同任务同轮后到的交付也视为新交付（旧版失效）
        d3 = self.append(source="w", kind="deliver", task_id=7, round=2, summary="v2-fix")
        evs3 = {e["id"]: e for e in HT.read_events(self.state)}
        self.assertFalse(evs3[d2["id"]]["valid"])
        self.assertTrue(evs3[d3["id"]]["valid"])

    def test_bad_lines_are_skipped(self):
        self.state.mkdir(parents=True, exist_ok=True)
        p = self.state / "timeline.jsonl"
        good = {"id": "good1", "ts": "2026-12-31 10:00:00", "source": "s",
                "kind": "review", "task_id": 1, "round": 1, "valid": True,
                "summary": "ok", "read": False}
        raw = (b"{broken json\n"
               b"\xff\xfe\n"
               b"[]\n"
               b'{"not":"event"}\n'
               b'{"id":"badkind","kind":"nope"}\n'
               + (json.dumps(good, ensure_ascii=False) + "\n").encode("utf-8")
               + b'{"id":"tail","kind":"start"')  # 半行/截断
        p.write_bytes(raw)
        evs = HT.read_events(self.state)
        self.assertEqual([e["id"] for e in evs], ["good1"])
        e2 = self.append(source="w", kind="progress", task_id=1, round=2, summary="later")
        evs2 = HT.read_events(self.state)
        self.assertEqual([e["id"] for e in evs2], ["good1", e2["id"]])
        self.assertEqual(HT.mark_read_all(self.state), 2)
        self.assertEqual(HT.unread_count(self.state), 0)

    def test_filters_unread_and_mark_read(self):
        a = self.append(source="a", kind="start", task_id=1, round=1, summary="s")
        b = self.append(source="a", kind="deliver", task_id=1, round=1, summary="d")
        c = self.append(source="b", kind="review", task_id=2, round=1, summary="r")
        self.assertEqual([e["id"] for e in HT.read_events(self.state, kind="deliver")], [b["id"]])
        self.assertEqual(len(HT.read_events(self.state, kind=["start", "review"])), 2)
        self.assertEqual(len(HT.read_events(self.state, unread=True)), 3)
        self.assertEqual(len(HT.read_events(self.state, task_id=1)), 2)
        self.assertEqual(HT.mark_read(self.state, b["id"]), 1)
        self.assertEqual(HT.mark_read(self.state, b["id"]), 0)
        self.assertEqual(HT.mark_read(self.state, "missing"), 0)
        self.assertEqual(len(HT.read_events(self.state, unread=True)), 2)
        self.assertEqual(HT.unread_count(self.state), 2)
        self.assertEqual(HT.mark_read_all(self.state), 2)
        self.assertEqual(HT.mark_read_all(self.state), 0)
        self.assertEqual(HT.unread_count(self.state), 0)
        self.assertEqual(len(HT.read_events(self.state, unread=True)), 0)
        with self.assertRaises(HT.TimelineError):
            HT.read_events(self.state, kind="bogus")

    def test_fchmod_failure_raises_and_keeps_file_content(self):
        self.append(source="a", kind="start", task_id=1, round=1, summary="orig")
        p = self.state / "timeline.jsonl"
        before = p.read_bytes()
        # 锁文件 fchmod 失败：直接抛错，不进入写入
        with mock.patch.object(HT.os, "fchmod", side_effect=OSError(1, "denied")):
            with self.assertRaises(HT.TimelineError):
                HT.append_event(self.state, source="a", kind="progress", task_id=1,
                                round=1, summary="new-lock")
        self.assertEqual(p.read_bytes(), before)
        # 时间线文件 fchmod 失败：锁文件成功后仍必须抛错，内容保持原样
        with mock.patch.object(HT.os, "fchmod", side_effect=[None, OSError(1, "denied")]):
            with self.assertRaises(HT.TimelineError):
                HT.append_event(self.state, source="a", kind="progress", task_id=1,
                                round=1, summary="new-file")
        self.assertEqual(p.read_bytes(), before)

    def test_concurrent_append_no_lost_or_corrupt_lines(self):
        n_threads, per = 8, 12
        def worker(i):
            ids = []
            for j in range(per):
                ev = HT.append_event(self.state, source=f"w{i}", kind="progress",
                                     task_id=i, round=j + 1, summary=f"{i}-{j}")
                ids.append(ev["id"])
            return ids
        with ThreadPoolExecutor(max_workers=n_threads) as ex:
            all_ids = [x for ids in ex.map(worker, range(n_threads)) for x in ids]
        self.assertEqual(len(all_ids), n_threads * per)
        self.assertEqual(len(set(all_ids)), n_threads * per)
        evs = HT.read_events(self.state)
        self.assertEqual(len(evs), n_threads * per)
        self.assertEqual({e["id"] for e in evs}, set(all_ids))
        p = self.state / "timeline.jsonl"
        lines = [l for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]
        self.assertEqual(len(lines), n_threads * per)
        for l in lines:
            self.assertIsInstance(json.loads(l), dict)
        self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o600)


class Wave2ApiBase(unittest.TestCase):
    def setUp(self):
        self.saved = dict(os.environ)
        self.tmp, env = util.isolated_env(HUB_DELIVERD_AUTO="0")
        self.env = env
        for k, v in env.items():
            os.environ[k] = str(v)
        self.ui = util.load_module(util.ROOT / "ui.py", env)
        self.ui.MULTI = True
        self.ui.PROJECT = "alpha"
        self.root = self.tmp
        self.projects = {}
        for pname in ("hq", "alpha", "beta"):
            d = self.root / "projects" / pname
            (d / "state").mkdir(parents=True, exist_ok=True)
            (d / "inbox").mkdir(parents=True, exist_ok=True)
            self.projects[pname] = {"name": pname, "title": pname, "status": "active",
                                    "dir": str(d), "session": f"hub-{pname}"}
        (self.root / "projects.json").write_text(
            json.dumps({"projects": self.projects}, ensure_ascii=False), encoding="utf-8")
        for pname in ("hq", "alpha", "beta"):
            d = self.root / "projects" / pname
            (d / "agents.json").write_text(
                json.dumps({"boss": None, "agents": {}}, ensure_ascii=False), encoding="utf-8")
        self.home = self.root / "projects" / "alpha"
        self.ui.HOME = self.home
        self.ui.TOKEN = "test-token"
        self.ui.pane_pids = lambda: {}
        self.ui.cli_running = lambda n, p=None: False
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), self.ui.H)
        self.th = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.th.start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def tearDown(self):
        try:
            self.ui.PTY_MANAGER.close_all()
        except Exception:
            pass
        self.srv.shutdown()
        self.srv.server_close()
        self.th.join(timeout=2)
        os.environ.clear()
        os.environ.update(self.saved)
        util.safe_rmtree(self.tmp)

    def write_tasks(self, project, tasks, nxt=None):
        p = self.root / "projects" / project / "tasks.json"
        data = {"next": nxt if nxt is not None else len(tasks) + 1, "items": tasks}
        raw = json.dumps(data, ensure_ascii=False)
        p.write_text(raw, encoding="utf-8")
        return p, raw

    def get(self, path, token="test-token"):
        h = {"X-UI-Token": token} if token is not None else {}
        req = urllib.request.Request(self.base + path, headers=h)
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                return r.status, json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")
            code = e.code
            e.close()
            try:
                body = json.loads(body)
            except ValueError:
                pass
            return code, body

    def post(self, body, token="test-token", origin="http://127.0.0.1"):
        h = {"Content-Type": "application/json"}
        if origin is not None:
            h["Origin"] = origin
        if token is not None:
            h["X-UI-Token"] = token
        req = urllib.request.Request(self.base + "/api/act", data=json.dumps(body).encode(),
                                     method="POST", headers=h)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")
            code = e.code
            e.close()
            try:
                body = json.loads(body)
            except ValueError:
                pass
            return code, body


class TimelineApiTest(Wave2ApiBase):
    def state_dir(self, project="alpha"):
        return self.root / "projects" / project / "state"

    def test_get_timeline_readonly_filters_and_lazy_load(self):
        state = self.state_dir()
        e1 = HT.append_event(state, source="w", kind="start", task_id=1, round=1, summary="开始")
        e2 = HT.append_event(state, source="w", kind="deliver", task_id=1, round=1, summary="交付")
        e3 = HT.append_event(state, source="w", kind="review", task_id=1, round=1, summary="验收")
        HT.mark_read(state, e1["id"])
        self.assertIsNone(self.ui._TIMELINE_CACHE["mod"])
        # /api/state 不加载时间线模块
        with mock.patch.object(self.ui, "_load_module",
                               side_effect=AssertionError("status must not load timeline")):
            code, j = self.get("/api/state?project=alpha")
        self.assertEqual(code, 200)
        self.assertIsNone(self.ui._TIMELINE_CACHE["mod"])
        code, j = self.get("/api/timeline?project=alpha")
        self.assertEqual(code, 200, j)
        self.assertTrue(j["ok"])
        self.assertEqual(j["project"], "alpha")
        self.assertEqual([x["id"] for x in j["items"]],
                         [e1["id"], e2["id"], e3["id"]])
        self.assertEqual([x["id"] for x in j["events"]], [e1["id"], e2["id"], e3["id"]])
        self.assertEqual(j["unread"], 2)
        self.assertIsNotNone(self.ui._TIMELINE_CACHE["mod"])
        # 再次调用复用缓存
        with mock.patch.object(self.ui, "_load_module",
                               side_effect=AssertionError("should reuse timeline module")):
            code, j = self.get("/api/timeline?project=alpha&kind=deliver")
        self.assertEqual(code, 200)
        self.assertEqual([x["id"] for x in j["items"]], [e2["id"]])
        code, j = self.get("/api/timeline?project=alpha&unread=1")
        self.assertEqual(code, 200)
        self.assertEqual({x["id"] for x in j["items"]}, {e2["id"], e3["id"]})
        code, j = self.get("/api/timeline?project=alpha&kind=start,review")
        self.assertEqual(code, 200)
        self.assertEqual({x["id"] for x in j["items"]}, {e1["id"], e3["id"]})
        code, j = self.get("/api/timeline?project=alpha&kind=nope")
        self.assertEqual(code, 400)
        self.assertFalse(j["ok"])
        code, _ = self.get("/api/timeline?project=missing")
        self.assertEqual(code, 404)
        code, _ = self.get("/api/timeline?project=alpha", token=None)
        self.assertEqual(code, 403)
        # 只读：缺失文件时不创建 timeline.jsonl / 锁文件
        beta_state = self.state_dir("beta")
        for f in ("timeline.jsonl", ".timeline.lock"):
            try:
                (beta_state / f).unlink()
            except FileNotFoundError:
                pass
        code, j = self.get("/api/timeline?project=beta")
        self.assertEqual(code, 200)
        self.assertEqual(j["items"], [])
        self.assertFalse((beta_state / "timeline.jsonl").exists())
        self.assertFalse((beta_state / ".timeline.lock").exists())

    def test_post_timeline_read_single_and_all(self):
        state = self.state_dir()
        e1 = HT.append_event(state, source="w", kind="progress", task_id=1, round=1, summary="a")
        e2 = HT.append_event(state, source="w", kind="deliver", task_id=1, round=1, summary="b")
        code, j = self.post({"act": "timeline_read", "project": "alpha", "id": e1["id"]})
        self.assertEqual(code, 200, j)
        self.assertTrue(j["ok"], j)
        self.assertIn("已标记已读", str(j["msg"]))
        evs = {x["id"]: x for x in HT.read_events(state)}
        self.assertTrue(evs[e1["id"]]["read"])
        self.assertFalse(evs[e2["id"]]["read"])
        code, j = self.post({"act": "timeline_read", "project": "alpha", "all": True})
        self.assertEqual(code, 200, j)
        self.assertTrue(j["ok"], j)
        self.assertIn("已标记已读", str(j["msg"]))
        self.assertEqual(HT.unread_count(state), 0)
        code, j = self.post({"act": "timeline_read", "project": "alpha"})
        self.assertEqual(code, 200)
        self.assertIn("缺少事件 id", str(j["msg"]))
        code, j = self.post({"act": "timeline_read", "project": "alpha", "id": "missing"})
        self.assertEqual(code, 200)
        self.assertIn("没有这条未读事件", str(j["msg"]))


class TaskPersistApiTest(Wave2ApiBase):
    def test_task_add_persists_workspace_mode_and_depends_on(self):
        p, _ = self.write_tasks("alpha", [
            {"id": 1, "title": "A", "status": "完成", "notes": [], "reviews": []}], nxt=2)
        code, j = self.post({"act": "task_add", "project": "alpha", "title": "B",
                             "workspace_mode": "worktree", "depends_on": [1]})
        self.assertEqual(code, 200, j)
        self.assertTrue(j["ok"], j)
        self.assertIn("#2", str(j["msg"]))
        data = json.loads(p.read_text(encoding="utf-8"))
        t2 = next(t for t in data["items"] if t["id"] == 2)
        self.assertEqual(t2["workspace_mode"], "worktree")
        self.assertEqual(t2["depends_on"], [1])
        # default 模式不写入无意义的 workspace_mode；依赖为空不写 depends_on
        code, j = self.post({"act": "task_add", "project": "alpha", "title": "C",
                             "workspace_mode": "default", "depends_on": []})
        self.assertEqual(code, 200, j)
        self.assertTrue(j["ok"], j)
        data = json.loads(p.read_text(encoding="utf-8"))
        t3 = next(t for t in data["items"] if t["id"] == 3)
        self.assertNotIn("workspace_mode", t3)
        self.assertNotIn("depends_on", t3)

    def test_task_add_rejects_unknown_self_cycle_and_bad_mode_without_changes(self):
        p, raw = self.write_tasks("alpha", [
            {"id": 1, "title": "A", "status": "待办", "depends_on": [], "notes": []}], nxt=2)
        for body in (
            {"act": "task_add", "project": "alpha", "title": "x", "depends_on": [999]},
            {"act": "task_add", "project": "alpha", "title": "x", "depends_on": [2]},
            {"act": "task_add", "project": "alpha", "title": "x", "workspace_mode": "bogus"},
            {"act": "task_add", "project": "alpha", "title": "x", "depends_on": "bad"},
        ):
            code, j = self.post(body)
            self.assertEqual(code, 200, (body, j))
            self.assertFalse(j["ok"], (body, j))
            self.assertEqual(p.read_text(encoding="utf-8"), raw, body)
        # 环：已有 2 依赖 1、3 依赖 2；加 4 依赖 3 本身不成环，但把新任务设成被依赖不可能；
        # 用已有图中含环的数据时 task_add 也 fail-closed
        p2, raw2 = self.write_tasks("alpha", [
            {"id": 1, "title": "A", "status": "待办", "depends_on": [2]},
            {"id": 2, "title": "B", "status": "待办", "depends_on": [1]}], nxt=3)
        code, j = self.post({"act": "task_add", "project": "alpha", "title": "x"})
        self.assertEqual(code, 200, j)
        self.assertFalse(j["ok"], j)
        self.assertEqual(p2.read_text(encoding="utf-8"), raw2)

    def test_task_lock_symlink_not_truncated_and_fails_closed(self):
        p, raw = self.write_tasks("alpha", [
            {"id": 1, "title": "A", "status": "待办", "depends_on": [], "notes": []}], nxt=2)
        victim = self.home / "victim.txt"
        victim.write_text("KEEP\n", encoding="utf-8")
        lock = self.home / ".lock"
        if lock.exists() or lock.is_symlink():
            lock.unlink()
        os.symlink(victim, lock)
        for body in (
            {"act": "task_update", "project": "alpha", "id": 1, "workspace_mode": "worktree"},
            {"act": "task_add", "project": "alpha", "title": "B", "workspace_mode": "worktree"},
        ):
            code, j = self.post(body)
            self.assertEqual(code, 200, (body, j))
            self.assertFalse(j["ok"], (body, j))
            self.assertIn("出错", str(j["msg"]), (body, j))
            self.assertEqual(p.read_text(encoding="utf-8"), raw)
            self.assertEqual(victim.read_text(encoding="utf-8"), "KEEP\n")
            self.assertTrue(os.path.islink(lock))
            self.assertTrue(lock.is_symlink())

    def test_task_add_concurrent_update_cycle_revalidated_under_lock(self):
        p, _ = self.write_tasks("alpha", [
            {"id": 1, "title": "A", "status": "待办", "depends_on": [], "notes": []},
            {"id": 2, "title": "B", "status": "待办", "depends_on": [], "notes": []},
        ], nxt=3)
        orig_sh = self.ui.sh

        def fake_sh(*a, **kw):
            if a and a[0] == self.ui.HUB and a[1:3] == ("task", "add"):
                # 模拟 hub 创建 #3 之后、task_add 落字段之前，另一个 task_update 让 #1 依赖 #3
                data = json.loads(p.read_text(encoding="utf-8"))
                data["items"].append({"id": 3, "title": "C", "owner": None, "status": "待办",
                                      "by": "我", "created": "2026-12-31 10:00:00",
                                      "notes": [], "reviews": []})
                data["next"] = 4
                p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
                msg = self.ui._task_update_action(
                    {"act": "task_update", "project": "alpha", "id": 1, "depends_on": [3]})
                self.assertTrue(str(msg).startswith("任务 #"), msg)
                return "任务 #3 已建"
            return orig_sh(*a, **kw)

        self.ui.sh = fake_sh
        try:
            msg = self.ui.action({"act": "task_add", "project": "alpha", "title": "C",
                                  "workspace_mode": "worktree", "depends_on": [1]})
        finally:
            self.ui.sh = orig_sh
        self.assertTrue(str(msg).startswith("出错："), msg)
        self.assertIn("部分创建", str(msg), msg)
        self.assertIn("未保存", str(msg), msg)
        data = json.loads(p.read_text(encoding="utf-8"))
        t1 = next(t for t in data["items"] if t["id"] == 1)
        t3 = next(t for t in data["items"] if t["id"] == 3)
        self.assertEqual(t1["depends_on"], [3])
        self.assertNotIn("depends_on", t3)
        self.assertNotIn("workspace_mode", t3)

    def test_task_update_valid_and_rejections_are_fail_closed(self):
        p, raw = self.write_tasks("alpha", [
            {"id": 1, "title": "A", "status": "待办", "depends_on": [], "notes": []},
            {"id": 2, "title": "B", "status": "待办", "depends_on": [1], "notes": []},
        ], nxt=3)
        code, j = self.post({"act": "task_update", "project": "alpha", "id": 1,
                             "workspace_mode": "readonly", "depends_on": []})
        self.assertEqual(code, 200, j)
        self.assertTrue(j["ok"], j)
        self.assertIn("已保存", str(j["msg"]))
        data = json.loads(p.read_text(encoding="utf-8"))
        t1 = next(t for t in data["items"] if t["id"] == 1)
        self.assertEqual(t1["workspace_mode"], "readonly")
        self.assertNotIn("depends_on", t1)
        before = p.read_text(encoding="utf-8")
        bad_bodies = [
            {"act": "task_update", "project": "alpha", "id": 1, "depends_on": [99]},
            {"act": "task_update", "project": "alpha", "id": 1, "depends_on": [1]},
            {"act": "task_update", "project": "alpha", "id": 1, "depends_on": [2]},  # 环 1->2->1
            {"act": "task_update", "project": "alpha", "id": 1, "workspace_mode": "nope"},
            {"act": "task_update", "project": "alpha", "id": 999, "workspace_mode": "worktree"},
            {"act": "task_update", "project": "alpha", "id": 1},
            {"act": "task_update", "project": "alpha", "id": 1, "depends_on": {"x": 1}},
        ]
        for body in bad_bodies:
            code, j = self.post(body)
            self.assertEqual(code, 200, (body, j))
            self.assertFalse(j["ok"], (body, j))
            self.assertEqual(p.read_text(encoding="utf-8"), before, body)
        # default 清除 workspace_mode
        code, j = self.post({"act": "task_update", "project": "alpha", "id": 1,
                             "workspace_mode": "default"})
        self.assertEqual(code, 200, j)
        self.assertTrue(j["ok"], j)
        data = json.loads(p.read_text(encoding="utf-8"))
        self.assertNotIn("workspace_mode", next(t for t in data["items"] if t["id"] == 1))
        before = p.read_text(encoding="utf-8")
        # 项目归属严格校验：直接在当前项目上下文里传别的项目必须拒绝
        old_proj = self.ui.PROJECT
        try:
            self.ui.PROJECT = "alpha"
            self.ui.HOME = self.home
            msg = self.ui.action({"act": "task_update", "project": "beta", "id": 1,
                                  "workspace_mode": "worktree"})
            self.assertTrue(str(msg).startswith("出错："), msg)
            self.assertIn("项目归属", str(msg))
            self.assertEqual(p.read_text(encoding="utf-8"), before)
        finally:
            self.ui.PROJECT = old_proj
        # HTTP 指定别的项目不会改到 alpha
        code, j = self.post({"act": "task_update", "project": "beta", "id": 1,
                             "workspace_mode": "worktree"})
        self.assertEqual(code, 200, j)
        self.assertFalse(j["ok"], j)
        self.assertEqual(p.read_text(encoding="utf-8"), before)
        # 损坏的 tasks.json fail-closed 不重写
        p.write_text("{broken", encoding="utf-8")
        code, j = self.post({"act": "task_update", "project": "alpha", "id": 1,
                             "workspace_mode": "worktree"})
        self.assertEqual(code, 200, j)
        self.assertFalse(j["ok"], j)
        self.assertEqual(p.read_text(encoding="utf-8"), "{broken")


if __name__ == "__main__":
    unittest.main()
