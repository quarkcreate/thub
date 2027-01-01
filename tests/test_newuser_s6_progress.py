"""#393 S6：启动准备页显示当前步骤，安装脚本输出步骤标记，Python 目录整目录切换提速。"""
import unittest

import util

ROOT = util.ROOT


class S6BootProgressTest(unittest.TestCase):
    def test_boot_page_has_step_progress_and_fast_python_swap(self):
        lib = (ROOT / "desktop" / "src-tauri" / "src" / "lib.rs").read_text(encoding="utf-8")
        self.assertIn("Working { step: String }", lib)
        self.assertIn("fn boot_step_messages", lib)
        self.assertIn("fn last_install_step", lib)
        self.assertIn("[thub-step] ", lib)
        self.assertIn("HUB_INSTALL_PROGRESS", lib)
        self.assertIn("正在准备 THub 程序文件", lib)
        self.assertIn("正在安装内置运行组件", lib)
        self.assertIn("正在启动后台服务", lib)
        self.assertIn("fn boot_working_page_shows_progress_step_and_parses_install_markers", lib)
        sh = (ROOT / "install.sh").read_text(encoding="utf-8")
        for key in ("stage", "runtime", "commit", "init", "services"):
            self.assertIn(f"step {key}", sh)
        self.assertIn("R:python", sh)
        self.assertIn("A:python", sh)
        # Python 必须整目录切换 + python 软链接一次切换，不是逐个文件复制
        self.assertIn('"$MV_BIN" -f "$STAGE/$PY_DIR_NAME" "$_pydir"', sh)
        self.assertIn('ln -s "$PY_DIR_NAME"', sh)
        self.assertNotIn("for _rel in", sh)


if __name__ == "__main__":
    unittest.main()
