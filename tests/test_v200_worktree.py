"""v2.0 B1：独立任务工作区核心模块 hubworktree.py 测试。"""
import json
import os
import shutil
import stat
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import util

WT = util.load_module(util.ROOT / "hubworktree.py")


class WorktreeBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="agenthub-wt-"))
        self.root = self.tmp / "workspaces"
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        self.git("symbolic-ref", "HEAD", "refs/heads/main")
        self.git("config", "user.email", "t@t")
        self.git("config", "user.name", "t")
        (self.repo / "a.txt").write_text("base-a\n")
        (self.repo / "c.txt").write_text("base-c\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "base")
        self.base = self.git("rev-parse", "HEAD").stdout.strip()

    def tearDown(self):
        for dirpath, dirnames, filenames in os.walk(self.tmp, topdown=True):
            try:
                os.chmod(dirpath, 0o700)
            except OSError:
                pass
            for fn in filenames:
                p = os.path.join(dirpath, fn)
                if not os.path.islink(p):
                    try:
                        os.chmod(p, 0o600)
                    except OSError:
                        pass
        util.safe_rmtree(self.tmp)

    def git(self, *args, cwd=None, check=False):
        p = subprocess.run(["git", "-C", str(cwd or self.repo), *args],
                           capture_output=True, text=True)
        if check and p.returncode != 0:
            raise AssertionError(f"git {args} failed: {p.stderr}")
        return p

    def task(self, tid="1"):
        return {"id": tid, "title": f"task-{tid}"}

    def make_target(self, name="target"):
        self.git("branch", name, self.base, check=True)
        return name

    def status_clean(self, cwd=None):
        return self.git("status", "--porcelain", cwd=cwd).stdout.strip() == ""

    def wt_task(self, tid="1", **kw):
        t = self.task(tid)
        target_ref = kw.pop("target_ref", "main")
        ws = WT.create_worktree(t, workspace_root=self.root, project_id="p1", task_id=tid,
                                repo_root=self.repo, base_ref="main", target_ref=target_ref,
                                owner="worker", session_id=f"s{tid}", **kw)
        return t, ws

    def commit_all(self, path, msg, filename="a.txt", text="changed\n"):
        (Path(path) / filename).write_text(text)
        self.git("add", filename, cwd=path, check=True)
        self.git("commit", "-qm", msg, cwd=path, check=True)
        return self.git("rev-parse", "HEAD", cwd=path).stdout.strip()


class WorktreeIsolationTest(WorktreeBase):
    def test_two_tasks_same_base_have_isolated_worktrees_and_main_untouched(self):
        t1, w1 = self.wt_task("1")
        t2, w2 = self.wt_task("2")
        self.assertEqual(w1["state"], "ready")
        self.assertEqual(w2["state"], "ready")
        self.assertEqual(w1["base_sha"], self.base)
        self.assertEqual(w2["base_sha"], self.base)
        self.assertEqual(w1["mode"], "worktree")
        self.assertNotEqual(w1["id"], w2["id"])
        self.assertNotEqual(w1["path"], w2["path"])
        self.assertTrue(w1["branch"].startswith("thub/p1/1-"))
        self.assertTrue(w2["branch"].startswith("thub/p1/2-"))
        self.assertNotEqual(w1["branch"], w2["branch"])
        p1, p2 = Path(w1["path"]), Path(w2["path"])
        self.assertTrue(p1.is_dir() and p2.is_dir())
        self.assertEqual((p1 / "a.txt").read_text(), "base-a\n")
        # A/B 修改同一个文件互不可见
        (p1 / "a.txt").write_text("A-change\n")
        (p2 / "a.txt").write_text("B-change\n")
        self.assertEqual((p1 / "a.txt").read_text(), "A-change\n")
        self.assertEqual((p2 / "a.txt").read_text(), "B-change\n")
        self.assertEqual((self.repo / "a.txt").read_text(), "base-a\n")
        head1 = self.commit_all(p1, "A commit", text="A-committed\n")
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=p2).stdout.strip(), self.base)
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=self.repo).stdout.strip(), self.base)
        # 写入权限只在各自 write_roots 内
        self.assertTrue(WT.can_write(t1, p1 / "a.txt", session_id="s1", generation=1))
        self.assertFalse(WT.can_write(t1, p2 / "a.txt", session_id="s1", generation=1))
        self.assertFalse(WT.can_write(t1, p1 / "a.txt", session_id="other", generation=1))
        self.assertFalse(WT.can_write(t1, p1 / "a.txt", generation=2))
        self.assertTrue(WT.can_write(t2, p2 / "a.txt", session_id="s2", generation=1))
        # 恢复保留推进后的 HEAD，不重置回 base
        WT.recover_workspace(t1)
        self.assertEqual(t1["workspace"]["state"], "ready")
        self.assertEqual(t1["workspace"]["head_sha"], head1)
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=p1).stdout.strip(), head1)

    def test_dirty_main_warns_but_worktree_contains_only_committed_base(self):
        (self.repo / "a.txt").write_text("dirty-main\n")
        (self.repo / "new.txt").write_text("untracked-main\n")
        t, w = self.wt_task("3")
        self.assertEqual(w["state"], "ready")
        self.assertTrue(w.get("warnings"))
        self.assertTrue(w["main_dirty"]["dirty"])
        self.assertIn("a.txt", w["main_dirty"]["unstaged"])
        self.assertIn("new.txt", w["main_dirty"]["untracked"])
        self.assertEqual((Path(w["path"]) / "a.txt").read_text(), "base-a\n")
        self.assertFalse((Path(w["path"]) / "new.txt").exists())
        self.assertEqual((self.repo / "a.txt").read_text(), "dirty-main\n")

    def test_no_git_and_empty_repo_block_without_silent_shared_fallback(self):
        plain = self.tmp / "plain"
        plain.mkdir()
        t = self.task("4")
        w = WT.create_worktree(t, workspace_root=self.root, project_id="p1", task_id="4",
                               repo_root=plain, base_ref="HEAD")
        self.assertEqual(w["state"], "blocked")
        self.assertEqual(w["mode"], "worktree")
        self.assertIn("git", w["last_error"].lower())
        self.assertEqual(t["workspace"]["mode"], "worktree")
        empty = self.tmp / "empty"
        empty.mkdir()
        self.git("init", "-q", cwd=empty)
        t2 = self.task("5")
        w2 = WT.create_worktree(t2, workspace_root=self.root, project_id="p1", task_id="5",
                                repo_root=empty, base_ref="HEAD")
        self.assertEqual(w2["state"], "blocked")
        self.assertEqual(w2["mode"], "worktree")


