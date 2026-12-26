"""PC-98 / MS-DOS 時代の書庫 (LZH / LZS / ZIP と、その自己解凍形式) を読む。

圧縮方式ごとの解凍もここで行う。自己解凍形式はプログラムを動かさず、中の書庫だけを読む。
"""
from __future__ import annotations

import re
import struct
import zlib
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache

from .fat import _from_dos_time
from .images import DiskError

EXTS = ("lzh", "lha", "lzs", "zip")
SFX_EXTS = ("exe", "com")
BROKEN = "書庫が壊れているか、途中で切れています"
SUPPORTED = {"-lh0-", "-lh1-", "-lh4-", "-lh5-", "-lh6-", "-lh7-", "-lzs-", "-lz4-", "-lz5-", 0, 1, 2, 3, 4, 5, 6, 8}
ZIP_NAMES = {0: "無圧縮", 1: "Shrink", 2: "Reduce 1", 3: "Reduce 2", 4: "Reduce 3", 5: "Reduce 4", 6: "Implode",
             8: "Deflate", 9: "Deflate64", 10: "DCL Implode", 12: "BZip2", 14: "LZMA"}


@dataclass
class Member:
    path: tuple[str, ...]      # フォルダーを含む名前
    is_dir: bool
    size: int
    packed: int
    mtime: datetime | None
    attr: int
    method: object             # LZH は "-lh5-" など、ZIP は番号
    crc: int | None
    pos: int                   # 圧縮データの位置
    flags: int = 0             # ZIP の汎用フラグ
    problem: str = ""          # 解凍できない理由

    @property
    def name(self):
        return "\\".join(self.path)

    @property
    def method_name(self):
        return "" if self.is_dir else ZIP_NAMES.get(self.method, str(self.method)).strip("-")


class Archive:
    def __init__(self, kind, data, members, sfx=False):
        self.kind, self.data, self.members, self.sfx = kind, data, members, sfx

    def read(self, m: Member, step=lambda n: None) -> bytes:
        """1 つを解凍し、大きさと CRC を確かめて返す。step には解凍したバイト数を伝える。"""
        if m.problem:
            raise DiskError(f"「{m.name}」は解凍できません。\n{m.problem}")
        src = self.data[m.pos:m.pos + m.packed]
        if len(src) < m.packed:
            raise DiskError(f"「{m.name}」を解凍できません。\n{BROKEN}。")
        told = 0

        def tell(done):
            nonlocal told
            step(done - told)
            told = done
        try:
            out = _decode(m, src, tell)
        except (IndexError, ValueError, zlib.error) as e:
            raise DiskError(f"「{m.name}」を解凍できません。\n{BROKEN}。") from e
        crc = zlib.crc32(out) if self.kind == "ZIP" else crc16(out)
        if len(out) != m.size or (m.crc is not None and crc != m.crc):
            raise DiskError(f"「{m.name}」の内容が、書庫に記録された検査値 (CRC) と合いません。\n{BROKEN}。")
        tell(m.size)
        return out


def open_archive(data: bytes) -> Archive:
    """中身から種類を判断して開く。書庫でなければ DiskError。"""
    sfx = data[:2] == b"MZ" or not (_is_lzh(data, 0) or data[:4] in (b"PK\3\4", b"PK\5\6", b"PK00", b"PK\7\x08"))
    try:
        if (sfx or data[:2] == b"PK") and (r := _read_zip(data)) is not None:
            return Archive("ZIP", data, r, sfx)
        if (at := _find_lzh(data)) is not None:
            ms = _read_lzh(data, at)
            return Archive("LZS" if any(str(m.method).startswith("-lz") for m in ms) else "LZH", data, ms, at > 0)
    except (IndexError, struct.error) as e:
        raise DiskError(BROKEN + "。") from e
    if data[:2] == b"PK":
        raise DiskError("ZIP の目次が見つかりません。\n" + BROKEN + "。複数のディスクに分割された書庫の一部かもしれません。")
    raise DiskError("対応している書庫 (LZH / LZS / ZIP) ではありません。")


