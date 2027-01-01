#!/bin/sh
# tmuxhub 安装脚本：复制代码到安装目录、链接 hub、渲染并注册后台服务。
# Mac 用 launchd；Linux 有 systemd --user 时写 user unit，没有时用 nohup + PID 文件。
# 不删除/不改动旧目录；只复制代码，不覆盖已有项目数据与 config。
set -eu

UNAME_S=$(uname -s 2>/dev/null || echo Darwin)
IS_LINUX=0
case "$UNAME_S" in
  Linux*) IS_LINUX=1;;
esac
CAPTURE_PATH="${PATH:-/usr/bin:/bin}"
CAPTURE_SHELL="${SHELL:-/bin/sh}"

SRC=$(cd "$(dirname "$0")" && pwd)
# App 自带 tmux（Contents/Resources/runtime 的旁边 ../bin/tmux）；没有系统 tmux 时安装后仍能用
BUNDLED_TMUX=""
BUNDLED_LIB=""
for _cand in "$SRC/../bin/tmux" "$SRC/bin/tmux"; do
  if [ -f "$_cand" ] && [ -x "$_cand" ]; then
    BUNDLED_TMUX="$_cand"
    _ldir="$(dirname "$_cand")/../lib"
    if [ -d "$_ldir" ]; then BUNDLED_LIB="$_ldir"; fi
    break
  fi
done
# App 自带 Python（Contents/Resources/python），无需开发工具；安装时复制进安装根
BUNDLED_PYTHON=""
BUNDLED_PYTHON_DIR=""
BUNDLED_PYTHON_DIRNAME=""
BUNDLED_PYTHON_VERSION=""
for _pyp in "$SRC/../python/bin/python3" "$SRC/python/bin/python3"; do
  if [ -f "$_pyp" ] && [ -x "$_pyp" ]; then
    BUNDLED_PYTHON="$_pyp"
    BUNDLED_PYTHON_DIR=$(cd "$(dirname "$_pyp")/.." 2>/dev/null && pwd -P || dirname "$_pyp")
    _pver=$("$_pyp" --version 2>&1 | head -n 1 || true)
    _pver=$(printf '%s\n' "$_pver" | sed -n 's/.*Python \([0-9][0-9A-Za-z._-]*\).*/\1/p' | head -n 1)
    case "$_pver" in ''|*[!0-9A-Za-z._-]*) _pver="" ;; esac
    BUNDLED_PYTHON_VERSION="${_pver:-bundled}"
    break
  fi
done
# 安装目录规则和 hubroot.py 一致：TMUXHUB_ROOT，其次旧名字 AGENTHUB_ROOT；都没设时沿用已装好的老目录 ~/agenthub。
# “装过”看里面有没有安装数据：在家目录 git clone 也会多出一个 ~/tmuxhub，那只是源码。
is_install() { [ -f "$1/projects.json" ] || [ -f "$1/config.json" ] || [ -f "$1/agents.json" ]; }
default_root() {
  if is_install "$HOME/agenthub" && ! is_install "$HOME/tmuxhub"; then printf '%s' "$HOME/agenthub"
  else printf '%s' "$HOME/tmuxhub"; fi
}
real_dir() { (cd "$1" 2>/dev/null && pwd -P) || printf '%s' "$1"; }
# 语言和 hubi18n.py、hubconfig.py 一致：HUB_LANG，其次设置里选过的；老安装没有这一项，沿用中文；其余看系统语言。
pick_lang() {
  case "${HUB_LANG:-}" in zh|en) printf '%s' "$HUB_LANG"; return 0;; esac
  if [ -f "$ROOT/config.json" ] && grep -q '"lang"[[:space:]]*:' "$ROOT/config.json" 2>/dev/null; then
    _l=$(sed -n 's/.*"lang": *"\([a-z]*\)".*/\1/p' "$ROOT/config.json" 2>/dev/null | head -n 1)
    case "$_l" in zh|en) printf '%s' "$_l"; return 0;; esac
  elif is_install "$ROOT"; then printf 'zh'; return 0
  fi
  _l=""
  for _v in "${LC_ALL:-}" "${LC_MESSAGES:-}" "${LANG:-}"; do
    case "$_v" in ''|C|C.*|POSIX|POSIX.*) ;; *) _l="$_v"; break;; esac
  done
  if [ -z "$_l" ] && [ -x /usr/bin/defaults ]; then
    _l=$(/usr/bin/defaults read -g AppleLanguages 2>/dev/null | tr -d ' "(),' | grep -v '^$' | head -n 1 || true)
  fi
  case "$_l" in zh*|ZH*|Zh*) printf 'zh';; *) printf 'en';; esac
}
# 每句话带中英两份：m "中文" "英文"
m() { if [ "$L" = en ]; then printf '%s' "$2"; else printf '%s' "$1"; fi; }
say() { if [ "$L" = en ] && [ $# -ge 2 ]; then printf '%s\n' "$2"; else printf '%s\n' "$1"; fi; }
warn() { printf '%s%s\n' "$(m '提示：' 'Note: ')" "$(m "$1" "${2:-$1}")" >&2; }
step() { if [ "${HUB_INSTALL_PROGRESS:-0}" = 1 ]; then printf '[thub-step] %s\n' "$1"; fi; }
FAIL_REASON_SHOWN=0
die() { FAIL_REASON_SHOWN=1; printf '%s%s\n' "$(m '错误：' 'Error: ')" "$(m "$1" "${2:-$1}")" >&2; exit 1; }
if [ -n "${TMUXHUB_ROOT:-}" ] && [ -n "${AGENTHUB_ROOT:-}" ] && [ "$(real_dir "$TMUXHUB_ROOT")" != "$(real_dir "$AGENTHUB_ROOT")" ]; then
  ROOT="$TMUXHUB_ROOT"; L=$(pick_lang)
  die "环境变量 TMUXHUB_ROOT（${TMUXHUB_ROOT}）和 AGENTHUB_ROOT（${AGENTHUB_ROOT}）指向不同目录，没有安装。请只留一个。" \
    "TMUXHUB_ROOT (${TMUXHUB_ROOT}) and AGENTHUB_ROOT (${AGENTHUB_ROOT}) point to different directories. Nothing was installed; keep only one of them."
fi
ROOT="${TMUXHUB_ROOT:-${AGENTHUB_ROOT:-$(default_root)}}"
L=$(pick_lang)
BIN_DIR="${HOME}/.local/bin"
BIN_DIR_SET=0
if [ "$IS_LINUX" = 1 ]; then
  LA_DIR=""
else
  LA_DIR="${HOME}/Library/LaunchAgents"
fi
LA_DIR_SET=0
RENDER=1
REGISTER=1
SKIP_OPEN=0
APPS=auto
HOME_MISMATCH=0
NO_BACKEND=0
SYSTEMD_REG_FAILED=0
DISABLE_FAILED_UNITS=""
MIGRATE_FROM=""
MIGRATE_NAME=""

usage() {
  if [ "$IS_LINUX" = 1 ]; then
    if [ "$L" = en ]; then
      cat <<'EOF'
Usage: sh install.sh [options]
  --root <dir>             install into this directory (default ~/tmuxhub; an existing ~/agenthub install stays where it is)
  --bin-dir <dir>          link hub here (default ~/.local/bin)
  --launchd-dir <dir>      where to write the systemd units (default ~/.config/systemd/user)
  --systemd-dir <dir>      same as --launchd-dir
  --no-launchd             install the code only; do not write or register background services
  --no-register            write the unit files, but do not run systemctl
  --migrate-legacy <old HUB_HOME> <project>   after installing, copy old data into a project (session_id is kept)
  --skip-open              do not open the panel automatically
  -h, --help               show this help
EOF
    else
      cat <<EOF
用法: sh install.sh [选项]
  --root <目录>            安装到该目录（默认 ~/tmuxhub；装过 ~/agenthub 的沿用原处）
  --bin-dir <目录>         把 hub 链接到这里（默认 ~/.local/bin）
  --launchd-dir <目录>     systemd unit 输出目录（默认 ~/.config/systemd/user）
  --systemd-dir <目录>     --launchd-dir 的别名
  --no-launchd             只安装代码，不写/不注册后台服务（切换预演用）
  --no-register            写 unit 文件，但不执行 systemctl
  --migrate-legacy <旧HUB_HOME> <项目名>   安装后复制旧数据为一个项目（保留 session_id）
  --skip-open              不自动打开面板
  -h, --help               显示帮助
EOF
    fi
  else
    if [ "$L" = en ]; then
      cat <<'EOF'
Usage: sh install.sh [options]
  --root <dir>             install into this directory (default ~/tmuxhub; an existing ~/agenthub install stays where it is)
  --bin-dir <dir>          link hub here (default ~/.local/bin)
  --launchd-dir <dir>      where to write the plist files (default ~/Library/LaunchAgents)
  --no-launchd             install the code only; do not write or register launchd services
  --no-register            write the plist files, but do not run launchctl
  --migrate-legacy <old HUB_HOME> <project>   after installing, copy old data into a project (session_id is kept)
  --skip-open              do not open the panel automatically
  -h, --help               show this help
EOF
    else
      cat <<EOF
用法: sh install.sh [选项]
  --root <目录>            安装到该目录（默认 ~/tmuxhub；装过 ~/agenthub 的沿用原处）
  --bin-dir <目录>         把 hub 链接到这里（默认 ~/.local/bin）
  --launchd-dir <目录>     plist 输出目录（默认 ~/Library/LaunchAgents）
  --no-launchd             只安装代码，不写/不注册 launchd（切换预演用）
  --no-register            渲染 plist 但不执行 launchctl
  --migrate-legacy <旧HUB_HOME> <项目名>   安装后复制旧数据为一个项目（保留 session_id）
  --skip-open              不自动打开面板
  -h, --help               显示帮助
EOF
    fi
  fi
}

while [ $# -gt 0 ]; do
  case "$1" in
    --root) ROOT="$2"; shift 2;;
    --bin-dir) BIN_DIR="$2"; BIN_DIR_SET=1; shift 2;;
    --launchd-dir) LA_DIR="$2"; LA_DIR_SET=1; shift 2;;
    --systemd-dir)
      if [ "$IS_LINUX" = 1 ]; then LA_DIR="$2"; LA_DIR_SET=1; shift 2
      else say "未知参数：$1" "Unknown option: $1" >&2; usage; exit 2
      fi;;
    --no-launchd) RENDER=0; REGISTER=0; SKIP_OPEN=1; shift;;
    --no-register) REGISTER=0; shift;;
    --migrate-legacy) MIGRATE_FROM="$2"; MIGRATE_NAME="$3"; shift 3;;
    --skip-open) SKIP_OPEN=1; shift;;
    --apps-only) APPS=only; shift;;
    --no-apps) APPS=no; shift;;
    -h|--help) usage; exit 0;;
    *) say "未知参数：$1" "Unknown option: $1" >&2; usage; exit 2;;
  esac
