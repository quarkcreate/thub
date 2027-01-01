"""#402 V3：Python 装到带版本号的目录，python 软链接一次切换；同版本不动，旧目录成功后才清理。"""
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

import util

ROOT = util.ROOT


class V3VersionedPythonTest(unittest.TestCase):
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
        (self.bundled / "lib" / "marker.txt").write_text("py-marker", encoding="utf-8")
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
            "HUB_NO_AUTOUP": "1", "HUB_TMUX_SOCKET": f"v3-{os.getpid()}",
            "HUB_NOTIFY": "0", "HUB_LANG": "zh", "LANG": "zh_CN.UTF-8",
        })
        r = subprocess.run(
            ["sh", str(self.src / "install.sh"), "--root", str(self.root),
             "--launchd-dir", str(self.la), "--no-register", "--skip-open", "--no-apps",
             "--bin-dir", str(self.tmp / "bin")],
            env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_versioned_dir_symlink_same_version_untouched_and_old_cleaned(self):
        self.install()
        link = self.root / "python"
        self.assertTrue(link.is_symlink())
        name1 = os.readlink(link)
        self.assertRegex(name1, r"^python-3\.12\.16-[0-9a-f]{12}$")
        d1 = self.root / name1
        self.assertTrue((d1 / "bin" / "python3").exists())
        marker = d1 / "lib" / "marker.txt"
        ino1 = os.stat(marker).st_ino
        mtime1 = os.stat(d1).st_mtime_ns
        # 相同版本且内容未变：不重拷、不换目录、软链接不变
        self.install()
        self.assertEqual(os.readlink(link), name1)
        self.assertEqual(os.stat(marker).st_ino, ino1)
        self.assertEqual(os.stat(d1).st_mtime_ns, mtime1)
        self.assertEqual(sorted(p.name for p in self.root.glob("python-*")), [name1])
        # 新版本：新目录 + 一次切软链接，成功后旧版本目录被清理
        self.set_version("3.12.17")
        self.install()
        name2 = os.readlink(link)
        self.assertRegex(name2, r"^python-3\.12\.17-[0-9a-f]{12}$")
        self.assertTrue((self.root / name2 / "bin" / "python3").exists())
        # Y1：--no-register 未确认新后台重启，保留当前目录和上一个目录，留给下次安装确认后再清
        self.assertEqual(sorted(p.name for p in self.root.glob("python-*")), sorted([name1, name2]))
        self.assertTrue(d1.exists())


if __name__ == "__main__":
    unittest.main()
