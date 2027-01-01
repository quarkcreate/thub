#!/usr/bin/env bash
set -euo pipefail

# Build a self-bootstrapping macOS arm64 THub.app + .dmg with lightweight runtime embedded.
# tmux is compiled from pinned, checksum-verified official sources (libevent static, system ncurses)
# with deployment target macOS 13.0, then the finished bundle is checked for minos <= 13.0 and no
# /opt/homebrew references before creating the DMG.

usage() {
  cat <<'EOF'
Usage: desktop/build_dmg.sh <path-to-THub.app> <output.dmg>

  <path-to-THub.app>  Staged/base THub.app bundle to embed the runtime and tmux into
  <output.dmg>        Destination .dmg file to create

Environment:
  TMPDIR              Temporary directory for downloads/builds (default /tmp)
EOF
}

if [ "$#" -eq 1 ] && { [ "$1" = "-h" ] || [ "$1" = "--help" ]; }; then
  usage
  exit 0
fi
if [ "$#" -ne 2 ]; then
  usage >&2
  exit 2
fi

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TAURI_DIR="$REPO_ROOT/desktop/src-tauri"
VERSION="$(tr -d '[:space:]' < "$REPO_ROOT/VERSION")"
APP_SRC="$1"
OUT_DMG="$2"
if [ ! -d "$APP_SRC" ]; then
  echo "[build_dmg] THub.app not found: $APP_SRC" >&2
  usage >&2
  exit 1
fi

# Pinned official releases (SHA-256 verified before unpacking).
TMUX_VERSION="3.4"
TMUX_SOURCE_URL="https://github.com/tmux/tmux/releases/download/${TMUX_VERSION}/tmux-${TMUX_VERSION}.tar.gz"
TMUX_SHA256="551ab8dea0bf505c0ad6b7bb35ef567cdde0ccb84357df142c254f35a23e19aa"
LIBEVENT_VERSION="2.1.12-stable"
LIBEVENT_SOURCE_URL="https://github.com/libevent/libevent/releases/download/release-${LIBEVENT_VERSION}/libevent-${LIBEVENT_VERSION}.tar.gz"
LIBEVENT_SHA256="92e6de1be9ec176428fd2367677e61ceffc2ee1cb119035037a27d346b0403bb"
# python-build-standalone install_only_stripped, arm64 macOS, pinned release + SHA-256
PYTHON_RELEASE="20261215"
PYTHON_VERSION="3.12.16+${PYTHON_RELEASE}"
PYTHON_SOURCE_URL="https://github.com/astral-sh/python-build-standalone/releases/download/${PYTHON_RELEASE}/cpython-3.12.16%2B${PYTHON_RELEASE}-aarch64-apple-darwin-install_only_stripped.tar.gz"
PYTHON_SHA256="608715a9847420a9928bdf8d2fb8138b85fdd688880a5f957c25513160597255"
MIN_MACOS="13.0"

export MACOSX_DEPLOYMENT_TARGET="${MIN_MACOS}"
export PATH="$HOME/.cargo/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"

WORK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/thub-dmg-build.XXXXXX")"
STAGE_DIR="$(mktemp -d "${TMPDIR:-/tmp}/thub-dmg-stage.XXXXXX")"
cleanup() {
  rm -rf "$WORK_DIR" "$STAGE_DIR"
}
trap cleanup EXIT

fetch_verified() {
  url="$1"; sha="$2"; dest="$3"
  _attempts="${THUB_DOWNLOAD_ATTEMPTS:-3}"
  _delay="${THUB_DOWNLOAD_RETRY_DELAY:-1}"
  _attempt=0
  while :; do
    _attempt=$((_attempt + 1))
    rm -f "$dest"
    echo "[build_dmg] Downloading $(basename "$dest") from $url (attempt ${_attempt}/${_attempts})"
    if curl -fsSL --retry 3 --retry-all-errors --connect-timeout 20 -o "$dest" "$url" \
       && printf '%s  %s\n' "$sha" "$dest" | shasum -a 256 -c -; then
      return 0
    fi
    rm -f "$dest"
    if [ "$_attempt" -ge "$_attempts" ]; then
      echo "[build_dmg] ERROR: failed to download or verify $(basename "$dest") from $url after ${_attempt} attempts" >&2
      return 1
    fi
    sleep "$_delay"
  done
}

echo "[build_dmg] Building tmuxhub-desktop v${VERSION} (deployment target ${MIN_MACOS})..."
(
  cd "$TAURI_DIR"
  MACOSX_DEPLOYMENT_TARGET="$MIN_MACOS" cargo build --release
)

