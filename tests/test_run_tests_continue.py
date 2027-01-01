"""#411 run_tests.sh：单元测试失败后仍跑完前端单测和前后核对，最后以失败退出。"""
import os
import shutil
import stat
import subprocess
import sys
import unittest
from pathlib import Path

import util

ROOT = util.ROOT


class RunTestsContinueTest(unittest.TestCase):
    def setUp(self):
        self.tmp, _ = util.isolated_env()
        self.addCleanup(util.safe_rmtree, self.tmp)
        self.work = self.tmp / "repo"
        (self.work / "tests" / "web").mkdir(parents=True)
        shutil.copy2(ROOT / "run_tests.sh", self.work / "run_tests.sh")
        (self.work / "run_tests.sh").chmod(0o755)
        for name in ("tmpbase.py", "snapshot_dir.py"):
            (self.work / "tests" / name).write_text("# fake\n", encoding="utf-8")
        for name in ("test_pure.js", "test_scroll145.js", "test_i18n.js"):
            (self.work / "tests" / "web" / name).write_text("// fake\n", encoding="utf-8")
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.log = self.tmp / "calls.log"
        py = self.bin / "python3"
        py.write_text(
            "#!/bin/sh\n"
            "printf 'py %s\\n' \"$*\" >> " + str(self.log) + "\n"
            "if [ \"$1\" = \"tests/tmpbase.py\" ]; then printf '%s\\n' \"$TEST_BASE_OUT\"; exit 0; fi\n"
            "if [ \"$1\" = \"-m\" ] && [ \"$2\" = \"unittest\" ]; then exit 1; fi\n"
            "case \"$*\" in *snapshot_dir.py*) printf 'snap\\n'; exit 0;; esac\n"
            "exit 0\n", encoding="utf-8")
        py.chmod(0o755)
        node = self.bin / "node"
        node.write_text("#!/bin/sh\nprintf 'node %s\\n' \"$*\" >> " + str(self.log) + "\n", encoding="utf-8")
        node.chmod(0o755)

    def test_unit_failure_still_runs_frontend_and_snapshots_then_fails(self):
        base = self.tmp / "base"
        base.mkdir()
        home = self.tmp / "home"
        home.mkdir()
        env = {
            "PATH": f"{self.bin}:/usr/bin:/bin:/usr/sbin:/sbin",
            "HOME": str(home), "TEST_BASE_OUT": str(base), "CALL_LOG": str(self.log),
            "HUB_LANG": "zh",
        }
        r = subprocess.run(["/bin/sh", str(self.work / "run_tests.sh")],
                           env=env, capture_output=True, text=True, timeout=30)
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        lines = self.log.read_text(encoding="utf-8").splitlines()
        unit = next(i for i, l in enumerate(lines) if "py -m unittest discover" in l)
        nodes = [i for i, l in enumerate(lines) if l.startswith("node ")]
        self.assertEqual([lines[i] for i in nodes],
                         ["node tests/web/test_pure.js", "node tests/web/test_scroll145.js",
                          "node tests/web/test_i18n.js"], lines)
        self.assertLess(unit, nodes[0], "单元测试失败后仍要继续跑前端单测")
        snaps = [i for i, l in enumerate(lines) if "snapshot_dir.py" in l]
        self.assertTrue(any(i < unit for i in snaps), "单元测试前应做快照")
        self.assertTrue(any(i > nodes[-1] for i in snaps), "前端测试后仍要做快照核对")
        self.assertTrue(any(home.joinpath("tmuxhub").name in lines[i] for i in snaps if i > nodes[-1]))


if __name__ == "__main__":
    unittest.main()
