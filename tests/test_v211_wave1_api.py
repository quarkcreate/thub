"""v2.11.0 Wave 1 T1：/api/state 任务视图只读派生 stage / next_action / worktree_path。"""
import json
import os
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import util


class Wave1ApiBase(unittest.TestCase):
    def setUp(self):
        self.saved = dict(os.environ)
        self.tmp, env = util.isolated_env(HUB_DELIVERD_AUTO="0")
        self.env = env
        for k, v in env.items():
            os.environ[k] = str(v)
        self.ui = util.load_module(util.ROOT / "ui.py", env)
        self.ui.MULTI = False
        self.ui.PROJECT = None
        self.ui.HOME = self.tmp
        self.ui.pane_pids = lambda: {}
        self.ui.cli_running = lambda n, p=None: False
        self.ui.screen = lambda *a, **k: ""
        (self.tmp / "agents.json").write_text(
            json.dumps({"boss": None, "agents": {}}, ensure_ascii=False), encoding="utf-8")
        (self.tmp / "state").mkdir(parents=True, exist_ok=True)
        (self.tmp / "log").mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.saved)
        util.safe_rmtree(self.tmp)

    def write_tasks(self, tasks):
        p = self.tmp / "tasks.json"
        raw = json.dumps({"next": len(tasks) + 1, "items": tasks}, ensure_ascii=False)
        p.write_text(raw, encoding="utf-8")
        return p, raw

    def state_tasks(self, tasks):
        p, raw = self.write_tasks(tasks)
        out = self.ui.state()
        self.assertEqual(p.read_text(encoding="utf-8"), raw, "state() 不得写回 tasks.json")
        return {str(t.get("id")): t for t in out["tasks"] if isinstance(t, dict)}

    def mkdir(self, rel):
        d = self.tmp / rel
        d.mkdir(parents=True, exist_ok=True)
        return d


class StageDerivationTest(Wave1ApiBase):
    def test_all_seven_stages_and_next_actions(self):
        wt = self.mkdir("ws/p1/w1")
        root = self.tmp / "ws"
        tasks = [
            {"id": 1, "title": "todo", "status": "待办", "notes": []},
            {"id": 2, "title": "isolated", "status": "待办", "notes": [],
             "workspace_mode": "worktree",
             "workspace": {"mode": "worktree", "state": "ready", "path": str(wt),
                           "workspace_root": str(root)}},
            {"id": 3, "title": "running", "status": "进行中", "owner": "worker", "notes": []},
            {"id": 4, "title": "diff", "status": "完成", "notes": [], "reviews": [],
             "delivery_round": 1, "snapshot_gen": 1,
             "delivery_snapshot": {"mode": "git", "gen": 1, "diff_chars": 42,
                                   "ts": "2026-12-30 10:00:00"}},
            {"id": 5, "title": "rework", "status": "完成", "notes": [],
             "delivery_round": 1, "snapshot_gen": 1,
             "delivery_snapshot": {"mode": "git", "gen": 1, "diff_chars": 10},
             "reviews": [{"round": 1, "gen": 1, "reviewer": "boss",
                          "verdict": "rework", "reason": "按钮双击"}]},
            {"id": 6, "title": "review", "status": "完成", "notes": [], "reviews": [],
             "delivery_round": 1},
            {"id": 7, "title": "done", "status": "完成", "notes": [],
             "delivery_round": 1, "snapshot_gen": 1,
             "reviews": [{"round": 1, "gen": 1, "reviewer": "boss", "verdict": "accept"}],
             "workspace_mode": "worktree",
             "workspace": {"mode": "worktree", "state": "ready", "path": str(wt),
                           "workspace_root": str(root)}},
        ]
        got = self.state_tasks(tasks)
        expected = {
            "1": ("todo", "isolate"),
            "2": ("isolated", "start"),
            "3": ("running", "none"),
            "4": ("diff", "view_diff"),
            "5": ("rework", "rework"),
            "6": ("review", "review"),
            "7": ("done", "merge_or_keep"),
        }
        for tid, (stage, action) in expected.items():
            row = got[tid]
            self.assertEqual((row["stage"], row["next_action"]), (stage, action), row)
            self.assertIn("worktree_path", row)
        self.assertEqual(got["2"]["worktree_path"], str(wt))
        self.assertEqual(got["7"]["worktree_path"], str(wt))
        self.assertEqual(got["1"]["worktree_path"], "")

    def test_todo_worktree_mode_offers_isolate_and_done_without_worktree_none(self):
        got = self.state_tasks([
            {"id": 1, "title": "needs isolate", "status": "待办", "workspace_mode": "worktree"},
            {"id": 2, "title": "done plain", "status": "完成", "reviews": [
                {"round": 1, "gen": 1, "reviewer": "boss", "verdict": "accept"}]},
            {"id": 3, "title": "assigned shared", "status": "已分配",
             "workspace": {"mode": "shared", "state": "ready", "path": str(self.tmp)}},
        ])
        self.assertEqual((got["1"]["stage"], got["1"]["next_action"]), ("todo", "isolate"))
        self.assertEqual((got["2"]["stage"], got["2"]["next_action"]), ("done", "none"))
        self.assertEqual((got["3"]["stage"], got["3"]["next_action"]), ("isolated", "start"))
        self.assertEqual(got["3"]["worktree_path"], "")

    def test_legacy_tasks_missing_fields_still_work(self):
        got = self.state_tasks([
            {"id": 1, "title": "old", "status": "待办"},
            {"id": 2, "title": "old accept", "status": "完成", "owner": "worker",
             "notes": ["2026-12-30 10:00:00 boss: 验收通过"]},
            {"id": 3, "title": "old rework", "status": "完成", "owner": "worker",
             "done_ts": "2026-12-30 10:00:00",
             "notes": ["2026-12-30 11:00:00 boss: 返工：请补测试"]},
            {"id": 4, "title": "old weird", "status": None,
             "workspace": "not-a-dict", "reviews": "bad", "notes": "bad"},
        ])
        self.assertEqual((got["1"]["stage"], got["1"]["next_action"], got["1"]["worktree_path"]),
                         ("todo", "isolate", ""))
        self.assertEqual((got["2"]["stage"], got["2"]["next_action"]), ("done", "none"))
        self.assertEqual((got["3"]["stage"], got["3"]["next_action"]), ("rework", "rework"))
        for tid in ("1", "2", "3", "4"):
            self.assertIn(got[tid]["stage"],
                          ("todo", "isolated", "running", "diff", "rework", "review", "done"))
            self.assertIsInstance(got[tid]["next_action"], str)
            self.assertIsInstance(got[tid]["worktree_path"], str)
        self.assertEqual(got["4"]["worktree_path"], "")

    def test_stale_accept_does_not_approve_new_delivery_round(self):
        got = self.state_tasks([
            {"id": 1, "title": "new round", "status": "完成", "delivery_round": 2,
             "snapshot_gen": 2,
             "reviews": [{"round": 1, "gen": 1, "reviewer": "boss", "verdict": "accept"}]},
        ])
        self.assertEqual((got["1"]["stage"], got["1"]["next_action"]), ("review", "review"))