done

L=$(pick_lang)  # --root 可能换了目录，按那份安装的设置再认一次

# macOS：在 ~/Applications 生成“TmuxHub”（打开面板）和“重启 TmuxHub”（重启面板和投递器）两个小应用。
# Launchpad / Spotlight 能搜到；不碰 tmux 和会话。
make_apps() {
  [ "$UNAME_S" = Darwin ] || return 0
  command -v osacompile >/dev/null 2>&1 || { say "提示：没有 osacompile，跳过生成应用" "Note: osacompile not found; skipping app creation"; return 0; }
  _svc="${SVC:-tmuxhub}"
  if [ -z "${SVC:-}" ] && [ -f "$LA_DIR/local.agenthub-ui.plist" ] && [ ! -f "$LA_DIR/local.tmuxhub-ui.plist" ]; then
    _svc=agenthub
  fi
  APP_DIR="${HUB_APPS_DIR:-$HOME/Applications}"
  mkdir -p "$APP_DIR" || return 0
  _as=$(mktemp "${TMPDIR:-/tmp}/tmuxhub-app-XXXXXX") || return 0
  cat > "$_as" <<EOF
on run
  set hubRoot to "$ROOT"
  set sh to "export PATH=/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin; launchctl kickstart gui/\$(id -u)/local.$_svc-ui >/dev/null 2>&1; sleep 1; env -u HUB_HOME -u HUB_PROJECT TMUXHUB_ROOT=" & quoted form of hubRoot & " AGENTHUB_ROOT=" & quoted form of hubRoot & " " & quoted form of (hubRoot & "/hub") & " web >/dev/null 2>&1"
  try
    do shell script sh
  on error errMsg
    display dialog "打开 TmuxHub 失败：" & errMsg buttons {"好"} default button 1 with icon caution
  end try
end run
EOF
  rm -rf "$APP_DIR/TmuxHub.app"
  osacompile -o "$APP_DIR/TmuxHub.app" "$_as" >/dev/null 2>&1 || say "提示：生成 TmuxHub.app 失败" "Note: could not create TmuxHub.app"
  cat > "$_as" <<EOF
on run
  set hubRoot to "$ROOT"
  set sh to "export PATH=/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin; U=\$(id -u); launchctl kickstart -k gui/\$U/local.$_svc-ui >/dev/null 2>&1; launchctl kickstart -k gui/\$U/local.$_svc-deliverd >/dev/null 2>&1; sleep 2; env -u HUB_HOME -u HUB_PROJECT TMUXHUB_ROOT=" & quoted form of hubRoot & " AGENTHUB_ROOT=" & quoted form of hubRoot & " " & quoted form of (hubRoot & "/hub") & " web >/dev/null 2>&1"
  try
    do shell script sh
    display notification "面板和投递器已重启，会话不受影响" with title "TmuxHub"
  on error errMsg
    display dialog "重启 TmuxHub 失败：" & errMsg buttons {"好"} default button 1 with icon caution
  end try
end run
EOF
  rm -rf "$APP_DIR/重启 TmuxHub.app"
  osacompile -o "$APP_DIR/重启 TmuxHub.app" "$_as" >/dev/null 2>&1 || say "提示：生成 重启 TmuxHub.app 失败" "Note: could not create the restart app"
  rm -f "$_as"
  say "已生成应用：$APP_DIR/TmuxHub.app 和 重启 TmuxHub.app（Launchpad / Spotlight 可搜）" \
    "Created apps: $APP_DIR/TmuxHub.app and the restart app (searchable in Launchpad / Spotlight)"
}
if [ "$APPS" = only ]; then
  make_apps
  exit 0
fi
# plist 模板是 XML：先做 XML 转义（& < >），再做 sed 替换串转义（\ & |），路径含 & 或 | 也不会渲染坏
xml_escape() { printf '%s' "$1" | sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g'; }
sed_escape() { printf '%s' "$1" | sed -e 's/[\\&|]/\\&/g'; }
linux_pkg_cmd() {
  if command -v apt-get >/dev/null 2>&1; then
    printf 'sudo apt-get install -y %s' "$1"
  elif command -v apt >/dev/null 2>&1; then
    printf 'sudo apt install -y %s' "$1"
  elif command -v dnf >/dev/null 2>&1; then
    printf 'sudo dnf install -y %s' "$1"
  else
    printf '%s %s' "$(m "用系统包管理器安装" "use your system's package manager to install")" "$1"
  fi
}
# systemd unit 里的值：含空白、引号、反斜杠、$、%、; 等字符时加双引号并转义。
# Environment 不展开 $，ExecStart 会把 $ 当变量展开，所以 ExecStart 里 $ 要写成 $$。
unit_escape_common() {
  printf '%s' "$1" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g' -e 's/%/%%/g'
}
unit_env_value() {
  case "$1" in
    *[!A-Za-z0-9_./:@+,-]*) printf '"%s"' "$(unit_escape_common "$1")";;
    *) printf '%s' "$(unit_escape_common "$1")";;
  esac
}
unit_exec_value() {
  v=$(unit_escape_common "$1" | sed -e 's/[$]/$$/g')
  case "$1" in
    *[!A-Za-z0-9_./:@+,-]*) printf '"%s"' "$v";;
    *) printf '%s' "$v";;
  esac
}
read_unit_root() {
  "$PY" -c 'import shlex, sys
try:
    f = open(sys.argv[1], encoding="utf-8", errors="replace")
except OSError:
    raise SystemExit(0)
for line in f:
    line = line.strip()
    if not line.startswith("Environment="):
        continue
    try:
        parts = shlex.split(line[len("Environment="):])
    except ValueError:
        parts = line[len("Environment="):].split()
    for p in parts:
        p = p.replace("%%", "%")
        if p.startswith(("TMUXHUB_ROOT=", "AGENTHUB_ROOT=")):
            print(p.split("=", 1)[1])
            raise SystemExit(0)' "$1" 2>/dev/null || true
}
read_plist_root() {
  "$PY" -c 'import plistlib, sys
with open(sys.argv[1], "rb") as f:
    env = plistlib.load(f).get("EnvironmentVariables") or {}
print(env.get("TMUXHUB_ROOT") or env.get("AGENTHUB_ROOT") or "")' "$1" 2>/dev/null || true
}
login_user_name() {
  if [ -n "${USER:-}" ]; then printf '%s' "$USER"
  elif [ -n "${LOGNAME:-}" ]; then printf '%s' "$LOGNAME"
  else id -un 2>/dev/null || true
  fi
}
linger_enabled() {
  command -v loginctl >/dev/null 2>&1 || return 1
  u=$(login_user_name)
  [ -n "$u" ] || return 1
  out=$(loginctl show-user "$u" -p Linger 2>/dev/null) || return 1
  case "$out" in
    yes|y|1|true|Linger=yes) return 0;;
    *) return 1;;
  esac
}
print_linger_hint() {
  u=$(login_user_name)
  say "提示：没有开启 linger；不开启时登出后会话会停、开机不自启（要等用户登录后服务才起）。" \
    "Note: linger is off. Without it, sessions stop when you log out, and services start only after you log in, not at boot."
  say "  要开启请自己运行：loginctl enable-linger ${u}" \
    "  To turn it on, run this yourself: loginctl enable-linger ${u}"
}
extract_version() {
  printf '%s\n' "$1" | sed -n 's/^[^0-9]*\([0-9][0-9]*\.[0-9][0-9]*\(\.[0-9][0-9]*\)\{0,1\}\).*/\1/p' | head -n 1
}
version_ge() {
  awk -v ver="$1" -v min="$2" 'BEGIN {
    split(min, m, "."); split(ver, v, ".");
    vm = v[1] + 0; vn = v[2] + 0; mm = m[1] + 0; mn = m[2] + 0;
    exit !(vm > mm || (vm == mm && vn >= mn));
  }'
}
# 服务的 PATH：保留安装时的 PATH，并补上 ~/.local/bin 和 --bin-dir（去重）
SERVICE_PATH="$CAPTURE_PATH"
add_service_path() {
  d="$1"
  [ -n "$d" ] || return 0
  case ":$SERVICE_PATH:" in
    *":$d:"*) return 0;;
  esac
  if [ -n "$SERVICE_PATH" ]; then SERVICE_PATH="$d:$SERVICE_PATH"; else SERVICE_PATH="$d"; fi
}
append_service_path() {
  d="$1"
  [ -n "$d" ] || return 0
  case ":$SERVICE_PATH:" in
    *":$d:"*) return 0;;
  esac
  if [ -n "$SERVICE_PATH" ]; then SERVICE_PATH="$SERVICE_PATH:$d"; else SERVICE_PATH="$d"; fi
}
add_service_path "$HOME/.local/bin"
add_service_path "$BIN_DIR"

# ---- 解释器：优先用 App 自带 Python（不弹开发工具安装框），其次可用 python3 ----
PY=""
if [ -n "$BUNDLED_PYTHON" ]; then
  PY="$BUNDLED_PYTHON"
else
  _sys_py=$(command -v python3 2>/dev/null || true)
  if [ -n "$_sys_py" ]; then
    if [ "$IS_LINUX" = 1 ] || [ "$_sys_py" != "/usr/bin/python3" ]; then
      PY="$_sys_py"
    elif [ -x /usr/bin/xcode-select ] && /usr/bin/xcode-select -p >/dev/null 2>&1; then
      PY="$_sys_py"
    fi
  fi
fi

# ---- 依赖 ----
missing=0
for c in tmux python3; do
  if [ "$c" = python3 ] && [ -n "$PY" ]; then
    continue
  fi
  if ! command -v "$c" >/dev/null 2>&1; then
    if [ "$c" = tmux ] && [ -n "$BUNDLED_TMUX" ]; then
      continue
    fi
    if [ "$IS_LINUX" = 1 ]; then
      say "缺少 ${c}（安装：$(linux_pkg_cmd "$c")）" \
        "Missing ${c} (install: $(linux_pkg_cmd "$c"))"
    else
      say "缺少 ${c}（安装：brew install ${c}）" \
        "Missing ${c} (install: brew install ${c})"
    fi
    missing=1
  fi
done
[ "$missing" = 0 ] || die "请先安装上面的必需组件" \
  "Install the required components above first"
_git_ok=0
_git_cmd=$(command -v git 2>/dev/null || true)
if [ -n "$_git_cmd" ]; then
  case "$_git_cmd" in
    /usr/bin/git)
      if [ "$IS_LINUX" = 1 ] || { [ -x /usr/bin/xcode-select ] && /usr/bin/xcode-select -p >/dev/null 2>&1; }; then _git_ok=1; fi;;
    *) _git_ok=1;;
  esac
