"""#402 W2：恢复清单区分替换(R)与新增(A)，先写后动；任一中断点再恢复都幂等，不误删已还原旧文件。"""
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

import util

ROOT = util.ROOT


class W2RestoreIdempotentTest(unittest.TestCase):
    def setUp(self):
        self.tmp, _ = util.isolated_env()
        self.addCleanup(util.safe_rmtree, self.tmp)
        self.src = self.tmp / "src"
        shutil.copytree(ROOT, self.src, ignore=shutil.ignore_patterns(
            ".git", "tests", "desktop", "__pycache__", "*.pyc"))
        self.sysbin = self.tmp / "sysbin"
        self.sysbin.mkdir()
        (self.sysbin / "python3").symlink_to(sys.executable)
        tmux = self.sysbin / "tmux"
        tmux.write_text("#!/bin/sh\necho 'tmux 3.4'\n", encoding="utf-8")
        tmux.chmod(0o755)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.root = self.tmp / "root"
        self.root.mkdir()
        self.old = {
            "hub": "OLD-HUB\n",
            "ui.html": "OLD-UI\n",
            "projects.json": '{"projects": {"hq": {"name": "hq"}}}\n',
            "config.json": '{"lang": "zh"}\n',
        }
        for rel, text in self.old.items():
            (self.root / rel).write_text(text, encoding="utf-8")

    def run_install(self, root=None, extra=None):
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("HUB_", "AGENTHUB_", "TMUXHUB_"))}
        env.update({
            "HOME": str(self.home), "PATH": f"{self.sysbin}:/usr/bin:/bin:/usr/sbin:/sbin",
            "HUB_BACKUP_DIR": str(self.tmp / "bak"), "HUB_TMP_DIR": str(self.tmp / "tmp"),
            "HUB_NO_AUTOUP": "1", "HUB_TMUX_SOCKET": f"w2-{os.getpid()}",
            "HUB_NOTIFY": "0", "HUB_LANG": "zh", "LANG": "zh_CN.UTF-8",
        })
        if extra:
            env.update(extra)
        return subprocess.run(
            ["sh", str(self.src / "install.sh"), "--root", str(root or self.root),
             "--launchd-dir", str(self.tmp / "la"), "--no-register", "--skip-open", "--no-apps",
             "--bin-dir", str(self.tmp / "bin")],
            env=env, capture_output=True, text=True, timeout=120)

    def make_crash_after_commit(self):
        r = self.run_install(extra={"HUB_INSTALL_FAULT": "after_commit"})
        self.assertNotEqual(r.returncode, 0)
        self.assertTrue((self.root / ".install-backup").is_dir())
        self.assertTrue((self.root / ".install-commit").is_file())

    def break_source(self):
        (self.src / "ui.html").unlink()

    def test_partial_restore_then_recover_keeps_restored_old_file(self):
        self.make_crash_after_commit()
        backup = self.root / ".install-backup"
        moved = backup / "hub"
        self.assertTrue(moved.is_file())
        moved.replace(self.root / "hub")  # 模拟恢复一个文件后再次断电
        self.break_source()
        r = self.run_install()
        self.assertNotEqual(r.returncode, 0)
        out = r.stdout + r.stderr
        self.assertIn("已先恢复旧版", out)
        for rel, text in self.old.items():
            self.assertEqual((self.root / rel).read_text(encoding="utf-8"), text, rel)
        self.assertNotIn("已回滚", out)
        self.assertFalse((self.root / ".install-backup").exists())
        self.assertFalse((self.root / ".install-commit").exists())

    def test_interrupt_recovery_at_every_step_then_recover_matches_old_version(self):
        self.make_crash_after_commit()
        entries = [x for x in (self.root / ".install-commit").read_text(encoding="utf-8").splitlines() if x.strip()]
        self.assertGreater(len(entries), 5)
        snap = self.tmp / "crash-snapshot"
        shutil.copytree(self.root, snap, symlinks=True)
        self.break_source()
        for k in range(1, len(entries) + 1):
            with self.subTest(step=k):
                variant = self.tmp / f"root-k{k}"
                shutil.copytree(snap, variant, symlinks=True)
                r1 = self.run_install(root=variant, extra={"HUB_INSTALL_RESTORE_STOP_AFTER": str(k)})
                self.assertNotEqual(r1.returncode, 0)
                self.assertTrue((variant / ".install-backup").is_dir(), "恢复中断时不能删备份")
                r2 = self.run_install(root=variant)
                self.assertNotEqual(r2.returncode, 0)  # 源码缺 ui.html，恢复后仍报缺文件
                out2 = r2.stdout + r2.stderr
                self.assertIn("已先恢复旧版", out2)
                for rel, text in self.old.items():
                    self.assertEqual((variant / rel).read_text(encoding="utf-8"), text, f"k={k} {rel}")
                self.assertFalse((variant / "hubtimeline.py").exists(), f"k={k} 新增文件应删除")
                self.assertFalse((variant / ".install-backup").exists(), f"k={k}")
                self.assertFalse((variant / ".install-commit").exists(), f"k={k}")


if __name__ == "__main__":
    unittest.main()
