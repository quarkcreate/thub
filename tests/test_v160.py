"""v1.6.0 后端与桌面壳：xterm 静态白名单、install.sh 清单、Tauri 配置与安全约束。"""
import json
import os
import re
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

try:  # Python 3.11+
    import tomllib
except ImportError:  # Python 3.9/3.10 兼容：用轻量解析器校验 Cargo.toml 关键字段
    tomllib = None

import util


def _parse_toml_value(raw):
    raw = raw.strip()
    if raw.startswith('"'):
        return json.loads(raw)
    if raw.startswith("["):
        return json.loads(raw)
    if raw in ("true", "false"):
        return raw == "true"
    try:
        return int(raw)
    except ValueError:
        return raw


def _parse_inline_table(raw):
    inner = raw.strip()[1:-1]
    obj = {}
    for m in re.finditer(r'([A-Za-z0-9_-]+)\s*=\s*("(?:[^"\\]|\\.)*"|\[[^\]]*\]|[^,]+)', inner):
        obj[m.group(1)] = _parse_toml_value(m.group(2))
    return obj


def parse_cargo_toml(text):
    """3.9 可用的最小 Cargo.toml 解析器（只支持本项目用到的 table/字符串/数组/内联表）。"""
    out, section = {}, None
    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].strip()
            out.setdefault(section, {})
            continue
        if section is None or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key, val = key.strip().strip('"'), val.strip()
        if val.startswith("{") and val.endswith("}"):
            out[section][key] = _parse_inline_table(val)
        else:
            out[section][key] = _parse_toml_value(val)
    return out


def load_cargo_toml(text):
    if tomllib is not None:
        return tomllib.loads(text)
    return parse_cargo_toml(text)

HERE = Path(__file__).resolve().parents[1]
DESKTOP = HERE / "desktop"
TAURI = DESKTOP / "src-tauri"
NEW_ADDONS = ("addon-web-links.js", "addon-search.js", "addon-webgl.js")


class StaticWhitelistTest(unittest.TestCase):
    def setUp(self):
        self.tmp, env = util.isolated_env()
        self.saved = dict(os.environ)
        for k, v in env.items():
            os.environ[k] = str(v)
        self.ui = util.load_module(HERE / "ui.py", env)
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), self.ui.H)
        self.ui.srv = self.srv
        self.th = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.th.start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def tearDown(self):
        try:
            self.ui.PTY_MANAGER.close_all()
        finally:
            try:
                self.srv.shutdown()
                self.srv.server_close()
            except Exception:
                pass
            os.environ.clear()
            os.environ.update(self.saved)
            util.safe_rmtree(self.tmp)

    def test_new_xterm_addons_are_served_with_cache_headers(self):
        for name in NEW_ADDONS:
            path = f"/static/xterm/{name}"
            with urllib.request.urlopen(self.base + path, timeout=5) as r:
                self.assertEqual(r.status, 200, name)
                self.assertEqual(r.headers.get_content_type(), "application/javascript")
                self.assertIn("public, max-age=86400", r.headers.get("Cache-Control", ""))
                body = r.read()
            self.assertEqual(body, (HERE / "static" / "xterm" / name).read_bytes())
            self.assertGreater(len(body), 100)

    def test_whitelist_still_rejects_unknown_and_traversal(self):
        for bad in ("/static/xterm/nope.js", "/static/xterm/addon-web-links.js.bak",
                    "/static/xterm/../ui.html"):
            with self.assertRaises(urllib.error.HTTPError) as cm:
                urllib.request.urlopen(self.base + bad, timeout=5)
            self.assertEqual(cm.exception.code, 404, bad)


class InstallManifestTest(unittest.TestCase):
    def test_install_lists_all_three_new_addons_in_both_loops(self):
        text = (HERE / "install.sh").read_text(encoding="utf-8")
        for name in NEW_ADDONS:
            rel = f"static/xterm/{name}"
            self.assertGreaterEqual(text.count(rel), 2, f"install.sh 缺少复制清单: {rel}")