class WorktreePathSafetyTest(Wave1ApiBase):
    def test_valid_missing_symlink_file_and_traversal_paths(self):
        wt = self.mkdir("ws/p1/valid")
        root = self.tmp / "ws"
        outside = self.mkdir("outside")
        linked = self.tmp / "linked"
        os.symlink(wt, linked)
        afile = self.tmp / "afile"
        afile.write_text("x", encoding="utf-8")
        bad_parent = self.mkdir("ws2/p1/x")
        cases = [
            ({"mode": "worktree", "state": "ready", "path": str(wt),
              "workspace_root": str(root)}, str(wt)),
            ({"mode": "worktree", "state": "ready", "path": str(self.tmp / "missing")}, ""),
            ({"mode": "worktree", "state": "ready", "path": str(linked)}, ""),
            ({"mode": "worktree", "state": "ready", "path": str(afile)}, ""),
            ({"mode": "worktree", "state": "ready", "path": "relative/path"}, ""),
            ({"mode": "worktree", "state": "ready", "path": str(root / "p1" / ".." / "p1" / "valid")}, ""),
            ({"mode": "worktree", "state": "ready", "path": str(outside),
              "workspace_root": str(root)}, ""),
            ({"mode": "worktree", "state": "ready", "path": str(bad_parent),
              "workspace_root": str(root)}, ""),
            ({"mode": "worktree", "state": "ready", "path": ["bad"]}, ""),
            ({"mode": "shared", "state": "ready", "path": str(wt),
              "workspace_root": str(root)}, ""),
            ({"mode": "readonly", "state": "ready", "path": str(wt)}, ""),
            ({"mode": "worktree", "state": "ready", "path": "/"}, ""),
            ({"mode": "worktree", "state": "ready",
              "path": str(self.mkdir("a\nb"))}, ""),
        ]
        tasks = []
        for i, (ws, _) in enumerate(cases, 1):
            tasks.append({"id": i, "title": f"t{i}", "status": "待办", "workspace": ws})
        got = self.state_tasks(tasks)
        for i, (_ws, want) in enumerate(cases, 1):
            self.assertEqual(got[str(i)]["worktree_path"], want, (i, cases[i - 1][0]))

    def test_http_api_state_exposes_derived_fields(self):
        wt = self.mkdir("ws/p1/http")
        root = self.tmp / "ws"
        p, raw = self.write_tasks([
            {"id": 1, "title": "http", "status": "待办", "workspace_mode": "worktree",
             "workspace": {"mode": "worktree", "state": "ready", "path": str(wt),
                           "workspace_root": str(root)}},
        ])
        self.ui.TOKEN = "test-token"
        srv = ThreadingHTTPServer(("127.0.0.1", 0), self.ui.H)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            url = f"http://127.0.0.1:{srv.server_address[1]}/api/state"
            req = urllib.request.Request(url, headers={"X-UI-Token": "test-token"})
            with urllib.request.urlopen(req, timeout=10) as r:
                j = json.loads(r.read().decode("utf-8"))
                self.assertEqual(r.status, 200)
            t = j["tasks"][0]
            self.assertEqual((t["stage"], t["next_action"], t["worktree_path"]),
                             ("isolated", "start", str(wt)))
            self.assertEqual(p.read_text(encoding="utf-8"), raw)
        finally:
            srv.shutdown()
            srv.server_close()
            th.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