fi
if [ "$_git_ok" = 0 ]; then
  if [ "$IS_LINUX" = 1 ]; then
    say "提示：未找到可用的 git（diff/备份/worktree 功能不可用；推荐：$(linux_pkg_cmd git)）" \
      "Note: no usable git found (diff, backup and worktree will not work; recommended: $(linux_pkg_cmd git))"
  else
    say "提示：未找到可用的 git（diff/备份/worktree 功能不可用；需要安装命令行工具：xcode-select --install，或 brew install git）" \
      "Note: no usable git found (diff, backup and worktree will not work; install it with xcode-select --install or brew install git)"
  fi
fi
command -v claude >/dev/null 2>&1 || say "提示：未找到 claude（可稍后在面板快速接入里安装/登录）" \
  "Note: claude not found (you can install it and sign in later from Quick connect in the panel)"
if [ -z "$PY" ]; then
  if [ "$IS_LINUX" = 1 ]; then
    die "缺少 python3（安装：$(linux_pkg_cmd python3)）" \
      "Missing python3 (install: $(linux_pkg_cmd python3))"
  else
    die "缺少 Python：请重新下载并打开完整的 THub 安装包（内置 Python），或安装 python3 后再运行本脚本。" \
      "Missing Python: download and open the complete THub installer (with bundled Python) again, or install python3 and run this installer again."
  fi
fi
if [ "$IS_LINUX" = 1 ]; then
  PY_VER_OUT=$("$PY" --version 2>&1 | head -n 1 || true)
  PY_VER=$(extract_version "$PY_VER_OUT")
  if [ -n "$PY_VER" ]; then
    if ! version_ge "$PY_VER" "3.10"; then
      die "python3 版本太旧：${PY_VER_OUT}（需要 3.10 或更高）；请升级后再安装" \
        "python3 is too old: ${PY_VER_OUT} (3.10 or later is required). Upgrade it, then install again"
    fi
  else
    say "提示：无法确认 python3 版本（需要 3.10 或更高；当前输出：${PY_VER_OUT}）" \
      "Note: could not check the python3 version (3.10 or later is required; it reported: ${PY_VER_OUT})"
  fi
  TMUX_BIN=$(command -v tmux 2>/dev/null || true)
  [ -n "$TMUX_BIN" ] || TMUX_BIN="$BUNDLED_TMUX"
  TMUX_VER_OUT=""
  if [ -n "$TMUX_BIN" ]; then
    TMUX_VER_OUT=$("$TMUX_BIN" -V 2>&1 | head -n 1 || true)
    TMUX_VER=$(extract_version "$TMUX_VER_OUT")
    if [ -z "$TMUX_VER" ]; then
      TMUX_VER_OUT=$("$TMUX_BIN" --version 2>&1 | head -n 1 || true)
      TMUX_VER=$(extract_version "$TMUX_VER_OUT")
    fi
  else
    TMUX_VER=""
  fi
  if [ -n "$TMUX_BIN" ] && [ -n "$TMUX_VER" ]; then
    if ! version_ge "$TMUX_VER" "3.0"; then
      die "tmux 版本太旧：${TMUX_VER_OUT}（需要 3.0 或更高）；请升级后再安装" \
        "tmux is too old: ${TMUX_VER_OUT} (3.0 or later is required). Upgrade it, then install again"
    fi
  else
    say "提示：无法确认 tmux 版本（需要 3.0 或更高；当前输出：${TMUX_VER_OUT}）" \
      "Note: could not check the tmux version (3.0 or later is required; it reported: ${TMUX_VER_OUT})"
  fi
  # systemd ExecStart 第一个词（可执行文件路径）不允许这些字符；python3 路径有问题直接报错
  case "$PY" in
    *"'"*|*'"'*|*\\*|*'$'*)
      die "python3 路径含 systemd 不支持的特殊字符（单引号/双引号/反斜杠/美元符号）：${PY}；请换一个路径后再安装" \
        "The python3 path contains characters systemd does not support (quotes, backslash or dollar sign): ${PY}. Use a different path, then install again";;
  esac
  NL='
'
  for _v in "$ROOT" "$PY" "$SERVICE_PATH" "$CAPTURE_SHELL"; do
    case "$_v" in
      *"$NL"*) die "安装路径或环境变量里包含换行，无法安全写入 systemd unit" \
        "The install path or an environment variable contains a line break, so it cannot be written safely to a systemd unit";;
    esac
  done
fi

