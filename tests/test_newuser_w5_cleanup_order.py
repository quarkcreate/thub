"""#402 W5：安装成功清理先删提交清单再删备份；只剩备份无清单时视为已完成直接清备份，不恢复旧版。"""
import os
import shutil
import subprocess
import sys
import unittest

import util

ROOT = util.ROOT


class W5CleanupOrderTest(unittest.TestCase):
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

    def run_install(self, extra=None):
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("HUB_", "AGENTHUB_", "TMUXHUB_"))}
        env.update({
            "HOME": str(self.home), "PATH": f"{self.sysbin}:/usr/bin:/bin:/usr/sbin:/sbin",
            "HUB_BACKUP_DIR": str(self.tmp / "bak"), "HUB_TMP_DIR": str(self.tmp / "tmp"),
            "HUB_NO_AUTOUP": "1", "HUB_TMUX_SOCKET": f"w5-{os.getpid()}",
            "HUB_NOTIFY": "0", "HUB_LANG": "zh", "LANG": "zh_CN.UTF-8",
        })
        if extra:
            env.update(extra)
        return subprocess.run(
            ["sh", str(self.src / "install.sh"), "--root", str(self.root),
             "--launchd-dir", str(self.tmp / "la"), "--no-register", "--skip-open", "--no-apps",
             "--bin-dir", str(self.tmp / "bin")],
            env=env, capture_output=True, text=True, timeout=120)

    def test_interrupt_between_deleting_manifest_and_backup_keeps_new_install(self):
        r = self.run_install({"HUB_INSTALL_FAULT": "cleanup_between"})
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse((self.root / ".install-commit").exists(), "应先删提交清单")
        self.assertTrue((self.root / ".install-backup").is_dir(), "中断点应停在只剩备份")
        new_hub = (self.root / "hub").read_text(encoding="utf-8")
        self.assertIn("_python_exe", new_hub)
        # 下次启动只剩备份、没有清单：视为已完成，直接清备份，不恢复旧版
        (self.src / "ui.html").unlink()
        r2 = self.run_install()
        self.assertNotEqual(r2.returncode, 0)
        out2 = r2.stdout + r2.stderr
        self.assertIn("已清理遗留备份", out2)
        self.assertNotIn("已先恢复旧版", out2)
        self.assertEqual((self.root / "hub").read_text(encoding="utf-8"), new_hub)
        self.assertFalse((self.root / ".install-backup").exists())
        self.assertTrue((self.root / "projects.json").is_file())

    def test_normal_success_leaves_no_transaction_files(self):
        r = self.run_install()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse((self.root / ".install-commit").exists())
        self.assertFalse((self.root / ".install-backup").exists())


if __name__ == "__main__":
    unittest.main()
