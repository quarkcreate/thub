"""v1.9.1 A3：固定任务交付差异快照（git/未提交/新增/无 Git/截断/旧任务提示）。"""
import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

import util


def run(m, *argv):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        m.CMDS[argv[0]](list(argv[1:]))
    return buf.getvalue()


class SnapshotBase(unittest.TestCase):
    def setUp(self):
        self.tmp, env = util.isolated_env()
        self.old = dict(os.environ)
        os.environ.update({k: str(v) for k, v in env.items()})
        os.environ["HUB_AGENT"] = "w"
        self.m = util.load_hub(env)
        self.repo = Path(tempfile.mkdtemp(prefix="agenthub-v191-"))

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.old)
        util.safe_rmtree(self.tmp)
        util.safe_rmtree(self.repo)

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), *args], capture_output=True, text=True)

    def init_git_repo(self):
        self.git("init", "-q")
        self.git("config", "user.email", "t@t")
        self.git("config", "user.name", "t")
        (self.repo / "a.txt").write_text("one\n")
        (self.repo / "c.txt").write_text("c0\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "init")
        return self.git("rev-parse", "HEAD").stdout.strip()

    def make_task(self, agent="w"):
        with contextlib.redirect_stdout(io.StringIO()):
            self.m.CMDS["add"]([agent, "claude", "--model", "x", "--cwd", str(self.repo)])
            self.m.CMDS["task"](["add", "T", "--to", agent])
        return self.m.load(self.m.TASKS, {})["items"][-1]

    def done(self, tid="1"):
        run(self.m, "task", "done", str(tid), "delivered")

    def task(self, tid="1"):
        return next(t for t in self.m.load(self.m.TASKS, {})["items"] if str(t["id"]) == str(tid))


class TaskSnapshotTest(SnapshotBase):
    def test_git_snapshot_frozen_after_later_changes(self):
        self.init_git_repo()
        self.make_task()
        # 任务 A：一个已提交改动 + 一个未提交改动 + 一个新增未跟踪文件
        (self.repo / "a.txt").write_text("one\nA-committed\n")
        self.git("add", "a.txt")
        self.git("commit", "-qm", "A commit")
        (self.repo / "c.txt").write_text("c0\nA-uncommitted\n")
        (self.repo / "b.txt").write_text("A-new-file\n")
        self.done()
        t = self.task()
        self.assertIn("delivery_snapshot", t)
        snap_path = Path(self.m.HOME) / "state" / "task_snapshots" / "1-r1.json"
        self.assertTrue(snap_path.is_file())
        first = self.m.task_diff_info(t)
        self.assertNotIn("error", first)
        self.assertTrue(first["snapshot"])
        self.assertEqual(first["source"], "snapshot")
        self.assertEqual(first["snapshot_mode"], "git")
        self.assertEqual(first["snapshot_gen"], 1)
        self.assertIn("A-committed", first["diff"])
        self.assertIn("A-uncommitted", first["diff"])
        self.assertIn("A-new-file", first["diff"])
        self.assertIn("b.txt", first["untracked"])
        self.assertIn("b.txt", {f["path"] for f in first["files"]})
        self.assertFalse(first["truncated"])

        # 任务 B 之后继续改同一个仓库：A 的快照和所有摘要都不应变
        (self.repo / "a.txt").write_text("one\nA-committed\nB-committed\n")
        self.git("add", "a.txt")
        self.git("commit", "-qm", "B commit")
        (self.repo / "c.txt").write_text("c0\nB-uncommitted\n")
        (self.repo / "b.txt").write_text("B-changed-new\n")
        (self.repo / "b2.txt").write_text("B-second-new\n")
        second = self.m.task_diff_info(self.task())
        self.assertTrue(second["snapshot"])
        self.assertEqual(second["snapshot_ts"], first["snapshot_ts"])
        self.assertEqual(second["diff"], first["diff"])
        self.assertEqual(second["files"], first["files"])
        self.assertEqual(second["untracked"], first["untracked"])
        self.assertNotIn("B-committed", second["diff"])
        self.assertNotIn("B-uncommitted", second["diff"])
        self.assertNotIn("B-changed-new", second["diff"])
        self.assertNotIn("b2.txt", second["untracked"])
        # CLI 也走同一固定快照
        out = json.loads(run(self.m, "task", "diff", "1"))
        self.assertEqual(out["diff"], first["diff"])
        self.assertTrue(out["snapshot"])

    def test_truncation_is_marked_and_continuable(self):
        self.init_git_repo()
        self.make_task()
        big = "".join(("A" * 30 + "\n") for _ in range(12000))
        (self.repo / "big.txt").write_text(big)
        self.git("add", "big.txt")
        self.git("commit", "-qm", "big A")
        self.done()
        t = self.task()
        first = self.m.task_diff_info(t)
        total = first["diff_total_chars"]
        self.assertTrue(first["truncated"])
        self.assertTrue(first["diff_truncated"])
        self.assertTrue(first["has_more"])
        self.assertEqual(first["diff_offset"], 0)
        self.assertEqual(len(first["diff"]), 300000)
        self.assertEqual(first["next_offset"], len(first["diff"]))
        self.assertGreater(total, 300000)
        self.assertIn("截断", first["notice"])
        stored = json.loads((Path(self.m.HOME) / "state" / "task_snapshots" / "1-r1.json").read_text())
        self.assertEqual(total, len(stored["diff"]))
        # 第二页从 next_offset 接着读，拼起来就是完整快照
        page2 = self.m.task_diff_info(t, offset=first["next_offset"])
        self.assertFalse(page2["has_more"])
        self.assertIsNone(page2["next_offset"])
        self.assertEqual(page2["diff_offset"], first["next_offset"])
        self.assertEqual(first["diff"] + page2["diff"], stored["diff"])
        # CLI --offset 可继续查看；带错误代次则拒绝拼接
        cli2 = json.loads(run(self.m, "task", "diff", "1", "--offset", str(first["next_offset"]),
                              "--gen", str(first["snapshot_gen"])))
        self.assertEqual(cli2["diff"], page2["diff"])
        stale = self.m.task_diff_info(t, offset=first["next_offset"], gen=999)
        self.assertIn("error", stale)
        self.assertIn("快照", stale["error"])

    def test_no_git_snapshot_frozen_after_changes(self):
        (self.repo / "note.txt").write_text("no-git-A\n")
        self.make_task()
        self.done()
        t = self.task()
        self.assertTrue((Path(self.m.HOME) / "state" / "task_snapshots" / "1-r1.json").is_file())
        first = self.m.task_diff_info(t)
        self.assertNotIn("error", first)
        self.assertTrue(first["snapshot"])
        self.assertEqual(first["snapshot_mode"], "no-git")
        self.assertIn("note.txt", first["untracked"])
        self.assertIn("no-git-A", first["diff"])
        (self.repo / "note.txt").write_text("no-git-B\n")
        (self.repo / "other.txt").write_text("later-B\n")
        second = self.m.task_diff_info(self.task())
        self.assertEqual(second["diff"], first["diff"])
        self.assertNotIn("no-git-B", second["diff"])
        self.assertNotIn("other.txt", second["untracked"])
        self.assertEqual(second["snapshot_ts"], first["snapshot_ts"])

    def test_old_completed_task_without_snapshot_warns_honestly(self):
        self.init_git_repo()
        self.make_task()
        d = self.m.load(self.m.TASKS, {})
        row = next(x for x in d["items"] if x["id"] == 1)
        row.update({"status": "完成", "done_ts": "2026-01-01 00:00:00"})
        row.pop("delivery_snapshot", None)
        row.pop("snapshot_ts", None)
        self.m.save(self.m.TASKS, d)
        (self.repo / "a.txt").write_text("one\nlive-change\n")
        info = self.m.task_diff_info(self.task())
        self.assertFalse(info["snapshot"])
        self.assertTrue(info["snapshot_missing"])
        self.assertEqual(info["source"], "current")
        self.assertIn("旧任务", info["notice"])
        self.assertIn("没有保存交付快照", info["notice"])
        self.assertIn("live-change", info["diff"])

    def test_missing_snapshot_file_reports_error(self):
        self.init_git_repo()
        self.make_task()
        self.done()
        snap_path = Path(self.m.HOME) / "state" / "task_snapshots" / "1-r1.json"
        snap_path.unlink()
        info = self.m.task_diff_info(self.task())
        self.assertTrue(info.get("snapshot_missing"))
        self.assertIn("error", info)
        self.assertIn("快照", info["notice"])

    def test_sensitive_files_never_enter_snapshot(self):
        # 无 Git 目录与 Git 未跟踪文件都默认排除敏感文件，模拟 .env 内容绝不能进快照
        secrets = {
            ".env": "SECRET_ENV_VALUE\n",
            ".env.local": "SECRET_ENV_LOCAL\n",
            "private.pem": "SECRET_PEM\n",
            "api.key": "SECRET_KEY\n",
            "id_rsa.pub": "SECRET_ID_RSA\n",
            "credentials.json": "SECRET_CRED\n",
            "secrets.yaml": "SECRET_YAML\n",
            ".ui_token": "SECRET_UI_TOKEN\n",
        }
        self.init_git_repo()
        self.make_task()
        (self.repo / "normal.txt").write_text("visible-A\n")
        for name, content in secrets.items():
            (self.repo / name).write_text(content)
        (self.repo / "node_modules").mkdir(exist_ok=True)
        (self.repo / "node_modules" / "pkg.txt").write_text("SECRET_NODE_MODULE\n")
        self.done()
        info = self.m.task_diff_info(self.task())
        self.assertEqual(info["untracked"], ["normal.txt"])
        blob = json.dumps(info, ensure_ascii=False)
        raw = (Path(self.m.HOME) / "state" / "task_snapshots" / "1-r1.json").read_text()
        for needle in ("SECRET_ENV_VALUE", "SECRET_ENV_LOCAL", "SECRET_PEM", "SECRET_KEY",
                       "SECRET_ID_RSA", "SECRET_CRED", "SECRET_YAML", "SECRET_UI_TOKEN", "SECRET_NODE_MODULE"):
            self.assertNotIn(needle, blob)
            self.assertNotIn(needle, raw)
        self.assertIn("visible-A", info["diff"])

        # 无 Git 目录同样排除敏感文件
        plain = Path(tempfile.mkdtemp(prefix="agenthub-v191-nogit-"))
        self.addCleanup(util.safe_rmtree, plain)
        (plain / ".env").write_text("SECRET_PLAIN_ENV\n")
        (plain / "ok.txt").write_text("plain-ok\n")
        with contextlib.redirect_stdout(io.StringIO()):
            self.m.CMDS["add"](["g", "claude", "--model", "x", "--cwd", str(plain)])
            self.m.CMDS["task"](["add", "T2", "--to", "g"])
        run(self.m, "task", "done", "2", "ok")
        t2 = self.task("2")
        info2 = self.m.task_diff_info(t2)
        self.assertEqual(info2["untracked"], ["ok.txt"])
        raw2 = (Path(self.m.HOME) / "state" / "task_snapshots" / "2-r1.json").read_text()
        self.assertNotIn("SECRET_PLAIN_ENV", raw2)
        self.assertNotIn(".env", raw2)

    def test_second_snapshot_write_failure_does_not_read_old_snapshot(self):
        self.init_git_repo()
        self.make_task()
        (self.repo / "a.txt").write_text("one\nA-old\n")
        self.done()
        old = self.m.task_diff_info(self.task())
        self.assertIn("A-old", old["diff"])
        old_path = Path(self.m.HOME) / "state" / "task_snapshots" / "1-r1.json"
        self.assertTrue(old_path.is_file())
        # 重新开工再做第二轮，制造 r2 写入失败（目标被 symlink 占用）
        run(self.m, "task", "claim", "1")
        (self.repo / "a.txt").write_text("one\nA-old\nB-new\n")
        r2_path = Path(self.m.HOME) / "state" / "task_snapshots" / "1-r2.json"
        os.symlink(str(old_path), str(r2_path))
        self.done()
        t = self.task()
        self.assertEqual(t["delivery_snapshot"]["mode"], "error")
        self.assertEqual(t["delivery_snapshot"]["gen"], 2)
        info = self.m.task_diff_info(t)
        self.assertIn("error", info)
        self.assertEqual(info.get("diff", ""), "")
        self.assertNotIn("A-old", json.dumps(info, ensure_ascii=False))
        # 旧 r1 文件仍在，但绝不能被当成本轮快照读取
        self.assertTrue(old_path.is_file())

    def test_file_count_and_large_file_skips_are_marked_with_names(self):
        plain = Path(tempfile.mkdtemp(prefix="agenthub-v191-limits-"))
        self.addCleanup(util.safe_rmtree, plain)
        (plain / "a.txt").write_text("a\n")
        (plain / "b.txt").write_text("b\n")
        (plain / "c.txt").write_text("c-skipped-by-count\n")
        (plain / "big.txt").write_text("X" * 300)
        with contextlib.redirect_stdout(io.StringIO()):
            self.m.CMDS["add"](["g", "claude", "--model", "x", "--cwd", str(plain)])
            self.m.CMDS["task"](["add", "T", "--to", "g"])
        old_max_files, old_max_bytes = self.m.SNAPSHOT_MAX_FILES, self.m.SNAPSHOT_FILE_MAX_BYTES
        self.m.SNAPSHOT_MAX_FILES = 3
        self.m.SNAPSHOT_FILE_MAX_BYTES = 100
        try:
            run(self.m, "task", "done", "1", "ok")
        finally:
            self.m.SNAPSHOT_MAX_FILES, self.m.SNAPSHOT_FILE_MAX_BYTES = old_max_files, old_max_bytes
        t = self.task("1")
        raw = json.loads((Path(self.m.HOME) / "state" / "task_snapshots" / "1-r1.json").read_text())
        self.assertTrue(raw["snapshot_truncated"])
        self.assertEqual(raw["skipped_limit_count"], 1)
        self.assertIn("c.txt", raw["skipped_limit_files"])
        self.assertIn("big.txt", raw["skipped_large_files"])
        self.assertIn("跳过", raw["notice"])
        self.assertIn("big.txt", raw["notice"])
        self.assertNotIn("X" * 100, raw["diff"])
        info = self.m.task_diff_info(t)
        self.assertTrue(info["truncated"])
        self.assertIn("big.txt", info["notice"])
        self.assertIn("跳过", info["notice"])

    def test_git_command_failure_is_reported_not_silent(self):
        self.init_git_repo()
        self.make_task()
        d = self.m.load(self.m.TASKS, {})
        row = next(x for x in d["items"] if x["id"] == 1)
        row["start_head"] = "deadbeefdeadbeefdeadbeefdeadbeefdeadbeef"
        self.m.save(self.m.TASKS, d)
        self.done()
        t = self.task()
        self.assertEqual(t["delivery_snapshot"]["mode"], "error")
        self.assertIn("diff", t["delivery_snapshot"]["error"])
        info = self.m.task_diff_info(t)
        self.assertIn("error", info)
        self.assertEqual(info.get("diff", ""), "")

    def test_staged_and_committed_sensitive_git_diff_is_excluded(self):
        (self.repo / ".env").write_text("OLD_ENV_SECRET\n")
        self.init_git_repo()  # .env is committed at task baseline
        self.make_task()
        # 已提交的 .env 删除 + 暂存的新 .env 改动，都不能进持久化 diff
        self.git("rm", "-q", ".env")
        self.git("commit", "-qm", "delete env")
        (self.repo / ".env").write_text("NEW_ENV_SECRET\n")
        (self.repo / ".env.local").write_text("LOCAL_ENV_SECRET\n")
        (self.repo / "normal.txt").write_text("visible-git\n")
        self.git("add", ".env", ".env.local", "normal.txt")
        self.done()
        raw = (Path(self.m.HOME) / "state" / "task_snapshots" / "1-r1.json").read_text()
        info = self.m.task_diff_info(self.task())
        blob = raw + json.dumps(info, ensure_ascii=False)
        for needle in ("OLD_ENV_SECRET", "NEW_ENV_SECRET", "LOCAL_ENV_SECRET", ".env"):
            self.assertNotIn(needle, blob)
        paths = {f["path"] for f in info["files"]}
        self.assertIn("normal.txt", paths)
        self.assertNotIn(".env", paths)
        self.assertNotIn(".env.local", paths)
        self.assertIn("visible-git", info["diff"])

    def test_explicit_gen_rejected_when_task_reassigned_and_no_snapshot(self):
        self.init_git_repo()
        self.make_task()
        (self.repo / "a.txt").write_text("one\nA-old\n")
        self.done()
        t = self.task()
        first = self.m.task_diff_info(t)
        self.assertEqual(first["snapshot_gen"], 1)
        # 改派重新开工后 delivery_snapshot 被清空；带旧 gen=1 的分页请求必须报错，不能回退当前目录
        run(self.m, "task", "assign", "1", "w")
        reassigned = self.task()
        self.assertNotIn("delivery_snapshot", reassigned)
        stale = self.m.task_diff_info(reassigned, offset=100, gen=1)
        self.assertIn("error", stale)
        self.assertNotEqual(stale.get("source"), "current")
        self.assertEqual(stale.get("diff", ""), "")
        self.assertNotIn("A-old", json.dumps(stale, ensure_ascii=False))
        # 显式 gen 对缺少快照的任务同样拒绝
        bare = {"id": 1, "status": "进行中", "start_cwd": str(self.repo), "start_head": self._head()}
        self.assertIn("error", self.m.task_diff_info(bare, gen=1))
        # 不带 gen 的普通实时查询仍可返回当前目录
        live = self.m.task_diff_info(reassigned)
        self.assertEqual(live.get("source"), "current")

    def _head(self):
        return self.git("rev-parse", "HEAD").stdout.strip()

    def test_git_output_and_new_files_stop_at_total_limit(self):
        self.init_git_repo()
        self.make_task()
        (self.repo / "big.txt").write_text("A" * 3000 + "\n")
        self.git("add", "big.txt")
        self.git("commit", "-qm", "big tracked")
        (self.repo / "n1.txt").write_text("N1" * 100 + "\n")
        (self.repo / "n2.txt").write_text("N2" * 100 + "\n")
        old_limit = self.m.SNAPSHOT_MAX_CHARS
        self.m.SNAPSHOT_MAX_CHARS = 500
        try:
            self.done()
        finally:
            self.m.SNAPSHOT_MAX_CHARS = old_limit
        raw = json.loads((Path(self.m.HOME) / "state" / "task_snapshots" / "1-r1.json").read_text())
        self.assertTrue(raw["snapshot_truncated"])
        self.assertLessEqual(len(raw["diff"]), 500)
        self.assertIn("上限", raw["notice"])
        self.assertGreaterEqual(raw["skipped_total_count"], 1)
        self.assertIn("n2.txt", raw["skipped_total_files"])
        self.assertNotIn("N2" * 100, raw["diff"])

    def test_snapshot_path_helper_rejects_bad_ids_and_symlinks(self):
        for bad in ("0", "-1", "../x", "abc", "1/2", "", None, True):
            with self.assertRaises((ValueError, OSError, TypeError)):
                self.m._task_snapshot_path(bad, 1)
        for bad_gen in (0, -2, "x", "../1"):
            with self.assertRaises((ValueError, OSError, TypeError)):
                self.m._task_snapshot_path(1, bad_gen)
        base = Path(self.m.HOME) / "state" / "task_snapshots"
        base.mkdir(parents=True, exist_ok=True)
        outside = self.tmp / "outside.json"
        outside.write_text("{}")
        link = base / "1-r1.json"
        os.symlink(str(outside), str(link))
        with self.assertRaises((OSError, ValueError)):
            self.m._task_snapshot_path(1, 1)
        # 快照 JSON 内核验 task_id + gen，内容对不上不能读
        link.unlink()
        bad_file = base / "1-r1.json"
        bad_file.write_text(json.dumps({"task_id": 2, "gen": 1, "diff": "FORGED"}))
        t = {"id": 1, "delivery_snapshot": {"mode": "git", "gen": 1}}
        info = self.m.task_diff_info(t)
        self.assertIn("error", info)
        self.assertEqual(info["diff"], "")


if __name__ == "__main__":
    unittest.main()
