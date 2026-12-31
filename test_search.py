"""ファイル検索のテスト。 python test_search.py [スクリーンショット保存先]"""
import os
import sys
import tempfile
import time
import unittest

from PyQt6.QtCore import QSettings, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

import disk98
from d98core import images, search
from d98core.fat import format_floppy

app = QApplication(sys.argv[:1])
SHOT = sys.argv.pop(1) if len(sys.argv) > 1 and os.path.isdir(sys.argv[1]) else None


class Patterns(unittest.TestCase):
    def test_patterns(self):
        names = ["GAME.EXE", "GAME1.LZH", "GAME12.lzh", "README", "README.DOC", "ゲーム.TXT", "A.ZIP"]
        for text, want in (
                ("*.*", names), ("*", names), ("*.lzh", ["GAME1.LZH", "GAME12.lzh"]), (".LZH", ["GAME1.LZH", "GAME12.lzh"]),
                ("GAME?.*", ["GAME.EXE", "GAME1.LZH"]), ("GAME*", names[:3]), ("*.", ["README"]),
                ("README.*", ["README", "README.DOC"]), ("*.LZ?;*.zip", ["GAME1.LZH", "GAME12.lzh", "A.ZIP"]),
                ("*.exe　*.doc", ["GAME.EXE", "README.DOC"]), ("ame1", ["GAME1.LZH", "GAME12.lzh"]),
                ("＊．ＴＸＴ", []), ("＊．TXT", ["ゲーム.TXT"]), ("ケ\u3099ーム", ["ゲーム.TXT"]), ("[A-Z]*", [])):
            with self.subTest(text):
                m = search.matcher(text)
                self.assertEqual([n for n in names if m(n)], want)
        self.assertIsNone(search.matcher(" ; "))


