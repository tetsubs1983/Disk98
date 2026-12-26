"""OS ごとの違い (Windows / macOS / Linux) をまとめたもの。"""
import os
import re
import subprocess
import sys
import unicodedata

from PyQt6.QtCore import QEvent, QPointF, QRectF, Qt, QTimer
from PyQt6.QtGui import QFont, QPen, QPolygonF
from PyQt6.QtWidgets import QApplication, QMessageBox

MAC = sys.platform == "darwin"
WINDOWS = sys.platform == "win32"
OS_NAME = "Mac" if MAC else "Windows" if WINDOWS else "Linux"
REVEAL_TEXT = "Finder で表示" if MAC else "エクスプローラーで場所を開く" if WINDOWS else "ファイルのある場所を開く"
# Finder に合わせて、Mac では Option を押しながらのドラッグを複写にする (Qt の Control は Mac では Command)
COPY_KEY = Qt.KeyboardModifier.AltModifier if MAC else Qt.KeyboardModifier.ControlModifier
# Windows と違う操作にするキー。ほかの Ctrl+ は Qt が Command に読み替える
MAC_KEYS = {"Alt+Left": "Ctrl+[", "Alt+Right": "Ctrl+]", "Alt+Up": "Ctrl+Up", "F5": "Ctrl+R"}


def keys(key):
    ks = key if isinstance(key, list) else [key]
    return [MAC_KEYS.get(k, k) for k in ks] if MAC else ks


def menu_title(text):
    """Mac のメニューには (F) のようなアクセスキーを付けない。"""
    return re.sub(r"\(&.\)", "", text) if MAC else text


def path_key(path):
    """同じファイルかを比べるための形。Mac の標準のディスクは大文字小文字と濁点の表し方を区別しない。"""
    return unicodedata.normalize("NFC", path).casefold() if MAC else os.path.normcase(path)


def is_junk(name):
    """macOS がフォルダーに自動で作るファイルか (取り込まない)。"""
    return MAC and (name in (".DS_Store", ".localized", "Icon\r", ".fseventsd", ".Spotlight-V100", ".Trashes",
                             ".TemporaryItems") or name.startswith("._"))


def reveal(path):
    if MAC:
        subprocess.Popen(["open", "-R", path])
    elif WINDOWS:
        subprocess.Popen(f'explorer /select,"{path}"')
    else:
        # PyInstaller が変えたライブラリの場所を、呼び出すソフトには引き継がない
        env = dict(os.environ)
        old = env.pop("LD_LIBRARY_PATH_ORIG", None)
        env.pop("LD_LIBRARY_PATH", None) if old is None else env.update(LD_LIBRARY_PATH=old)
        try:
            subprocess.Popen(["xdg-open", os.path.dirname(path)], env=env)
        except FileNotFoundError:
            QMessageBox.warning(None, "Disk98", f"フォルダーを開くソフト (xdg-open) がありません。\n\n{path}")


def ui_font():
    """画面の文字。Windows 以外はシステム標準のまま使う。"""
    return QFont("Yu Gothic UI", 9) if WINDOWS else None


def mono_font():
    f = QFont("MS Gothic")
    if MAC:
        f.setFamilies(["Osaka-Mono", "Menlo", "Hiragino Sans"])
    elif not WINDOWS:
        f.setFamilies(["Noto Sans Mono CJK JP", "IPAGothic", "VL Gothic", "TakaoGothic", "monospace"])
    f.setStyleHint(QFont.StyleHint.Monospace)
    f.setPointSize(12 if MAC else 10)
    return f


_cg = None


def button_down():
    """マウスのボタンが今押されているか (Qt の記録ではなく実際の状態)。"""
    global _cg
    import ctypes
    if sys.platform == "win32":
        key = ctypes.windll.user32.GetAsyncKeyState
        return bool((key(1) | key(2)) & 0x8000)
    if MAC:
        if _cg is None:
            _cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
            _cg.CGEventSourceButtonState.argtypes = (ctypes.c_int32, ctypes.c_uint32)
            _cg.CGEventSourceButtonState.restype = ctypes.c_bool
        return any(_cg.CGEventSourceButtonState(0, b) for b in (0, 1))
    return True


class App(QApplication):
    """Finder から開かれたファイルを受け取る (Mac では引数ではなくイベントで届く)。"""

    def __init__(self, argv):
        self.window, self.waiting = None, []
        super().__init__(argv)

    def event(self, ev):
        if ev.type() == QEvent.Type.FileOpen:
            if ev.file():
                self.waiting.append(ev.file())
                QTimer.singleShot(0, self.open_waiting)
            return True
        return super().event(ev)

    def open_waiting(self):
        """ウィンドウができて、ほかの処理や確認画面が終わってから開く。"""
        if not self.waiting or not self.window:
            return
        if self.window.busy or self.activeModalWidget():
            QTimer.singleShot(300, self.open_waiting)
            return
        files, self.waiting = self.waiting, []
        self.window.open_paths(files)


