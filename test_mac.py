"""Mac 向けの動作のテスト。Mac 以外でも、Mac のつもりで動かして確かめる。 python test_mac.py"""
import os
import re
import sys
import tempfile

import osdep

osdep.MAC = True
from PyQt6.QtCore import QEvent, QSettings, Qt
from PyQt6.QtGui import QColor, QImage, QKeyEvent, QPainter

import disk98
from d98core import images
from d98core.fat import format_floppy

app = osdep.App(sys.argv[:1])
log = []
disk98.MainWindow.error = lambda s, t: log.append(t)
disk98.MainWindow.ask = lambda s, t, *a: log.append(t) or True
disk98.QMessageBox.information = staticmethod(lambda *a, **k: log.append(a[2]))

# 画面で使う番号には全部、空でない絵がある
src = open(disk98.__file__, encoding="utf-8").read()
codes = {int(x, 16) for x in re.findall(r"0xE[0-9A-F]{3}\b", src)}
assert codes and codes == set(osdep.SHAPES), codes ^ set(osdep.SHAPES)
for c in codes:
    im = QImage(48, 48, QImage.Format.Format_ARGB32)
    im.fill(0)
    p = QPainter(im)
    osdep.draw_shape(p, c, QColor("black"), 48)
    p.end()
    assert any(im.pixelColor(x, y).alpha() for x in range(48) for y in range(48)), hex(c)

with tempfile.TemporaryDirectory() as tmp:
    geo = (77, 2, 8, 1024)
    fd = os.path.join(tmp, "a.d88")
    images.write_new_file(fd, images.build_floppy("d88", geo, format_floppy(geo, ""), ""))
    w = disk98.MainWindow(QSettings(os.path.join(tmp, "s.ini"), QSettings.Format.IniFormat))
    w.show()

    # ウィンドウより先に届いたファイルも、処理中に届いたファイルも、あとで開く
    app.waiting.append(fd)
    app.open_waiting()
    assert not w.mounts
    app.window, w.busy = w, True
    app.open_waiting()
    assert not w.mounts and app.waiting
    w.busy = False
    app.open_waiting()
    assert len(w.mounts) == 1 and not app.waiting
    w.open_paths([os.path.join(tmp, "A.D88")] if os.path.exists(os.path.join(tmp, "A.D88")) else [fd])
    assert len(w.mounts) == 1

    # 分解された濁点の名前をまとめ、Mac が作るファイルは入れない
    d = os.path.join(tmp, "DATA")
    os.mkdir(d)
    for n in (".DS_Store", "._B.TXT", "B.TXT", "\u30b1\u3099\u30fc\u30e0.TXT"):
        with open(os.path.join(d, n), "wb") as f:
            f.write(b"x")
    assert w.import_paths([d], w.vol, ()), log
    w.navigate(w.vol, ("DATA",))
    assert [e.name for e in w.model.rows] == ["B.TXT", "\u30b2\u30fc\u30e0.TXT"], [e.name for e in w.model.rows]
    assert not any("使える名前" in t for t in log), log

    # Command+Delete は削除、Delete だけなら上へ
    def press(mod):
        w.view.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Backspace, mod))
    w.select_names(["B.TXT"])
    press(Qt.KeyboardModifier.ControlModifier)
    assert [e.name for e in w.model.rows] == ["\u30b2\u30fc\u30e0.TXT"]
    press(Qt.KeyboardModifier.NoModifier)
    assert w.path == ()

    assert osdep.menu_title("編集(&E)") == "編集"
    if sys.platform == "darwin":
        assert osdep.button_down() in (True, False)
    if len(sys.argv) > 1:
        w.grab().save(os.path.join(sys.argv[1], "mac.png"))
    w.close()
print("Mac 向けのテスト成功")