class DesktopConfigTest(unittest.TestCase):
    def test_required_files_exist_and_toml_json_parse(self):
        for rel in ("src-tauri/Cargo.toml", "src-tauri/tauri.conf.json", "src-tauri/build.rs",
                    "src-tauri/src/main.rs", "src-tauri/src/lib.rs", "README.md"):
            self.assertTrue((DESKTOP / rel).is_file(), f"desktop/{rel} 不存在")

        cargo_text = (TAURI / "Cargo.toml").read_text(encoding="utf-8")
        cargo = load_cargo_toml(cargo_text)
        self.assertEqual(cargo["package"]["name"], "tmuxhub-desktop")
        self.assertEqual(cargo["package"]["edition"], "2021")
        self.assertIn("tauri-build", cargo["build-dependencies"])
        self.assertTrue(str(cargo["build-dependencies"]["tauri-build"]["version"]).startswith("2"))
        self.assertIn("tauri", cargo["dependencies"])
        self.assertTrue(str(cargo["dependencies"]["tauri"]["version"]).startswith("2"))
        self.assertIn("rlib", cargo["lib"]["crate-type"])
        # 没有 tomllib 的 Python 3.9 也要能靠 fallback 校验同样的关键字段
        fb = parse_cargo_toml(cargo_text)
        self.assertEqual(fb["package"]["name"], "tmuxhub-desktop")
        self.assertIn("rlib", fb["lib"]["crate-type"])
        self.assertTrue(str(fb["dependencies"]["tauri"]["version"]).startswith("2"))

        conf = json.loads((TAURI / "tauri.conf.json").read_text(encoding="utf-8"))
        self.assertEqual(conf["productName"], "THub")
        ver = (TAURI.parent.parent / "VERSION").read_text(encoding="utf-8").strip()
        self.assertEqual(conf["version"], ver)
        self.assertTrue(conf["build"]["frontendDist"].startswith("http://127.0.0.1:8766"))
        wins = conf["app"]["windows"]
        self.assertEqual(len(wins), 1)
        w = wins[0]
        self.assertEqual(w["title"], "THub")
        self.assertEqual((w["width"], w["height"]), (1360, 860))
        self.assertEqual((w["minWidth"], w["minHeight"]), (900, 600))
        self.assertIn("http://127.0.0.1:8766", w["url"])
        self.assertFalse(conf["app"].get("withGlobalTauri", False))
        self.assertEqual(conf["app"]["security"].get("capabilities"), [])

    def test_rust_shell_limits_navigation_and_has_no_custom_ipc(self):
        lib = (TAURI / "src" / "lib.rs").read_text(encoding="utf-8")
        main = (TAURI / "src" / "main.rs").read_text(encoding="utf-8")
        build = (TAURI / "build.rs").read_text(encoding="utf-8")
        readme = (DESKTOP / "README.md").read_text(encoding="utf-8")
        self.assertIn("tauri_build::build()", build)
        self.assertIn("tmuxhub_desktop_lib::run()", main)
        self.assertIn("on_navigation", lib)
        self.assertIn("127.0.0.1", lib)
        self.assertIn("localhost", lib)
        self.assertIn("local.tmuxhub-ui", lib)
        self.assertNotIn("invoke_handler", lib)
        self.assertNotIn("generate_handler", lib)
        # 面板只允许 http://127.0.0.1:<当前选中的合法动态端口>，不放行 https/localhost/任意端口/用户名密码
        self.assertIn("DEFAULT_PANEL_PORT: u16 = 8766", lib)
        self.assertIn("valid_panel_port", lib)
        self.assertIn("is_allowed_panel_url", lib)
        self.assertIn('url.scheme() == "http"', lib)
        self.assertIn('url.host_str() == Some("127.0.0.1")', lib)
        self.assertIn("url.port() == Some(panel_port)", lib)
        self.assertIn("url.username().is_empty()", lib)
        self.assertIn("url.password().is_none()", lib)
        # 内置重试页只走固定自定义协议；导航只放行面板源和重试页
        self.assertIn("RETRY_SCHEME", lib)
        self.assertIn("is_allowed_retry_url", lib)
        self.assertIn("allowed_navigation", lib)
        # 同一安装根的 .ui_port/.ui_token 配对读取；凭据只进 URL fragment，不进命令行/日志
        self.assertIn(".ui_port", lib)
        self.assertIn(".ui_token", lib)
        self.assertIn("read_token_file", lib)
        self.assertIn("open_nofollow", lib)
        self.assertIn("O_NOFOLLOW", lib)
        self.assertIn("token_for_origin", lib)
        self.assertIn("set_fragment", lib)
        self.assertIn("token={}", lib)
        self.assertIn("TMUXHUB_ROOT", lib)
        self.assertNotIn("--token", lib)
        self.assertNotIn("std::env::args", lib)
        # 服务不可达时窗口内加载可重试提示，而不是只打印 stderr
        self.assertIn("RETRY_HTML", lib)
        self.assertIn("重试连接", lib)
        self.assertIn("register_uri_scheme_protocol", lib)
        self.assertIn("CustomProtocol", lib)
        self.assertIn("panel_hint", lib)
        # 日志提示里绝不能包含 token
        for m in re.finditer(r"eprintln!\((?:[^()]|\([^)]*\))*\)", lib):
            self.assertNotIn("token", m.group(0).lower())
        self.assertIn("cargo check", readme)
        self.assertIn("hub ui", readme)
        self.assertIn("local.tmuxhub-ui", readme)


if __name__ == "__main__":
    unittest.main()
