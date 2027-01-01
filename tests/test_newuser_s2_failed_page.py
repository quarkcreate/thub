"""#393 S2：安装失败后必须主动刷新窗口显示失败页（不再停在“正在准备”）。"""
import re
import unittest

import util

ROOT = util.ROOT


class S2FailedPageRefreshTest(unittest.TestCase):
    def test_failed_boot_outcome_reloads_window_and_has_real_install_failure_test(self):
        lib = (ROOT / "desktop" / "src-tauri" / "src" / "lib.rs").read_text(encoding="utf-8")
        start = lib.index("fn start_boot")
        block = lib[start:lib.index("const INSTALL_TIMEOUT_SECS", start)]
        failed = re.search(r"BootOutcome::Failed\s*\{\s*detail,\s*log_tail\s*\}\s*=>\s*\{(.*?)\n\s*\}\s*\n\s*\}", block, re.S)
        self.assertIsNotNone(failed, block)
        body = failed.group(1)
        self.assertIn("BootPhase::Failed", body)
        self.assertIn("reload()", body, "失败后必须刷新成失败页")
        # Rust 测试真的运行一个会失败的 install.sh（退出码 7），并检查脱敏日志
        self.assertIn("fn failing_install_script_returns_error_with_redacted_log_tail", lib)
        self.assertIn("exit 7", lib)
        self.assertIn("run_install_with_log(&dir", lib)


if __name__ == "__main__":
    unittest.main()
