"""v2.15.3 新用户上手 A（后端/安装/桌面壳）：A1–A7 回归测试。"""
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import util

ROOT = util.ROOT


class A3InstallManifestTest(unittest.TestCase):
    def test_every_hub_py_is_in_both_install_manifests(self):
        text = (ROOT / "install.sh").read_text(encoding="utf-8")
        blocks = re.findall(r"for f in (.*?);\s*do", text, re.S)
        self.assertGreaterEqual(len(blocks), 2)
        manifests = [{tok for tok in b.replace("\\\n", " ").split() if tok != "\\"} for b in blocks[:2]]
        hub_py = sorted(p.name for p in ROOT.glob("hub*.py"))
        self.assertIn("hubtimeline.py", hub_py)
        for name in hub_py:
            for i, m in enumerate(manifests, 1):
                self.assertIn(name, m, f"install.sh manifest #{i} missing {name}")
        self.assertEqual(len(manifests), 2)


class A1BundledTmuxTest(unittest.TestCase):
    def setUp(self):
        self.tmp, self.env = util.isolated_env()
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.root = self.tmp / "root"
        self.la = self.tmp / "la"
        self.res = self.tmp / "THub.app" / "Contents" / "Resources"
        self.runtime = self.res / "runtime"
        shutil.copytree(ROOT, self.runtime, ignore=shutil.ignore_patterns(
            ".git", "tests", "desktop", "__pycache__", "*.pyc"))
        self.bundled_bin = self.res / "bin"
        self.bundled_bin.mkdir(parents=True)
        self.bundled_lib = self.res / "lib"
        self.bundled_lib.mkdir()
        (self.bundled_lib / "libdummy.dylib").write_text("dummy", encoding="utf-8")
        self.write_bundled("FAKE-BUNDLED-1")
        self.sysbin = self.tmp / "sysbin"
        self.sysbin.mkdir()
        os.symlink(sys.executable, self.sysbin / "python3")
        self.path_no_tmux = f"{self.sysbin}:/usr/bin:/bin:/usr/sbin:/sbin"
        self.base_env = {k: v for k, v in os.environ.items()
                         if not k.startswith(("HUB_", "AGENTHUB_", "TMUXHUB_"))}
        self.base_env.update({
            "HOME": str(self.home), "PATH": self.path_no_tmux,
            "HUB_BACKUP_DIR": str(self.tmp / "bak"), "HUB_TMP_DIR": str(self.tmp / "tmp"),
            "HUB_NO_AUTOUP": "1", "HUB_TMUX_SOCKET": f"a1-{os.getpid()}", "HUB_NOTIFY": "0",
            "LANG": "C.UTF-8", "HUB_LANG": "zh",
        })

    def tearDown(self):
        util.safe_rmtree(self.tmp)

    def write_bundled(self, marker):
        tmux = self.bundled_bin / "tmux"
        tmux.write_text("#!/bin/sh\nif [ \"$1\" = \"-V\" ] || [ \"$1\" = \"--version\" ]; then echo 'tmux 3.4'; exit 0; fi\necho '" + marker + "'\n",
                        encoding="utf-8")
        tmux.chmod(0o755)

    def run_install(self, path=None, extra=()):
        env = dict(self.base_env)
        if path is not None:
            env["PATH"] = path
        r = subprocess.run(
            ["sh", str(self.runtime / "install.sh"), "--root", str(self.root),
             "--launchd-dir", str(self.la), "--no-register", "--skip-open", "--no-apps",
             "--bin-dir", str(self.tmp / "bin"), *extra],
            env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout + r.stderr

    def test_bundled_tmux_copied_atomically_and_service_path_has_root_bin_at_tail(self):
        self.run_install()
        dest = self.root / "bin" / "tmux"
        self.assertTrue(dest.is_file() and os.access(dest, os.X_OK))
        self.assertIn("FAKE-BUNDLED-1", dest.read_text(encoding="utf-8"))
        self.assertEqual((self.root / "lib" / "libdummy.dylib").read_text(encoding="utf-8"), "dummy")
        self.assertEqual([p.name for p in (self.root / "bin").glob(".tmux.new.*")], [])
        if util.IS_DARWIN:
            import plistlib
            for n in ("local.tmuxhub.plist", "local.tmuxhub-ui.plist", "local.tmuxhub-deliverd.plist"):
                d = plistlib.loads((self.la / n).read_text(encoding="utf-8").encode())
                parts = d["EnvironmentVariables"]["PATH"].split(":")
                self.assertEqual(parts[-1], str(self.root / "bin"), (n, parts))
        # 静态模板也要求把安装根 bin 放在 PATH 末尾
        for n in ("local.tmuxhub.plist.template", "local.tmuxhub-ui.plist.template",
                  "local.tmuxhub-deliverd.plist.template"):
            t = (ROOT / "templates" / n).read_text(encoding="utf-8")
            self.assertIn(":__HUB_HOME__/bin</string>", t, n)

    def test_upgrade_replaces_inode_not_in_place(self):
        self.run_install()
        dest = self.root / "bin" / "tmux"
        ino1 = os.stat(dest).st_ino
        self.write_bundled("FAKE-BUNDLED-2")
        self.run_install()
        self.assertIn("FAKE-BUNDLED-2", dest.read_text(encoding="utf-8"))
        self.assertNotEqual(os.stat(dest).st_ino, ino1, "升级必须临时文件+改名替换，不能原地覆盖")
        self.assertEqual([p.name for p in (self.root / "bin").glob(".tmux.new.*")], [])

    def test_terminal_hub_finds_bundled_tmux_when_system_missing(self):
        self.run_install()
        env = dict(self.base_env)
        env["PATH"] = self.path_no_tmux
        code = (
            "import importlib.machinery, importlib.util, os, shutil, sys\n"
            "loader = importlib.machinery.SourceFileLoader('h', sys.argv[1])\n"
            "spec = importlib.util.spec_from_loader('h', loader)\n"
            "h = importlib.util.module_from_spec(spec); loader.exec_module(h)\n"
            "print(shutil.which('tmux') or '')\n"
        )
        r = subprocess.run([sys.executable, "-c", code, str(self.root / "hub")],
                           env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), str(self.root / "bin" / "tmux"))

    def test_system_tmux_is_preferred_over_bundled(self):
        self.run_install()
        # 系统 PATH 里已有 tmux 时，加载 hub 不得把 bundled 塞到前面
        env = dict(self.base_env)
        sysbin2 = self.tmp / "sysbin2"
        sysbin2.mkdir()
        fake_sys = sysbin2 / "tmux"
        fake_sys.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        fake_sys.chmod(0o755)
        env["PATH"] = f"{sysbin2}:{self.path_no_tmux}"
        code = (
            "import importlib.machinery, importlib.util, os, shutil, sys\n"
            "loader = importlib.machinery.SourceFileLoader('h', sys.argv[1])\n"
            "spec = importlib.util.spec_from_loader('h', loader)\n"
            "h = importlib.util.module_from_spec(spec); loader.exec_module(h)\n"
            "print(shutil.which('tmux') or '')\n"
        )
        r = subprocess.run([sys.executable, "-c", code, str(self.root / "hub")],
                           env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), str(fake_sys))


