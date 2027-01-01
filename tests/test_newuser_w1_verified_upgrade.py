"""#402 W1：已验证面板也必须先比较版本，内置更新时显示升级提示（不再直接 Ready）。"""
import re
import unittest

import util

ROOT = util.ROOT


class W1VerifiedPanelUpgradeTest(unittest.TestCase):
    def test_verified_panel_branch_checks_version_before_ready(self):
        lib = (ROOT / "desktop" / "src-tauri" / "src" / "lib.rs").read_text(encoding="utf-8")
        self.assertIn("fn newer_version_prompt", lib)
        self.assertIn("verified_panel_with_newer_bundled_version_still_prompts_upgrade", lib)
        m = re.search(r"PanelIdentity::Verified\s*=>\s*\{(.*?)\n\s*PanelIdentity::Invalid", lib, re.S)
        self.assertIsNotNone(m, "找不到 Verified 分支")
        body = m.group(1)
        self.assertIn("newer_version_prompt", body)
        self.assertIn("should_restart_services", body)
        self.assertIn("start_existing_services", body)
        self.assertIn("BootOutcome::Ready(target)", body)
        self.assertLess(body.index("newer_version_prompt"), body.index("should_restart_services"))
        self.assertLess(body.index("should_restart_services"), body.index("BootOutcome::Ready(target)"))
        self.assertIn("verified_panel_disk_newer_than_running_restarts_services_without_reinstall", lib)


if __name__ == "__main__":
    unittest.main()
