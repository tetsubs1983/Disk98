"""GUI の通しテスト。 python test_gui.py [スクリーンショット保存先]   設定やクリップボードの実物は使わない。"""
import os
import shutil
import sys
import tempfile
import time

shot = sys.argv[1] if len(sys.argv) > 1 else None
from PyQt6.QtCore import QMimeData, QPointF, QSettings, Qt, QUrl
from PyQt6.QtGui import QDropEvent
from PyQt6.QtWidgets import QApplication, QMessageBox

import disk98
from d98core import fat, images
from d98core.fat import format_floppy
from test_core import make_fat_hd, nhd

app = QApplication(sys.argv[:1])
if disk98.osdep.ui_font():
    app.setFont(disk98.osdep.ui_font())
tmp = tempfile.mkdtemp(prefix="d98test-")
log = []
disk98.MainWindow.error = lambda s, t: log.append(t)
disk98.MainWindow.ask = lambda s, t, *a: log.append(t) or True
QMessageBox.information = staticmethod(lambda *a, **k: log.append(a[2]))


class Clip:
    md = None
    def setMimeData(self, m): self.md = m
    def mimeData(self): return self.md
    def clear(self): self.md = QMimeData()


clip = Clip()
QApplication.clipboard = staticmethod(lambda: clip)


def pump(n=5):
    for _ in range(n):
        app.processEvents()
        time.sleep(0.01)


def put(name, data):
    p = os.path.join(tmp, name)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as f:
        f.write(data)
    return p


def names(w):
    return [e.name for e in w.model.rows]


w = disk98.MainWindow(QSettings(os.path.join(tmp, "s.ini"), QSettings.Format.IniFormat))
w.show()
pump()
if shot:
    w.grab().save(os.path.join(shot, "empty.png"))
geo = (77, 2, 8, 1024)
fd = os.path.join(tmp, "ゲーム.d88")
w.create_disk(fd, lambda: images.build_floppy("d88", geo, format_floppy(geo, "GAME"), "GAME"))
assert w.vol and w.vol.label() == "GAME", log
hgeo = (600, 8, 17, 512)
body, _ = make_fat_hd(*hgeo, 1, 16, 1024, 2, 0x11)
hd = put("dos.nhd", nhd(body, *hgeo))

# 取り込み (フォルダ込み・名前の短縮・日本語)
readme = "PC-98 用テキスト\r\nソ表能 ﾊﾝｶｸ\r\n".encode("cp932") * 5
src = [put("src/README.DOC", readme), put("src/とても長いファイル名です.txt", b"x"), put("src/GAME.EXE", os.urandom(40000))]
put("src/DATA/SUB/A.BIN", os.urandom(3000))
put("src/DATA/MUS.M", b"mus")
assert w.import_paths(src + [os.path.join(tmp, "src", "DATA")], w.vol, ())
assert names(w) == ["DATA", "GAME.EXE", "README.DOC", "とても~1.TXT"], names(w)
assert any("とても長い" in t for t in log)
assert len([f for f in os.listdir(tmp) if f.endswith(".bak")]) == 1
w.select_names(["README.DOC"])
pump()
assert "ソ表能" in w.preview.text.toPlainText()
if shot:
    w._find_item(w.vol, ("DATA", "SUB"))
    w.tree.expandAll()
    pump()
    w.grab().save(os.path.join(shot, "main.png"))

# 移動・戻る・上へ
w.navigate(w.vol, ("DATA",))
assert names(w) == ["SUB", "MUS.M"]
w.go_up()
assert w.path == () and [e.name for e in w.selected()] == ["DATA"]
w.go_hist(-1)
assert w.path == ("DATA",)
w.navigate(w.vol, ())

# 改名 (実際の編集欄を通す)・新規フォルダ・属性
w.select_names(["GAME.EXE"])
i = w.view.selectionModel().selectedRows()[0]
w.model.setData(i, "main.exe")
pump()
assert "MAIN.EXE" in names(w)
w.new_folder()
pump()
assert "NEWDIR" in names(w)
w.view.closePersistentEditor(w.view.currentIndex())
w.refresh()
w.select_names(["MAIN.EXE"])
w.set_attr(1, True)
assert w.selected()[0].attr & 1

