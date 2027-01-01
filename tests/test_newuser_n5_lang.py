"""#387 N5：英文系统全新安装显示英文（config.lang=en、plist LANG=en_US.UTF-8），中文系统保持中文。"""
import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

import util

ROOT = util.ROOT


class N5LanguageTest(unittest.TestCase):
    def test_install_writes_system_language_to_config_and_plist(self):
        for lang, want_cfg, want_plist in (("en_US.UTF-8", "en", "en_US.UTF-8"),
                                           ("zh_CN.UTF-8", "zh", "zh_CN.UTF-8")):
            tmp, _ = util.isolated_env()
            self.addCleanup(util.safe_rmtree, tmp)
            src = tmp / "src"
            shutil.copytree(ROOT, src, ignore=shutil.ignore_patterns(
                ".git", "tests", "desktop", "__pycache__", "*.pyc"))
            sysbin = tmp / "sysbin"
            sysbin.mkdir()
            (sysbin / "python3").symlink_to(sys.executable)
            tmux = sysbin / "tmux"
            tmux.write_text("#!/bin/sh\necho 'tmux 3.4'\n", encoding="utf-8")
            tmux.chmod(0o755)
            home = tmp / "home"
            home.mkdir()
            root = tmp / "root"
            env = {k: v for k, v in os.environ.items()
                   if not k.startswith(("HUB_", "AGENTHUB_", "TMUXHUB_"))}
            env.update({
                "HOME": str(home), "PATH": f"{sysbin}:/usr/bin:/bin:/usr/sbin:/sbin",
                "HUB_BACKUP_DIR": str(tmp / "bak"), "HUB_TMP_DIR": str(tmp / "tmp"),
                "HUB_NO_AUTOUP": "1", "HUB_TMUX_SOCKET": f"n5-{want_cfg}-{os.getpid()}",
                "HUB_NOTIFY": "0", "LANG": lang,
            })
            r = subprocess.run(
                ["sh", str(src / "install.sh"), "--root", str(root),
                 "--launchd-dir", str(tmp / "la"), "--no-register", "--skip-open", "--no-apps",
                 "--bin-dir", str(tmp / "bin")],
                env=env, capture_output=True, text=True, timeout=120)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(json.loads((root / "config.json").read_text(encoding="utf-8"))["lang"],
                             want_cfg, lang)
            if util.IS_DARWIN:
                import plistlib
                for n in ("local.tmuxhub.plist", "local.tmuxhub-ui.plist", "local.tmuxhub-deliverd.plist"):
                    d = plistlib.loads((tmp / "la" / n).read_text(encoding="utf-8").encode())
                    self.assertEqual(d["EnvironmentVariables"]["LANG"], want_plist, n)


if __name__ == "__main__":
    unittest.main()