# ---- 目录与安全校验 ----
# 先把写法理顺：~/tmuxhub/、~/./tmuxhub 都是同一个目录，下面要按路径比较
while [ "${ROOT%/}" != "$ROOT" ] && [ "$ROOT" != "/" ]; do ROOT="${ROOT%/}"; done
_name="${ROOT##*/}"
case "$ROOT" in
  */*) _parent="${ROOT%/*}"; _parent="${_parent:-/}";;
  *) _parent=.;;
esac
case "$_name" in
  ''|.|..) : ;;
  *) if [ -d "$_parent" ]; then _parent=$(cd "$_parent" && pwd); ROOT="${_parent%/}/$_name"; fi;;
esac
case "$ROOT" in
  "/"|"$HOME") die "不能安装到 / 或家目录本身：$ROOT" \
    "Cannot install into / or your home directory itself: $ROOT";;
esac
if [ "$(real_dir "$ROOT")" = "$(real_dir "$SRC")" ] && ! is_install "$ROOT"; then
  die "源码就在安装目录里（${ROOT}）。请先把源码目录改名，例如：mv '${ROOT}' '${ROOT}-src'，再进去重新运行安装脚本。" \
    "The source code is in the install directory itself (${ROOT}). Rename the source directory first, for example: mv '${ROOT}' '${ROOT}-src', then run the installer again from there."
fi
ROOT_CREATED=0
if [ ! -e "$ROOT" ]; then ROOT_CREATED=1; fi
TRANSACTION_OPEN=0
TRANSACTION_FINALIZED=0
STAGE=""
BACKUP=""
COMMIT_LIST=""
STAGE_FILES=""
KEEP_BACKUP=0
MV_BIN=""
for _mvp in /bin/mv /usr/bin/mv; do
  if [ -x "$_mvp" ]; then MV_BIN="$_mvp"; break; fi
done
if [ -z "$MV_BIN" ]; then MV_BIN=$(command -v mv 2>/dev/null || true); fi
if [ -z "$MV_BIN" ]; then MV_BIN=mv; fi
FIND_BIN="/usr/bin/find"
if [ ! -x "$FIND_BIN" ]; then FIND_BIN=$(command -v find 2>/dev/null || true); fi
cleanup_temp_install() {
  if [ -n "${STAGE:-}" ] && [ -d "$STAGE" ]; then rm -rf "$STAGE"; fi
  if [ "${KEEP_BACKUP:-0}" = 0 ]; then
    # W5：先删提交清单，再删备份；两步之间断电只会剩备份，下次按“已完成”清掉备份
    if [ -n "${COMMIT_LIST:-}" ]; then rm -f "$COMMIT_LIST"; fi
    if [ "${TRANSACTION_FINALIZED:-0}" = 1 ] && [ "${HUB_INSTALL_FAULT:-}" = cleanup_between ]; then
      kill -9 $$
    fi
    if [ -n "${BACKUP:-}" ] && [ -d "$BACKUP" ]; then rm -rf "$BACKUP"; fi
  fi
  if [ -n "${STAGE_FILES:-}" ]; then rm -f "$STAGE_FILES"; fi
  return 0
}
# 按提交清单和备份目录恢复旧版；每一步都检查结果，任何一步失败返回非 0 且保留备份。
# 清单先写后动文件：A: 表示本次新增（恢复时删除）；R: 表示替换旧文件（有备份就还原，
# 备份里没有说明旧文件还没被搬走或已经还原，一律跳过，绝不误删）。
restore_transaction() {
  if [ "${HUB_INSTALL_FAULT:-}" = restore ] || [ "${HUB_INSTALL_RESTORE_FAULT:-0}" = 1 ]; then return 1; fi
  _had_fail=0
  if [ -n "${COMMIT_LIST:-}" ] && [ -f "$COMMIT_LIST" ]; then
    _r_count=0
    while IFS= read -r _line; do
      [ -n "$_line" ] || continue
      case "$_line" in
        A:*)
          _rel=${_line#A:}
          [ -n "$_rel" ] || continue
          _dst="$ROOT/$_rel"
          if [ -d "$_dst" ] && [ ! -L "$_dst" ]; then
            if ! rm -rf "$_dst" 2>/dev/null; then _had_fail=1; break; fi
          elif ! rm -f "$_dst" 2>/dev/null; then
            _had_fail=1; break
          fi;;
        R:*)
          _rel=${_line#R:}
          [ -n "$_rel" ] || continue
          _dst="$ROOT/$_rel"
          _bak="${BACKUP:-}/$_rel"
          if [ -n "${BACKUP:-}" ] && { [ -e "$_bak" ] || [ -L "$_bak" ]; }; then
            if [ -d "$_dst" ] && [ ! -L "$_dst" ]; then
              if ! rm -rf "$_dst" 2>/dev/null; then _had_fail=1; break; fi
            elif ! rm -f "$_dst" 2>/dev/null; then
              _had_fail=1; break
            fi
            if ! mkdir -p "$(dirname "$_dst")" 2>/dev/null || ! "$MV_BIN" -f "$_bak" "$_dst" 2>/dev/null; then
              _had_fail=1; break
            fi
          fi;;
        *) continue;;
      esac
      _r_count=$((_r_count + 1))
      if [ -n "${HUB_INSTALL_RESTORE_STOP_AFTER:-}" ] && [ "$_r_count" -ge "$HUB_INSTALL_RESTORE_STOP_AFTER" ]; then
        return 1
      fi
    done < "$COMMIT_LIST"
  fi
  [ "$_had_fail" = 0 ]
}
rollback_install() {
  [ "${TRANSACTION_OPEN:-0}" = 1 ] || return 0
  if restore_transaction; then
    TRANSACTION_OPEN=0
    KEEP_BACKUP=0
    cleanup_temp_install
    return 0
  fi
  TRANSACTION_OPEN=0
  KEEP_BACKUP=1
  cleanup_temp_install
  return 1
}
cleanup_install() {
  _rc=$?
  if [ "$_rc" -ne 0 ] && [ "${TRANSACTION_OPEN:-0}" = 1 ] && [ "${TRANSACTION_FINALIZED:-0}" = 0 ]; then
    if ! rollback_install; then
      FAIL_REASON_SHOWN=1
      say "错误：升级失败且自动回滚未完成；旧版备份保留在 ${BACKUP}（提交清单 ${COMMIT_LIST}）。请勿删除，重新运行安装脚本会先恢复旧版，或按清单把备份文件手动移回安装目录。" "Error: installation failed and automatic rollback did not finish. The old-version backup was kept at ${BACKUP} (list: ${COMMIT_LIST}). Do not delete it; rerun the installer to restore it first, or move the backup files back manually." >&2
    fi
  fi
  if [ "$_rc" -ne 0 ] && [ "${FAIL_REASON_SHOWN:-0}" = 0 ]; then
    FAIL_REASON_SHOWN=1
    say "错误：安装失败（退出码 ${_rc}）；请看上面的输出，修好后可重复运行本脚本。" "Error: Installation failed (exit code ${_rc}); see the output above, fix it and run this script again." >&2
  fi
  if [ "$_rc" -ne 0 ] && [ "${ROOT_CREATED:-0}" = 1 ] && [ -n "${ROOT:-}" ] && [ -d "$ROOT" ]; then
    rm -rf "$ROOT"
  fi
  cleanup_temp_install
  return 0
}
trap cleanup_install EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM
# 老安装还在用时不另起一份新的：否则会话和项目看起来像全丢了
if [ "$ROOT" = "$HOME/tmuxhub" ] && ! is_install "$ROOT" && is_install "$HOME/agenthub"; then
  die "已经装在 ${HOME}/agenthub，没有另装一份。请不带 --root 重新运行来升级；想把目录换成新名字，升级后运行 hub migrate-home --dry-run 看步骤。" \
    "Already installed in ${HOME}/agenthub, so a second copy was not installed. Run again without --root to upgrade; to move to the new directory name, upgrade and then run hub migrate-home --dry-run to see the steps."
fi
if ! mkdir -p "$ROOT" 2>/dev/null; then
  die "安装目录不可写或建不起来：${ROOT}。请换一个你有权限的文件夹（可以用 --root 指定），修好后再运行本脚本。" \
    "The install directory is not writable or could not be created: ${ROOT}. Choose a folder you have access to (you can set it with --root), then run this script again."
fi
if [ ! -w "$ROOT" ]; then
  die "安装目录不可写：${ROOT}。请换一个你有权限的文件夹（可以用 --root 指定），修好后再运行本脚本。" \
    "The install directory is not writable: ${ROOT}. Choose a folder you have access to (you can set it with --root), then run this script again."
fi
if [ -L "$ROOT" ]; then ROOT=$(cd "$ROOT" && pwd -P); else ROOT=$(cd "$ROOT" && pwd); fi  # 迁移后旧路径是链接，服务里写真实目录
# 正式安装：默认目录，或还没搬家的老目录
FORMAL=0
if [ "$ROOT" = "$(real_dir "$HOME")/tmuxhub" ] || [ "$ROOT" = "$HOME/tmuxhub" ]; then FORMAL=1
elif [ "$ROOT" = "$HOME/agenthub" ] && ! is_install "$HOME/tmuxhub"; then FORMAL=1; fi
[ "$ROOT" = "/" ] && die "安装目录不能是 /" \
  "The install directory cannot be /"
[ "$ROOT" = "$HOME" ] && die "安装目录不能是家目录本身" \
  "The install directory cannot be your home directory itself"

# 上次升级中途被强制结束/断电：先按遗留的备份和提交清单恢复旧版，再继续本次安装
BACKUP="$ROOT/.install-backup"
COMMIT_LIST="$ROOT/.install-commit"
STAGE="$ROOT/.install-stage"
if [ -f "$COMMIT_LIST" ]; then
  if restore_transaction; then
    rm -f "$COMMIT_LIST"
    rm -rf "$BACKUP"
    say "提示：检测到上次升级中断，已先恢复旧版。" \
      "Note: an interrupted upgrade was found; the previous version was restored first."
  else
    KEEP_BACKUP=1
    die "上次升级中断，自动恢复旧版失败；旧版备份保留在 ${BACKUP}（提交清单 ${COMMIT_LIST}）。请勿删除；修复权限后重新运行安装脚本，或手动把备份目录里的文件移回安装目录。" \
      "The previous upgrade was interrupted and restoring the old version failed. The old-version backup is kept at ${BACKUP} (list: ${COMMIT_LIST}). Do not delete it; fix permissions and rerun the installer, or move the backup files back into the install directory manually."
  fi
elif [ -d "$BACKUP" ]; then
  # 只剩备份、没有提交清单：说明上次已经安装/恢复完成，或清理进行到一半；不再恢复，直接清掉备份
  if ! rm -rf "$BACKUP"; then
    die "无法清理上次安装遗留的备份目录：${BACKUP}" "Could not remove the leftover backup directory ${BACKUP}"
  fi
  say "提示：上次安装已完成，已清理遗留备份。" \
    "Note: the previous installation had finished; removed its leftover backup."
fi

# 面板端口：已有 $ROOT/.ui_port 时沿用它（升级时旧面板还占着原端口，不能因为端口被占就换端口）；
# 否则默认 8765，被占则选空闲端口（旧面板可能还占着 8765）
UI_PORT=""
if [ -f "$ROOT/.ui_port" ]; then
  UI_PORT=$(tr -dc '0-9' < "$ROOT/.ui_port")
fi
case "$UI_PORT" in
  ''|*[!0-9]*) UI_PORT="";;
esac
if [ -z "$UI_PORT" ]; then
  UI_PORT=$("$PY" -c 'import socket
for p in [8765] + list(range(8766, 8800)) + list(range(20000, 20100)):
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", p)); print(p); break
    except OSError:
        pass
    finally:
        s.close()
else:
    print(8765)') || die "检测面板空闲端口失败" "Could not find a free panel port"
fi

say "安装到：$ROOT" \
  "Installing to: $ROOT"
# 隔离/自定义根默认不自动拉起会话；正式安装根保持原来的登录自启
if [ -n "${HUB_NO_AUTOUP:-}" ]; then
  NO_AUTOUP="$HUB_NO_AUTOUP"
elif [ "$FORMAL" = 0 ]; then
  NO_AUTOUP=1
else
  NO_AUTOUP=0
fi
# ---- 先在暂存目录备齐全部文件（不改动旧安装）；全部成功后一次性替换，失败回滚 ----
# 清单缺必需文件就报错退出（不静默跳过，也不先复制一半）
missing=""
for f in hub hubi18n.py hubroot.py hubmove.py hubprojects.py hubconfig.py hubmodel.py hubquota.py hubstate.py hubtask.py hubdeliver.py hubapprove.py hubplat.py hubpty.py hubworktree.py hubdeps.py hubci.py hubsched.py hubbench.py hubtimeline.py hooks.py statusline.py hubusage.py hubvendor.py ui.py ui.html \
         lang/en.json providers.json static/xterm/xterm.js static/xterm/xterm.css static/xterm/addon-fit.js \
         static/xterm/addon-web-links.js static/xterm/addon-search.js static/xterm/addon-webgl.js static/xterm/term-repair.js \
         HUB.md HUB.en.md VERSION CHANGELOG.md README.md README.zh-CN.md run_tests.sh install.sh bootstrap.sh; do
  [ -f "$SRC/$f" ] || missing="$missing $f"
done
[ -z "$missing" ] || die "源码目录缺少必需文件：${missing}（源码不完整，请重新获取后再安装）" \
  "Required files are missing from the source directory:${missing} (the source is incomplete; get it again, then install)"
if [ -n "$BUNDLED_PYTHON" ] && [ -n "$BUNDLED_PYTHON_DIR" ] && [ -d "$BUNDLED_PYTHON_DIR" ]; then
  # 目录名带内置 Python 内容/元数据短哈希：同版本号重新打包（安全补丁等）也能换新目录
  _pbuild=$("$BUNDLED_PYTHON" -c 'import hashlib, os, sys
root = sys.argv[1]
h = hashlib.sha256()
for dp, dns, fns in os.walk(root):
    dns.sort(); fns.sort()
    for n in fns:
        p = os.path.join(dp, n)
        try:
            st = os.lstat(p)
            h.update(os.path.relpath(p, root).encode("utf-8"))
            h.update(b"\\0" + str(st.st_mode).encode() + b"\\0" + str(st.st_size).encode() + b"\\0")
            if os.path.islink(p):
                h.update(os.readlink(p).encode("utf-8"))
            elif os.path.isfile(p):
                with open(p, "rb") as f:
                    while True:
                        b = f.read(1 << 20)
                        if not b:
                            break
                        h.update(b)
        except OSError:
            pass
print(h.hexdigest()[:12])' "$BUNDLED_PYTHON_DIR" 2>/dev/null || true)
  _pbuild=$(printf '%s\n' "$_pbuild" | sed -n 's/^\([0-9a-f]\{12\}\)$/\1/p' | head -n 1)
  if [ -z "$_pbuild" ]; then _pbuild="000000000000"; fi
  BUNDLED_PYTHON_DIRNAME="python-${BUNDLED_PYTHON_VERSION:-bundled}-${_pbuild}"
fi
step stage
rm -rf "$STAGE"
mkdir -p "$STAGE/templates" "$STAGE/tests/web" "$STAGE/lang" "$STAGE/static/xterm" || die "创建暂存目录失败：${STAGE}" "Could not create staging directory ${STAGE}"
for f in hub hubi18n.py hubroot.py hubmove.py hubprojects.py hubconfig.py hubmodel.py hubquota.py hubstate.py hubtask.py hubdeliver.py hubapprove.py hubplat.py hubpty.py hubworktree.py hubdeps.py hubci.py hubsched.py hubbench.py hubtimeline.py hooks.py statusline.py hubusage.py hubvendor.py ui.py ui.html \
         lang/en.json providers.json static/xterm/xterm.js static/xterm/xterm.css static/xterm/addon-fit.js \
         static/xterm/addon-web-links.js static/xterm/addon-search.js static/xterm/addon-webgl.js static/xterm/term-repair.js \
         HUB.md HUB.en.md VERSION CHANGELOG.md README.md README.zh-CN.md run_tests.sh install.sh bootstrap.sh; do
  cp "$SRC/$f" "$STAGE/$f" || die "复制文件到暂存目录失败：$f" "Failed to stage $f"
done
for _f in "$SRC"/lang/*.json; do
  [ -e "$_f" ] || continue
  cp "$_f" "$STAGE/lang/" || die "暂存语言文件失败：${_f##*/}" "Failed to stage language file ${_f##*/}"
done
for _f in "$SRC"/templates/*; do
  [ -e "$_f" ] || continue
  cp "$_f" "$STAGE/templates/" || die "暂存模板失败：${_f##*/}" "Failed to stage template ${_f##*/}"
done
for _f in "$SRC"/tests/*.py; do
  [ -e "$_f" ] || continue
  cp "$_f" "$STAGE/tests/" || die "暂存测试文件失败：${_f##*/}" "Failed to stage test file ${_f##*/}"
done
for _f in "$SRC"/tests/web/*.js; do
  [ -e "$_f" ] || continue
  cp "$_f" "$STAGE/tests/web/" || die "暂存网页测试文件失败：${_f##*/}" "Failed to stage web test file ${_f##*/}"
done
chmod +x "$STAGE/hub" "$STAGE/hooks.py" "$STAGE/statusline.py" "$STAGE/run_tests.sh" || die "设置可执行权限失败" "Failed to set executable permissions"
step runtime
if [ -n "$BUNDLED_TMUX" ]; then
  mkdir -p "$STAGE/bin" || die "创建暂存 bin 目录失败" "Could not create staging bin directory"
  cp "$BUNDLED_TMUX" "$STAGE/bin/tmux" || die "暂存内置 tmux 失败" "Failed to stage bundled tmux"
  chmod 755 "$STAGE/bin/tmux" || die "设置内置 tmux 权限失败" "Failed to chmod bundled tmux"
  if [ -n "$BUNDLED_LIB" ] && [ -d "$BUNDLED_LIB" ]; then
    mkdir -p "$STAGE/lib" || die "创建暂存 lib 目录失败" "Could not create staging lib directory"
    for _f in "$BUNDLED_LIB"/*; do
      [ -f "$_f" ] || continue
      _base=${_f##*/}
      cp "$_f" "$STAGE/lib/$_base" || die "暂存内置 tmux 运行库失败：${_base}" "Failed to stage bundled tmux library ${_base}"
      chmod 755 "$STAGE/lib/$_base" || die "设置内置运行库权限失败：${_base}" "Failed to chmod bundled runtime library ${_base}"
    done
  fi