# --------------------------------------------------------------------------
# 名前・日時
# --------------------------------------------------------------------------
def _text(b: bytes, utf8=False):
    for enc in (("utf-8", "cp932") if utf8 else ("cp932", "utf-8")):
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            pass
    return b.decode("cp932", "replace")


def _path(text):
    """区切りをそろえてフォルダーと名前に分ける。2 バイト文字の中の \\ と間違えないよう、文字に直してから呼ぶ。"""
    text = re.sub(r"^\\*[A-Za-z]:", "", text.split("\0")[0].replace("/", "\\"))
    parts = tuple(p for p in text.split("\\") if p not in ("", "."))
    if any(p.strip(" .") == "" for p in parts) or len(parts) > 32:
        raise DiskError(f"解凍先の外へ書き込もうとする名前が含まれているため、開きません。\n\n{text[:200]}")
    return parts


def _unix_time(t):
    try:
        return datetime.fromtimestamp(t)
    except (OSError, ValueError, OverflowError):
        return None


@lru_cache(1)
def _crc_table():
    t = []
    for i in range(256):
        for _ in range(8):
            i = i >> 1 ^ (0xA001 if i & 1 else 0)
        t.append(i)
    return t


def crc16(b, c=0):
    t = _crc_table()
    for x in b:
        c = t[(c ^ x) & 255] ^ c >> 8
    return c


# --------------------------------------------------------------------------
# LZH / LZS の見出し
# --------------------------------------------------------------------------
_LZH_ID = re.compile(rb"-l[hz][0-9a-z]-")


def _is_lzh(d, p):
    """p から正しい見出しが始まっているか。"""
    if not _LZH_ID.match(d, p + 2) or p + 22 > len(d):
        return False
    level = d[p + 20]
    if level in (0, 1):
        end = p + 2 + d[p]
        return d[p] >= 20 and end <= len(d) and sum(d[p + 2:end]) & 255 == d[p + 1]
    if level == 2:
        return 26 <= struct.unpack_from("<H", d, p)[0] and p + 26 <= len(d)
    return level == 3 and d[p:p + 2] == b"\4\0"


def _find_lzh(d):
    if _is_lzh(d, 0):
        return 0
    for m in _LZH_ID.finditer(d):
        if m.start() >= 2 and _is_lzh(d, m.start() - 2):
            return m.start() - 2
    return None


def _read_lzh(d, p):
    out = []
    while p < len(d) and d[p]:
        if not _is_lzh(d, p):
            if _LZH_ID.match(d, p + 2):
                raise DiskError(BROKEN + "。")
            break                       # 書庫の後ろに付いた余分なデータ
        m, p = _lzh_header(d, p)
        if not m.attr & 8:              # ボリューム名は対象外
            out.append(m)
    return out