class A4MissingTmuxTest(unittest.TestCase):
    def setUp(self):
        self.tmp, self.env = util.isolated_env(HUB_DELIVERD_AUTO="0")
        self.ui = util.load_module(ROOT / "ui.py", self.env)
        self.ui.MULTI = False
        self.ui.PROJECT = None
        self.ui.HOME = self.tmp
        (self.tmp / "agents.json").write_text(json.dumps({
            "boss": "boss", "agents": {"boss": {"kind": "claude", "provider": "claude",
                                               "cwd": str(self.tmp)}}}, ensure_ascii=False),
            encoding="utf-8")
        (self.tmp / "state").mkdir(exist_ok=True)
        (self.tmp / "log").mkdir(exist_ok=True)

    def tearDown(self):
        util.safe_rmtree(self.tmp)

    def test_state_and_sidebar_do_not_raise_and_report_env_missing(self):
        self.ui.TMUX = ["/definitely/not/a/real/tmux-binary"]
        st = self.ui.state()
        self.assertEqual(st["env_missing"], ["tmux"])
        self.assertEqual(st["agents"][0]["st"], "off")
        self.assertFalse(st["agents"][0]["running"])
        side = self.ui.sidebar_payload(use_cache=False)
        self.assertIn("projects", side)
        self.assertEqual(side["platform"], self.ui.hubplat.platform_kind())
        # tmux 包装层自身也只返回失败结果，不抛 FileNotFoundError
        r = self.ui.tmux("list-windows", "-t", "x")
        self.assertNotEqual(r.returncode, 0)

    def test_env_missing_empty_when_tmux_available(self):
        fake = self.tmp / "fake-tmux"
        fake.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        fake.chmod(0o755)
        self.ui.TMUX = [str(fake)]
        st = self.ui.state()
        self.assertEqual(st["env_missing"], [])

    def test_up_action_returns_human_message_without_traceback(self):
        self.ui.TMUX = ["/definitely/not/a/real/tmux-binary"]
        msg = self.ui.action({"act": "up"})
        text = str(msg)
        self.assertIn("tmux", text)
        self.assertNotIn("FileNotFoundError", text)
        self.assertNotIn("Traceback", text)

    def test_hub_up_missing_tmux_reports_clear_error(self):
        h = util.load_hub(self.env)
        h.TMUX = ["/definitely/not/a/real/tmux-binary"]
        with self.assertRaises(SystemExit) as cm:
            h.ensure_session()
        text = str(cm.exception)
        self.assertIn("tmux", text)
        self.assertNotIn("FileNotFoundError", text)


