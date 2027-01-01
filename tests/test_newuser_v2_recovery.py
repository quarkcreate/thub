"""#402 V2：回滚/恢复失败必须保留备份并说明；中途强杀后下次安装先恢复旧版再继续。"""
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

import util

ROOT = util.ROOT


class V2RecoveryTest(unittest.TestCase):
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
        (self.root / "hub").write_text("OLD-HUB\n", encoding="utf-8")
        (self.root / "ui.html").write_text("OLD-UI\n", encoding="utf-8")
        (self.root / "projects.json").write_text('{"projects": {"hq": {"name": "hq"}}}\n', encoding="utf-8")
        (self.root / "config.json").write_text('{"lang": "zh"}\n', encoding="utf-8")

    def run_install(self, src=None, extra=None):
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("HUB_", "AGENTHUB_", "TMUXHUB_"))}
        env.update({
            "HOME": str(self.home), "PATH": f"{self.sysbin}:/usr/bin:/bin:/usr/sbin:/sbin",
            "HUB_BACKUP_DIR": str(self.tmp / "bak"), "HUB_TMP_DIR": str(self.tmp / "tmp"),
            "HUB_NO_AUTOUP": "1", "HUB_TMUX_SOCKET": f"v2-{os.getpid()}",
            "HUB_NOTIFY": "0", "HUB_LANG": "zh", "LANG": "zh_CN.UTF-8",
        })
        if extra:
            env.update(extra)
        return subprocess.run(
            ["sh", str(Path(src or self.src) / "install.sh"), "--root", str(self.root),
             "--launchd-dir", str(self.tmp / "la"), "--no-register", "--skip-open", "--no-apps",
             "--bin-dir", str(self.tmp / "bin")],
            env=env, capture_output=True, text=True, timeout=120)

    def test_rollback_failure_keeps_backup_and_reports_recovery_path(self):
        r = self.run_install(extra={"HUB_INSTALL_FAULT": "commit", "HUB_INSTALL_FAULT_AFTER": "9999",
                                    "HUB_INSTALL_FAULT_FILE": "hub",
                                    "HUB_INSTALL_RESTORE_FAULT": "1"})
        self.assertNotEqual(r.returncode, 0)
        out = r.stdout + r.stderr
        self.assertIn("自动回滚未完成", out)
        self.assertIn(".install-backup", out)
        self.assertNotIn("已回滚到旧版", out)
        backup = self.root / ".install-backup"
        self.assertTrue(backup.is_dir(), "回滚失败时备份目录必须保留")
        self.assertTrue((self.root / ".install-commit").is_file())
        self.assertTrue((backup / "hub").is_file(), "备份里应留着旧版 hub")
        self.assertIn("OLD-HUB", (backup / "hub").read_text(encoding="utf-8"))
        # 下次正常安装先恢复旧版，再完成升级，并清理备份
        r2 = self.run_install()
        self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
        self.assertFalse((self.root / ".install-backup").exists())
        self.assertFalse((self.root / ".install-commit").exists())
        self.assertIn("_python_exe", (self.root / "hub").read_text(encoding="utf-8"))

    def test_hardkill_mid_commit_next_install_restores_old_version_first(self):
        r = self.run_install(extra={"HUB_INSTALL_FAULT": "hardkill", "HUB_INSTALL_FAULT_AFTER": "3"})
        self.assertNotEqual(r.returncode, 0)
        self.assertTrue((self.root / ".install-backup").is_dir())
        self.assertTrue((self.root / ".install-commit").is_file())
        # 模拟下次安装源码不完整：也应先恢复旧版再报错，不能留下新旧混合
        (self.src / "ui.html").unlink()
        r2 = self.run_install()
        self.assertNotEqual(r2.returncode, 0)
        out2 = r2.stdout + r2.stderr
        self.assertIn("已先恢复旧版", out2)
        self.assertIn("缺少必需文件", out2)
        self.assertEqual((self.root / "hub").read_text(encoding="utf-8"), "OLD-HUB\n")
        self.assertEqual((self.root / "ui.html").read_text(encoding="utf-8"), "OLD-UI\n")
        self.assertTrue((self.root / "projects.json").is_file())
        self.assertFalse((self.root / ".install-backup").exists())
        self.assertFalse((self.root / ".install-commit").exists())


if __name__ == "__main__":
    unittest.main()