class WorktreeSafetyTest(WorktreeBase):
    def test_branch_collision_rejected_not_overwritten(self):
        self.git("branch", "thub/p1/1-fixed", self.base)
        with mock.patch.object(WT.secrets, "token_hex", return_value="fixed"):
            t = self.task("1")
            w = WT.create_worktree(t, workspace_root=self.root, project_id="p1", task_id="1",
                                   repo_root=self.repo, base_ref="main")
        self.assertEqual(w["state"], "blocked")
        self.assertIn("branch", w["last_error"].lower())
        self.assertEqual(self.git("rev-parse", "refs/heads/thub/p1/1-fixed").stdout.strip(), self.base)
        self.assertFalse(any(self.root.rglob("*.git")) if self.root.exists() else False)

    def test_path_traversal_and_symlink_rejected(self):
        for bad in ("../evil", "a/b", "..", "", ".hidden/../x"):
            with self.assertRaises(WT.WorkspaceError):
                WT.create_worktree(self.task("6"), workspace_root=self.root, project_id=bad,
                                   task_id="6", repo_root=self.repo, base_ref="main")
        outside = self.tmp / "outside"
        outside.mkdir()
        self.root.mkdir(parents=True, exist_ok=True)
        os.symlink(str(outside), str(self.root / "p2"))
        t = self.task("7")
        with self.assertRaises(WT.WorkspaceError):
            WT.create_worktree(t, workspace_root=self.root, project_id="p2", task_id="7",
                               repo_root=self.repo, base_ref="main")
        self.assertEqual(list(outside.iterdir()), [])
        # 目标路径若是 symlink 也拒绝
        (self.root / "p3").mkdir()
        target = self.root / "p3" / "ws"
        os.symlink(str(outside), str(target))
        with self.assertRaises(WT.WorkspaceError):
            WT.create_worktree(self.task("8"), workspace_root=self.root, project_id="p3",
                               task_id="8", workspace_id="ws", repo_root=self.repo, base_ref="main")
        self.assertEqual(list(outside.iterdir()), [])

    def test_reassign_invalidates_old_session_generation(self):
        t, w = self.wt_task("9")
        path = Path(w["path"]) / "a.txt"
        self.assertTrue(WT.can_write(t, path, session_id="s9", generation=1))
        # 旧进程仍存活时阻止改派
        WT.reassign_workspace(t, "worker2", "s-new", process_checker=lambda sid: True)
        self.assertEqual(w["generation"], 1)
        self.assertTrue(w.get("reassign_blocked"))
        self.assertEqual(w["session_id"], "s9")
        # 旧进程退出后允许改派，旧会话旧代次不能再写
        WT.reassign_workspace(t, "worker2", "s-new", process_checker=lambda sid: False)
        self.assertEqual(w["generation"], 2)
        self.assertEqual(w["session_id"], "s-new")
        self.assertFalse(WT.can_write(t, path, session_id="s9", generation=1))
        self.assertFalse(WT.can_write(t, path, session_id="s9", generation=2))
        self.assertTrue(WT.can_write(t, path, session_id="s-new", generation=2))