class A7DetectConnectionsTest(unittest.TestCase):
    def setUp(self):
        self.tmp, self.env = util.isolated_env()
        self.h = util.load_hub(self.env)
        self.home = self.tmp / "home"
        self.home.mkdir()

    def tearDown(self):
        util.safe_rmtree(self.tmp)

    def detect(self, which, http_ok=None, key_get=None):
        return self.h.detect_connections(
            which=which, http_ok=http_ok or (lambda *a, **k: False),
            key_get=key_get or (lambda pid: False), home=self.home)

    def test_fields_and_available_requires_cli(self):
        # 没装 claude、只有 key：不能算可用，给出 claude 安装命令
        d = self.detect(which=lambda c: None, http_ok=lambda *a, **k: True,
                        key_get=lambda pid: pid in ("deepseek", "kimi"))
        by = {i["id"]: i for i in d["items"]}
        for i in d["items"]:
            for key in ("needs_cli", "cli_installed", "install_cmd", "available"):
                self.assertIn(key, i)
            self.assertIsInstance(i["cli_installed"], bool)
            self.assertIsInstance(i["install_cmd"], str)
        self.assertEqual(by["claude"]["needs_cli"], "claude")
        self.assertEqual(by["ollama"]["needs_cli"], "claude")
        self.assertEqual(by["deepseek"]["needs_cli"], "claude")
        self.assertEqual(by["agy"]["needs_cli"], "agy")
        self.assertEqual(by["claude"]["install_cmd"], "curl -fsSL https://claude.ai/install.sh | bash")
        self.assertEqual(by["deepseek"]["install_cmd"], by["claude"]["install_cmd"])
        self.assertEqual(by["agy"]["install_cmd"], "")
        for pid in ("claude", "ollama", "deepseek", "kimi"):
            self.assertFalse(by[pid]["cli_installed"], pid)
            self.assertFalse(by[pid]["available"], pid)
        # 只装 claude：API/ollama 才能可用；没 key 的仍不可用
        d2 = self.detect(which=lambda c: "/bin/claude" if c == "claude" else None,
                         http_ok=lambda *a, **k: True,
                         key_get=lambda pid: pid == "deepseek")
        by2 = {i["id"]: i for i in d2["items"]}
        for pid in ("claude", "ollama", "deepseek"):
            self.assertTrue(by2[pid]["cli_installed"], pid)
        self.assertTrue(by2["deepseek"]["available"])
        self.assertTrue(by2["ollama"]["available"])
        self.assertFalse(by2["kimi"]["available"])
        self.assertFalse(by2["agy"]["available"])
        self.assertFalse(by2["agy"]["cli_installed"])

    def test_login_detection_is_conservative_and_never_leaks_credentials(self):
        which = lambda c: "/bin/claude" if c == "claude" else None
        # 只有 ~/.claude.json（未登录/仅完成引导）不能算已登录
        (self.home / ".claude.json").write_text(json.dumps({
            "hasCompletedOnboarding": True, "secret_token": "SK-NEVER-LEAK-123"}),
            encoding="utf-8")
        by = {i["id"]: i for i in self.detect(which)["items"]}
        self.assertFalse(by["claude"]["logged_in"])
        self.assertFalse(by["claude"]["available"])
        blob = json.dumps(self.detect(which), ensure_ascii=False)
        self.assertNotIn("SK-NEVER-LEAK-123", blob)
        # .claude.json 带 oauthAccount 视为已登录
        (self.home / ".claude.json").write_text(json.dumps({
            "oauthAccount": {"emailAddress": "a@b.c"}, "secret_token": "SK-NEVER-LEAK-123"}),
            encoding="utf-8")
        by = {i["id"]: i for i in self.detect(which)["items"]}
        self.assertTrue(by["claude"]["logged_in"])
        self.assertTrue(by["claude"]["available"])
        blob = json.dumps(self.detect(which), ensure_ascii=False)
        self.assertNotIn("SK-NEVER-LEAK-123", blob)
        # 凭据文件存在（即使内容被当 JSON 的 {}）视为已登录；空文件不算
        (self.home / ".claude.json").unlink()
        cred = self.home / ".claude" / ".credentials.json"
        cred.parent.mkdir(parents=True)
        cred.write_text("", encoding="utf-8")
        self.assertFalse({i["id"]: i for i in self.detect(which)["items"]}["claude"]["logged_in"])
        cred.write_text("{}", encoding="utf-8")
        self.assertTrue({i["id"]: i for i in self.detect(which)["items"]}["claude"]["logged_in"])


