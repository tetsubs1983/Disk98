"""PC-98 エミュレーター用ディスクイメージのコンテナ層。

どの形式も「先頭からのバイト位置」で読み書きできる Image に揃える。
書き込みはいったんメモリ (dirty) に溜め、commit() で初めてファイルへ反映する。
"""
from __future__ import annotations

import os
import shutil
import struct
import time
import uuid
from collections import Counter


class DiskError(Exception):
    """利用者にそのまま見せられるメッセージを持つエラー。"""


FD_EXTS = ("d88", "88d", "d98", "98d", "d68", "fdi", "nfd", "fdd", "dcp", "dcu", "dim",
           "hdm", "xdf", "tfd", "2hd", "flp", "bin", "img", "ima", "dup", "dip", "fim",
           "hd5", "hd4", "hd9", "dd6", "dd9", "h01", "ddb")
HD_EXTS = ("hdi", "nhd", "thd", "hdd", "slh", "vhd", "hds", "hdn", "hda")
ALL_EXTS = tuple(dict.fromkeys(FD_EXTS + HD_EXTS))

RAW_FD_LIMIT = 3 * 1024 * 1024
# ベタの HD には形の情報が無いので、この (ヘッド, セクタ) を順に試して開く
RAW_HD_SHAPES = ((8, 32), (8, 25), (8, 17), (16, 63), (255, 63), (15, 63), (16, 255), (8, 128))
VHD_BLOCK = 2 << 20

# サイズ → (シリンダ, ヘッド, セクタ/トラック, セクタ長)
RAW_GEOMETRY = {
    1261568: (77, 2, 8, 1024),    # 2HD 1.25MB (PC-98 標準)
    1310720: (80, 2, 8, 1024),
    1228800: (80, 2, 15, 512),    # 2HC 1.21MB
    1474560: (80, 2, 18, 512),    # 1.44MB
    1720320: (80, 2, 21, 512),    # DMF
    1419264: (77, 2, 9, 1024),
    1025024: (77, 2, 26, 256),
    655360: (80, 2, 8, 512),      # 2DD 640KB
    737280: (80, 2, 9, 512),      # 2DD 720KB
    327680: (40, 2, 8, 512),
    368640: (40, 2, 9, 512),
}


def _signature(path):
    st = os.stat(path)
    return st.st_size, st.st_mtime_ns


def _retry(fn, *args):
    """ウイルス対策ソフトや検索インデックスが一瞬だけファイルをつかむことがあるので、少し待って試し直す。"""
    for wait in (0.02, 0.05, 0.1, 0.2, 0.4, 0.8):
        try:
            return fn(*args)
        except PermissionError:
            time.sleep(wait)
    return fn(*args)


# --------------------------------------------------------------------------
# 基底クラス
# --------------------------------------------------------------------------
class Image:
    is_floppy = False

    def __init__(self, path, kind):
        self.path = path
        self.kind = kind
        self.label = ""
        self.sector_size = 512
        self.total = 0            # 総セクタ数
        self.cyls = self.heads = self.spt = 0
        self.readonly_reason = "" if os.access(path, os.W_OK) else "ファイルが読み取り専用です"
        self.dirty: dict[int, bytes] = {}

    @property
    def size(self):
        return self.total * self.sector_size

    @property
    def geometry(self):
        return self.cyls, self.heads, self.spt, self.sector_size

    # 派生クラスが実装する
    def _load(self, lba, count) -> bytes:
        raise NotImplementedError

    def _store(self, dirty):
        raise NotImplementedError

    def changed_on_disk(self) -> bool:
        raise NotImplementedError

    def close(self):
        pass

    # バイト単位の読み書き
    def read(self, off, n) -> bytes:
        if n <= 0:
            return b""
        if off < 0 or off + n > self.size:
            raise DiskError("ディスクの範囲外を読もうとしました (イメージが途中で切れているか壊れています)")
        ss = self.sector_size
        first, last = off // ss, (off + n - 1) // ss
        buf = self._load(first, last - first + 1)
        if self.dirty:
            hit = [i for i in range(first, last + 1) if i in self.dirty]
            if hit:
                buf = bytearray(buf)
                for i in hit:
                    buf[(i - first) * ss:(i - first + 1) * ss] = self.dirty[i]
        s = off - first * ss
        return bytes(buf[s:s + n])

    def write(self, off, data):
        if self.readonly_reason:
            raise DiskError("書き込めません: " + self.readonly_reason)
        if not data:
            return
        if off < 0 or off + len(data) > self.size:
            raise DiskError("ディスクの範囲外へ書こうとしました")
        ss = self.sector_size
        first, last = off // ss, (off + len(data) - 1) // ss
        head = off - first * ss
        tail = (last + 1) * ss - (off + len(data))
        buf = data
        if head:
            buf = self.read(first * ss, head) + buf
        if tail:
            buf = buf + self.read(off + len(data), tail)
        for i in range(first, last + 1):
            self.dirty[i] = bytes(buf[(i - first) * ss:(i - first + 1) * ss])

    def rollback(self):
        self.dirty.clear()

    def commit(self):
        if not self.dirty:
            return
        if self.changed_on_disk():
            raise DiskError("このイメージは開いたあとに他のソフト (エミュレーター等) が書き換えています。\n"
                            "上書きすると壊れるため中止しました。開き直してからやり直してください。")
        self._store(self.dirty)
        self.dirty.clear()

    def backup(self) -> str:
        """イメージ全体を日時付きの .bak として同じフォルダへ複製する。"""
        base = f"{self.path}.{time.strftime('%Y%m%d-%H%M%S')}"
        dst, n = base + ".bak", 1
        while os.path.exists(dst):
            n += 1
            dst = f"{base}-{n}.bak"
        shutil.copy2(self.path, dst)
        return dst