fi
PY_DIR_NAME=""
PY_PREV_DIR=""
if [ -n "$BUNDLED_PYTHON_DIR" ] && [ -d "$BUNDLED_PYTHON_DIR" ]; then
  PY_DIR_NAME="$BUNDLED_PYTHON_DIRNAME"
  if [ -x "$ROOT/$PY_DIR_NAME/bin/python3" ]; then
    : # 相同版本目录已存在：不拷贝、不覆盖
  else
    mkdir -p "$STAGE/$PY_DIR_NAME" || die "创建暂存 Python 目录失败" "Could not create staging Python directory"
    cp -R "$BUNDLED_PYTHON_DIR/." "$STAGE/$PY_DIR_NAME/" || die "暂存内置 Python 失败" "Failed to stage bundled Python"
    if [ ! -x "$STAGE/$PY_DIR_NAME/bin/python3" ]; then
      die "暂存内置 Python 不完整：缺少 bin/python3" "Staged bundled Python is incomplete: bin/python3 missing"
    fi
  fi
fi

# 全部备好后才替换 ROOT 里的代码文件；旧文件先进备份，任何一步失败都能退回旧版
STAGE_FILES="$ROOT/.install-files.$$"
step commit
if [ -z "$FIND_BIN" ] || [ ! -x "$FIND_BIN" ]; then
  die "找不到 find 命令，无法列出暂存文件" "Could not find the find command to list staged files"
fi
(cd "$STAGE" && "$FIND_BIN" . \( -type f -o -type l \) -print) > "$STAGE_FILES" || die "读取暂存文件列表失败" "Could not list staged files"
rm -rf "$BACKUP"
mkdir -p "$BACKUP" || die "创建备份目录失败：${BACKUP}" "Could not create backup directory ${BACKUP}"
: > "$COMMIT_LIST" || { rm -rf "$BACKUP"; die "创建回滚清单失败" "Could not create rollback list"; }
TRANSACTION_OPEN=1
_commit_fail=""
_commit_count=0
# Python 装到带版本号的目录，python 是指向它的软链接，一次切换；版本相同不动
if [ -n "$PY_DIR_NAME" ]; then
  _pydir="$ROOT/$PY_DIR_NAME"
  if [ -d "$STAGE/$PY_DIR_NAME" ]; then
    if [ -e "$_pydir" ] || [ -L "$_pydir" ]; then
      _commit_fail="目标 Python 版本目录已存在：$_pydir"
    elif ! printf 'A:%s\n' "$PY_DIR_NAME" >> "$COMMIT_LIST"; then
      _commit_fail="记录回滚清单失败：$PY_DIR_NAME"
    elif ! "$MV_BIN" -f "$STAGE/$PY_DIR_NAME" "$_pydir"; then
      _commit_fail="安装 Python 版本目录失败"
    else
      _commit_count=$((_commit_count + 1))
      if [ "${HUB_INSTALL_FAULT:-}" = hardkill ] && [ "$_commit_count" -ge "${HUB_INSTALL_FAULT_AFTER:-1}" ]; then
        kill -9 $$
      fi
    fi
  fi
  if [ -z "$_commit_fail" ]; then
    _cur_link=$(readlink "$ROOT/python" 2>/dev/null || true)
    if [ ! -L "$ROOT/python" ] || [ "$_cur_link" != "$PY_DIR_NAME" ]; then
      _newlink="$ROOT/.python-link.$$"
      rm -f "$_newlink"
      if ! ln -s "$PY_DIR_NAME" "$_newlink"; then
        _commit_fail="创建 Python 软链接失败"
      elif [ -e "$ROOT/python" ] || [ -L "$ROOT/python" ]; then
        if [ -L "$ROOT/python" ]; then
          _prev_link=$(readlink "$ROOT/python" 2>/dev/null || true)
          case "$_prev_link" in python-*) PY_PREV_DIR="$_prev_link";; esac
        fi
        # 清单先写后动文件
        if ! printf 'R:python\n' >> "$COMMIT_LIST"; then
          rm -f "$_newlink"
          _commit_fail="记录回滚清单失败：python"
        elif ! "$MV_BIN" -f "$ROOT/python" "$BACKUP/python"; then
          rm -f "$_newlink"
          _commit_fail="备份旧 Python 失败"
        fi
      elif ! printf 'A:python\n' >> "$COMMIT_LIST"; then
        rm -f "$_newlink"
        _commit_fail="记录回滚清单失败：python"
      fi
      if [ -z "$_commit_fail" ]; then
        if ! "$MV_BIN" -f "$_newlink" "$ROOT/python"; then
          rm -f "$_newlink"
          _commit_fail="切换 Python 软链接失败"
        else
          _commit_count=$((_commit_count + 1))
          if [ "${HUB_INSTALL_FAULT:-}" = hardkill ] && [ "$_commit_count" -ge "${HUB_INSTALL_FAULT_AFTER:-1}" ]; then
            kill -9 $$
          fi
        fi
      fi
    fi
  fi
fi
if [ -n "$_commit_fail" ]; then
  :
elif [ "${HUB_INSTALL_FAULT:-}" = commit ] && [ "$_commit_count" -ge "${HUB_INSTALL_FAULT_AFTER:-1}" ]; then
  _commit_fail="故障注入：提交中途失败"
elif [ "${HUB_INSTALL_FAULT:-}" = hardkill ] && [ "$_commit_count" -ge "${HUB_INSTALL_FAULT_AFTER:-1}" ]; then
  kill -9 $$
else
  while IFS= read -r _rel; do
    [ -n "$_rel" ] || continue
    if [ -n "$PY_DIR_NAME" ]; then
      case "$_rel" in "./$PY_DIR_NAME/"*) continue;; esac
    fi
    _src="$STAGE/$_rel"
    _dst="$ROOT/$_rel"
    _bak="$BACKUP/$_rel"
    _dir=$(dirname "$_dst")
    if ! mkdir -p "$_dir"; then _commit_fail="创建目录失败：$_dir"; break; fi
    if [ -e "$_dst" ] || [ -L "$_dst" ]; then
      if [ -d "$_dst" ] && [ ! -L "$_dst" ]; then _commit_fail="目标位置是目录，无法替换：$_dst"; break; fi
      # 清单先写后动文件：中断后恢复能区分“替换旧文件”和“本次新增”
      if ! printf 'R:%s\n' "$_rel" >> "$COMMIT_LIST"; then
        _commit_fail="记录回滚清单失败：$_dst"; break
      fi
      if ! mkdir -p "$(dirname "$_bak")" || ! "$MV_BIN" -f "$_dst" "$_bak"; then
        _commit_fail="备份旧文件失败：$_dst"; break
      fi
    else
      if ! printf 'A:%s\n' "$_rel" >> "$COMMIT_LIST"; then
        _commit_fail="记录回滚清单失败：$_dst"; break
      fi
    fi
    if ! "$MV_BIN" -f "$_src" "$_dst"; then _commit_fail="替换文件失败：$_dst"; break; fi
    _commit_count=$((_commit_count + 1))
    if [ "${HUB_INSTALL_FAULT:-}" = hardkill ] && [ "$_commit_count" -ge "${HUB_INSTALL_FAULT_AFTER:-1}" ]; then
      kill -9 $$
    fi
    if [ "${HUB_INSTALL_FAULT:-}" = commit ] && { [ "$_commit_count" -ge "${HUB_INSTALL_FAULT_AFTER:-1}" ] || [ "${HUB_INSTALL_FAULT_FILE:-}" = "${_rel#./}" ]; }; then
      _commit_fail="故障注入：提交中途失败"
      break
    fi
  done < "$STAGE_FILES"
fi
if [ -z "$_commit_fail" ] && [ "${HUB_INSTALL_FAULT:-}" = hardkill ] && [ "$_commit_count" -lt "${HUB_INSTALL_FAULT_AFTER:-1}" ]; then
  kill -9 $$
fi
if [ -z "$_commit_fail" ] && [ "${HUB_INSTALL_FAULT:-}" = after_commit ]; then
  kill -9 $$
fi
if [ -n "$_commit_fail" ]; then
  if rollback_install; then
    die "升级安装失败（已回滚到旧版）：${_commit_fail}" "Install failed (rolled back to previous version): ${_commit_fail}"
  else
    KEEP_BACKUP=1
    die "升级安装失败，且自动回滚未完成：旧版备份保留在 ${BACKUP}（提交清单 ${COMMIT_LIST}）。请勿删除；重新运行安装脚本会先恢复旧版，或按清单把备份文件手动移回安装目录。失败原因：${_commit_fail}" \
      "Install failed and automatic rollback did not finish. The old-version backup was kept at ${BACKUP} (list: ${COMMIT_LIST}). Do not delete it; rerun the installer to restore it first, or move the backup files back manually. Reason: ${_commit_fail}"
  fi
fi
if [ -x "$ROOT/bin/tmux" ]; then
  append_service_path "$ROOT/bin"
fi
if [ -n "$BUNDLED_PYTHON_DIR" ] && [ -d "$BUNDLED_PYTHON_DIR" ]; then
  PY="$ROOT/python/bin/python3"
fi

# ---- 链接 hub ----
# 只有正式安装根（~/tmuxhub，或还没搬家的 ~/agenthub）或显式给了 --bin-dir 才改链；装到隔离/测试根时不劫持 ~/.local/bin/hub
if [ "$BIN_DIR_SET" = 0 ] && [ "$FORMAL" = 0 ]; then
  say "未链接 hub：安装目录 $ROOT 不是默认的 $HOME/tmuxhub（需要命令行 hub 时请加 --bin-dir <目录>）" \
    "hub was not linked: the install directory $ROOT is not the default $HOME/tmuxhub (add --bin-dir <directory> if you need the hub command)"
