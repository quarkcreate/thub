"""#406 Y3：安装目录带空格时 command_is_root_ui 仍能按完整 <root>/ui.py 识别，且拒绝前缀相似路径。"""
import unittest

import util

ROOT = util.ROOT


class Y3RootUiSpacesTest(unittest.TestCase):
    def test_command_matching_handles_spaces_and_similar_prefixes(self):
        lib = (ROOT / "desktop" / "src-tauri" / "src" / "lib.rs").read_text(encoding="utf-8")
        self.assertIn("fn root_ui_detection_handles_spaces_and_similar_prefixes", lib)
        self.assertIn("let mut candidates = vec![root.join(\"ui.py\")];", lib)
        self.assertIn("cmdline[from..].find(needle.as_ref())", lib)
        self.assertIn("c.is_whitespace()", lib)
        self.assertNotIn("for raw in cmdline.split_whitespace()", lib)
        self.assertIn("thub space/ui.py", lib)
        self.assertIn("thub space2/ui.py", lib)


if __name__ == "__main__":
    unittest.main()
