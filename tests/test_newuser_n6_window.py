"""#387 N6：窗口不能超出可用屏幕，1024×768 也能完整显示。"""
import unittest
from pathlib import Path

import util

ROOT = util.ROOT


class N6WindowFitTest(unittest.TestCase):
    def test_shell_fits_window_to_primary_monitor_work_area(self):
        lib = (ROOT / "desktop" / "src-tauri" / "src" / "lib.rs").read_text(encoding="utf-8")
        self.assertIn("fit_window_to_work_area", lib)
        self.assertIn("app.primary_monitor()", lib)
        self.assertIn("monitor.work_area()", lib)
        self.assertIn("config.x = Some(fit.x)", lib)
        self.assertIn("config.y = Some(fit.y)", lib)
        self.assertIn("config.center = false", lib)
        self.assertIn("window_fit_stays_within_small_monitor_work_area", lib)
        self.assertIn("1024.0, 768.0", lib)


if __name__ == "__main__":
    unittest.main()