# --------------------------------------------------------------------------
# フロッピー (ファイル全体をメモリに持つ)
# --------------------------------------------------------------------------
class FileBuf:
    """1 ファイルの中身。複数ディスク入り D88 では Image 間で共有する。"""

    def __init__(self, path):
        self.path = path
        self.sig = _signature(path)
        with open(path, "rb") as f:
            self.data = bytearray(f.read())

    def save(self):
        tmp = f"{self.path}.{os.getpid()}.tmp"
        try:
            with open(tmp, "wb") as f:
                f.write(self.data)
                f.flush()
                os.fsync(f.fileno())
            _retry(os.replace, tmp, self.path)
        except OSError:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise
        self.sig = _signature(self.path)


class FloppyImage(Image):
    is_floppy = True

    def __init__(self, buf: FileBuf, kind, geometry):
        super().__init__(buf.path, kind)
        self.buf = buf
        self.cyls, self.heads, self.spt, self.sector_size = geometry
        self.total = self.cyls * self.heads * self.spt
        self.slots: list[int | None] = [None] * self.total   # セクタ → ファイル位置
        self.fill: dict[int, int] = {}                       # 実体が無いセクタの充填値

    def set_linear(self, base):
        ss = self.sector_size
        self.slots = [base + i * ss for i in range(self.total)]

    def changed_on_disk(self):
        try:
            return _signature(self.path) != self.buf.sig
        except OSError:
            return True

    def _load(self, lba, count):
        ss, data, out = self.sector_size, self.buf.data, []
        for i in range(lba, lba + count):
            pos = self.slots[i]
            if pos is None:
                if i not in self.fill:
                    c, r = divmod(i, self.heads * self.spt)
                    raise DiskError(f"セクタが読めません (シリンダ {c} / ヘッド {r // self.spt} / セクタ {r % self.spt + 1})。"
                                    "未フォーマットか特殊フォーマット (プロテクト) の部分です。")
                out.append(bytes([self.fill[i]]) * ss)
            else:
                out.append(bytes(data[pos:pos + ss]))
        return b"".join(out)

    def _materialize(self, lba):
        raise DiskError("このセクタには書き込めません")

    def _written(self, lba):
        pass

    def _store(self, dirty):
        ss = self.sector_size
        keep = bytes(self.buf.data), list(self.slots), dict(self.fill)
        try:
            for lba in sorted(dirty):
                if self.slots[lba] is None:
                    if lba not in self.fill:
                        raise DiskError("未フォーマットのセクタには書き込めません")
                    self._materialize(lba)
                pos = self.slots[lba]
                self.buf.data[pos:pos + ss] = dirty[lba]
                self._written(lba)
            self.buf.save()
        except BaseException:
            self.buf.data[:] = keep[0]
            self.slots, self.fill = keep[1], keep[2]
            raise


class D88Image(FloppyImage):
    def _written(self, lba):
        h = self.slots[lba] - 16
        self.buf.data[h + 7] = 0      # deleted data を解除
        self.buf.data[h + 8] = 0      # FDC ステータスを正常に


class TrackMapImage(FloppyImage):
    """DCP/DCU/DIM: ヘッダのトラックマップにあるトラックだけが詰めて格納される。"""
    header = 0
    map_off = 0

    def _materialize(self, lba):
        tsize = self.spt * self.sector_size
        trk = lba // self.spt
        pos = self.header
        for t in range(trk):
            if self.slots[t * self.spt] is not None:
                pos += tsize
        self.buf.data[pos:pos] = bytes([self.fill[lba]]) * tsize
        for i in range((trk + 1) * self.spt, self.total):
            if self.slots[i] is not None:
                self.slots[i] += tsize
        for s in range(self.spt):
            i = trk * self.spt + s
            self.slots[i] = pos + s * self.sector_size
            self.fill.pop(i, None)
        self.buf.data[self.map_off + trk] = 1


class VfddImage(FloppyImage):
    """Virtual98 の FDD。均一データのセクタは ID 部の充填値だけで表される。"""

    def _materialize(self, lba):
        pos = len(self.buf.data)
        self.buf.data += bytes([self.fill.pop(lba)]) * self.sector_size
        struct.pack_into("<i", self.buf.data, self.id_pos[lba] + 8, pos)
        self.slots[lba] = pos