def _lzh_header(d, p):
    method = d[p + 2:p + 7].decode("ascii")
    packed, size = struct.unpack_from("<II", d, p + 7)
    level, attr = d[p + 20], d[p + 19]
    name, folder, wname, wfolder, os_id = b"", b"", None, None, 0
    ext = None                          # (拡張見出しの位置, 最初の大きさ, 大きさ欄の幅)
    if level < 2:
        t, dt = struct.unpack_from("<HH", d, p + 15)
        mtime = _from_dos_time(t, dt)
        n, end = d[p + 21], p + 2 + d[p]
        name = d[p + 22:p + 22 + n]
        q = p + 22 + n
        crc = struct.unpack_from("<H", d, q)[0] if q + 2 <= end else None
        data = end
        if level == 1:
            os_id = d[q + 2]
            ext = end, struct.unpack_from("<H", d, end - 2)[0], 2
    else:
        mtime = _unix_time(struct.unpack_from("<I", d, p + 15)[0])
        crc, os_id = struct.unpack_from("<HB", d, p + 21)
        if level == 2:
            data = p + struct.unpack_from("<H", d, p)[0] + (2 if os_id == ord("K") else 0)    # OS-9/68K 版の癖
            ext = p + 26, struct.unpack_from("<H", d, p + 24)[0], 2
        else:
            data = p + struct.unpack_from("<I", d, p + 24)[0]
            ext = p + 32, struct.unpack_from("<I", d, p + 28)[0], 4
    if ext:
        q, n, w = ext
        while n:
            if n < w + 1 or q + n > len(d) or (level > 1 and q + n > data):
                raise DiskError(BROKEN + "。")
            kind, body = d[q], d[q + 1:q + n - w]
            if kind == 1:
                name = body
            elif kind == 2:
                folder = body
            elif kind == 0x40 and len(body) >= 2:
                attr = body[0]
            elif kind == 0x44:
                wname = body.decode("utf-16-le", "replace")
            elif kind == 0x45:
                wfolder = body.decode("utf-16-le", "replace").replace("\uffff", "\\")
            elif kind == 0x54 and len(body) >= 4:
                mtime = _unix_time(struct.unpack_from("<I", body)[0])
            q += n
            if level == 1:
                packed -= n
            n = int.from_bytes(d[q - w:q], "little")
        if level == 1:
            data = q
        if packed < 0:
            raise DiskError(BROKEN + "。")
    # フォルダーの区切りは 0xFF。Shift_JIS には現れないので、文字に直す前に分けてよい
    full = "\\".join(_text(x) for x in folder.split(b"\xFF")) if wfolder is None else wfolder
    full += "\\" + ("\\".join(_text(x) for x in name.split(b"\xFF")) if wname is None else wname)
    is_dir = method == "-lhd-"
    if is_dir:
        full = full.split("|")[0]       # UNIX のリンクは「名前|リンク先」
    path = _path(full)
    problem = ""
    if not is_dir:
        if method not in SUPPORTED or (method == "-lh7-" and os_id == 0x20):    # LHARK の lh7 は中身が別物
            problem = f"対応していない圧縮方式です ({method})。"
        elif not path:
            problem = "名前がありません。"
    return (Member(path, is_dir, 0 if is_dir else size, packed, mtime, attr & 0x3F, method, crc, data, 0, problem),
            data + packed)


# --------------------------------------------------------------------------
# ZIP の目次
# --------------------------------------------------------------------------
def _read_zip(d):
    e = d.rfind(b"PK\5\6", max(0, len(d) - 22 - 65535 - 1024))
    if e < 0 or e + 22 > len(d):
        return None
    disk, cddisk, _, count, cdsize, cdoff = struct.unpack_from("<HHHHII", d, e + 4)
    if disk or cddisk:
        raise DiskError("複数のディスクに分割された ZIP には対応していません。")
    if cdoff == 0xFFFFFFFF or count == 0xFFFF:
        raise DiskError("ZIP64 形式には対応していません。")
    p = e - cdsize
    if p < 0 or (count and d[p:p + 4] != b"PK\1\2"):
        p = cdoff
    shift = p - cdoff                   # 自己解凍形式などで、前に付いた分だけ位置がずれている
    out = []
    for _ in range(count):
        if d[p:p + 4] != b"PK\1\2":
            raise DiskError(BROKEN + "。")
        (_, host, _, flags, method, t, dt, crc, packed, size, n, x, c, _, _, eattr, at) = struct.unpack_from(
            "<BBHHHHHIIIHHHHHII", d, p + 4)
        text = _text(d[p + 46:p + 46 + n], bool(flags & 0x800))
        p += 46 + n + x + c
        attr = eattr & 0x3F
        if attr & 8 and host == 0:
            continue
        is_dir = text.endswith(("/", "\\")) or bool(host == 0 and attr & 16)
        h = next((q for q in (at + shift, at) if d[q:q + 4] == b"PK\3\4"), None)
        problem, pos = "", 0
        if h is None:
            problem = BROKEN + "。"
        else:
            pos = h + 30 + sum(struct.unpack_from("<HH", d, h + 26))
        if not is_dir:
            if flags & 1:
                problem = "パスワード付きの ZIP には対応していません。"
            elif method not in SUPPORTED:
                problem = f"対応していない圧縮方式です ({ZIP_NAMES.get(method, method)})。"
        path = _path(text)
        if not path and not is_dir:
            problem = "名前がありません。"
        out.append(Member(path, is_dir, 0 if is_dir else size, packed, _from_dos_time(t, dt), attr, method, crc, pos,
                          flags, problem))
    return out