# コピー → 別ディスク (NHD) へ貼り付け
w.select_names(["DATA", "README.DOC"])
w.copy_selected(False)
fdvol = w.vol
w.open_paths([hd])
assert w.vol is not fdvol and w.vol.bits == 16
w.paste()
assert names(w) == ["DATA", "README.DOC"], (names(w), log)
assert w.vol.read_file(w.vol.find(0, "README.DOC")) == readme

# 切り取り → 同じディスク内の貼り付け = 移動
w.select_names(["README.DOC"])
w.copy_selected(True)
w.navigate(w.vol, ("DATA",))
w.paste()
assert names(w) == ["SUB", "MUS.M", "README.DOC"]
w.go_up()
assert names(w) == ["DATA"]

# 切り取り → 別ディスク = 取り込んで元を消す
w.navigate(w.vol, ("DATA",))
w.select_names(["MUS.M"])
w.copy_selected(True)
hdvol = w.vol
w.navigate(fdvol, ("NEWDIR",))
w.paste()
assert names(w) == ["MUS.M"] and not hdvol.find(w.resolve(hdvol, ("DATA",)), "MUS.M")

# 外部からのドロップ (フォルダの上へ)
w.navigate(fdvol, ())
md = QMimeData()
md.setUrls([QUrl.fromLocalFile(put("drop/D1.TXT", b"d1"))])


