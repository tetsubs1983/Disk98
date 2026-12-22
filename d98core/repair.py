"""開けないイメージの原因を調べ、直し方の候補 (Fix) を作る。

診断は読むだけ。書き込みは apply_fix() でだけ行い、結果が本当に開けることを確かめる。
データが残っているのに FAT だと判断できないディスク (N88-BASIC やゲーム独自形式) には、初期化を勧めない。
"""
from __future__ import annotations

import os
import re
import shutil
import struct
from dataclasses import dataclass, field

from . import images
from .fat import STD_BPB, STD_BPB_2D, Volume, _bpb_at, _pc98_table, find_partitions, format_floppy, parse_bpb, Partition, Bpb
from .images import DiskError, HardImage, Image, open_image

# ハードディスクの BPB (セクタ長の下位バイト=位置 11 から媒体 ID=0xF8 まで)。フロッピーの BPB は媒体 ID で除かれる
BOOT_RE = re.compile(rb"(?=\x00[\x01\x02\x04\x08\x10][\x01\x02\x04\x08\x10\x20\x40\x80].\x00[\x01\x02].{4}\xF8)", re.S)
GEOMETRIES = ((8, 32), (8, 17), (8, 25), (16, 63), (8, 33), (15, 63), (16, 255), (255, 63), (8, 63), (4, 17), (8, 128))
CHUNK = 4 << 20


@dataclass
class Fix:
    title: str
    detail: str
    writes: list = field(default_factory=list)    # (ディスク番号, ディスク内の位置, データ)
    patches: list = field(default_factory=list)   # (ファイル内の位置, データ)
    data: bytes | None = None                     # ファイル全体を置き換える内容
    ext: str = ""                                 # 拡張子を変える必要があるとき
    blank: bool = False                           # 元のディスクが空 = 失うデータが無い


@dataclass
class Diagnosis:
    reason: str
    fixes: list[Fix]


# --------------------------------------------------------------------------
# 調べる
# --------------------------------------------------------------------------
def _is_blank(img: Image, progress=None):
    """先頭セクタ (起動コードだけ入れて作られるイメージがある) より後ろが、すべて同じ 1 種類の値か。"""
    pos, fill = img.sector_size, None
    while pos < img.size:
        n = min(CHUNK, img.size - pos)
        try:
            b = img.read(pos, n)
        except DiskError:
            return False
        fill = b[:1] if fill is None else fill
        if fill not in (b"\0", b"\xE5", b"\xFF", b"\xF6") or b.count(fill) != n:
            return False
        pos += n
        if progress:
            progress(pos, img.size)
    return True