class A2BuildDmgTest(unittest.TestCase):
    def test_build_script_pinned_sources_minos_and_no_hardcoded_user_paths(self):
        script = (ROOT / "desktop" / "build_dmg.sh").read_text(encoding="utf-8")
        self.assertNotIn("/Users/", script)
        self.assertIn("MACOSX_DEPLOYMENT_TARGET", script)
        self.assertIn('TMUX_VERSION="3.4"', script)
        self.assertIn('LIBEVENT_VERSION="2.1.12-stable"', script)
        self.assertRegex(script, r'TMUX_SHA256="[0-9a-f]{64}"')
        self.assertRegex(script, r'LIBEVENT_SHA256="[0-9a-f]{64}"')
        self.assertIn("shasum -a 256 -c", script)
        self.assertIn("--disable-shared --enable-static", script)
        self.assertIn("--disable-utf8proc", script)
        self.assertIn("LIBEVENT_CORE_LIBS", script)
        self.assertNotIn("command -v tmux", script)
        self.assertIn("check_macos_compat", script)
        self.assertIn("LC_BUILD_VERSION", script)
        self.assertIn("minos", script)
        self.assertIn("/opt/homebrew", script)
        self.assertIn("LSMinimumSystemVersion", script)
        self.assertIn("13.0", script)
        # N1: 打包 python-build-standalone（arm64 install_only_stripped，固定版本并校验 sha256）
        self.assertIn("python-build-standalone", script)
        self.assertIn("install_only_stripped", script)
        self.assertRegex(script, r'PYTHON_RELEASE="\d+"')
        self.assertRegex(script, r'PYTHON_SHA256="[0-9a-f]{64}"')
        self.assertIn("aarch64-apple-darwin-install_only_stripped.tar.gz", script)
        self.assertIn("Resources/python", script)
        self.assertIn("Bundled Python", script)
        # 缺参数说明用法并失败退出
        r = subprocess.run(["bash", str(ROOT / "desktop" / "build_dmg.sh")],
                           capture_output=True, text=True, timeout=20)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("Usage:", r.stdout + r.stderr)
        r2 = subprocess.run(["bash", "-n", str(ROOT / "desktop" / "build_dmg.sh")],
                            capture_output=True, text=True, timeout=20)
        self.assertEqual(r2.returncode, 0, r2.stderr)
        conf = json.loads((ROOT / "desktop" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))
        self.assertEqual(conf["bundle"]["macOS"]["minimumSystemVersion"], "13.0")


class A5A6DesktopBootTest(unittest.TestCase):
    def test_rust_shell_opens_boot_page_immediately_with_bundled_python_and_retry(self):
        lib = (ROOT / "desktop" / "src-tauri" / "src" / "lib.rs").read_text(encoding="utf-8")
        # 窗口立刻显示本地准备页，初始化在后台线程，完成后自动导航到面板
        self.assertIn("正在准备 THub", lib)
        self.assertIn("Preparing THub", lib)
        self.assertIn("thread::spawn", lib)
        self.assertIn("start_boot", lib)
        self.assertIn("navigate", lib)
        self.assertIn("CustomProtocol", lib)
        # N1: App 自带 Python，不再检查/安装苹果命令行工具（任何情况下都不弹安装窗口）
        self.assertNotIn("xcode-select", lib)
        self.assertNotIn("/usr/bin/xcode-select", lib)
        self.assertNotIn('"--install"', lib)
        self.assertNotIn("NeedsXcode", lib)
        self.assertNotIn("xcode_prompted", lib)
        self.assertNotIn("/usr/bin/python3", lib)
        # 120 秒上限 + 重试路径真的重新初始化
        self.assertIn("INSTALL_TIMEOUT_SECS: u64 = 120", lib)
        self.assertIn('"/retry"', lib)
        self.assertIn("start_boot(ctx.app_handle().clone()", lib)
        # 失败页显示脱敏日志末尾、中英文、不让运行 hub ui
        self.assertIn("redact_log_text", lib)
        self.assertIn("安装日志末尾", lib)
        self.assertIn("End of install log", lib)
        self.assertIn("THub 初始化失败", lib)
        self.assertIn("THub could not finish starting", lib)
        self.assertNotIn("hub " + "ui", lib)
        # 安全边界：无 IPC、不放行外站、不把 token 放命令行/打印
        self.assertNotIn("invoke_handler", lib)
        self.assertNotIn("generate_handler", lib)
        self.assertNotIn("std::env::args", lib)
        self.assertNotIn("--token", lib)


if __name__ == "__main__":
    unittest.main()