class Screen(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.tmp, self.log = t.name, []
        for k, f in (("error", lambda s, t: self.log.append(t)), ("ask", lambda s, t, *a: True)):
            self.addCleanup(setattr, disk98.MainWindow, k, getattr(disk98.MainWindow, k))
            setattr(disk98.MainWindow, k, f)
        geo = (77, 2, 8, 1024)
        self.w = w = disk98.MainWindow(QSettings(os.path.join(self.tmp, "s.ini"), QSettings.Format.IniFormat))
        self.addCleanup(self.finish)
        w.show()
        self.assertFalse(w.a_find.isEnabled())
        for n in ("a.d88", "b.d88"):
            p = os.path.join(self.tmp, n)
            images.write_new_file(p, images.build_floppy("d88", geo, format_floppy(geo, ""), ""))
            w.open_paths([p])
            v = w.vol
            d = v.mkdir(v.mkdir(0, "GAMES"), "SUB")
            v.write_file(0, "ROOT.LZH", b"1" * 10)
            v.write_file(d, "DEEP.LZH", b"2" * 9)
            v.write_file(d, "DEEP.TXT", b"3")
        w.refresh()
        self.va, self.vb = (m.vols[0][1] for m in w.mounts)
        self.f = w.found

    def finish(self):
        self.w.close()
        self.w.mounts.clear()
        app.processEvents()

    def enter(self, text):
        self.w.find_files()
        self.w.addr.setText(text)
        QTest.keyClick(self.w.addr, Qt.Key.Key_Return)

    def find(self, text, scope=1):
        self.f.scope.setCurrentIndex(scope)
        self.enter(text)
        t = self.f.list
        return [(it.text(4), it.text(1), it.text(0)) for it in map(t.topLevelItem, range(t.topLevelItemCount()))]

    def test_scope_and_jump(self):
        w = self.w
        w.navigate(self.va, ())
        self.assertEqual(self.find("*.lzh"), [("a.d88", "\\", "ROOT.LZH"), ("a.d88", "\\GAMES\\SUB", "DEEP.LZH")])
        w.navigate(self.va, ("GAMES",))
        self.assertEqual(self.find("*.lzh", 0), [("a.d88", "\\GAMES\\SUB", "DEEP.LZH")])
        self.assertEqual(len(self.find("*.lzh", 2)), 4)
        self.assertEqual(len(self.find("*.*", 1)), 5)
        self.enter("")                      # 空なら検索をやめる
        self.assertEqual((w.query, w.path, w.stack.currentWidget()), (None, ("GAMES",), w.view))
        self.find("deep.txt", 2)
        if SHOT:
            self.find("*.lzh sub", 2)
            app.processEvents()
            self.w.grab().save(os.path.join(SHOT, "search.png"))
            self.find("deep.txt", 2)
        it = next(x for x in map(self.f.list.topLevelItem, range(2)) if x.text(4) == "b.d88")
        self.f.go(it)
        self.assertEqual((w.vol, w.path, [e.name for e in w.selected()]), (self.vb, ("GAMES", "SUB"), ["DEEP.TXT"]))

    def test_keys_and_sort(self):
        self.enter("*.lzh")
        self.assertEqual((self.f.list.topLevelItemCount(), len(self.f.list.selectedItems())), (2, 1))
        self.assertIs(self.w.stack.currentWidget(), self.f)
        self.assertEqual(self.w.preview.bytes, self.f.selected()[0][0].read_file(self.f.selected()[0][2]))
        self.f.list.sortByColumn(2, Qt.SortOrder.AscendingOrder)        # 9 と 10 を数として並べる
        self.assertEqual([self.f.list.topLevelItem(i).text(2) for i in range(2)], ["9", "10"])
        self.f.list.clearSelection()
        self.f.list.setCurrentItem(self.f.list.topLevelItem(0))
        QTest.keyClick(self.f.list, Qt.Key.Key_Return)
        self.assertEqual(self.w.path, ("GAMES", "SUB"))

    def test_changed_disk(self):
        """検索のあとで変わったディスクでは、古い場所を使わず探し直す。"""
        self.w.navigate(self.vb, ())
        self.find("*.lzh")
        time.sleep(0.05)        # Windows の更新日時は 16 ミリ秒ほどの刻みなので、別の時刻になるまで待つ
        self.vb.delete(self.vb.find(0, "ROOT.LZH"))
        self.w.refresh()
        self.assertEqual(self.f.list.topLevelItemCount(), 1)    # 更新で結果も新しくなる
        time.sleep(0.05)
        self.vb.delete(self.vb.find(self.vb.find(self.vb.find(0, "GAMES").cluster, "SUB").cluster, "DEEP.LZH"))
        self.f.go(self.f.list.topLevelItem(0))                  # まだ気付いていない変更でも移動しない
        self.assertEqual((self.f.list.topLevelItemCount(), self.w.query), (0, "*.lzh"))
        self.assertIn("変わった", self.w.statusBar().currentMessage())
        self.w.navigate(self.va, ())
        self.assertEqual(len(self.find("*.lzh", 2)), 2)
        self.w._unmount(self.vb.mount)
        self.assertEqual(len(self.find("*.lzh", 2)), 2)
        self.w.close_current()
        self.assertEqual((self.w.query, self.w.stack.currentIndex(), self.w.addr.isEnabled()), (None, 0, False))
        self.assertEqual(self.log, [])

    def test_unmount_other(self):
        """表示中の結果から、閉じたディスクの分だけが消える。"""
        self.w.navigate(self.va, ())
        self.assertEqual(len(self.find("*.lzh", 2)), 4)
        self.w._unmount(self.vb.mount)
        self.assertEqual({it[0] for it in self.f.selected()} | {self.f.list.topLevelItem(i).hit[0] for i in range(
            self.f.list.topLevelItemCount())}, {self.va})
        self.assertEqual(self.w.query, "*.lzh")

    def test_address_bar(self):
        w = self.w
        w.navigate(self.va, ())
        for text in ("\\GAMES\\SUB", "/games/sub", "\u00a5GAMES\u00a5SUB"):
            w.navigate(self.va, ())
            self.enter(text)
            self.assertEqual((w.path, w.query, w.addr.text()), (("GAMES", "SUB"), None, "\\GAMES\\SUB"))
        self.assertEqual(self.log, [])
        self.enter("\\NONE")
        self.assertIn("見つかりません", self.log.pop())
        # 戻る・進むで、検索結果と選んでいた行に戻れる
        self.enter("deep")
        self.assertEqual((w.addr.text(), w.a_delete.isEnabled(), w.a_mkdir.isEnabled(), w.a_paste.isEnabled()),
                         ("deep", False, False, False))
        self.f.list.setCurrentItem(self.f.list.topLevelItem(1))
        name = self.f.selected()[0][2].name
        QTest.keyClick(self.f.list, Qt.Key.Key_Return)
        self.assertEqual((w.query, [e.name for e in w.selected()]), (None, [name]))
        w.go_hist(-1)
        self.assertEqual((w.query, w.addr.text(), self.f.selected()[0][2].name), ("deep", "deep", name))
        w.go_hist(-1)
        self.assertEqual((w.query, w.path), (None, ("GAMES", "SUB")))
        w.go_hist(1)
        # フォルダーは中を開く
        w.navigate(self.va, ())
        self.enter("games")
        QTest.keyClick(self.f.list, Qt.Key.Key_Return)
        self.assertEqual(w.path, ("GAMES",))
        # 一覧の表示をはさんでも、Esc でも戻れる
        self.enter("nothing")
        self.assertEqual(self.f.list.topLevelItemCount(), 0)
        w.show_library(True)
        w.toggle_library()
        self.assertIs(w.stack.currentWidget(), self.f)
        w.addr.setText("typing")
        QTest.keyClick(w.addr, Qt.Key.Key_Escape)
        self.assertEqual((w.addr.text(), w.query), ("nothing", "nothing"))
        QTest.keyClick(w.addr, Qt.Key.Key_Escape)
        self.assertEqual((w.query, w.path), (None, ("GAMES",)))
        self.enter("sub")
        QTest.keyClick(self.f.list, Qt.Key.Key_Escape)
        self.assertEqual((w.query, w.path), (None, ("GAMES",)))
        # ツリーで選択中のフォルダーをクリックしても検索を抜ける
        self.enter("sub")
        w._tree_clicked(w.tree.currentItem(), 0)
        self.assertEqual((w.query, w.path), (None, ("GAMES",)))
        w.activateWindow()
        self.assertTrue(QTest.qWaitForWindowActive(w))
        w.view.setFocus()
        QTest.mouseClick(w.addr, Qt.MouseButton.LeftButton)     # クリックだけで、打ち替えられる
        self.assertEqual(w.addr.selectedText(), "\\GAMES")
        self.assertEqual(self.log, [])

    def test_export(self):
        out = os.path.join(self.tmp, "out")
        os.mkdir(out)
        self.find("*.lzh", 2)
        self.f.export_to([it.hit for it in map(self.f.list.topLevelItem, range(4))], out)
        self.assertEqual(sorted(os.listdir(out)), ["DEEP(2).LZH", "DEEP.LZH", "ROOT(2).LZH", "ROOT.LZH"])
        self.find("games", 1)
        pick = disk98.QFileDialog.getExistingDirectory
        disk98.QFileDialog.getExistingDirectory = staticmethod(lambda *a: out)
        self.addCleanup(setattr, disk98.QFileDialog, "getExistingDirectory", staticmethod(pick))
        self.find("*.*", 1)
        self.f.list.selectAll()             # フォルダーと中身を両方選んでも二重に出さない
        self.f.export()
        self.assertEqual(sorted(os.listdir(out)), ["DEEP(2).LZH", "DEEP.LZH", "GAMES", "ROOT(2).LZH", "ROOT(3).LZH", "ROOT.LZH"])
        self.assertEqual(sorted(os.listdir(os.path.join(out, "GAMES", "SUB"))), ["DEEP.LZH", "DEEP.TXT"])


if __name__ == "__main__":
    unittest.main()
