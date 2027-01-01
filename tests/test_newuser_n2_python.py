"""#387 N2：所有运行的 Python 都用安装根/App 自带解释器，PATH 里的假 python3 一次都不调用。"""
import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

import util

ROOT = util.ROOT


class N2NoBarePython3Test(unittest.TestCase):
    def setUp(self):
        self.tmp, self.env = util.isolated_env()
        self.addCleanup(util.safe_rmtree, self.tmp)
        self.fake = self.tmp / "fakebin"
        self.fake.mkdir()
        self.log = self.tmp / "fake-calls.log"
        for name in ("python3", "xcode-select"):
            p = self.fake / name
            p.write_text("#!/bin/sh\nprintf '%s %s\\n' \"$0\" \"$*\" >> " + str(self.log) + "\nexit 1\n",
                         encoding="utf-8")
            p.chmod(0o755)
        self.src = self.tmp / "app" / "Contents" / "Resources" / "runtime"
        shutil.copytree(ROOT, self.src, ignore=shutil.ignore_patterns(
            ".git", "tests", "desktop", "__pycache__", "*.pyc"))
        pybin = self.tmp / "app" / "Contents" / "Resources" / "python" / "bin"
        pybin.mkdir(parents=True)
        (pybin / "python3").symlink_to(sys.executable)
        self.sysbin = self.tmp / "sysbin"
        self.sysbin.mkdir()
        tmux = self.sysbin / "tmux"
        tmux.write_text("#!/bin/sh\necho 'tmux 3.4'\n", encoding="utf-8")
        tmux.chmod(0o755)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.root = self.tmp / "root"
        self.run_env = {k: v for k, v in os.environ.items()
                        if not k.startswith(("HUB_", "AGENTHUB_", "TMUXHUB_"))}
        self.run_env.update({
            "HOME": str(self.home), "PATH": f"{self.fake}:{self.sysbin}:/usr/bin:/bin:/usr/sbin:/sbin",
            "HUB_BACKUP_DIR": str(self.tmp / "bak"), "HUB_TMP_DIR": str(self.tmp / "tmp"),
            "HUB_NO_AUTOUP": "1", "HUB_TMUX_SOCKET": f"n2-{os.getpid()}",
            "HUB_NOTIFY": "0", "HUB_LANG": "zh", "LANG": "zh_CN.UTF-8",
        })

    def install(self):
        r = subprocess.run(
            ["sh", str(self.src / "install.sh"), "--root", str(self.root),
             "--launchd-dir", str(self.tmp / "la"), "--no-register", "--skip-open", "--no-apps",
             "--bin-dir", str(self.tmp / "bin")],
            env=self.run_env, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def fake_calls(self):
        return self.log.read_text(encoding="utf-8") if self.log.exists() else ""

    def test_install_hub_hooks_and_statusline_never_call_fake_python3(self):
        self.install()
        r = subprocess.run([str(self.root / "hub"), "version"], env=self.run_env,
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("tmuxhub", r.stdout)
        # 用安装根带的 Python 生成 hooks/statusline 配置，再按里面写的真实命令执行
        code = (
            "import importlib.machinery, importlib.util, json, sys\n"
            "loader = importlib.machinery.SourceFileLoader('h', sys.argv[1])\n"
            "spec = importlib.util.spec_from_loader('h', loader)\n"
            "h = importlib.util.module_from_spec(spec); loader.exec_module(h)\n"
            "s = json.loads(open(h.write_hook_settings('boss')).read())\n"
            "print(s['hooks']['PreToolUse'][0]['hooks'][0]['command'])\n"
            "print(s['statusLine']['command'])\n"
        )
        r3 = subprocess.run([str(self.root / "python" / "bin" / "python3"), "-c", code, str(self.root / "hub")],
                            env=self.run_env, capture_output=True, text=True, timeout=30)
        self.assertEqual(r3.returncode, 0, r3.stderr)
        cmds = [x for x in r3.stdout.splitlines() if x.strip()]
        self.assertEqual(len(cmds), 2, r3.stdout)
        bundled = str(self.root / "python" / "bin" / "python3")
        for cmd in cmds:
            self.assertTrue(cmd.startswith(bundled + " "), cmd)
            self.assertNotIn(" python3 ", cmd)
            rr = subprocess.run(["/bin/sh", "-c", cmd], input="{}", env=self.run_env,
                                capture_output=True, text=True, timeout=30)
            self.assertEqual(rr.returncode, 0, cmd + ": " + rr.stderr)
        # 后台 saver 会跑 hub save / hub sync：PATH 里的假 git 也一次都不能被调用
        env2 = dict(self.run_env)
        env2.update(TMUXHUB_ROOT=str(self.root), AGENTHUB_ROOT=str(self.root), HUB_PROJECT="hq")
        for sub in ("save", "sync"):
            subprocess.run([str(self.root / "python" / "bin" / "python3"), str(self.root / "hub"), sub],
                           env=env2, capture_output=True, text=True, timeout=30)
        self.assertEqual(self.fake_calls().strip(), "", self.fake_calls())

    def test_ui_version_prefers_bundled_python_over_path_python3(self):
        ui = util.load_module(ROOT / "ui.py", self.env)
        fake_codedir = self.tmp / "codedir"
        pybin = fake_codedir / "python" / "bin"
        pybin.mkdir(parents=True)
        (pybin / "python3").symlink_to(sys.executable)
        ui.CODEDIR = fake_codedir
        saved_path = os.environ.get("PATH")
        os.environ["PATH"] = str(self.fake)
        try:
            info = ui._version("python3")
        finally:
            if saved_path is None:
                os.environ.pop("PATH", None)
            else:
                os.environ["PATH"] = saved_path
        self.assertTrue(info["found"], info)
        self.assertEqual(info["path"], str(pybin / "python3"))
        self.assertIn("Python", info["version"])
        self.assertNotIn("fakebin", self.fake_calls())


if __name__ == "__main__":
    unittest.main()
