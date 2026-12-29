"""测试临时根只在这里决定：util.py、run_tests.sh、browser/_test_env.js 都用它。直接运行会打印路径。

HUB_TEST_BASE > 存在的 /Volumes/mini-data/agenthub-tmp > /tmp/agenthub-tmp（只给不是 Mac 的机器）。
测试会删这个目录里面的东西，所以太大的目录（/、家目录、它们的上级、装着真实备份的目录、仓库自己）一律拒绝。
"""
import os
import pwd
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
MAC_BASE = Path("/Volumes/mini-data/agenthub-tmp")
OTHER_BASE = Path("/tmp/agenthub-tmp")
REAL_BACKUP = Path("/Volumes/mini-data/backup")


def check(base):
    p = Path(base).expanduser().resolve()
    home = Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()  # 不看 $HOME：有的测试会把它换成临时目录
    system = {Path(x).resolve() for x in ("/tmp", "/var/tmp", "/var/folders")}  # Mac 上 /tmp 其实是 /private/tmp
    if len(p.parts) < 3 or p in system or p == REPO or REPO in p.parents:
        raise SystemExit(f"测试临时根不能用这个目录：{p}")
    for keep in (home, home / "tmuxhub", home / "agenthub", REAL_BACKUP):
        if p == keep or p in keep.parents or (keep != home and keep in p.parents):
            raise SystemExit(f"测试临时根不能用这个目录（里面有真实数据）：{p}")
    return p


def choose(env=None, mac=None, mac_base=None, other_base=None):
    env = os.environ.get("HUB_TEST_BASE") if env is None else env
    mac = sys.platform == "darwin" if mac is None else mac
    mac_base = Path(mac_base or MAC_BASE)
    if str(env or "").strip():
        return check(str(env).strip())
    if mac_base.is_dir():
        return check(mac_base)
    if mac:
        raise SystemExit(f"测试临时区 {mac_base} 不存在；请用环境变量 HUB_TEST_BASE 指定一个目录（Mac 上不自动用 /tmp）")
    return check(other_base or OTHER_BASE)


if __name__ == "__main__":
    print(choose())
