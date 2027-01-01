"""#387 N7：默认探测端口时必须确认对方真的是 THub，不能只看端口能连上。"""
import unittest

import util

ROOT = util.ROOT


class N7PanelIdentityTest(unittest.TestCase):
    def test_panel_reachable_checks_http_thub_identity(self):
        lib = (ROOT / "desktop" / "src-tauri" / "src" / "lib.rs").read_text(encoding="utf-8")
        self.assertIn("response_is_thub", lib)
        self.assertIn("GET / HTTP/1.0", lib)
        self.assertIn("<title>thub</title>", lib)
        self.assertIn("panel_reachable_requires_real_thub_html_not_just_an_open_port", lib)
        self.assertIn("Other App", lib)
        # 不能再只是 connect_timeout 成功就当面板
        self.assertNotIn("TcpStream::connect_timeout(&a, Duration::from_millis(300)).ok())\n        .is_some()", lib)


if __name__ == "__main__":
    unittest.main()
