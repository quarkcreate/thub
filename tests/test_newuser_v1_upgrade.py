"""#402 V1：从真实 v2.15.2 标签在隔离目录安装旧版，再用工作树新版升级，确认数据原样保留。"""
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import unittest
from pathlib import Path

import util

ROOT = util.ROOT


class V1UpgradeFromTagTest(unittest.TestCase):
    def setUp(self):
        self.tmp, _ = util.isolated_env()
        self.addCleanup(util.safe_rmtree, self.tmp)
        self.oldsrc = self.tmp / "oldsrc"
        self.oldsrc.mkdir()
        r = subprocess.run(["git", "-C", str(ROOT), "archive", "--format=tar", "v2.15.2"],
                           capture_output=True, timeout=30)
        if r.returncode != 0:
            self.skipTest("缺少 git 标签 v2.15.2")
        with tarfile.open(fileobj=io.BytesIO(r.stdout)) as tf:
            tf.extractall(self.oldsrc)
        self.sysbin = self.tmp / "sysbin"
        self.sysbin.mkdir()
        (self.sysbin / "python3").symlink_to(sys.executable)
        tmux = self.sysbin / "tmux"
        tmux.write_text("#!/bin/sh\necho 'tmux 3.4'\n", encoding="utf-8")
        tmux.chmod(0o755)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.root = self.tmp / "root"
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("HUB_", "AGENTHUB_", "TMUXHUB_"))}
        self.env.update({
            "HOME": str(self.home), "PATH": f"{self.sysbin}:/usr/bin:/bin:/usr/sbin:/sbin",
            "HUB_BACKUP_DIR": str(self.tmp / "bak"), "HUB_TMP_DIR": str(self.tmp / "tmp"),
            "HUB_NO_AUTOUP": "1", "HUB_TMUX_SOCKET": f"v1-{os.getpid()}",
            "HUB_NOTIFY": "0", "HUB_LANG": "zh", "LANG": "zh_CN.UTF-8",
        })

    def run_install(self, src):
        r = subprocess.run(
            ["sh", str(Path(src) / "install.sh"), "--root", str(self.root),
             "--launchd-dir", str(self.tmp / "la"), "--no-register", "--skip-open", "--no-apps",
             "--bin-dir", str(self.tmp / "bin")],
            env=self.env, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout + r.stderr

    def test_real_v2152_install_then_new_upgrade_preserves_projects_config_agents(self):
        self.run_install(self.oldsrc)
        project_dir = self.root / "projects" / "hq"
        (project_dir / "state").mkdir(parents=True, exist_ok=True)
        projects = {"projects": {
            "hq": {"name": "hq", "title": "保留的项目", "goal": "旧目标",
                   "dir": str(project_dir), "session": "hub-hq",
                   "created": "2026-01-02 03:04:05", "status": "active"},
            "keepme": {"name": "keepme", "title": "另一个项目", "goal": "别动",
                       "dir": str(self.tmp / "keepme-dir"), "session": "hub-keepme",
                       "created": "2026-01-03 04:05:06", "status": "active"},
        }}
        (self.root / "projects.json").write_text(json.dumps(projects, ensure_ascii=False, indent=2), encoding="utf-8")
        cfg = json.loads((self.root / "config.json").read_text(encoding="utf-8"))
        cfg.update({"lang": "zh", "backup_dir": str(self.tmp / "bak"), "tmp_dir": str(self.tmp / "tmp"),
                    "notify": False, "approve_rules": {"allow_prefixes": ["ls"], "deny_prefixes": ["rm -rf"]}})
        (self.root / "config.json").write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        agents = {"boss": "boss", "agents": {
            "boss": {"kind": "claude", "provider": "claude", "model": "opus",
                     "role": "大总管", "session_id": "11111111-2222-3333-4444-555555555555",
                     "cwd": str(project_dir), "stopped": True},
            "worker": {"kind": "shell", "provider": "claude", "model": "",
                       "session_id": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
                       "cwd": str(self.tmp / "work")},
        }}
        (project_dir / "agents.json").write_text(json.dumps(agents, ensure_ascii=False, indent=2), encoding="utf-8")
        (project_dir / "state" / "keep.dat").write_text("keep-data", encoding="utf-8")
        snap = {rel: (self.root / rel).read_bytes() for rel in (
            "projects.json", "config.json", "projects/hq/agents.json",
            "projects/hq/state/keep.dat")}
        old_version = (self.root / "VERSION").read_text(encoding="utf-8").strip()

        self.run_install(ROOT)
        for rel, want in snap.items():
            self.assertEqual((self.root / rel).read_bytes(), want, f"升级不得改动 {rel}")
        new_version = (self.root / "VERSION").read_text(encoding="utf-8").strip()
        self.assertEqual(new_version, (ROOT / "VERSION").read_text(encoding="utf-8").strip())
        if new_version != old_version:
            self.assertNotEqual((self.root / "hub").read_text(encoding="utf-8")[:80],
                                (self.oldsrc / "hub").read_text(encoding="utf-8")[:80])


if __name__ == "__main__":
    unittest.main()