# --------------------------------------------------------------------------
# アイコン。Windows の標準フォントが無いときに、同じ番号の絵を線で描く。
# 24×24 の座標で、l=折れ線 r=角丸の四角 e=楕円 a=円弧 (角度は度)
# --------------------------------------------------------------------------
_DOC = ("l", 13, 3, 5, 3, 5, 21, 19, 21, 19, 9, 13, 3, 13, 9, 19, 9)
_FOLDER = ("l", 3, 19, 3, 5, 9, 5, 11, 8, 21, 8, 21, 19, 3, 19)
SHAPES = {
    0xE710: [("l", 12, 4, 12, 20), ("l", 4, 12, 20, 12)],                                   # 新規
    0xE8E5: [("l", 3, 19, 3, 5, 9, 5, 11, 8, 19, 8, 19, 11), ("l", 3, 19, 7, 11, 22, 11, 18, 19, 3, 19)],  # 開く
    0xE8F1: [("r", 4, 4, 4, 16, 1), ("r", 8, 4, 4, 16, 1), ("l", 14, 5, 17.5, 4, 21, 19, 17.5, 20, 14, 5)],  # 一覧
    0xE792: [("l", 4, 4, 16, 4, 20, 8, 20, 20, 4, 20, 4, 4), ("l", 8, 4, 8, 9, 15, 9, 15, 4),
             ("l", 7, 20, 7, 13, 17, 13, 17, 20)],                                          # 別の形式で保存
    0xE8BB: [("l", 5, 5, 19, 19), ("l", 19, 5, 5, 19)],                                     # 閉じる
    0xE72B: [("l", 20, 12, 4, 12), ("l", 11, 5, 4, 12, 11, 19)],                            # 戻る
    0xE72A: [("l", 4, 12, 20, 12), ("l", 13, 5, 20, 12, 13, 19)],                           # 進む
    0xE74A: [("l", 12, 20, 12, 4), ("l", 5, 11, 12, 4, 19, 11)],                            # 上へ
    0xE72C: [("a", 4, 4, 16, 16, 20, 300), ("l", 20, 3.5, 20, 9.5, 14, 9.5)],               # 更新
    0xE8B5: [("l", 12, 3, 12, 15), ("l", 7, 10, 12, 15, 17, 10), ("l", 4, 15, 4, 20, 20, 20, 20, 15)],  # 取り込む
    0xE8B7: [_FOLDER],                                                                      # フォルダー
    0xEDE1: [("l", 12, 15, 12, 3), ("l", 7, 8, 12, 3, 17, 8), ("l", 4, 15, 4, 20, 20, 20, 20, 15)],  # 取り出す
    0xE8F4: [_FOLDER, ("l", 12, 10.5, 12, 16.5), ("l", 9, 13.5, 15, 13.5)],                 # 新しいフォルダー
    0xE8AC: [("l", 4, 20, 5, 15, 16, 4, 20, 8, 9, 19, 4, 20), ("l", 13, 7, 17, 11)],        # 名前の変更
    0xE74D: [("l", 4, 6, 20, 6), ("l", 9, 6, 9, 3, 15, 3, 15, 6), ("l", 6, 6, 7, 21, 17, 21, 18, 6),
             ("l", 10, 10, 10, 17), ("l", 14, 10, 14, 17)],                                 # 削除
    0xE8C6: [("e", 4, 15, 5, 5), ("e", 15, 15, 5, 5), ("l", 8, 15.5, 17, 3), ("l", 16, 15.5, 7, 3)],  # 切り取り
    0xE8C8: [("r", 8, 3, 12, 14, 1.5), ("l", 8, 7, 4, 7, 4, 21, 16, 21, 16, 17)],           # コピー
    0xE77F: [("r", 5, 5, 14, 16, 1.5), ("r", 9, 3, 6, 4, 1), ("l", 9, 12, 15, 12), ("l", 9, 16, 15, 16)],  # 貼り付け
    0xE9D9: [("l", 2, 12, 7, 12, 10, 5, 14, 19, 17, 12, 22, 12)],                           # 検査
    0xE90F: [("l", 4, 20, 13, 11), ("a", 11, 3, 10, 10, 80, 290), ("l", 17, 3, 15, 7, 17, 9, 21, 7)],  # 修復
    0xE785: [("r", 5, 11, 14, 10, 1.5), ("a", 8, 3, 8, 10, 0, 180), ("l", 8, 8, 8, 11), ("l", 12, 15, 12, 17)],  # 解除
    0xE8A1: [_DOC, ("l", 8, 13, 16, 13), ("l", 8, 17, 16, 17)],                             # プレビュー
    0xE74E: [("l", 4, 4, 17, 4, 20, 7, 20, 20, 4, 20, 4, 4), ("r", 8, 4, 8, 5, 0), ("r", 7, 13, 10, 7, 0)],  # フロッピー
    0xEDA2: [("r", 3, 7, 18, 10, 1.5), ("l", 6, 13.5, 13, 13.5), ("e", 16.5, 12.5, 2, 2)],  # ハードディスク
    0xE721: [("e", 3, 3, 13, 13), ("l", 14.2, 14.2, 21, 21)],                                 # 検索
    0xE7B8: [("l", 3, 8, 12, 3, 21, 8, 21, 17, 12, 22, 3, 17, 3, 8, 12, 13, 21, 8), ("l", 12, 13, 12, 22)],      # 書庫
    0xE783: [("e", 3, 3, 18, 18), ("l", 12, 7, 12, 13.5), ("l", 12, 16.8, 12, 17)],         # エラー
}


def draw_shape(p, code, color, size):
    """p (QPainter) へ SHAPES の絵を size×size で描く。"""
    p.setRenderHint(p.RenderHint.Antialiasing)
    p.scale(size / 24, size / 24)
    p.setPen(QPen(color, 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    for kind, *v in SHAPES.get(code, ()):
        if kind == "l":
            p.drawPolyline(QPolygonF([QPointF(*v[i:i + 2]) for i in range(0, len(v), 2)]))
        elif kind == "r":
            p.drawRoundedRect(QRectF(*v[:4]), v[4], v[4])
        elif kind == "e":
            p.drawEllipse(QRectF(*v))
        else:
            p.drawArc(QRectF(*v[:4]), int(v[4] * 16), int(v[5] * 16))
