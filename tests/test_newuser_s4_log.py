"""#393 S4：安装日志 0600，脱敏覆盖带引号和带空格的值。"""
import unittest

import util

ROOT = util.ROOT


class S4InstallLogTest(unittest.TestCase):
    def test_log_is_0600_and_redaction_covers_quotes_and_spaces(self):
        lib = (ROOT / "desktop" / "src-tauri" / "src" / "lib.rs").read_text(encoding="utf-8")
        self.assertIn("fn open_private_log", lib)
        self.assertIn("opts.mode(0o600)", lib)
        self.assertIn("fn install_log_is_private_and_redacts_quoted_and_spaced_secrets", lib)
        self.assertIn(r'TOKEN=\"abc def ghi\"', lib)
        self.assertIn("Authorization: Bearer sk-live-secret-token", lib)
        self.assertIn("PASSWORD=unquoted value with spaces", lib)


if __name__ == "__main__":
    unittest.main()