else
  mkdir -p "$BIN_DIR" || die "无法创建链接目录：${BIN_DIR}" "Could not create the link directory ${BIN_DIR}"
  ln -sfn "$ROOT/hub" "$BIN_DIR/hub" || die "无法链接 hub：${BIN_DIR}/hub" "Could not link hub at ${BIN_DIR}/hub"
  say "已链接 hub：$BIN_DIR/hub -> $ROOT/hub" \
    "Linked hub: $BIN_DIR/hub -> $ROOT/hub"
fi

# ---- 首次初始化（hq 项目 + 全局 config）----
step init
if ! init_out=$(env -u HUB_HOME -u HUB_PROJECT TMUXHUB_ROOT="$ROOT" AGENTHUB_ROOT="$ROOT" "$PY" "$ROOT/hub" init 2>&1); then
  printf '%s\n' "$init_out" >&2
  die "初始化失败（hub init）：$ROOT" \
    "Initialization failed (hub init): $ROOT"
fi
INIT_WARN=0
case "$init_out" in
  *"项目列表文件读不了"*|*"设置文件读不了"*|*"The project list file could not be read"*|*"The settings file could not be read"*) INIT_WARN=1;;
esac
[ -z "$init_out" ] || printf '%s\n' "$init_out"

# ---- 迁移旧数据（可选）----
if [ -n "$MIGRATE_FROM" ] && [ -n "$MIGRATE_NAME" ]; then
  env -u HUB_HOME -u HUB_PROJECT TMUXHUB_ROOT="$ROOT" AGENTHUB_ROOT="$ROOT" "$PY" "$ROOT/hub" migrate-legacy "$MIGRATE_FROM" "$MIGRATE_NAME" || true
fi

# 面板端口持久化：hub web / hub ui 都读它，避免 install 选了 8766 而 web 仍拼 8765
if ! printf '%s\n' "$UI_PORT" > "$ROOT/.ui_port"; then
  die "写入面板端口失败：${ROOT}/.ui_port" "Failed to write panel port file ${ROOT}/.ui_port"
fi

# ---- 没有 systemd 时的 nohup + PID 文件 ----
PID_DIR="$ROOT/run"
pid_cmd_owned() {
  "$PY" -c 'import os, re, shlex, sys
root, cmd = sys.argv[1], sys.argv[2]
# 搬过家的：老进程命令行里还是旧路径（现在是链接），指向同一个目录就是自己的
roots = [root] + [p for p in (os.path.expanduser("~/agenthub"), os.path.expanduser("~/tmuxhub"))
                  if p != root and os.path.realpath(p) == os.path.realpath(root)]
try:
    parts = shlex.split(cmd)
except ValueError:
    parts = cmd.split()
for i in range(len(parts) - 1):
    base = os.path.basename(parts[i]).lower()
    if not re.fullmatch(r"python(?:\d+(?:\.\d+)*)?", base, re.I):
        continue
    script = parts[i + 1]
    if script in [r + "/ui.py" for r in roots]:
        raise SystemExit(0)
    if script in [r + "/hub" for r in roots] and len(parts) > i + 2 and parts[i + 2] in ("deliverd", "up"):
        raise SystemExit(0)
# ps 的 command 不保证给带空格的路径加引号；再按原始命令行核对“解释器后紧跟脚本”
# 解释器文件名只能是 python 或 python+版本号（如 python3、python3.10、Python）
tok = r"/*(?:[^\s/]+/)*python(?:[0-9]+(?:\.[0-9]+)*)?"
any_root = "(?:" + "|".join(re.escape(r) for r in roots) + ")"
ui_pat = r"(?:^|\s)" + tok + r"\s+\"?" + any_root + re.escape("/ui.py") + r"\"?(?:\s|$)"
hub_pat = r"(?:^|\s)" + tok + r"\s+\"?" + any_root + re.escape("/hub") + r"\"?\s+(?:deliverd|up)(?:\s|$)"
if re.search(ui_pat, cmd, re.I) or re.search(hub_pat, cmd, re.I):
    raise SystemExit(0)
raise SystemExit(1)' "$ROOT" "$cmd" 2>/dev/null
}
stop_one_pid() {
  pf="$1"; kind="$2"
  [ -f "$pf" ] || return 0
  pid=$(tr -d ' \t\r\n' < "$pf" 2>/dev/null || true)
  case "$pid" in
    ''|*[!0-9]*) rm -f "$pf"; return 0;;
  esac
  if [ "$pid" -le 1 ]; then rm -f "$pf"; return 0; fi
  cmd=$(ps -p "$pid" -ww -o command= 2>/dev/null || true)
  if [ -z "$cmd" ]; then
    cmd=$(ps -ww -o command= -p "$pid" 2>/dev/null || true)
  fi
  if [ -z "$cmd" ]; then rm -f "$pf"; return 0; fi
  if ! pid_cmd_owned "$cmd"; then
    say "跳过停止 PID ${pid}：这个进程不属于本安装（${ROOT}）" \
      "Did not stop PID ${pid}: that process does not belong to this install (${ROOT})"
    rm -f "$pf"
    return 0
  fi
  kill "$pid" 2>/dev/null || true
  n=0
  while [ "$n" -lt 10 ] && kill -0 "$pid" 2>/dev/null; do
    sleep 0.1 2>/dev/null || sleep 1
    n=$((n + 1))
  done
  if kill -0 "$pid" 2>/dev/null; then
    kill -9 "$pid" 2>/dev/null || true
  fi
  rm -f "$pf"
}
stop_fallback_services() {
  for _b in tmuxhub agenthub; do  # 旧名字的 PID 文件也认，升级时才停得掉老进程
    stop_one_pid "$PID_DIR/$_b-ui.pid" ui
    stop_one_pid "$PID_DIR/$_b-deliverd.pid" deliverd
    stop_one_pid "$PID_DIR/$_b-up.pid" up
  done
}
start_fallback_services() {
  stop_fallback_services
  if ! command -v nohup >/dev/null 2>&1; then
    say "错误：找不到 nohup，无法用 nohup 启动后台服务" \
      "Error: nohup not found, so the background services cannot be started with it"
    return 1
  fi
  if ! mkdir -p "$PID_DIR" "$ROOT/log"; then
    say "错误：创建后台服务目录失败：${PID_DIR} / ${ROOT}/log" \
      "Error: could not create the background service directories: ${PID_DIR} / ${ROOT}/log"
    return 1
  fi
  env TMUXHUB_ROOT="$ROOT" AGENTHUB_ROOT="$ROOT" HUB_UI_PORT="$UI_PORT" PATH="$SERVICE_PATH" SHELL="$CAPTURE_SHELL" LANG=C.UTF-8 \
    nohup "$PY" "$ROOT/ui.py" >> "$ROOT/log/ui.log" 2>&1 &
  _pid=$!
  _pids="$_pid"
  if ! printf '%s\n' "$_pid" > "$PID_DIR/tmuxhub-ui.pid"; then
    say "错误：写 PID 文件失败：$PID_DIR/tmuxhub-ui.pid" \
      "Error: could not write the PID file: $PID_DIR/tmuxhub-ui.pid"
    return 1
  fi
  env TMUXHUB_ROOT="$ROOT" AGENTHUB_ROOT="$ROOT" PATH="$SERVICE_PATH" SHELL="$CAPTURE_SHELL" LANG=C.UTF-8 \
    nohup "$PY" "$ROOT/hub" deliverd --all >> "$ROOT/log/deliverd.log" 2>&1 &
  _pid=$!
  _pids="$_pids $_pid"
  if ! printf '%s\n' "$_pid" > "$PID_DIR/tmuxhub-deliverd.pid"; then
    say "错误：写 PID 文件失败：$PID_DIR/tmuxhub-deliverd.pid" \
      "Error: could not write the PID file: $PID_DIR/tmuxhub-deliverd.pid"
    return 1
  fi
  if [ "$NO_AUTOUP" != "1" ]; then
    env TMUXHUB_ROOT="$ROOT" AGENTHUB_ROOT="$ROOT" HUB_NO_AUTOUP="$NO_AUTOUP" HUB_NO_ENSURE_DELIVERD=1 \
      PATH="$SERVICE_PATH" SHELL="$CAPTURE_SHELL" LANG=C.UTF-8 \
      nohup "$PY" "$ROOT/hub" up >> "$ROOT/log/launchd.log" 2>&1 &
    _pid=$!   # 一次性动作：它失败不算后台服务没起来，不能连累面板和投递器
    if ! printf '%s\n' "$_pid" > "$PID_DIR/tmuxhub-up.pid"; then
      say "错误：写 PID 文件失败：$PID_DIR/tmuxhub-up.pid" \
        "Error: could not write the PID file: $PID_DIR/tmuxhub-up.pid"
      return 1
    fi
  fi
  # 给刚拉起的后台进程一点启动时间（也避免脚本立刻退出把它们带走）
  sleep 0.5 2>/dev/null || sleep 1
  _start_failed=0
  for _p in $_pids; do
    _dead=0
    if ! kill -0 "$_p" 2>/dev/null; then
      _dead=1
    else
      _st=$(ps -p "$_p" -o stat= 2>/dev/null | tr -d ' ')
      case "$_st" in Z*) _dead=1;; esac
    fi
    if [ "$_dead" = 1 ]; then
      if wait "$_p" 2>/dev/null; then :; else _start_failed=1; fi
    fi
  done
  if [ "$_start_failed" = 1 ]; then
    say "错误：nohup 后台服务没有启动成功" \
      "Error: the nohup background services did not start"
    stop_fallback_services
    return 1
  fi
  say "已用 nohup 启动后台服务（PID 文件：${PID_DIR}）" \
    "Started the background services with nohup (PID files: ${PID_DIR})"
  return 0
}
stop_old_systemd_services() {
  [ -d "$LA_DIR" ] || return 0
  own=""
  root_real=$(cd "$ROOT" && pwd -P)
  for n in tmuxhub tmuxhub-ui tmuxhub-deliverd agenthub agenthub-ui agenthub-deliverd; do
    [ -f "$LA_DIR/$n.service" ] || continue
    old=$(read_unit_root "$LA_DIR/$n.service")
    [ -n "$old" ] || continue
    old_real=$(cd "$old" 2>/dev/null && pwd -P || true)
    if [ -n "$old_real" ] && [ "$old_real" = "$root_real" ]; then
      own="$own $n"
    fi
  done
  [ -n "$own" ] || return 0
  if ! command -v systemctl >/dev/null 2>&1; then
    say "错误：本安装的旧 systemd 服务文件还在（${LA_DIR}），但找不到 systemctl，无法停掉它们" \
      "Error: this install's old systemd unit files are still in ${LA_DIR}, but systemctl was not found, so they cannot be stopped"
    return 1
  fi
  failed=0
  for n in $own; do
    # 没加载/没在跑的 unit 直接 stop 可能返回非零，先查 is-active；只有确实在跑才停
    _active=$(systemctl --user is-active "$n.service" 2>/dev/null || true)
    case "$_active" in
      inactive|failed|unknown|dead)
        : ;;
      *)
        if ! systemctl --user stop "$n.service" >/dev/null 2>&1; then
          say "错误：停止旧 systemd 服务 $n 失败（可能没有用户总线）" \
            "Error: could not stop the old systemd service $n (there may be no user bus)"
          failed=1
        fi;;
    esac
    if ! systemctl --user disable "$n.service" >/dev/null 2>&1; then
      say "提示：停用旧 systemd 服务 $n 失败（服务已尝试停止，但下次登录可能仍会自启）" \
        "Note: could not disable the old systemd service $n (a stop was attempted, but it may start again at the next login)"
      DISABLE_FAILED_UNITS="${DISABLE_FAILED_UNITS:+$DISABLE_FAILED_UNITS }$n.service"
    fi
  done
  [ "$failed" = 0 ]
}
wait_systemd_services() {
  _tries=0; _good=0
  while [ "$_tries" -lt 12 ]; do
    _all=1
    for _n in "$SVC-ui" "$SVC-deliverd"; do
      if ! systemctl --user is-active "$_n.service" >/dev/null 2>&1; then
        _all=0
      fi
    done
    # 刚起来就算“在跑”，马上崩的会漏过去：连着三次（共约 2 秒）都在跑才算
    if [ "$_all" = 1 ]; then _good=$((_good + 1)); else _good=0; fi
    [ "$_good" -ge 3 ] && return 0
    sleep 1
    _tries=$((_tries + 1))
  done
  return 1
}

