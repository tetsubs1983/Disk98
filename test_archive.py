"""書庫 (LZH / ZIP) の解凍のテスト。 python test_archive.py [スクリーンショット保存先]"""
import io
import os
import random
import sys
import tempfile
import unittest
import zipfile
import zlib
from datetime import datetime

from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication, QMessageBox

import disk98
from d98core import archive, images
from d98core.fat import format_floppy
from d98core.images import DiskError

HERE = os.path.dirname(os.path.abspath(__file__))
app = QApplication(sys.argv[:1])
SHOT = sys.argv.pop(1) if len(sys.argv) > 1 and os.path.isdir(sys.argv[1]) else None


def sample(name):
    with open(os.path.join(HERE, "testdata", name), "rb") as f:
        return f.read()


def lzh(*files):
    """-lh0- の書庫を作る。files は (名前のバイト列, 中身)。"""
    out = b""
    for name, data in files:
        h = (b"-lh0-" + len(data).to_bytes(4, "little") * 2 + (0x1A217000).to_bytes(4, "little") + b"\x20\0"
             + bytes([len(name)]) + name + archive.crc16(data).to_bytes(2, "little"))
        out += bytes([len(h), sum(h) & 255]) + h + data
    return out + b"\0"


def zipped(*files, swap=()):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as z:
        for n, d in files:
            z.writestr(zipfile.ZipInfo(n, (1993, 4, 5, 6, 7, 8)), d, zipfile.ZIP_DEFLATED)
    b = b.getvalue()
    for x, y in swap:
        b = b.replace(x, y)
    return b


class Methods(unittest.TestCase):
    def test_period_archives(self):
        """当時のソフトで作られた書庫。中身は記録された CRC と照合される。"""
        for name, kind, method, size in (
                ("lharc_lh1.lzh", "LZH", "-lh1-", 18092), ("lharc_sfx.com", "LZH", "-lh1-", 18092),
                ("lha_lh5.lzh", "LZH", "-lh5-", 18092), ("lh7_level2.lzh", "LZH", "-lh7-", 18092),
                ("osk_level2.lzh", "LZH", "-lh5-", 18092), ("larc_lz5.lzs", "LZS", "-lz5-", 18092),
                ("implode.zip", "ZIP", 6, 1092), ("reduce.zip", "ZIP", 5, 1092), ("shrink.zip", "ZIP", 1, 1092),
                ("shrink_full_table.zip", "ZIP", 1, 26001)):
            with self.subTest(name):
                a = archive.open_archive(sample(name))
                m, = a.members
                got = []
                self.assertEqual((a.kind, m.method, m.size, a.sfx), (kind, method, size, name.endswith(".com")))
                self.assertEqual(len(a.read(m, got.append)), size)
                self.assertEqual(sum(got), size)

    def test_names(self):
        """Shift_JIS の 2 バイト目が \\ の文字を、区切りと間違えない。"""
        so = "ソ表.TXT".encode("cp932")
        for d in (lzh((b"DIR\\" + so, b"abc")), zipped(("DIR/QQQQ.TXT", b"abc"), swap=[(b"QQQQ.TXT", so)])):
            m, = archive.open_archive(d).members
            self.assertEqual(m.path, ("DIR", "ソ表.TXT"))
        m, = archive.open_archive(zipped(("日本.txt", b"x"))).members     # 新しい ZIP の UTF-8 の名前
        self.assertEqual((m.path, m.mtime), (("日本.txt",), datetime(1993, 4, 5, 6, 7, 8)))

    def test_unsafe_names(self):
        for d in (sample("dotdot.lzh"), lzh((b"A\\..\\..\\X", b"")), zipped(("../x", b""))):
            with self.assertRaisesRegex(DiskError, "外へ"):
                archive.open_archive(d)
        self.assertEqual(archive.open_archive(lzh((b"C:\\DOS\\X", b""))).members[0].path, ("DOS", "X"))

    def test_refused(self):
        a = archive.open_archive(sample("truncated.lzh"))
        with self.assertRaises(DiskError):
            a.read(a.members[0])
        bad = bytearray(zipped(("A", b"abc" * 99)))
        for i in range(len(bad)):
            if bad[i:i + 4] == b"PK\1\2":
                bad[i + 8] |= 1
        a = archive.open_archive(bytes(bad))
        with self.assertRaisesRegex(DiskError, "パスワード"):
            a.read(a.members[0])
        for d in (b"", b"MZ" + bytes(500), b"hello" * 50):
            with self.assertRaisesRegex(DiskError, "ではありません"):
                archive.open_archive(d)
        with self.assertRaises(DiskError):
            archive.open_archive(zipped(("A", os.urandom(500)))[:300])

    def test_sfx_zip(self):
        d = b"MZ" + bytes(3000) + zipped(("A.TXT", b"abc"))
        a = archive.open_archive(d)
        self.assertTrue(a.sfx)
        self.assertEqual(a.read(a.members[0]), b"abc")

    def test_broken_data(self):
        """どこが壊れていても、DiskError 以外で止まったり、間違った中身を返したりしない。"""
        rnd = random.Random(98)
        for name in ("lharc_lh1.lzh", "lha_lh5.lzh", "lh7_level2.lzh", "larc_lz5.lzs", "implode.zip", "reduce.zip",
                     "shrink.zip", "shrink_full_table.zip"):
            good = sample(name)
            a = archive.open_archive(good)
            want = a.read(a.members[0])
            for _ in range(25):
                d = bytearray(good)
                for _ in range(rnd.choice((1, 20))):
                    d[rnd.randrange(len(d))] = rnd.randrange(256)
                try:
                    a = archive.open_archive(bytes(d[:rnd.choice((len(d), rnd.randrange(len(d))))]))
                    for m in a.members:
                        if m.size < 1 << 20:
                            got = a.read(m)
                            self.assertTrue(got == want or m.crc in (zlib.crc32(got), archive.crc16(got)))
                except DiskError:
                    pass


