"""1.4.6：跨 CLI 模型切换拦截（1111 问题）、agy 图片支持、界面清爽度打磨。"""
import contextlib
import io
import os
import unittest

import util


class CrossCliSwitchTest(unittest.TestCase):
    def setUp(self):
        saved = dict(os.environ)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(saved)))
        self.tmp, self.env = util.isolated_env(HUB_DELIVERD_AUTO="0")
        self.addCleanup(util.safe_rmtree, self.tmp)
        for k, v in self.env.items():
            os.environ[k] = str(v)
        self.h = util.load_hub(self.env)
        with contextlib.redirect_stdout(io.StringIO()):
            self.h.cmd_add(["c1", "claude", "--model", "opus", "--cwd", str(self.tmp)])
            self.h.cmd_add(["a1", "agy", "--model", "gemini-helium-medium", "--cwd", str(self.tmp)])
            self.h.cmd_add(["x1", "codex", "--model", "gpt-6.3-astra", "--cwd", str(self.tmp)])
        self.h.pane_pids = lambda: {}
        self.h.cli_running = lambda n, p=None: False

    def test_blocks_cross_cli_switch_in_both_directions(self):
        for name, tgt in (("c1", "agy"), ("c1", "codex"), ("a1", "claude"), ("a1", "codex"), ("x1", "claude")):
            with self.assertRaises(SystemExit) as cm:
                self.h.cmd_model([name, "--provider", tgt, "--model", "m"])
            self.assertIn("CLI 不同", str(cm.exception), f"{name} -> {tgt}")
        self.assertEqual(self.h.reg()["agents"]["c1"]["provider"], "claude")
        self.assertEqual(self.h.reg()["agents"]["c1"]["kind"], "claude")

    def test_allows_same_cli_provider_switch(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.h.cmd_model(["c1", "--provider", "ollama", "--model", "qwen3:cloud"])
        a = self.h.reg()["agents"]["c1"]
        self.assertEqual((a["kind"], a["provider"], a["model"]), ("claude", "ollama", "qwen3:cloud"))

    def test_pending_cross_cli_switch_is_dropped(self):
        r = self.h.reg()
        r["agents"]["c1"]["pending_provider"] = "agy"
        r["agents"]["c1"]["pending_model"] = "gemini-helium-medium"
        self.h.save(self.h.AGENTS, r)
        self.h.pane_pids = lambda: {"c1": 1}
        self.h.detect_status = lambda *a, **k: ("idle", "", "hook")
        self.h._switch_status = lambda *a, **k: "idle"
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.h.apply_pending_switches()
        self.assertIn("CLI 不同", buf.getvalue())
        a = self.h.reg()["agents"]["c1"]
        self.assertNotIn("pending_provider", a)
        self.assertEqual((a["kind"], a["provider"]), ("claude", "claude"))


class Polish146Test(unittest.TestCase):
    def test_agy_images_enabled_and_ui_polish(self):
        ui = util.load_module(util.ROOT / "ui.py", dict(os.environ))
        self.assertIs(ui._images_support("agy", ui.provider_config("agy")), True)
        html = (util.ROOT / "ui.html").read_text()
        self.assertIn("function compatibleProviders(", html)
        self.assertIn("font-variant-numeric: tabular-nums", html)
        self.assertIn("scrollbar-width: thin", html)
        self.assertIn('tr("看全（还有 {} 行没显示）", hiddenLines)', html)
        self.assertIn("function flashKeyHint(", html)


if __name__ == "__main__":
    unittest.main()
