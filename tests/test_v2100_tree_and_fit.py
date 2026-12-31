"""v2.10.0 tests: /api/tree backend scoping & safety + ui.html resize-fit and file tree."""
import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import util

UI_PATH = util.ROOT / "ui.html"
UI_HTML = UI_PATH.read_text(encoding="utf-8")


def _load_ui_module():
    spec = importlib.util.spec_from_file_location("ui_v2100_test", str(util.ROOT / "ui.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


UI_MOD = _load_ui_module()


class TestV2100TreeAndFit(unittest.TestCase):
    def setUp(self):
        self.ui = UI_MOD
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        (self.root / "src").mkdir()
        (self.root / "src" / "main.py").write_text("print(1)\n", encoding="utf-8")
        (self.root / "README.md").write_text("# hi\n", encoding="utf-8")
        (self.root / ".git").mkdir()
        (self.root / ".git" / "config").write_text("x\n", encoding="utf-8")
        (self.root / "node_modules").mkdir()
        (self.root / "node_modules" / "pkg.js").write_text("x\n", encoding="utf-8")
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        self.outside = Path(outside.name).resolve()
        (self.outside / "secret.txt").write_text("nope\n", encoding="utf-8")
        try:
            os.symlink(str(self.outside / "secret.txt"), str(self.root / "escape.txt"))
        except OSError:
            pass

    def tearDown(self):
        self.tmp.cleanup()

    def test_tree_lists_sorted_and_skips_noise(self):
        with mock.patch.object(self.ui, "_project_workdir_for_tree", return_value=self.root):
            res = self.ui.project_tree("demo", "", "")
        self.assertTrue(res["ok"])
        names = [e["name"] for e in res["entries"]]
        self.assertEqual(names[0], "src")
        self.assertIn("README.md", names)
        self.assertNotIn(".git", names)
        self.assertNotIn("node_modules", names)
        self.assertNotIn("escape.txt", names)

    def test_tree_subdir_and_query(self):
        with mock.patch.object(self.ui, "_project_workdir_for_tree", return_value=self.root):
            sub = self.ui.project_tree("demo", "src", "")
            self.assertTrue(sub["ok"])
            self.assertEqual([e["name"] for e in sub["entries"]], ["main.py"])
            qres = self.ui.project_tree("demo", "", "main")
            self.assertTrue(qres["ok"])
            self.assertEqual([e["path"] for e in qres["entries"]], ["src/main.py"])

    def test_tree_rejects_escape_paths(self):
        with mock.patch.object(self.ui, "_project_workdir_for_tree", return_value=self.root):
            self.assertFalse(self.ui.project_tree("demo", "../etc", "")["ok"])
            self.assertFalse(self.ui.project_tree("demo", "/etc", "")["ok"])
            self.assertFalse(self.ui.project_tree("demo", "src/../../x", "")["ok"])

    def test_ui_fit_and_file_tree_wired(self):
        for token in (
            "ptyFitAfterLayout(ptyConnSeq)",
            "wbTreeEnsureLoaded",
            "wbTreeToggleDir",
            "wbTreeCopyPath",
            "wbTreeOnQuery",
            "wbTreeRefresh",
            "/api/tree?path=",
            "wb-tree-bar",
            "wb-tnode",
        ):
            self.assertIn(token, UI_HTML, f"missing {token}")


if __name__ == "__main__":
    unittest.main()
