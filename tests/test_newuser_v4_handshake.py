"""#402 V4：面板 /api/handshake 用令牌做 HMAC-SHA256 一次性随机数校验，不返回令牌本身。"""
import hashlib
import hmac
import json
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import util

ROOT = util.ROOT


class V4HandshakeTest(unittest.TestCase):
    def setUp(self):
        self.tmp, self.env = util.isolated_env()
        self.addCleanup(util.safe_rmtree, self.tmp)
        self.ui = util.load_module(ROOT / "ui.py", self.env)
        self.ui.TOKEN = "test-panel-secret-0123456789"
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), self.ui.H)
        self.th = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.th.start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def tearDown(self):
        try:
            self.srv.shutdown()
            self.srv.server_close()
        except Exception:
            pass

    def test_handshake_returns_hmac_of_nonce_and_never_token(self):
        nonce = "abcd1234ef"
        with urllib.request.urlopen(self.base + "/api/handshake?nonce=" + nonce, timeout=5) as r:
            self.assertEqual(r.status, 200)
            raw = r.read().decode()
        expect = hmac.new(self.ui.TOKEN.encode(), nonce.encode(), hashlib.sha256).hexdigest()
        data = json.loads(raw)
        self.assertEqual(data.get("hmac"), expect)
        self.assertNotIn(self.ui.TOKEN, raw)

    def test_handshake_rejects_bad_nonce(self):
        for bad in ("", "bad%20nonce", "x" * 129, "nonce..bad"):
            url = self.base + "/api/handshake?nonce=" + bad
            with self.assertRaises(urllib.error.HTTPError) as cm:
                urllib.request.urlopen(url, timeout=5)
            self.assertEqual(cm.exception.code, 400, bad)


if __name__ == "__main__":
    unittest.main()
