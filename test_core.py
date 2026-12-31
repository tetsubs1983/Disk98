"""コア (イメージ形式 + FAT) の自動テスト。 python test_core.py

イメージはすべて一時フォルダに作る。FAT の検証には本体とは別に書いた簡易リーダー (ref_tree) を使う。
"""
import os
import random
import struct
import tempfile
import threading
import unittest
from datetime import datetime

from d98core import fat, images, repair
from d98core.fat import Volume, find_partitions, format_floppy
from d98core.images import DiskError, open_image

T = datetime(1995, 6, 7, 12, 34, 56)


def open_alone(path):
    """Neko Project のように、他のソフトが開いていないときだけ開く。閉じる関数を返す (Windows 専用)。"""
    import ctypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateFileW.restype = ctypes.c_void_p
    k.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
                              ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
    k.CloseHandle.argtypes = [ctypes.c_void_p]
    h = k.CreateFileW(path, 0xC0000000, 0, None, 3, 0x80, None)      # 読み書き、共有なし、既存のみ
    if h == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    return lambda: k.CloseHandle(h)


def vol_of(path, n=0, part=0):
    img = open_image(path)[n]
    return Volume(img, find_partitions(img)[part])


def ref_tree(raw, off=0, bits=None):
    """仕様どおりに素朴に読む独立実装。{パス: 内容 | None (フォルダ)} を返し、2 つの FAT の一致も見る。"""
    bps, spc, res, nf, root, tot, _m, spf = struct.unpack_from("<HBHBHHBH", raw, off + 11)
    tot = tot or struct.unpack_from("<I", raw, off + 32)[0]
    rc = 0
    if not spf:
        spf, _, _, rc = struct.unpack_from("<IHHI", raw, off + 36)
    f0 = off + res * bps
    f = raw[f0:f0 + spf * bps]
    for k in range(nf):
        assert raw[f0 + k * spf * bps:f0 + (k + 1) * spf * bps] == f, "FAT mismatch"
    rootoff = f0 + nf * spf * bps
    data = rootoff + root * 32
    n = (tot * bps - (data - off)) // (spc * bps)
    bits = bits or (32 if rc else 12 if n < 4085 else 16)

    def nxt(c):
        if bits == 12:
            v = int.from_bytes(f[c * 3 // 2:c * 3 // 2 + 2], "little")
            return v >> 4 if c % 2 else v & 0xFFF
        w = bits // 8
        return int.from_bytes(f[c * w:c * w + w], "little") & 0x0FFFFFFF

    def body(c):
        out, used = b"", 0
        while c < (1 << (28 if bits == 32 else bits)) - 8:
            assert 2 <= c < n + 2 and used <= n
            o = data + (c - 2) * spc * bps
            out += raw[o:o + spc * bps]
            c, used = nxt(c), used + 1
        return out

    tree = {}

    def walk(buf, path):
        for i in range(0, len(buf), 32):
            e = buf[i:i + 32]
            if e[0] == 0:
                break
            if e[0] == 0xE5 or e[11] & 8 or e[0] == 0x2E:
                continue
            nm = (b"\xE5" + e[1:8] if e[0] == 5 else e[:8]).rstrip() + (b"." + e[8:11].rstrip() if e[8:11].strip() else b"")
            p = path + "/" + nm.decode("cp932")
            hi, _, _, lo, size = struct.unpack("<HHHHI", e[20:])
            c = lo | hi << 16
            assert p not in tree
            if e[11] & 16:
                tree[p] = None
                walk(body(c), p)
            else:
                tree[p] = body(c)[:size] if c else b""
                assert len(tree[p]) == size
    walk(body(rc) if rc else raw[rootoff:data], "")
    return tree


def make_fat_hd(cyls, heads, spt, ss, start_cyl, bits, bps, spc, sid, root=512):
    """区画 1 つの PC-98 ハードディスクの中身を作る。"""
    total = cyls * heads * spt * ss
    d = bytearray(total)
    d[4:8] = b"IPL1"
    if ss == 512:
        d[510:512] = b"\x55\xAA"
    tbl = ss
    d[tbl:tbl + 32] = struct.pack("<BBHBBHBBHBBH", 0xA0, 0x80 | sid, 0, 0, 0, start_cyl, 0, 0, start_cyl,
                                  spt - 1, heads - 1, cyls - 1) + "MS-DOS 領域".encode("cp932").ljust(16)
    off = start_cyl * heads * spt * ss
    secs = (total - off) // bps
    n = secs // spc
    spf = (n * bits // 8 + bps) // bps
    if bits == 32:
        struct.pack_into("<HBHBHHBHHHII", d, off + 11, bps, spc, 32, 2, 0, 0, 0xF8, 0, spt, heads, 0, secs)
        struct.pack_into("<IHHIHH", d, off + 36, spf, 0, 0, 2, 1, 6)
        d[off + bps + 484:off + bps + 496] = b"rrAa" + struct.pack("<II", 1234, 5)
        res = 32
    else:
        res = 1
        struct.pack_into("<HBHBHHBHHHII", d, off + 11, bps, spc, 1, 2, root, secs if secs < 65536 else 0, 0xF8, spf,
                         spt, heads, 0, 0 if secs < 65536 else secs)
    for k in range(2):
        o = off + (res + k * spf) * bps
        d[o:o + bits // 4] = {12: b"\xF8\xFF\xFF", 16: b"\xF8\xFF\xFF\xFF",
                              32: b"\xF8\xFF\xFF\x0F\xFF\xFF\xFF\x0F"}[bits][:bits // 4]
        if bits == 32:
            d[o + 8:o + 12] = b"\xFF\xFF\xFF\x0F"
    return bytes(d), off


def hdi(body, c, h, s, ss):
    return struct.pack("<8I", 0, 0, 4096, len(body), ss, s, h, c).ljust(4096, b"\0") + body


def nhd(body, c, h, s, ss):
    return (b"T98HDDIMAGE.R0\0\0" + bytes(256) + struct.pack("<IIHHH", 512, c, h, s, ss)).ljust(512, b"\0") + body


def thd(body, c, h, s, ss):
    return struct.pack("<H", c).ljust(256, b"\0") + body


def vhd1(body, c, h, s, ss):
    return (b"VHD1.00\0" + bytes(132) + struct.pack("<HHBBHI", len(body) >> 20, ss, s, h, c, c * h * s)).ljust(220, b"\0") + body


def slh(body, c, h, s, ss):
    return (b"HDIM" + struct.pack("<Q4I", len(body), ss, c, h, s)).ljust(512, b"\0") + body


def footer(body_len, c, h, s, kind, off):
    f = bytearray(512)
    f[:8] = b"conectix"
    struct.pack_into(">IIQ", f, 8, 2, 0x10000, off)
    struct.pack_into(">QQHBBI", f, 40, body_len, body_len, c, h, s, kind)
    return bytes(f)


def vpc_fixed(body, c, h, s, ss):
    return body + footer(len(body), c, h, s, 2, 0xFFFFFFFFFFFFFFFF)


def vpc_dynamic(body, c, h, s, ss, block=1 << 19):
    ft = footer(len(body), c, h, s, 3, 512)
    n = -(-len(body) // block)
    hdr = (b"cxsparse" + struct.pack(">QQIII", 0xFFFFFFFFFFFFFFFF, 1536, 0x10000, n, block)).ljust(1024, b"\0")
    batlen = -(-n * 4 // 512) * 512
    bat, out, pos = [], b"", 1536 + batlen
    bm = (block // 512 // 8 + 511) // 512 * 512
    for i in range(n):
        b = body[i * block:(i + 1) * block].ljust(block, b"\0")
        if any(b):
            bat.append(pos // 512)
            out += b"\xFF" * bm + b
            pos += bm + block
        else:
            bat.append(0xFFFFFFFF)
    return ft + hdr + struct.pack(f">{n}I", *bat).ljust(batlen, b"\xFF") + out + ft


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.opened = []

    def tearDown(self):
        for v in self.opened:
            v.img.close()
        self.tmp.cleanup()

    def put(self, name, data):
        p = os.path.join(self.tmp.name, name)
        with open(p, "wb") as f:
            f.write(data)
        return p

    def vol(self, path, n=0, part=0):
        v = vol_of(path, n, part)
        self.opened.append(v)
        return v

    def raw(self, path, n=0):
        v = self.vol(path, n)
        return v.img.read(0, v.img.size), v

    def exercise(self, path, rounds=60, bits=None):
        """乱数で操作を繰り返し、開き直して独立リーダーの結果とモデルを突き合わせる。"""
        rnd = random.Random(1234)
        v = self.vol(path)
        size = v.csize
        model, dirs = {}, {"": 0}
        cap = min(v.total_bytes // 12, 300000)
        for i in range(rounds):
            op = rnd.random()
            files = [k for k, x in model.items() if x is not None]
            if op < 0.5 or not files:
                d = rnd.choice(list(dirs))
                data = rnd.randbytes(rnd.choice([0, 1, size - 1, size, size + 1, rnd.randrange(cap)]))
                nm = rnd.choice(["F%d.DAT" % i, "漢字%d.TXT" % (i % 9), "ソ表%d.能" % (i % 5), "ﾊﾝｶｸ.%d" % (i % 3)])
                got = v.write_file(dirs[d], nm, data, T)
                self.assertEqual(got, nm)
                model[d + "/" + nm] = data
            elif op < 0.62 and len(dirs) < 8:
                d = rnd.choice(list(dirs))
                nm = "DIR%d" % i
                dirs[d + "/" + nm] = v.mkdir(dirs[d], nm, T)
                model[d + "/" + nm] = None
            else:
                k = rnd.choice(files)
                d, nm = k.rsplit("/", 1)
                e = v.find(dirs[d], nm)
                self.assertEqual(v.read_file(e), model[k])
                if op < 0.8:
                    v.delete(e)
                    del model[k]
                elif op < 0.9:
                    v.rename(dirs[d], e, "R%d.BIN" % i)
                    model[d + "/R%d.BIN" % i] = model.pop(k)
                else:
                    t = rnd.choice(list(dirs))
                    if t + "/" + nm in model:
                        continue
                    v.move(e, dirs[t])
                    model[t + "/" + nm] = model.pop(k)
        self.assertEqual(v.check(), [])
        free = v.free_clusters()
        img = open_image(path)[0]
        part = find_partitions(img)[0]
        v2 = Volume(img, part)
        self.opened.append(v2)
        self.assertEqual(v2.free_clusters(), free)
        self.assertEqual(ref_tree(img.read(0, img.size), part.offset, bits), model)
        # 全部消すと空き容量が元へ戻る
        for e in v2.list(0):
            v2.delete(e)
        self.assertEqual(v2.check(), [])
        self.assertEqual(v2.free_clusters(), v2.nclus - (1 if v2.bits == 32 else 0))


class Floppy(Base):
    def test_all_formats_random_ops(self):
        for gname, geo in fat.NEW_FD.items():
            for ext in images.FD_WRITE_KINDS:
                with self.subTest(gname + ext):
                    p = self.put("a." + ext, images.build_floppy(ext, geo, format_floppy(geo, "ラベル"), "名前"))
                    v = self.vol(p)
                    self.assertEqual(v.label(), "ラベル")
                    self.assertEqual(v.img.geometry, geo)
                    self.exercise(p)

    def test_standard_sizes(self):
        geo = (77, 2, 8, 1024)
        self.assertEqual(self.vol(self.put("a.hdm", format_floppy(geo))).total_bytes, 1250304)
        self.assertEqual(len(images.build_floppy("d88", geo, format_floppy(geo))), 688 + 1232 * 1040)

    def test_no_bpb(self):
        for geo in fat.NEW_FD.values():
            d = bytearray(format_floppy(geo))
            d[:512] = b"\xEB\x1C\x90" + b"OLD DOS".ljust(509, b"\x11")
            p = self.put("old.d88", images.build_floppy("d88", geo, bytes(d)))
            v = self.vol(p)
            v.write_file(0, "A.TXT", b"abc")
            self.assertEqual(self.vol(p).read_file(self.vol(p).find(0, "A.TXT")), b"abc")

    def test_convert_roundtrip(self):
        geo = (77, 2, 8, 1024)
        p = self.put("a.hdm", format_floppy(geo))
        self.vol(p).write_file(0, "A.BIN", os.urandom(50000))
        src, _ = self.raw(p)
        for a in ("d88", "fdi", "nfd", "xdf"):
            q = os.path.join(self.tmp.name, "conv." + a)
            images.convert(open_image(p)[0], q)
            self.assertEqual(self.raw(q)[0], src)
            p = q

    def test_multi_d88(self):
        geo = (77, 2, 8, 1024)
        one = [images.build_floppy("d88", geo, format_floppy(geo), n) for n in ("DISK A", "DISK B")]
        p = self.put("m.d88", b"".join(one))
        disks = open_image(p)
        self.assertEqual([d.label for d in disks], ["DISK A", "DISK B"])
        va, vb = (Volume(d, find_partitions(d)[0]) for d in disks)
        vb.write_file(0, "B.TXT", b"bbb")
        va.write_file(0, "A.TXT", b"aaa")       # 同じファイルを共有していても連続して書ける
        self.assertEqual([e.name for e in self.vol(p, 0).list()], ["A.TXT"])
        self.assertEqual([e.name for e in self.vol(p, 1).list()], ["B.TXT"])

    def test_d88_scrambled_and_protected_track(self):
        """セクタ順がばらばら (インターリーブ)、特殊トラック・未フォーマットトラック混在でも読める。"""
        geo = (77, 2, 8, 1024)
        data = bytearray(format_floppy(geo))
        body, ptr = bytearray(), [0] * 164
        for t in range(154):
            if t == 150:
                continue
            ptr[t] = 0x2B0 + len(body)
            secs = [(r, 1024, 3) for r in (1, 5, 2, 6, 3, 7, 4, 8)] if t != 151 else [(0xF7, 256, 1)] * 3
            for r, ln, n in secs:
                body += struct.pack("<4BH3B4xBH", t // 2, t % 2, r, n, len(secs), 0, 0, 0xB0 if r == 2 else 0, 0, ln)
                body += data[(t * 8 + r - 1) * 1024:][:1024] if ln == 1024 else bytes(ln)
        head = bytes(26) + b"\x10\x20" + struct.pack("<I", 0x2B0 + len(body)) + struct.pack("<164I", *ptr)
        p = self.put("s.d88", head + body)
        v = self.vol(p)
        with self.assertRaises(DiskError):       # プロテクト中は書けない
            v.write_file(0, "X", b"1")
        images.clear_protect(v.img)
        blob = os.urandom(200000)
        v.write_file(0, "X.BIN", blob)
        v = self.vol(p)
        self.assertEqual(v.read_file(v.find(0, "x.bin")), blob)
        before = open(p, "rb").read()
        with self.assertRaises(DiskError):       # 未フォーマット部へ届く書き込みは全体を取り消す
            v.write_file(0, "BIG.BIN", bytes(1040000))
        self.assertEqual(open(p, "rb").read(), before)
        self.assertEqual([e.name for e in v.list()], ["X.BIN"])
        self.assertEqual(v.check(), [])

    def test_trackmap_dcp_dim(self):
        geo = (77, 2, 8, 1024)
        data = format_floppy(geo)
        for ext, hdr in (("dcp", 162), ("dim", 256)):
            head = bytearray(hdr)
            head[0] = 1 if ext == "dcp" else 0
            if ext == "dim":
                head[0xAB:0xB7] = b"DIFC HEADER "
            body = b""
            for t in range(154):
                if t in (0, 1, 5, 100):
                    head[1 + t] = 1
                    body += data[t * 8192:(t + 1) * 8192]
            p = self.put("t." + ext, bytes(head) + body)
            self.exercise(p)

    def test_vfdd(self):
        geo = (77, 2, 8, 1024)
        data = format_floppy(geo)
        ids, body = b"", b""
        base = 220 + 160 * 26 * 12 + 32
        for t in range(160):
            for s in range(26):
                if t < 154 and s < 8:
                    sec = data[(t * 8 + s) * 1024:][:1024]
                    if len(set(sec)) == 1:
                        ids += struct.pack("<8Bi", t // 2, t % 2, s + 1, 3, sec[0], 0, 1, 1, -1)
                    else:
                        ids += struct.pack("<8Bi", t // 2, t % 2, s + 1, 3, 0, 0, 1, 1, base + len(body))
                        body += sec
                else:
                    ids += b"\xFF" * 12
        self.exercise(self.put("v.fdd", b"VFD1.00\0".ljust(220, b"\0") + ids + bytes(32) + body))

    def test_nfd_r1_with_retry(self):
        geo = (77, 2, 8, 1024)
        data = format_floppy(geo)
        hdrs, body, ptrs = b"", b"", []
        hbase = 0x120 + 164 * 4 + 16
        for t in range(154):
            ptrs.append(hbase + len(hdrs))
            diag = t == 30
            hdrs += struct.pack("<HH12x", 8, int(diag))
            for s in range(8):
                retry = 2 if (t, s) == (20, 3) else 0
                hdrs += struct.pack("<12B4x", t // 2, t % 2, s + 1, 3, 1, 0, 0, 0, 0, 0, retry, 0x90)
                body += data[(t * 8 + s) * 1024:][:1024] + b"\xEE" * 1024 * retry
            if diag:
                hdrs += struct.pack("<10BIBx", 0x46, 0, 0, 1, 3, 0, 0, 0, 0, 1, 500, 0x90)
                body += b"\xDD" * 1000
        head = (b"T98FDDIMAGE.R1\0\0" + bytes(256) + struct.pack("<IBB10x", hbase + len(hdrs), 0, 2)
                + struct.pack("<164I", *(ptrs + [0] * 10)) + bytes(16))
        p = self.put("r1.nfd", head + hdrs + body)
        self.assertEqual(self.raw(p)[0], data)
        self.exercise(p)

    def test_errors(self):
        for name, data in {"a.d88": b"", "b.d88": b"x" * 5000, "c.fdi": bytes(40), "d.hdm": b"1" * 999,
                           "e.nfd": b"T98FDDIMAGE.R1", "f.hdi": bytes(5000), "g.dcp": b"\x01" * 162,
                           "h.hdm": bytes(1261568), "i.nhd": b"T98HDDIMAGE.R0", "j.thd": b"",
                           "k.d88": bytes(0x1C) + struct.pack("<I", 0x2B0) + bytes(0x290)}.items():
            with self.subTest(name), self.assertRaises(DiskError):
                p = self.put(name, data)
                for i in open_image(p):
                    self.addCleanup(i.close)
                    find_partitions(i)

    def test_fuzz_never_crashes(self):
        """壊れたイメージでも DiskError 以外の例外を出さず、止まらない。"""
        rnd = random.Random(5)
        geo = (77, 2, 8, 1024)
        srcs = {e: images.build_floppy(e, geo, format_floppy(geo)) for e in ("d88", "fdi", "nfd", "hdm")}
        for n in range(240):
            ext = rnd.choice(list(srcs))
            d = bytearray(srcs[ext])
            for _ in range(rnd.choice([1, 5, 40])):
                d[rnd.randrange(rnd.choice([1200, 80000]))] = rnd.randrange(256)
            p = self.put("z%d.%s" % (n, ext), d[:rnd.choice([len(d), rnd.randrange(len(d))])])
            try:
                img = open_image(p)[0]
                v = Volume(img, find_partitions(img)[0])
                v.check()
                v.write_file(0, "A", b"1" * 5000)
            except DiskError:
                pass


class Hard(Base):
    def test_containers(self):
        for ext, wrap, geo, bps, spc, bits, sid in (
                ("hdi", hdi, (153, 8, 33, 256), 1024, 4, 12, 0x01), ("thd", thd, (310, 8, 33, 256), 1024, 4, 12, 0x01),
                ("nhd", nhd, (600, 8, 17, 512), 1024, 2, 16, 0x11), ("hdd", vhd1, (320, 8, 32, 256), 1024, 4, 12, 0x01),
                ("slh", slh, (600, 8, 17, 512), 1024, 2, 16, 0x11), ("vhd", vpc_fixed, (600, 8, 17, 512), 2048, 1, 16, 0x21),
                ("vhd", vpc_dynamic, (600, 8, 17, 512), 512, 8, 16, 0x21), ("hdn", lambda b, *a: b, (300, 8, 25, 512), 512, 4, 16, 0x21),
                ("hda", lambda b, *a: b, (300, 16, 63, 512), 512, 1, 32, 0x61),
                ("nhd", nhd, (600, 8, 17, 512), 1024, 32, 16, 0x11)):   # 最後: クラスタ数が少ない FAT16
            with self.subTest(ext + wrap.__name__ + str(bits)):
                body, off = make_fat_hd(*geo, 1, bits, bps, spc, sid)
                p = self.put("h%d.%s" % (random.randrange(1 << 30), ext), wrap(body, *geo))
                v = self.vol(p)
                self.assertEqual((v.off, v.bits, v.part.name), (off, bits, "MS-DOS 領域"))
                self.exercise(p, 40, bits)

    def test_only_target_bytes_change(self):
        """他の区画やヘッダに触らない。"""
        geo = (600, 8, 17, 512)
        body, off = make_fat_hd(*geo, 1, 16, 1024, 2, 0x11)
        p = self.put("a.nhd", nhd(body, *geo))
        a = open(p, "rb").read()
        self.vol(p).write_file(0, "A.TXT", b"hello")
        b = open(p, "rb").read()
        self.assertEqual(len(a), len(b))
        self.assertEqual(a[:512 + off], b[:512 + off])
        self.assertLess(sum(x != y for x, y in zip(a, b)), 60)

    def hd_and_fd(self):
        geo = (600, 8, 17, 512)
        return self.put("a.nhd", nhd(make_fat_hd(*geo, 1, 16, 1024, 2, 0x11)[0], *geo)), self.put("a.hdm", format_floppy((77, 2, 8, 1024), "FD"))

    @unittest.skipUnless(os.path.isdir("/proc/self/fd"), "開いているファイルを調べられる環境だけ")
    def test_not_held_open(self):
        """開いていても編集した直後でも、イメージのファイルをつかんだままにしない。"""
        for p in self.hd_and_fd():
            v = self.vol(p)
            v.write_file(0, "A.TXT", b"1")
            self.assertEqual(v.read_file(v.list()[0]), b"1")
            held = []
            for n in os.listdir("/proc/self/fd"):
                try:
                    held.append(os.readlink("/proc/self/fd/" + n))
                except OSError:
                    pass
            self.assertNotIn(os.path.realpath(p), held)

    @unittest.skipUnless(os.name == "nt", "Windows の共有違反の試験")
    def test_emulator_can_open_after_edit(self):
        """編集した直後に、他のソフトが独占して開ける。その間は読み書きを断り、閉じたら続けられる。"""
        for p in self.hd_and_fd():
            v = self.vol(p)
            v.write_file(0, "A.TXT", b"1")
            close = open_alone(p)
            try:
                with self.assertRaises((DiskError, PermissionError)):
                    v.write_file(0, "B.TXT", b"2")
            finally:
                close()
            v = self.vol(p)
            v.write_file(0, "C.TXT", b"3")
            self.assertEqual([e.name for e in v.list()], ["A.TXT", "C.TXT"])

    def test_convert(self):
        geo = (200, 8, 17, 512)
        body, _ = make_fat_hd(*geo, 1, 12, 1024, 4, 0x01)
        p = self.put("a.hdi", hdi(body, *geo))
        for ext in ("nhd", "hdi"):
            q = os.path.join(self.tmp.name, "b." + ext)
            v = self.vol(p)
            images.convert(v.img, q)
            self.assertEqual(self.raw(q)[0], body)
            self.assertEqual(self.vol(q).img.geometry, geo)
            p = q


class SaveAs(Base):
    """読める形式すべてへ書き出し、中身が変わらず、読み直せて、続けて書き込めること。"""
    FD = [(77, 2, 8, 1024), (80, 2, 15, 512), (80, 2, 18, 512), (80, 2, 8, 512), (80, 2, 9, 512),
          (77, 2, 9, 1024), (80, 2, 9, 1024), (80, 2, 16, 256), (77, 2, 26, 256), (40, 2, 9, 512), (80, 2, 21, 512)]

    def save_all(self, src):
        """{(種類, 拡張子)}: 保存できたもの。できないものは、元を変えずに断ること。"""
        done = set()
        raw = src.read(0, src.size)
        for kind, (_, exts) in images.save_kinds(src).items():
            for ext in exts:
                q = os.path.join(self.tmp.name, f"{kind}.{ext}")
                if os.path.exists(q):
                    os.remove(q)
                if images.save_problem(src, kind, ext):
                    with self.assertRaises(DiskError):
                        images.convert(src, q, kind=kind)
                    self.assertFalse(os.path.exists(q))
                    continue
                with self.subTest(kind=kind, ext=ext, geo=src.geometry):
                    images.convert(src, q, kind=kind)
                    img = open_image(q)[0]
                    self.assertEqual(img.is_floppy, src.is_floppy)
                    self.assertEqual(img.read(0, src.size), raw)
                    if ext != "ddb":
                        self.assertEqual(img.size, src.size)
                        if kind != "hda":
                            self.assertEqual(img.geometry, src.geometry)
                    done.add((kind, ext))
        self.assertFalse([f for f in os.listdir(self.tmp.name) if f.endswith(".tmp")])
        return done

    def test_every_extension_is_covered(self):
        for exts, kinds in ((images.FD_EXTS, images.FD_SAVE), (images.HD_EXTS, images.HD_SAVE)):
            self.assertEqual(set(exts) - {e for _, es in kinds.values() for e in es}, set())

    def test_floppy(self):
        done = set()
        for i, geo in enumerate(self.FD):
            data = random.Random(i).randbytes(geo[0] * geo[1] * geo[2] * geo[3])
            done |= self.save_all(open_image(self.put(f"src{i}.d88", images.build_floppy("d88", geo, data, "名前")))[0])
        self.assertEqual(done, {(k, e) for k, (_, es) in images.FD_SAVE.items() for e in es})

    def test_hard(self):
        done = set()
        for geo in ((200, 8, 17, 512), (120, 8, 32, 512), (120, 8, 25, 512), (200, 8, 33, 256), (100, 16, 63, 512)):
            body, _ = make_fat_hd(*geo, 1, 12, 1024 if geo[3] == 512 else 256, 8 if geo[3] == 512 else 32, 0x01)
            p = self.put("src.nhd", nhd(body, *geo))
            self.vol(p).write_file(0, "A.BIN", os.urandom(30000))
            src = self.vol(p).img
            got = self.save_all(src)
            for kind, ext in got:           # 区画を見つけられ、書き込める
                v = self.vol(os.path.join(self.tmp.name, f"{kind}.{ext}"))
                self.assertEqual(v.img.geometry, geo, (kind, ext))
                v.write_file(0, "B.TXT", b"b")
                self.assertEqual(v.check(), [])
                self.assertEqual([e.name for e in v.list()], ["A.BIN", "B.TXT"])
            done |= got
        self.assertEqual(done, {(k, e) for k, (_, es) in images.HD_SAVE.items() for e in es})

    def test_same_as_reference(self):
        """別に書いた組み立て方と、ヘッダーまで一致する。"""
        for geo, makers in (((200, 8, 17, 512), {"hdi": hdi, "nhd": nhd, "hdd": vhd1, "slh": slh}),
                            ((200, 8, 33, 256), {"thd": thd, "hdd": vhd1})):
            body = random.Random(1).randbytes(geo[0] * geo[1] * geo[2] * geo[3])
            src = open_image(self.put("s.nhd", nhd(body, *geo)))[0]
            for kind, make in makers.items():
                q = os.path.join(self.tmp.name, "o." + kind)
                images.convert(src, q)
                with open(q, "rb") as f:
                    self.assertEqual(f.read(), make(body, *geo), kind)

    def test_vhd(self):
        """検査値が正しく、可変サイズは空の部分を持たない。"""
        geo = (400, 8, 32, 512)
        body = bytearray(geo[0] * geo[1] * geo[2] * geo[3])
        body[5 << 20:(5 << 20) + 9] = b"some data"
        src = open_image(self.put("s.nhd", nhd(bytes(body), *geo)))[0]
        for kind, size in (("vhd", len(body) + 512), ("vhdd", 512 + 1024 + 512 + 512 + (2 << 20) + 512)):
            q = os.path.join(self.tmp.name, kind + ".vhd")
            images.convert(src, q, kind=kind)
            with open(q, "rb") as f:
                d = f.read()
            self.assertEqual(len(d), size)
            foot = bytearray(d[-512:])
            want = struct.unpack_from(">I", foot, 64)[0]
            foot[64:68] = bytes(4)
            self.assertEqual(~sum(foot) & 0xFFFFFFFF, want)

    def test_uneven_total(self):
        """シリンダの途中で終わるベタイメージは、0 で埋めて切りのよい大きさにする。"""
        body = random.Random(2).randbytes(8 * 32 * 512 * 40 + 512 * 5)
        src = open_image(self.put("s.hda", body))[0]
        for kind in ("nhd", "vhd", "vhdd"):
            q = os.path.join(self.tmp.name, "u." + kind[:3])
            images.convert(src, q, kind=kind)
            got = open_image(q)[0]
            self.assertEqual(got.geometry, (41, 8, 32, 512))
            self.assertEqual(got.read(0, got.size), body.ljust(got.size, b"\0"))

    def test_dim_media_numbers(self):
        for geo, n in (((77, 2, 8, 1024), 0), ((80, 2, 15, 512), 2), ((80, 2, 9, 1024), 3), ((80, 2, 18, 512), 9)):
            src = open_image(self.put("s.d88", images.build_floppy("d88", geo, bytes(geo[0] * geo[1] * geo[2] * geo[3]))))[0]
            q = os.path.join(self.tmp.name, "o.dim")
            images.convert(src, q)
            with open(q, "rb") as f:
                self.assertEqual(f.read(1)[0], n)


class Behaviour(Base):
    def fd(self):
        return self.put("a.hdm", format_floppy((77, 2, 8, 1024)))

    def test_external_change_blocks_write(self):
        p = self.fd()
        v = self.vol(p)
        os.utime(p, (1, 1))
        with self.assertRaises(DiskError):
            v.write_file(0, "A", b"1")

    @unittest.skipUnless(os.name == "nt", "Windows の共有違反の試験")
    def test_save_survives_brief_lock(self):
        """他のソフトが一瞬つかんでいても保存でき、つかんだままなら元のまま失敗する。"""
        p = self.fd()
        v = self.vol(p)
        f = open(p, "rb")
        t = threading.Timer(0.3, f.close)
        t.start()
        v.write_file(0, "A.TXT", b"1")
        t.join()
        self.assertEqual([e.name for e in self.vol(p).list()], ["A.TXT"])
        with open(p, "rb") as f:
            before = f.read()
            with self.assertRaises(PermissionError):
                v.write_file(0, "B.TXT", b"2")
        self.assertEqual([e.name for e in v.list()], ["A.TXT"])
        with open(p, "rb") as f:
            self.assertEqual(f.read(), before)
        self.assertEqual(os.listdir(self.tmp.name), ["a.hdm"])

    def test_disk_full_is_atomic(self):
        p = self.fd()
        v = self.vol(p)
        v.write_file(0, "KEEP.TXT", b"keep")
        before = open(p, "rb").read()
        with self.assertRaises(DiskError), v.transaction():
            v.write_file(0, "KEEP.TXT", b"changed")
            v.write_file(0, "BIG.BIN", bytes(1300000))
        self.assertEqual(open(p, "rb").read(), before)
        self.assertEqual(v.read_file(v.find(0, "KEEP.TXT")), b"keep")
        v.write_file(0, "FIT.BIN", bytes(v.free_bytes))
        self.assertEqual(v.free_bytes, 0)

    def test_root_full_and_subdir_grows(self):
        v = self.vol(self.fd())
        d = v.mkdir(0, "SUB")
        for i in range(100):
            v.write_file(d, "F%d" % i, b"")
        self.assertEqual(len(v.list(d)), 100)
        for i in range(191):
            v.write_file(0, "F%d" % i, b"")
        with self.assertRaises(DiskError):
            v.write_file(0, "OVER", b"")
        self.assertEqual(v.check(), [])

    def test_names(self):
        v = self.vol(self.fd())
        self.assertEqual(v.write_file(0, "long file name.text", b"1"), "LONG_F~1.TEX")
        self.assertEqual(v.write_file(0, "long file nice.text", b"1"), "LONG_F~2.TEX")
        self.assertEqual(v.write_file(0, "日本語のファイル.txt", b"1"), "日本語~1.TXT")
        self.assertEqual(v.write_file(0, "🎵.mid", b"1"), "_~1.MID")
        self.assertEqual(v.write_file(0, "ァｱｱ.x", b"1"), "ァｱｱ.X")
        e = v.find(0, "ァｱｱ.x")
        for bad in ("toolongname", "a b", "a/b", "日本語の本", ""):
            with self.assertRaises(DiskError):
                v.rename(0, e, bad)
        with self.assertRaises(DiskError):
            v.rename(0, e, "LONG_F~1.TEX")
        v.rename(0, e, "ok.txt")
        self.assertEqual(v.find(0, "OK.TXT").short, "OK.TXT")
        # 1 バイト目が 0xE5 になる漢字 (0x05 に置き換えて保存される)
        ch = b"\xE5\x40".decode("cp932")
        v.write_file(0, ch + ".TXT", b"e5")
        self.assertEqual(v.read_file(v.find(0, ch + ".TXT")), b"e5")
        self.assertEqual(v.check(), [])

    def test_move_dir_and_loop_guard(self):
        v = self.vol(self.fd())
        a = v.mkdir(0, "A")
        b = v.mkdir(a, "B")
        c = v.mkdir(0, "C")
        v.write_file(b, "X.TXT", b"x")
        with self.assertRaises(DiskError):
            v.move(v.find(0, "A"), b)
        v.move(v.find(a, "B"), c)
        self.assertTrue(v._inside(b, c))
        self.assertEqual([("/".join(p)) for p, _ in v.walk(v.find(0, "C"))], ["C", "C/B", "C/B/X.TXT"])
        self.assertEqual(v.check(), [])

    def test_meta(self):
        v = self.vol(self.fd())
        v.write_file(0, "A.TXT", b"1", T)
        v.set_meta(v.find(0, "A.TXT"), attr=fat.ATTR_RO | fat.ATTR_HIDDEN)
        e = v.find(0, "A.TXT")
        self.assertEqual((e.attr, e.mtime), (3, T))

    def test_lfn_read_and_cleanup(self):
        """Windows が付けた長い名前を読め、削除・移動・改名でゴミを残さない。"""
        v = self.vol(self.fd())
        v.write_file(0, "LONGNA~1.TXT", b"lfn", T)
        raw = v.find(0, "LONGNA~1.TXT").raw
        name = "Long name です.txt"
        chk = 0
        for x in raw[:11]:
            chk = ((chk & 1) << 7 | chk >> 1) + x & 0xFF
        u = (name + "\0").encode("utf-16-le").ljust(52, b"\xFF")
        with v.transaction():
            v.delete(v.find(0, "LONGNA~1.TXT"))
            pos = v._new_slots(0, 3)
            for k, seq in ((1, 0x42), (0, 1)):
                w = u[k * 26:k * 26 + 26]
                v.img.write(pos[1 - k], bytes([seq]) + w[:10] + bytes([15, 0, chk]) + w[10:22] + b"\0\0" + w[22:])
            v.img.write(pos[2], raw[:26] + b"\0\0" + bytes(4))
        e = v.find(0, name)
        self.assertEqual((e.name, len(e.slots)), (name, 3))
        d = v.mkdir(0, "D")
        v.move(e, d)
        self.assertEqual([x.name for x in v.list(d)], [name])
        self.assertEqual([x.name for x in v.list(0)], ["D"])
        v.rename(d, v.find(d, name), "S.TXT")
        self.assertEqual([x.name for x in v.list(d)], ["S.TXT"])
        self.assertEqual(v.check(), [])

    def test_check_finds_crosslink(self):
        v = self.vol(self.fd())
        v.write_file(0, "A", bytes(3000))
        v.write_file(0, "B", bytes(3000))
        a, b = v.find(0, "A"), v.find(0, "B")
        with v.transaction():
            v._set(a.cluster, b.cluster)
        self.assertTrue(any("クロスリンク" in s for s in v.serious_problems()))

    def test_backup(self):
        p = self.fd()
        v = self.vol(p)
        b1, b2 = v.img.backup(), v.img.backup()
        self.assertNotEqual(b1, b2)
        self.assertEqual(open(b1, "rb").read(), open(p, "rb").read())


class Repair(Base):
    GEO = (77, 2, 8, 1024)

    def filled_fd(self):
        p = self.put("src.hdm", format_floppy(self.GEO))
        v = self.vol(p)
        self.want = {"/A.TXT": b"hello" * 999, "/D": None, "/D/B.BIN": bytes(range(256)) * 40}
        v.write_file(0, "A.TXT", self.want["/A.TXT"])
        v.write_file(v.mkdir(0, "D"), "B.BIN", self.want["/D/B.BIN"])
        with open(p, "rb") as f:
            return f.read()

    def slurp(self, p):
        with open(p, "rb") as f:
            return f.read()

    def fix(self, name, data, in_place=False):
        """診断 → 修復。診断とコピー修復で元のファイルが変わらないことも見る。"""
        p = self.put(name, data)
        sig = images._signature(p)
        d = repair.diagnose(p)
        self.assertTrue(d and d.fixes, d and d.reason)
        self.assertEqual(self.slurp(p), data)
        out, bak = repair.apply_fix(p, d.fixes[0], in_place, sig)
        if not in_place:
            self.assertNotEqual(out, p)
            self.assertEqual(self.slurp(p), data)
        elif not d.fixes[0].blank:
            self.assertEqual(self.slurp(bak), data)
        self.assertIsNone(repair.diagnose(out))
        return out, d

    def files(self, p):
        v = self.vol(p)
        return ref_tree(v.img.read(0, v.img.size), v.off, v.bits)

    def test_blank_hard(self):
        for geo in ((640, 8, 32, 512), (7695, 8, 17, 512), (60, 8, 17, 512), (300, 8, 17, 512)):
            for boot in (b"", b"\x33\xC0\xCB"):
                with self.subTest(str(geo) + str(boot)):
                    size = geo[0] * geo[1] * geo[2] * geo[3]
                    p = os.path.join(self.tmp.name, "blank.nhd")
                    with open(p, "wb") as f:
                        f.write(nhd(boot, *geo))
                        f.truncate(512 + size)
                    d = repair.diagnose(p)
                    out, bak = repair.apply_fix(p, d.fixes[0], True)
                    self.assertEqual((out, bak, os.path.getsize(p)), (p, None, 512 + size))
                    v = self.vol(p)
                    self.assertGreater(v.total_bytes, size * 0.96)
                    self.assertLessEqual(v.off + v.bpb.total * 512, size)
                    self.assertEqual(v.bits, 16 if size > 17 << 20 else 12)
                    # FAT の種類は、区画の種別とクラスタ数のどちらで判断しても一致すること
                    self.assertEqual(v.bits, 12 if v.nclus < 4085 else 16)
                    self.assertEqual(v.nclus, (v.bpb.total * 512 - (v.data_off - v.off)) // v.csize)
                    self.exercise(p, 25, v.bits)
                    for x in self.opened:
                        x.img.close()

    def test_blank_floppy(self):
        for ext in ("hdm", "d88", "fdi", "nfd"):
            for fill in (b"\0", b"\xE5"):
                raw = images.build_floppy(ext, self.GEO, fill * 1261568)
                p, d = self.fix("b." + ext, raw, True)
                self.assertTrue(d.fixes[0].blank)
                self.exercise(p, 20)
        empty = b"NEW".ljust(26, b"\0") + b"\0\x20" + struct.pack("<I", 688) + bytes(656)     # NP2 が作る空の D88
        p, _ = self.fix("np2.d88", empty, True)
        self.exercise(p, 20)

    def test_foreign_disks_are_never_formatted(self):
        rnd = random.Random(3)
        game = b"\xEB\x10" + rnd.randbytes(1261566)
        sparse = bytearray(1261568)
        sparse[600000:600100] = b"GAME DATA!" * 10
        basic = b"\0" * 900000 + b"\xFF" * 361568
        for data in (game, bytes(sparse), basic):
            for ext in ("hdm", "d88"):
                p = self.put("g." + ext, images.build_floppy(ext, self.GEO, data))
                self.assertEqual(repair.diagnose(p).fixes, [])
        geo = (640, 8, 32, 512)
        body = bytearray(640 * 8 * 32 * 512)
        body[70000000:70000004] = b"data"
        p = self.put("g.nhd", nhd(bytes(body), *geo))
        self.assertEqual(repair.diagnose(p).fixes, [])

    def test_floppy_damage(self):
        good = self.filled_fd()
        boot = b"\xF6" * 1024 + good[1024:]
        fat1 = good[:1024] + b"\0" * 2048 + good[3072:]
        both = b"\0" * 3072 + good[3072:]
        idb = good[:1024] + b"\0\0\0" + good[1027:3072] + b"\0\0\0" + good[3075:]
        for n, data in enumerate((boot, fat1, both, idb)):
            for ext in ("hdm", "d88"):
                with self.subTest(f"{n}{ext}"):
                    if n == 0:      # BPB だけの破損は修復しなくても開ける
                        p = self.put("ok." + ext, images.build_floppy(ext, self.GEO, data))
                        self.assertIsNone(repair.diagnose(p))
                        continue
                    for place in (False, True):
                        p, _ = self.fix("x%d%d.%s" % (n, place, ext), images.build_floppy(ext, self.GEO, data), place)
                        self.assertEqual(self.files(p), self.want)

    def test_floppy_container(self):
        good = self.filled_fd()
        fdi = images.build_floppy("fdi", self.GEO, good)
        p, d = self.fix("cut.hdm", good[:900000])
        self.assertEqual(self.files(p), self.want)
        self.assertIn("切れて", d.reason)
        self.assertEqual(self.files(self.fix("long.hdm", good + b"xyz")[0]), self.want)
        self.assertEqual(self.files(self.fix("cut.fdi", fdi[:900000])[0]), self.want)
        self.assertEqual(self.files(self.fix("head.fdi", b"\0" * 4096 + good)[0]), self.want)
        p, _ = self.fix("wrong.hdm", images.build_floppy("d88", self.GEO, good))
        self.assertTrue(p.endswith("_修復.d88"))
        self.assertEqual(self.files(p), self.want)
        p, _ = self.fix("wrong.d88", good)
        self.assertEqual(self.files(p), self.want)
        self.assertEqual(repair.diagnose(self.put("zero.d88", b"")).fixes, [])

    def test_hard_damage(self):
        geo = (600, 8, 17, 512)
        body, off = make_fat_hd(*geo, 3, 16, 1024, 2, 0x11)
        for ext, wrap in (("nhd", nhd), ("hdi", hdi)):
            src = self.put("s." + ext, wrap(body, *geo))
            v = self.vol(src)
            v.write_file(v.mkdir(0, "D"), "F.BIN", b"data" * 5000)
            # ファイルの中に別のディスクイメージがあっても、区画と取り違えない
            v.write_file(0, "IMAGE.HDM", format_floppy(self.GEO))
            want = self.files(src)
            full = self.slurp(src)
            hs = 512 if ext == "nhd" else 4096
            data = full[hs:]
            cases = {"table": full[:hs + 512] + bytes(512) + full[hs + 1024:],
                     "tablejunk": full[:hs + 512] + b"\x99" * 512 + full[hs + 1024:],
                     "ipl": full[:hs] + bytes(1024) + full[hs + 1024:],
                     "geometry": wrap(data, 255, 8, 40, 512),
                     "both": wrap(data[:512] + bytes(512) + data[1024:], 255, 8, 40, 512),
                     "header": b"\0" * 512 + full[512:]}
            for n, d in cases.items():
                for place in (False, True):
                    with self.subTest(ext + n + str(place)):
                        p, _ = self.fix("%s%d.%s" % (n, place, ext), d, place)
                        self.assertEqual(self.files(p), want)
                        self.assertEqual(self.vol(p).off, off)
                        self.assertEqual(self.slurp(p)[hs + off:], full[hs + off:])

    def test_multi_d88(self):
        one = images.build_floppy("d88", self.GEO, format_floppy(self.GEO), "A")
        two = images.build_floppy("d88", self.GEO, bytes(1261568), "B")
        p = self.put("m.d88", one + two)
        d = repair.diagnose(p)
        out, _ = repair.apply_fix(p, d.fixes[0], False)
        self.assertIsNone(repair.diagnose(out))
        self.assertEqual(self.slurp(out)[:len(one)], one)

    def test_changed_file_is_refused(self):
        p = self.put("b.hdm", bytes(1261568))
        sig = images._signature(p)
        d = repair.diagnose(p)
        with open(p, "r+b") as f:
            f.write(b"NEW DATA")
        os.utime(p, (5, 5))
        with self.assertRaises(DiskError):
            repair.apply_fix(p, d.fixes[0], True, sig)

    def test_fuzz(self):
        rnd = random.Random(9)
        good = self.filled_fd()
        for n in range(60):
            ext = rnd.choice(["d88", "fdi", "nfd", "hdm"])
            d = bytearray(images.build_floppy(ext, self.GEO, good))
            for _ in range(rnd.choice([3, 60])):
                d[rnd.randrange(6000)] = rnd.randrange(256)
            p = self.put("f%d.%s" % (n, ext), d[:rnd.choice([len(d), rnd.randrange(len(d))])])
            r = repair.diagnose(p)
            if r and r.fixes:
                out, _ = repair.apply_fix(p, r.fixes[0], False)
                self.vol(out).list()


class MacNames(Base):
    def test_decomposed_names(self):
        """Mac の分解された濁点は 1 文字にまとめ、cp932 の別字体は変えない。"""
        self.assertEqual(fat.compose("\u30b1\u3099\u30fc\u30e0\u306f\u309a.TXT"), "\u30b2\u30fc\u30e0\u3071.TXT")
        self.assertEqual(fat.compose("\ufa19\u795e"), "\ufa19\u795e")
        self.assertEqual(fat.encode_name("\u304b\u3099.TXT"), ("\u304c".encode("cp932").ljust(8) + b"TXT", True))


class JunkEntries(Base):
    """目次の一部が別のデータになったフォルダーの検査と修復。"""
    TEXT = b"\x01XY^_ 0,15,115.,0,\r\n;\xbd\xc4\xde\xd7\xd1; v:8 0,2500,0.,4,"

    def make(self, bits=16):
        spec = {16: (600, 8, 17, 512, 1, 16, 1024, 2, 0x11), 32: (1200, 8, 17, 512, 1, 32, 512, 1, 0x61)}[bits]
        body, _ = make_fat_hd(*spec)
        p = self.put("j.nhd", nhd(body, *spec[:4]))
        v = self.vol(p)
        data = {}
        a = v.mkdir(0, "DATA")
        d = v.mkdir(a, "D")
        for i in range(12):
            data[f"F{i}.TXT"] = os.urandom(3000 + i)
            v.write_file(0, f"F{i}.TXT", data[f"F{i}.TXT"])
        v.write_file(d, "KEEP.TXT", b"keep")
        v.write_file(v.mkdir(d, "SUB"), "IN.TXT", b"in")
        self.assertEqual(v.check(), [])
        self.assertEqual(v.junk, {})
        return p, v, a, d, data

    def after(self, v, data, d):
        v.remove_junk()
        self.assertEqual(v.serious_problems(), [])
        self.assertEqual(v.junk, {})
        self.assertEqual([e.name for e in v.list(d)], ["KEEP.TXT", "SUB"])
        self.assertEqual(v.read_file(v.find(d, "KEEP.TXT")), b"keep")
        self.assertEqual([e.name for e in v.list(v.find(d, "SUB").cluster)], ["IN.TXT"])
        for n, b in data.items():
            self.assertEqual(v.read_file(v.find(0, n)), b)

    def test_tail(self):
        for bits in (16, 32):
            _, v, a, d, data = self.make(bits)
            with v.transaction():
                size = v.csize - 128
                junk = bytearray((self.TEXT * 60)[:size])
                junk[0:32] = v._pack(b"\x01\x02,;    ???", 0x20, v.find(0, "F3.TXT").cluster, 3003, None)   # 正常なファイルを指す
                v.img.write(v._coff(d) + 128, bytes(junk))
            bad = v.serious_problems()
            self.assertEqual(len(bad), 1, bad)
            self.assertIn("/DATA/D", bad[0])
            self.after(v, data, d)

    def test_shared_cluster(self):
        """目次の続きがほかのファイルと同じクラスタなら、そのファイルには触らない。"""
        _, v, a, d, data = self.make()
        body = (self.TEXT * 60)[:v.csize]
        v.write_file(0, "MUSIC.TXT", body)
        data["MUSIC.TXT"] = body
        with v.transaction():
            v._set(d, v.find(0, "MUSIC.TXT").cluster)
            v.img.write(v._coff(d) + 128, (self.TEXT * 60)[:v.csize - 128])
        self.assertTrue(v.serious_problems() and v.junk)
        v.remove_junk()
        self.assertEqual(v.serious_problems(), [])
        d = v.find(a, "D").cluster
        self.after(v, data, d)

    def test_odd_but_sound_names(self):
        """飾りの名前などは、つじつまが合っていれば壊れているとしない。"""
        _, v, a, d, data = self.make()
        with v.transaction():
            v.img.write(v.find(0, "F1.TXT").slots[-1], b"\x86\x01+,=;  ???")
        self.assertEqual(v.serious_problems(), [])
        self.assertEqual(v.junk, {})


if __name__ == "__main__":
    unittest.main()