echo "[build_dmg] Building tmux ${TMUX_VERSION} from verified source (static libevent, system ncurses)..."
PREFIX="$WORK_DIR/prefix"
fetch_verified "$LIBEVENT_SOURCE_URL" "$LIBEVENT_SHA256" "$WORK_DIR/libevent.tar.gz"
tar -xzf "$WORK_DIR/libevent.tar.gz" -C "$WORK_DIR"
LIBEVENT_DIR="$WORK_DIR/libevent-${LIBEVENT_VERSION}"
(
  cd "$LIBEVENT_DIR"
  CC=clang CFLAGS="-O2 -mmacosx-version-min=${MIN_MACOS}" LDFLAGS="-mmacosx-version-min=${MIN_MACOS}" \
    ./configure --prefix="$PREFIX" --disable-shared --enable-static \
      --disable-openssl --disable-samples --disable-libevent-regress --disable-debug-mode
  make -j"$(sysctl -n hw.ncpu 2>/dev/null || echo 4)"
  make install
)
[ -f "$PREFIX/lib/libevent_core.a" ] || { echo "[build_dmg] static libevent_core.a missing" >&2; exit 1; }

fetch_verified "$TMUX_SOURCE_URL" "$TMUX_SHA256" "$WORK_DIR/tmux.tar.gz"
tar -xzf "$WORK_DIR/tmux.tar.gz" -C "$WORK_DIR"
TMUX_SRC_DIR="$WORK_DIR/tmux-${TMUX_VERSION}"
(
  cd "$TMUX_SRC_DIR"
  CC=clang CFLAGS="-O2 -mmacosx-version-min=${MIN_MACOS} -I${PREFIX}/include" \
    LDFLAGS="-mmacosx-version-min=${MIN_MACOS} -L${PREFIX}/lib" \
    PKG_CONFIG_LIBDIR="${PREFIX}/lib/pkgconfig" PKG_CONFIG_PATH="" \
    LIBEVENT_CORE_CFLAGS="-I${PREFIX}/include" LIBEVENT_CORE_LIBS="${PREFIX}/lib/libevent_core.a" \
    LIBEVENT_CFLAGS="-I${PREFIX}/include" LIBEVENT_LIBS="${PREFIX}/lib/libevent.a" \
    ./configure --prefix="${PREFIX}/tmux" --disable-utf8proc
  make -j"$(sysctl -n hw.ncpu 2>/dev/null || echo 4)"
)
[ -x "$TMUX_SRC_DIR/tmux" ] || { echo "[build_dmg] tmux build did not produce executable" >&2; exit 1; }

echo "[build_dmg] Staging THub.app..."
rm -rf "$OUT_DMG"
ditto "$APP_SRC" "$STAGE_DIR/THub.app"

APP="$STAGE_DIR/THub.app"
cp "$TAURI_DIR/target/release/tmuxhub-desktop" "$APP/Contents/MacOS/tmuxhub-desktop"
/usr/libexec/PlistBuddy -c "Set :CFBundleShortVersionString ${VERSION}" -c "Set :CFBundleVersion ${VERSION}" "$APP/Contents/Info.plist"
if /usr/libexec/PlistBuddy -c "Print :LSMinimumSystemVersion" "$APP/Contents/Info.plist" >/dev/null 2>&1; then
  /usr/libexec/PlistBuddy -c "Set :LSMinimumSystemVersion ${MIN_MACOS}" "$APP/Contents/Info.plist"
else
  /usr/libexec/PlistBuddy -c "Add :LSMinimumSystemVersion string ${MIN_MACOS}" "$APP/Contents/Info.plist"
fi

echo "[build_dmg] Embedding lightweight runtime into Contents/Resources/runtime/..."
RT="$APP/Contents/Resources/runtime"
rm -rf "$RT"
mkdir -p "$RT"

for f in VERSION LICENSE HUB.md HUB.en.md CHANGELOG.md README.md README.zh-CN.md run_tests.sh providers.json install.sh bootstrap.sh hub hooks.py statusline.py ui.py ui.html; do
  if [ -f "$REPO_ROOT/$f" ]; then
    cp "$REPO_ROOT/$f" "$RT/$f"
  fi
done
cp "$REPO_ROOT"/hub*.py "$RT/"
for d in lang static templates; do
  if [ -d "$REPO_ROOT/$d" ]; then
    cp -R "$REPO_ROOT/$d" "$RT/$d"
  fi
done
chmod +x "$RT/install.sh" "$RT/bootstrap.sh" "$RT/hub" "$RT/hooks.py" 2>/dev/null || true
find "$RT" -name '__pycache__' -type d -exec rm -rf {} + 2>/dev/null || true
find "$RT" -name '*.pyc' -delete 2>/dev/null || true

echo "[build_dmg] Runtime size: $(du -sh "$RT" | awk '{print $1}')"

