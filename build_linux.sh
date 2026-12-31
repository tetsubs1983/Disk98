#!/bin/bash
# Disk98 の Linux 版のビルド: PyInstaller → .tar.gz と .deb
# 使い方: ./build_linux.sh 1.6.0     (pip install PyQt6 pyinstaller が必要。ビルドした環境より古い glibc では動かない)
set -euo pipefail
cd "$(dirname "$0")"
VERSION="${1:?バージョンを指定してください (例: ./build_linux.sh 1.6.0)}"
grep -qF "\"Disk98\", \"$VERSION\"" disk98.py || { echo "disk98.py の VERSION が $VERSION ではありません" >&2; exit 1; }
python3 -m PyInstaller --noconfirm --onedir --windowed --name Disk98 \
    --add-data "$PWD/assets/Disk98.ico:assets" --add-data "$PWD/licenses:licenses" --add-data "$PWD/LICENSE:licenses" \
    --distpath dist --workpath build --specpath build/spec-linux \
    --exclude-module tkinter --exclude-module numpy --exclude-module PIL \
    --exclude-module PyQt6.QtNetwork --exclude-module PyQt6.QtQml --exclude-module PyQt6.QtQuick \
    --exclude-module PyQt6.QtWebEngineCore --exclude-module PyQt6.QtMultimedia \
    --exclude-module PyQt6.QtPdf --exclude-module PyQt6.QtSvg \
    disk98.py
tar -C dist --owner=0 --group=0 -czf "dist/Disk98_${VERSION}_linux_$(uname -m).tar.gz" Disk98

ARCH="$(dpkg --print-architecture)"
D=build/deb
rm -rf "$D"
mkdir -p "$D/DEBIAN" "$D/opt" "$D/usr/bin" "$D/usr/share/applications" "$D/usr/share/icons/hicolor/256x256/apps" \
    "$D/usr/share/doc/disk98"
cp -a dist/Disk98 "$D/opt/disk98"
ln -s /opt/disk98/Disk98 "$D/usr/bin/disk98"
cp installer/disk98.desktop "$D/usr/share/applications/"
cp assets/Disk98.png "$D/usr/share/icons/hicolor/256x256/apps/disk98.png"
cp licenses/README.txt "$D/usr/share/doc/disk98/copyright"
chmod -R u+rwX,go+rX,go-w "$D"
cat > "$D/DEBIAN/control" <<CONTROL
Package: disk98
Version: $VERSION
Architecture: $ARCH
Maintainer: tetsubs1983 <123811781+tetsubs1983@users.noreply.github.com>
Installed-Size: $(du -sk "$D/opt" | cut -f1)
Depends: libc6 (>= $(ldd --version | sed -n '1s/.* //p')), libegl1, libgl1, libfontconfig1, libdbus-1-3, libxkbcommon0, libxkbcommon-x11-0, libxcb-cursor0
Recommends: fonts-noto-cjk, xdg-utils
Section: utils
Priority: optional
Homepage: https://github.com/tetsubs1983/Disk98
Description: PC-98 virtual disk filer
 Browse, read and write PC-98 emulator disk images (D88, FDI, HDI, NHD, ...).
CONTROL
dpkg-deb --root-owner-group --build "$D" "dist/disk98_${VERSION}_${ARCH}.deb"