def _quality(img, part):
    """読めたファイル数と問題の数から、その解釈が正しそうかを判定する。(正しそうか, 問題数, 項目数)"""
    try:
        v = Volume(img, part)
        n = len(v.list())
        probs = v.serious_problems()
    except (DiskError, IndexError, struct.error):
        return False, 1 << 30, 0
    names = [e.raw[:11] for e in v.list()]
    odd = sum(any(c < 0x20 and c != 5 for c in r[:1]) or any(c < 0x20 for c in r[1:]) for r in names)
    return n > 0 and odd == 0 and len(probs) <= max(1, n // 4), len(probs), n


def _scan_volumes(img: Image, progress=None):
    """区画表に頼らず、ディスク全体から FAT の先頭を探す。"""
    found, end, pos = [], 0, 0
    while pos < img.size:
        n = min(CHUNK + 512, img.size - pos)
        buf = img.read(pos, n)
        for m in BOOT_RE.finditer(buf):
            off = pos + m.start() - 11
            if not 0 <= off - pos < CHUNK or off % 256 or off % img.sector_size or off < end:
                continue
            bpb = _bpb_at(img, off)
            if not bpb or off + bpb.total * bpb.bps > img.size + bpb.bps * 64:
                continue
            try:
                Volume(img, Partition(off, bpb=bpb)).list()
            except DiskError:
                continue
            found.append((off, bpb))
            end = off + bpb.total * bpb.bps       # 区画の中にあるイメージファイル等を拾わない
        pos += CHUNK
        if progress:
            progress(min(pos, img.size), img.size)
    return found


# --------------------------------------------------------------------------
# ハードディスク
# --------------------------------------------------------------------------
def _entry(geo, off, size, sid, name=b"MS-DOS"):
    heads, spt, ss = geo
    cyl = heads * spt * ss
    c, rest = divmod(off, cyl)
    h, s = divmod(rest // ss, spt)
    end = (off + size - 1) // cyl
    return struct.pack("<BBHBBHBBHBBH", 0x21, 0x80 | sid, 0, s, h, c, s, h, c, 0, 0, end) + name.ljust(16)


def _sid(bits, total_bytes):
    return {12: 0x01, 32: 0x61}.get(bits) or (0x11 if total_bytes < 32 << 20 else 0x21)


# 起動できない区画なので、呼ばれたらそのまま BIOS へ戻る (retf)
IPL = b"\xEB\x0A\x90\x90IPL1" + bytes(4) + b"\xCB"


def format_hard(img: Image):
    """空のハードディスクに 1 区画を作って FAT で初期化する書き込み内容。

    配置は NEC MS-DOS 6.2 が作った実物の NHD に合わせる: セクタ 1 に区画表、シリンダ 1 から区画、予約 2 セクタ。
    """
    cyls, heads, spt, ss = img.geometry
    if ss != 512:
        raise DiskError(f"セクタ長 {ss} バイトのハードディスクの初期化には対応していません。エミュレーター上の FORMAT で初期化してください。")
    cyl = heads * spt
    limit = min(cyls, 65535)
    total = min((limit - 1) * cyl, img.total - cyl, 65524 * 64)
    if total * ss < 1 << 20:
        raise DiskError("小さすぎるため初期化できません")
    bits = 12 if total * ss < 16 << 20 else 16
    top = 4084 if bits == 12 else 65524
    spc = 1 if bits == 12 else 4
    root, res = 512, 2
    while True:
        spf = 1
        while True:                              # FAT の大きさとクラスタ数は互いに依存するので収束させる
            n = (total - res - 2 * spf - root * 32 // ss) // spc
            need = -(-(n + 2) * bits // 8 // ss) + 1
            if need <= spf:
                break
            spf = need
        if n <= top:
            break
        spc *= 2
    if bits == 16 and n < 4085:
        raise DiskError("このサイズの初期化には対応していません")
    off = cyl * ss
    boot = bytearray(ss)
    boot[:3] = b"\xEB\x3C\x90"
    boot[3:11] = b"DISK98  "
    struct.pack_into("<HBHBHHBHHHII", boot, 11, ss, spc, res, 2, root, total if total < 65536 else 0, 0xF8, spf,
                     spt, heads, cyl, 0 if total < 65536 else total)
    boot[0x24:0x27] = b"\x80\x00\x29"
    boot[0x27:0x3E] = os.urandom(4) + b"NO NAME    " + (b"FAT12   " if bits == 12 else b"FAT16   ")
    boot[0x3E] = 0xCB
    boot[510:512] = b"\x55\xAA"
    fat1 = (b"\xF8\xFF\xFF" if bits == 12 else b"\xF8\xFF\xFF\xFF").ljust(spf * ss, b"\0")
    sys_area = bytes(boot) + bytes((res - 1) * ss) + fat1 * 2 + bytes(root * 32)
    table = _entry((heads, spt, ss), off, total * ss, _sid(bits, total * ss))
    ipl = IPL.ljust(ss - 2, b"\0") + b"\x55\xAA"
    return [(0, 0, ipl + table.ljust(ss, b"\0")), (0, off, sys_area)]


def _fix_header(path, img, heads, spt):
    """HDI / NHD のジオメトリ欄を直す差分。"""
    cyls = max(1, img.size // (heads * spt * img.sector_size))
    if img.kind.startswith("NHD"):
        return [(276, struct.pack("<IHH", cyls, heads, spt))]
    if img.kind.startswith("HDI"):
        return [(20, struct.pack("<III", spt, heads, cyls))]
    return None


def _diagnose_hard(path, img: Image, progress):
    if _is_blank(img, progress):
        try:
            w = format_hard(img)
        except DiskError as e:
            return Diagnosis("ディスクの中身が空で、まだフォーマットされていません。\n" + str(e), [])
        return Diagnosis(
            "ディスクの中身が空です。エミュレーターで作成したあと、まだフォーマットされていません。壊れているわけではありません。",
            [Fix("初期化して使えるようにする",
                 "区画を 1 つ作って MS-DOS (FAT) 形式で初期化します。空のディスクなので、失われるデータはありません。\n"
                 "システムは入らないため、このディスクからは起動できません (データ用のドライブになります)。", writes=w, blank=True)])
    geo0 = img.heads, img.spt
    # ヘッダのジオメトリだけが間違っている場合
    for h, s in GEOMETRIES:
        if (h, s) == geo0:
            continue
        parts = [p for p in _pc98_table(img, [(h, s)]) if p.bpb]
        good = parts and all(_quality(img, p)[1] < 1 << 30 for p in parts)
        img.heads, img.spt = geo0
        if good:
            patch = _fix_header(path, img, h, s)
            if patch:
                return Diagnosis(
                    f"ヘッダに書かれたディスクの構造 (ヘッド {geo0[0]} / セクタ {geo0[1]}) が、中身と合っていません。",
                    [Fix(f"ヘッダを正しい値 (ヘッド {h} / セクタ {s}) に直す", "中のファイルには触りません。", patches=patch)])
    vols = _scan_volumes(img, progress)
    if vols:
        heads, spt = geo0
        unit = heads * spt * img.sector_size
        note = ""
        if any(o % unit for o, _ in vols):
            # 区画は必ずシリンダの先頭から始まる。合わなければ FAT 側に記録された構造を使う
            s2, h2 = struct.unpack("<HH", img.read(vols[0][0] + 24, 4))
            if 0 < h2 <= 255 and 0 < s2 <= 255 and not any(o % (h2 * s2 * img.sector_size) for o, _ in vols):
                patch = _fix_header(path, img, h2, s2)
                if not patch:
                    return Diagnosis("区画表が壊れています。ディスクの構造も特定できないため、自動では直せません。", [])
                heads, spt = h2, s2
                note = " ヘッダの構造欄も直します。"
            else:
                patch = []
        else:
            patch = []
        geo = heads, spt, img.sector_size
        table = b"".join(_entry(geo, o, b.total * b.bps, _sid(Volume(img, Partition(o, bpb=b)).bits, b.total * b.bps),
                                b"MS-DOS" + (b" %d" % (i + 1) if len(vols) > 1 else b""))
                         for i, (o, b) in enumerate(vols[:16 if img.sector_size >= 512 else 8]))
        writes = [(0, img.sector_size, table.ljust(max(256, min(512, img.sector_size)), b"\0"))]
        return Diagnosis(
            f"区画表 (どこからどこまでがドライブかの記録) が壊れています。中を探したところ、FAT の区画が {len(vols)} 個残っていました。",
            [Fix("区画表を作り直す", "見つかった区画を登録し直します。中のファイルには触りません。" + note
                 + "\n起動用の設定は元に戻らないため、起動ディスクだった場合は起動できないことがあります。",
                 writes=writes, patches=patch)])
    return Diagnosis("データは入っていますが、MS-DOS (FAT) の区画が見つかりませんでした。\n"
                     "別の OS のディスクか、管理領域が大きく壊れています。中身を消すおそれがあるため、自動の修復は行いません。", [])


# --------------------------------------------------------------------------
# フロッピー
# --------------------------------------------------------------------------
class _Trial(Image):
    """メモリ上のフロッピーの中身を Image として扱う (試し読み用)。"""
    is_floppy = True

    def __init__(self, data, geometry):
        self.data, self.dirty, self.kind, self.label, self.readonly_reason = data, {}, "", "", ""
        self.cyls, self.heads, self.spt, self.sector_size = geometry
        self.total = len(data) // self.sector_size

    def _load(self, lba, count):
        return self.data[lba * self.sector_size:(lba + count) * self.sector_size]


def _fix_floppy_fat(data: bytes, geometry):
    """管理領域が傷んだ FAT フロッピーを直す差分。(説明, [(位置, データ)]) または None。"""
    cyls, _h, spt, ss = geometry
    std = (STD_BPB_2D if cyls <= 45 else STD_BPB).get((ss, spt))
    own = parse_bpb(data[:512])
    cands = []
    if own and own.total * own.bps <= len(data):
        cands.append((own, False))
    if std:
        cands.append((Bpb(*std), True))
    best = None
    for bpb, new_boot in cands:
        size = bpb.spf * bpb.bps
        f1 = bpb.reserved * bpb.bps
        head = bytes([bpb.media, 0xFF, 0xFF])
        a, b = data[f1:f1 + size], data[f1 + size:f1 + 2 * size]
        for cost, (what, fat) in enumerate((("", a), ("FAT の先頭の印を付け直す", head + a[3:]),
                                            ("FAT を予備の写しから戻す", head + b[3:] if bpb.fats == 2 else a))):
            ops, names = [], []
            if new_boot:
                boot = bytearray(data[:ss])
                struct.pack_into("<HBHBHHBHHHII", boot, 11, *std, spt, geometry[1], 0, 0)
                if boot[0] not in (0xEB, 0xE9):
                    boot[:3] = b"\xEB\x3C\x90"
                ops.append((0, bytes(boot)))
                names.append("ディスクの構造情報 (BPB) を標準の値に直す")
            if fat != a:
                ops.append((f1, fat * bpb.fats))
                names.append(what)
            if not ops:
                continue
            t = bytearray(data)
            for o, d in ops:
                t[o:o + len(d)] = d
            t = bytes(t)
            ok, probs, n = _quality(_Trial(t, geometry), Partition(0, bpb=bpb))
            key = probs, new_boot + cost
            if ok and (best is None or key < best[0]):
                best = key, "、".join(names), ops, n, probs
    return best and best[1:]


def _blank_bytes(data):
    rest = data[1024:]
    return bool(rest) and rest[:1] in (b"\0", b"\xE5", b"\xFF", b"\xF6") and rest.count(rest[:1]) == len(rest)


FORMAT_NOTE = ("MS-DOS 形式で初期化します。空のディスクなので、失われるデータはありません。\n"
               "システムは入らないため、このディスクからは起動できません。")


def _diagnose_floppy(img: Image, idx):
    if getattr(img, "error", None):
        return Diagnosis("ディスクが空で、トラックがまだ 1 つも作られていません。", [])
    try:
        data = img.read(0, img.size)
    except DiskError as e:
        return Diagnosis("読めないトラックやセクタがあるため、内容を判定できません。\n" + str(e), [])
    geo = img.geometry
    if _blank_bytes(data) or _is_blank(img):
        if (STD_BPB_2D if geo[0] <= 45 else STD_BPB).get((geo[3], geo[2])) is None:
            return Diagnosis("空のディスクですが、MS-DOS では使えない構造です。", [])
        return Diagnosis("ディスクの中身が空で、まだフォーマットされていません。壊れているわけではありません。",
                         [Fix("初期化して使えるようにする", FORMAT_NOTE, writes=[(idx, 0, format_floppy(geo, ""))], blank=True)])
    r = _fix_floppy_fat(data, geo)
    if r:
        what, ops, n, probs = r
        return Diagnosis("MS-DOS ディスクの管理領域 (先頭部分) が壊れています。",
                         [Fix(what, f"直した場合に、最上位で {n} 個のファイル・フォルダーが見えることを確認しました。"
                              + (f"\nただし {probs} 件の矛盾が残ります。" if probs else ""),
                              writes=[(idx, o, d) for o, d in ops])])
    return Diagnosis("MS-DOS (FAT) 形式のディスクではないようです。N88-BASIC や、ゲーム独自の形式と思われます。\n"
                     "壊れているわけではなく、直すとかえって起動しなくなるおそれがあるため、修復は行いません。", [])


# --------------------------------------------------------------------------
# 入れ物 (イメージ形式) が開けない場合
# --------------------------------------------------------------------------
OPENERS = (("d88", images._open_d88), ("nfd", images._open_nfd), ("fdi", images._open_fdi), ("dcp", images._open_dcp),
           ("hdm", images._open_raw_fd))


def _opens(fn, *a):
    img = None
    try:
        img = fn(*a)
        img = img[0] if isinstance(img, list) else img
        return any(p.bpb and _quality(img, p)[1] < 1 << 30 for p in find_partitions(img))
    except (DiskError, struct.error, IndexError, OSError):
        return False
    finally:
        if img and not isinstance(img, list):
            img.close()


def _diagnose_container(path, ext, why):
    size = os.path.getsize(path)
    if size == 0:
        return Diagnosis("ファイルの中身がありません (0 バイト)。コピーやダウンロードに失敗した可能性があります。", [])
    if size <= 32 << 20:
        with open(path, "rb") as f:
            raw = f.read()
        if ext in ("d88", "d98", "88d", "98d") and 0x2A0 <= size <= 0x2B0 + 16 and not any(raw[0x20:]):
            geo = (77, 2, 8, 1024) if raw[0x1B] == 0x20 else (80, 2, 8, 512)
            name = raw[:17].split(b"\0")[0].decode("cp932", "replace")
            return Diagnosis("エミュレーターで作ったばかりの空のディスクです。まだフォーマットされていません。壊れているわけではありません。",
                             [Fix("初期化して使えるようにする", FORMAT_NOTE, blank=True,
                                  data=images.build_floppy("d88", geo, format_floppy(geo, ""), name))])
        for e, fn in OPENERS:
            if e != ext and _opens(fn, path):
                return Diagnosis(f"中身は {e.upper()} 形式ですが、拡張子が .{ext} になっています。",
                                 [Fix(f"拡張子を .{e} にしたコピーを作る", "中身はそのままで、名前だけ変えたコピーを作ります。",
                                      data=raw, ext=e)])
        # ヘッダが壊れている・大きさが半端: 中の FAT から本来の構造を割り出す
        for hs in dict.fromkeys((0, 256, 4096, 162)):
            body = raw[hs:]
            bpb = parse_bpb(body[:512])
            geo = None
            if bpb and len(body) > 512:
                spt, heads = struct.unpack_from("<HH", body, 24)
                if heads in (1, 2) and 0 < spt <= 36 and bpb.total % (spt * heads) == 0:
                    geo = bpb.total // (spt * heads), heads, spt, bpb.bps
            geo = geo or images.RAW_GEOMETRY.get(len(body))
            if not geo or not 35 <= geo[0] <= 85:
                continue
            want = geo[0] * geo[1] * geo[2] * geo[3]
            if len(body) < want // 8:
                continue
            fixed = body[:want].ljust(want, b"\0")
            t = _Trial(fixed, geo)
            b2 = _bpb_at(t, 0)
            if not b2 or not _quality(t, Partition(0, bpb=b2))[2]:
                continue
            out = ext if ext in images.FD_WRITE_KINDS else "d88"
            miss = want - len(body)
            if miss > 0:
                text = f"ファイルが途中で切れています (本来より {miss:,} バイト不足)。"
                note = "足りない部分を 0 で埋めます。その部分にあったファイルの中身は戻りません。"
            elif miss < 0:
                text = f"ファイルの大きさが規格と合いません ({-miss:,} バイト余分)。"
                note = "末尾の余分なデータを取り除きます。"
            else:
                text, note = "イメージのヘッダが壊れています。", "ヘッダを作り直します。中のファイルには触りません。"
            return Diagnosis(text, [Fix(f"正しい {out.upper()} 形式に作り直す", note,
                                        data=images.build_floppy(out, geo, fixed), ext="" if out == ext else out)])
    if size > images.RAW_FD_LIMIT and ext in ("hdi", "nhd"):
        for hs in dict.fromkeys((4096, 512) if ext == "hdi" else (512, 4096)):
            for ss, geos in ((512, GEOMETRIES), (256, ((8, 33), (4, 33), (6, 33), (8, 32)))):
                for h, s in geos:
                    cyls = -(-(size - hs) // (h * s * ss))
                    img = HardImage(path, "", hs, cyls, h, s, ss)
                    try:
                        ok = any(p.bpb and _quality(img, p)[2] for p in _pc98_table(img, [(h, s)]))
                    finally:
                        img.close()
                    if not ok or not 0 < cyls < 65536:
                        continue
                    if ext == "hdi":
                        head = struct.pack("<8I", 0, 0, hs, cyls * h * s * ss, ss, s, h, cyls)
                    else:
                        head = b"T98HDDIMAGE.R0\0\0" + bytes(256) + struct.pack("<IIHHH", hs, cyls, h, s, ss)
                    return Diagnosis(f"{ext.upper()} のヘッダが壊れています。中のデータは残っています。",
                                     [Fix("ヘッダを作り直す", f"中身から割り出した構造 (シリンダ {cyls} / ヘッド {h} / セクタ {s}) を"
                                          "書き込みます。中のファイルには触りません。", patches=[(0, head)])])
    return Diagnosis(why + "\n\n中身を調べましたが、直し方を見つけられませんでした。", [])


# --------------------------------------------------------------------------
# 入口
# --------------------------------------------------------------------------
def diagnose(path, progress=None) -> Diagnosis | None:
    """開けないイメージを調べる。問題なく開けるなら None。ファイルは変更しない。"""
    ext = os.path.splitext(path)[1].lower().lstrip(".")
    try:
        disks = open_image(path)
    except DiskError as e:
        return _diagnose_container(path, ext, str(e))
    first = None
    try:
        for i, img in enumerate(disks):
            try:
                if any(p.bpb for p in find_partitions(img)):
                    continue
            except DiskError as e:
                why = str(e)
            else:
                why = ""
            if img.is_floppy:
                d = _diagnose_floppy(img, i)
                if not d.fixes and len(disks) == 1:
                    c = _diagnose_container(path, ext, why)
                    d = c if c.fixes else d
            else:
                d = _diagnose_hard(path, img, progress)
            if len(disks) > 1:
                d.reason = f"{i + 1} 枚目 ({img.label or '名前なし'}): {d.reason}"
            if d.fixes:
                return d
            first = first or d
    finally:
        for img in disks:
            img.close()
    return first


def copy_name(path, fix: Fix):
    base, ext = os.path.splitext(path)
    ext = "." + fix.ext if fix.ext else ext
    n, dst = 1, f"{base}_修復{ext}"
    while os.path.exists(dst):
        n += 1
        dst = f"{base}_修復{n}{ext}"
    return dst


def _write(target, fix: Fix):
    if fix.data is not None:
        images.write_new_file(target, fix.data)
        return
    if fix.patches:
        with images._retry(open, target, "r+b") as f:
            for o, d in fix.patches:
                f.seek(o)
                f.write(d)
            f.flush()
            os.fsync(f.fileno())
    if fix.writes:
        disks = open_image(target)
        try:
            for i in sorted({w[0] for w in fix.writes}):
                img = disks[i]
                if img.readonly_reason and hasattr(img, "protect"):
                    images.clear_protect(img)
                for _, o, d in (w for w in fix.writes if w[0] == i):
                    img.write(o, d)
                img.commit()
        finally:
            for d in disks:
                d.close()


def _verify(path):
    disks = open_image(path)
    try:
        for img in disks:
            try:
                if any(p.bpb for p in find_partitions(img)):
                    return
            except DiskError:
                pass
        raise DiskError("修復しましたが、まだ開けませんでした。")
    finally:
        for img in disks:
            img.close()


def apply_fix(path, fix: Fix, in_place, signature=None):
    """修復して、(開けるようになったファイル, 作ったバックアップ | None) を返す。

    コピーを作る場合、元のファイルには触らない。元を直す場合も、空のディスク以外は先にバックアップを作る。
    """
    if signature and images._signature(path) != signature:
        raise DiskError("調べたあとにファイルが変更されました。もう一度開き直してください。")
    if not in_place or fix.ext:
        dst = copy_name(path, fix)
        try:
            if fix.data is None:
                shutil.copyfile(path, dst)
            _write(dst, fix)
            _verify(dst)
        except BaseException:
            if os.path.exists(dst):
                os.remove(dst)
            raise
        return dst, None
    if not os.access(path, os.W_OK):
        raise DiskError("ファイルが読み取り専用です。「修復したコピーを作る」を選んでください。")
    bak = None if fix.blank else Image.backup(_PathOnly(path))
    try:
        _write(path, fix)
        _verify(path)
    except DiskError as e:
        if bak:
            shutil.copyfile(bak, path)
            raise DiskError(f"{e}\n元の内容に戻しました。") from None
        raise
    return path, bak


class _PathOnly:
    def __init__(self, path):
        self.path = path
