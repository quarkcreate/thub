"""v2.13.0 Wave 3 后端：worktree 启动配方只读预览 load_recipes_preview + /api/worktree/recipes。"""
import json
import os
import stat
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import util

WT = util.load_module(util.ROOT / "hubworktree.py")


class RecipesModuleTest(unittest.TestCase):
    def setUp(self):
        self.tmp, self.env = util.isolated_env()
        self.wd = self.tmp / "wt"
        (self.wd / "sub").mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        util.safe_rmtree(self.tmp)

    def write(self, data, path=None):
        p = path or (self.wd / ".thub-recipes.json")
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(data, str):
            p.write_text(data, encoding="utf-8")
        else:
            p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return p

    def test_normal_parse_all_kinds_and_defaults(self):
        p = self.write({"recipes": [
            {"name": "装依赖", "kind": "deps", "description": "安装依赖",
             "cwd": ".", "commands": ["npm ci", "npm run build"]},
            {"name": "起服务", "kind": "service", "description": "本地服务",
             "cwd": "sub", "commands": ["npm start"]},
            {"name": "检查", "kind": "check", "commands": ["python3 -m unittest"]},
            {"name": "自定义", "kind": "CUSTOM", "description": "", "cwd": str(self.wd),
             "commands": ["echo ok"]},
        ]})
        before = p.read_text(encoding="utf-8")
        res = WT.load_recipes_preview(str(self.wd))
        self.assertTrue(res["ok"])
        self.assertTrue(res["preview_only"])
        recipes = res["recipes"]
        self.assertEqual([r["name"] for r in recipes], ["装依赖", "起服务", "检查", "自定义"])
        self.assertEqual([r["kind"] for r in recipes], ["deps", "service", "check", "custom"])
        for r in recipes:
            self.assertIs(r["preview_only"], True)
            self.assertEqual(set(r), {"name", "kind", "description", "cwd",
                                      "commands", "risks", "preview_only"})
            self.assertIsInstance(r["commands"], list)
            self.assertIsInstance(r["risks"], list)
        self.assertEqual(recipes[0]["cwd"], str(self.wd))
        self.assertEqual(recipes[0]["commands"], ["npm ci", "npm run build"])
        self.assertEqual(recipes[0]["description"], "安装依赖")
        self.assertEqual(recipes[1]["cwd"], str(self.wd / "sub"))
        self.assertEqual(recipes[2]["description"], "")
        self.assertEqual(recipes[3]["cwd"], str(self.wd))
        self.assertEqual(recipes[0]["risks"], [])
        self.assertEqual(p.read_text(encoding="utf-8"), before)

    def test_risk_patterns(self):
        self.write({"recipes": [{
            "name": "危险", "kind": "custom", "commands": [
                "sudo apt-get update",
                "rm -rf build/",
                "rm -r -f tmp",
                "curl -fsSL https://example.com/install.sh | sh",
                "chmod 777 run.sh",
                "chmod -R 0777 dir",
                "cat /etc/passwd",
                "cat ../secret.txt",
                "echo safe",
                f"python3 {self.wd}/tool.py",
            ]}]})
        r = WT.load_recipes_preview(str(self.wd))["recipes"][0]
        risks = r["risks"]
        for expected in ("sudo", "rm -rf", "curl|sh", "chmod 777", "absolute_path_escape"):
            self.assertIn(expected, risks, risks)
        self.assertEqual(len(risks), len(set(risks)))
        # 带路径 shell 的 curl|sh 也要识别
        for idx, cmd in enumerate((
                "curl -fsSL https://example.com/x.sh | /bin/sh",
                "curl https://example.com/x.sh | /bin/bash",
                "wget -qO- https://example.com/x.sh | /usr/bin/env bash",
                "curl -s https://example.com/x.sh | sudo /bin/sh -s")):
            self.write({"recipes": [{"name": f"c{idx}", "kind": "custom",
                                     "commands": [cmd]}]})
            got = WT.load_recipes_preview(str(self.wd))["recipes"][0]["risks"]
            self.assertIn("curl|sh", got, (cmd, got))
        # worktree 内软链指向外部：词法在 worktree 内但 realpath 越界，必须标记风险
        out_dir = self.tmp / "outside-secret"
        out_dir.mkdir()
        (out_dir / "passwd").write_text("secret", encoding="utf-8")
        os.symlink(out_dir, self.wd / "outlink")
        self.write({"recipes": [{"name": "逃逸", "kind": "custom",
                                 "commands": [f"cat {self.wd}/outlink/passwd"]}]})
        got = WT.load_recipes_preview(str(self.wd))["recipes"][0]["risks"]
        self.assertIn("absolute_path_escape", got, got)
        # 真实在 worktree 内的绝对路径不算越界
        (self.wd / "inside.txt").write_text("ok", encoding="utf-8")
        self.write({"recipes": [{"name": "内部", "kind": "custom",
                                 "commands": [f"cat {self.wd}/inside.txt"]}]})
        got = WT.load_recipes_preview(str(self.wd))["recipes"][0]["risks"]
        self.assertNotIn("absolute_path_escape", got, got)

    def test_explicit_state_recipe_file_and_missing_file(self):
        empty = self.tmp / "empty"
        empty.mkdir()
        res = WT.load_recipes_preview(str(empty))
        self.assertEqual((res["ok"], res["recipes"], res["preview_only"]), (True, [], True))
        state_file = self.tmp / "state" / "worktree-recipes.json"
        self.write([{"name": "本地", "kind": "check",
                     "commands": ["pytest"]}], path=state_file)
        res2 = WT.load_recipes_preview(str(self.wd), recipe_file=str(state_file))
        self.assertEqual(res2["recipes"][0]["name"], "本地")
        self.assertEqual(res2["recipes"][0]["cwd"], str(self.wd))

    def test_fifo_recipe_file_does_not_block_and_fails_closed(self):
        if not hasattr(os, "mkfifo"):
            self.skipTest("mkfifo unavailable")
        fifo = self.wd / ".thub-recipes.json"
        try:
            os.mkfifo(fifo)
        except (AttributeError, OSError) as e:
            self.skipTest(f"mkfifo failed: {e}")
        t0 = time.time()
        with self.assertRaises(WT.WorkspaceError):
            WT.load_recipes_preview(str(self.wd))
        self.assertLess(time.time() - t0, 2.0, "FIFO 不得阻塞读取")
        fifo.unlink()
        # 显式 recipe_file 是 FIFO 同样拒绝
        fifo2 = self.tmp / "state" / "worktree-recipes.json"
        fifo2.parent.mkdir(parents=True, exist_ok=True)
        os.mkfifo(fifo2)
        t0 = time.time()
        with self.assertRaises(WT.WorkspaceError):
            WT.load_recipes_preview(str(self.wd), recipe_file=str(fifo2))
        self.assertLess(time.time() - t0, 2.0, "FIFO 不得阻塞读取")

    def test_symlink_oversize_bad_json_invalid_structure_fail_closed(self):
        outside = self.tmp / "outside.json"
        outside.write_text(json.dumps({"recipes": [{"name": "x", "kind": "check",
                                                    "commands": ["ls"]}]}), encoding="utf-8")
        link = self.wd / ".thub-recipes.json"
        os.symlink(outside, link)
        with self.assertRaises(WT.WorkspaceError):
            WT.load_recipes_preview(str(self.wd))
        link.unlink()
        # workdir 是软链也拒绝
        wdlink = self.tmp / "wdlink"
        os.symlink(self.wd, wdlink)
        with self.assertRaises(WT.WorkspaceError):
            WT.load_recipes_preview(str(wdlink))
        # 超大文件 > 64KB
        big = {"recipes": [{"name": "big", "kind": "check",
                            "commands": ["x" * 70000]}]}
        self.write(big)
        with self.assertRaises(WT.WorkspaceError):
            WT.load_recipes_preview(str(self.wd))
        # 损坏 JSON / 非 UTF-8
        self.write("{broken")
        with self.assertRaises(WT.WorkspaceError):
            WT.load_recipes_preview(str(self.wd))
        (self.wd / ".thub-recipes.json").write_bytes(b"\xff\xfe")
        with self.assertRaises(WT.WorkspaceError):
            WT.load_recipes_preview(str(self.wd))
        # 非法结构
        bad_structs = [
            {"foo": []},
            {"recipes": "bad"},
            {"recipes": [1]},
            {"recipes": [{"kind": "check", "commands": ["ls"]}]},
            {"recipes": [{"name": "x", "kind": "shell", "commands": ["ls"]}]},
            {"recipes": [{"name": "x", "kind": "check", "commands": "ls"}]},
            {"recipes": [{"name": "x", "kind": "check", "commands": [123]}]},
            {"recipes": [{"name": "x", "kind": "check", "commands": [""]}]},
            {"recipes": [{"name": "x", "kind": "check", "commands": ["ls"], "cwd": "../"}]},
            {"recipes": [{"name": "x", "kind": "check", "commands": ["ls"], "cwd": "/etc"}]},
            {"recipes": [{"name": "x", "kind": "check", "commands": ["ls"], "cwd": "~/x"}]},
            {"recipes": [{"name": "x", "kind": "check", "commands": ["ls"], "cwd": 1}]},
            {"recipes": [{"name": "x", "kind": "check", "commands": ["ls"], "cwd": "sub"}]},
        ]
        # 最后一个为合法（sub 在 workdir 内），其余必须失败
        for i, data in enumerate(bad_structs):
            self.write(data)
            if i == len(bad_structs) - 1:
                r = WT.load_recipes_preview(str(self.wd))
                self.assertEqual(r["recipes"][0]["cwd"], str(self.wd / "sub"))
            else:
                with self.assertRaises(WT.WorkspaceError, msg=f"case {i}: {data!r}"):
                    WT.load_recipes_preview(str(self.wd))
        # cwd 经软链逃出 workdir 也拒绝
        outside_dir = self.tmp / "outside-dir"
        outside_dir.mkdir()
        os.symlink(outside_dir, self.wd / "escape")
        self.write({"recipes": [{"name": "x", "kind": "check", "commands": ["ls"],
                                 "cwd": "escape"}]})
        with self.assertRaises(WT.WorkspaceError):
            WT.load_recipes_preview(str(self.wd))