class SharedReadonlyTest(WorktreeBase):
    def test_shared_mode_single_writer_waiting_and_archive_preserves(self):
        shared = self.tmp / "shared dir"
        shared.mkdir()
        (shared / "old.txt").write_text("existing\n")
        t1, t2 = self.task("1"), self.task("2")
        w1 = WT.create_shared(t1, workspace_root=self.root, project_id="p1", task_id="1",
                              directory=shared, owner="w1", session_id="s1")
        self.assertEqual(w1["state"], "ready")
        self.assertEqual(w1["write_roots"], [str(shared.resolve())])
        self.assertEqual(w1["existing_changes"]["available"], False)
        w2 = WT.create_shared(t2, workspace_root=self.root, project_id="p1", task_id="2",
                              directory=shared, owner="w2", session_id="s2")
        self.assertEqual(w2["state"], "waiting")
        self.assertEqual(w2["waiting_for"], w1["id"])
        self.assertEqual(w2["write_roots"], [])
        self.assertFalse(WT.can_write(t2, shared / "old.txt", session_id="s2", generation=1))
        self.assertTrue(WT.can_write(t1, shared / "old.txt", session_id="s1", generation=1))
        # 第一个归档后自动唤醒等待任务；原共享目录不删除、原文件保留
        WT.archive_workspace(t1, snapshot_id="snap-s1", tasks=[t1, t2])
        self.assertEqual(w1["state"], "archived")
        self.assertEqual((shared / "old.txt").read_text(), "existing\n")
        self.assertEqual(w2["state"], "ready")
        self.assertEqual(w2["write_roots"], [str(shared.resolve())])
        self.assertTrue(WT.can_write(t2, shared / "old.txt", session_id="s2", generation=1))
        (shared / "old.txt").write_text("updated\n")
        WT.archive_workspace(t2)
        res = WT.cleanup_workspace(t2, confirm=True)
        self.assertTrue(res["ok"])
        self.assertTrue((shared / "old.txt").exists())  # 共享原目录绝不删除
        self.assertEqual((shared / "old.txt").read_text(), "updated\n")
        self.assertTrue(self.status_clean())

    def test_shared_corrupt_lease_fail_closed(self):
        shared = self.tmp / "shared-corrupt"
        shared.mkdir()
        (shared / "old.txt").write_text("existing\n")
        t1, t2 = self.task("60"), self.task("61")
        w1 = WT.create_shared(t1, workspace_root=self.root, project_id="p1", task_id="60",
                              directory=shared, owner="w1", session_id="s1")
        w2 = WT.create_shared(t2, workspace_root=self.root, project_id="p1", task_id="61",
                              directory=shared, owner="w2", session_id="s2")
        self.assertEqual(w1["state"], "ready")
        self.assertEqual(w2["state"], "waiting")
        self.assertTrue(WT.can_write(t1, shared / "old.txt", session_id="s1", generation=1))
        lp = WT._lease_path(self.root, shared)
        self.assertTrue(lp.is_file())
        lease = json.loads(lp.read_text())
        for key in ("workspace_id", "instance_id", "project", "task_id", "generation", "session_id"):
            self.assertIn(key, lease)
        # 损坏租约必须是 fail-closed，不能视为空闲
        lp.write_text("{broken-json", encoding="utf-8")
        self.assertFalse(WT.can_write(t1, shared / "old.txt", session_id="s1", generation=1))
        self.assertEqual(WT.acquire_shared(t2, session_id="s2")["state"], "blocked")
        self.assertEqual(WT.recover_workspace(t1)["state"], "blocked")
        WT.archive_workspace(t1, snapshot_id="snap-corrupt", tasks=[t1, t2])
        self.assertEqual(w2["state"], "blocked")
        self.assertNotIn(str(shared), w2.get("write_roots") or [])
        self.assertFalse(WT.can_write(t2, shared / "old.txt", session_id="s2", generation=1))
        self.assertTrue(lp.exists())
        self.assertEqual(lp.read_text(encoding="utf-8"), "{broken-json")

    def test_shared_lease_binding_fields_enforced(self):
        fields = ("workspace_id", "instance_id", "project", "task_id", "generation", "session_id")
        for idx, field in enumerate(fields):
            shared = self.tmp / f"shared-bind-{idx}"
            shared.mkdir()
            (shared / "f.txt").write_text("x\n")
            tid = f"7{idx}"
            t = self.task(tid)
            w = WT.create_shared(t, workspace_root=self.root, project_id="p1", task_id=tid,
                                 directory=shared, owner="w", session_id="s")
            self.assertEqual(w["state"], "ready")
            lp = WT._lease_path(self.root, shared)
            valid = json.loads(lp.read_text())
            bad = dict(valid)
            if field == "generation":
                bad[field] = int(valid[field]) + 1
            else:
                bad[field] = str(valid[field]) + "-x"
            lp.write_text(json.dumps(bad), encoding="utf-8")
            self.assertFalse(WT.can_write(t, shared / "f.txt", session_id="s", generation=1),
                             f"lease mismatch on {field} must deny write")
            WT.recover_workspace(t)
            self.assertEqual(w["state"], "waiting", f"lease mismatch on {field} must yield waiting")
            lp.write_text(json.dumps(valid), encoding="utf-8")
            w["state"] = "ready"
            w["write_roots"] = [str(shared.resolve())]
            self.assertTrue(WT.can_write(t, shared / "f.txt", session_id="s", generation=1))

    def test_readonly_export_commit_report_write_and_source_write_denied(self):
        t = self.task("10")
        w = WT.create_readonly(t, workspace_root=self.root, project_id="p1", task_id="10",
                               repo_root=self.repo, commit="main", owner="rev", session_id="sr")
        self.assertEqual(w["state"], "ready")
        self.assertEqual(w["mode"], "readonly")
        self.assertEqual(w["review_snapshot_id"], "main")
        self.assertTrue((Path(w["path"]) / "a.txt").is_file())
        self.assertEqual(WT.can_write(t, Path(w["path"]) / "a.txt", session_id="sr", generation=1), False)
        self.assertEqual(Path(w["write_roots"][0]), Path(w["report_dir"]))
        with self.assertRaises(PermissionError):
            (Path(w["path"]) / "a.txt").write_text("hack\n")
        report = WT.write_report(t, "reports/review.md", "审查报告", session_id="sr", generation=1)
        self.assertTrue(report.is_file())
        self.assertEqual(report.read_text(encoding="utf-8"), "审查报告")
        self.assertFalse(str(report).startswith(w["path"] + os.sep))
        with self.assertRaises(WT.WorkspaceError):
            WT.write_report(t, "../escape.md", "no", session_id="sr", generation=1)

    def test_report_dir_overlap_symlink_and_reuse_rejected(self):
        cases = [self.repo, self.repo / "reports-new", self.repo / "a" / "deep", self.tmp]
        for idx, rd in enumerate(cases):
            t = self.task(f"r{idx}")
            w = WT.create_readonly(t, workspace_root=self.root, project_id="p1", task_id=f"r{idx}",
                                   repo_root=self.repo, commit="main", owner="rev",
                                   session_id="sr", report_dir=rd)
            self.assertEqual(w["state"], "blocked", (rd, w.get("last_error")))
            self.assertIn("report_dir", w.get("last_error") or "")
        self.assertFalse((self.repo / "reports-new").exists())
        self.assertFalse((self.repo / "a").exists())
        # symlink report_dir 及其父目录链接必须拒绝
        real = self.tmp / "real-reports"
        real.mkdir()
        link = self.tmp / "link-reports"
        os.symlink(str(real), str(link))
        t = self.task("r10")
        w = WT.create_readonly(t, workspace_root=self.root, project_id="p1", task_id="r10",
                               repo_root=self.repo, commit="main", owner="rev",
                               session_id="sr", report_dir=link)
        self.assertEqual(w["state"], "blocked")
        self.assertEqual(list(real.iterdir()), [])
        parent_link = self.tmp / "parent-link"
        os.symlink(str(self.tmp), str(parent_link))
        t = self.task("r11")
        w = WT.create_readonly(t, workspace_root=self.root, project_id="p1", task_id="r11",
                               repo_root=self.repo, commit="main", owner="rev",
                               session_id="sr", report_dir=parent_link / "rep-escape")
        self.assertEqual(w["state"], "blocked")
        self.assertFalse((self.tmp / "rep-escape").exists())
        # 复用非空目录必须拒绝
        nonempty = self.tmp / "dirty-reports"
        nonempty.mkdir()
        (nonempty / "old.md").write_text("old")
        t = self.task("r12")
        w = WT.create_readonly(t, workspace_root=self.root, project_id="p1", task_id="r12",
                               repo_root=self.repo, commit="main", owner="rev",
                               session_id="sr", report_dir=nonempty)
        self.assertEqual(w["state"], "blocked")
        self.assertEqual((nonempty / "old.md").read_text(), "old")
        # 显式空目录创建成功并绑定 marker
        good = self.tmp / "good-reports"
        good.mkdir()
        t = self.task("r13")
        w = WT.create_readonly(t, workspace_root=self.root, project_id="p1", task_id="r13",
                               repo_root=self.repo, commit="main", owner="rev",
                               session_id="sr", report_dir=good)
        self.assertEqual(w["state"], "ready", w.get("last_error"))
        self.assertTrue((good / ".thub-report.json").is_file())
        rep = WT.write_report(t, "review.md", "ok", session_id="sr", generation=1)
        self.assertEqual(rep.read_text(encoding="utf-8"), "ok")

    def test_write_report_uses_dir_fd_and_marker_binding(self):
        t = self.task("rd1")
        w = WT.create_readonly(t, workspace_root=self.root, project_id="p1", task_id="rd1",
                               repo_root=self.repo, commit="main", owner="rev",
                               session_id="sr")
        report_dir = Path(w["report_dir"])
        outside = self.tmp / "outside-report"
        outside.mkdir()
        # 子目录 symlink 必须拒绝且不写到外部
        os.symlink(str(outside), str(report_dir / "sub"))
        with self.assertRaises(WT.WorkspaceError):
            WT.write_report(t, "sub/escape.md", "bad", session_id="sr", generation=1)
        self.assertEqual(list(outside.iterdir()), [])
        # 最终文件 symlink 必须拒绝且不覆盖目标
        victim = outside / "victim.txt"
        victim.write_text("orig")
        os.symlink(str(victim), str(report_dir / "evil.md"))
        with self.assertRaises(WT.WorkspaceError):
            WT.write_report(t, "evil.md", "hack", session_id="sr", generation=1)
        self.assertEqual(victim.read_text(), "orig")
        # 保留文件名拒绝
        with self.assertRaises(WT.WorkspaceError):
            WT.write_report(t, ".thub-report.json", "{}", session_id="sr", generation=1)
        # marker 篡改或缺失后拒绝写入
        marker = report_dir / ".thub-report.json"
        orig_marker = marker.read_text(encoding="utf-8")
        marker.write_text('{"workspace_id":"other"}', encoding="utf-8")
        with self.assertRaises(WT.WorkspaceError):
            WT.write_report(t, "ok.md", "no", session_id="sr", generation=1)
        marker.unlink()
        with self.assertRaises(WT.WorkspaceError):
            WT.write_report(t, "ok.md", "no", session_id="sr", generation=1)
        marker.write_text(orig_marker, encoding="utf-8")
        rep = WT.write_report(t, "nested/dir/report.md", "fine", session_id="sr", generation=1)
        self.assertEqual(rep.read_text(encoding="utf-8"), "fine")
        self.assertEqual(list(outside.iterdir()), [outside / "victim.txt"])

    def test_readonly_exports_a3_snapshot_diff(self):
        # 从 base 创建一个临时 worktree，提交 A 内容，再构造 A3 风格快照（start_head + diff）
        base = self.base
        tmp_wt = self.tmp / "snap-source"
        self.git("worktree", "add", "-b", "tmp-snap", str(tmp_wt), base)
        (tmp_wt / "a.txt").write_text("snapshot-delivery\n")
        (tmp_wt / "new.txt").write_text("brand-new\n")
        self.git("add", "-A", cwd=tmp_wt)
        diff = self.git("diff", base, cwd=tmp_wt).stdout + (
            "diff --git a/new.txt b/new.txt\nnew file mode 100644\n--- /dev/null\n"
            "+++ b/new.txt\n@@ -0,0 +1,1 @@\n+brand-new\n")
        self.git("worktree", "remove", str(tmp_wt))
        snap = {"cwd": str(self.repo), "start_head": base, "diff": diff, "gen": 3, "task_id": 1}
        t = self.task("11")
        w = WT.create_readonly(t, workspace_root=self.root, project_id="p1", task_id="11",
                               snapshot=snap, owner="rev", session_id="sr")
        self.assertEqual(w["state"], "ready", w.get("last_error"))
        self.assertEqual((Path(w["path"]) / "a.txt").read_text(), "snapshot-delivery\n")
        self.assertEqual((Path(w["path"]) / "new.txt").read_text(), "brand-new\n")
        self.assertTrue(w["review_snapshot_id"])
        with self.assertRaises(PermissionError):
            (Path(w["path"]) / "new.txt").write_text("nope\n")


