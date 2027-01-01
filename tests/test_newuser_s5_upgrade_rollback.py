"""#393 S5：升级先完整暂存再替换；提交中途故障注入失败时回滚到旧版，不留下新旧混合。"""
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

import util

ROOT = util.ROOT


class S5UpgradeRollbackTest(unittest.TestCase):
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
        (self.root / "projects.json").write_text('{"projects": {}}\n', encoding="utf-8")
        (self.root / "config.json").write_text('{"lang": "zh"}\n', encoding="utf-8")

    def run_install(self, extra_env=None):
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("HUB_", "AGENTHUB_", "TMUXHUB_"))}
        env.update({
            "HOME": str(self.home), "PATH": f"{self.sysbin}:/usr/bin:/bin:/usr/sbin:/sbin",
            "HUB_BACKUP_DIR": str(self.tmp / "bak"), "HUB_TMP_DIR": str(self.tmp / "tmp"),
            "HUB_NO_AUTOUP": "1", "HUB_TMUX_SOCKET": f"s5-{os.getpid()}",
            "HUB_NOTIFY": "0", "HUB_LANG": "zh", "LANG": "zh_CN.UTF-8",
        })
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            ["sh", str(self.src / "install.sh"), "--root", str(self.root),
             "--launchd-dir", str(self.tmp / "la"), "--no-register", "--skip-open", "--no-apps",
             "--bin-dir", str(self.tmp / "bin")],
            env=env, capture_output=True, text=True, timeout=120)

    def test_mid_commit_fault_rolls_back_to_old_version(self):
        r = self.run_install({"HUB_INSTALL_FAULT": "commit", "HUB_INSTALL_FAULT_AFTER": "3"})
        self.assertNotEqual(r.returncode, 0)
        out = r.stdout + r.stderr
        self.assertIn("已回滚到旧版", out)
        self.assertEqual((self.root / "hub").read_text(encoding="utf-8"), "OLD-HUB\n")
        self.assertEqual((self.root / "ui.html").read_text(encoding="utf-8"), "OLD-UI\n")
        self.assertEqual((self.root / "projects.json").read_text(encoding="utf-8"), '{"projects": {}}\n')
        self.assertFalse((self.root / "hubtimeline.py").exists())
        leftovers = [p.name for p in self.root.iterdir() if p.name.startswith(".install-")]
        self.assertEqual(leftovers, [], leftovers)

    def test_upgrade_without_fault_succeeds_and_preserves_data(self):
        r = self.run_install()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("_python_exe", (self.root / "hub").read_text(encoding="utf-8"))
        self.assertIn("hq", (self.root / "projects.json").read_text(encoding="utf-8"))
        leftovers = [p.name for p in self.root.iterdir() if p.name.startswith(".install-")]
        self.assertEqual(leftovers, [], leftovers)


if __name__ == "__main__":
    unittest.main()
