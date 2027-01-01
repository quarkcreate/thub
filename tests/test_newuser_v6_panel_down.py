"""#402 V6：后台停着不降级/不覆盖开发仓库；升级后核对新后台版本；握手响应带面板版本。"""
import hashlib
import hmac
import json
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer

import util

ROOT = util.ROOT


class V6PanelDownAndVersionTest(unittest.TestCase):
    def test_rust_panel_down_guard_and_post_upgrade_version_wait(self):
        lib = (ROOT / "desktop" / "src-tauri" / "src" / "lib.rs").read_text(encoding="utf-8")
        self.assertIn("fn panel_down_action", lib)
        self.assertIn("fn start_existing_services", lib)
        self.assertIn("已装的版本比这个 App 新，请下载新版 App", lib)
        self.assertIn("newer THub app", lib)
        self.assertIn("panel_down_does_not_downgrade_or_overwrite_dev_repo", lib)
        self.assertIn("panel_identity_with_version", lib)
        self.assertIn("last_running_version", lib)
        self.assertIn("旧进程可能还没退出", lib)
        self.assertIn("handshake_version_from_body", lib)

    def test_handshake_response_includes_panel_version_without_token(self):
        tmp, env = util.isolated_env()
        self.addCleanup(util.safe_rmtree, tmp)
        ui = util.load_module(ROOT / "ui.py", env)
        ui.TOKEN = "v6-panel-secret-0123456789"
        srv = ThreadingHTTPServer(("127.0.0.1", 0), ui.H)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            nonce = "v6nonce123"
            with urllib.request.urlopen(f"http://127.0.0.1:{srv.server_address[1]}/api/handshake?nonce={nonce}", timeout=5) as r:
                raw = r.read().decode()
            data = json.loads(raw)
            self.assertEqual(data.get("hmac"),
                             hmac.new(ui.TOKEN.encode(), nonce.encode(), hashlib.sha256).hexdigest())
            self.assertEqual(data.get("version"), ui.app_version())
            self.assertNotIn(ui.TOKEN, raw)
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