# --------------------------------------------------------------------------
# 解凍
# --------------------------------------------------------------------------
def _decode(m, src, tell):
    k, size = m.method, m.size
    if k in ("-lh0-", "-lz4-", 0):
        return bytes(src)
    if not size:
        return b""
    if k in _LH_PARAMS:
        return _lh5(src, size, tell, *_LH_PARAMS[k])
    if k == 8:
        return _deflate(src, size, tell)
    if k == 6:
        return _implode(src, size, tell, m.flags)
    if k in (2, 3, 4, 5):
        return _reduce(src, size, tell, k - 1)
    return {"-lh1-": _lh1, "-lzs-": _lzs, "-lz5-": _lz5, 1: _shrink}[k](src, size, tell)


def _copy(out, dist, n):
    """dist バイト前から n バイトを写す。重なっていれば繰り返しになる。"""
    s = len(out) - dist
    if s < 0:
        raise ValueError("distance")
    if dist >= n:
        out += out[s:s + n]
    else:
        out += (out[s:] * (n // dist + 1))[:n]


class _Msb:
    """上の桁から読むビット列。終わりを少し過ぎるまでは 0 が続くものとして扱う。"""

    def __init__(self, src):
        self.src, self.pos, self.acc, self.n = src, 0, 0, 0

    def fill(self):
        if self.pos > len(self.src) + 16:
            raise ValueError("eof")
        self.acc = (self.acc & (1 << self.n) - 1) << 64 | int.from_bytes(self.src[self.pos:self.pos + 8].ljust(8, b"\0"), "big")
        self.pos += 8
        self.n += 64

    def get(self, k):
        if self.n < k:
            self.fill()
        self.n -= k
        return self.acc >> self.n & (1 << k) - 1

    def sym(self, table):
        t, w = table
        if self.n < w:
            self.fill()
        v = t[self.acc >> self.n - w & (1 << w) - 1]
        self.n -= v & 31
        return v >> 5


class _Lsb:
    """下の桁から読むビット列。"""

    def __init__(self, src):
        self.src, self.pos, self.acc, self.n = src, 0, 0, 0

    def fill(self):
        if self.pos > len(self.src) + 16:
            raise ValueError("eof")
        self.acc |= int.from_bytes(self.src[self.pos:self.pos + 6], "little") << self.n
        self.pos += 6
        self.n += 48

    def get(self, k):
        if self.n < k:
            self.fill()
        v = self.acc & (1 << k) - 1
        self.acc >>= k
        self.n -= k
        return v

    def sym(self, table):
        t, w = table
        if self.n < w:
            self.fill()
        v = t[self.acc & (1 << w) - 1]
        self.acc >>= v & 31
        self.n -= v & 31
        return v >> 5


# ---- LHA 2.x: -lh4- 〜 -lh7- (静的ハフマン) ----
_LH_PARAMS = {"-lh4-": (12, 14, 4), "-lh5-": (13, 14, 4), "-lh6-": (15, 16, 5), "-lh7-": (16, 17, 5)}


def _table(lens):
    """符号の長さの一覧 → (引き表, 幅)。表の値は 記号 << 5 | 長さ。"""
    w = max(lens, default=0)
    if not 0 < w <= 16:
        raise ValueError("table")
    t = []
    for ln, s in sorted((ln, s) for s, ln in enumerate(lens) if ln):
        t += [s << 5 | ln] * (1 << w - ln)
    if len(t) != 1 << w:
        raise ValueError("table")
    return t, w


def _lh5(src, size, tell, dicbits, np, pbits):
    b = _Msb(src)

    def small(count, bits, special):
        n = b.get(bits)
        if not n:
            return [b.get(bits) << 5], 0
        if n > count:
            raise ValueError("table")
        lens = []
        while len(lens) < n:
            c = b.get(3)
            if c == 7:
                while b.get(1):
                    c += 1
            lens.append(c)
            if len(lens) == special:
                lens += [0] * b.get(2)
        return _table(lens)

    def chars(pt):
        n = b.get(9)
        if not n:
            return [b.get(9) << 5], 0
        lens = []
        while len(lens) < n:
            c = b.sym(pt)
            if c > 2:
                lens.append(c - 2)
            else:
                lens += [0] * (1 if c == 0 else b.get(4) + 3 if c == 1 else b.get(9) + 20)
        if len(lens) > 510:
            raise ValueError("table")
        return _table(lens)

    pre = 1 << dicbits
    out = bytearray(b" ") * pre
    end = pre + size
    while len(out) < end:
        block = b.get(16) or 65536
        ct, cw = chars(small(19, 5, 3))
        pt, pw = small(np, pbits, -1)
        cm, pm = (1 << cw) - 1, (1 << pw) - 1
        acc, nb = b.acc, b.n
        while block and len(out) < end:
            block -= 1
            if nb < 48:                 # 1 記号で使うのは最大 16 + 16 + 15 ビット
                b.acc, b.n = acc, nb
                b.fill()
                acc, nb = b.acc, b.n
            v = ct[acc >> nb - cw & cm]
            nb -= v & 31
            c = v >> 5
            if c < 256:
                out.append(c)
                continue
            v = pt[acc >> nb - pw & pm]
            nb -= v & 31
            p = v >> 5
            if p > 1:
                p -= 1
                nb -= p
                p = (1 << p) + (acc >> nb & (1 << p) - 1)
            c -= 253
            s = len(out) - p - 1
            if s < 0:
                raise ValueError("distance")
            if p >= c:
                out += out[s:s + c]
            else:
                out += (out[s:] * (c // (p + 1) + 1))[:c]
        b.acc, b.n = acc, nb
        tell(min(len(out) - pre, size))
    return bytes(out[pre:end])


# ---- LHarc 1.x: -lh1- (動的ハフマン) ----
def _lh1(src, size, tell):
    b = _Msb(src)
    chars = 314                         # 256 文字 + 長さ 3〜60
    top = chars * 2 - 1
    root = top - 1
    # 距離の上位 6 ビットは固定の符号。(個数, 長さ)
    lens = [ln for n, ln in ((1, 3), (3, 4), (8, 5), (12, 6), (24, 7), (16, 8)) for _ in range(n)]
    pt = _table(lens)
    freq = [1] * chars + [0] * (top - chars) + [0xFFFF]
    son = [i + top for i in range(chars)] + [0] * (top - chars)
    parent = [0] * (top + chars)
    for i in range(chars):
        parent[i + top] = i
    for j in range(chars, top):
        i = (j - chars) * 2
        freq[j] = freq[i] + freq[i + 1]
        son[j] = i
        parent[i] = parent[i + 1] = j
    parent[root] = 0

    def rebuild():
        leaves = [((freq[i] + 1) // 2, son[i]) for i in range(top) if son[i] >= top]
        for i, (f, s) in enumerate(leaves):
            freq[i], son[i] = f, s
        for j in range(chars, top):
            i = (j - chars) * 2
            f = freq[i] + freq[i + 1]
            k = j
            while f < freq[k - 1]:
                k -= 1
            freq[k + 1:j + 1] = freq[k:j]
            freq[k] = f
            son[k + 1:j + 1] = son[k:j]
            son[k] = i
        for i in range(top):
            k = son[i]
            parent[k] = i
            if k < top:
                parent[k + 1] = i

    pre = 4096
    out = bytearray(b" ") * pre
    end, mark = pre + size, 0
    get, fill = b.get, b.fill
    while len(out) < end:
        c = son[root]
        if b.n < 64:
            fill()
        acc, nb = b.acc, b.n
        while c < top:
            if not nb:
                b.n = 0
                fill()
                acc, nb = b.acc, b.n
            nb -= 1
            c = son[c + (acc >> nb & 1)]
        b.n = nb
        c -= top
        # 出現回数を数え直し、並び順を保つ
        if freq[root] == 0x8000:
            rebuild()
        i = parent[c + top]
        while True:
            freq[i] += 1
            k = freq[i]
            j = i + 1
            if k > freq[j]:
                while k > freq[j + 1]:
                    j += 1
                freq[i], freq[j] = freq[j], k
                a, z = son[i], son[j]
                parent[a] = j
                if a < top:
                    parent[a + 1] = j
                parent[z] = i
                if z < top:
                    parent[z + 1] = i
                son[i], son[j] = z, a
                i = j
            i = parent[i]
            if not i:
                break
        if c < 256:
            out.append(c)
        else:
            _copy(out, (b.sym(pt) << 6 | get(6)) + 1, c - 253)
        mark += 1
        if not mark & 4095:
            tell(min(len(out) - pre, size))
    return bytes(out[pre:end])


# ---- LArc: -lzs- と -lz5- (輪になった辞書の絶対位置で指す) ----
def _lzs(src, size, tell):
    b = _Msb(src)
    n, start = 2048, 2048 - 17
    out = bytearray(b" ") * n
    end = n + size
    while len(out) < end:
        if b.get(1):
            out.append(b.get(8))
        else:
            p = b.get(11)
            _copy(out, (start + len(out) - p - 1) % n + 1, b.get(4) + 2)
    return bytes(out[n:end])


@lru_cache(1)
def _lz5_dict():
    d = b"".join(bytes([i]) * 13 for i in range(256)) + bytes(range(256)) + bytes(range(255, -1, -1))
    d += bytes(128) + b" " * 110 + bytes(18)
    start = 4096 - 18
    return d[start:] + d[:start]


def _lz5(src, size, tell):
    n, start = 4096, 4096 - 18
    out = bytearray(_lz5_dict())
    end, p, flags = n + size, 0, 1
    while len(out) < end:
        if flags == 1:
            flags = src[p] | 0x100
            p += 1
            if not p & 4095:
                tell(min(len(out) - n, size))
        if flags & 1:
            out.append(src[p])
            p += 1
        else:
            lo, hi = src[p], src[p + 1]
            p += 2
            _copy(out, (start + len(out) - (lo | (hi & 0xF0) << 4) - 1) % n + 1, (hi & 15) + 3)
        flags >>= 1
    return bytes(out[n:end])


# ---- ZIP: Deflate ----
def _deflate(src, size, tell):
    z, out = zlib.decompressobj(-15), bytearray()
    for i in range(0, len(src), 65536):
        out += z.decompress(src[i:i + 65536], size + 1 - len(out))
        if len(out) > size:
            raise ValueError("size")
        while z.unconsumed_tail and not z.eof:
            out += z.decompress(z.unconsumed_tail, size + 1 - len(out))
            if len(out) > size:
                raise ValueError("size")
        tell(len(out))
    return bytes(out)


# ---- PKZIP 1.x: Shrink (途中で一部を消す LZW) ----
def _shrink(src, size, tell):
    b = _Lsb(src)
    full = 8192
    parent, value = [-1] * full, bytearray(full)        # -1 は空き
    for i in range(256):
        parent[i], value[i] = 256, i
    width, last, mark = 9, 256, 0
    old = b.get(width)
    if old > 255:
        raise ValueError("code")
    first = old
    out = bytearray([old])
    while len(out) < size:
        code = b.get(width)
        if code == 256:
            sub = b.get(width)
            if sub == 1 and width < 13:
                width += 1
            elif sub == 2:
                used = {parent[i] for i in range(257, full) if parent[i] >= 0}
                for i in range(257, full):
                    if i not in used:
                        parent[i] = -1
                last = 256
            else:
                raise ValueError("code")
            continue
        s, c = bytearray(), code
        while c != 256:
            if parent[c] < 0:           # まだ無い符号は「直前の列 + その先頭」
                s.append(first)
                c = old
                if parent[c] < 0:
                    raise ValueError("code")
            else:
                s.append(value[c])
                c = parent[c]
            if len(s) > full:
                raise ValueError("loop")
        s.reverse()
        out += s
        first = s[0]
        last += 1
        while last < full and parent[last] >= 0:
            last += 1
        if last < full:
            parent[last], value[last] = old, first
        old = code
        mark += 1
        if not mark & 4095:
            tell(min(len(out), size))
    return bytes(out[:size])


# ---- PKZIP 1.x: Reduce ----
def _reduce(src, size, tell, factor):
    b = _Lsb(src)
    get = b.get
    follow = [None] * 256
    for i in range(255, -1, -1):
        n = get(6)
        if n > 32:
            raise ValueError("followers")
        follow[i] = [get(8) for _ in range(n)], max(1, (n - 1).bit_length()) if n else 0
    pre = 4096 + 256
    out = bytearray(pre)
    end, c, mark = pre + size, 0, 0

    def char():
        nonlocal c
        f, w = follow[c]
        c = get(8) if not f or get(1) else f[get(w)]
        return c
    lmask = 0x7F >> factor - 1
    while len(out) < end:
        x = char()
        if x != 144:
            out.append(x)
        else:
            v = char()
            if not v:
                out.append(144)
            else:
                n = v & lmask
                if n == lmask:
                    n += char()
                _copy(out, ((v >> 8 - factor) << 8 | char()) + 1, n + 3)
        mark += 1
        if not mark & 4095:
            tell(min(len(out) - pre, size))
    return bytes(out[pre:end])


# ---- PKZIP 1.x: Implode ----
def _implode(src, size, tell, flags):
    p = 0

    def tree(count):
        nonlocal p
        n = src[p] + 1
        lens = []
        for x in src[p + 1:p + 1 + n]:
            lens += [(x & 15) + 1] * ((x >> 4) + 1)
        p += 1 + n
        if len(lens) != count:
            raise ValueError("tree")
        # シャノン・ファノ符号。長いものから順に番号を振り、読む向きに合わせて桁を逆にする
        w = max(lens)
        t, code = [None] * (1 << w), 0
        for ln, s in sorted(((ln, s) for s, ln in enumerate(lens)), reverse=True):
            if code >> 16:
                raise ValueError("tree")
            r = int(f"{code >> 16 - ln:0{ln}b}"[::-1], 2)
            t[r::1 << ln] = [s << 5 | ln] * (1 << w - ln)
            code += 1 << 16 - ln
        if code != 1 << 16:
            raise ValueError("tree")
        return t, w
    lit = tree(256) if flags & 4 else None
    lengths, dists = tree(64), tree(64)
    low, least = 7 if flags & 2 else 6, 3 if lit else 2
    b = _Lsb(src[p:])
    get, sym = b.get, b.sym
    pre = 8192 + 64
    out = bytearray(pre)
    end, mark = pre + size, 0
    while len(out) < end:
        if get(1):
            out.append(sym(lit) if lit else get(8))
        else:
            d = get(low)
            d |= sym(dists) << low
            n = sym(lengths)
            if n == 63:
                n += get(8)
            _copy(out, d + 1, n + least)
        mark += 1
        if not mark & 4095:
            tell(min(len(out) - pre, size))
    return bytes(out[pre:end])
