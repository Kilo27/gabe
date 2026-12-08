#!/bin/sh
# Build Gabe.app and a .dmg for macOS, then install the app into /Applications.
#   INSTALL=0 packaging/macos/build.sh  # build only
#   packaging/macos/build.sh            # signed with "Gabe Local Signing" if present (see make_signing_cert.sh), else ad-hoc
#   SIGN_ID="Developer ID Application: …" packaging/macos/build.sh   # signed for distribution
#   GABE_VERSION=0.2.0 packaging/macos/build.sh  # otherwise from git tags (packaging/version.py)
# Needs: Python venv with `pip install -e '.[desktop,gmail,build]'`, Node + npm.
# Gives dist/macos/Gabe.app, Gabe.dmg and Gabe-mac.zip (what install.sh and the updater download).
set -e
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"
PY="${PYTHON:-$ROOT/.venv/bin/python}"
if [ -z "$PYTHON" ] && [ ! -x "$PY" ]; then
  # In a git worktree the venv lives in the main checkout.
  MAIN="$(cd "$(git rev-parse --git-common-dir)/.." && pwd)"
  PY="$MAIN/.venv/bin/python"
fi
PY="$(command -v "$PY" || echo "$PY")"   # PYTHON may be a command name, e.g. python in CI
if [ ! -x "$PY" ]; then
  echo "error: no Python venv at $PY (set PYTHON=/path/to/python)" >&2
  exit 1
fi
OUT="$ROOT/dist/macos"

if [ ! -f packaging/google_oauth_client.json ]; then
  echo "warning: packaging/google_oauth_client.json is missing; Sign in with Google won't work in this build." >&2
fi

echo "→ build stamp"
# Version and channel from git tags; GABE_VERSION overrides the version.
V="$GABE_VERSION"
eval "$("$PY" packaging/version.py)"
if [ -n "$V" ]; then
  GABE_VERSION="$V"
  GABE_SHORT_VERSION="$(printf '%s' "$V" | sed -E 's/^([0-9]+[.][0-9]+[.][0-9]+).*/\1/')"
fi
export GABE_VERSION GABE_SHORT_VERSION GABE_CHANNEL
COMMIT="${GABE_COMMIT:-$(git rev-parse HEAD 2>/dev/null || true)}"
# gabe/_build.py: the commit the updater compares with GitHub, and the version people see.
"$PY" -m gabe.updater stamp "$COMMIT" "$GABE_VERSION" "$GABE_CHANNEL"
echo "  Gabe $GABE_VERSION ($GABE_CHANNEL)"

echo "→ front end"
(cd web && npm ci --silent && npm run build --silent)

echo "→ icon"
if command -v rsvg-convert >/dev/null 2>&1 || command -v magick >/dev/null 2>&1; then
  packaging/make_icons.sh >/dev/null
else  # the committed render of packaging/icon.svg
  mkdir -p packaging/build/icons && cp packaging/macos/Gabe.icns packaging/build/icons/Gabe.icns
fi

# macOS 26 layered icon (Default, Dark, Clear, Tinted) from packaging/macos/Gabe.icon, compiled into
# Assets.car for Gabe.spec. Needs Xcode 26+; without it the app ships Gabe.icns alone.
CAR="$ROOT/packaging/build/icons/car"
rm -rf "$CAR"
if [ "$(xcrun actool --version 2>/dev/null | sed -n '/short-bundle-version/{n;s/[^0-9]*\([0-9]*\).*/\1/p;}')" -ge 26 ] 2>/dev/null; then
  echo "→ layered icon"
  mkdir -p "$CAR"
  xcrun actool "$ROOT/packaging/macos/Gabe.icon" --compile "$CAR" --platform macosx --target-device mac \
    --minimum-deployment-target 12.0 --app-icon Gabe --output-partial-info-plist "$CAR/partial.plist" \
    --errors --warnings --output-format human-readable-text >"$CAR/actool.log" || { cat "$CAR/actool.log" >&2; exit 1; }
  [ -f "$CAR/Assets.car" ] || { cat "$CAR/actool.log" >&2; echo "error: actool wrote no Assets.car" >&2; exit 1; }
