"""#387 N4：install.sh 失败必须写出原因；首次安装失败清掉半个安装目录，已有旧目录不动。"""
import os
import shutil
import subprocess
import unittest

import util

ROOT = util.ROOT


class N4InstallFailureTest(unittest.TestCase):
    def setUp(self):
        self.tmp, _ = util.isolated_env()
        self.addCleanup(util.safe_rmtree, self.tmp)
        self.src = self.tmp / "src"
        shutil.copytree(ROOT, self.src, ignore=shutil.ignore_patterns(
            ".git", "tests", "desktop", "__pycache__", "*.pyc"))
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.sysbin = self.tmp / "sysbin"
        self.sysbin.mkdir()
        tmux = self.sysbin / "tmux"
        tmux.write_text("#!/bin/sh\necho 'tmux 3.4'\n", encoding="utf-8")
        tmux.chmod(0o755)

    def run_install(self, root, env_extra=None):
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("HUB_", "AGENTHUB_", "TMUXHUB_"))}
        env.update({
            "HOME": str(self.home), "PATH": f"{self.sysbin}:/usr/bin:/bin:/usr/sbin:/sbin",
            "HUB_BACKUP_DIR": str(self.tmp / "bak"), "HUB_TMP_DIR": str(self.tmp / "tmp"),
            "HUB_NO_AUTOUP": "1", "HUB_TMUX_SOCKET": f"n4-{os.getpid()}",
            "HUB_NOTIFY": "0", "HUB_LANG": "zh", "LANG": "zh_CN.UTF-8",
        })
        if env_extra:
            env.update(env_extra)
        return subprocess.run(
            ["sh", str(self.src / "install.sh"), "--root", str(root),
             "--launchd-dir", str(self.tmp / "la"), "--no-register", "--skip-open", "--no-apps",
             "--bin-dir", str(self.tmp / "bin")],
            env=env, capture_output=True, text=True, timeout=120)

    def test_first_install_missing_source_file_prints_reason_and_removes_partial_root(self):
        (self.src / "ui.html").unlink()
        root = self.tmp / "root"
        r = self.run_install(root)
        self.assertNotEqual(r.returncode, 0)
        out = r.stdout + r.stderr
        self.assertTrue(("缺少必需文件" in out) or ("Required files are missing" in out), out)
        self.assertFalse(root.exists(), "首次安装失败不能留下半个安装目录")

    def test_existing_install_root_is_kept_on_failure(self):
        (self.src / "ui.html").unlink()
        root = self.tmp / "root"
        root.mkdir()
        (root / "keep.txt").write_text("old data", encoding="utf-8")
        r = self.run_install(root)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("错误：", r.stdout + r.stderr)
        self.assertEqual((root / "keep.txt").read_text(encoding="utf-8"), "old data")

    def test_failure_after_root_created_still_prints_reason(self):
        # 自带 Python 是坏的：选端口阶段失败，必须写明原因并把新建的 root 删掉
        pybin = self.tmp / "app" / "Contents" / "Resources" / "python" / "bin"
        pybin.mkdir(parents=True)
        bad = pybin / "python3"
        bad.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        bad.chmod(0o755)
        src = self.tmp / "app" / "Contents" / "Resources" / "runtime"
        shutil.copytree(ROOT, src, ignore=shutil.ignore_patterns(
            ".git", "tests", "desktop", "__pycache__", "*.pyc"))
        self.src = src
        root = self.tmp / "root"
        r = self.run_install(root)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("检测面板空闲端口失败", r.stdout + r.stderr)
        self.assertFalse(root.exists())


if __name__ == "__main__":
    unittest.main()
