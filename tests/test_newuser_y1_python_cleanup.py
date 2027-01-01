"""#406 Y1：未确认新后台（--no-register）时保留当前和上一个 Python 目录，更老的清掉。"""
import os
import shutil
import subprocess
import sys
import unittest

import util

ROOT = util.ROOT


class Y1PythonCleanupTest(unittest.TestCase):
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
        self.set_version("3.12.16")
        (self.bundled / "lib").mkdir()
        self.sysbin = self.tmp / "sysbin"
        self.sysbin.mkdir()
        tmux = self.sysbin / "tmux"
        tmux.write_text("#!/bin/sh\necho 'tmux 3.4'\n", encoding="utf-8")
        tmux.chmod(0o755)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.root = self.tmp / "root"
        self.la = self.tmp / "la"

    def set_version(self, v):
        (self.bundled / "VERSION").write_text(v + "\n", encoding="utf-8")

    def install(self):
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("HUB_", "AGENTHUB_", "TMUXHUB_"))}
        env.update({
            "HOME": str(self.home), "PATH": f"{self.sysbin}:/usr/bin:/bin:/usr/sbin:/sbin",
            "HUB_BACKUP_DIR": str(self.tmp / "bak"), "HUB_TMP_DIR": str(self.tmp / "tmp"),
            "HUB_NO_AUTOUP": "1", "HUB_TMUX_SOCKET": f"y1-{os.getpid()}",
            "HUB_NOTIFY": "0", "HUB_LANG": "zh", "LANG": "zh_CN.UTF-8",
        })
        r = subprocess.run(
            ["sh", str(self.src / "install.sh"), "--root", str(self.root),
             "--launchd-dir", str(self.la), "--no-register", "--skip-open", "--no-apps",
             "--bin-dir", str(self.tmp / "bin")],
            env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_unconfirmed_install_keeps_only_current_and_previous_dirs(self):
        self.install(); self.install()
        self.set_version("3.12.17"); self.install()
        self.set_version("3.12.18"); self.install()
        names = sorted(p.name for p in self.root.glob("python-*"))
        self.assertEqual(len(names), 2, names)
        self.assertEqual(os.readlink(self.root / "python"), names[1])
        # 只保留当前（3.12.18）和上一个（3.12.17），更老的 3.12.16 被清掉
        self.assertTrue(any(n.startswith("python-3.12.18-") for n in names))
        self.assertTrue(any(n.startswith("python-3.12.17-") for n in names))
        self.assertFalse(any(n.startswith("python-3.12.16-") for n in names))

    def test_unconfirmed_retry_without_prev_keeps_all_old_dirs(self):
        self.install()
        self.set_version("3.12.17")
        self.install()
        before = sorted(p.name for p in self.root.glob("python-*"))
        self.assertEqual(len(before), 2, before)
        # 重试同一版本：软链接已指向新目录，PY_PREV_DIR 为空；未确认新后台时不能删任何旧目录
        self.install()
        after = sorted(p.name for p in self.root.glob("python-*"))
        self.assertEqual(after, before)


if __name__ == "__main__":
    unittest.main()