class Screen(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.tmp, self.log, self.answer = t.name, [], ("yes", True)
        for k, f in (("error", lambda s, t: self.log.append(t)), ("ask", lambda s, t, *a: self.log.append(t) or True),
                     ("_ask_overwrite", lambda s, n: self.log.append(n) or self.answer)):
            old = getattr(disk98.MainWindow, k)
            setattr(disk98.MainWindow, k, f)
            self.addCleanup(setattr, disk98.MainWindow, k, old)
        old = QMessageBox.information
        QMessageBox.information = staticmethod(lambda *a, **k: self.log.append(a[2]))
        self.addCleanup(setattr, QMessageBox, "information", old)
        geo = (77, 2, 8, 1024)
        self.fd = os.path.join(self.tmp, "a.d88")
        images.write_new_file(self.fd, images.build_floppy("d88", geo, format_floppy(geo, ""), ""))
        self.w = disk98.MainWindow(QSettings(os.path.join(self.tmp, "s.ini"), QSettings.Format.IniFormat))
        self.addCleanup(self.finish)
        self.w.show()
        self.w.open_paths([self.fd])

    def finish(self):
        self.w.close()
        self.w.mounts.clear()           # 閉じたあとに動く「他のソフトの更新」の確認が、消えたファイルを見に行かないように
        app.processEvents()

    def put(self, name, data):
        self.w.vol.write_file(0, name, data)
        self.w.refresh([name])
        self.log.clear()

    def tree(self):
        v = self.w.vol
        return {"\\".join(p): None if e.is_dir else v.read_file(e) for k in v.list(0) for p, e in v.walk(k)}

    def test_here_and_folder(self):
        self.put("GAME.LZH", lzh((b"README.DOC", b"doc"), (b"DATA\\SUB\\A.BIN", b"bin"), ("ソ表.TXT".encode("cp932"), b"so")))
        self.assertTrue(self.w.a_arc.isEnabled() and self.w.a_unpack.isEnabled())
        self.assertTrue(self.w.unpack(False, False), self.log)
        t = self.tree()
        self.assertEqual((t["README.DOC"], t["DATA\\SUB\\A.BIN"], t["ソ表.TXT"]), (b"doc", b"bin", b"so"))
        v = self.w.vol
        self.assertEqual(v.find(0, "README.DOC").mtime, datetime(1993, 1, 1, 14, 0))
        for want in ("GAME", "GAME_2"):
            self.w.refresh(["GAME.LZH"])
            self.assertTrue(self.w.unpack(False, True), self.log)
            self.assertEqual(self.tree()[want + "\\DATA\\SUB\\A.BIN"], b"bin")
        self.assertEqual((v.check(), self.log), ([], []))

    def test_overwrite(self):
        self.w.vol.write_file(0, "A.TXT", b"old")
        self.put("X.LZH", lzh((b"A.TXT", b"new"), (b"B.TXT", b"b")))
        before = self.tree()
        self.answer = ("cancel", False)
        self.assertFalse(self.w.unpack(False, False))
        self.assertEqual(self.tree(), before)
        self.answer = ("no", True)
        self.w.refresh(["X.LZH"])
        self.assertTrue(self.w.unpack(False, False))
        self.assertEqual((self.tree()["A.TXT"], self.tree()["B.TXT"]), (b"old", b"b"))
        self.answer = ("yes", True)
        self.w.refresh(["X.LZH"])
        self.assertTrue(self.w.unpack(False, False))
        self.assertEqual(self.tree()["A.TXT"], b"new")

    def test_all_or_nothing(self):
        """壊れたものや入りきらないものは、1 つも書かない。"""
        bad = bytearray(lzh((b"A.TXT", b"good"), (b"B.TXT", b"broken")))
        bad[-3] ^= 1
        for name, data, why in (("BAD.LZH", bytes(bad), "CRC"), ("BIG.ZIP", zipped(("BIG", bytes(3 << 20))), "空きが足りません")):
            self.put(name, data)
            before = self.tree()
            self.assertFalse(self.w.unpack(False, False))
            self.assertIn(why, self.log[-1])
            self.assertEqual(self.tree(), before)
        self.w.refresh(["BIG.ZIP"])         # 入りきらなくても、パソコンへなら解凍できる
        self.assertTrue(self.w.unpack(True, True, dst=self.tmp))
        self.assertEqual(os.path.getsize(os.path.join(self.tmp, "BIG", "BIG")), 3 << 20)
        self.w.refresh(["BAD.LZH"])
        files = os.listdir(self.tmp)
        self.assertFalse(self.w.unpack(True, True, dst=self.tmp))
        self.assertEqual(os.listdir(self.tmp), files)

    def test_to_pc(self):
        self.put("G.ZIP", zipped(("D/A.TXT", b"a"), ("CON", b"c")))
        for want in ("G", "G(2)"):
            self.assertTrue(self.w.unpack(True, True, dst=self.tmp), self.log)
            p = os.path.join(self.tmp, want, "D", "A.TXT")
            self.assertEqual(datetime.fromtimestamp(os.path.getmtime(p)), datetime(1993, 4, 5, 6, 7, 8))
            self.assertTrue(os.path.exists(os.path.join(self.tmp, want, "_CON")))

    def test_to_pc_without_folder(self):
        """サブフォルダーなし: 同じ名前は確かめ、中止なら 1 つも変えない。"""
        self.put("G.ZIP", zipped(("N.TXT", b"n"), ("D/A.TXT", b"new"), ("E/", b"")))
        out = os.path.join(self.tmp, "out")
        a = os.path.join(out, "D", "A.TXT")
        os.makedirs(os.path.dirname(a))

        def read(p):
            with open(p, "rb") as f:
                return f.read()
        with open(a, "wb") as f:
            f.write(b"old")
        self.answer = ("cancel", False)
        self.assertFalse(self.w.unpack(True, False, dst=out))
        self.assertEqual((read(a), os.listdir(out)), (b"old", ["D"]))
        for act, want in (("no", b"old"), ("yes", b"new")):
            self.answer = (act, True)
            self.assertTrue(self.w.unpack(True, False, dst=out), self.log)
            self.assertEqual((read(a), sorted(os.listdir(out))), (want, ["D", "E", "N.TXT"]))
        os.remove(a)
        os.mkdir(a)
        self.assertFalse(self.w.unpack(True, False, dst=out))
        self.assertIn("同じ名前のフォルダー", self.log[-1])

    def test_several(self):
        """複数の書庫: 壊れたものがあっても残りは解凍し、書庫でないものは飛ばす。"""
        bad = bytearray(lzh((b"BAD.TXT", b"broken")))
        bad[-3] ^= 1
        v = self.w.vol
        for n, d in (("A.LZH", lzh((b"README", b"a"), (b"A.TXT", b"a"))), ("B.LZH", bytes(bad)),
                     ("C.ZIP", zipped(("README", b"c"), ("C.TXT", b"c"))), ("A.ZIP", zipped(("Z.TXT", b"z"))),
                     ("NOTE.TXT", b"n")):
            v.write_file(0, n, d)
        every = ["A.LZH", "A.ZIP", "B.LZH", "C.ZIP", "NOTE.TXT"]
        self.w.refresh(every)
        self.assertFalse(self.w.a_arc.isEnabled())
        self.assertTrue(self.w.a_unpack.isEnabled() and self.w.a_unpackpf.isEnabled())
        self.log.clear()
        self.assertFalse(self.w.unpack(False, True))
        self.assertEqual(len(self.log), 1)
        self.assertRegex(self.log[0], r"4 個のうち 1 個.*3 個は解凍済み(.|\n)*B\.LZH")
        t = self.tree()
        self.assertEqual({k for k in t if "TXT" in k or "README" in k},
                         {"NOTE.TXT", "A\\README", "A\\A.TXT", "A_2\\Z.TXT", "C\\README", "C\\C.TXT"})
        self.assertNotIn("B", t)
        # サブフォルダーなしなら、書庫どうしで同じ名前のものを確かめる
        self.w.refresh(["A.LZH", "C.ZIP"])
        self.log.clear()
        self.assertTrue(self.w.unpack(False, False))
        self.assertEqual((self.log, self.tree()["README"]), (["README"], b"c"))
        self.w.refresh(["A.LZH", "C.ZIP"])
        out = os.path.join(self.tmp, "out")
        os.mkdir(out)
        self.assertTrue(self.w.unpack(True, True, dst=out))
        self.assertEqual(sorted(os.listdir(out)), ["A", "C"])
        self.assertEqual(v.check(), [])

    def test_archive_replaced_midway(self):
        """先の書庫の中身で次の書庫が置き換わっても、古い場所を読まない。"""
        self.w.vol.write_file(0, "B.LZH", lzh((b"OLD", b"old")))
        self.w.vol.write_file(0, "A.LZH", lzh((b"B.LZH", lzh((b"NEW", b"new")))))
        self.w.refresh(["A.LZH", "B.LZH"])
        self.assertTrue(self.w.unpack(False, False), self.log)
        self.assertEqual((self.tree()["NEW"], "OLD" in self.tree()), (b"new", False))

    def test_long_names(self):
        self.put("L.ZIP", zipped(("Long folder/file one.text", b"1"), ("Long folder/file two.text", b"2")))
        self.assertTrue(self.w.unpack(False, False), self.log)
        v = self.w.vol
        d, = [e for e in v.list(0) if e.is_dir]
        self.assertEqual({v.read_file(e) for e in v.list(d.cluster)}, {b"1", b"2"})
        self.assertIn("Long folder → ", self.log[-1])
        self.assertEqual(v.check(), [])

    def test_dialog(self):
        self.put("S.ZIP", zipped(("A/", b""), ("A/X.TXT", b"x"), ("B.TXT", b"b" * 5000)))
        e, = self.w.selected()
        arc = self.w._load_archive(self.w.vol, e)
        d = disk98.ArchiveDialog(self.w, e.name, arc, True)
        self.assertEqual(d.members(), arc.members)
        d.list.topLevelItem(0).setSelected(True)
        self.assertEqual([m.name for m in d.members()], ["A", "A\\X.TXT"])
        if SHOT:
            d.show()
            app.processEvents()
            d.grab().save(os.path.join(SHOT, "archive.png"))
        d.close()
        self.assertTrue(self.w.unpack(False, False, [(e, arc, d.members())]))
        self.assertNotIn("B.TXT", self.tree())
        d = disk98.ArchiveDialog(self.w, e.name, arc, False)
        self.assertEqual([b.isEnabled() for b in d.buttons.values()], [False, True])

    def test_repair_before_write(self):
        """目次に壊れた項目があれば、修復してから解凍する。"""
        v = self.w.vol
        d = v.mkdir(0, "D")
        v.write_file(0, "F.TXT", b"f" * 3000)
        self.put("G.LZH", lzh((b"A.TXT", b"a")))
        with v.transaction():
            v.img.write(v._coff(d) + 64, v._pack(b"\1,;=    ???", 0x20, v.find(0, "F.TXT").cluster, 3000, None))
        acts, seen = ["cancel", "fix"], []
        self.w.ask_junk = lambda v, bad, writing=True: seen.append(bad) or acts.pop(0)
        self.assertFalse(self.w.unpack(False, False))
        self.assertTrue(v.junk or v.serious_problems())
        self.w.refresh(["G.LZH"])
        self.assertTrue(self.w.unpack(False, False), self.log)
        self.assertEqual((len(seen), v.check(), v.list(d)), (2, [], []))
        self.assertEqual((self.tree()["A.TXT"], self.tree()["F.TXT"]), (b"a", b"f" * 3000))
        self.assertTrue([f for f in os.listdir(self.tmp) if f.endswith(".bak")])


if __name__ == "__main__":
    unittest.main()
