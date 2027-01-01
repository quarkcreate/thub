"""#393 S7：准备页提前说明 macOS 的“python3/zsh 可在后台运行”通知是 THub 面板和后台服务。"""
import unittest

import util

ROOT = util.ROOT


class S7BackgroundNotifyNoteTest(unittest.TestCase):
    def test_boot_prepare_page_explains_python3_zsh_background_notifications(self):
        lib = (ROOT / "desktop" / "src-tauri" / "src" / "lib.rs").read_text(encoding="utf-8")
        self.assertIn("macOS 可能提示“python3”或“zsh”可在后台运行", lib)
        self.assertIn("那是 THub 的本机面板和后台服务，请选择允许", lib)
        self.assertIn("macOS may ask whether “python3” or “zsh” can run in the background", lib)
        self.assertIn("THub’s local panel and background services", lib)
        self.assertIn("assert!(zh.contains(\"python3\") && zh.contains(\"zsh\")", lib)


if __name__ == "__main__":
    unittest.main()
