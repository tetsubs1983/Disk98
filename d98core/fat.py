"""PC-98 の区画表と FAT12/16/32 の読み書き。"""
from __future__ import annotations

import re
import struct
import unicodedata
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime

from .images import DiskError, Image

ATTR_RO, ATTR_HIDDEN, ATTR_SYSTEM, ATTR_VOLUME, ATTR_DIR, ATTR_ARCHIVE = 1, 2, 4, 8, 16, 32
BAD_CHARS = set('"*+,./:;<=>?[\\]| ')

# ジオメトリ (セクタ長, セクタ/トラック) → 標準 BPB。古い DOS の BPB 無しディスク用と新規フォーマット用
#   bps, spc, reserved, fats, root, total, media, spf
STD_BPB = {
    (1024, 8): (1024, 1, 1, 2, 192, 1232, 0xFE, 2),
    (512, 15): (512, 1, 1, 2, 224, 2400, 0xF9, 7),
    (512, 18): (512, 1, 1, 2, 224, 2880, 0xF0, 9),
    (512, 9): (512, 2, 1, 2, 112, 1440, 0xF9, 3),
    (512, 8): (512, 2, 1, 2, 112, 1280, 0xFB, 2),
}
STD_BPB_2D = {
    (512, 9): (512, 2, 1, 2, 112, 720, 0xFD, 2),
    (512, 8): (512, 2, 1, 2, 112, 640, 0xFF, 1),
}


@dataclass
class Bpb:
    bps: int
    spc: int
    reserved: int
    fats: int
    root: int
    total: int
    media: int
    spf: int
    root_cluster: int = 0
    ext_flags: int = 0
    fsinfo: int = 0


def parse_bpb(b: bytes) -> Bpb | None:
    if len(b) < 90:
        return None
    bps, spc, res, fats, root, tot, media, spf = struct.unpack_from("<HBHBHHBH", b, 11)
    if tot == 0:
        tot = struct.unpack_from("<I", b, 32)[0]
    rc = flags = fsi = 0
    if spf == 0 and root == 0:
        spf, flags, _ver, rc, fsi = struct.unpack_from("<IHHIH", b, 36)
        if rc < 2:
            return None
    if (bps not in (128, 256, 512, 1024, 2048, 4096) or spc == 0 or spc & (spc - 1) or res == 0
            or fats not in (1, 2) or spf == 0 or tot == 0 or media < 0xF0 or (root == 0 and not rc)):
        return None
    if res + fats * spf + (root * 32 + bps - 1) // bps >= tot:
        return None
    return Bpb(bps, spc, res, fats, root, tot, media, spf, rc, flags, fsi)


@dataclass
class Partition:
    offset: int
    name: str = ""
    sid: int = -1
    bpb: Bpb | None = None
    note: str = ""


def _fat_id_ok(img, off, bpb):
    try:
        b = img.read(off + bpb.reserved * bpb.bps, 3)
    except DiskError:
        return False
    return b[0] >= 0xF0 and b[1] & 0x0F == 0x0F and b[2] == 0xFF


def _bpb_at(img: Image, off):
    try:
        bpb = parse_bpb(img.read(off, 512))
    except DiskError:
        return None
    return bpb if bpb and _fat_id_ok(img, off, bpb) else None