def drop(md, name):
    r = names(w).index(name) if name else -1
    pos = QPointF(w.view.visualRect(w.model.index(r, 0)).center()) if name else QPointF(20, w.view.viewport().height() - 5)
    A = Qt.DropAction
    ev = QDropEvent(pos, A.CopyAction | A.MoveAction, md, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    w.view.dropEvent(ev)
    pump()


drop(md, "NEWDIR")
assert fdvol.find(w.resolve(fdvol, ("NEWDIR",)), "D1.TXT")
# 内部ドラッグ = 移動
w.select_names(["README.DOC"])
md2, w.drag_src = w._mime()
drop(md2, "NEWDIR")
w.drag_src = None
assert "README.DOC" not in names(w) and fdvol.find(w.resolve(fdvol, ("NEWDIR",)), "README.DOC")

# ツリーからのドラッグ: 実際のマウス操作で始め、OS のドラッグだけ差し替える
from PyQt6.QtCore import QPoint
from PyQt6.QtTest import QTest

started, held = [], [True]


class FakeDrag:
    def __init__(self, src): pass
    def setMimeData(self, m): self.md = m
    def setPixmap(self, p): assert not p.isNull()
    def exec(self, actions, default): started.append((self.md, w.drag_src, actions, w.path)) or on_drag(self.md)


on_drag = lambda md: None
disk98.QDrag = FakeDrag
disk98.MainWindow._button_down = staticmethod(lambda: held[0])


def tree_drag(v, path):
    it = w._find_item(v, path)
    w.tree.scrollToItem(it)
    pump()
    vp, c = w.tree.viewport(), w.tree.visualItemRect(it).center()
    QTest.mousePress(vp, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, c)
    for k in (4, 12, 25):
        e = disk98.QEvent
        from PyQt6.QtGui import QMouseEvent
        pos = QPointF(c + QPoint(k, 0))
        QApplication.sendEvent(vp, QMouseEvent(e.Type.MouseMove, pos, QPointF(vp.mapToGlobal(pos.toPoint())),
                                               Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton,
                                               Qt.KeyboardModifier.NoModifier))
    QTest.mouseRelease(vp, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, c + QPoint(25, 0))
    pump()


def tree_drop(md, v, path):
    """ツリーの項目の上へ落とす。受け付けたかを返す。"""
    it = up = w._find_item(v, path)
    while up := up.parent():            # scrollToItem が親を開くかは環境によるので、先に開いておく
        up.setExpanded(True)
    w.tree.scrollToItem(it)
    pump()
    A = Qt.DropAction
    ev = QDropEvent(QPointF(w.tree.visualItemRect(it).center()), A.CopyAction | A.MoveAction, md,
                    Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    ev.setAccepted(False)
    w.tree.dropEvent(ev)
    return ev.isAccepted()


w.navigate(fdvol, ("NEWDIR",))
tree_drag(fdvol, ("DATA",))
assert len(started) == 1 and started[0][3] == ("NEWDIR",) and w.path == ("NEWDIR",)     # 右側の表示は変わらない
assert w.tree.currentItem() is w._find_item(fdvol, ("NEWDIR",))
got = started[0][0].urls()[0].toLocalFile()
assert os.path.basename(got) == "DATA" and os.path.getsize(os.path.join(got, "SUB", "A.BIN")) == 3000
assert started[0][2] & Qt.DropAction.MoveAction
# ディスク全体 = イメージ名のフォルダにまとまる。複写だけ
tree_drag(hdvol, ())
got = started[1][0].urls()[0].toLocalFile()
assert os.path.basename(got) == "dos" and os.listdir(got) == ["DATA"] and started[1][2] == Qt.DropAction.CopyAction
# 準備中にボタンを離したら始めない。やり直しでは準備済みのものを使う
held[0] = False
tree_drag(fdvol, ("DATA",))
assert len(started) == 2
kept = w.prepared[1]
held[0] = True
tree_drag(fdvol, ("DATA",))
assert len(started) == 3 and w.prepared[1] is kept
# ふつうのクリックは、離したときに移動する
it = w._find_item(fdvol, ("DATA",))
c = w.tree.visualItemRect(it).center()
QTest.mousePress(w.tree.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, c)
assert w.path == ("NEWDIR",)
QTest.mouseRelease(w.tree.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, c)
assert w.path == ("DATA",)
# ツリーの中での移動。表示中のフォルダが動いたら付いていく。自分の中へは落とせない
res = []
on_drag = lambda md: res.append(tree_drop(md, fdvol, ("DATA", "SUB")))
tree_drag(fdvol, ("DATA",))
assert res == [False] and w.path == ("DATA",)
on_drag = lambda md: res.append(tree_drop(md, fdvol, ("NEWDIR",)))
tree_drag(fdvol, ("DATA",))
assert res == [False, True] and w.path == ("NEWDIR", "DATA"), (res, w.path)
on_drag = lambda md: res.append(tree_drop(md, fdvol, ()))
tree_drag(fdvol, ("NEWDIR", "DATA"))
assert res[-1] and w.path == ("DATA",)
# 別のディスクへは複写。ディスク全体を自分自身へは落とせない
on_drag = lambda md: res.append(tree_drop(md, hdvol, ("DATA",)))
tree_drag(fdvol, ("NEWDIR",))
assert res[-1] and hdvol.find(w.resolve(hdvol, ("DATA",)), "NEWDIR") and fdvol.find(0, "NEWDIR")
on_drag = lambda md: res.append(tree_drop(md, fdvol, ("NEWDIR",)))
tree_drag(fdvol, ())
assert not res[-1]
# Windows からツリーのフォルダへ
md = QMimeData()
md.setUrls([QUrl.fromLocalFile(put("drop/D2.TXT", b"d2"))])
assert tree_drop(md, fdvol, ("DATA", "SUB"))
pump()
assert fdvol.find(w.resolve(fdvol, ("DATA", "SUB")), "D2.TXT")
assert fdvol.check() == [] and hdvol.check() == []
w.navigate(fdvol, ())

# 取り出し
out = os.path.join(tmp, "out")
os.mkdir(out)
w.export_to(list(w.model.rows), out)
assert open(os.path.join(out, "NEWDIR", "README.DOC"), "rb").read() == readme
assert open(os.path.join(out, "MAIN.EXE"), "rb").read() == open(src[2], "rb").read()

# 削除・検査
w.select_names(["DATA", "MAIN.EXE"])
w.delete_selected()
assert names(w) == ["NEWDIR", "とても~1.TXT"]
assert fdvol.check() == [] and hdvol.check() == []

# 入りきらない取り込みは何も変えない
before = open(fd, "rb").read()
n = len(log)
assert not w.import_paths([put("a1.bin", bytes(700000)), put("a2.bin", bytes(549000))], fdvol, ())
assert len(log) == n + 1 and open(fd, "rb").read() == before and names(w) == ["NEWDIR", "とても~1.TXT"], log[n:]

# 他のソフトによる変更を検知して読み直す
w.navigate(fdvol, ("NEWDIR",))
v2 = disk98.Mount(fd).vols[0][1]
v2.write_file(0, "BYEMU.TXT", b"!")
w.detect_changes()
assert w.path == ("NEWDIR",) and w.vol is not fdvol
w.go_up()
assert "BYEMU.TXT" in names(w)

# 他のソフトが使用中で読み直せないときは、閉じずに待つ
def busy_load():
    raise PermissionError(13, "使用中")


m = w.vol.mount
disk98.Mount(fd).vols[0][1].write_file(0, "LATER.TXT", b"!")
m.load = busy_load
n = len(log)
w.detect_changes()
assert m in w.mounts and "LATER.TXT" not in names(w) and len(log) == n, log[n:]
assert not w.prepare_write(w.vol) and "使用中" in str(log[-1]), log[n:]
del m.load
w.detect_changes()
assert "LATER.TXT" in names(w)

# 形式を選んで保存: 表せない形式は選べず、理由が出る
dlg = disk98.SaveAsDialog(w, w.vol.img, "a.d88")
rows = {it.data(0, Qt.ItemDataRole.UserRole)[0]: it for it in map(dlg.list.topLevelItem, range(dlg.list.topLevelItemCount()))}
assert set(rows) == set(images.FD_SAVE) and not any(it.isDisabled() for it in rows.values())
dlg.list.setCurrentItem(rows["dcp"])
assert dlg.kind == "dcp" and [dlg.ext.itemText(i) for i in range(dlg.ext.count())] == [".dcp", ".dcu"] and dlg.ok.isEnabled()
if shot:
    dlg.show()
    app.processEvents()
    dlg.grab().save(os.path.join(shot, "saveas.png"))
dlg.deleteLater()
picked = os.path.join(tmp, "picked.dcu")


def choose(self):
    self.list.setCurrentItem(next(self.list.topLevelItem(i) for i in range(self.list.topLevelItemCount())
                                  if self.list.topLevelItem(i).data(0, Qt.ItemDataRole.UserRole)[0] == "dcp"))
    self.ext.setCurrentIndex(1)
    self.reopen.setChecked(True)
    return disk98.QDialog.DialogCode.Accepted


real = disk98.SaveAsDialog.exec, disk98.QFileDialog.getSaveFileName
disk98.SaveAsDialog.exec = choose
disk98.QFileDialog.getSaveFileName = staticmethod(lambda *a: (picked, ""))
back = w.vol
w.convert()
disk98.SaveAsDialog.exec, disk98.QFileDialog.getSaveFileName = real
assert w.vol.mount.path == picked and "BYEMU.TXT" in names(w), log
w._unmount(w.vol.mount)
w.navigate(back, ())

# 形式変換して開く・閉じる
conv = os.path.join(tmp, "conv.fdi")
assert w.convert_to(w.vol.img, conv)
w.open_paths([conv])
assert "BYEMU.TXT" in names(w)
w.open_paths([hd])
assert w.convert_to(w.vol.img, os.path.join(tmp, "conv.hdi"))

# 複数ディスク入り D88 と開けないファイル
one = images.build_floppy("d88", geo, format_floppy(geo), "DISK A")
w.open_paths([put("multi.d88", one + images.build_floppy("d88", geo, bytes(1261568), "USER") + one)])
assert len(w._current_mount().vols) == 2 and len(w._current_mount().errors) == 1
n = len(log)
game = put("game.hdm", b"\xEB\x10" + os.urandom(1261566))
w.open_paths([put("bad.d88", b"zzz"), game])      # 直せないものは理由だけ出す
assert len(log) == n + 2 and "修復は行いません" in log[-1], log[n:]

# 開けないディスクの修復: やめる / コピー / 元を直す
answers, dialogs = [], []


def choose(self, p, diag):
    d = disk98.RepairDialog(self, p, diag, True)
    d.show()
    pump()
    dialogs.append(d.place.isChecked())
    if shot:
        d.grab().save(os.path.join(shot, f"repair{len(dialogs)}.png"))
    d.close()
    return answers.pop(0)


disk98.MainWindow.choose_repair = choose
blank = put("blank.nhd", nhd(bytes(600 * 8 * 17 * 512), *hgeo))
count = len(w.mounts)
answers[:] = [None]
w.open_paths([blank])
assert len(w.mounts) == count and not any(open(blank, "rb").read()[512:])
answers[:] = [True]
w.open_paths([blank])
assert w.vol.mount.path == blank and w.vol.bits == 16 and names(w) == []
assert w.import_paths([src[0]], w.vol, ()) and names(w) == ["README.DOC"]
w.close_current()
broken = bytearray(open(hd, "rb").read())
broken[1024:1536] = bytes(512)
bp = put("broken.nhd", broken)
answers[:] = [False]
w.open_paths([bp])
assert w.vol.mount.path.endswith("broken_修復.nhd") and "DATA" in names(w)
assert open(bp, "rb").read() == broken
w.close_current()
assert dialogs == [True, True, False], dialogs     # 空のディスクは元を直す、データ入りはコピーが初期値
for f in ("blank.nhd", "broken_修復.nhd"):
    w.library.remove([os.path.join(tmp, f)])
# 複数枚のうち 1 枚だけ空: 開いたまま直せる
m = next(m for m in w.mounts if m.path.endswith("multi.d88"))
w._show_mount(m)
assert w.a_repair.isEnabled()
answers[:] = [True]
w.repair_current()
assert len(m.vols) == 3 and not m.errors and not w.a_repair.isEnabled()
pump()
if shot:
    w.navigate(w.mounts[0].vols[0][1], ())
    pump()
    w.grab().save(os.path.join(shot, "multi.png"))
# ディスク一覧: 隠れたファイル一覧へ操作が届かない・ツリーから戻れる・吹き出しが出ない
w.navigate(w.mounts[0].vols[0][1], ())
w.view.selectAll()
w.show_library(True)
assert w.stack.currentIndex() == 0 and w.preview.isHidden()
assert not any(a.isEnabled() for a in (w.a_delete, w.a_rename, w.a_cut, w.a_paste, w.a_copy, w.a_close, w.a_mkdir))
w.tree.itemClicked.emit(w.tree.currentItem(), 0)
assert w.stack.currentIndex() == 1 and w.a_mkdir.isEnabled() and not w.preview.isHidden()


def tips(it):
    return it.toolTip(0) + "".join(tips(it.child(i)) for i in range(it.childCount()))


assert not "".join(tips(w.tree.topLevelItem(i)) for i in range(w.tree.topLevelItemCount()))
assert w.model.data(w.model.index(0, 0), Qt.ItemDataRole.ToolTipRole) is None
while w.mounts:
    w.close_current()
assert w.vol is None and w.stack.currentIndex() == 0
want = [x["path"] for x in w.library.items]
assert want[0] == os.path.join(tmp, "multi.d88") and set(want) == {fd, hd, conv, picked, os.path.join(tmp, "multi.d88")}, want
w.close()

# 再起動しても一覧が残り、そこから開ける。無いファイルは外せる
w = disk98.MainWindow(QSettings(os.path.join(tmp, "s.ini"), QSettings.Format.IniFormat))
w.show()
lib = w.library
assert [x["path"] for x in lib.items] == want and lib.items[-1]["kind"]
os.remove(conv)
lib.check_files()
for _ in range(50):
    pump(1)
    if lib.missing:
        break
assert lib.missing == {conv}
if shot:
    pump()
    w.grab().save(os.path.join(shot, "library.png"))
lib.search.setText("ゲーム")
lib._open_from_search()
assert w.vol.mount.path == fd and "BYEMU.TXT" in names(w)
lib.search.clear()
w.open_library([conv])
assert conv not in [x["path"] for x in lib.items]
w.show_library(True)
lib.table.clearSelection()
next(t for t in map(lib.table.topLevelItem, range(lib.table.topLevelItemCount())) if t.text(0) == "dos.nhd").setSelected(True)
lib.remove_selected()
assert len(lib.items) == 3 and os.path.exists(hd)
w.close()

# 1.0 の「最近使ったディスク」を引き継ぐ
q = QSettings(os.path.join(tmp, "old.ini"), QSettings.Format.IniFormat)
q.setValue("recent", [fd, hd])
w = disk98.MainWindow(q)
assert [x["path"] for x in w.library.items] == [fd, hd]
w.close()
del q
shutil.rmtree(tmp, ignore_errors=True)
assert not os.path.exists(w.tmp)
print("GUI テスト成功")