echo "[build_dmg] Installing compiled tmux into Contents/Resources/bin/"
BIN_DIR="$APP/Contents/Resources/bin"
LIB_DIR="$APP/Contents/Resources/lib"
rm -rf "$BIN_DIR" "$LIB_DIR"
mkdir -p "$BIN_DIR" "$LIB_DIR"
cp "$TMUX_SRC_DIR/tmux" "$BIN_DIR/tmux"
chmod +x "$BIN_DIR/tmux"
codesign --force --sign - "$BIN_DIR/tmux"
echo "[build_dmg] Bundled tmux size: $(du -sh "$BIN_DIR" | awk '{print $1}')"

echo "[build_dmg] Bundling standalone Python ${PYTHON_VERSION} into Contents/Resources/python/"
fetch_verified "$PYTHON_SOURCE_URL" "$PYTHON_SHA256" "$WORK_DIR/python-standalone.tar.gz"
mkdir -p "$WORK_DIR/python-unpack"
tar -xzf "$WORK_DIR/python-standalone.tar.gz" -C "$WORK_DIR/python-unpack"
[ -x "$WORK_DIR/python-unpack/python/bin/python3" ] || { echo "[build_dmg] bundled Python missing bin/python3" >&2; exit 1; }
rm -rf "$APP/Contents/Resources/python"
ditto "$WORK_DIR/python-unpack/python" "$APP/Contents/Resources/python"
chmod +x "$APP/Contents/Resources/python/bin/python3"
echo "[build_dmg] Bundled Python size: $(du -sh "$APP/Contents/Resources/python" | awk '{print $1}')"

# Verify every Mach-O executable/dylib in the app:
#  - LC_BUILD_VERSION minos / LC_VERSION_MIN_MACOSX <= 13.0
#  - no /opt/homebrew references in load commands or rpaths
check_macos_compat() {
  app="$1"
  bad=0
  checked=0
  while IFS= read -r -d '' f; do
    kind="$(file -b "$f" 2>/dev/null || true)"
    case "$kind" in
      *Mach-O*) ;;
      *) continue ;;
    esac
    checked=$((checked + 1))
    minos="$(otool -l "$f" 2>/dev/null | awk '
      $1 == "cmd" && $2 == "LC_BUILD_VERSION" { mode = "build"; next }
      $1 == "cmd" && $2 == "LC_VERSION_MIN_MACOSX" { mode = "min"; next }
      mode == "build" && $1 == "minos" { print $2; exit }
      mode == "min" && $1 == "version" { print $2; exit }
    ')"
    if [ -z "$minos" ]; then
      echo "[build_dmg] ERROR: cannot determine minos for $f" >&2
      bad=1
      continue
    fi
    ver_major="${minos%%.*}"
    ver_rest="${minos#*.}"
    ver_minor="${ver_rest%%.*}"
    case "$ver_major" in ''|*[!0-9]*) echo "[build_dmg] ERROR: bad minos '$minos' for $f" >&2; bad=1; continue;; esac
    case "$ver_minor" in ''|*[!0-9]*) ver_minor=0;; esac
    if [ "$ver_major" -gt 13 ] || { [ "$ver_major" -eq 13 ] && [ "$ver_minor" -gt 0 ]; }; then
      echo "[build_dmg] ERROR: $f minos $minos exceeds ${MIN_MACOS}" >&2
      bad=1
    fi
    if otool -L "$f" 2>/dev/null | grep -F "/opt/homebrew" >/dev/null 2>&1 \
       || otool -l "$f" 2>/dev/null | grep -F "/opt/homebrew" >/dev/null 2>&1; then
      echo "[build_dmg] ERROR: $f references /opt/homebrew" >&2
      bad=1
    fi
  done < <(find "$app" -type f -print0)
  if [ "$checked" -le 0 ]; then
    echo "[build_dmg] ERROR: no Mach-O files found to verify in $app" >&2
    return 1
  fi
  if [ "$bad" -ne 0 ]; then
    return 1
  fi
  echo "[build_dmg] Compatibility check passed: $checked Mach-O files, minos <= ${MIN_MACOS}, no /opt/homebrew"
}

echo "[build_dmg] Checking minos and Homebrew references..."
check_macos_compat "$APP" || { echo "[build_dmg] Compatibility check failed; refusing to create DMG." >&2; exit 1; }

echo "[build_dmg] Ad-hoc signing THub.app..."
codesign --force --deep --sign - "$APP"
codesign --verify --deep --strict "$APP"

ln -s /Applications "$STAGE_DIR/Applications"

echo "[build_dmg] Creating DMG: $OUT_DMG"
hdiutil create -volname "THub ${VERSION}" -srcfolder "$STAGE_DIR" -ov -format UDZO "$OUT_DMG"
hdiutil verify "$OUT_DMG"
ls -lh "$OUT_DMG"
