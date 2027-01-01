"""#393 S3：没有 git 时备份视为未开启，不挂“备份失败”红字；设置接口标记 backup_git_missing。"""
import contextlib
import io
import json
import unittest
from unittest import mock

import util

ROOT = util.ROOT


class S3BackupWithoutGitTest(unittest.TestCase):
    def setUp(self):
        self.tmp, self.env = util.isolated_env()
        self.addCleanup(util.safe_rmtree, self.tmp)

    def test_backup_without_git_is_disabled_not_failed(self):
        h = util.load_hub(self.env)
        h.MULTI = True
        h.PROJECT = "hq"
        h.HOME = self.tmp / "home"
        (h.HOME / "state").mkdir(parents=True)
        (h.HOME / "state" / "backup.json").write_text(json.dumps({
            "since": 1, "count": 3, "reason": "no git", "kind": "no_git"}), encoding="utf-8")
        buf = io.StringIO()
        with mock.patch.object(h, "_git_bin", lambda: None):
            with contextlib.redirect_stdout(buf):
                h._backup_if_due()
        self.assertNotIn("备份失败", buf.getvalue())
        self.assertFalse((h.HOME / "state" / "backup.json").exists())
        self.assertIsNone(h.backup_failure())

    def test_config_marks_backup_git_missing(self):
        ui = util.load_module(ROOT / "ui.py", self.env)
        with mock.patch.object(ui.hubplat, "is_mac", lambda: True), \
                mock.patch.object(ui.shutil, "which", lambda c: "/usr/bin/git" if c == "git" else None), \
                mock.patch.object(ui, "_safe_mac_git", lambda p: False):
            self.assertFalse(ui._git_cli_available())
        src = (ROOT / "ui.py").read_text(encoding="utf-8")
        self.assertIn('"backup_git_missing": not _git_cli_available()', src)


if __name__ == "__main__":
    unittest.main()
