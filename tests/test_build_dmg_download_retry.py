"""#408 build_dmg fetch_verified：curl 断流(--retry-all-errors)重试前清半截文件，校验失败重试，最终失败报错退出。"""
import hashlib
import os
import stat
import subprocess
import unittest
from pathlib import Path

import util

ROOT = util.ROOT
SCRIPT = ROOT / "desktop" / "build_dmg.sh"


def extract_fetch_verified(text):
    start = text.index("fetch_verified() {")
    end = text.index("\n}\n", start) + 3
    return text[start:end]


class BuildDmgFetchRetryTest(unittest.TestCase):
    def setUp(self):
        self.tmp, _ = util.isolated_env()
        self.addCleanup(util.safe_rmtree, self.tmp)
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.log = self.tmp / "curl.log"
        self.count = self.tmp / "count.txt"
        self.dest = self.tmp / "src.tar.gz"
        script = (
            "#!/bin/sh\n"
            "out=\"\"; prev=\"\"\n"
            "for a in \"$@\"; do\n"
            "  if [ \"$prev\" = \"-o\" ]; then out=\"$a\"; fi\n"
            "  prev=\"$a\"\n"
            "done\n"
            "printf '%s\\n' \"$*\" >> \"$CALL_LOG\"\n"
            "if [ -e \"$out\" ]; then echo EXISTS >> \"$CALL_LOG\"; else echo ABSENT >> \"$CALL_LOG\"; fi\n"
            "n=0; [ -f \"$COUNT_FILE\" ] && n=$(cat \"$COUNT_FILE\")\n"
            "n=$((n+1)); printf '%s' \"$n\" > \"$COUNT_FILE\"\n"
            "case \"$CURL_MODE\" in\n"
            "  flaky)\n"
            "    if [ \"$n\" -eq 1 ]; then printf 'partial-data' > \"$out\"; exit 18; fi\n"
            "    printf '%s' \"$GOOD_CONTENT\" > \"$out\"; exit 0;;\n"
            "  always_fail)\n"
            "    printf 'partial-%s' \"$n\" > \"$out\"; exit 18;;\n"
            "  bad_checksum)\n"
            "    printf 'wrong-content' > \"$out\"; exit 0;;\n"
            "esac\n"
        )
        curl = self.bin / "curl"
        curl.write_text(script, encoding="utf-8")
        curl.chmod(0o755)

    def run_fetch(self, mode, content, sha=None):
        func = extract_fetch_verified(SCRIPT.read_text(encoding="utf-8"))
        harness = self.tmp / "harness.sh"
        harness.write_text("set -euo pipefail\n" + func + "\n"
                           'fetch_verified "https://example.invalid/file" "$FAKE_SHA" "$FAKE_DEST"\n',
                           encoding="utf-8")
        digest = sha if sha is not None else hashlib.sha256(content.encode()).hexdigest()
        env = dict(os.environ)
        env.update({
            "PATH": f"{self.bin}:/usr/bin:/bin:/usr/sbin:/sbin",
            "CALL_LOG": str(self.log), "COUNT_FILE": str(self.count), "CURL_MODE": mode,
            "GOOD_CONTENT": content, "FAKE_SHA": digest, "FAKE_DEST": str(self.dest),
            "THUB_DOWNLOAD_ATTEMPTS": "3", "THUB_DOWNLOAD_RETRY_DELAY": "0",
        })
        return subprocess.run(["/bin/bash", str(harness)], env=env, capture_output=True, text=True, timeout=30)

    def test_curl_fails_then_succeeds_clears_partial_file_and_verifies(self):
        content = "good tarball content"
        r = self.run_fetch("flaky", content)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.dest.read_text(encoding="utf-8"), content)
        self.assertEqual(self.count.read_text(encoding="utf-8"), "2")
        log = self.log.read_text(encoding="utf-8")
        self.assertIn("--retry-all-errors", log)
        self.assertNotIn("EXISTS", log, "每次重试前必须清掉半截文件")
        self.assertEqual(log.count("ABSENT"), 2)

    def test_curl_always_fails_retries_then_errors_without_dest(self):
        r = self.run_fetch("always_fail", "good")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("failed to download or verify", r.stdout + r.stderr)
        self.assertEqual(self.count.read_text(encoding="utf-8"), "3")
        self.assertFalse(self.dest.exists())
        self.assertNotIn("EXISTS", self.log.read_text(encoding="utf-8"))

    def test_checksum_mismatch_retries_and_fails(self):
        r = self.run_fetch("bad_checksum", "good", sha="0" * 64)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("failed to download or verify", r.stdout + r.stderr)
        self.assertEqual(self.count.read_text(encoding="utf-8"), "3")
        self.assertFalse(self.dest.exists())

    def test_all_desktop_downloads_use_fetch_verified(self):
        sh = SCRIPT.read_text(encoding="utf-8")
        self.assertEqual(sh.count("curl "), 1, "所有下载必须走 fetch_verified")
        self.assertIn("--retry-all-errors", sh)
        self.assertIn("fetch_verified \"$LIBEVENT_SOURCE_URL\"", sh)
        self.assertIn("fetch_verified \"$TMUX_SOURCE_URL\"", sh)
        self.assertIn("fetch_verified \"$PYTHON_SOURCE_URL\"", sh)
        self.assertIn("rm -f \"$dest\"", extract_fetch_verified(sh))


if __name__ == "__main__":
    unittest.main()
