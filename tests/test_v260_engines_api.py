"""v2.6.0 引擎按需惰性 API（ui.py）：engines/status、task_deps、task_ci、sched_toggle、任务视图透传。"""
import json
import os
import stat
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import util


class EnginesApiBase(unittest.TestCase):
    def setUp(self):
        self.saved = dict(os.environ)
        self.tmp, env = util.isolated_env()
        self.env = env
        for k, v in env.items():
            os.environ[k] = str(v)
        self.ui = util.load_module(util.ROOT / "ui.py", env)
        self.ui.MULTI = True
        self.ui.PROJECT = "alpha"
        self.root = self.tmp
        self.home = self.root / "projects" / "alpha"
        self.projects = {}
        for pname in ("hq", "alpha", "beta"):
            d = self.root / "projects" / pname
            d.mkdir(parents=True, exist_ok=True)
            self.projects[pname] = {"name": pname, "title": pname, "status": "active",
                                    "dir": str(d), "session": f"hub-{pname}"}
        self.write_projects()
        self.write_agents("hq", {"boss": "chief", "agents": {
            "chief": {"kind": "claude", "provider": "claude", "cwd": str(self.root)}}})
        self.write_agents("alpha", {"boss": "boss", "agents": {
            "boss": {"kind": "claude", "provider": "claude", "cwd": str(self.root)},
            "worker": {"kind": "claude", "provider": "claude", "cwd": str(self.root)}}})
        self.write_agents("beta", {"boss": "beta-boss", "agents": {
            "beta-boss": {"kind": "claude", "provider": "claude", "cwd": str(self.root)}}})
        self.ui.HOME = self.home
        self.ui.TOKEN = "test-token"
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

    def write_projects(self):
        (self.root / "projects.json").write_text(
            json.dumps({"projects": self.projects}, ensure_ascii=False), encoding="utf-8")

    def write_agents(self, project, data):
        p = self.root / "projects" / project / "agents.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def write_tasks(self, tasks, project="alpha", raw=None):
        p = self.root / "projects" / project / "tasks.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        text = raw if raw is not None else json.dumps({"next": len(tasks) + 1, "items": tasks},
                                                      ensure_ascii=False)
        p.write_text(text, encoding="utf-8")
        return p

    def get(self, path, token="test-token"):
        h = {}
        if token is not None:
            h["X-UI-Token"] = token
        req = urllib.request.Request(self.base + path, headers=h)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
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
            with urllib.request.urlopen(req, timeout=10) as r:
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

    def write_private(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        os.chmod(path, 0o600)
        return path


class EnginesStatusTest(EnginesApiBase):
    def test_engines_status_is_lazy_read_only_and_lists_all_four(self):
        self.assertEqual(self.ui._ENGINE_CACHE, {})
        tasks = self.write_tasks([{"id": 1, "title": "A"}])
        before = tasks.read_text(encoding="utf-8")
        with mock.patch.object(self.ui, "_load_module",
                               side_effect=AssertionError("status must not import engines")), \
                mock.patch.object(self.ui, "screen",
                                  side_effect=AssertionError("status must not capture screen")):
            code, j = self.get("/api/engines/status?project=alpha")
        self.assertEqual(code, 200, j)
        self.assertTrue(j["ok"])
        self.assertEqual(j["project"], "alpha")
        self.assertEqual(set(j["engines"]), {"worktree", "deps", "ci", "sched"})
        for key, item in j["engines"].items():
            self.assertTrue(item["available"], (key, item))
            self.assertFalse(item["loaded"], key)
            self.assertTrue(item["summary"])
            self.assertTrue(isinstance(item["capabilities"], list) and item["capabilities"])
            self.assertTrue(item["module"].endswith(".py"))
        self.assertEqual(j["engines"]["ci"]["network"], "explicit_only")
        self.assertEqual(j["summary"], {"total": 4, "available": 4, "loaded": 0})
        self.assertEqual(self.ui._ENGINE_CACHE, {})
        self.assertEqual(tasks.read_text(encoding="utf-8"), before)
        # 非法项目 / 缺 token 拒绝
        code, j = self.get("/api/engines/status?project=missing")
        self.assertEqual(code, 404)
        self.assertFalse(j["ok"])
        code, j = self.get("/api/engines/status?project=bad%2Fname")
        self.assertEqual(code, 404)
        code, _ = self.get("/api/engines/status?project=alpha", token=None)
        self.assertEqual(code, 403)

    def test_status_reflects_lazily_loaded_engine(self):
        self.write_tasks([{"id": 1, "title": "A"}])
        self.get("/api/task_deps?project=alpha")
        self.assertIn("deps", self.ui._ENGINE_CACHE)
        self.assertNotIn("ci", self.ui._ENGINE_CACHE)
        self.assertNotIn("sched", self.ui._ENGINE_CACHE)
        self.assertNotIn("worktree", self.ui._ENGINE_CACHE)
        code, j = self.get("/api/engines/status?project=alpha")
        self.assertEqual(code, 200)
        self.assertTrue(j["engines"]["deps"]["loaded"])
        self.assertFalse(j["engines"]["ci"]["loaded"])
        self.assertEqual(j["summary"]["loaded"], 1)


class TaskDepsApiTest(EnginesApiBase):
    def test_task_deps_valid_dag_nodes_and_dependencies(self):
        tasks = [
            {"id": 1, "title": "A", "status": "完成"},
            {"id": 2, "title": "B", "depends_on": [1], "status": "待处理"},
            {"id": 3, "title": "C", "depends_on": ["2"], "workspace_mode": "worktree"},
        ]
        p = self.write_tasks(tasks)
        before = p.read_text(encoding="utf-8")
        self.assertEqual(self.ui._ENGINE_CACHE, {})
        code, j = self.get("/api/task_deps?project=alpha")
        self.assertEqual(code, 200, j)
        self.assertTrue(j["ok"])
        self.assertEqual(j["project"], "alpha")
        self.assertEqual(j["dependencies"], {"1": [], "2": ["1"], "3": ["2"]})
        self.assertEqual([n["id"] for n in j["nodes"]], ["1", "2", "3"])
        self.assertEqual(j["nodes"][1]["depends_on"], ["1"])
        self.assertEqual(j["nodes"][2]["depends_on"], ["2"])
        self.assertEqual(j["nodes"][2]["workspace_mode"], "worktree")
        self.assertEqual(j["order"], ["1", "2", "3"])
        self.assertIsNone(j["cycle"])
        self.assertFalse(j["has_cycle"])
        self.assertEqual(p.read_text(encoding="utf-8"), before)
        self.assertIn("deps", self.ui._ENGINE_CACHE)
        self.assertNotIn("ci", self.ui._ENGINE_CACHE)
        # 缺失 tasks.json 视为空图（旧项目兼容）
        p.unlink()
        code, j = self.get("/api/task_deps?project=alpha")
        self.assertEqual(code, 200)
        self.assertTrue(j["ok"])
        self.assertEqual((j["nodes"], j["dependencies"], j["cycle"]), ([], {}, None))

    def test_task_deps_cycle_reported_with_path(self):
        self.write_tasks([
            {"id": "a", "title": "A", "depends_on": ["b"]},
            {"id": "b", "title": "B", "depends_on": ["a"]},
            {"id": "c", "title": "C", "depends_on": ["a"]},
        ])
        code, j = self.get("/api/task_deps?project=alpha")
        self.assertEqual(code, 200, j)
        self.assertFalse(j["ok"])
        self.assertTrue(j["has_cycle"])
        self.assertEqual(len(j["cycle"]), 3)
        self.assertEqual(j["cycle"][0], j["cycle"][-1])
        self.assertTrue({"a", "b"} <= set(j["cycle"]))
        self.assertIn("依赖环", j["error"])
        self.assertEqual(len(j["nodes"]), 3)
        self.assertIn("a", j["dependencies"])

    def test_task_deps_invalid_and_corrupt_fail_closed(self):
        # 未知依赖 / 重复任务 ID
        self.write_tasks([{"id": 1, "title": "A", "depends_on": ["missing"]}])
        code, j = self.get("/api/task_deps?project=alpha")
        self.assertEqual(code, 400)
        self.assertFalse(j["ok"])
        self.assertIsNone(j["cycle"])
        self.assertIn("missing", j["error"])
        self.write_tasks([{"id": 1}, {"id": 1}])
        code, j = self.get("/api/task_deps?project=alpha")
        self.assertEqual(code, 400)
        self.assertFalse(j["ok"])
        # 损坏 JSON / 类型不对 -> 500 fail-closed，不返回猜测 DAG
        for raw in ("{broken", "[]", '{"items":"bad"}', '{"items":[1,2]}'):
            self.write_tasks([], raw=raw)
            code, j = self.get("/api/task_deps?project=alpha")
            self.assertEqual(code, 500, (raw, j))
            self.assertFalse(j["ok"])
            self.assertTrue(j.get("corrupt"))
            self.assertEqual((j["nodes"], j["dependencies"]), ([], {}))
            self.assertIn("任务数据损坏", j["error"])
            self.assertNotIn("{broken", json.dumps(j, ensure_ascii=False))
        # 非法项目
        code, j = self.get("/api/task_deps?project=unknown")
        self.assertEqual(code, 404)
        self.assertFalse(j["ok"])


class TaskCiApiTest(EnginesApiBase):
    def fake_ci(self, result=None, error=None):
        calls = []

        def fetch_pr_info(repo, pr):
            calls.append((repo, pr))
            if error is not None:
                raise error
            return result if result is not None else {
                "number": pr, "title": "Fix", "state": "OPEN",
                "url": f"https://github.com/{repo}/pull/{pr}",
                "ci_status": "failed",
                "checks": {"status": "failed", "failed": 1, "total": 2,
                           "failures": [{"name": "unit", "description": "boom"}]},
                "failure_summary": "unit: boom",
            }

        return SimpleNamespace(fetch_pr_info=fetch_pr_info), calls

    def test_task_ci_lazy_load_validates_and_returns_redacted_failure(self):
        self.projects["alpha"]["repo"] = "owner/repo"
        self.write_projects()
        fake, calls = self.fake_ci()
        real_load = self.ui._load_module

        def loader(filename, name):
            if filename == "hubci.py":
                return fake
            return real_load(filename, name)

        self.assertEqual(self.ui._ENGINE_CACHE, {})
        with mock.patch.object(self.ui, "_load_module", side_effect=loader) as lm:
            code, j = self.get("/api/task_ci?project=alpha&pr=42")
        self.assertEqual(code, 200, j)
        self.assertTrue(j["ok"])
        self.assertEqual((j["project"], j["repo"], j["pr"]), ("alpha", "owner/repo", 42))
        self.assertEqual((j["ci_status"], j["failure_summary"]), ("failed", "unit: boom"))
        self.assertEqual(j["pr_info"]["number"], 42)
        self.assertEqual(calls, [("owner/repo", 42)])
        self.assertIs(self.ui._ENGINE_CACHE["ci"], fake)
        self.assertEqual(lm.call_args.args, ("hubci.py", "hubci"))
        # 再次查询复用缓存，不再 _load_module
        with mock.patch.object(self.ui, "_load_module",
                               side_effect=AssertionError("should reuse cache")):
            code, j2 = self.get("/api/task_ci?project=alpha&pr=43")
        self.assertEqual(code, 200)
        self.assertEqual(calls[-1], ("owner/repo", 43))
        # 失败脱敏
        fake_bad, calls_bad = self.fake_ci(error=RuntimeError(
            "boom token=ghp_1234567890secret password=hunter2"))
        self.ui._ENGINE_CACHE["ci"] = fake_bad
        code, j = self.get("/api/task_ci?project=alpha&pr=44")
        self.assertEqual(code, 502)
        self.assertFalse(j["ok"])
        self.assertIn("CI 查询失败", j["error"])
        blob = json.dumps(j, ensure_ascii=False)
        for secret in ("ghp_1234567890secret", "hunter2"):
            self.assertNotIn(secret, blob)
        self.assertIn("***", blob)
        # 非法响应形态 fail-closed
        fake_bad2, _ = self.fake_ci(result=[])
        self.ui._ENGINE_CACHE["ci"] = fake_bad2
        code, j = self.get("/api/task_ci?project=alpha&pr=45")
        self.assertEqual(code, 502)
        self.assertFalse(j["ok"])

    def test_task_ci_strict_pr_and_project_before_loading_engine(self):
        self.projects["alpha"]["repo"] = "owner/repo"
        self.write_projects()
        self.ui._ENGINE_CACHE.clear()
        with mock.patch.object(self.ui, "_load_module",
                               side_effect=AssertionError("must not load ci before validation")):
            for q in ("", "&pr=", "&pr=0", "&pr=-1", "&pr=abc", "&pr=1.5", "&pr=%2B1",
                      "&pr=%201", "&pr=1&pr=2", "&pr=9999999999999"):
                code, j = self.get("/api/task_ci?project=alpha" + q)
                self.assertEqual(code, 400, (q, j))
                self.assertFalse(j["ok"])
                self.assertIn("pr", j["error"])
            code, j = self.get("/api/task_ci?project=nope&pr=1")
            self.assertEqual(code, 404)
            self.assertFalse(j["ok"])
            code, j = self.get("/api/task_ci?project=bad%2Fname&pr=1")
            self.assertEqual(code, 404)
            self.assertFalse(j["ok"])
        self.assertNotIn("ci", self.ui._ENGINE_CACHE)

    def test_task_ci_repo_from_github_url_and_git_origin(self):
        fake, calls = self.fake_ci()
        self.ui._ENGINE_CACHE["ci"] = fake
        # GitHub URL 形式归一化
        self.projects["alpha"]["repo"] = "https://github.com/Owner/Repo.git"
        self.write_projects()
        code, j = self.get("/api/task_ci?project=alpha&pr=7")
        self.assertEqual(code, 200, j)
        self.assertEqual(calls[-1], ("Owner/Repo", 7))
        # 无项目 repo 字段：从项目目录 .git/config origin 解析
        self.projects["alpha"].pop("repo", None)
        self.write_projects()
        gitdir = self.home / ".git"
        gitdir.mkdir(exist_ok=True)
        (gitdir / "config").write_text(
            '[core]\n\trepositoryformatversion = 0\n[remote "origin"]\n'
            '\turl = git@github.com:gitowner/gitrepo.git\n\tfetch = +refs/heads/*\n',
            encoding="utf-8")
        code, j = self.get("/api/task_ci?project=alpha&pr=8")
        self.assertEqual(code, 200, j)
        self.assertEqual(calls[-1], ("gitowner/gitrepo", 8))
        # 非法仓库配置 fail-closed
        self.projects["alpha"]["repo"] = "not-a-repo"
        self.write_projects()
        n = len(calls)
        code, j = self.get("/api/task_ci?project=alpha&pr=9")
        self.assertEqual(code, 400)
        self.assertFalse(j["ok"])
        self.assertEqual(len(calls), n)

    def test_task_ci_not_called_by_status_or_deps(self):
        self.projects["alpha"]["repo"] = "owner/repo"
        self.write_projects()
        self.write_tasks([{"id": 1}])
        fake, calls = self.fake_ci()
        self.ui._ENGINE_CACHE["ci"] = fake
        self.get("/api/engines/status?project=alpha")
        self.get("/api/task_deps?project=alpha")
        self.assertEqual(calls, [])


class SchedToggleApiTest(EnginesApiBase):
    def setUp(self):
        super().setUp()
        cfg_path, self.state_path = self.ui._sched_paths()
        self.cfg_path = cfg_path
        rules = [
            {"id": "d1", "kind": "daily_digest", "target": "project:p1", "time": "09:00",
             "action": "notify"},
            {"id": "f1", "kind": "failure_alert", "target": "session:w1", "action": "notify"},
        ]
        self.write_private(cfg_path, json.dumps({"rules": rules}))

    def sched_state_file(self):
        return json.loads(self.state_path.read_text(encoding="utf-8"))

    def test_sched_toggle_global_and_rule_persist_with_flock_0600(self):
        self.write_tasks([{"id": 1}])
        self.ui._ENGINE_CACHE.clear()
        self.assertEqual(self.ui._ENGINE_CACHE, {})
        code, j = self.post({"act": "sched_toggle", "project": "alpha", "paused": True})
        self.assertEqual(code, 200, j)
        self.assertTrue(j["ok"])
        msg = j["msg"]
        self.assertIsInstance(msg, dict)
        self.assertTrue(msg["ok"])
        self.assertEqual(msg["paused"], {"global": True, "rules": []})
        self.assertEqual(msg["rule_id"], "")
        self.assertTrue(self.state_path.is_file())
        self.assertEqual(stat.S_IMODE(os.stat(self.state_path).st_mode), 0o600)
        lock = self.state_path.with_name(self.state_path.name + ".lock")
        self.assertTrue(lock.is_file())
        self.assertEqual(stat.S_IMODE(os.stat(lock).st_mode), 0o600)
        self.assertTrue(self.sched_state_file()["global_paused"])
        self.assertIn("sched", self.ui._ENGINE_CACHE)
        self.assertNotIn("deps", self.ui._ENGINE_CACHE)
        self.assertNotIn("ci", self.ui._ENGINE_CACHE)
        self.assertNotIn("worktree", self.ui._ENGINE_CACHE)
        # 恢复全局
        code, j = self.post({"act": "sched_toggle", "project": "alpha", "paused": False})
        self.assertEqual(code, 200)
        self.assertTrue(j["ok"])
        self.assertFalse(j["msg"]["paused"]["global"])
        self.assertFalse(self.sched_state_file()["global_paused"])
        # 单条规则暂停/恢复
        code, j = self.post({"act": "sched_toggle", "project": "alpha",
                             "rule_id": "d1", "paused": True})
        self.assertEqual(code, 200, j)
        self.assertTrue(j["ok"])
        self.assertEqual(j["msg"]["paused"], {"global": False, "rules": ["d1"]})
        self.assertEqual(j["msg"]["rule_id"], "d1")
        self.assertEqual(self.sched_state_file()["paused_rules"], ["d1"])
        # 新实例重读持久化状态仍暂停
        hs = self.ui._engine_module("sched")
        sc = hs.Scheduler(config_path=str(self.cfg_path), state_path=str(self.state_path))
        self.assertEqual(sc.paused_state(), {"global": False, "rules": ["d1"]})
        code, j = self.post({"act": "sched_toggle", "project": "alpha",
                             "rule_id": "d1", "paused": False})
        self.assertEqual(code, 200)
        self.assertTrue(j["ok"])
        self.assertEqual(j["msg"]["paused"]["rules"], [])
        self.assertEqual(self.sched_state_file()["paused_rules"], [])
        # 全局开关显式 global 字段 & enabled 布尔兼容
        code, j = self.post({"act": "sched_toggle", "project": "alpha", "global": True,
                             "enabled": False})
        self.assertEqual(code, 200)
        self.assertTrue(j["msg"]["paused"]["global"])
        code, j = self.post({"act": "sched_toggle", "project": "alpha", "global": True,
                             "enabled": True})
        self.assertTrue(j["ok"])
        self.assertFalse(j["msg"]["paused"]["global"])

    def test_sched_toggle_strict_bool_and_bad_inputs_do_not_change_state(self):
        # 先建立合法状态 global false / rules []
        code, j = self.post({"act": "sched_toggle", "project": "alpha", "paused": True})
        self.assertTrue(j["ok"])
        code, j = self.post({"act": "sched_toggle", "project": "alpha", "paused": False})
        self.assertTrue(j["ok"])
        before = self.state_path.read_text(encoding="utf-8")
        bad_bodies = [
            {"act": "sched_toggle", "project": "alpha"},
            {"act": "sched_toggle", "project": "alpha", "paused": "false"},
            {"act": "sched_toggle", "project": "alpha", "paused": "true"},
            {"act": "sched_toggle", "project": "alpha", "paused": 1},
            {"act": "sched_toggle", "project": "alpha", "paused": 0},
            {"act": "sched_toggle", "project": "alpha", "paused": None},
            {"act": "sched_toggle", "project": "alpha", "pause": "true"},
            {"act": "sched_toggle", "project": "alpha", "enabled": "no"},
            {"act": "sched_toggle", "project": "alpha", "paused": True, "pause": False},
            {"act": "sched_toggle", "project": "alpha", "paused": True, "global": "true"},
            {"act": "sched_toggle", "project": "alpha", "paused": True, "global": True,
             "rule_id": "d1"},
            {"act": "sched_toggle", "project": "alpha", "paused": True, "global": False},
            {"act": "sched_toggle", "project": "alpha", "paused": True, "rule_id": "missing"},
            {"act": "sched_toggle", "project": "alpha", "paused": True, "rule_id": "../bad"},
            {"act": "sched_toggle", "project": "alpha", "paused": True, "rule_id": "d1\nx"},
        ]
        for body in bad_bodies:
            code, j = self.post(body)
            self.assertEqual(code, 200, (body, j))
            self.assertFalse(j["ok"], body)
            self.assertEqual(self.state_path.read_text(encoding="utf-8"), before, body)
        # 损坏配置 fail-closed
        self.write_private(self.cfg_path, "{broken")
        code, j = self.post({"act": "sched_toggle", "project": "alpha", "paused": True})
        self.assertEqual(code, 200, j)
        self.assertFalse(j["ok"])
        self.assertIn("调度状态切换失败", j["msg"]["error"])
        self.assertEqual(self.state_path.read_text(encoding="utf-8"), before)


class TaskViewPassthroughTest(EnginesApiBase):
    def test_state_task_view_passes_optional_workspace_mode_and_depends_on(self):
        self.write_tasks([
            {"id": 1, "title": "old", "owner": "worker"},
            {"id": 2, "title": "new", "depends_on": [1], "workspace_mode": "worktree"},
            {"id": 3, "title": "nested", "depends_on": ["2"],
             "workspace": {"mode": "readonly"}},
        ])
        with mock.patch.object(self.ui, "pane_pids", return_value=set()), \
                mock.patch.object(self.ui, "deliverd_running", return_value=False), \
                mock.patch.object(self.ui, "iterm_hint_info", return_value={}):
            code, j = self.get("/api/state?project=alpha")
        self.assertEqual(code, 200, j)
        tasks = {str(t["id"]): t for t in j["tasks"]}
        self.assertEqual(tasks["1"]["title"], "old")
        self.assertNotIn("workspace_mode", tasks["1"])
        self.assertNotIn("depends_on", tasks["1"])
        self.assertEqual(tasks["2"]["workspace_mode"], "worktree")
        self.assertEqual(tasks["2"]["depends_on"], [1])
        self.assertEqual(tasks["3"]["workspace_mode"], "readonly")
        self.assertEqual(tasks["3"]["depends_on"], ["2"])


if __name__ == "__main__":
    unittest.main()
