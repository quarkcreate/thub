"""#402 W4：面板进程启动时固定版本号，升级改掉磁盘 VERSION 后旧进程握手仍返回启动时旧版本。"""
import hashlib
import hmac
import json
import os
import shutil
import subprocess
import sys
import unittest
import urllib.request

import util

ROOT = util.ROOT


class W4VersionFreezeTest(unittest.TestCase):
    def test_running_panel_reports_startup_version_after_disk_version_changes(self):
        tmp, env = util.isolated_env()
        self.addCleanup(util.safe_rmtree, tmp)
        codedir = tmp / "codedir"
        shutil.copytree(ROOT, codedir, ignore=shutil.ignore_patterns(
            ".git", "tests", "desktop", "__pycache__", "*.pyc"))
        (codedir / "VERSION").write_text("7.7.7\n", encoding="utf-8")
        runner = tmp / "run_panel.py"
        runner.write_text(
            "import importlib.util, sys, http.server\n"
            "spec = importlib.util.spec_from_file_location('ui_panel', sys.argv[1])\n"
            "ui = importlib.util.module_from_spec(spec); spec.loader.exec_module(ui)\n"
            "ui.TOKEN = 'w4-panel-secret-0123456789'\n"
            "srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), ui.H)\n"
            "print(srv.server_address[1], flush=True)\n"
            "srv.serve_forever()\n", encoding="utf-8")
        run_env = dict(os.environ)
        for k, v in env.items():
            if v is None:
                run_env.pop(k, None)
            else:
                run_env[k] = str(v)
        proc = subprocess.Popen([sys.executable, str(runner), str(codedir / "ui.py")],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, env=run_env)
        self.addCleanup(self._stop, proc)
        port_line = proc.stdout.readline().strip()
        if not port_line.isdigit():
            proc.terminate()
            self.fail(f"panel did not start: {proc.stderr.read()}")
        # 升级替换磁盘 VERSION；旧进程仍应返回启动时读到的版本
        (codedir / "VERSION").write_text("8.8.8\n", encoding="utf-8")
        with urllib.request.urlopen(f"http://127.0.0.1:{port_line}/api/handshake?nonce=w4nonce", timeout=5) as r:
            raw = r.read().decode()
        data = json.loads(raw)
        self.assertEqual(data.get("version"), "7.7.7")
        expect = hmac.new(b"w4-panel-secret-0123456789", b"w4nonce", hashlib.sha256).hexdigest()
        self.assertEqual(data.get("hmac"), expect)
        self.assertNotIn("w4-panel-secret-0123456789", raw)

    @staticmethod
    def _stop(proc):
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__ == "__main__":
    unittest.main()
