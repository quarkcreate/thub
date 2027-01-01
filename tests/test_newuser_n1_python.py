"""#387 N1：App 自带 Python 安装到 <安装根>/python，升级不原地覆盖，服务都用安装根的 Python。"""
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

import util

ROOT = util.ROOT


class N1BundledPythonTest(unittest.TestCase):
    def setUp(self):
        self.tmp, _ = util.isolated_env()
        self.addCleanup(util.safe_rmtree, self.tmp)
        self.src = self.tmp / "THub.app" / "Contents" / "Resources" / "runtime"
        shutil.copytree(ROOT, self.src, ignore=shutil.ignore_patterns(
            ".git", "tests", "desktop", "__pycache__", "*.pyc"))
        self.bundled = self.tmp / "THub.app" / "Contents" / "Resources" / "python"
        pybin = self.bundled / "bin"
        pybin.mkdir(parents=True)
        (pybin / "python3.12").symlink_to(sys.executable)
        (pybin / "python3").symlink_to("python3.12")
        lib = self.bundled / "lib" / "python3.12"
        lib.mkdir(parents=True)
        (lib / "marker.txt").write_text("PY-MARKER", encoding="utf-8")
        self.sysbin = self.tmp / "sysbin"
        self.sysbin.mkdir()
        tmux = self.sysbin / "tmux"
        tmux.write_text("#!/bin/sh\necho 'tmux 3.4'\n", encoding="utf-8")
        tmux.chmod(0o755)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.root = self.tmp / "root"
        self.la = self.tmp / "la"

    def install(self):
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("HUB_", "AGENTHUB_", "TMUXHUB_"))}
        env.update({
            "HOME": str(self.home), "PATH": f"{self.sysbin}:/usr/bin:/bin:/usr/sbin:/sbin",
            "HUB_BACKUP_DIR": str(self.tmp / "bak"), "HUB_TMP_DIR": str(self.tmp / "tmp"),
            "HUB_NO_AUTOUP": "1", "HUB_TMUX_SOCKET": f"n1-{os.getpid()}",
            "HUB_NOTIFY": "0", "HUB_LANG": "zh", "LANG": "zh_CN.UTF-8",
        })
        r = subprocess.run(
            ["sh", str(self.src / "install.sh"), "--root", str(self.root),
             "--launchd-dir", str(self.la), "--no-register", "--skip-open", "--no-apps",
             "--bin-dir", str(self.tmp / "bin")],
            env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r

    def test_bundled_python_copied_and_used_by_services(self):
        self.install()
        marker = self.root / "python" / "lib" / "python3.12" / "marker.txt"
        self.assertEqual(marker.read_text(encoding="utf-8"), "PY-MARKER")
        dest = self.root / "python" / "bin" / "python3"
        self.assertTrue(dest.exists() and os.access(str(dest), os.X_OK))
        v = subprocess.run([str(dest), "--version"], capture_output=True, text=True, timeout=20)
        self.assertIn("Python", v.stdout + v.stderr)
        self.assertEqual(list((self.root / "python").glob(".python.new.*")), [])
        # 用安装根自带 Python 跑起安装根的 hub（PATH 里没有系统 python3）
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("HUB_", "AGENTHUB_", "TMUXHUB_"))}
        env.update({"TMUXHUB_ROOT": str(self.root), "AGENTHUB_ROOT": str(self.root),
                    "HUB_HOME": str(self.root / "projects" / "hq"),
                    "HUB_PROJECT": "hq", "PATH": "/usr/bin:/bin", "HUB_LANG": "zh"})
        r = subprocess.run([str(dest), str(self.root / "hub"), "version"], env=env,
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        if util.IS_DARWIN:
            import plistlib
            for n in ("local.tmuxhub.plist", "local.tmuxhub-ui.plist", "local.tmuxhub-deliverd.plist"):
                d = plistlib.loads((self.la / n).read_text(encoding="utf-8").encode())
                prog = d["ProgramArguments"]
                if prog[0] == "/bin/zsh":
                    self.assertIn(str(self.root / "hub"), prog[-1])
                else:
                    self.assertEqual(prog[0], str(dest), (n, prog))

    def test_new_content_same_version_updates_python_dir_atomically_w3(self):
        self.install()
        self.assertTrue((self.root / "python").is_symlink())
        marker = self.root / "python" / "lib" / "python3.12" / "marker.txt"
        ino1 = os.stat(marker).st_ino
        name1 = os.readlink(self.root / "python")
        (self.bundled / "lib" / "python3.12" / "marker.txt").write_text("PY-MARKER-2", encoding="utf-8")
        self.install()
        # W3：同版本号但内容变了（构建哈希不同）切到新版本目录，旧目录清理；不原地替换
        self.assertEqual(marker.read_text(encoding="utf-8"), "PY-MARKER-2")
        self.assertNotEqual(os.stat(marker).st_ino, ino1)
        self.assertNotEqual(os.readlink(self.root / "python"), name1)


if __name__ == "__main__":
    unittest.main()