def _pc98_table(img: Image, geometries):
    ss = img.sector_size
    best = []
    for tbl in dict.fromkeys((ss, 0x200, 0x100, 0x400)):
        try:
            raw = img.read(tbl, 512)
        except DiskError:
            continue
        for heads, spt in geometries:
            parts, good = [], 0
            for i in range(0, 512, 32):
                e = raw[i:i + 32]
                mid, sid, _, isec, ihd, icyl, dsec, dhd, dcyl, _esec, _ehd, ecyl = struct.unpack_from("<BBHBBHBBHBBH", e)
                if not mid or not sid or ecyl < dcyl or dhd >= heads or dsec > spt or ihd >= heads or isec > spt:
                    continue
                name = e[16:].split(b"\0")[0].decode("cp932", "replace").strip()
                bpb = off = None
                for c, h, s in dict.fromkeys(((dcyl, dhd, dsec), (icyl, ihd, isec))):
                    cand = ((c * heads + h) * spt + s) * ss
                    if cand == 0 or cand >= img.size:
                        continue
                    off = cand if off is None else off
                    bpb = _bpb_at(img, cand)
                    if bpb:
                        off = cand
                        break
                if off is None:
                    continue
                good += bool(bpb)
                if all(p.offset != off for p in parts):
                    parts.append(Partition(off, name, sid & 0x7F, bpb, "" if bpb else "FAT 以外の区画、または未フォーマット"))
            if good and good > sum(p.bpb is not None for p in best):
                best = parts
                img.heads, img.spt = heads, spt
                img.cyls = max(1, img.total // (heads * spt))
    return best


def _mbr(img: Image):
    ss, parts, seen = 512, [], set()

    def walk(lba, ext_base, depth):
        if depth > 32 or lba in seen:
            return
        seen.add(lba)
        try:
            b = img.read(lba * ss, 512)
        except DiskError:
            return
        if b[510:] != b"\x55\xAA":
            return
        for i in range(446, 510, 16):
            t = b[i + 4]
            start = struct.unpack_from("<I", b, i + 8)[0]
            if not t or not start:
                continue
            if t in (5, 0x0F):
                walk((ext_base or 0) + start, ext_base or start, depth + 1)
            else:
                bpb = _bpb_at(img, (lba + start) * ss)
                if bpb:
                    parts.append(Partition((lba + start) * ss, "", -1, bpb))
    walk(0, 0, 0)
    return parts


def find_partitions(img: Image) -> list[Partition]:
    if getattr(img, "error", None):
        raise DiskError(img.error)
    if img.is_floppy:
        bpb = _bpb_at(img, 0)
        if bpb and bpb.total * bpb.bps > img.size + bpb.bps * img.spt * 8:
            bpb = None                      # でたらめな BPB
        if not bpb:
            key = (img.sector_size, img.spt)
            std = (STD_BPB_2D if img.cyls <= 45 else STD_BPB).get(key)
            if std and _fat_id_ok(img, 0, Bpb(*std)):
                bpb = Bpb(*std)
        if not bpb:
            raise DiskError("MS-DOS (FAT) 形式のディスクではありません。\n"
                            "N88-BASIC や独自フォーマットのゲームディスク、未フォーマットのディスクは中身を表示できません。")
        return [Partition(0, img.label, -1, bpb)]
    geos = [(img.heads, img.spt)]
    if img.kind == "ベタ HDD":
        geos += [(8, 25), (8, 17), (16, 63), (255, 63), (15, 63), (16, 255), (8, 128)]
    parts = _pc98_table(img, geos) or _mbr(img)
    if not parts:
        bpb = _bpb_at(img, 0)
        if bpb:
            parts = [Partition(0, "", -1, bpb)]
    if not parts:
        raise DiskError("MS-DOS (FAT) の区画が見つかりません。\n未フォーマットか、対応していない形式のハードディスクです。")
    return parts


# --------------------------------------------------------------------------
# ファイル名
# --------------------------------------------------------------------------
def decode_name(raw: bytes) -> str:
    if raw[0] == 0x05:
        raw = b"\xE5" + raw[1:]
    base, ext = (p.rstrip(b" ").decode("cp932", "replace") for p in (raw[:8], raw[8:11]))
    return f"{base}.{ext}" if ext else base


def compose(name: str) -> str:
    """Mac のファイル名は「か」+「゛」のように分かれていることがあるので 1 文字にまとめる。

    全体を NFC にすると、cp932 にある別字体の漢字 (神 など) まで変わるため、記号の付いた文字だけを直す。
    """
    return re.sub("[^\u0300-\u036f\u3099\u309a][\u0300-\u036f\u3099\u309a]+",
                  lambda m: unicodedata.normalize("NFC", m[0]), name)


def encode_name(name: str):
    """8.3 の 11 バイトへ変換する。(raw, 元の名前どおりに入ったか) を返す。"""
    exact = True

    def conv(s, limit):
        nonlocal exact
        out = b""
        for ch in s:
            up = ch.upper() if ch.isascii() else ch
            try:
                b = up.encode("cp932")
            except UnicodeEncodeError:
                b, exact = b"_", False
            if up in BAD_CHARS or b[0] < 0x20 or b == b"\x7f":
                b, exact = b"_", False
            if len(out) + len(b) > limit:
                exact = False
                break
            out += b
        return out

    name = compose(name)
    stripped = name.strip().rstrip(".")
    if stripped != name:
        exact = False
    base, dot, ext = stripped.rpartition(".")
    if not dot:
        base, ext = stripped, ""
    if not base:
        base, ext, exact = ext or "_", "", False
    b, e = conv(base, 8), conv(ext, 3)
    raw = b.ljust(8) + e.ljust(3)
    if raw[0] == 0xE5:
        raw = b"\x05" + raw[1:]
    return raw, exact


def _printable(name):
    return "".join("・" if ch < " " or ch in "\x7f\ufffd" else ch for ch in name)


def _cut_sjis(b: bytes, limit):
    out = b""
    for ch in b.decode("cp932", "replace"):
        c = ch.encode("cp932", "replace")
        if len(out) + len(c) > limit:
            break
        out += c
    return out


def _dos_time(dt: datetime | None):
    dt = dt or datetime.now()
    if dt.year < 1980:
        dt = datetime(1980, 1, 1)
    elif dt.year > 2107:
        dt = datetime(2107, 12, 31)
    return (dt.hour << 11 | dt.minute << 5 | dt.second // 2,
            (dt.year - 1980) << 9 | dt.month << 5 | dt.day)


def _from_dos_time(t, d):
    try:
        return datetime(1980 + (d >> 9), d >> 5 & 15, d & 31, t >> 11, t >> 5 & 63, min(59, (t & 31) * 2))
    except ValueError:
        return None


@dataclass
class Entry:
    name: str                 # 表示名 (長い名前があればそれ)
    short: str
    raw: bytes                # 32 バイトのディレクトリエントリ
    attr: int
    size: int
    mtime: datetime | None
    cluster: int
    slots: list[int] = field(default_factory=list)   # LFN を含むエントリのバイト位置 (最後が本体)

    @property
    def is_dir(self):
        return bool(self.attr & ATTR_DIR)


# --------------------------------------------------------------------------
# ボリューム
# --------------------------------------------------------------------------
class Volume:
    """1 つの FAT 区画。ディレクトリは先頭クラスタ番号で指し、ルートは 0 とする。"""

    def __init__(self, img: Image, part: Partition):
        self.img, self.part = img, part
        b = self.bpb = part.bpb
        self.off = part.offset
        self.root_off = self.off + (b.reserved + b.fats * b.spf) * b.bps
        root_secs = (b.root * 32 + b.bps - 1) // b.bps
        self.data_off = self.root_off + root_secs * b.bps
        self.csize = b.spc * b.bps
        avail = min(self.off + b.total * b.bps, img.size) - self.data_off
        n = max(0, avail // self.csize)
        if b.root_cluster:
            self.bits = 32
        elif part.sid == 0x01:
            self.bits = 12
        elif part.sid in (0x11, 0x21) and b.spf * b.bps // 2 >= n:
            self.bits = 16
        else:
            self.bits = 12 if n < 4085 else 16
        self.nclus = min(n, b.spf * b.bps * 8 // self.bits - 2)
        self.eoc = {12: 0xFFF, 16: 0xFFFF, 32: 0x0FFFFFFF}[self.bits]
        self._depth = 0
        self.reload()

    # ---- FAT ----
    def reload(self):
        b = self.bpb
        copy = b.ext_flags & 15 if self.bits == 32 and b.ext_flags & 0x80 else 0
        self._mirror = not (self.bits == 32 and b.ext_flags & 0x80)
        self.fat = bytearray(self.img.read(self.off + (b.reserved + copy * b.spf) * b.bps, b.spf * b.bps))
        self._fat_dirty: set[int] = set()
        self._free = None
        self._hint = 2

    def get(self, c):
        f = self.fat
        if self.bits == 16:
            return f[c * 2] | f[c * 2 + 1] << 8
        if self.bits == 12:
            o = c * 3 // 2
            v = f[o] | f[o + 1] << 8
            return v >> 4 if c & 1 else v & 0xFFF
        return int.from_bytes(f[c * 4:c * 4 + 4], "little") & 0x0FFFFFFF

    def _set(self, c, v):
        f = self.fat
        if self.bits == 16:
            o, n = c * 2, 2
            f[o:o + 2] = struct.pack("<H", v)
        elif self.bits == 12:
            o, n = c * 3 // 2, 2
            old = f[o] | f[o + 1] << 8
            v = (old & 0x000F | v << 4) if c & 1 else (old & 0xF000 | v)
            f[o:o + 2] = struct.pack("<H", v)
        else:
            o, n = c * 4, 4
            old = int.from_bytes(f[o:o + 4], "little")
            f[o:o + 4] = struct.pack("<I", old & 0xF0000000 | v)
        self._fat_dirty.update((o // self.bpb.bps, (o + n - 1) // self.bpb.bps))

    def _is_eoc(self, v):
        return v >= self.eoc - 7

    def _is_bad(self, v):
        return v == self.eoc - 8

    def _flush_fat(self):
        b = self.bpb
        if not self._fat_dirty:
            return
        if not self._mirror:
            raise DiskError("FAT の二重化が無効なボリュームには書き込めません")
        for s in sorted(self._fat_dirty):
            chunk = bytes(self.fat[s * b.bps:(s + 1) * b.bps])
            for k in range(b.fats):
                self.img.write(self.off + (b.reserved + k * b.spf + s) * b.bps, chunk)
        self._fat_dirty.clear()
        if self.bits == 32 and 0 < b.fsinfo < b.reserved:
            o = self.off + b.fsinfo * b.bps
            if self.img.read(o + 484, 4) == b"rrAa":
                self.img.write(o + 488, b"\xFF" * 8)      # 空き数は不明 = OS に数え直させる

    @contextmanager
    def transaction(self):
        """ブロック全体をまとめて 1 回で書き込む。途中で失敗したら何も書かない。"""
        if self._depth:
            yield
            return
        if self.img.readonly_reason:
            raise DiskError("書き込めません: " + self.img.readonly_reason)
        self._depth = 1
        try:
            yield
            self._flush_fat()
            self.img.commit()
        except BaseException:
            self.img.rollback()
            self.reload()
            raise
        finally:
            self._depth = 0

    def chain(self, c) -> list[int]:
        out, seen = [], set()
        while True:
            if not 2 <= c < self.nclus + 2:
                raise DiskError("FAT のつながりが壊れています (範囲外のクラスタを指しています)")
            if c in seen:
                raise DiskError("FAT のつながりが壊れています (循環しています)")
            seen.add(c)
            out.append(c)
            v = self.get(c)
            if self._is_eoc(v):
                return out
            if v == 0 or self._is_bad(v):
                raise DiskError("FAT のつながりが壊れています (途中で切れています)")
            c = v

    def free_clusters(self):
        if self._free is None:
            self._free = sum(1 for c in range(2, self.nclus + 2) if self.get(c) == 0)
        return self._free

    @property
    def free_bytes(self):
        return self.free_clusters() * self.csize

    @property
    def total_bytes(self):
        return self.nclus * self.csize

    def _alloc(self, n) -> list[int]:
        if n > self.free_clusters():
            raise DiskError(f"ディスクの空き容量が足りません (必要 {n * self.csize:,} / 空き {self.free_bytes:,} バイト)")
        out, c, end = [], self._hint, self.nclus + 2
        for _ in range(self.nclus):
            if len(out) == n:
                break
            if c >= end:
                c = 2
            if self.get(c) == 0:
                out.append(c)
            c += 1
        for a, b in zip(out, out[1:] + [self.eoc]):
            self._set(a, b)
        self._free -= n
        self._hint = c
        return out

    def _release(self, clusters):
        for c in clusters:
            self._set(c, 0)
        if self._free is not None:
            self._free += len(clusters)
        if clusters:
            self._hint = min(self._hint, min(clusters))

    def _coff(self, c):
        return self.data_off + (c - 2) * self.csize

    def _runs(self, clusters):
        i = 0
        while i < len(clusters):
            j = i + 1
            while j < len(clusters) and clusters[j] == clusters[j - 1] + 1:
                j += 1
            yield clusters[i], j - i
            i = j

    # ---- ディレクトリ ----
    def _dir_extents(self, d):
        if d == 0 and self.bits != 32:
            return [(self.root_off, self.bpb.root * 32)]
        return [(self._coff(c), n * self.csize) for c, n in self._runs(self.chain(d or self.bpb.root_cluster))]

    def _dir_slots(self, d):
        """(バイト位置, 32 バイト) を並び順に返す。"""
        for off, n in self._dir_extents(d):
            data = self.img.read(off, n)
            for i in range(0, n, 32):
                yield off + i, data[i:i + 32]

    def _entries(self, d):
        lfn, slots = {}, []
        for pos, e in self._dir_slots(d):
            if e[0] == 0:
                return
            if e[0] == 0xE5:
                lfn, slots = {}, []
                continue
            if e[11] & 0x3F == 0x0F:
                if e[0] & 0x40:
                    lfn, slots = {}, []
                lfn[e[0] & 0x3F] = (e[13], e[1:11] + e[14:26] + e[28:32])
                slots.append(pos)
                continue
            name = short = decode_name(e[:11])
            chk = 0
            for b in e[:11]:
                chk = ((chk & 1) << 7 | chk >> 1) + b & 0xFF
            if lfn and sorted(lfn) == list(range(1, len(lfn) + 1)) and all(v[0] == chk for v in lfn.values()):
                name = b"".join(lfn[k][1] for k in sorted(lfn)).decode("utf-16-le", "replace").split("\0")[0]
            else:
                slots = []
            hi, t, dt, lo, size = struct.unpack_from("<HHHHI", e, 20)
            cl = lo | (hi << 16 if self.bits == 32 else 0)
            yield Entry(name or short, short, bytes(e), e[11], size, _from_dos_time(t, dt), cl, slots + [pos])
            lfn, slots = {}, []

    def list(self, d=0) -> list[Entry]:
        return [e for e in self._entries(d) if not e.attr & ATTR_VOLUME and e.raw[0] != 0x2E]

    def label(self):
        for e in self._entries(0):
            if e.attr & ATTR_VOLUME and not e.attr & ATTR_DIR:
                b = e.raw[:11]
                return (b"\xE5" + b[1:] if b[0] == 5 else b).rstrip().decode("cp932", "replace")
        return ""

    def find(self, d, name):
        key = name.casefold()
        for e in self.list(d):
            if key in (e.name.casefold(), e.short.casefold()):
                return e
        return None

    def _new_slots(self, d, n):
        """連続した n 個の空きスロットを確保する。"""
        run, total, ended = [], 0, False
        for pos, e in self._dir_slots(d):
            total += 1
            if ended or e[0] in (0, 0xE5):
                ended = ended or e[0] == 0
                run.append((pos, ended))
                if len(run) == n + 1 or (len(run) == n and not ended):
                    break
            else:
                run = []
        if len(run) < n:
            if d == 0 and self.bits != 32:
                raise DiskError(f"ルートフォルダに入れられる数の上限 ({self.bpb.root} 個) に達しています")
            if total + self.csize // 32 > 65536:
                raise DiskError("フォルダ内のファイル数が上限に達しています")
            last = self.chain(d or self.bpb.root_cluster)[-1]
            new = self._alloc(1)[0]
            self._set(last, new)
            self.img.write(self._coff(new), bytes(self.csize))
            run += [(self._coff(new) + i * 32, True) for i in range(self.csize // 32)]
        if len(run) > n and run[n - 1][1]:
            self.img.write(run[n][0], b"\0")      # 終端マークを 1 つ後ろへずらす
        return [p for p, _ in run[:n]]

    def _used_raw(self, d):
        return {e.raw[:11] for e in self._entries(d) if not e.attr & ATTR_VOLUME}

    def unique_raw(self, d, name):
        """name を 8.3 に収める。収まらなければ ~1 形式で重ならない名前を作る。"""
        raw, exact = encode_name(name)
        used = self._used_raw(d)
        if exact and raw not in used:
            return raw
        base = (b"\xE5" + raw[1:8] if raw[0] == 5 else raw[:8]).rstrip()
        for i in range(1, 100000):
            tail = b"~%d" % i
            b = _cut_sjis(base, 8 - len(tail)) + tail
            cand = b.ljust(8) + raw[8:]
            if cand[0] == 0xE5:
                cand = b"\x05" + cand[1:]
            if cand not in used:
                return cand
        raise DiskError("使える名前が作れません: " + name)

    def _exact_raw(self, d, name, ignore=None):
        raw, exact = encode_name(name)
        if not exact:
            raise DiskError(f"「{name}」は使えません。\n名前は半角 8 文字 (全角 4 文字) + 拡張子 3 文字まで、"
                            '空白と " * + , / : ; < = > ? [ \\ ] | は使えません。')
        if raw in self._used_raw(d) and raw != ignore:
            raise DiskError(f"「{decode_name(raw)}」は既にあります")
        return raw

    def _pack(self, raw, attr, cluster, size, mtime):
        t, d = _dos_time(mtime)
        return raw + bytes([attr]) + bytes(8) + struct.pack(
            "<HHHHI", cluster >> 16 if self.bits == 32 else 0, t, d, cluster & 0xFFFF, size)

    # ---- ファイル操作 ----
    def read_file(self, e: Entry) -> bytes:
        if not e.size:
            return b""
        ch = self.chain(e.cluster)
        need = -(-e.size // self.csize)
        if len(ch) < need:
            raise DiskError(f"「{e.name}」の FAT のつながりがファイルサイズより短く、壊れています")
        return b"".join(self.img.read(self._coff(c), n * self.csize) for c, n in self._runs(ch[:need]))[:e.size]

    def write_file(self, d, name, data: bytes, mtime=None, attr=ATTR_ARCHIVE) -> str:
        """同名ファイルがあれば中身を置き換え、無ければ作る。実際に付いた名前を返す。"""
        if len(data) >= 1 << 32:
            raise DiskError("4GB 以上のファイルは入れられません")
        with self.transaction():
            old = self.find(d, name)
            if old and old.is_dir:
                raise DiskError(f"「{name}」と同じ名前のフォルダがあります")
            if old and old.cluster:
                self._release(self.chain(old.cluster))
            if old:
                raw, pos = old.raw[:11], old.slots[-1]
            else:
                raw, pos = self.unique_raw(d, name), self._new_slots(d, 1)[0]
            clusters = self._alloc(-(-len(data) // self.csize)) if data else []
            done = 0
            for c, n in self._runs(clusters):
                k = n * self.csize
                self.img.write(self._coff(c), data[done:done + k].ljust(k, b"\0"))
                done += k
            self.img.write(pos, self._pack(raw, attr & 0x27, clusters[0] if clusters else 0, len(data), mtime))
            return decode_name(raw)

    def mkdir(self, d, name, mtime=None, strict=False) -> int:
        """フォルダを作り、その先頭クラスタを返す。"""
        with self.transaction():
            raw = self._exact_raw(d, name) if strict else self.unique_raw(d, name)
            pos = self._new_slots(d, 1)[0]
            c = self._alloc(1)[0]
            body = (self._pack(b".".ljust(11), ATTR_DIR, c, 0, mtime)
                    + self._pack(b"..".ljust(11), ATTR_DIR, d, 0, mtime))
            self.img.write(self._coff(c), body.ljust(self.csize, b"\0"))
            self.img.write(pos, self._pack(raw, ATTR_DIR, c, 0, mtime))
            return c

    def _drop_slots(self, e):
        for p in e.slots:
            self.img.write(p, b"\xE5")

    def delete(self, e: Entry):
        with self.transaction():
            if e.is_dir:
                for k in self.list(e.cluster):
                    self.delete(k)
            if e.cluster:
                self._release(self.chain(e.cluster))
            self._drop_slots(e)

    def rename(self, d, e: Entry, name):
        with self.transaction():
            raw = self._exact_raw(d, name, e.raw[:11])
            self.img.write(e.slots[-1], raw)
            for p in e.slots[:-1]:
                self.img.write(p, b"\xE5")

    def move(self, e: Entry, dst):
        """同じボリューム内の別フォルダへ移す。"""
        with self.transaction():
            if e.is_dir and self._inside(dst, e.cluster):
                raise DiskError("フォルダを自分自身の中へは移動できません")
            if e.raw[:11] in self._used_raw(dst):
                raise DiskError(f"移動先に「{e.short}」が既にあります")
            old = [self.img.read(p, 32) for p in e.slots]
            for p, b in zip(self._new_slots(dst, len(old)), old):
                self.img.write(p, b)
            self._drop_slots(e)
            if e.is_dir:
                o = self._coff(e.cluster) + 32
                b = self.img.read(o, 32)
                if b[:2] == b"..":
                    self.img.write(o + 26, struct.pack("<H", dst & 0xFFFF))
                    if self.bits == 32:
                        self.img.write(o + 20, struct.pack("<H", dst >> 16))

    def _inside(self, d, ancestor):
        seen = set()
        while d and d not in seen:
            if d == ancestor:
                return True
            seen.add(d)
            b = self.img.read(self._coff(d) + 32, 32)
            if b[:2] != b"..":
                return False
            d = struct.unpack_from("<H", b, 26)[0] | (struct.unpack_from("<H", b, 20)[0] << 16 if self.bits == 32 else 0)
        return False

    def set_meta(self, e: Entry, attr=None, mtime=None):
        with self.transaction():
            if attr is not None:
                self.img.write(e.slots[-1] + 11, bytes([e.attr & ~0x27 | attr & 0x27]))
            if mtime is not None:
                self.img.write(e.slots[-1] + 22, struct.pack("<HH", *_dos_time(mtime)))

    def walk(self, e: Entry, path=()):
        """e とその配下を (相対パス, Entry) で返す。"""
        if len(path) > 64:
            raise DiskError("フォルダの階層が壊れています")
        path = path + (e.name,)
        yield path, e
        if e.is_dir:
            for k in self.list(e.cluster):
                yield from self.walk(k, path)

    # ---- 検査 ----
    junk: dict = {}             # 検査で見つけた壊れた項目 {フォルダーの先頭クラスタ: (表示名, [Entry])}
    _shared: set = set()

    @staticmethod
    def _odd_name(e: Entry):
        """MS-DOS では付けられない名前か (飾りの名前のこともあるので、これだけでは壊れているとしない)。"""
        raw = b"\xE5" + e.raw[1:11] if e.raw[0] == 5 else e.raw[:11]
        if raw[0] == 0x20:
            return True
        for part in (raw[:8], raw[8:]):
            try:
                t = part.decode("cp932")
            except UnicodeDecodeError:
                return True
            if any(ch != " " and (ch in BAD_CHARS or ch < " " or ch == "\x7f") for ch in t):
                return True
        return False

    def _bad_entry(self, e: Entry):
        """クラスタや大きさのつじつまが合わない項目か。"""
        if e.attr & ATTR_VOLUME:
            return bool(e.cluster or e.size)
        if not e.cluster:
            return e.is_dir or e.size > 0
        try:
            n = len(self.chain(e.cluster))
        except DiskError:
            return True
        if e.is_dir:
            return e.size != 0 or self.img.read(self._coff(e.cluster), 11) != b".".ljust(11)
        return n != -(-e.size // self.csize)

    def remove_junk(self):
        """直前の検査で見つけた壊れた項目を目次から外す。

        壊れた項目が指すクラスタは正常なファイルのものかもしれないので、解放も変更もしない。
        """
        with self.transaction():
            for d, (path, junk) in self.junk.items():
                fixed_root = d == 0 and self.bits != 32
                clusters = [] if fixed_root else self.chain(d or self.bpb.root_cluster)
                dots = d == 0 or self.img.read(self._coff(d), 11) == b".".ljust(11)
                if dots and not self._shared & set(clusters):
                    for e in junk:
                        self._drop_slots(e)
                elif d == 0:
                    raise DiskError("ルートフォルダがほかのファイルと重なっているため、修復できません")
                else:
                    self._rebuild_dir(d, path, {e.slots[-1] for e in junk})
        self.junk = {}

    def _rebuild_dir(self, d, path, skip):
        """目次がほかのファイルと重なっているか先頭が失われたフォルダーを、残せる項目だけで別の場所に作り直す。"""
        up, me = 0, None
        for name in path.strip("/").split("/"):
            me = next((e for e in self.list(up) if _printable(e.name) == name and e.is_dir), None)
            if not me:
                raise DiskError(f"{path}: 修復できません")
            parent, up = up, me.cluster
        if me.cluster != d:
            raise DiskError(f"{path}: 修復できません")
        keep = [e for e in self._entries(d) if e.raw[0] != 0x2E and e.slots[-1] not in skip]
        new = self._alloc(-(-(len(keep) + 2) * 32 // self.csize))
        body = (self._pack(b".".ljust(11), ATTR_DIR, new[0], 0, me.mtime)
                + self._pack(b"..".ljust(11), ATTR_DIR, parent, 0, me.mtime) + b"".join(e.raw for e in keep))
        body = body.ljust(len(new) * self.csize, b"\0")
        for i, c in enumerate(new):
            self.img.write(self._coff(c), body[i * self.csize:(i + 1) * self.csize])
        for e in keep:                  # 子フォルダーの「..」を新しい場所へ向ける
            if e.is_dir and self.img.read(self._coff(e.cluster) + 32, 11) == b"..".ljust(11):
                self._point(self._coff(e.cluster) + 32, new[0])
        self._point(me.slots[-1], new[0])

    def _point(self, pos, c):
        self.img.write(pos + 26, struct.pack("<H", c & 0xFFFF))
        if self.bits == 32:
            self.img.write(pos + 20, struct.pack("<H", c >> 16))

    def check(self) -> list[str]:
        """整合性を調べて問題点を返す。ディスクは変更しない。"""
        out, owner = [], {}

        def use(name, c):
            n = 0
            seen = set()
            while True:
                if not 2 <= c < self.nclus + 2:
                    out.append(f"{name}: 範囲外のクラスタ {c} を指しています")
                    return n
                if c in seen:
                    out.append(f"{name}: FAT が循環しています")
                    return n
                if c in owner:
                    self._shared.add(c)
                    out.append(f"{name}: 「{owner[c]}」とクラスタ {c} を共有しています (クロスリンク)")
                    return n
                seen.add(c)
                owner[c] = name
                n += 1
                v = self.get(c)
                if self._is_eoc(v):
                    return n
                if v == 0 or self._is_bad(v):
                    out.append(f"{name}: FAT が途中で切れています")
                    return n
                c = v

        def scan(d, path, depth):
            if depth > 64:
                out.append(f"{path}: 階層が深すぎます")
                return
            try:
                items = list(self._entries(d))
            except DiskError as e:
                out.append(f"{path or '/'}: {str(e).splitlines()[0]}")
                return
            names, junk = set(), []
            for e in items:
                if e.raw[0] == 0x2E:
                    continue
                odd, bad = self._odd_name(e), self._bad_entry(e)
                if (bad and (odd or junk or e.attr & 0xC0)) or (odd and (junk or e.attr & 0xC0)):
                    junk.append(e)
                    continue
                if e.attr & ATTR_VOLUME:
                    continue
                if odd:                 # 名前だけがおかしいものは、ほかのファイルを全部見てから決める
                    later.append((d, path, depth, e))
                    continue
                p = f"{path}/{_printable(e.name)}"
                if e.raw[:11] in names:
                    out.append(f"{p}: 同じ名前が重複しています")
                names.add(e.raw[:11])
                entry(e, p, depth)
            if junk:
                self.junk[d] = path or "/", junk

        def entry(e, p, depth):
            before = len(out)
            n = use(p, e.cluster) if e.cluster else 0
            if e.is_dir:
                if not e.cluster:
                    out.append(f"{p}: フォルダの実体がありません")
                elif len(out) == before:
                    scan(e.cluster, p, depth + 1)
            elif len(out) == before and n != -(-e.size // self.csize):
                out.append(f"{p}: サイズ {e.size:,} と使用クラスタ数 {n} が合いません")

        self.junk, self._shared, later = {}, set(), []
        if self.bits == 32:
            use("(ルート)", self.bpb.root_cluster)
        scan(0, "", 0)
        while later:
            d, path, depth, e = later.pop(0)
            try:
                hit = e.cluster and any(c in owner for c in self.chain(e.cluster))
            except DiskError:
                hit = False
            if hit:
                self.junk.setdefault(d, (path or "/", []))[1].append(e)
            else:
                entry(e, f"{path}/{_printable(e.name)}", depth)
        out[:0] = [f"フォルダー「{p}」の目次に、壊れた項目が {len(es)} 個あります" for p, es in self.junk.values()]
        lost = sum(1 for c in range(2, self.nclus + 2)
                   if c not in owner and self.get(c) != 0 and not self._is_bad(self.get(c)))
        if lost:
            out.append(f"どのファイルにも属さない使用中クラスタが {lost} 個あります (容量の無駄だけで害はありません)")
        b = self.bpb
        if b.fats == 2 and self._mirror:
            other = self.img.read(self.off + (b.reserved + b.spf) * b.bps, len(self.fat))
            if other != bytes(self.fat):
                out.append("2 つの FAT の内容が一致しません")
        return out

    def serious_problems(self):
        """書き込むと被害が広がりうる問題だけを返す。"""
        return [p for p in self.check() if "害はありません" not in p and "使用クラスタ数" not in p]


def format_floppy(geometry, label="") -> bytes:
    """MS-DOS 形式で初期化した (起動はしない) フロッピーの中身を作る。"""
    cyls, heads, spt, ss = geometry
    std = (STD_BPB_2D if cyls <= 45 else STD_BPB)[(ss, spt)]
    bps, spc, res, fats, root, total, media, spf = std
    data = bytearray(cyls * heads * spt * ss)
    data[:3] = b"\xEB\x3C\x90"
    data[3:11] = b"DISK98  "
    struct.pack_into("<HBHBHHBHHHII", data, 11, *std, spt, heads, 0, 0)
    data[0x3E:0x42] = b"\xFA\xF4\xEB\xFD"          # cli / hlt / 繰り返し
    if ss == 512:
        data[510:512] = b"\x55\xAA"
    for k in range(fats):
        o = (res + k * spf) * bps
        data[o:o + 3] = bytes([media, 0xFF, 0xFF])
    label = label.strip()
    if label:
        raw = b""
        for ch in label.upper():
            c = ch.encode("cp932", "replace")
            if len(raw) + len(c) > 11:
                break
            raw += c
        raw = raw.ljust(11)
        if raw[0] == 0xE5:
            raw = b"\x05" + raw[1:]
        t, d = _dos_time(None)
        o = (res + fats * spf) * bps
        data[o:o + 32] = raw + bytes([ATTR_VOLUME]) + bytes(10) + struct.pack("<HHHI", t, d, 0, 0)
    data[(res + fats * spf) * bps + root * 32:] = b"\xE5" * (len(data) - (res + fats * spf) * bps - root * 32)
    return bytes(data)


NEW_FD = {"2HD 1.25MB (PC-98 標準)": (77, 2, 8, 1024), "2HC 1.21MB": (80, 2, 15, 512),
          "2HD 1.44MB": (80, 2, 18, 512), "2DD 720KB": (80, 2, 9, 512), "2DD 640KB": (80, 2, 8, 512)}