# Linux：临时 HOME（不是当前账号真家目录）时忽略继承的 XDG_CONFIG_HOME，unit 只放 HOME 下
if [ "$IS_LINUX" = 1 ]; then
  REAL_HOME=$("$PY" -c 'import os, pwd; print(os.path.realpath(pwd.getpwuid(os.getuid()).pw_dir))' 2>/dev/null || true)
  HOME_REAL=$("$PY" -c 'import os; print(os.path.realpath(os.environ.get("HOME", "")))' 2>/dev/null || true)
  if [ -n "$REAL_HOME" ] && [ "$REAL_HOME" != "$HOME_REAL" ]; then
    HOME_MISMATCH=1
  fi
  if [ "$LA_DIR_SET" = 0 ]; then
    if [ "$HOME_MISMATCH" = 1 ]; then
      LA_DIR="${HOME}/.config/systemd/user"
    else
      LA_DIR="${XDG_CONFIG_HOME:-${HOME}/.config}/systemd/user"
    fi
  fi
fi

# ---- 别动到别人的后台服务 ----
# launchd/systemd 按服务名认服务，和装在哪、HOME 是什么无关：测试环境一注册，就会把正在用的面板停掉。
if [ "$REGISTER" = 1 ]; then
  if [ "$IS_LINUX" = 0 ]; then
    REAL_HOME=$("$PY" -c 'import os, pwd; print(os.path.realpath(pwd.getpwuid(os.getuid()).pw_dir))' 2>/dev/null || true)
    HOME_REAL=$("$PY" -c 'import os; print(os.path.realpath(os.environ.get("HOME", "")))' 2>/dev/null || true)
  fi
  if [ -n "$REAL_HOME" ] && [ "$REAL_HOME" != "$HOME_REAL" ]; then
    REGISTER=0; SKIP_OPEN=1; HOME_MISMATCH=1
    say "HOME 不是当前账号的主目录（测试环境？），没有注册后台服务，正在用的面板不受影响" \
      "HOME is not this account's home directory (a test environment?). No background services were registered, and the panel you are using is not affected"
  fi
fi
if [ "$RENDER" = 1 ]; then
  for _b in tmuxhub agenthub; do
    if [ "$IS_LINUX" = 1 ]; then
      _f="$LA_DIR/$_b-ui.service"; _pat="$_b*.service"
      [ -f "$_f" ] || continue
      OLD_ROOT=$(read_unit_root "$_f")
    else
      _f="$LA_DIR/local.$_b-ui.plist"; _pat="local.$_b*.plist"
      [ -f "$_f" ] || continue
      OLD_ROOT=$(read_plist_root "$_f")
    fi
    if [ -n "$OLD_ROOT" ] && [ -f "$OLD_ROOT/ui.py" ] && [ "$(real_dir "$OLD_ROOT")" != "$(real_dir "$ROOT")" ]; then
      RENDER=0; REGISTER=0; SKIP_OPEN=1
      say "后台服务已经属于另一份安装（${OLD_ROOT}），没有改动它。确定要换到 ${ROOT} 的话，先删掉 ${LA_DIR} 里的 ${_pat} 再重新安装" \
        "The background services belong to another install (${OLD_ROOT}) and were not changed. If you do want to switch to ${ROOT}, delete ${_pat} in ${LA_DIR} first, then install again"
      break
    fi
  done
fi
# 服务名：新装用 tmuxhub；老安装升级时沿用旧名，免得新旧两套同时跑（hub migrate-home 会换成新名）
step services
SVC=tmuxhub
if [ "$IS_LINUX" = 1 ]; then _new="$LA_DIR/tmuxhub-ui.service"; _old="$LA_DIR/agenthub-ui.service"
else _new="$LA_DIR/local.tmuxhub-ui.plist"; _old="$LA_DIR/local.agenthub-ui.plist"; fi
if [ -f "$_old" ] && [ ! -f "$_new" ]; then SVC=agenthub; fi

if [ "$L" = zh ]; then SERVICE_LANG="zh_CN.UTF-8"; else SERVICE_LANG="en_US.UTF-8"; fi
if [ "$IS_LINUX" = 1 ]; then
  # ---- Linux：systemd --user 三个 unit；没有 systemd（或用户总线连不上）时 nohup + PID 文件 ----
  SYSTEMD=0
  if command -v systemctl >/dev/null 2>&1; then
    if [ "$REGISTER" = 1 ]; then
      if systemctl --user show-environment >/dev/null 2>&1; then
        SYSTEMD=1
      fi
    else
      SYSTEMD=1
    fi
  fi
  if [ "$SYSTEMD" = 1 ]; then
    if [ "$RENDER" = 1 ]; then
      mkdir -p "$LA_DIR"
      HUB_HOME_V=$(sed_escape "$(unit_env_value "$ROOT")")
      HUB_BIN_V=$(sed_escape "$(unit_exec_value "$ROOT/hub")")
      UI_PY_V=$(sed_escape "$(unit_exec_value "$ROOT/ui.py")")
      PY_V=$(sed_escape "$(unit_exec_value "$PY")")
      PATH_V=$(sed_escape "$(unit_env_value "$SERVICE_PATH")")
      SHELL_V=$(sed_escape "$(unit_env_value "$CAPTURE_SHELL")")
      for n in "$SVC" "$SVC-ui" "$SVC-deliverd"; do
        tpl="$ROOT/templates/tmuxhub${n#"$SVC"}.service.template"
        if [ -f "$tpl" ]; then
          sed -e "s|__HUB_HOME__|$HUB_HOME_V|g" -e "s|__HUB_BIN__|$HUB_BIN_V|g" -e "s|__UI_PY__|$UI_PY_V|g" \
            -e "s|__PYTHON__|$PY_V|g" -e "s|__CAPTURE_PATH__|$PATH_V|g" -e "s|__CAPTURE_SHELL__|$SHELL_V|g" \
            -e "s|__UI_PORT__|$UI_PORT|g" -e "s|__NO_AUTOUP__|$NO_AUTOUP|g" -e "s|__SVC__|$SVC|g" \
            "$tpl" > "$LA_DIR/$n.service"
          say "已渲染 $LA_DIR/$n.service" \
            "Wrote $LA_DIR/$n.service"
        fi
      done
    fi
    if [ "$REGISTER" = 1 ]; then
      # 从 nohup 切到 systemd：先停掉自己的旧 nohup 进程（核对 PID 属于本安装）
      stop_fallback_services
      SYSTEMD_REG_OK=1
      if ! systemctl --user daemon-reload; then
        say "提示：systemctl --user daemon-reload 失败，可稍后手动运行" \
          "Note: systemctl --user daemon-reload failed; you can run it yourself later"
        SYSTEMD_REG_OK=0
      fi
      for n in "$SVC-ui" "$SVC-deliverd" "$SVC"; do
        if ! systemctl --user enable "$n.service"; then
          say "提示：systemctl --user enable $n 失败，可稍后手动启用" \
            "Note: systemctl --user enable $n failed; you can enable it yourself later"
          SYSTEMD_REG_OK=0
        fi
        if ! systemctl --user restart "$n.service"; then
          if [ "$n" = "$SVC" ]; then
            say "提示：开机拉起会话这一步没成功，面板和投递器不受影响；可稍后运行 hub up" \
              "Note: starting your sessions at login did not work. The panel and the Courier are not affected; you can run hub up later"
          else
            say "提示：systemctl --user restart $n 失败，可稍后手动启动" \
              "Note: systemctl --user restart $n failed; you can start it yourself later"
            SYSTEMD_REG_OK=0
          fi
        fi
      done
      if [ "$SYSTEMD_REG_OK" = 1 ]; then
        if wait_systemd_services; then
          say "已注册 systemd --user（面板 + 投递器/看门狗）" \
            "Registered with systemd --user (panel + Courier/Watchdog)"
        else
          say "提示：systemd 服务重启后没有在运行（面板/投递器 is-active 检查未通过），不算注册成功" \
            "Note: the systemd services are not running after the restart (the is-active check for the panel or the Courier failed), so they do not count as registered"
          SYSTEMD_REG_OK=0
        fi
      fi
      if [ "$SYSTEMD_REG_OK" = 1 ]; then
        : # 已在上方打印“已注册”，继续后面的 linger 提示
      else
        SYSTEMD_REG_FAILED=1
        say "提示：systemd 服务没有全部注册成功，没有启用开机自启；正在停掉已启动的服务并改回 nohup" \
          "Note: not all systemd services were registered, so start at login is off. Stopping the ones that started and going back to nohup"
        STOP_AFTER_FAIL=0
        for n in "$SVC-ui" "$SVC-deliverd" "$SVC"; do
          if ! systemctl --user stop "$n.service" >/dev/null 2>&1; then
            say "提示：停止已启动的 systemd 服务 $n 失败" \
              "Note: could not stop the systemd service $n"
            STOP_AFTER_FAIL=1
          fi
          if ! systemctl --user disable "$n.service" >/dev/null 2>&1; then
            say "提示：停用已启动的 systemd 服务 $n 失败" \
              "Note: could not disable the systemd service $n"
            STOP_AFTER_FAIL=1
          fi
        done
        if [ "$STOP_AFTER_FAIL" = 1 ]; then
          REGISTER=0; SKIP_OPEN=1; NO_BACKEND=1
          say "现在没有可用的后台服务：旧 systemd 服务没有停干净，也没有启动 nohup；请按上面的错误处理后重跑安装或运行 hub doctor" \
            "No background services are available: the old systemd services did not stop completely, and nohup was not started. Fix the errors above, then install again or run hub doctor"
        elif start_fallback_services; then
          say "已改用 nohup 后台服务" \
            "Switched to nohup background services"
        else
          REGISTER=0; SKIP_OPEN=1; NO_BACKEND=1
          say "现在没有后台服务：nohup 也没有启动起来；请先按上面的错误处理后运行 hub ui 或 hub doctor" \
            "No background services are running: nohup did not start either. Fix the errors above, then run hub ui or hub doctor"
        fi
      fi
    fi
    if [ "$RENDER" = 1 ] && [ "$HOME_MISMATCH" = 0 ] && [ "$SYSTEMD_REG_FAILED" = 0 ] && ! linger_enabled; then
      print_linger_hint
    fi
  elif [ "$RENDER" = 1 ] && [ "$HOME_MISMATCH" = 0 ]; then
    if [ "$REGISTER" = 1 ]; then
      # 从 systemd 切到 nohup：先停掉属于本安装的旧 systemd 服务；停不掉就不启动 nohup
      if ! stop_old_systemd_services; then
        REGISTER=0; SKIP_OPEN=1; NO_BACKEND=1
        die "本安装的旧 systemd 服务文件还在（${LA_DIR}），但当前终端停不掉它们。没有启动 nohup；请用同一个账号在正常登录的终端里重跑安装脚本。" \
          "This install's old systemd unit files are still in ${LA_DIR}, but they cannot be stopped from this terminal. nohup was not started; run the installer again as the same user in a normal login terminal."
      fi
    fi
    if [ "$REGISTER" = 1 ]; then
      if start_fallback_services; then
        say "未找到可用的 systemd --user，后台服务改用 nohup + PID 文件" \
          "systemd --user is not available; using nohup and PID files for the background services"
        say "注意：这种方式不支持开机自启；重启后要手动运行 hub ui（面板）和 hub deliverd --all" \
          "Note: services started this way do not start at login. After a restart, run hub ui (panel) and hub deliverd --all yourself"
      else
        REGISTER=0; SKIP_OPEN=1; NO_BACKEND=1
        say "现在没有后台服务：nohup 也没有启动起来；请先按上面的错误处理后运行 hub ui 或 hub doctor" \
          "No background services are running: nohup did not start either. Fix the errors above, then run hub ui or hub doctor"
      fi
    else
      say "未找到可用的 systemd --user，后台服务改用 nohup + PID 文件" \
        "systemd --user is not available; using nohup and PID files for the background services"
      say "注意：这种方式不支持开机自启；重启后要手动运行 hub ui（面板）和 hub deliverd --all" \
        "Note: services started this way do not start at login. After a restart, run hub ui (panel) and hub deliverd --all yourself"
    fi
  fi
