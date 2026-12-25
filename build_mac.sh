#!/bin/bash
# Disk98 の Mac 版のビルド: アイコン生成 → PyInstaller (.app) → .dmg
# 使い方: ./build_mac.sh 1.3.0     (pip install PyQt6 pyinstaller pillow が必要。動かした Mac と同じ CPU 用になる)
set -euo pipefail
cd "$(dirname "$0")"
VERSION="${1:?バージョンを指定してください (例: ./build_mac.sh 1.3.0)}"
grep -qF "\"Disk98\", \"$VERSION\"" disk98.py || { echo "disk98.py の VERSION が $VERSION ではありません" >&2; exit 1; }
mkdir -p build
python3 assets/make_icon.py
DISK98_VERSION="$VERSION" python3 -m PyInstaller --noconfirm --distpath dist --workpath build installer/Disk98-mac.spec
codesign --verify --deep --strict dist/Disk98.app

rm -rf build/dmg
mkdir build/dmg
ditto dist/Disk98.app build/dmg/Disk98.app
ln -s /Applications build/dmg/Applications
DMG="dist/Disk98_${VERSION}_mac_$(uname -m).dmg"
hdiutil create -volname Disk98 -srcfolder build/dmg -ov -format UDZO "$DMG"
echo "$DMG"
