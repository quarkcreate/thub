#!/usr/bin/env bash
set -euo pipefail

# Build a self-bootstrapping macOS arm64 THub.app + .dmg with lightweight runtime embedded.
REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TAURI_DIR="$REPO_ROOT/desktop/src-tauri"
VERSION="$(tr -d '[:space:]' < "$REPO_ROOT/VERSION")"
APP_SRC="${1:-/Users/quark/Applications/THub.app}"
OUT_DMG="${2:-/tmp/THub-${VERSION}-macOS-arm64.dmg}"
STAGE_DIR="/tmp/thub-dmg-stage-${VERSION}"

export PATH="$HOME/.cargo/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"

echo "[build_dmg] Building tmuxhub-desktop v${VERSION}..."
(cd "$TAURI_DIR" && cargo build --release)

echo "[build_dmg] Staging THub.app..."
rm -rf "$STAGE_DIR" "$OUT_DMG"
mkdir -p "$STAGE_DIR"
ditto "$APP_SRC" "$STAGE_DIR/THub.app"

APP="$STAGE_DIR/THub.app"
cp "$TAURI_DIR/target/release/tmuxhub-desktop" "$APP/Contents/MacOS/tmuxhub-desktop"
/usr/libexec/PlistBuddy -c "Set :CFBundleShortVersionString ${VERSION}" -c "Set :CFBundleVersion ${VERSION}" "$APP/Contents/Info.plist"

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

echo "[build_dmg] Ad-hoc signing THub.app..."
codesign --force --deep --sign - "$APP"
codesign --verify --deep --strict "$APP"

ln -s /Applications "$STAGE_DIR/Applications"

echo "[build_dmg] Creating DMG: $OUT_DMG"
hdiutil create -volname "THub ${VERSION}" -srcfolder "$STAGE_DIR" -ov -format UDZO "$OUT_DMG"
hdiutil verify "$OUT_DMG"
ls -lh "$OUT_DMG"
