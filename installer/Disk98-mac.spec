# Mac 用の PyInstaller 設定。build_mac.sh から使う。
import os
import re

root = os.path.dirname(SPECPATH)
version = os.environ["DISK98_VERSION"]
# 「このアプリケーションで開く」に出す拡張子は、Windows 版のインストーラーと同じにする
with open(os.path.join(SPECPATH, "Disk98.iss"), encoding="utf-8-sig") as f:
    exts = re.findall(r"Classes\\\.(\w+)\\OpenWithProgids", f.read())
assert exts

a = Analysis([os.path.join(root, "disk98.py")], pathex=[root],
             datas=[(os.path.join(root, "assets", "Disk98.ico"), "assets"),
                    (os.path.join(root, "licenses"), "licenses"), (os.path.join(root, "LICENSE"), "licenses")],
             excludes=["tkinter", "numpy", "PIL", "PyQt6.QtNetwork", "PyQt6.QtQml", "PyQt6.QtQuick",
                       "PyQt6.QtWebEngineCore", "PyQt6.QtMultimedia", "PyQt6.QtPdf", "PyQt6.QtSvg"])
exe = EXE(PYZ(a.pure), a.scripts, exclude_binaries=True, name="Disk98", console=False)
app = BUNDLE(
    COLLECT(exe, a.binaries, a.datas, name="Disk98"),
    name="Disk98.app",
    icon=os.path.join(root, "build", "Disk98.icns"),
    bundle_identifier="io.github.tetsubs1983.disk98",
    version=version,
    info_plist={
        "CFBundleVersion": version,
        "CFBundleDevelopmentRegion": "ja",
        "CFBundleLocalizations": ["ja"],
        "NSHighResolutionCapable": True,
        "CFBundleDocumentTypes": [{
            "CFBundleTypeName": "PC-98 ディスクイメージ",
            "CFBundleTypeExtensions": exts,
            "CFBundleTypeRole": "Editor",
            "LSHandlerRank": "Alternate",
        }],
    },
)