else
  echo "warning: Xcode 26+ not found; shipping Gabe.icns without the layered macOS 26 icon." >&2
fi

# Signing: a Developer ID (SIGN_ID) for distribution; otherwise the local "Gabe Local Signing"
# certificate (packaging/macos/make_signing_cert.sh), so every build keeps the same identity and
# macOS keeps Gabe's notification and Keychain permissions; ad-hoc only as a last resort.
LOCAL_ID="$(security find-identity -p codesigning 2>/dev/null | awk -F'"' '/Gabe Local Signing/ {print; exit}' | awk '{print $2}')"
[ -n "$SIGN_ID" ] || SIGN_ID="$LOCAL_ID"
case "$SIGN_ID" in
  # PyInstaller signs every library and binary inside the bundle first (hardened runtime,
  # timestamp), as notarisation needs; the app itself is signed again below.
  "Developer ID"*) export GABE_CODESIGN_ID="$SIGN_ID" ;;
  *) unset GABE_CODESIGN_ID ;;
esac

echo "→ app bundle"
"$PY" -m PyInstaller --noconfirm --clean --log-level WARN \
  --distpath "$OUT" --workpath "$ROOT/packaging/build/pyinstaller" packaging/macos/Gabe.spec

APP="$OUT/Gabe.app"
case "$SIGN_ID" in
  "Developer ID"*)
    echo "→ signing (Developer ID: $SIGN_ID)"
    codesign --force --options runtime --timestamp \
      --entitlements packaging/macos/entitlements.plist --sign "$SIGN_ID" "$APP" ;;
  "")
    echo "→ signing (ad-hoc; run packaging/macos/make_signing_cert.sh to keep permissions across builds)"
    codesign --force --deep --sign - "$APP" ;;
  *)
    echo "→ signing ($SIGN_ID)"
    codesign --force --deep --sign "$SIGN_ID" "$APP" ;;
esac
codesign --verify --deep --strict "$APP"

echo "→ disk image"
rm -f "$OUT/Gabe.dmg"
STAGE="$(mktemp -d)"
cp -R "$APP" "$STAGE/"
ln -s /Applications "$STAGE/Applications"
hdiutil create -quiet -volname Gabe -srcfolder "$STAGE" -ov -format UDZO "$OUT/Gabe.dmg"
rm -rf "$STAGE"
case "$SIGN_ID" in
  "Developer ID"*) codesign --force --timestamp --sign "$SIGN_ID" "$OUT/Gabe.dmg" ;;
esac

echo "→ zip"
rm -f "$OUT/Gabe-mac.zip"
ditto -c -k --keepParent "$APP" "$OUT/Gabe-mac.zip"

echo "Done: $APP"
echo "      $OUT/Gabe.dmg"
echo "      $OUT/Gabe-mac.zip"

# Install into /Applications, so the app outlives this checkout (dist/ is deleted with a worktree).
# INSTALL=0 skips this; INSTALL_DIR picks another folder (e.g. ~/Applications).
if [ "${INSTALL:-1}" != "0" ]; then
  DEST="${INSTALL_DIR:-/Applications}/Gabe.app"
  if pgrep -xq Gabe; then
    echo "→ quitting Gabe"
    osascript -e 'quit app "Gabe"' >/dev/null 2>&1 || true
    for _ in 1 2 3 4 5 6 7 8 9 10; do pgrep -xq Gabe || break; sleep 1; done
    pkill -x Gabe 2>/dev/null || true
  fi
  echo "→ installing to $DEST"
  mkdir -p "$(dirname "$DEST")"
  rm -rf "$DEST"
  ditto "$APP" "$DEST"
  codesign --verify --deep --strict "$DEST"
  echo "Installed: $DEST"
fi