else
# ---- launchd 模板（--no-launchd 时既不写也不注册）----
if [ "$RENDER" = 1 ]; then
  mkdir -p "$LA_DIR"
  HUB_HOME_V=$(sed_escape "$(xml_escape "$ROOT")")
  PY_V=$(sed_escape "$(xml_escape "$PY")")
  BIN_DIR_V=$(sed_escape "$(xml_escape "$BIN_DIR")")
  for n in "local.$SVC" "local.$SVC-ui" "local.$SVC-deliverd"; do
    tpl="$ROOT/templates/local.tmuxhub${n#"local.$SVC"}.plist.template"
    if [ -f "$tpl" ]; then
      SVC_LANG_V=$(sed_escape "$(xml_escape "$SERVICE_LANG")")
      sed -e "s|__HUB_HOME__|$HUB_HOME_V|g" -e "s|__PYTHON__|$PY_V|g" -e "s|__LOCAL_BIN__|$BIN_DIR_V|g" -e "s|__UI_PORT__|$UI_PORT|g" -e "s|__NO_AUTOUP__|$NO_AUTOUP|g" -e "s|__SVC__|$SVC|g" -e "s|__SVC_LANG__|$SVC_LANG_V|g" \
        "$tpl" > "$LA_DIR/$n.plist"
      say "已渲染 $LA_DIR/$n.plist" \
        "Wrote $LA_DIR/$n.plist"
    fi
  done
fi

if [ "$REGISTER" = 1 ] && command -v launchctl >/dev/null 2>&1; then
  for n in "local.$SVC" "local.$SVC-ui" "local.$SVC-deliverd"; do
    launchctl unload "$LA_DIR/$n.plist" 2>/dev/null || true
    launchctl load "$LA_DIR/$n.plist" || say "提示：launchctl load $n 失败，可稍后手动加载" \
      "Note: launchctl load $n failed; you can load it yourself later"
  done
  say "已注册 launchd（面板 + 投递器/看门狗）" \
    "Registered with launchd (panel + Courier/Watchdog)"
fi
fi

if [ "$APPS" = auto ] && [ "$RENDER" = 1 ] && [ "$REGISTER" = 1 ] && [ "$HOME_MISMATCH" = 0 ]; then
  make_apps
fi

if [ "$REGISTER" = 1 ] && [ "$SKIP_OPEN" = 0 ]; then
  sleep 2
  env -u HUB_HOME -u HUB_PROJECT HUB_UI_PORT="$UI_PORT" TMUXHUB_ROOT="$ROOT" AGENTHUB_ROOT="$ROOT" "$PY" "$ROOT/hub" web || say "面板可能还没起来，稍后运行 hub web" \
    "The panel may not be up yet; run hub web in a moment"
fi

if [ "$INIT_WARN" = 1 ]; then
  say ""
  say "注意：初始化时发现有文件读不了（详见上面的提示和备份文件名），项目列表已按磁盘上的项目目录尽量恢复；请先检查后再继续使用。" \
    "Note: some files could not be read during initialization (see the messages and backup file names above). The project list was rebuilt as far as possible from the project directories on disk; check it before you continue."
fi
if [ "${TMUXHUB_BOOTSTRAP:-0}" != "1" ]; then
  say ""
  say "完成。下一步：" \
    "Done. Next steps:"
  if [ "$IS_LINUX" = 1 ]; then
    if [ "$NO_BACKEND" = 1 ]; then
      say "  1) 现在没有后台服务：先按上面的错误处理，再运行 hub ui 或 hub doctor 检查" \
        "  1) No background services are running: fix the errors above, then run hub ui, or hub doctor to check"
    elif [ "$REGISTER" = 1 ]; then
      say "  1) 运行 hub web 打开面板（地址带本机 token；端口 ${UI_PORT}）" \
        "  1) Run hub web to open the panel (the address includes this computer's token; port ${UI_PORT})"
    else
      say "  1) 面板未注册后台服务：先运行 hub ui 启动面板（端口 ${UI_PORT}），再运行 hub web 打开" \
        "  1) The panel is not registered as a background service: run hub ui to start it (port ${UI_PORT}), then hub web to open it"
    fi
  else
    if [ "$REGISTER" = 1 ]; then
      say "  1) 运行 hub web 打开面板（地址带本机 token；端口 ${UI_PORT}）" \
        "  1) Run hub web to open the panel (the address includes this computer's token; port ${UI_PORT})"
    else
      say "  1) 面板未注册 launchd：先运行 hub ui 启动面板（端口 ${UI_PORT}），再运行 hub web 打开" \
        "  1) The panel is not registered with launchd: run hub ui to start it (port ${UI_PORT}), then hub web to open it"
    fi
  fi
  say "  2) 第一次打开会弹出“开始使用”向导：填项目名和工作目录，选好模型就能建" \
    "  2) The first time, the Get started guide opens: enter a project name and working directory, choose a model, and create it"
  say "  3) 已登录的 Claude、本机 ollama 可以直接选；其他厂商先点「去快速接入」粘贴 API Key；有问题运行 hub doctor" \
    "  3) A signed-in Claude and local ollama can be selected right away; for other providers, click Go to Quick connect first and paste an API key; if something goes wrong, run hub doctor"
fi
if [ -n "$DISABLE_FAILED_UNITS" ]; then
  say ""
  say "提醒：这些旧 systemd 服务没能停用开机启动，下次登录可能与 nohup 同时启动：${DISABLE_FAILED_UNITS}" \
    "Reminder: start at login could not be turned off for these old systemd services, so they may start alongside nohup at the next login: ${DISABLE_FAILED_UNITS}"
  say "  请手动运行：systemctl --user disable ${DISABLE_FAILED_UNITS}" \
    "  Run this yourself: systemctl --user disable ${DISABLE_FAILED_UNITS}"
fi
if [ "$NO_BACKEND" = 1 ]; then
  exit 1
fi
_py_confirmed=0
if [ -n "${PY_DIR_NAME:-}" ] && [ "$REGISTER" = 1 ]; then
  # 只有服务重启成功且握手返回版本等于新版本时才确认新后台已起来
  if "$PY" - "$ROOT" "$UI_PORT" <<'PYEOF'
import hashlib, hmac, json, os, secrets, sys, time, urllib.request
root, port = sys.argv[1], int(sys.argv[2])
try:
    tok = open(os.path.join(root, ".ui_token"), encoding="utf-8").read().strip()
    expected = open(os.path.join(root, "VERSION"), encoding="utf-8").read().strip()
except OSError:
    raise SystemExit(1)
end = time.time() + 3.0
while time.time() < end:
    nonce = secrets.token_hex(16)
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/handshake?nonce={nonce}", timeout=0.8) as r:
            data = json.loads(r.read().decode())
        mac = hmac.new(tok.encode("utf-8"), nonce.encode("utf-8"), hashlib.sha256).hexdigest()
        if hmac.compare_digest(str(data.get("hmac", "")), mac) and str(data.get("version", "")).strip() == expected:
            raise SystemExit(0)
    except SystemExit:
        raise
    except Exception:
        pass
    time.sleep(0.25)
raise SystemExit(1)
PYEOF
  then
    _py_confirmed=1
  fi
fi
if [ -n "${PY_DIR_NAME:-}" ]; then
  # 确认新后台已起来：删掉所有旧版本目录；未确认（--no-register/服务失败/旧进程未退）：
  # 保留当前目录和上一个目录，更老的目录清掉，留给下次安装再清。
  for _d in "$ROOT"/python-*; do
    [ -d "$_d" ] || continue
    _base=${_d##*/}
    if [ "$_base" = "$PY_DIR_NAME" ]; then continue; fi
    if [ "$_py_confirmed" = 1 ]; then
      rm -rf "$_d" || true
    elif [ -z "$PY_PREV_DIR" ]; then
      # 不知道上一个目录（例如重试安装时软链接已指向新目录）：未确认时一个旧目录都不删
      continue
    elif [ "$_base" = "$PY_PREV_DIR" ]; then
      continue
    else
      rm -rf "$_d" || true
    fi
  done
fi
TRANSACTION_FINALIZED=1
TRANSACTION_OPEN=0
cleanup_temp_install
