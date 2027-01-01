"""#402 W3：Python 目录名带内容短哈希，同版本号重新打包也能换新目录并清理旧目录。"""
import os
import re
import shutil
import subprocess
import sys
import unittest

import util

ROOT = util.ROOT


class W3PythonBuildIdTest(unittest.TestCase):
    def setUp(self):
        self.tmp, _ = util.isolated_env()
        self.addCleanup(util.safe_rmtree, self.tmp)
        self.src = self.tmp / "app" / "Contents" / "Resources" / "runtime"
        shutil.copytree(ROOT, self.src, ignore=shutil.ignore_patterns(
            ".git", "tests", "desktop", "__pycache__", "*.pyc"))
        self.bundled = self.tmp / "app" / "Contents" / "Resources" / "python"
        pybin = self.bundled / "bin"
        pybin.mkdir(parents=True)
        self.py = pybin / "python3"
        self.py.write_text(
            "#!/bin/sh\n"
            "_d=${0%/*}/..\n"
            "if [ \"$1\" = \"--version\" ]; then echo \"Python $(cat \"$_d/VERSION\")\"; exit 0; fi\n"
            "exec " + str(sys.executable) + " \"$@\"\n", encoding="utf-8")
        self.py.chmod(0o755)
        (self.bundled / "VERSION").write_text("3.12.16\n", encoding="utf-8")
        (self.bundled / "lib").mkdir()
        (self.bundled / "lib" / "patch.txt").write_text("security-patch-1", encoding="utf-8")
        self.sysbin = self.tmp / "sysbin"
        self.sysbin.mkdir()
        tmux = self.sysbin / "tmux"
        tmux.write_text("#!/bin/sh\necho 'tmux 3.4'\n", encoding="utf-8")
        tmux.chmod(0o755)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.root = self.tmp / "root"

    def install(self):
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("HUB_", "AGENTHUB_", "TMUXHUB_"))}
        env.update({
            "HOME": str(self.home), "PATH": f"{self.sysbin}:/usr/bin:/bin:/usr/sbin:/sbin",
            "HUB_BACKUP_DIR": str(self.tmp / "bak"), "HUB_TMP_DIR": str(self.tmp / "tmp"),
            "HUB_NO_AUTOUP": "1", "HUB_TMUX_SOCKET": f"w3-{os.getpid()}",
            "HUB_NOTIFY": "0", "HUB_LANG": "zh", "LANG": "zh_CN.UTF-8",
        })
        r = subprocess.run(
            ["sh", str(self.src / "install.sh"), "--root", str(self.root),
             "--launchd-dir", str(self.tmp / "la"), "--no-register", "--skip-open", "--no-apps",
             "--bin-dir", str(self.tmp / "bin")],
            env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_same_version_new_content_gets_new_build_dir_and_cleans_old(self):
        self.install()
        link = self.root / "python"
        name1 = os.readlink(link)
        self.assertRegex(name1, r"^python-3\.12\.16-[0-9a-f]{12}$")
        self.assertEqual((self.root / name1 / "lib" / "patch.txt").read_text(), "security-patch-1")
        # 同一版本号，仅内容更新（模拟安全补丁/最低系统版本重新打包）
        (self.bundled / "lib" / "patch.txt").write_text("security-patch-2", encoding="utf-8")
        self.install()
        name2 = os.readlink(link)
        self.assertRegex(name2, r"^python-3\.12\.16-[0-9a-f]{12}$")
        self.assertNotEqual(name2, name1)
        self.assertEqual((self.root / name2 / "lib" / "patch.txt").read_text(), "security-patch-2")
        # --no-register 未确认新后台，保留当前和上一个目录
        self.assertTrue((self.root / name1).exists())
        self.assertEqual(sorted(p.name for p in self.root.glob("python-*")), sorted([name1, name2]))


if __name__ == "__main__":
    unittest.main()