class ArchiveMergeRecoveryTest(WorktreeBase):
    def test_archive_dirty_preserves_and_cleanup_blocked(self):
        t, w = self.wt_task("20")
        # 未交付：未暂存修改 + 新文件 + 分支提交
        (Path(w["path"]) / "a.txt").write_text("uncommitted\n")
        (Path(w["path"]) / "new.txt").write_text("untracked\n")
        head = self.commit_all(w["path"], "task commit", filename="c.txt", text="committed-c\n")
        WT.archive_workspace(t, snapshot_id="snap-20", reason="done")
        self.assertEqual(w["state"], "archived")
        self.assertEqual(w["snapshot_ids"], ["snap-20"])
        info = w["archive_info"]
        self.assertIn("a.txt", info["dirty_files"])
        self.assertIn("new.txt", info["untracked_files"])
        self.assertIn(head, info["unmerged_commits"])
        # 归档保留目录、分支和未交付文件
        self.assertTrue((Path(w["path"]) / "a.txt").exists())
        self.assertTrue((Path(w["path"]) / "new.txt").exists())
        self.assertTrue(self.git("show-ref", "--verify", f"refs/heads/{w['branch']}").returncode == 0)
        res = WT.cleanup_workspace(t, confirm=False)
        self.assertFalse(res["ok"])
        res = WT.cleanup_workspace(t, confirm=True)
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], "blocked")
        self.assertTrue(w.get("cleanup_blocked"))
        self.assertTrue((Path(w["path"]) / "new.txt").exists())
        self.git("show-ref", "--verify", f"refs/heads/{w['branch']}", check=True)
        self.assertTrue(self.status_clean())

    def test_archive_clean_worktree_can_cleanup(self):
        t, w = self.wt_task("21")
        WT.archive_workspace(t)
        res = WT.cleanup_workspace(t, confirm=True)
        self.assertTrue(res["ok"], res)
        self.assertFalse(Path(w["path"]).exists())
        self.assertTrue(self.git("show-ref", "--verify", f"refs/heads/{w['branch']}").returncode == 0)
        self.assertTrue(self.status_clean())

    def test_cleanup_requires_strict_confirm_instance_and_status(self):
        t, w = self.wt_task("70")
        WT.archive_workspace(t)
        for bad in ("false", "true", 1, 0, None):
            r = WT.cleanup_workspace(t, confirm=bad)
            self.assertFalse(r["ok"], bad)
            self.assertEqual(r["status"], "refused")
        self.assertTrue(Path(w["path"]).is_dir())
        r = WT.cleanup_workspace(t, confirm=True, instance_id="wrong")
        self.assertFalse(r["ok"])
        self.assertEqual(r["status"], "blocked")
        self.assertIn("instance_id", r["error"])
        self.assertTrue(Path(w["path"]).is_dir())
        orig = w["archive_instance_id"]
        w["archive_instance_id"] = "tampered"
        r = WT.cleanup_workspace(t, confirm=True)
        self.assertEqual(r["status"], "blocked")
        self.assertIn("instance_id", r["error"])
        self.assertTrue(Path(w["path"]).is_dir())
        w["archive_instance_id"] = orig
        # 状态读取失败一律阻止清理
        git_file = Path(w["path"]) / ".git"
        saved = git_file.read_text(encoding="utf-8") if git_file.is_file() else None
        if git_file.is_dir():
            shutil.rmtree(git_file)
        else:
            git_file.unlink()
        r = WT.cleanup_workspace(t, confirm=True)
        self.assertFalse(r["ok"])
        self.assertEqual(r["status"], "blocked")
        self.assertIn("status", r["error"].lower())
        self.assertTrue(Path(w["path"]).is_dir())
        if saved is not None:
            git_file.write_text(saved, encoding="utf-8")
        r = WT.cleanup_workspace(t, confirm=True, instance_id=w["instance_id"])
        self.assertTrue(r["ok"], r)
        self.assertFalse(Path(w["path"]).exists())
        self.assertTrue(self.status_clean())

    def test_cleanup_readonly_blocks_when_report_marker_lost(self):
        t = self.task("71")
        w = WT.create_readonly(t, workspace_root=self.root, project_id="p1", task_id="71",
                               repo_root=self.repo, commit="main", owner="rev",
                               session_id="sr")
        self.assertEqual(w["state"], "ready", w.get("last_error"))
        WT.archive_workspace(t)
        marker = Path(w["report_dir"]) / ".thub-report.json"
        marker.unlink()
        r = WT.cleanup_workspace(t, confirm=True)
        self.assertFalse(r["ok"])
        self.assertEqual(r["status"], "blocked")
        self.assertIn("status read failed", r["error"])
        self.assertTrue(Path(w["path"]).is_dir())

    def test_merge_acceptance_preflight_conflict_and_clean_status(self):
        target = self.make_target()
        ta, wa = self.wt_task("30", target_ref=target)
        tb, wb = self.wt_task("31", target_ref=target)
        self.commit_all(wa["path"], "A change", filename="a.txt", text="line A\n")
        self.commit_all(wb["path"], "B change", filename="a.txt", text="line B\n")
        # 未批准拒绝
        r0 = WT.merge_workspace(ta, target, approved=False, accepted=True)
        self.assertFalse(r0["ok"])
        # accepted 默认 False，必须显式 True
        r_default = WT.merge_workspace(ta, target, approved=True)
        self.assertFalse(r_default["ok"])
        self.assertEqual(r_default["status"], "refused")
        # 未经预检拒绝
        r_no_pre = WT.merge_workspace(ta, target, approved=True, accepted=True)
        self.assertFalse(r_no_pre["ok"])
        self.assertEqual(r_no_pre["status"], "preflight_required")
        self.assertEqual(self.git("show", f"{target}:a.txt").stdout, "base-a\n")
        # 批准合入 A
        WT.preflight_merge(ta, target)
        ra = WT.merge_workspace(ta, target, approved=True, accepted=True)
        self.assertTrue(ra["ok"], ra)
        self.assertEqual(self.git("show", f"{target}:a.txt").stdout, "line A\n")
        # 主目录工作区文件未被改写（禁止覆盖用户当前工作目录）
        self.assertEqual((self.repo / "a.txt").read_text(), "base-a\n")
        self.assertEqual((self.repo / "c.txt").read_text(), "base-c\n")
        self.assertTrue(self.status_clean())
        # 合入 B 冲突：转人工，保留冲突集成目录与双方内容，目标分支不变
        WT.preflight_merge(tb, target)
        rb = WT.merge_workspace(tb, target, approved=True, accepted=True)
        self.assertFalse(rb["ok"])
        self.assertEqual(rb["status"], "conflict")
        self.assertIn("a.txt", rb["conflicts"])
        self.assertEqual(wb["state"], "conflict")
        conflict_dir = Path(rb["integration_path"])
        self.assertTrue(conflict_dir.is_dir())
        conflict_text = (conflict_dir / "a.txt").read_text()
        self.assertIn("line A", conflict_text)
        self.assertIn("line B", conflict_text)
        self.assertIn("<<<<<<<", conflict_text)
        self.assertIn("=======", conflict_text)
        self.assertIn(">>>>>>>", conflict_text)
        self.assertEqual(self.git("show", f"{target}:a.txt").stdout, "line A\n")
        self.assertTrue(self.status_clean())
        # 冲突未解决时再次 merge 挂起，不再改目标
        r2 = WT.merge_workspace(tb, target, approved=True, accepted=True)
        self.assertFalse(r2["ok"])
        self.assertEqual(r2["status"], "conflict")
        self.assertEqual(self.git("show", f"{target}:a.txt").stdout, "line A\n")
        self.assertTrue(self.status_clean())

    def test_merge_target_checked_out_refuses_manual_merge_before_staging(self):
        t, w = self.wt_task("50")  # target_ref 默认 main，正被主仓库工作区检出
        self.commit_all(w["path"], "A change", filename="a.txt", text="line A\n")
        main_before = self.git("rev-parse", "refs/heads/main").stdout.strip()
        WT.preflight_merge(t, "main")
        r = WT.merge_workspace(t, "main", approved=True, accepted=True)
        self.assertFalse(r["ok"])
        self.assertEqual(r["status"], "needs_human")
        self.assertTrue(r.get("manual_merge"))
        self.assertEqual(r.get("reason"), "target_checked_out")
        self.assertEqual(self.git("rev-parse", "refs/heads/main").stdout.strip(), main_before)
        self.assertEqual((self.repo / "a.txt").read_text(), "base-a\n")
        self.assertTrue(self.status_clean())
        self.assertEqual(w["state"], "ready")
        # 脏工作区 include_uncommitted=True 也必须在 add/commit 前拒绝
        t2, w2 = self.wt_task("51")
        head0 = self.git("rev-parse", "HEAD", cwd=w2["path"]).stdout.strip()
        WT.preflight_merge(t2, "main")
        (Path(w2["path"]) / "a.txt").write_text("dirty-uncommitted\n")
        (Path(w2["path"]) / "new.txt").write_text("untracked\n")
        r2 = WT.merge_workspace(t2, "main", approved=True, accepted=True,
                                include_uncommitted=True)
        self.assertFalse(r2["ok"])
        self.assertEqual(r2["status"], "needs_human")
        self.assertEqual(r2.get("reason"), "target_checked_out")
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=w2["path"]).stdout.strip(), head0)
        self.assertEqual(self.git("rev-parse", f"refs/heads/{w2['branch']}").stdout.strip(), head0)
        st = WT._status_info(w2["path"])
        self.assertIn("a.txt", st["unstaged"])
        self.assertIn("new.txt", st["untracked"])
        self.assertEqual(self.git("rev-parse", "refs/heads/main").stdout.strip(), main_before)
        self.assertTrue(self.status_clean())

    def test_merge_preflight_binds_source_and_target_sha(self):
        target = self.make_target()
        t, w = self.wt_task("53", target_ref=target)
        self.commit_all(w["path"], "first", filename="a.txt", text="first\n")
        WT.preflight_merge(t, target)
        self.commit_all(w["path"], "second", filename="a.txt", text="second\n")
        r = WT.merge_workspace(t, target, approved=True, accepted=True)
        self.assertFalse(r["ok"])
        self.assertEqual(r["status"], "source_moved")
        self.assertEqual(self.git("show", f"{target}:a.txt").stdout, "base-a\n")
        self.assertTrue(self.status_clean())
        # 重新预检后目标分支在非检出状态下移动，旧预检拒绝
        WT.preflight_merge(t, target)
        tree = self.git("rev-parse", f"{target}^{{tree}}").stdout.strip()
        new = self.git("commit-tree", tree, "-m", "target moved").stdout.strip()
        self.git("update-ref", "refs/heads/target", new, self.base, check=True)
        r2 = WT.merge_workspace(t, target, approved=True, accepted=True)
        self.assertFalse(r2["ok"])
        self.assertEqual(r2["status"], "target_moved")
        self.assertEqual(self.git("rev-parse", "refs/heads/target").stdout.strip(), new)
        self.assertTrue(self.status_clean())

    def test_merge_include_uncommitted_identity_and_clean_success(self):
        target = self.make_target()
        # 正常 include_uncommitted
        t, w = self.wt_task("54", target_ref=target)
        (Path(w["path"]) / "a.txt").write_text("uncommitted-a\n")
        (Path(w["path"]) / "new.txt").write_text("untracked-new\n")
        WT.preflight_merge(t, target)
        old_pre_sha = w["merge_preflight"]["source_sha"]
        r = WT.merge_workspace(t, target, approved=True, accepted=True, include_uncommitted=True)
        self.assertFalse(r["ok"])
        self.assertEqual(r["status"], "preflight_required")
        self.assertEqual(w["merge_preflight"]["source_sha"], old_pre_sha)
        self.assertEqual(self.git("show", f"{target}:a.txt").stdout, "base-a\n")
        self.assertFalse(WT._status_info(w["path"])["dirty"])
        self.assertIn("merged_uncommitted_commit", w)
        WT.preflight_merge(t, target)
        self.assertEqual(w["merge_preflight"]["source_sha"], w["merged_uncommitted_commit"])
        r = WT.merge_workspace(t, target, approved=True, accepted=True)
        self.assertTrue(r["ok"], r)
        self.assertEqual(self.git("show", f"{target}:a.txt").stdout, "uncommitted-a\n")
        self.assertEqual(self.git("show", f"{target}:new.txt").stdout, "untracked-new\n")
        self.assertFalse(WT._status_info(w["path"])["dirty"])
        self.assertTrue(self.status_clean())
        # 分支身份被切走：拒绝且不 add/commit
        t2, w2 = self.wt_task("55", target_ref=target)
        WT.preflight_merge(t2, target)
        (Path(w2["path"]) / "a.txt").write_text("dirty-evil\n")
        (Path(w2["path"]) / "new.txt").write_text("new-evil\n")
        self.git("checkout", "-qb", "evil-branch", cwd=w2["path"], check=True)
        r2 = WT.merge_workspace(t2, target, approved=True, accepted=True, include_uncommitted=True)
        self.assertFalse(r2["ok"])
        self.assertEqual(r2["status"], "identity_mismatch")
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=w2["path"]).stdout.strip(), self.base)
        self.assertEqual(self.git("rev-parse", f"refs/heads/{w2['branch']}").stdout.strip(), self.base)
        st2 = WT._status_info(w2["path"])
        self.assertTrue(st2["dirty"])
        self.assertIn("a.txt", st2["unstaged"])
        self.assertIn("new.txt", st2["untracked"])
        self.assertEqual(self.git("show", f"{target}:a.txt").stdout, "uncommitted-a\n")
        self.assertTrue(self.status_clean())
        # 仓库身份被篡改：拒绝且不 add/commit
        repo2 = self.tmp / "repo2"
        repo2.mkdir()
        self.git("init", "-q", cwd=repo2, check=True)
        self.git("config", "user.email", "t@t", cwd=repo2, check=True)
        self.git("config", "user.name", "t", cwd=repo2, check=True)
        (repo2 / "a.txt").write_text("other\n")
        self.git("add", "-A", cwd=repo2, check=True)
        self.git("commit", "-qm", "other", cwd=repo2, check=True)
        t3, w3 = self.wt_task("56", target_ref=target)
        WT.preflight_merge(t3, target)
        (Path(w3["path"]) / "a.txt").write_text("dirty-repo-tamper\n")
        saved_repo = w3["repo_root"]
        w3["repo_root"] = str(repo2)
        r3 = WT.merge_workspace(t3, target, approved=True, accepted=True, include_uncommitted=True)
        self.assertFalse(r3["ok"])
        self.assertEqual(r3["status"], "identity_mismatch")
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=w3["path"]).stdout.strip(), self.base)
        self.assertTrue(WT._status_info(w3["path"])["dirty"])
        w3["repo_root"] = saved_repo
        # 工作区路径被替换为另一个工作区：拒绝且不污染另一个工作区
        t4, w4 = self.wt_task("57", target_ref=target)
        WT.preflight_merge(t4, target)
        _, other_w = self.wt_task("58", target_ref=target)
        (Path(w4["path"]) / "a.txt").write_text("dirty-path-tamper\n")
        saved_path = w4["path"]
        w4["path"] = other_w["path"]
        r4 = WT.merge_workspace(t4, target, approved=True, accepted=True, include_uncommitted=True)
        self.assertFalse(r4["ok"])
        self.assertEqual(r4["status"], "identity_mismatch")
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=other_w["path"]).stdout.strip(), self.base)
        self.assertTrue(self.status_clean(cwd=other_w["path"]))
        self.assertEqual(self.git("rev-parse", f"refs/heads/{other_w['branch']}").stdout.strip(), self.base)
        w4["path"] = saved_path
        self.assertTrue(WT._status_info(w4["path"])["dirty"])
        self.assertTrue(self.status_clean())

    def test_merge_dirty_guard_without_include(self):
        target = self.make_target()
        t, w = self.wt_task("59", target_ref=target)
        (Path(w["path"]) / "a.txt").write_text("dirty\n")
        WT.preflight_merge(t, target)
        r = WT.merge_workspace(t, target, approved=True, accepted=True)
        self.assertFalse(r["ok"])
        self.assertEqual(r["status"], "dirty")
        self.assertEqual(self.git("show", f"{target}:a.txt").stdout, "base-a\n")
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=w["path"]).stdout.strip(), self.base)
        self.assertTrue(self.status_clean())

    def test_cleanup_readonly_requires_source_instance_marker(self):
        t = self.task("72")
        w = WT.create_readonly(t, workspace_root=self.root, project_id="p1", task_id="72",
                               repo_root=self.repo, commit="main", owner="rev", session_id="sr")
        self.assertEqual(w["state"], "ready", w.get("last_error"))
        src = Path(w["path"])
        marker = src / ".thub-readonly.json"
        self.assertTrue(marker.is_file())
        WT.archive_workspace(t)
        # 只篡改副本自身实例 marker（report marker 保持完好）
        os.chmod(src, 0o700)
        os.chmod(marker, 0o600)
        orig = marker.read_text(encoding="utf-8")
        marker.write_text('{"workspace_id":"other","instance_id":"x","kind":"thub-readonly"}',
                          encoding="utf-8")
        r = WT.cleanup_workspace(t, confirm=True)
        self.assertFalse(r["ok"])
        self.assertEqual(r["status"], "blocked")
        self.assertIn("readonly source", r["error"])
        self.assertTrue(src.is_dir())
        self.assertTrue((Path(w["report_dir"]) / ".thub-report.json").is_file())
        # 删除副本 marker 也必须阻止
        marker.unlink()
        r2 = WT.cleanup_workspace(t, confirm=True)
        self.assertFalse(r2["ok"])
        self.assertEqual(r2["status"], "blocked")
        self.assertTrue(src.is_dir())
        # 恢复 marker 后才允许清理
        marker.write_text(orig, encoding="utf-8")
        r3 = WT.cleanup_workspace(t, confirm=True)
        self.assertTrue(r3["ok"], r3)
        self.assertFalse(src.exists())

    def test_report_dir_rejected_when_inside_snapshot_source_dir(self):
        src = self.tmp / "snapshot-source"
        src.mkdir()
        (src / "file.txt").write_text("src-data\n")
        snap = {"source_dir": str(src)}
        cases = [src / "reports", src, src / "a" / "deep"]
        for idx, rd in enumerate(cases):
            t = self.task(f"sd{idx}")
            w = WT.create_readonly(t, workspace_root=self.root, project_id="p1",
                                   task_id=f"sd{idx}", snapshot=snap, owner="rev",
                                   session_id="sr", report_dir=rd)
            self.assertEqual(w["state"], "blocked", (rd, w.get("last_error")))
            self.assertIn("source_dir", w.get("last_error") or "")
        self.assertFalse((src / "reports").exists())
        self.assertFalse((src / "a").exists())
        self.assertEqual((src / "file.txt").read_text(), "src-data\n")
        good = self.tmp / "snap-reports"
        good.mkdir()
        t = self.task("sd9")
        w = WT.create_readonly(t, workspace_root=self.root, project_id="p1", task_id="sd9",
                               snapshot=snap, owner="rev", session_id="sr", report_dir=good)
        self.assertEqual(w["state"], "ready", w.get("last_error"))
        self.assertEqual((Path(w["path"]) / "file.txt").read_text(), "src-data\n")
        self.assertTrue((Path(w["path"]) / ".thub-readonly.json").is_file())

    def test_include_uncommitted_strict_bool_and_repreflight(self):
        target = self.make_target()
        t, w = self.wt_task("81", target_ref=target)
        (Path(w["path"]) / "a.txt").write_text("dirty\n")
        WT.preflight_merge(t, target)
        old_pre_sha = w["merge_preflight"]["source_sha"]
        for bad in ("false", "true", 1, 0):
            r = WT.merge_workspace(t, target, approved=True, accepted=True,
                                   include_uncommitted=bad)
            self.assertFalse(r["ok"], bad)
            self.assertEqual(r["status"], "refused")
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=w["path"]).stdout.strip(), self.base)
        self.assertTrue(WT._status_info(w["path"])["dirty"])
        self.assertEqual(w["merge_preflight"]["source_sha"], old_pre_sha)
        # True 会形成交付提交，但不得静默改写已获批源 SHA，必须重新预检
        r = WT.merge_workspace(t, target, approved=True, accepted=True, include_uncommitted=True)
        self.assertFalse(r["ok"])
        self.assertEqual(r["status"], "preflight_required")
        new_sha = r["commit"]
        self.assertTrue(new_sha)
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=w["path"]).stdout.strip(), new_sha)
        self.assertEqual(w["merge_preflight"]["source_sha"], old_pre_sha)
        self.assertEqual(self.git("show", f"{target}:a.txt").stdout, "base-a\n")
        self.assertFalse(WT._status_info(w["path"])["dirty"])
        r_stale = WT.merge_workspace(t, target, approved=True, accepted=True)
        self.assertFalse(r_stale["ok"])
        self.assertEqual(r_stale["status"], "source_moved")
        self.assertEqual(self.git("show", f"{target}:a.txt").stdout, "base-a\n")
        WT.preflight_merge(t, target)
        self.assertEqual(w["merge_preflight"]["source_sha"], new_sha)
        r_ok = WT.merge_workspace(t, target, approved=True, accepted=True)
        self.assertTrue(r_ok["ok"], r_ok)
        self.assertEqual(self.git("show", f"{target}:a.txt").stdout, "dirty\n")
        self.assertTrue(self.status_clean())

    def test_worktree_list_failure_fail_closed(self):
        target = self.make_target()
        t, w = self.wt_task("80", target_ref=target)
        self.commit_all(w["path"], "A change", filename="a.txt", text="line A\n")
        WT.preflight_merge(t, target)
        fail = subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr="boom")
        with mock.patch.object(WT, "_git", return_value=fail):
            with self.assertRaises(WT.WorkspaceError):
                WT._worktree_entries(self.repo)
        empty = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
        with mock.patch.object(WT, "_git", return_value=empty):
            with self.assertRaises(WT.WorkspaceError):
                WT._worktree_entries(self.repo)

        def boom(repo):
            raise WT.WorkspaceError("git worktree list failed: boom")

        with mock.patch.object(WT, "_worktree_entries", side_effect=boom):
            with self.assertRaises(WT.WorkspaceError):
                WT.preflight_merge(t, target)
        # 直达目标检出检查：worktree list 报错必须 fail-closed，不能当作目标未检出
        with mock.patch.object(WT, "_verify_worktree_identity", return_value=(True, "")), \
                mock.patch.object(WT, "_worktree_entries", side_effect=boom):
            r = WT.merge_workspace(t, target, approved=True, accepted=True)
        self.assertFalse(r["ok"])
        self.assertEqual(r["status"], "blocked")
        self.assertIn("worktree list", r["error"])
        self.assertEqual(self.git("show", f"{target}:a.txt").stdout, "base-a\n")
        self.assertEqual(self.git("rev-parse", f"refs/heads/{target}").stdout.strip(), self.base)
        self.assertTrue(self.status_clean())
        r2 = WT.merge_workspace(t, target, approved=True, accepted=True)
        self.assertTrue(r2["ok"], r2)
        self.assertEqual(self.git("show", f"{target}:a.txt").stdout, "line A\n")
        self.assertTrue(self.status_clean())

    def test_recovery_preparing_retryable_repair_and_needs_human(self):
        # 正常推进后恢复：保留 HEAD
        t, w = self.wt_task("40")
        head = self.commit_all(w["path"], "advance", filename="c.txt", text="c-advanced\n")
        WT.recover_workspace(t)
        self.assertEqual(t["workspace"]["state"], "ready")
        self.assertEqual(t["workspace"]["head_sha"], head)
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=w["path"]).stdout.strip(), head)
        # 创建中断但目录与分支均匹配：补登记 ready
        w["state"] = "preparing"
        WT.recover_workspace(t)
        self.assertEqual(w["state"], "ready")
        self.assertEqual(w["recovery"]["action"], "recovered_ready")
        self.assertEqual(w["head_sha"], head)
        # preparing 且目录/分支均不存在：可幂等重试
        t2 = self.task("41")
        w2 = WT.create_worktree(t2, workspace_root=self.root, project_id="p1", task_id="41",
                                repo_root=self.repo, base_ref="main")
        branch2, path2 = w2["branch"], w2["path"]
        # 模拟创建中断现场：移除本轮 worktree 与分支，但保留 preparing 计划
        self.git("worktree", "remove", path2)
        self.git("branch", "-d", branch2)
        w2["state"] = "preparing"
        WT.recover_workspace(t2)
        self.assertEqual(w2["state"], "preparing")
        self.assertTrue(w2.get("retryable"))
        self.assertEqual(w2["recovery"]["action"], "retryable")
        WT.retry_workspace(t2)
        self.assertEqual(w2["state"], "ready")
        self.assertTrue(Path(path2).is_dir())
        self.assertTrue(self.git("show-ref", "--verify", f"refs/heads/{branch2}").returncode == 0)
        # 已运行工作区丢失 -> blocked/needs_human，不重置
        self.git("worktree", "remove", path2)
        WT.recover_workspace(t2)
        self.assertEqual(w2["state"], "blocked")
        self.assertEqual(w2["recovery"]["action"], "needs_human")
        # 身份不符：分支被切走 -> blocked
        t3, w3 = self.wt_task("42")
        self.git("checkout", "-qb", "other-branch", cwd=w3["path"])
        WT.recover_workspace(t3)
        self.assertEqual(w3["state"], "blocked")
        self.assertIn("mismatch", w3["last_error"].lower())


if __name__ == "__main__":
    unittest.main()