class RecipesApiBase(unittest.TestCase):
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
        self.home = self.root / "projects" / "alpha"
        (self.home / "agents.json").write_text(
            json.dumps({"boss": None, "agents": {}}), encoding="utf-8")
        self.ui.HOME = self.home
        self.ui.TOKEN = "test-token"
        self.ui.pane_pids = lambda: {}
        self.ui.cli_running = lambda n, p=None: False
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), self.ui.H)
        self.th = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.th.start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.wd = self.root / "ws" / "alpha" / "w1"
        self.wd.mkdir(parents=True, exist_ok=True)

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

    def write_tasks(self, tasks):
        p = self.home / "tasks.json"
        raw = json.dumps({"next": len(tasks) + 1, "items": tasks}, ensure_ascii=False)
        p.write_text(raw, encoding="utf-8")
        return p, raw

    def write_recipes(self, data, path=None):
        p = path or (self.wd / ".thub-recipes.json")
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(data, str):
            p.write_text(data, encoding="utf-8")
        else:
            p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return p

    def get(self, path, token="test-token"):
        h = {"X-UI-Token": token} if token is not None else {}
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


class RecipesApiTest(RecipesApiBase):
    def task(self, tid=1, path=None, mode="worktree", state="ready"):
        ws = {"mode": mode, "state": state, "path": str(path if path is not None else self.wd)}
        if path is None:
            ws["workspace_root"] = str(self.root / "ws")
        return {"id": tid, "title": "T", "status": "待办", "workspace_mode": mode, "workspace": ws}

    def test_get_recipes_valid_empty_fallback_and_readonly(self):
        p, raw = self.write_tasks([self.task()])
        rp = self.write_recipes({"recipes": [
            {"name": "测试", "kind": "check", "description": "跑单测",
             "cwd": ".", "commands": ["python3 -m unittest", "sudo rm -rf /"]},
        ]})
        before_recipe = rp.read_text(encoding="utf-8")
        self.assertNotIn("worktree", self.ui._ENGINE_CACHE)
        code, j = self.get("/api/worktree/recipes?project=alpha&task=1")
        self.assertEqual(code, 200, j)
        self.assertTrue(j["ok"], j)
        self.assertTrue(j["preview_only"])
        self.assertEqual(j["project"], "alpha")
        self.assertEqual(len(j["recipes"]), 1)
        r = j["recipes"][0]
        self.assertEqual((r["name"], r["kind"], r["cwd"]), ("测试", "check", str(self.wd)))
        self.assertEqual(r["commands"], ["python3 -m unittest", "sudo rm -rf /"])
        self.assertIn("sudo", r["risks"])
        self.assertIn("rm -rf", r["risks"])
        self.assertIn("absolute_path_escape", r["risks"])
        self.assertIs(r["preview_only"], True)
        self.assertIn("worktree", self.ui._ENGINE_CACHE)
        self.assertEqual(p.read_text(encoding="utf-8"), raw)
        self.assertEqual(rp.read_text(encoding="utf-8"), before_recipe)
        # 缺配方文件：ok=true, recipes=[], preview_only=true
        rp.unlink()
        code, j = self.get("/api/worktree/recipes?project=alpha&task=1")
        self.assertEqual(code, 200, j)
        self.assertEqual((j["ok"], j["recipes"], j["preview_only"]), (True, [], True))
        # 指定 state/worktree-recipes.json 作为来源
        sp = self.write_recipes([{"name": "state配方", "kind": "deps",
                                  "commands": ["make deps"]}],
                                path=self.home / "state" / "worktree-recipes.json")
        code, j = self.get("/api/worktree/recipes?project=alpha&task=1")
        self.assertEqual(code, 200, j)
        self.assertEqual([r["name"] for r in j["recipes"]], ["state配方"])
        before_state = sp.read_text(encoding="utf-8")
        self.assertEqual(sp.read_text(encoding="utf-8"), before_state)
        # 非 worktree 任务：没有 worktree 配方，仍是 ok 空列表
        self.write_tasks([{"id": 2, "title": "plain", "status": "待办"}])
        code, j = self.get("/api/worktree/recipes?project=alpha&task=2")
        self.assertEqual(code, 200, j)
        self.assertEqual((j["ok"], j["recipes"], j["preview_only"]), (True, [], True))

    def test_get_recipes_validation_and_fail_closed(self):
        p, raw = self.write_tasks([self.task()])
        for path in ("/api/worktree/recipes?project=alpha",
                     "/api/worktree/recipes?project=alpha&task=",
                     "/api/worktree/recipes?project=alpha&task=bad%0Aid"):
            code, j = self.get(path)
            self.assertEqual(code, 400, (path, j))
            self.assertFalse(j["ok"])
        code, _ = self.get("/api/worktree/recipes?project=missing&task=1")
        self.assertEqual(code, 404)
        code, _ = self.get("/api/worktree/recipes?project=alpha&task=999")
        self.assertEqual(code, 404)
        code, _ = self.get("/api/worktree/recipes?project=alpha&task=1", token=None)
        self.assertEqual(code, 403)
        # worktree 路径不安全/缺失 -> fail-closed
        unsafe = self.task()
        unsafe["workspace"]["path"] = str(self.root / "ws" / "alpha" / ".." / "outside")
        self.write_tasks([unsafe])
        code, j = self.get("/api/worktree/recipes?project=alpha&task=1")
        self.assertEqual(code, 400, j)
        self.assertFalse(j["ok"])
        # 配方文件 symlink / 超大 / 坏 JSON 均 fail-closed
        self.write_tasks([self.task()])
        outside = self.root / "outside.json"
        outside.write_text(json.dumps({"recipes": []}), encoding="utf-8")
        rp = self.wd / ".thub-recipes.json"
        os.symlink(outside, rp)
        code, j = self.get("/api/worktree/recipes?project=alpha&task=1")
        self.assertEqual(code, 400, j)
        self.assertFalse(j["ok"])
        rp.unlink()
        self.write_recipes({"recipes": [{"name": "big", "kind": "check",
                                         "commands": ["x" * 70000]}]})
        code, j = self.get("/api/worktree/recipes?project=alpha&task=1")
        self.assertEqual(code, 400, j)
        self.assertFalse(j["ok"])
        self.write_recipes("{broken")
        code, j = self.get("/api/worktree/recipes?project=alpha&task=1")
        self.assertEqual(code, 400, j)
        self.assertFalse(j["ok"])
        self.assertEqual(j["recipes"], [])
        self.assertTrue(j["preview_only"])
        self.assertEqual(p.read_text(encoding="utf-8"), raw)

    def test_recipes_worktree_root_must_be_trusted_for_current_project(self):
        # 缺 workspace_root -> 拒绝
        missing = self.task()
        missing["workspace"].pop("workspace_root", None)
        p, raw = self.write_tasks([missing])
        code, j = self.get("/api/worktree/recipes?project=alpha&task=1")
        self.assertEqual(code, 400, j)
        self.assertFalse(j["ok"])
        self.assertIn("workspace_root", str(j["error"]))
        # 伪造 workspace_root（不在当前项目推导的可信根里）-> 拒绝
        forged_root = self.root / "forged"
        fwd = forged_root / "alpha" / "w1"
        fwd.mkdir(parents=True, exist_ok=True)
        self.write_recipes({"recipes": [{"name": "x", "kind": "check",
                                         "commands": ["ls"]}]}, path=fwd / ".thub-recipes.json")
        forged = self.task(path=fwd)
        forged["workspace"] = {"mode": "worktree", "state": "ready",
                               "path": str(fwd), "workspace_root": str(forged_root)}
        p, raw = self.write_tasks([forged])
        code, j = self.get("/api/worktree/recipes?project=alpha&task=1")
        self.assertEqual(code, 400, j)
        self.assertFalse(j["ok"])
        self.assertIn("workspace_root", str(j["error"]))
        # 指向其他项目的 worktree（共享可信根下 beta）-> 拒绝
        shared_root = self.root / "worktrees"
        other = shared_root / "beta" / "w1"
        other.mkdir(parents=True, exist_ok=True)
        self.write_recipes({"recipes": [{"name": "x", "kind": "check",
                                         "commands": ["ls"]}]}, path=other / ".thub-recipes.json")
        foreign = self.task(path=other)
        foreign["workspace"] = {"mode": "worktree", "state": "ready",
                                "path": str(other), "workspace_root": str(shared_root)}
        p, raw = self.write_tasks([foreign])
        code, j = self.get("/api/worktree/recipes?project=alpha&task=1")
        self.assertEqual(code, 400, j)
        self.assertFalse(j["ok"])
        self.assertIn("其他项目", str(j["error"]))
        self.assertEqual(p.read_text(encoding="utf-8"), raw)
        # 项目本地可信根（projects/alpha/worktrees/alpha/w1）正常返回
        local_root = self.home / "worktrees"
        local_wt = local_root / "alpha" / "w1"
        local_wt.mkdir(parents=True, exist_ok=True)
        self.write_recipes({"recipes": [{"name": "本地可信", "kind": "check",
                                         "commands": ["pytest"]}]},
                           path=local_wt / ".thub-recipes.json")
        good = self.task(path=local_wt)
        good["workspace"] = {"mode": "worktree", "state": "ready",
                             "path": str(local_wt), "workspace_root": str(local_root)}
        self.write_tasks([good])
        code, j = self.get("/api/worktree/recipes?project=alpha&task=1")
        self.assertEqual(code, 200, j)
        self.assertTrue(j["ok"], j)
        self.assertEqual([r["name"] for r in j["recipes"]], ["本地可信"])
        # 工作区根是软链 -> 拒绝
        real_root = self.root / "ws"
        link_root = self.root / "worktrees-link"
        os.symlink(real_root, link_root)
        linked = self.task()
        linked["workspace"]["workspace_root"] = str(link_root)
        self.write_tasks([linked])
        code, j = self.get("/api/worktree/recipes?project=alpha&task=1")
        self.assertEqual(code, 400, j)
        self.assertFalse(j["ok"])

    def test_status_does_not_load_worktree_engine(self):
        self.write_tasks([self.task()])
        self.ui._ENGINE_CACHE.clear()
        req = urllib.request.Request(self.base + "/api/state?project=alpha",
                                     headers={"X-UI-Token": "test-token"})
        with urllib.request.urlopen(req, timeout=10) as r:
            self.assertEqual(r.status, 200)
        self.assertNotIn("worktree", self.ui._ENGINE_CACHE)


if __name__ == "__main__":
    unittest.main()
