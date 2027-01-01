"""#428 终端诊断防软链：diagnostics / terminal-garble 两级不跟随软链，非目录或非当前用户不写；
普通写入保持 600/700、最多 5 份。"""
import json
import os
import unittest
from pathlib import Path

import util

ROOT = util.ROOT


class DiagSymlink428Test(unittest.TestCase):
    def _load(self):
        root, env = util.isolated_root()
        saved = dict(os.environ)
        for k, v in env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = str(v)
        pty = util.load_module(ROOT / "hubpty.py", env)
        return root, saved, pty

    def _restore(self, saved, root):
        os.environ.clear()
        os.environ.update(saved)
        util.safe_rmtree(root)

    def test_symlink_at_either_level_writes_nothing_outside(self):
        for level in ("diagnostics", "terminal-garble"):
            root, saved, pty = self._load()
            try:
                proj = root / "projects" / "p1"
                proj.mkdir(parents=True)
                target = root / ("outside-" + level)
                target.mkdir()
                (target / "keep.txt").write_text("keep", encoding="utf-8")
                if level == "diagnostics":
                    (proj / "diagnostics").symlink_to(target, target_is_directory=True)
                else:
                    (proj / "diagnostics").mkdir()
                    (proj / "diagnostics" / "terminal-garble").symlink_to(target, target_is_directory=True)
                out = pty.save_terminal_diag("p1", {"diff": [{"row": 1, "xterm": "bad", "tmux": "ok"}],
                                                     "recent_b64": "eA=="})
                self.assertEqual(out, "", level)
                names = sorted(p.name for p in target.iterdir())
                self.assertEqual(names, ["keep.txt"], (level, names))
                self.assertFalse(list(target.glob("garble-*.json")), level)
            finally:
                self._restore(saved, root)

    def test_non_directory_or_wrong_owner_refused(self):
        # diagnostics 是普通文件
        root, saved, pty = self._load()
        try:
            proj = root / "projects" / "p1"
            proj.mkdir(parents=True)
            f = proj / "diagnostics"
            f.write_text("not a dir", encoding="utf-8")
            self.assertEqual(pty.save_terminal_diag("p1", {"diff": []}), "")
            self.assertEqual(f.read_text(encoding="utf-8"), "not a dir")
        finally:
            self._restore(saved, root)
        # terminal-garble 是普通文件
        root, saved, pty = self._load()
        try:
            proj = root / "projects" / "p1"
            (proj / "diagnostics").mkdir(parents=True)
            f = proj / "diagnostics" / "terminal-garble"
            f.write_text("not a dir", encoding="utf-8")
            self.assertEqual(pty.save_terminal_diag("p1", {"diff": []}), "")
            self.assertEqual(f.read_text(encoding="utf-8"), "not a dir")
        finally:
            self._restore(saved, root)
        # 不属于当前用户（模拟 euid 不同）
        root, saved, pty = self._load()
        orig_geteuid = getattr(os, "geteuid", None)
        try:
            proj = root / "projects" / "p1"
            proj.mkdir(parents=True)
            if orig_geteuid is not None:
                pty.os.geteuid = lambda: orig_geteuid() + 1
            self.assertEqual(pty.save_terminal_diag("p1", {"diff": []}), "")
            self.assertFalse(proj.exists() and any(proj.rglob("garble-*.json")))
        finally:
            if orig_geteuid is not None:
                pty.os.geteuid = orig_geteuid
            self._restore(saved, root)

    def test_normal_write_permissions_and_cleanup_unchanged(self):
        root, saved, pty = self._load()
        try:
            outs = []
            for i in range(7):
                out = pty.save_terminal_diag("p1", {"diff": [{"row": 1, "xterm": str(i), "tmux": "ok"}],
                                                    "recent_b64": "YWJj", "recent_bytes": 3})
                self.assertTrue(out, i)
                outs.append(out)
            d = root / "projects" / "p1" / "diagnostics" / "terminal-garble"
            self.assertEqual(d.stat().st_mode & 0o777, 0o700)
            self.assertEqual((d.parent).stat().st_mode & 0o777, 0o700)
            files = sorted(d.glob("garble-*.json"))
            self.assertEqual(len(files), 5)
            for p in files:
                self.assertEqual(p.stat().st_mode & 0o777, 0o600)
            latest = max(files, key=lambda p: (p.stat().st_mtime, p.name))
            j = json.loads(latest.read_text(encoding="utf-8"))
            self.assertEqual(j.get("project"), "p1")
            self.assertTrue(j.get("diff"))
        finally:
            self._restore(saved, root)


if __name__ == "__main__":
    unittest.main()
