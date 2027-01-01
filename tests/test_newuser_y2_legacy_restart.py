"""#406 Y2：老面板 + 磁盘版本 >= App 内置版本时不能直接打开，必须重启后台服务并核对新版本。"""
import re
import unittest

import util

ROOT = util.ROOT


class Y2LegacyRestartTest(unittest.TestCase):
    def test_legacy_branch_never_opens_old_panel_when_disk_is_new(self):
        lib = (ROOT / "desktop" / "src-tauri" / "src" / "lib.rs").read_text(encoding="utf-8")
        self.assertIn("fn legacy_panel_requires_restart", lib)
        self.assertIn("legacy_panel_with_disk_new_or_equal_must_restart_not_open", lib)
        m = re.search(r"PanelIdentity::Legacy\s*=>\s*\{(.*?)\n\s*\}\s*\n\s*PanelIdentity::Down", lib, re.S)
        self.assertIsNotNone(m, "找不到 Legacy 分支")
        body = m.group(1)
        self.assertIn("legacy_panel_requires_restart", body)
        self.assertIn("start_existing_services", body)
        self.assertIn("PanelIdentity::Verified && ver2.as_deref() == Some(expected.as_str())", body)
        # 旧面板重启核对必须在任何直接 Ready 之前
        self.assertLess(body.index("legacy_panel_requires_restart"), body.index("start_existing_services"))
        self.assertLess(body.index("start_existing_services"), body.index("listener_is_root_ui"))
        self.assertIn("重启后台服务后运行中的仍是老面板", lib)


if __name__ == "__main__":
    unittest.main()