def _from_sector_table(buf, cls, kind, tracks):
    """tracks: {トラック番号: [(R, セクタ長, 位置|None, 充填値, ID位置)]} から均一な論理ディスクを作る。"""
    shape = Counter()
    for secs in tracks.values():
        if secs:
            sizes = Counter(s[1] for s in secs)
            size = sizes.most_common(1)[0][0]
            shape[(size, max((s[0] for s in secs if s[1] == size and s[0] <= 64), default=0))] += 1
    shape = Counter({k: v for k, v in shape.items() if k[1]})
    if not shape:
        raise DiskError("フォーマットされたトラックがありません (未フォーマットのディスクです)")
    ss, spt = shape.most_common(1)[0][0]
    used = [t for t, s in tracks.items() if s]
    heads = 2 if any(t & 1 for t in used) else 1
    cyls = max(used) // 2 + 1
    img = cls(buf, kind, (cyls, heads, spt, ss))
    img.id_pos = {}
    for t, secs in tracks.items():
        if heads == 1 and t & 1:
            continue
        base = (t if heads == 2 else t // 2) * spt
        for r, size, pos, fill, idp in secs:
            if size != ss or not 1 <= r <= spt:
                continue
            i = base + r - 1
            if i >= img.total or img.slots[i] is not None or i in img.fill:
                continue
            if pos is None:
                img.fill[i] = fill
            else:
                if pos + ss > len(buf.data):
                    continue
                img.slots[i] = pos
            img.id_pos[i] = idp
    return img


def _open_d88(path):
    buf = FileBuf(path)
    d, base, out, n = buf.data, 0, [], 0
    while base + 0x2A0 <= len(d):
        size = struct.unpack_from("<I", d, base + 0x1C)[0]
        if size < 0x2A0 or base + size > len(d):
            if out:
                break
            size = len(d) - base      # サイズ欄が壊れている単体イメージは実サイズで救済
        n += 1
        ptrs = list(struct.unpack_from("<164I", d, base + 0x20)) if base + 0x2B0 <= len(d) else \
            list(struct.unpack_from("<160I", d, base + 0x20))
        first = min((p for p in ptrs[:160] if p), default=0x2B0)
        ptrs = ptrs[:max(0, min(164, (first - 0x20) // 4))]
        tracks = {}
        for t, p in enumerate(ptrs):
            if not p or p + 16 > size:
                continue
            q, secs = base + p, []
            count = struct.unpack_from("<H", d, q + 4)[0]
            for _ in range(min(count, 128)):
                if q + 16 > base + size:
                    break
                ln = struct.unpack_from("<H", d, q + 14)[0]
                if ln == 128 << (d[q + 3] & 7) and q + 16 + ln <= base + size:
                    secs.append((d[q + 2], ln, q + 16, 0, q))
                q += 16 + ln
            tracks[t] = secs
        name = bytes(d[base:base + 17]).split(b"\0")[0].decode("cp932", "replace").strip()
        try:
            img = _from_sector_table(buf, D88Image, "D88", tracks)
        except DiskError as e:
            img = FloppyImage(buf, "D88", (0, 2, 1, 512))
            img.error = str(e)
        img.label = name
        if d[base + 0x1A] & 0x10 and not img.readonly_reason:
            img.readonly_reason = "D88 のライトプロテクトが有効です"
            img.protect = (base + 0x1A, 0)
        out.append(img)
        base += size
    if not out:
        raise DiskError("D88 のヘッダが正しくありません")
    return out


def _open_fdi(path):
    buf = FileBuf(path)
    d = buf.data
    if len(d) < 32:
        raise DiskError("FDI のヘッダがありません")
    _, _, hs, _, ss, spt, heads, cyls = struct.unpack_from("<8I", d)
    if not (32 <= hs < len(d) and ss in (128, 256, 512, 1024, 2048, 4096) and 0 < spt < 256
            and heads in (1, 2) and 0 < cyls < 128):
        raise DiskError("FDI のヘッダが正しくありません")
    if hs + ss * spt * heads * cyls > len(d):
        raise DiskError("FDI のデータが途中で切れています")
    img = FloppyImage(buf, "FDI", (cyls, heads, spt, ss))
    img.set_linear(hs)
    return [img]


def _open_nfd(path):
    buf = FileBuf(path)
    d, tracks = buf.data, {}
    hs = struct.unpack_from("<I", d, 0x110)[0]
    if bytes(d[:14]) == b"T98FDDIMAGE.R0":
        kind, pos = "NFD r0", hs
        for t in range(163):
            secs = []
            for s in range(26):
                q = 0x120 + (t * 26 + s) * 16
                if d[q] == 0xFF:
                    continue
                ln = 128 << (d[q + 3] & 7)
                secs.append((d[q + 2], ln, pos, 0, q))
                pos += ln
            tracks[t] = secs
    elif bytes(d[:14]) == b"T98FDDIMAGE.R1":
        kind, pos = "NFD r1", hs
        for t, q in enumerate(struct.unpack_from("<164I", d, 0x120)):
            if not q or q + 16 > len(d):
                continue
            nsec, ndiag = struct.unpack_from("<HH", d, q)
            q, secs = q + 16, []
            for _ in range(nsec):
                ln = 128 << (d[q + 3] & 7)
                secs.append((d[q + 2], ln, pos, 0, q))
                pos += ln * (1 + d[q + 10])
                q += 16
            for _ in range(ndiag):
                pos += struct.unpack_from("<I", d, q + 10)[0] * (1 + d[q + 9])
                q += 16
            tracks[t] = secs
    else:
        raise DiskError("NFD のヘッダが正しくありません")
    img = _from_sector_table(buf, FloppyImage, kind, tracks)
    img.label = bytes(d[0x10:0x110]).split(b"\0")[0].decode("cp932", "replace").strip()
    if d[0x114] and not img.readonly_reason:
        img.readonly_reason = "NFD のライトプロテクトが有効です"
        img.protect = (0x114, 0)
    return [img]


def _open_vfdd(path):
    buf = FileBuf(path)
    d, tracks = buf.data, {}
    if bytes(d[:7]) not in (b"VFD1.00", b"VFD1.01") or len(d) < 220 + 160 * 26 * 12:
        raise DiskError("Virtual98 FDD のヘッダが正しくありません")
    for t in range(160):
        secs = []
        for s in range(26):
            q = 220 + (t * 26 + s) * 12
            c, _h, r, n, fill = d[q:q + 5]
            pos = struct.unpack_from("<i", d, q + 8)[0]
            if c == 0xFF or r in (0, 0xFF) or n > 7:
                continue
            secs.append((r, 128 << n, pos if pos > 0 else None, fill, q))
        tracks[t] = secs
    img = _from_sector_table(buf, VfddImage, "FDD (Virtual98)", tracks)
    img.label = bytes(d[8:136]).split(b"\0")[0].decode("cp932", "replace").strip()
    if struct.unpack_from("<H", d, 136)[0] and not img.readonly_reason:
        img.readonly_reason = "FDD のライトプロテクトが有効です"
        img.protect = (136, 0)
        img.protect_len = 2
    return [img]


def _open_trackmap(path, kind, geometry, header, map_off, stored_all):
    buf = FileBuf(path)
    img = TrackMapImage(buf, kind, geometry)
    img.header, img.map_off = header, map_off
    tsize = img.spt * img.sector_size
    if stored_all or len(buf.data) >= header + img.size:
        if header + img.size > len(buf.data):
            raise DiskError(f"{kind} のデータが途中で切れています")
        img.set_linear(header)
        return [img]
    pos = header
    for t in range(img.cyls * img.heads):
        for s in range(img.spt):
            i = t * img.spt + s
            if buf.data[map_off + t] == 1:
                img.slots[i] = pos + s * img.sector_size
            else:
                img.fill[i] = 0xE5
        if buf.data[map_off + t] == 1:
            pos += tsize
    if pos > len(buf.data):
        raise DiskError(f"{kind} のデータが途中で切れています")
    return [img]


DCP_GEOMETRY = {0x01: (77, 2, 8, 1024), 0x02: (80, 2, 15, 512), 0x03: (80, 2, 18, 512),
                0x04: (80, 2, 8, 512), 0x05: (80, 2, 9, 512), 0x08: (77, 2, 9, 1024),
                0x19: (80, 2, 16, 256), 0x21: (77, 2, 26, 256)}
# 2HD / 2HS / 2HC / 2HDE / 2HQ
DIM_GEOMETRY = {0: (77, 2, 8, 1024), 1: (80, 2, 9, 1024), 2: (80, 2, 15, 512), 3: (80, 2, 9, 1024), 9: (80, 2, 18, 512)}


def _open_dcp(path):
    with open(path, "rb") as f:
        h = f.read(162)
    if len(h) < 162 or h[0] not in DCP_GEOMETRY:
        raise DiskError("DCP/DCU のヘッダが正しくないか、未対応のメディア種別です")
    return _open_trackmap(path, "DCP/DCU", DCP_GEOMETRY[h[0]], 162, 1, h[161] == 1)


def _open_dim(path):
    with open(path, "rb") as f:
        h = f.read(256)
    if h[0xAB:0xB7] != b"DIFC HEADER " or h[0] not in DIM_GEOMETRY:
        raise DiskError("DIM のヘッダが正しくないか、未対応のメディア種別です")
    return _open_trackmap(path, "DIM", DIM_GEOMETRY[h[0]], 256, 1, False)


def _open_raw_fd(path):
    size = os.path.getsize(path)
    for header in (0, 256):
        geo = RAW_GEOMETRY.get(size - header)
        if geo:
            img = FloppyImage(FileBuf(path), "ベタイメージ", geo)
            img.set_linear(header)
            return [img]
    raise DiskError(f"対応していないサイズのディスクイメージです ({size:,} バイト)")


# --------------------------------------------------------------------------
# ハードディスク (ファイルを直接読み書き)
# エミュレーターには、他のソフトが開いているイメージを開けないものがある。つかんだままにせず、読み書きのたびに開いて閉じる。
# --------------------------------------------------------------------------
class HardImage(Image):
    def __init__(self, path, kind, header, cyls, heads, spt, ss, total=None):
        super().__init__(path, kind)
        if ss not in (256, 512, 1024, 2048, 4096) or not (0 < heads <= 256 and 0 < spt < 256 and cyls > 0):
            raise DiskError(f"{kind} のヘッダが正しくありません")
        self.header = header
        self.cyls, self.heads, self.spt, self.sector_size = cyls, heads, spt, ss
        self.total = total or cyls * heads * spt
        self.sig = _signature(path)

    def changed_on_disk(self):
        try:
            return _signature(self.path) != self.sig
        except OSError:
            return True

    def _pread(self, off, n):
        """ファイル末尾を超えた分は 0 とみなす (THD などは途中までしか実体が無いことがある)。"""
        out = bytearray()
        try:
            with open(self.path, "rb", buffering=0) as f:
                f.seek(off)
                while len(out) < n:
                    b = f.read(n - len(out))
                    if not b:
                        break
                    out += b
        except PermissionError as e:
            raise DiskError("イメージを読めません。エミュレーターなど他のソフトで使用中のようです。\n"
                            "そちらを終了してから、もう一度操作してください。") from e
        except OSError as e:
            raise DiskError(f"イメージを読めません。\n\n{e}") from e
        return bytes(out) + bytes(n - len(out))

    def _load(self, lba, count):
        ss = self.sector_size
        return self._pread(self.header + lba * ss, count * ss)

    def _write_sectors(self, f, dirty):
        ss, run, start = self.sector_size, [], None
        for lba in sorted(dirty):
            if run and lba == start + len(run):
                run.append(dirty[lba])
                continue
            if run:
                f.seek(self.header + start * ss)
                f.write(b"".join(run))
            start, run = lba, [dirty[lba]]
        if run:
            f.seek(self.header + start * ss)
            f.write(b"".join(run))

    def _store(self, dirty):
        try:
            with _retry(open, self.path, "r+b") as f:
                self._write_sectors(f, dirty)
                f.flush()
                os.fsync(f.fileno())
        finally:
            self.sig = _signature(self.path)


class DynamicVhd(HardImage):
    """Virtual PC の容量可変 VHD。未割り当てブロックは書き込み時に末尾へ追加する。"""

    def __init__(self, path, footer, geo, total):
        super().__init__(path, "VHD (可変)", 0, *geo, 512, total)
        hdr = self._pread(struct.unpack_from(">Q", footer, 16)[0], 1024)
        if hdr[:8] != b"cxsparse":
            raise DiskError("VHD のヘッダが正しくありません")
        self.bat_off = struct.unpack_from(">Q", hdr, 16)[0]
        n, self.block = struct.unpack_from(">II", hdr, 28)
        if not n or n > 1 << 22 or self.block < 512 or self.block % 512:
            raise DiskError("VHD のヘッダが正しくありません")
        self.bat = list(struct.unpack(f">{n}I", self._pread(self.bat_off, n * 4)))
        self.bitmap = (self.block // 512 // 8 + 511) // 512 * 512
        self.footer = footer

    def _load(self, lba, count):
        per, out = self.block // 512, []
        while count:
            b, s = divmod(lba, per)
            k = min(count, per - s)
            if b >= len(self.bat) or self.bat[b] == 0xFFFFFFFF:
                out.append(bytes(k * 512))
            else:
                out.append(self._pread(self.bat[b] * 512 + self.bitmap + s * 512, k * 512))
            lba += k
            count -= k
        return b"".join(out)

    def _write_sectors(self, f, dirty):
        per = self.block // 512
        for lba in sorted(dirty):
            b, s = divmod(lba, per)
            if self.bat[b] == 0xFFFFFFFF:
                f.seek(-512, 2)
                if f.read(8) != b"conectix":
                    raise DiskError("VHD の末尾が正しくないため書き込めません")
                pos = f.seek(-512, 2)
                f.write(b"\xFF" * self.bitmap + bytes(self.block) + self.footer)
                f.seek(self.bat_off + b * 4)
                f.write(struct.pack(">I", pos // 512))
                self.bat[b] = pos // 512
            f.seek(self.bat[b] * 512 + s // 8)
            bits = f.read(1)[0]
            f.seek(self.bat[b] * 512 + s // 8)
            f.write(bytes([bits | 0x80 >> (s % 8)]))
            f.seek(self.bat[b] * 512 + self.bitmap + s * 512)
            f.write(dirty[lba])


def _open_vhd(path, footer):
    size = struct.unpack_from(">Q", footer, 48)[0]
    cyls, heads, spt = struct.unpack_from(">HBB", footer, 56)
    kind = struct.unpack_from(">I", footer, 60)[0]
    if kind == 2:
        return [HardImage(path, "VHD (固定)", 0, cyls, heads, spt, 512, size // 512)]
    if kind == 3:
        return [DynamicVhd(path, footer, (cyls, heads, spt), size // 512)]
    raise DiskError("差分 VHD には対応していません")


def _open_hd(path, ext, head, size):
    if ext == "thd":
        return HardImage(path, "THD (T98)", 256, struct.unpack_from("<H", head)[0], 8, 33, 256)
    if head[:14] == b"T98HDDIMAGE.R0":
        hs, cyls, heads, spt, ss = struct.unpack_from("<IIHHH", head, 272)
        return HardImage(path, "NHD (T98-Next)", hs, cyls, heads, spt, ss)
    if head[:5] == b"VHD1.":
        ss, spt, heads, cyls, total = struct.unpack_from("<HBBHI", head, 142)
        return HardImage(path, "HDD (Virtual98)", 220, cyls, heads, spt, ss, total)
    if ext == "slh" and head[:4] == b"HDIM":
        ss, cyls, heads, spt = struct.unpack_from("<4I", head, 12)
        return HardImage(path, "SLH (SL9821)", 512, cyls, heads, spt, ss)
    if ext == "hdi":
        _, _, hs, _, ss, spt, heads, cyls = struct.unpack_from("<8I", head)
        if not 32 <= hs <= 1 << 20:
            raise DiskError("HDI のヘッダが正しくありません")
        return HardImage(path, "HDI (Anex86)", hs, cyls, heads, spt, ss)
    if ext in ("nhd", "slh"):
        raise DiskError(f"{ext.upper()} のヘッダが正しくありません")
    return None


def open_image(path) -> list[Image]:
    """イメージを開く。複数ディスク入り D88 では複数返る。拡張子より中身の署名を優先する。"""
    path = os.path.abspath(path)
    ext = os.path.splitext(path)[1].lower().lstrip(".")
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        head = f.read(512).ljust(512, b"\0")
        f.seek(max(0, size - 512))
        tail = f.read(512)
    try:
        if head[:12] == b"T98FDDIMAGE.":
            return _open_nfd(path)
        if head[:5] == b"VFD1.":
            return _open_vfdd(path)
        if head[0xAB:0xB7] == b"DIFC HEADER ":
            return _open_dim(path)
        if tail[:8] == b"conectix":
            return _open_vhd(path, tail)
        hd = _open_hd(path, ext, head, size)
        if hd:
            return [hd]
        if ext in ("d88", "88d", "d98", "98d", "d68"):
            return _open_d88(path)
        if ext == "fdi":
            try:
                return _open_fdi(path)
            except DiskError:
                if size in RAW_GEOMETRY:
                    return _open_raw_fd(path)
                raise
        if ext in ("dcp", "dcu"):
            return _open_dcp(path)
        if size <= RAW_FD_LIMIT:
            return _open_raw_fd(path)
        if ext in FD_EXTS and ext not in ("img", "bin", "ima"):
            raise DiskError("対応していないサイズのディスクイメージです")
        return [HardImage(path, "ベタ HDD", 0, max(1, size // (256 * 512)), 8, 32, 512, size // 512)]
    except struct.error:
        raise DiskError("ヘッダが途中で切れています") from None
    except IndexError:
        raise DiskError("イメージの構造が壊れています") from None


def clear_protect(img: FloppyImage):
    """D88/NFD/FDD ヘッダのライトプロテクトを外す。"""
    pos, val = img.protect
    n = getattr(img, "protect_len", 1)
    if img.changed_on_disk():
        raise DiskError("イメージが他のソフトに書き換えられています。開き直してください。")
    old = bytes(img.buf.data[pos:pos + n])
    img.buf.data[pos:pos + n] = bytes([val]) * n
    try:
        img.buf.save()
    except OSError:
        img.buf.data[pos:pos + n] = old
        raise
    img.readonly_reason = ""
    del img.protect


# --------------------------------------------------------------------------
# 新規作成
# --------------------------------------------------------------------------
FD_WRITE_KINDS = {"d88": "D88 (多くのエミュレーター)", "fdi": "FDI (Anex86 / Neko Project)",
                  "nfd": "NFD r0 (T98-Next)", "hdm": "HDM (ベタイメージ)", "xdf": "XDF (ベタイメージ)",
                  "img": "IMG (ベタイメージ)"}


def _media(geometry):
    """(D88 種別, FDD BIOS の DA/UA, 1.44MB フラグ)"""
    cyls, _, spt, ss = geometry
    track = spt * ss
    if track >= 9216 and ss == 512:
        return 0x20, 0x30, 1
    if track > 5000:
        return 0x20, 0x90, 0
    return (0x10 if cyls > 45 else 0x00), 0x10, 0


def build_floppy(ext, geometry, data, label="") -> bytes:
    cyls, heads, spt, ss = geometry
    if len(data) != cyls * heads * spt * ss:
        raise DiskError("ディスクのサイズが合いません")
    n = {128: 0, 256: 1, 512: 2, 1024: 3, 2048: 4, 4096: 5}[ss]
    dtype, pda, rpm = _media(geometry)
    tsize = spt * ss
    name = label.encode("cp932", "ignore")
    if ext == "d88":
        while len(name) > 16:
            label = label[:-1]
            name = label.encode("cp932", "ignore")
        body, ptrs = bytearray(), [0] * 164
        for c in range(cyls):
            for h in range(heads):
                ptrs[c * 2 + h] = 0x2B0 + len(body)
                base = (c * heads + h) * tsize
                for r in range(spt):
                    body += struct.pack("<4BH3B4xBH", c, h, r + 1, n, spt, 0, 0, 0, rpm, ss)
                    body += data[base + r * ss:base + (r + 1) * ss]
        head = name.ljust(17, b"\0") + bytes(9) + bytes([0, dtype]) + struct.pack("<I", 0x2B0 + len(body))
        return head + struct.pack("<164I", *ptrs) + body
    if ext == "fdi":
        head = struct.pack("<8I", 0, pda, 4096, len(data), ss, spt, heads, cyls)
        return head.ljust(4096, b"\0") + data
    if ext == "nfd":
        if spt > 26:
            raise DiskError("このディスクは NFD r0 では表せません")
        hs = 288 + 16 * 163 * 26 + 16
        head = bytearray(b"T98FDDIMAGE.R0\0\0" + name[:255].ljust(256, b"\0")
                         + struct.pack("<IBB10x", hs, 0, heads))
        for t in range(163):
            c, h = divmod(t, 2)
            for r in range(26):
                if c < cyls and h < heads and r < spt:
                    head += struct.pack("<11B5x", c, h, r + 1, n, 1, 0, 0, 0, 0, 0, pda)
                else:
                    head += b"\xFF" * 11 + bytes(5)
        return bytes(head) + bytes(16) + data
    return bytes(data)


def write_new_file(path, data):
    """既存ファイルを壊さないよう一時ファイル経由で置き換える。"""
    tmp = f"{path}.{os.getpid()}.tmp"
    try:
        with open(tmp, "wb") as f:
            f.write(data)
        _retry(os.replace, tmp, path)
    except OSError:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


# ---- 別の形式で保存 ----
# 種類 → (表示名, 拡張子)。最初の拡張子が既定
FD_SAVE = {
    "d88": ("D88 (多くのエミュレーター)", ("d88", "d98", "88d", "98d", "d68")),
    "fdi": ("FDI (Anex86 / Neko Project)", ("fdi",)),
    "nfd": ("NFD r0 (T98-Next)", ("nfd",)),
    "nfd1": ("NFD r1 (T98-Next)", ("nfd",)),
    "fdd": ("FDD (Virtual98)", ("fdd",)),
    "dcp": ("DCP / DCU", ("dcp", "dcu")),
    "dim": ("DIM (DIFC)", ("dim",)),
    "raw": ("ベタイメージ", ("hdm", "xdf", "img", "ima", "bin", "tfd", "2hd", "flp", "dup",
                       "hd5", "hd4", "hd9", "h01", "dd6", "dd9", "ddb")),
    "raw256": ("ベタイメージ (256 バイトの空ヘッダー付き)", ("dip", "fim")),
}
HD_SAVE = {
    "hdi": ("HDI (Anex86 / Neko Project)", ("hdi",)),
    "nhd": ("NHD (T98-Next / Neko Project)", ("nhd",)),
    "thd": ("THD (T98)", ("thd",)),
    "hdd": ("HDD (Virtual98)", ("hdd",)),
    "slh": ("SLH (SL9821)", ("slh",)),
    "vhd": ("VHD 固定サイズ (Virtual PC / Neko Project)", ("vhd",)),
    "vhdd": ("VHD 容量可変 (Virtual PC)", ("vhd",)),
    "hda": ("ベタイメージ", ("hda", "hds", "hdn", "img", "bin", "ima")),
}
# 拡張子でディスクの種類が決まるもの
EXT_GEOMETRY = {"hd5": ((80, 2, 15, 512),), "hd4": ((80, 2, 18, 512),), "hd9": ((77, 2, 9, 1024),),
                "h01": ((77, 2, 26, 256),), "dd6": ((80, 2, 8, 512),), "dd9": ((80, 2, 9, 512),),
                "ddb": ((80, 2, 16, 256),), "dip": ((77, 2, 8, 1024),),
                "fim": ((77, 2, 8, 1024), (77, 2, 26, 256))}
RAW_HD_TRACKS = {"hds": ((8, 32),), "hdn": ((8, 25), (8, 32))}      # RaSCSI 用は (ヘッド, セクタ) が決まっている


def save_kinds(img: Image):
    return FD_SAVE if img.is_floppy else HD_SAVE


def _hd_shape(img):
    cyls, heads, spt, ss = img.geometry
    return -(-img.total // (heads * spt)), heads, spt, ss       # 端数があれば 1 シリンダ増やして 0 で埋める


def save_problem(img: Image, kind, ext=None) -> str:
    """その種類 (と拡張子) で表せない理由。表せるなら空文字列。"""
    if getattr(img, "error", None):
        return "読めないディスクです"
    if ext is None:
        bad = [save_problem(img, kind, e) for e in save_kinds(img)[kind][1]]
        return "" if "" in bad else bad[0]
    if img.is_floppy:
        geo = cyls, heads, spt, ss = img.geometry
        other = "この形式には無い種類のディスクです"
        if kind == "nfd" and spt > 26 or kind in ("nfd", "nfd1") and cyls * 2 > 163:
            return "トラックやセクタが多すぎます"
        if kind == "nfd1" and spt > 64 or kind == "fdd" and (spt > 26 or cyls > 80):
            return "トラックやセクタが多すぎます"
        if kind == "d88" and cyls > 82:
            return "トラックが多すぎます"
        if kind == "dcp" and geo not in DCP_GEOMETRY.values() or kind == "dim" and geo not in DIM_GEOMETRY.values():
            return other
        if kind in ("raw", "raw256") and geo not in EXT_GEOMETRY.get(ext, (RAW_GEOMETRY.get(img.size),)):
            return other
        return ""
    cyls, heads, spt, ss = _hd_shape(img)
    size = cyls * heads * spt * ss
    if kind == "hdi" and size >= 1 << 32:
        return "4GB 以上は表せません"
    if kind == "thd" and (heads, spt, ss) != (8, 33, 256):
        return "8 ヘッド・33 セクタ・256 バイトのディスク専用です"
    if kind in ("vhd", "vhdd", "hda") and ss != 512:
        return "セクタ長 512 バイトのディスク専用です"
    if kind in ("thd", "hdd", "vhd", "vhdd") and (cyls > 0xFFFF or heads > 255):
        return "ディスクが大きすぎます"
    if kind == "hdd" and (ss > 1024 or size // (ss or 1) >= 1 << 32):
        return "この形式では表せないセクタ長か大きさです"
    if kind == "hda":
        if size <= RAW_FD_LIMIT:
            return "小さすぎて、フロッピーと区別できません"
        if (heads, spt) not in RAW_HD_TRACKS.get(ext, RAW_HD_SHAPES):
            return "ヘッド数とセクタ数を記録できないため、読めなくなります"
    return ""


def _kind_of(img, ext):
    for kind, (_, exts) in save_kinds(img).items():
        if ext in exts:
            return kind
    raise DiskError(f"{'フロッピー' if img.is_floppy else 'ハードディスク'}を .{ext} 形式では書き出せません")


def _build_nfd1(geometry, data, label):
    cyls, heads, spt, ss = geometry
    n, pda = (ss >> 7).bit_length() - 1, _media(geometry)[1]
    start, ptrs, ids = 0x120 + 164 * 4 + 16, [0] * 164, bytearray()
    for c in range(cyls):
        for h in range(heads):
            ptrs[c * 2 + h] = start + len(ids)
            ids += struct.pack("<HH12x", spt, 0)
            for r in range(spt):
                ids += struct.pack("<12B4x", c, h, r + 1, n, 1, 0, 0, 0, 0, 0, 0, pda)
    return (b"T98FDDIMAGE.R1\0\0" + label[:255].ljust(256, b"\0") + struct.pack("<IBB10x", start + len(ids), 0, heads)
            + struct.pack("<164I", *ptrs) + bytes(16) + ids + data)


def _build_vfdd(geometry, data, label):
    cyls, heads, spt, ss = geometry
    n, hd = (ss >> 7).bit_length() - 1, int(_media(geometry)[0] == 0x20)
    ids, base = bytearray(b"\xFF" * (160 * 26 * 12)), 220 + 160 * 26 * 12 + 32
    for c in range(cyls):
        for h in range(heads):
            for r in range(spt):
                pos = base + ((c * heads + h) * spt + r) * ss
                struct.pack_into("<8Bi", ids, ((c * 2 + h) * 26 + r) * 12, c, h, r + 1, n, 0, 0, 1, hd, pos)
    return b"VFD1.00\0" + label[:127].ljust(212, b"\0") + ids + bytes(32) + data


def _build_trackmap(geometry, data, kind):
    table, size = (DCP_GEOMETRY, 162) if kind == "dcp" else (DIM_GEOMETRY, 256)
    head = bytearray(size)
    head[0] = {g: k for k, g in table.items()}[geometry]     # 9 セクタの DIM は、番号が普通の 2HDE にする
    tracks = geometry[0] * geometry[1]
    head[1:1 + tracks] = b"\x01" * tracks
    if kind == "dcp":
        head[161] = 1                       # 全トラックあり
    else:
        head[0xAB:0xB8] = b"DIFC HEADER  "
    return bytes(head) + data


def _save_floppy(img, kind):
    data, geo = img.read(0, img.size), img.geometry
    label = img.label.encode("cp932", "ignore")
    if kind == "nfd1":
        return _build_nfd1(geo, data, label)
    if kind == "fdd":
        return _build_vfdd(geo, data, label)
    if kind in ("dcp", "dim"):
        return _build_trackmap(geo, data, kind)
    if kind == "raw256":
        return bytes(256) + data
    return build_floppy(kind, geo, data, img.label)


def _checksum(block, pos):
    struct.pack_into(">I", block, pos, ~sum(block) & 0xFFFFFFFF)


def _vhd_footer(shape, dynamic):
    cyls, heads, spt, ss = shape
    size = cyls * heads * spt * ss
    f = bytearray(512)
    struct.pack_into(">8sIIQI4sI4sQQHBBI", f, 0, b"conectix", 2, 0x10000, 512 if dynamic else (1 << 64) - 1,
                     max(0, int(time.time()) - 946684800), b"d98 ", 0x10000, b"Wi2k", size, size,
                     cyls, heads, spt, 3 if dynamic else 2)
    f[68:84] = uuid.uuid4().bytes
    _checksum(f, 64)
    return bytes(f)


def _hd_header(kind, shape):
    cyls, heads, spt, ss = shape
    size = cyls * heads * spt * ss
    if kind == "hdi":
        return struct.pack("<8I", 0, 0, 4096, size, ss, spt, heads, cyls).ljust(4096, b"\0")
    if kind == "nhd":
        return (b"T98HDDIMAGE.R0\0\0" + bytes(256) + struct.pack("<IIHHH", 512, cyls, heads, spt, ss)).ljust(512, b"\0")
    if kind == "thd":
        return struct.pack("<H", cyls).ljust(256, b"\0")
    if kind == "hdd":
        return (b"VHD1.00\0" + bytes(132) + struct.pack("<HHBBHI", min(size >> 20, 0xFFFF), ss, spt, heads, cyls,
                                                        size // ss)).ljust(220, b"\0")
    if kind == "slh":
        return (b"HDIM" + struct.pack("<Q4I", size, ss, cyls, heads, spt)).ljust(512, b"\0")
    return b""


def _write_dynamic_vhd(f, shape, chunks):
    """0 だけのブロックは書かずに済ませる。chunks は VHD_BLOCK ごとの中身。"""
    footer = _vhd_footer(shape, True)
    n = -(-shape[0] * shape[1] * shape[2] * shape[3] // VHD_BLOCK)
    head = bytearray(1024)
    struct.pack_into(">8sQQIII", head, 0, b"cxsparse", (1 << 64) - 1, 1536, 0x10000, n, VHD_BLOCK)
    _checksum(head, 36)
    bat = [0xFFFFFFFF] * n
    table = -(-n * 4 // 512) * 512
    f.write(footer + head + b"\xFF" * table)
    for i, b in enumerate(chunks):
        if b.count(0) != len(b):
            bat[i] = f.tell() // 512
            f.write(b"\xFF" * 512 + b.ljust(VHD_BLOCK, b"\0"))
    f.write(footer)
    f.seek(1536)
    f.write(struct.pack(f">{n}I", *bat))


def convert(img: Image, dst, progress=None, kind=None):
    """img を新しいファイルへ書き出す。kind を省くと拡張子で決める。元のイメージは変更しない。"""
    ext = os.path.splitext(dst)[1].lower().lstrip(".")
    kind = kind or _kind_of(img, ext)
    if ext not in save_kinds(img)[kind][1]:
        raise DiskError(f"この形式の拡張子は .{' .'.join(save_kinds(img)[kind][1])} です")
    if os.path.exists(dst) and os.path.samefile(dst, img.path):
        raise DiskError("変換元と同じファイルには書き出せません")
    if why := save_problem(img, kind, ext):
        raise DiskError(f"このディスクは .{ext} 形式では保存できません。\n{why}。")
    if img.is_floppy:
        write_new_file(dst, _save_floppy(img, kind))
        return
    shape = _hd_shape(img)
    size = shape[0] * shape[1] * shape[2] * shape[3]

    def chunks():
        for pos in range(0, size, VHD_BLOCK):
            n = min(VHD_BLOCK, size - pos)
            yield img.read(pos, max(0, min(n, img.size - pos))).ljust(n, b"\0")
            if progress:
                progress(pos + n, size)
    tmp = f"{dst}.{os.getpid()}.tmp"
    try:
        with open(tmp, "wb") as f:
            if kind == "vhdd":
                _write_dynamic_vhd(f, shape, chunks())
            else:
                f.write(_hd_header(kind, shape))
                for b in chunks():
                    f.write(b)
                if kind == "vhd":
                    f.write(_vhd_footer(shape, False))
        _retry(os.replace, tmp, dst)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
