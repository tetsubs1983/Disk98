"""Disk98 — PC-98 エミュレーターの仮想ディスクを読み書きするエクスプローラー型ファイラー"""
from __future__ import annotations

import glob
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from datetime import datetime

from PyQt6.QtCore import (QAbstractTableModel, QByteArray, QEvent, QFileInfo, QMimeData, QModelIndex, QPoint, QSettings,
                          QSize, Qt, QTimer, QUrl, pyqtSignal)
from PyQt6.QtGui import (QAction, QColor, QDrag, QFont, QFontDatabase, QIcon, QKeySequence, QPainter,
                         QPalette, QPixmap)
from PyQt6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                             QFileDialog, QFileIconProvider, QFormLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
                             QMainWindow, QMenu, QMessageBox, QPlainTextEdit, QProgressBar, QProgressDialog, QPushButton,
                             QRadioButton, QSplitter, QStackedWidget, QToolBar, QTreeView, QTreeWidget, QTreeWidgetItem,
                             QVBoxLayout, QWidget)

import osdep
from d98core import archive, fat, images, repair, search
from d98core.fat import Volume, find_partitions, format_floppy
from d98core.images import DiskError, open_image

APP, VERSION = "Disk98", "1.6.0"
MIME = "application/x-disk98-items"
RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
TEXT_LIMIT = 256 * 1024
BACKUP_ASK = 512 * 1024 * 1024


def resource(name):
    return os.path.join(getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__))), "assets", name)


def human(n):
    if n < 1024:
        return f"{n:,} バイト"
    for u in ("KB", "MB", "GB"):
        n /= 1024
        if n < 1024 or u == "GB":
            return f"{n:,.1f} {u}"


def safe_name(name):
    """PC-98 側の名前を Windows で作れる名前にする。"""
    s = "".join("_" if c in '<>:"/\\|?*' or ord(c) < 32 else c for c in name).rstrip(" .") or "_"
    return "_" + s if s.split(".")[0].upper() in RESERVED else s


_icons = {}


def glyph(code, color=None):
    """テーマに合う色のアイコンを作る。Windows は標準のアイコンフォント、無い環境では osdep の絵を使う。"""
    color = color or QApplication.palette().color(QPalette.ColorRole.WindowText)
    key = code, color.rgb()
    if key not in _icons:
        fams = QFontDatabase.families()
        fam = next((x for x in ("Segoe Fluent Icons", "Segoe MDL2 Assets") if x in fams), None)
        icon = QIcon()
        for mode, alpha in ((QIcon.Mode.Normal, 255), (QIcon.Mode.Disabled, 90)):
            pm = QPixmap(48, 48)
            pm.fill(Qt.GlobalColor.transparent)
            p = QPainter(pm)
            c = QColor(color)
            c.setAlpha(alpha)
            if fam:
                f = QFont(fam)
                f.setPixelSize(40)
                p.setPen(c)
                p.setFont(f)
                p.drawText(pm.rect(), Qt.AlignmentFlag.AlignCenter, chr(code))
            else:
                osdep.draw_shape(p, code, c, pm.width())
            p.end()
            icon.addPixmap(pm, mode)
        _icons[key] = icon
    return _icons[key]


class Cancelled(Exception):
    pass


class Mount:
    """開いている 1 つのイメージファイル。"""

    def __init__(self, path):
        self.path = os.path.abspath(path)
        self.prepared = False          # 書き込み前の確認とバックアップが済んだか
        self.load()

    def load(self):
        self.disks = open_image(self.path)
        self.vols, self.errors = [], []      # vols: (ディスク番号, Volume) / errors: (ディスク番号, 表示名, 理由)
        for i, img in enumerate(self.disks):
            try:
                parts = find_partitions(img)
            except DiskError as e:
                self.errors.append((i, img.label or f"ディスク {i + 1}", str(e)))
                continue
            for p in parts:
                if not p.bpb:
                    self.errors.append((i, p.name or "区画", p.note))
                    continue
                try:
                    v = Volume(img, p)
                except DiskError as e:
                    self.errors.append((i, p.name or "区画", str(e)))
                    continue
                v.mount = self
                self.vols.append((i, v))

    @property
    def changed(self):
        return self.disks[0].changed_on_disk()

    def revision(self):
        """中身が変わると変わる値。"""
        try:
            return images._signature(self.path)
        except OSError:
            return None

    def close(self):
        for d in self.disks:
            d.close()


# --------------------------------------------------------------------------
# ファイル一覧
# --------------------------------------------------------------------------
class FileModel(QAbstractTableModel):
    HEAD = ("名前", "サイズ", "種類", "更新日時", "属性")

    def __init__(self, win):
        super().__init__(win)
        self.win, self.rows, self.key, self.desc = win, [], 0, False
        self.prov = QFileIconProvider()
        self.cache = {}

    def set_entries(self, entries):
        self.beginResetModel()
        self.rows = self._sorted(entries)
        self.endResetModel()

    def _sorted(self, rows):
        keys = (lambda e: e.name.lower(), lambda e: (e.size, e.name.lower()), lambda e: (self.kind(e), e.name.lower()),
                lambda e: (e.mtime or datetime.min, e.name.lower()), lambda e: (self.attrs(e), e.name.lower()))
        rows = sorted(rows, key=keys[self.key], reverse=self.desc)
        return [e for e in rows if e.is_dir] + [e for e in rows if not e.is_dir]

    def sort(self, col, order=Qt.SortOrder.AscendingOrder):
        self.key, self.desc = max(col, 0), order == Qt.SortOrder.DescendingOrder
        self.set_entries(self.rows)

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.HEAD)

    def headerData(self, s, o, role=Qt.ItemDataRole.DisplayRole):
        if o == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self.HEAD[s]

    @staticmethod
    def kind(e):
        if e.is_dir:
            return "フォルダー"
        ext = e.name.rpartition(".")[2].upper() if "." in e.name else ""
        return f"{ext} ファイル" if ext else "ファイル"

    @staticmethod
    def attrs(e):
        return "".join(c for b, c in ((1, "R"), (2, "H"), (4, "S"), (32, "A")) if e.attr & b)

    def icon(self, e):
        ext = "/" if e.is_dir else e.name.rpartition(".")[2].lower() if "." in e.name else ""
        if ext not in self.cache:
            t = QFileIconProvider.IconType
            ic = self.prov.icon(t.Folder if e.is_dir else t.File)
            # 実行形式は拡張子から引くと Windows 側の無関係なアイコンになりやすいので共通の絵にする
            if ext and ext not in ("/", "exe", "com", "bat", "sys", "lnk", "ico"):
                ic = self.prov.icon(QFileInfo("x." + ext)) or ic
            self.cache[ext] = ic
        return self.cache[ext]

    def data(self, i, role=Qt.ItemDataRole.DisplayRole):
        e, c = self.rows[i.row()], i.column()
        if role == Qt.ItemDataRole.DisplayRole:
            return (e.name, "" if e.is_dir else f"{e.size:,}", self.kind(e),
                    e.mtime.strftime("%Y/%m/%d %H:%M") if e.mtime else "", self.attrs(e))[c]
        if role == Qt.ItemDataRole.EditRole and c == 0:
            return e.short
        if role == Qt.ItemDataRole.DecorationRole and c == 0:
            return self.icon(e)
        if role == Qt.ItemDataRole.TextAlignmentRole and c == 1:
            return Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        if role == Qt.ItemDataRole.ForegroundRole and e.attr & 6:
            c = QApplication.palette().color(QPalette.ColorRole.Text)
            c.setAlpha(140)
            return c

    def flags(self, i):
        f = Qt.ItemFlag
        r = f.ItemIsEnabled | f.ItemIsSelectable | f.ItemIsDragEnabled | f.ItemIsDropEnabled
        return r | f.ItemIsEditable if i.column() == 0 else r

    def setData(self, i, value, role=Qt.ItemDataRole.EditRole):
        e = self.rows[i.row()]
        if value and value != e.short:
            QTimer.singleShot(0, lambda: self.win.rename_entry(e, value))   # 編集欄が閉じてから実行
        return False


class FileView(QTreeView):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.setRootIsDecorated(False)
        self.setUniformRowHeights(True)
        self.setAlternatingRowColors(True)
        self.setAllColumnsShowFocus(True)
        self.setSortingEnabled(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.EditKeyPressed)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(True)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)

    def startDrag(self, actions):
        self.win.start_drag(self, self.win.vol, self.win.path, self.win.selected())

    def _folder_at(self, pos):
        i = self.indexAt(pos)
        if i.isValid():
            e = self.model().rows[i.row()]
            if e.is_dir:
                return e
        return None

    def dragEnterEvent(self, ev):
        self.dragMoveEvent(ev)

    def dragMoveEvent(self, ev):
        if self.win.accept_drag(ev, self.win.vol):
            super().dragMoveEvent(ev)       # 自動スクロールとハイライトだけ借りる
            self.win.accept_drag(ev, self.win.vol)

    def dropEvent(self, ev):
        e = self._folder_at(ev.position().toPoint())
        self.win.handle_drop(ev, self.win.vol, self.win.path + ((e.name,) if e else ()))
        self.setState(QAbstractItemView.State.NoState)
        self.viewport().update()

    def keyPressEvent(self, ev):
        if ev.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.state() != QAbstractItemView.State.EditingState:
            self.win.open_selected()
        elif ev.key() == Qt.Key.Key_Backspace and osdep.MAC and ev.modifiers() & Qt.KeyboardModifier.ControlModifier:
            if self.state() != QAbstractItemView.State.EditingState:
                self.win.a_delete.trigger()     # Finder と同じ Command+Delete
        elif ev.key() == Qt.Key.Key_Backspace:
            self.win.go_up()
        else:
            super().keyPressEvent(ev)


class DiskTree(QTreeWidget):
    """左のツリー。クリックは離したときに確定し、ドラッグ中は右側の表示を変えない。"""

    def __init__(self, win):
        super().__init__()
        self.win = win
        self.pressing, self.dragged, self.before, self.hover = False, False, None, None
        self.setHeaderHidden(True)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setAutoScroll(True)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.opener = QTimer(self)
        self.opener.setSingleShot(True)
        self.opener.setInterval(700)
        self.opener.timeout.connect(self._open_hover)

    # ---- 引き出す ----
    def mousePressEvent(self, ev):
        if ev.button() == Qt.MouseButton.LeftButton:
            self.pressing, self.before = True, self.currentItem()
        self.dragged = False
        super().mousePressEvent(ev)

    def mouseMoveEvent(self, ev):
        if not (self.dragged and ev.buttons()):     # ドラッグの直後に残った動きで選択を変えない
            super().mouseMoveEvent(ev)

    def mouseReleaseEvent(self, ev):
        was, self.pressing = self.pressing, False
        if was and self.currentItem() is not self.before:
            self.win._tree_selected(self.currentItem(), None)
        self.before = None
        super().mouseReleaseEvent(ev)

    def startDrag(self, actions):
        it = self.currentItem()
        d = it.data(0, Qt.ItemDataRole.UserRole) if it else None
        try:
            if d and d[0]:
                self.win.drag_from_tree(self, *d)
        finally:
            self.pressing, self.dragged, self.before = False, True, None
            self.win._sync_tree()           # 選択を、右側に表示中の場所へ戻す

    # ---- 受け取る ----
    def _set_hover(self, it):
        if it is self.hover:
            return
        try:
            if self.hover:
                self.hover.setData(0, Qt.ItemDataRole.BackgroundRole, None)
        except RuntimeError:
            pass                            # ツリーが作り直されて項目が消えていた
        self.hover = it
        if it:
            c = QColor(self.palette().color(QPalette.ColorRole.Highlight))
            c.setAlpha(110)
            it.setBackground(0, c)
            self.opener.start()
        else:
            self.opener.stop()

    def _open_hover(self):
        try:
            if self.hover:
                self.hover.setExpanded(True)
        except RuntimeError:
            self.hover = None

    def _target(self, ev):
        it = self.itemAt(ev.position().toPoint())
        d = it.data(0, Qt.ItemDataRole.UserRole) if it else None
        return (it, d) if d and d[0] else (None, None)

    def dragEnterEvent(self, ev):
        self.dragMoveEvent(ev)

    def dragMoveEvent(self, ev):
        super().dragMoveEvent(ev)           # 端での自動スクロールだけ借りる
        it, t = self._target(ev)
        self._set_hover(it if self.win.accept_drag(ev, *(t if t else (None, None))) else None)

    def dragLeaveEvent(self, ev):
        self._set_hover(None)
        super().dragLeaveEvent(ev)

    def dropEvent(self, ev):
        _, t = self._target(ev)
        self._set_hover(None)
        self.win.handle_drop(ev, *(t if t else (None, ())))


# --------------------------------------------------------------------------
# プレビュー
# --------------------------------------------------------------------------
def looks_text(b):
    b = b[:8192].split(b"\x1a")[0]
    if not b:
        return False
    if sum(c < 32 and c not in (9, 10, 12, 13, 27) for c in b) > len(b) // 200:
        return False
    return b.decode("cp932", "replace").count("\ufffd") <= len(b) // 50


def hexdump(b):
    out = []
    for o in range(0, len(b), 16):
        r = b[o:o + 16]
        out.append(f"{o:06X}  {r[:8].hex(' ').upper():<23}  {r[8:].hex(' ').upper():<23}  "
                   + "".join(chr(c) if 32 <= c < 127 else "." for c in r))
    return "\n".join(out)


class Preview(QWidget):
    def __init__(self):
        super().__init__()
        self.head = QLabel()
        self.head.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.mode = QComboBox()
        self.mode.addItems(["自動", "テキスト (Shift_JIS)", "16 進"])
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.text.setFont(osdep.mono_font())
        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.addWidget(self.head)
        lay.addWidget(self.mode)
        lay.addWidget(self.text)
        self.bytes = b""
        self.mode.currentIndexChanged.connect(self.render_text)

    def show_data(self, title, data):
        self.head.setText(title)
        self.bytes = data
        self.render_text()

    def render_text(self):
        b, m = self.bytes, self.mode.currentIndex()
        if m == 1 or (m == 0 and looks_text(b)):
            t = b[:TEXT_LIMIT].split(b"\x1a")[0].decode("cp932", "replace").replace("\r\n", "\n").replace("\r", "\n")
            cut = len(b) > TEXT_LIMIT
        else:
            t, cut = hexdump(b[:65536]), len(b) > 65536
        self.text.setPlainText(t + ("\n\n… (以降は省略)" if cut else ""))


# --------------------------------------------------------------------------
# 新規ディスク
# --------------------------------------------------------------------------
class NewDiskDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("新しいフロッピーイメージ")
        self.media, self.kind, self.label = QComboBox(), QComboBox(), QLineEdit()
        self.media.addItems(fat.NEW_FD)
        for ext, name in images.FD_WRITE_KINDS.items():
            self.kind.addItem(name, ext)
        self.label.setPlaceholderText("省略可 (半角 11 文字まで)")
        self.label.setMaxLength(11)
        form = QFormLayout(self)
        form.addRow("メディア", self.media)
        form.addRow("形式", self.kind)
        form.addRow("ボリューム名", self.label)
        note = QLabel("MS-DOS 形式で初期化します。システムは入らないので、このディスクからは起動できません。")
        note.setWordWrap(True)
        form.addRow(note)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.button(QDialogButtonBox.StandardButton.Ok).setText("保存先を選んで作成...")
        bb.button(QDialogButtonBox.StandardButton.Cancel).setText("キャンセル")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        form.addRow(bb)

    def build(self):
        geo = fat.NEW_FD[self.media.currentText()]
        label = self.label.text().strip()
        return images.build_floppy(self.kind.currentData(), geo, format_floppy(geo, label), label)


# --------------------------------------------------------------------------
# 別の形式で保存
# --------------------------------------------------------------------------
class SaveAsDialog(QDialog):
    """保存する形式を選ぶ。このディスクを表せない形式は、理由を添えて選べなくする。"""

    def __init__(self, parent, img, name):
        super().__init__(parent)
        self.img = img
        self.setWindowTitle("別の形式で保存")
        lay = QVBoxLayout(self)
        c, h, s, ss = img.geometry
        info = QLabel(f"{name} ({img.kind}、{human(img.size)}、{c} シリンダ / {h} ヘッド / {s} セクタ / {ss} バイト)\n"
                      "中身はそのままで、入れ物の形式だけを変えた新しいファイルを作ります。元のファイルは変わりません。")
        info.setWordWrap(True)
        lay.addWidget(info)
        self.list = QTreeWidget()
        self.list.setHeaderLabels(["形式", "拡張子", "保存できない理由"])
        self.list.setRootIsDecorated(False)
        for kind, (title, exts) in images.save_kinds(img).items():
            why = images.save_problem(img, kind)
            ok = [e for e in exts if not images.save_problem(img, kind, e)]
            it = QTreeWidgetItem(self.list, [title, " ".join(e.upper() for e in ok or exts), why])
            it.setData(0, Qt.ItemDataRole.UserRole, (kind, ok))
            it.setToolTip(1, it.text(1))
            it.setToolTip(2, why)
            it.setDisabled(bool(why))
        self.list.setColumnWidth(0, 290)
        self.list.setColumnWidth(1, 160)
        lay.addWidget(self.list, 1)
        self.ext = QComboBox()
        self.reopen = QCheckBox("保存したあと、新しいファイルを開く")
        form = QFormLayout()
        form.addRow("拡張子", self.ext)
        form.addRow(self.reopen)
        lay.addLayout(form)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.ok = bb.button(QDialogButtonBox.StandardButton.Ok)
        self.ok.setText("保存先を選ぶ...")
        bb.button(QDialogButtonBox.StandardButton.Cancel).setText("キャンセル")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.list.currentItemChanged.connect(self._changed)
        self.list.itemDoubleClicked.connect(lambda it, _c: it.isDisabled() or self.accept())
        self._changed()
        items = [self.list.topLevelItem(i) for i in range(self.list.topLevelItemCount())]
        if first := next((it for it in items if not it.isDisabled()), None):
            self.list.setCurrentItem(first)
        self.resize(860, 460)

    def _changed(self, *_):
        it = self.list.currentItem()
        self.kind, exts = it.data(0, Qt.ItemDataRole.UserRole) if it else (None, [])
        self.ext.clear()
        for e in exts:
            self.ext.addItem("." + e, e)
        self.ext.setEnabled(len(exts) > 1)
        self.ok.setEnabled(bool(exts))


# --------------------------------------------------------------------------
# ディスク一覧 (開いたことのあるイメージ)
# --------------------------------------------------------------------------
class SortItem(QTreeWidgetItem):
    def __lt__(self, other):
        c = self.treeWidget().sortColumn()
        return self.text(c).casefold() < other.text(c).casefold()


class LibraryTable(QTreeWidget):
    activated_paths = pyqtSignal()
    remove_paths = pyqtSignal()

    def keyPressEvent(self, ev):
        if ev.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.activated_paths.emit()
        elif ev.key() == Qt.Key.Key_Delete or (osdep.MAC and ev.key() == Qt.Key.Key_Backspace):
            self.remove_paths.emit()
        else:
            super().keyPressEvent(ev)


class Library(QWidget):
    """一度開いたイメージを覚えておき、選ぶだけで開けるようにする。"""
    LIMIT = 300
    open_requested = pyqtSignal(list)
    checked = pyqtSignal(int, list)

    def __init__(self, cfg):
        super().__init__()
        self.cfg, self.missing, self.gen = cfg, set(), 0
        self.items = self._load()
        title = QLabel("ディスク一覧")
        f = title.font()
        f.setPointSize(f.pointSize() + 5)
        title.setFont(f)
        self.hint = QLabel("一度開いたディスクはここに残ります。ダブルクリックで開けます。\n"
                           "新しいディスクは、ここへドロップするか「開く」で選んでください。")
        self.search = QLineEdit()
        self.search.setPlaceholderText("名前やフォルダーで絞り込む")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        t = self.table = LibraryTable()
        t.setHeaderLabels(["名前", "形式", "フォルダー", "最後に開いた日時"])
        t.setRootIsDecorated(False)
        t.setUniformRowHeights(True)
        t.setAlternatingRowColors(True)
        t.setAllColumnsShowFocus(True)
        t.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        t.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        t.setSortingEnabled(True)
        t.sortByColumn(3, Qt.SortOrder.DescendingOrder)
        h = t.header()
        h.setStretchLastSection(False)
        h.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        for c, w in ((0, 210), (1, 120), (3, 140)):
            h.resizeSection(c, w)
        t.itemDoubleClicked.connect(lambda *_: self.open_selected())
        t.activated_paths.connect(self.open_selected)
        t.remove_paths.connect(self.remove_selected)
        t.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        t.customContextMenuRequested.connect(self._menu)
        self.search.returnPressed.connect(self._open_from_search)
        lay = QVBoxLayout(self)
        for x in (title, self.hint, self.search, t):
            lay.addWidget(x)
        self.checked.connect(self._mark_missing)
        self.fill()

    def _load(self):
        try:
            rows = json.loads(self.cfg.value("library", "") or "null")
            if isinstance(rows, list):
                return [{k: str(x.get(k, "")) for k in ("path", "kind", "last")}
                        for x in rows if isinstance(x, dict) and x.get("path")]
        except (ValueError, TypeError):
            pass
        old = self.cfg.value("recent", []) or []        # 1.0 の「最近使ったディスク」を引き継ぐ
        return [{"path": p, "kind": "", "last": ""} for p in ([old] if isinstance(old, str) else old)]

    def _save(self):
        self.cfg.setValue("library", json.dumps(self.items, ensure_ascii=False))

    def add(self, path, kind):
        key = osdep.path_key(path)
        self.items = [x for x in self.items if osdep.path_key(x["path"]) != key]
        self.items.insert(0, {"path": path, "kind": kind, "last": datetime.now().strftime("%Y/%m/%d %H:%M")})
        del self.items[self.LIMIT:]
        self._save()
        self.missing.discard(path)
        self.fill()

    def remove(self, paths):
        self.items = [x for x in self.items if x["path"] not in paths]
        self._save()
        self.fill()

    def fill(self):
        t = self.table
        keep = set(self.selected())
        t.setSortingEnabled(False)
        t.clear()
        for x in self.items:
            folder, name = os.path.split(x["path"])
            it = SortItem(t, [name, x["kind"], folder, x["last"]])
            it.setData(0, Qt.ItemDataRole.UserRole, x["path"])
            ext = os.path.splitext(name)[1].lower()[1:]
            it.setIcon(0, glyph(0xEDA2 if ext in images.HD_EXTS else 0xE74E))
            it.setSelected(x["path"] in keep)
        t.setSortingEnabled(True)
        self._paint_missing()
        self._filter()

    def _filter(self):
        words = self.search.text().casefold().split()
        for i in range(self.table.topLevelItemCount()):
            it = self.table.topLevelItem(i)
            p = it.data(0, Qt.ItemDataRole.UserRole).casefold()
            it.setHidden(not all(w in p for w in words))

    def check_files(self):
        """無くなったファイルを調べる。切断中のドライブで画面が止まらないよう別スレッドで行う。"""
        self.gen += 1
        gen, paths = self.gen, [x["path"] for x in self.items]

        def work():
            gone = [p for p in paths if not os.path.isfile(p)]
            try:
                self.checked.emit(gen, gone)
            except RuntimeError:
                pass                    # 調べている間に終了した
        threading.Thread(target=work, daemon=True).start()

    def _mark_missing(self, gen, gone):
        if gen == self.gen:
            self.missing = set(gone)
            self._paint_missing()

    def _paint_missing(self):
        pal = self.palette()
        for i in range(self.table.topLevelItemCount()):
            it = self.table.topLevelItem(i)
            p = it.data(0, Qt.ItemDataRole.UserRole)
            gone = p in self.missing
            for c in range(4):
                it.setForeground(c, pal.color(QPalette.ColorGroup.Disabled if gone else QPalette.ColorGroup.Active,
                                              QPalette.ColorRole.Text))
            it.setText(0, os.path.basename(p) + ("  (見つかりません)" if gone else ""))

    def selected(self):
        return [it.data(0, Qt.ItemDataRole.UserRole) for it in self.table.selectedItems() if not it.isHidden()]

    def _open_from_search(self):
        rows = [self.table.topLevelItem(i) for i in range(self.table.topLevelItemCount())]
        rows = [it for it in rows if not it.isHidden()]
        if len(rows) == 1:
            self.open_requested.emit([rows[0].data(0, Qt.ItemDataRole.UserRole)])
        elif rows:
            self.table.setCurrentItem(rows[0])
            self.table.setFocus()

    def open_selected(self):
        if p := self.selected():
            self.open_requested.emit(p)

    def remove_selected(self):
        if p := self.selected():
            self.remove(p)

    def reveal(self, path):
        osdep.reveal(path)

    def _menu(self, pos):
        sel = self.selected()
        if not sel:
            return
        m = QMenu(self)
        m.addAction("開く", self.open_selected)
        a = m.addAction(osdep.REVEAL_TEXT, lambda: self.reveal(sel[0]))
        a.setEnabled(len(sel) == 1 and sel[0] not in self.missing)
        m.addSeparator()
        m.addAction("一覧から外す (ファイルは消しません)", self.remove_selected)
        m.exec(self.table.viewport().mapToGlobal(pos))


class RepairDialog(QDialog):
    """診断結果を見せて、直し方と保存先を選んでもらう。"""

    def __init__(self, parent, path, diag, writable):
        super().__init__(parent)
        self.setWindowTitle("ディスクの修復")
        self.setMinimumWidth(520)
        self.fix = fix = diag.fixes[0]
        lay = QVBoxLayout(self)

        def text(t, bold=False):
            x = QLabel(t)
            x.setWordWrap(True)
            x.setTextFormat(Qt.TextFormat.PlainText)
            if bold:
                f = x.font()
                f.setBold(True)
                x.setFont(f)
            lay.addWidget(x)
        text(f"「{os.path.basename(path)}」は、このままでは開けません。", True)
        text(diag.reason)
        lay.addSpacing(8)
        text("直し方: " + fix.title, True)
        text(fix.detail)
        lay.addSpacing(8)
        self.copy = QRadioButton(f"修復したコピーを作って開く ({os.path.basename(repair.copy_name(path, fix))})")
        self.place = QRadioButton("元のファイルを直す" + ("" if fix.blank else " (先にバックアップを作ります)"))
        lay.addWidget(self.copy)
        lay.addWidget(self.place)
        ok = writable and not fix.ext
        self.place.setEnabled(ok)
        (self.place if fix.blank and ok else self.copy).setChecked(True)
        text("元のファイルを直す場合は、先にエミュレーターを終了してください。")
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.button(QDialogButtonBox.StandardButton.Ok).setText("初期化する" if fix.blank else "修復する")
        bb.button(QDialogButtonBox.StandardButton.Cancel).setText("何もしない")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)


class FoundItem(QTreeWidgetItem):
    """見た目ではなく値で並べ替える行。"""
    def __lt__(self, other):
        c = self.treeWidget().sortColumn()
        return self.keys[c] < other.keys[c]


class AddressBar(QLineEdit):
    """場所と検索する言葉の入力欄。クリックすると全体を選び、Esc で元の表示へ戻す。"""
    cancelled = pyqtSignal()

    def mousePressEvent(self, ev):
        self.entering = not self.hasFocus()
        super().mousePressEvent(ev)

    def focusInEvent(self, ev):
        self.entering = ev.reason() == Qt.FocusReason.MouseFocusReason
        super().focusInEvent(ev)

    def mouseReleaseEvent(self, ev):
        super().mouseReleaseEvent(ev)
        if getattr(self, "entering", False) and not self.hasSelectedText():
            self.selectAll()
        self.entering = False

    def keyPressEvent(self, ev):
        if ev.key() == Qt.Key.Key_Escape:
            self.cancelled.emit()
        else:
            super().keyPressEvent(ev)


class SearchPanel(QWidget):
    """検索結果。ファイル一覧と同じ場所に表示する。"""
    LIMIT = 5000

    def __init__(self, win):
        super().__init__()
        self.win, self.index, self.stamp, self.bad, self.shown = win, [], None, 0, None
        self.scope = QComboBox()
        self.scope.addItems(["このフォルダー以下", "このディスク全体", "開いているすべてのディスク"])
        self.scope.setCurrentIndex(win.cfg.value("findscope", 1, int))
        self.list = t = LibraryTable()
        t.setHeaderLabels(["名前", "場所", "サイズ", "更新日時", "ディスク"])
        t.setRootIsDecorated(False)
        t.setUniformRowHeights(True)
        t.setAlternatingRowColors(True)
        t.setAllColumnsShowFocus(True)
        t.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        for c, w in enumerate((150, 170, 80, 130)):
            t.setColumnWidth(c, w)
        t.setSortingEnabled(True)
        t.sortByColumn(1, Qt.SortOrder.AscendingOrder)
        t.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        t.customContextMenuRequested.connect(self._menu)
        self.info = QLabel()
        self.info.setTextFormat(Qt.TextFormat.PlainText)
        self.info.setWordWrap(True)
        self.b_go, self.b_out = QPushButton("場所を開く"), QPushButton(f"{osdep.OS_NAME} へ取り出す...")
        self.b_close = QPushButton("検索を閉じる")
        lay, bar = QVBoxLayout(self), QHBoxLayout()
        lay.setContentsMargins(4, 4, 4, 0)
        bar.addWidget(QLabel("範囲"))
        bar.addWidget(self.scope)
        bar.addStretch(1)
        for b in (self.b_go, self.b_out, self.b_close):
            bar.addWidget(b)
        lay.addWidget(self.info)
        lay.addLayout(bar)
        lay.addWidget(t, 1)
        self.scope.currentIndexChanged.connect(self._scope_changed)
        t.itemDoubleClicked.connect(lambda it, _: self.enter(it))
        t.activated_paths.connect(lambda: self.enter())
        t.itemSelectionChanged.connect(win.on_selection)
        self.b_go.clicked.connect(lambda: self.go())
        self.b_out.clicked.connect(self.export)
        self.b_close.clicked.connect(win.close_search)

    def keyPressEvent(self, ev):
        if ev.key() == Qt.Key.Key_Escape:
            self.win.close_search()
        else:
            super().keyPressEvent(ev)

    def _scope_changed(self, i):
        self.win.cfg.setValue("findscope", i)
        self.run()

    def _menu(self, pos):
        if self.list.selectedItems():
            m = QMenu(self)
            m.addAction(self.b_go.text(), self.go).setEnabled(self.b_go.isEnabled())
            m.addAction(self.b_out.text(), self.export)
            m.exec(self.list.viewport().mapToGlobal(pos))

    def focus_first(self):
        if self.list.topLevelItemCount():
            self.list.setFocus()
            if not self.list.selectedItems():
                self.list.setCurrentItem(self.list.topLevelItem(0))

    def _targets(self):
        w = self.win
        if self.scope.currentIndex() == 2:
            return [(v, ()) for m in w.mounts for _, v in m.vols]
        return [(w.vol, w.path if self.scope.currentIndex() == 0 else ())]

    def _load(self):
        """範囲の中の全項目を読んでおく。ディスクも範囲も変わっていなければ前のものを使う。"""
        ts = self._targets()
        stamp = [(v, p, v.mount.revision()) for v, p in ts]
        if stamp == self.stamp:
            return
        self.index, self.bad = [], 0
        for v, p in ts:
            try:
                top = self.win.resolve(v, p)
            except DiskError:
                self.bad += 1
                continue
            for path, e in search.walk(v, p, top):
                if e:
                    self.index.append((v, path, e))
                else:
                    self.bad += 1
        self.stamp = stamp

    def run(self):
        """今の言葉で探す。前と同じ結果になるときは、選択を保つためそのままにする。"""
        t, word = self.list, self.win.query
        match = search.matcher(word or "")
        if not match or not self.win.vol:
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            ok = self.win.guard(self._load)
        finally:
            QApplication.restoreOverrideCursor()
        if not ok:
            self.index, self.stamp, self.bad = [], None, 0
        elif self.shown == (word, self.stamp):
            return
        self.shown = word, self.stamp
        hits = [x for x in self.index if match(x[2].name, x[2].short)]
        t.blockSignals(True)
        t.setSortingEnabled(False)          # 1 行ごとに並べ替えない
        t.clear()
        rows = []
        for v, path, e in hits[:self.LIMIT]:
            place, disk = "\\" + "\\".join(path), self.win.disk_name(v)
            it = FoundItem([e.name, place, "" if e.is_dir else f"{e.size:,}",
                            e.mtime.strftime("%Y/%m/%d %H:%M") if e.mtime else "", disk])
            name = e.name.casefold()
            it.keys = ((name, place), (place.casefold(), name), (e.size if not e.is_dir else -1, name),
                       (e.mtime or datetime.min, name), (disk, place.casefold(), name))
            it.hit = v, path, e
            it.setIcon(0, self.win.model.icon(e))
            it.setTextAlignment(2, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            rows.append(it)
        t.addTopLevelItems(rows)
        t.setSortingEnabled(True)
        t.blockSignals(False)
        self.info.setText(f"「{word}」の検索結果　" + (f"{len(hits):,} 個見つかりました" if hits else "見つかりませんでした")
                          + (f" (先頭の {self.LIMIT:,} 個を表示)" if len(hits) > self.LIMIT else "")
                          + (f"　※ 壊れていて読めないフォルダーが {self.bad} 個あります" if self.bad else ""))
        self.win.on_selection()

    def selected(self):
        return [it.hit for it in self.list.selectedItems()]

    def update_buttons(self):
        n = len(self.list.selectedItems())
        self.b_go.setEnabled(n == 1)
        self.b_out.setEnabled(n > 0)

    def _current(self, hits):
        """検索した後にディスクが変わっていないか確かめ、変わっていれば探し直す。"""
        if hits and self.stamp and all(any(v is x for m in self.win.mounts for _, x in m.vols)
                                       and v.mount.revision() == r for v, _, r in self.stamp):
            return True
        self.run()
        self.win.flash("ディスクの内容が変わったため、検索し直しました")
        return False

    def enter(self, it=None):
        """フォルダーは中を開き、ファイルは入っている場所を開く。"""
        sel = [it] if it else self.list.selectedItems()
        if len(sel) == 1 and sel[0].hit[2].is_dir:
            v, path, e = sel[0].hit
            if self._current(sel):
                self.win.navigate(v, path + (e.name,))
                self.win.view.setFocus()
        else:
            self.go(it)

    def go(self, it=None):
        sel = [it] if it else self.list.selectedItems()
        if len(sel) != 1:
            return
        v, path, e = sel[0].hit
        if not self._current(sel):
            return
        self.win.navigate(v, path)
        self.win.select_names([e.name])
        self.win.view.setFocus()

    def export(self):
        sel = self.selected()
        if not sel or not self._current(sel):
            return
        # 選んだフォルダーの中身も選ばれていたら、二重に取り出さない
        dirs = [(v, path + (e.name,)) for v, path, e in sel if e.is_dir]
        sel = [(v, p, e) for v, p, e in sel if not any(v is x and p[:len(d)] == d for x, d in dirs)]
        w = self.win
        d = QFileDialog.getExistingDirectory(self, "取り出し先のフォルダーを選ぶ", w.cfg.value("expdir", ""))
        if d:
            w.cfg.setValue("expdir", d)
            self.export_to(sel, d)

    def export_to(self, sel, d):
        w = self.win

        def work():
            dlg, step = w.progress("取り出しています", sum(w._total(v, [e]) for v, _, e in sel))
            try:
                made = {osdep.path_key(os.path.join(d, n)) for n in os.listdir(d)}   # 既にある名前には番号を付ける
                for v, _, e in sel:
                    w.extract(v, [e], d, step, made)
            finally:
                dlg.close()
                dlg.deleteLater()
        if w.guard(work):
            w.flash(f"{len(sel)} 個の項目を {d} へ取り出しました")


class ArchiveDialog(QDialog):
    """書庫の中身の一覧と、解凍先の選択。"""

    def __init__(self, parent, name, arc, writable, folder=True):
        super().__init__(parent)
        self.setWindowTitle(f"{name} の中身")
        self.resize(720, 460)
        self.arc, self.act = arc, None
        self.list = t = QTreeWidget()
        t.setHeaderLabels(["名前", "サイズ", "圧縮後", "方式", "更新日時", "備考"])
        t.setRootIsDecorated(False)
        t.setUniformRowHeights(True)
        t.setAlternatingRowColors(True)
        t.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        for m in arc.members:
            it = QTreeWidgetItem([m.name + ("\\" if m.is_dir else ""), "" if m.is_dir else f"{m.size:,}",
                                  "" if m.is_dir else f"{m.packed:,}", m.method_name,
                                  m.mtime.strftime("%Y/%m/%d %H:%M") if m.mtime else "",
                                  m.problem.splitlines()[0] if m.problem else ""])
            for c in (1, 2):
                it.setTextAlignment(c, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            it.setData(0, Qt.ItemDataRole.UserRole, m)
            t.addTopLevelItem(it)
        t.setColumnWidth(0, 260)
        for c in range(1, 5):
            t.resizeColumnToContents(c)
        files = [m for m in arc.members if not m.is_dir]
        head = QLabel(f"{arc.kind}{' (自己解凍形式)' if arc.sfx else ''}　{len(files)} 個のファイル　"
                      f"解凍後 {human(sum(m.size for m in files))}")
        note = QLabel("一覧で選ぶと、その項目だけを解凍します。何も選ばなければ全部です。"
                      + ("" if writable else "\nこのディスクには書き込めないので、ディスクの中へは解凍できません。"))
        lay = QVBoxLayout(self)
        self.folder = QCheckBox("書庫名のサブフォルダーを作る")
        self.folder.setChecked(folder)
        for x in (head, t, note, self.folder):
            lay.addWidget(x)
        bb = QDialogButtonBox()
        self.buttons = {}
        for act, text in (("disk", "ディスクの中へ解凍"), ("pc", f"{osdep.OS_NAME} へ解凍...")):
            b = self.buttons[act] = bb.addButton(text, QDialogButtonBox.ButtonRole.ActionRole)
            b.clicked.connect(lambda _, a=act: self.choose(a))
            b.setEnabled(bool(arc.members) and (writable or act == "pc"))
        bb.addButton("閉じる", QDialogButtonBox.ButtonRole.RejectRole)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def choose(self, act):
        self.act = act
        self.accept()

    def members(self):
        """選んだ項目。フォルダーを選んだら、その中身も含める。"""
        sel = [it.data(0, Qt.ItemDataRole.UserRole) for it in self.list.selectedItems()]
        if not sel:
            return self.arc.members
        dirs = [m.path for m in sel if m.is_dir]
        return [m for m in self.arc.members if m in sel or any(m.path[:len(d)] == d for d in dirs)]


# --------------------------------------------------------------------------
# メインウィンドウ
# --------------------------------------------------------------------------
class MainWindow(QMainWindow):
    def __init__(self, settings=None):
        super().__init__()
        self.cfg = settings or QSettings(APP, APP)
        self.mounts: list[Mount] = []
        self.vol: Volume | None = None
        self.path: tuple[str, ...] = ()
        self.hist, self.hpos, self.busy = [], -1, False
        self.lib_on = True               # ディスク一覧を表示しているか
        self.query = None                # 検索結果を表示しているとき、その言葉
        self.clip = None                 # (Volume, パス, 短い名前の一覧, 切り取りか, 目印)
        self.tmp = tempfile.mkdtemp(prefix="disk98-")
        self.setWindowIcon(QIcon(resource("Disk98.ico")))
        self.setAcceptDrops(True)
        self._build_ui()
        self._build_actions()
        self.show_library(True)

    # ---- 画面 ----
    def _build_ui(self):
        self.tree = DiskTree(self)
        self.tree.currentItemChanged.connect(self._tree_selected)
        self.tree.itemExpanded.connect(self._tree_expanded)
        self.tree.customContextMenuRequested.connect(self._tree_menu)
        self.model = FileModel(self)
        self.view = FileView(self)
        self.view.setModel(self.model)
        self.view.sortByColumn(0, Qt.SortOrder.AscendingOrder)
        h = self.view.header()
        h.setStretchLastSection(False)
        h.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for c, w in ((1, 100), (2, 110), (3, 140), (4, 60)):
            h.resizeSection(c, w)
        self.view.doubleClicked.connect(lambda i: self.open_selected())
        self.view.customContextMenuRequested.connect(self._view_menu)
        self.view.selectionModel().selectionChanged.connect(lambda *_: self.on_selection())
        self.library = Library(self.cfg)
        self.library.open_requested.connect(self.open_library)
        self.tree.itemClicked.connect(self._tree_clicked)
        self.stack = QStackedWidget()
        self.stack.addWidget(self.library)
        self.stack.addWidget(self.view)
        self.found = SearchPanel(self)
        self.stack.addWidget(self.found)
        self.preview = Preview()
        self.split = QSplitter()
        for w in (self.tree, self.stack, self.preview):
            self.split.addWidget(w)
        self.split.setStretchFactor(1, 1)
        self.split.setSizes([240, 620, 340])
        self.setCentralWidget(self.split)
        self.info, self.gauge, self.space = QLabel(), QProgressBar(), QLabel()
        self.gauge.setFixedSize(110, 12)
        self.gauge.setTextVisible(False)
        self.statusBar().addWidget(self.info, 1)
        self.statusBar().addPermanentWidget(self.space)
        self.statusBar().addPermanentWidget(self.gauge)
        self.resize(1160, 700)

    def _act(self, text, slot, code=0, key=None, tip=None):
        a = QAction(text, self)
        a.triggered.connect(lambda *_: slot())
        a.glyph = code
        if key:
            a.setShortcuts([QKeySequence(k) for k in osdep.keys(key)])
        fmt = QKeySequence.SequenceFormat.NativeText if osdep.MAC else QKeySequence.SequenceFormat.PortableText
        a.setToolTip((tip or text.replace("...", "")) + (f" ({a.shortcut().toString(fmt)})" if key else ""))
        return a

    def _build_actions(self):
        A = self._act
        self.a_new = A("新規ディスク...", self.new_disk, 0xE710, "Ctrl+N")
        self.a_open = A("開く...", self.open_dialog, 0xE8E5, "Ctrl+O")
        self.a_lib = A("ディスク一覧", self.toggle_library, 0xE8F1, "Ctrl+L", "開いたことのあるディスクの一覧")
        self.a_lib.setCheckable(True)
        self.a_conv = A("別の形式で保存...", self.convert, 0xE792, "Ctrl+Shift+S")
        self.a_close = A("このディスクを閉じる", self.close_current, 0xE8BB, "Ctrl+W")
        self.a_back = A("戻る", lambda: self.go_hist(-1), 0xE72B, "Alt+Left")
        self.a_fwd = A("進む", lambda: self.go_hist(1), 0xE72A, "Alt+Right")
        self.a_up = A("上へ", self.go_up, 0xE74A, "Alt+Up")
        self.a_find = A("検索", self.find_files, 0xE721, "Ctrl+F", "アドレスバーに *.LZH のような言葉を入れてファイルを探す")
        self.a_reload = A("最新の状態に更新", self.reload_current, 0xE72C, "F5")
        self.a_import = A("取り込む...", self.import_dialog, 0xE8B5, "Ctrl+I", f"{osdep.OS_NAME} のファイルをディスクへ入れる")
        self.a_importd = A("フォルダーを取り込む...", self.import_folder, 0xE8B7)
        self.a_export = A("取り出す...", self.export_dialog, 0xEDE1, "Ctrl+E", f"選んだ項目 (無ければ全部) を {osdep.OS_NAME} へ取り出す")
        self.a_arc = A("書庫の中身を見る...", self.show_archive, 0xE7B8, None, "LZH / ZIP などの中身を見て、解凍する")
        self.a_unpack = A("ここに解凍 (サブフォルダーなし)", lambda: self.unpack(False, False))
        self.a_unpackf = A("ここに解凍 (サブフォルダーあり)", lambda: self.unpack(False, True))
        self.a_unpackp = A(f"{osdep.OS_NAME} へ解凍 (サブフォルダーなし)...", lambda: self.unpack(True, False))
        self.a_unpackpf = A(f"{osdep.OS_NAME} へ解凍 (サブフォルダーあり)...", lambda: self.unpack(True, True))
        self.a_mkdir = A("新しいフォルダー", self.new_folder, 0xE8F4, "Ctrl+Shift+N")
        self.a_rename = A("名前の変更", self.start_rename, 0xE8AC, "F2")
        self.a_delete = A("削除", self.delete_selected, 0xE74D, "Delete")
        self.a_cut = A("切り取り", lambda: self.copy_selected(True), 0xE8C6, "Ctrl+X")
        self.a_copy = A("コピー", lambda: self.copy_selected(False), 0xE8C8, "Ctrl+C")
        self.a_paste = A("貼り付け", self.paste, 0xE77F, "Ctrl+V")
        self.a_all = A("すべて選択", lambda: (self.view if self.query is None else self.found.list).selectAll(), 0, "Ctrl+A")
        self.a_check = A("ディスクを検査", self.check_disk, 0xE9D9)
        self.a_repair = A("開けないディスクを修復...", self.repair_current, 0xE90F)
        self.a_unprotect = A("ライトプロテクトを解除", self.unprotect, 0xE785)
        self.a_prev = A("プレビュー", self.toggle_preview, 0xE8A1, "Ctrl+P")
        self.a_prev.setCheckable(True)
        self.a_backup = A("書き込む前に自動でバックアップ", self.toggle_backup)
        self.a_backup.setCheckable(True)
        self.a_backup.setChecked(self.cfg.value("backup", True, bool))
        a_quit = A("終了", self.close)
        a_about = A("Disk98 について", self.about)
        if osdep.MAC:                    # どちらも Disk98 メニューへ移る
            a_quit.setText("Disk98 を終了")
            a_quit.setShortcut(QKeySequence("Ctrl+Q"))
            a_quit.setMenuRole(QAction.MenuRole.QuitRole)
            a_about.setMenuRole(QAction.MenuRole.AboutRole)
        self.a_attr = []
        self.m_attr = QMenu("属性", self)
        for bit, name in ((1, "読み取り専用 (R)"), (2, "隠し (H)"), (4, "システム (S)"), (32, "アーカイブ (A)")):
            a = QAction(name, self)
            a.setCheckable(True)
            a.triggered.connect(lambda on, b=bit: self.set_attr(b, on))
            self.m_attr.addAction(a)
            self.a_attr.append((bit, a))
        self.m_recent = QMenu("最近使ったディスク", self)
        self.m_recent.aboutToShow.connect(self._fill_recent)
        mb = self.menuBar()
        for title, items in (
                ("ファイル(&F)", (self.a_new, self.a_open, self.a_lib, self.m_recent, None, self.a_conv, self.a_close, None, a_quit)),
                ("書庫(&A)", (self.a_arc, None, self.a_unpack, self.a_unpackf, None, self.a_unpackp, self.a_unpackpf)),
                ("編集(&E)", (self.a_import, self.a_importd, self.a_export, None, self.a_cut, self.a_copy, self.a_paste,
                            self.a_all, None, self.a_find, None, self.a_mkdir, self.a_rename, self.a_delete, self.m_attr)),
                ("表示(&V)", (self.a_back, self.a_fwd, self.a_up, self.a_reload, None, self.a_prev)),
                ("ツール(&T)", (self.a_check, self.a_repair, self.a_unprotect, None, self.a_backup)),
                ("ヘルプ(&H)", (a_about,))):
            m = mb.addMenu(osdep.menu_title(title))
            for x in items:
                m.addSeparator() if x is None else m.addMenu(x) if isinstance(x, QMenu) else m.addAction(x)
        tb = QToolBar("ツールバー")
        tb.setObjectName("main")
        tb.setMovable(False)
        tb.setIconSize(QSize(18, 18))
        self.addToolBar(tb)
        tb.addActions([self.a_back, self.a_fwd, self.a_up])
        self.addr = AddressBar()
        self.addr.setMinimumWidth(160)
        self.addr.setPlaceholderText("検索 (*.LZH など) か、\\ で始まる場所")
        self.addr.setToolTip("言葉を入れて Enter で検索。\\GAMES のように \\ で始めると、そのフォルダーを開く")
        self.addr.cancelled.connect(self._addr_cancel)
        self.addr.returnPressed.connect(self._addr_go)
        tb.addWidget(self.addr)
        tb.addActions([self.a_reload, self.a_find])
        tb.addSeparator()
        for a in (self.a_lib, self.a_open, self.a_new):
            tb.addAction(a)
        tb.addSeparator()
        for a in (self.a_import, self.a_export, self.a_mkdir, self.a_rename, self.a_delete):
            tb.addAction(a)
        tb.addSeparator()
        tb.addAction(self.a_prev)
        for a in (self.a_lib, self.a_open, self.a_import, self.a_export):
            tb.widgetForAction(a).setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            a.setIconText(a.text().replace("...", ""))
        on = self.cfg.value("preview", True, bool)
        self.a_prev.setChecked(on)
        self._paint_icons()
        if g := self.cfg.value("geometry"):
            self.restoreGeometry(g)
        if s := self.cfg.value("split"):
            self.split.restoreState(s)

    def _paint_icons(self):
        for a in self.findChildren(QAction):
            if getattr(a, "glyph", 0):
                a.setIcon(glyph(a.glyph))
                a.setIconVisibleInMenu(True)

    def changeEvent(self, ev):
        super().changeEvent(ev)
        if ev.type() == QEvent.Type.PaletteChange and hasattr(self, "a_prev"):
            self._paint_icons()
            self.library.fill()
            self._rebuild_tree()
        elif ev.type() == QEvent.Type.ActivationChange and self.isActiveWindow():
            QTimer.singleShot(0, self.detect_changes)

    def update_state(self):
        # 一覧の表示中は、隠れているファイル一覧に対する操作をすべて無効にする
        lib = self.lib_on or not self.vol
        found = not lib and self.query is not None
        v, sel = (None, []) if lib else (self.vol, [] if found else self.selected())
        self.a_lib.setChecked(lib)
        self.a_lib.setEnabled(bool(self.vol))
        writable = bool(v) and not found and not v.img.readonly_reason
        self.stack.setCurrentIndex(2 if found else 1 if v else 0)
        self.found.update_buttons()
        for a in (self.a_reload, self.a_export, self.a_check, self.a_all, self.a_conv):
            a.setEnabled(bool(v))
        if found:
            self.a_export.setEnabled(bool(self.found.selected()))
        self.a_find.setEnabled(bool(self.vol))
        self.addr.setEnabled(bool(self.vol))
        cur = None if lib else self._current_mount()
        self.a_close.setEnabled(bool(cur))
        self.a_conv.setEnabled(bool(cur))
        self.a_repair.setEnabled(bool(cur and cur.errors))
        for a in (self.a_import, self.a_importd, self.a_mkdir, self.a_paste):
            a.setEnabled(writable)
        for a in (self.a_delete, self.a_cut):
            a.setEnabled(writable and bool(sel))
        self.a_rename.setEnabled(writable and len(sel) == 1)
        arc = any(self.is_archive(e, True) for e in sel)
        self.a_arc.setEnabled(arc and len(sel) == 1)
        for a in (self.a_unpackp, self.a_unpackpf):
            a.setEnabled(arc)
        for a in (self.a_unpack, self.a_unpackf):
            a.setEnabled(arc and writable)
        self.m_attr.setEnabled(writable and bool(sel))
        self.a_copy.setEnabled(bool(sel))
        self.a_back.setEnabled(not lib and self.hpos > 0)
        self.a_fwd.setEnabled(not lib and self.hpos + 1 < len(self.hist))
        self.a_up.setEnabled(bool(v and self.path and not found))
        self.a_unprotect.setEnabled(bool(v) and hasattr(v.img, "protect"))
        self.space.setVisible(bool(v))
        self.gauge.setVisible(bool(v))
        for bit, a in self.a_attr:
            a.setChecked(bool(sel) and all(e.attr & bit for e in sel))
        if not v:
            self.info.setText("")
            self.addr.setText("")
            self.setWindowTitle(APP)
            return
        if found:
            sel = [e for _, _, e in self.found.selected()]
        n = self.found.list.topLevelItemCount() if found else len(self.model.rows)
        t = f"{n} 個の項目"
        if sel:
            t += f"　{len(sel)} 個を選択"
            if any(not e.is_dir for e in sel):
                t += f" ({human(sum(e.size for e in sel if not e.is_dir))})"
        if v.img.readonly_reason:
            t += "　🔒 " + v.img.readonly_reason
        self.info.setText(t)
        used = v.total_bytes - v.free_bytes
        self.space.setText(f"{v.img.kind} / FAT{v.bits}　空き {human(v.free_bytes)} / {human(v.total_bytes)}")
        self.gauge.setMaximum(1000)
        self.gauge.setValue(used * 1000 // max(1, v.total_bytes))
        self.addr.setText(self._addr_text())
        self.setWindowTitle(f"{os.path.basename(v.mount.path)} - {APP}")

    # ---- エラー処理 ----
    def guard(self, fn, *args):
        """失敗を画面に出す。成功なら True。"""
        try:
            self.busy = True
            fn(*args)
            return True
        except Cancelled:
            self.flash("中止しました (ディスクは変更していません)")
        except DiskError as e:
            self.error(str(e))
        except PermissionError as e:
            self.error(f"アクセスできません。エミュレーターなど他のソフトで使用中か、書き込みが許可されていない場所です。\n\n{e}")
        except (OSError, MemoryError) as e:
            self.error(f"処理できませんでした。\n\n{e}")
        finally:
            self.busy = False
        return False

    def error(self, text):
        QMessageBox.warning(self, APP, text)

    def ask(self, text, yes="はい", no="キャンセル", danger=False):
        """danger なら、Enter で進んでしまわないよう「やめる」側を既定にする。"""
        m = QMessageBox(QMessageBox.Icon.Question, APP, text, parent=self)
        y = m.addButton(yes, QMessageBox.ButtonRole.AcceptRole)
        n = m.addButton(no, QMessageBox.ButtonRole.RejectRole)
        m.setEscapeButton(n)
        m.setDefaultButton(n if danger else y)
        m.exec()
        return m.clickedButton() is y

    def flash(self, text):
        self.statusBar().showMessage(text, 6000)

    def progress(self, title, total):
        d = QProgressDialog(title, "中止", 0, 1000, self)
        d.setWindowTitle(APP)
        d.setWindowModality(Qt.WindowModality.WindowModal)
        d.setMinimumDuration(500)
        done = 0

        def step(n, name=None):
            nonlocal done
            done += n
            if name:
                d.setLabelText(f"{title}\n{name}")
            d.setValue(min(999, done * 1000 // max(1, total)))
            if d.wasCanceled():
                raise Cancelled
        return d, step

    # ---- ディスクを開く・閉じる ----
    def open_dialog(self):
        pats = " ".join("*." + e for e in images.ALL_EXTS + (tuple(e.upper() for e in images.ALL_EXTS) if osdep.MAC else ()))
        fs, _ = QFileDialog.getOpenFileNames(self, "ディスクイメージを開く", self.cfg.value("dir", ""),
                                             f"ディスクイメージ ({pats});;すべてのファイル (*)")
        self.open_paths(fs)

    def open_paths(self, paths):
        for p in paths:
            p = os.path.abspath(p)
            old = next((m for m in self.mounts if osdep.path_key(m.path) == osdep.path_key(p)), None)
            if old:
                self._show_mount(old)
                continue
            box = []

            def load():
                try:
                    box.append(Mount(p))
                except DiskError:
                    pass                    # 理由は修復の診断で調べて見せる
            if not self.guard(load):
                continue
            if not box or not box[0].vols:
                for m in box:
                    m.close()
                self.repair_disk(p)
                continue
            m = box[0]
            self.mounts.append(m)
            self.cfg.setValue("dir", os.path.dirname(p))
            self.library.add(p, m.disks[0].kind)
            self._rebuild_tree()
            self._show_mount(m)

    def repair_disk(self, p):
        """開けないイメージを調べ、直せるものは確認のうえで直して開く。"""
        box = []

        def look():
            sig = images._signature(p)
            dlg, step = self.progress("ディスクを調べています", 1000)
            last = [0]

            def cb(pos, size):
                now = pos * 1000 // max(1, size)
                step(max(0, now - last[0]))
                last[0] = max(last[0], now)
            try:
                box.append((repair.diagnose(p, cb), sig))
            finally:
                dlg.close()
                dlg.deleteLater()
        if not self.guard(look):
            return
        diag, sig = box[0]
        name = os.path.basename(p)
        if not diag:
            self.error(f"{name}\n\n修復が必要な問題は見つかりませんでした。")
            return
        if not diag.fixes:
            self.error(f"{name}\n\n{diag.reason}")
            return
        in_place = self.choose_repair(p, diag)
        if in_place is None:
            return
        out = []
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            ok = self.guard(lambda: out.extend(repair.apply_fix(p, diag.fixes[0], in_place, sig)))
        finally:
            QApplication.restoreOverrideCursor()
        if ok:
            old = next((m for m in self.mounts if osdep.path_key(m.path) == osdep.path_key(out[0])), None)
            if old:
                self._remount(old)
            self.open_paths([out[0]])
            done = "初期化しました" if diag.fixes[0].blank else "修復しました"
            self.flash(f"{os.path.basename(out[0])} を{done}"
                       + (f" (元の内容: {os.path.basename(out[1])})" if out[1] else ""))

    def choose_repair(self, p, diag):
        """元を直すなら True、コピーなら False、やめるなら None。"""
        d = RepairDialog(self, p, diag, os.access(p, os.W_OK))
        return d.place.isChecked() if d.exec() == QDialog.DialogCode.Accepted else None

    def repair_current(self):
        """複数枚入りのイメージなどで、一部のディスクだけ開けないとき。"""
        m = self._current_mount()
        if m:
            self.repair_disk(m.path)

    def _show_mount(self, m):
        if m.vols:
            self.navigate(m.vols[0][1], ())

    def _recent(self):
        return [x["path"] for x in self.library.items[:12]]

    def open_library(self, paths):
        """一覧から開く。無くなっているファイルは、一覧から外すかを尋ねる。"""
        gone = [p for p in paths if not os.path.isfile(p)]
        if gone and self.ask("次のファイルが見つかりません。移動・削除されたか、ドライブがつながっていません。\n\n"
                             + "\n".join(gone[:10]) + ("\n…" if len(gone) > 10 else "") + "\n\n一覧から外しますか?",
                             "一覧から外す", "残しておく"):
            self.library.remove(gone)
        self.open_paths([p for p in paths if p not in gone])

    def toggle_library(self):
        self.show_library(not self.lib_on)

    def show_library(self, on):
        self.lib_on = on
        if on:
            self.library.check_files()
            self.library.table.setFocus()
        self.on_selection()

    def _tree_clicked(self, it, _col):
        """選択済みの項目をクリックしたときも、一覧からファイル表示へ戻る。"""
        d = it.data(0, Qt.ItemDataRole.UserRole)
        if (self.lib_on or self.query is not None) and d and d[0]:
            self.navigate(*d)

    def _fill_recent(self):
        self.m_recent.clear()
        for p in self._recent():
            self.m_recent.addAction(p, lambda p=p: self.open_library([p]))
        if not self.m_recent.actions():
            self.m_recent.addAction("(なし)").setEnabled(False)

    def _current_mount(self):
        it = self.tree.currentItem()
        while it and it.parent():
            it = it.parent()
        i = self.tree.indexOfTopLevelItem(it) if it else -1
        return self.mounts[i] if 0 <= i < len(self.mounts) else None

    def close_current(self):
        m = self._current_mount()
        if m:
            self._unmount(m)

    def _unmount(self, m):
        self.mounts.remove(m)
        m.close()
        if self.clip and self.clip[0].mount is m:
            self.clip = None
        self.hist = [h for h in self.hist if h[0].mount is not m]
        self.hpos = len(self.hist) - 1
        if self.vol and self.vol.mount is m:
            self.vol, self.path, self.query = None, (), None
            self.model.set_entries([])
            self.preview.show_data("", b"")
        self._rebuild_tree()
        if not self.vol and self.mounts:
            self._show_mount(self.mounts[-1])
        elif not self.vol:
            self.show_library(True)
        elif self.query is not None:
            self.found.run()                # 閉じたディスクの結果を消す
        self.update_state()

    def _remount(self, m):
        """ファイルから読み直し、見ていた場所を保つ。読み直せたら True。"""
        idx = [v for _, v in m.vols]
        cur = idx.index(self.vol) if self.vol in idx else -1
        path = self.path
        m.close()
        try:
            m.load()
        except PermissionError:         # エミュレーターが使用中。閉じずに、終わってから読み直す
            self.flash(f"{os.path.basename(m.path)} は他のソフトで使用中のため、まだ読み直していません")
            return False
        except (DiskError, OSError) as e:
            self._unmount(m)
            self.error(f"{os.path.basename(m.path)} を読み直せなかったため閉じました。\n\n{e}")
            return False
        new = [v for _, v in m.vols]
        self.hist = [(new[idx.index(h[0])], *h[1:]) if h[0] in idx and idx.index(h[0]) < len(new) else h for h in self.hist]
        self.hist = [h for h in self.hist if h[0] not in idx]
        self.hpos = min(self.hpos, len(self.hist) - 1)
        if self.clip and self.clip[0] in idx:
            self.clip = None
        if cur >= 0:
            self.vol = new[cur] if cur < len(new) else None
            self.path = path if self.vol else ()
            self.query = self.query if self.vol else None
        self._rebuild_tree()
        self.refresh()
        return True

    def reload_current(self):
        m = self._current_mount()
        if m:
            m.prepared = False
            self._remount(m)

    def detect_changes(self):
        if self.busy or QApplication.activeModalWidget():
            return
        for m in list(self.mounts):
            if m.changed:
                name = os.path.basename(m.path)
                m.prepared = False
                if self._remount(m):
                    self.flash(f"{name} が他のソフトで更新されたため読み直しました")

    # ---- ツリー ----
    def _node(self, parent, text, icon, data):
        it = QTreeWidgetItem(parent, [text])
        it.setIcon(0, icon)
        it.setData(0, Qt.ItemDataRole.UserRole, data)
        return it

    def _rebuild_tree(self):
        opened = set()

        def remember(it):
            d = it.data(0, Qt.ItemDataRole.UserRole)
            if it.isExpanded() and d:
                opened.add((id(d[0]), d[1]) if d[0] else d[1])
            for i in range(it.childCount()):
                remember(it.child(i))
        for i in range(self.tree.topLevelItemCount()):
            remember(self.tree.topLevelItem(i))
        self.tree.blockSignals(True)
        self.tree.clear()
        for m in self.mounts:
            fd = m.disks[0].is_floppy
            icon = glyph(0xE74E if fd else 0xEDA2)
            name = os.path.basename(m.path)
            single = len(m.vols) == 1 and not m.errors
            if single:
                top = self._node(self.tree, name, icon, (m.vols[0][1], ()))
                self._fill_dirs(top, m.vols[0][1], (), opened)
            else:
                top = self._node(self.tree, name, icon, (None, m.path))
                letters = [(i, v, v.part.name or v.label() or (f"ディスク {i + 1}" if fd else f"区画 {k + 1}"))
                           for k, (i, v) in enumerate(m.vols)]
                for _, v, text in letters:
                    it = self._node(top, text, icon, (v, ()))
                    self._fill_dirs(it, v, (), opened)
                    it.setExpanded((id(v), ()) in opened)
                for _, text, why in m.errors:
                    it = self._node(top, f"{text} (表示できません)", glyph(0xE783), (None, why))
                    it.setForeground(0, self.palette().color(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text))
            top.setExpanded(True)
        self.tree.blockSignals(False)
        self._sync_tree()

    def _fill_dirs(self, item, v, path, opened=frozenset()):
        item.takeChildren()
        try:
            subs = [e for e in v.list(self.resolve(v, path)) if e.is_dir]
        except DiskError:
            return
        for e in sorted(subs, key=lambda e: e.name.lower()):
            p = path + (e.name,)
            it = self._node(item, e.name, self.model.icon(e), (v, p))
            if (id(v), p) in opened:
                self._fill_dirs(it, v, p, opened)
                it.setExpanded(True)
            else:
                it.setChildIndicatorPolicy(QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator)

    def _tree_expanded(self, it):
        d = it.data(0, Qt.ItemDataRole.UserRole)
        if d and d[0] and not it.childCount():
            self._fill_dirs(it, *d)
            if not it.childCount():
                it.setChildIndicatorPolicy(QTreeWidgetItem.ChildIndicatorPolicy.DontShowIndicator)

    def _tree_selected(self, it, _old):
        if self.tree.pressing:
            return                          # 離したときに確定する (ドラッグかもしれない)
        d = it.data(0, Qt.ItemDataRole.UserRole) if it else None
        if d and d[0]:
            self.navigate(*d)
        elif d and it.parent():
            self.flash(d[1].replace("\n", " "))        # 表示できないディスク・区画の理由
            self.update_state()
        else:
            self.update_state()

    def _find_item(self, v, path):
        def go(it):
            d = it.data(0, Qt.ItemDataRole.UserRole)
            if d and d[0] is v:
                if d[1] == path:
                    return it
                if path[:len(d[1])] != d[1]:
                    return None
                if not it.childCount():
                    self._fill_dirs(it, v, d[1])
            for i in range(it.childCount()):
                r = go(it.child(i))
                if r:
                    return r
        for i in range(self.tree.topLevelItemCount()):
            r = go(self.tree.topLevelItem(i))
            if r:
                return r

    def _sync_tree(self):
        if self.vol:
            it = self._find_item(self.vol, self.path)
            if it:
                self.tree.blockSignals(True)
                self.tree.setCurrentItem(it)
                self.tree.blockSignals(False)

    # ---- 移動 ----
    @staticmethod
    def resolve(v, path):
        """フォルダ名の並び → 先頭クラスタ。"""
        d = 0
        for name in path:
            e = v.find(d, name)
            if not e or not e.is_dir:
                raise DiskError("フォルダーが見つかりません: \\" + "\\".join(path))
            d = e.cluster
        return d

    @property
    def cwd(self):
        return self.resolve(self.vol, self.path)

    def navigate(self, v, path, record=True, query=None):
        """フォルダーを表示する。query があれば、そこを基準にした検索結果を表示する。"""
        if self.vol is not v or self.path != path or self.query != query:
            if record:
                self.hist = self.hist[:self.hpos + 1] + [(v, path, query)]
                self.hpos = len(self.hist) - 1
        self.vol, self.path, self.query, self.lib_on = v, path, query, False
        self.refresh()
        self._sync_tree()

    def go_hist(self, d):
        if 0 <= self.hpos + d < len(self.hist):
            self.hpos += d
            v, path, query = self.hist[self.hpos]
            self.navigate(v, path, False, query)

    def go_up(self):
        if self.vol and self.path:
            name = self.path[-1]
            self.navigate(self.vol, self.path[:-1])
            self.select_names([name])

    def _addr_text(self):
        return self.query if self.query is not None else "\\" + "\\".join(self.path)

    def _addr_go(self):
        """\\ を含めば場所、そうでなければ検索する言葉。"""
        if not self.vol:
            return
        text = self.addr.text().strip()
        where = text.replace("/", "\\").replace("\u00a5", "\\")      # Mac の日本語配列では円記号が入る
        if "\\" not in where:
            if search.matcher(text):
                self.navigate(self.vol, self.path, query=text)
                if self.found.list.topLevelItemCount():
                    self.found.focus_first()
                else:
                    self.addr.selectAll()       # すぐに打ち直せるようにする
            else:
                self.close_search()
            return
        out, d = [], 0
        for part in where.split("\\"):
            if part:
                e = self.vol.find(d, part)
                if not e or not e.is_dir:
                    self.error(f"フォルダーが見つかりません: {text}\n\nファイルを探すときは、\\ を付けずに入力してください。")
                    return
                out.append(e.name)
                d = e.cluster
        self.navigate(self.vol, tuple(out))
        self.view.setFocus()

    def _addr_cancel(self):
        """入力をやめて元の表示へ戻す。何も変えていなければ、検索結果を閉じる。"""
        shown = "" if self.lib_on else self._addr_text()
        if self.addr.text() != shown:
            self.addr.setText(shown)
            self.addr.selectAll()
        elif self.lib_on:
            self.library.table.setFocus()
        elif self.query is not None:
            self.close_search()
        else:
            self.view.setFocus()

    def close_search(self):
        """検索する前のフォルダーへ戻る。"""
        if self.vol:
            self.navigate(self.vol, self.path)
            self.view.setFocus()

    def refresh(self, select=()):
        """現在のフォルダを表示し直す。消えていれば存在する親まで戻る。"""
        rows = []
        while self.vol:
            try:
                rows = self.vol.list(self.cwd)
                break
            except DiskError as e:
                if not self.path:
                    self.error(str(e))
                    break
                self.path = self.path[:-1]
        self.model.set_entries(rows)
        if self.query is not None:
            self.found.run()
        if select:
            self.select_names(select)
        self.on_selection()

    def after_write(self, select=()):
        self._rebuild_tree()
        self.refresh(select)
        self._sync_tree()

    def select_names(self, names):
        names = {n.casefold() for n in names}
        sm = self.view.selectionModel()
        sm.clearSelection()
        for r, e in enumerate(self.model.rows):
            if e.name.casefold() in names or e.short.casefold() in names:
                i = self.model.index(r, 0)
                sm.setCurrentIndex(i, sm.SelectionFlag.Select | sm.SelectionFlag.Rows)
                self.view.scrollTo(i)

    def selected(self):
        return [self.model.rows[i.row()] for i in self.view.selectionModel().selectedRows()
                if i.row() < len(self.model.rows)]

    def on_selection(self):
        self.update_state()
        self.preview.setVisible(self.a_prev.isChecked() and self.stack.currentIndex() > 0)
        if self.preview.isHidden():
            return
        sel = [(self.vol, e) for e in self.selected()] if self.query is None else [(v, e) for v, _, e in self.found.selected()]
        if len(sel) != 1 or sel[0][1].is_dir:
            self.preview.show_data("", b"")
            return
        v, e = sel[0]
        if e.size > 16 << 20:
            self.preview.show_data(f"{e.name}\n大きいためプレビューしません", b"")
            return
        try:
            self.preview.show_data(f"{e.name}　({human(e.size)})", v.read_file(e))
        except DiskError as err:
            self.preview.show_data(f"{e.name}\n読めません: {err}", b"")

    def open_selected(self):
        sel = self.selected()
        if len(sel) == 1 and sel[0].is_dir:
            self.navigate(self.vol, self.path + (sel[0].name,))
        elif len(sel) == 1 and self.is_archive(sel[0]):
            self.show_archive()
        elif sel and not self.a_prev.isChecked():
            self.a_prev.setChecked(True)
            self.toggle_preview()

    def toggle_preview(self):
        self.cfg.setValue("preview", self.a_prev.isChecked())
        self.on_selection()

    def toggle_backup(self):
        self.cfg.setValue("backup", self.a_backup.isChecked())

    # ---- 書き込みの前準備 ----
    def prepare_write(self, v):
        """書ける状態かを確かめ、そのイメージへの初回だけ検査とバックアップを行う。"""
        if v.img.readonly_reason:
            self.error("書き込めません: " + v.img.readonly_reason
                       + ("\n「ツール」→「ライトプロテクトを解除」で書けるようにできます。" if hasattr(v.img, "protect") else ""))
            return False
        m = v.mount
        if m.changed:
            m.prepared = False
            if self._remount(m):
                self.error("他のソフトがこのイメージを更新していたため、読み直しました。\n内容を確認してから、もう一度操作してください。")
            elif m in self.mounts:
                self.error("他のソフトがこのイメージを使用中です。\nそちらを終了してから、もう一度操作してください。")
            return False
        if not getattr(v, "checked", False):
            bad = v.serious_problems()
            if v.junk:
                act = self.ask_junk(v, bad)
                if act == "cancel" or (act == "fix" and not self.remove_junk(v)):
                    return False
                bad = v.serious_problems() if act == "fix" else []
            if bad and not self.ask("このディスクは管理情報 (FAT) に矛盾があります。書き込むと被害が広がるおそれがあります。\n\n"
                                    + "\n".join(bad[:8]) + ("\n…" if len(bad) > 8 else "") + "\n\nそれでも書き込みますか?",
                                    "書き込む", "キャンセル", True):
                return False
            v.checked = True
        return self._backup(v)

    def ask_junk(self, v, bad, writing=True):
        """目次に壊れた項目があるときの進め方。"fix" / "write" / "cancel" を返す。"""
        m = QMessageBox(QMessageBox.Icon.Warning, APP, "ディスクに壊れた項目があります。\n\n" + "\n".join(bad[:6])
                        + ("\n…" if len(bad) > 6 else ""), parent=self)
        ex = [fat._printable(e.name) for _, es in v.junk.values() for e in es]
        m.setInformativeText(
            "別のデータが、ファイルの一覧として読まれています。正常なファイルの場所を指している項目もあり、"
            "そのまま削除や上書きをすると、正常なファイルまで壊れるおそれがあります。\n\n"
            f"壊れた項目の例: {'、'.join(ex[:3])}\n\n"
            "修復すると、壊れた項目だけを一覧から外します。正常なファイルの中身は変えません。")
        r = QMessageBox.ButtonRole
        fix = m.addButton("修復する", r.AcceptRole)
        go = m.addButton("修復せずに書き込む", r.DestructiveRole) if writing else None
        no = m.addButton("キャンセル", r.RejectRole)
        m.setDefaultButton(fix)
        m.setEscapeButton(no)
        m.exec()
        b = m.clickedButton()
        return "fix" if b is fix else "write" if go and b is go else "cancel"

    def remove_junk(self, v):
        n = sum(len(es) for _, es in v.junk.values())
        if not self._backup(v) or not self.guard(v.remove_junk):
            return False
        self.after_write()
        self.flash(f"壊れた項目を {n} 個、一覧から外しました")
        return True

    def _backup(self, v):
        """そのイメージへ最初に書き込む前に、バックアップを作る。"""
        m = v.mount
        if not m.prepared:
            if self.a_backup.isChecked():
                size = os.path.getsize(m.path)
                if size <= BACKUP_ASK or self.ask(f"大きなイメージ ({human(size)}) です。書き込む前にバックアップを作りますか?",
                                                  "バックアップする", "作らずに続ける"):
                    box = []
                    QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
                    try:
                        ok = self.guard(lambda: box.append(v.img.backup()))
                    finally:
                        QApplication.restoreOverrideCursor()
                    if not ok:
                        return False
                    self.flash("バックアップを作りました: " + os.path.basename(box[0]))
            m.prepared = True
        return True

    def unprotect(self):
        v = self.vol
        if v and self.ask("イメージのライトプロテクトを解除して、書き込めるようにしますか?", "解除する"):
            if self.guard(images.clear_protect, v.img):
                self.update_state()

    # ---- 取り込み ----
    def import_dialog(self):
        fs, _ = QFileDialog.getOpenFileNames(self, "取り込むファイルを選ぶ", self.cfg.value("impdir", ""))
        if fs:
            self.cfg.setValue("impdir", os.path.dirname(fs[0]))
            self.import_paths(fs, self.vol, self.path)

    def import_folder(self):
        d = QFileDialog.getExistingDirectory(self, "取り込むフォルダーを選ぶ", self.cfg.value("impdir", ""))
        if d:
            self.import_paths([d], self.vol, self.path)

    def _ask_overwrite(self, name):
        m = QMessageBox(QMessageBox.Icon.Question, APP, f"「{name}」は既にあります。どうしますか?", parent=self)
        r = QMessageBox.ButtonRole
        bs = {m.addButton("上書き", r.AcceptRole): "yes", m.addButton("飛ばす", r.RejectRole): "no",
              m.addButton("すべて中止", r.RejectRole): "cancel"}
        chk = QCheckBox("以降もすべて同じようにする")
        m.setCheckBox(chk)
        m.setEscapeButton(list(bs)[2])
        m.exec()
        return bs.get(m.clickedButton(), "cancel"), chk.isChecked()

    def import_paths(self, paths, v, path, then=None):
        """パソコン側のファイル・フォルダを v の path へ入れる。全部成功したときだけ書き込む。"""
        paths = [os.path.abspath(p) for p in paths]
        if not v or not paths or not self.prepare_write(v):
            return False
        renamed, added = [], []

        def usable(x):
            return not x.is_symlink() and not osdep.is_junk(x.name)

        def scan(p):
            if os.path.isdir(p):
                return sum(scan(x.path) for x in os.scandir(p) if usable(x))
            return os.path.getsize(p)

        def work():
            if any(osdep.path_key(p) == osdep.path_key(v.mount.path) for p in paths):
                raise DiskError("開いているディスクイメージ自身は取り込めません")
            total = sum(scan(p) for p in paths)
            if total > v.total_bytes:
                raise DiskError(f"ディスクに入りきりません (取り込む量 {human(total)} / ディスク全体 {human(v.total_bytes)})")
            dlg, step = self.progress("取り込んでいます", total)
            policy = [None]

            def put(p, d, top):
                name = fat.compose(os.path.basename(p.rstrip("\\/")))
                old = v.find(d, name)
                mt = datetime.fromtimestamp(max(0, os.path.getmtime(p)))
                step(0, name)
                if os.path.isdir(p):
                    if old and not old.is_dir:
                        raise DiskError(f"「{name}」と同じ名前のファイルがあります")
                    c = old.cluster if old else v.mkdir(d, name, mt)
                    got = old.name if old else next(e.name for e in v.list(d) if e.cluster == c and e.is_dir)
                    for x in sorted(os.scandir(p), key=lambda x: x.name.lower()):
                        if usable(x):
                            put(x.path, c, False)
                else:
                    if old and not old.is_dir:
                        act = policy[0]
                        if not act:
                            act, every = self._ask_overwrite(old.name)
                            if act == "cancel":
                                raise Cancelled
                            policy[0] = act if every else None
                        if act == "no":
                            return
                    with open(p, "rb") as f:
                        data = f.read()
                    got = v.write_file(d, name, data, mt, old.attr if old else fat.ATTR_ARCHIVE)
                    step(len(data))
                if got.casefold() != name.casefold() and not old:
                    renamed.append(f"{name} → {got}")
                if top:
                    added.append(got)
            try:
                with v.transaction():
                    d = self.resolve(v, path)
                    for p in paths:
                        put(p, d, True)
                    if then:
                        then()
            finally:
                dlg.close()
                dlg.deleteLater()

        if not self.guard(work):
            self.refresh()
            return False
        self.after_write(added if v is self.vol and path == self.path else ())
        self.flash(f"{len(added)} 個の項目を取り込みました")
        self._tell_renamed("取り込み", renamed)
        return True

    # ---- 検索 ----
    def find_files(self):
        """アドレスバーへ移り、すぐに検索する言葉を打てるようにする。"""
        self.addr.setFocus()
        self.addr.selectAll()

    @staticmethod
    def disk_name(v):
        """ファイル名。複数枚・複数区画のときは番号も付ける。"""
        m = v.mount
        n = next((i for i, (_, x) in enumerate(m.vols) if x is v), 0)
        return os.path.basename(m.path) + (f" ({n + 1})" if len(m.vols) > 1 else "")

    # ---- 書庫の解凍 ----
    @staticmethod
    def is_archive(e, sfx=False):
        """拡張子で判断する。sfx なら自己解凍形式かもしれない実行ファイルも含める。"""
        return not e.is_dir and e.name.rpartition(".")[2].lower() in archive.EXTS + (archive.SFX_EXTS if sfx else ())

    @staticmethod
    def _load_archive(v, e):
        try:
            return archive.open_archive(v.read_file(e))
        except DiskError as err:
            raise DiskError(f"「{e.name}」を開けません。\n\n{err}") from err

    def show_archive(self):
        sel, v, box = self.selected(), self.vol, []
        if not v or len(sel) != 1 or sel[0].is_dir:
            return
        e = sel[0]
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            ok = self.guard(lambda: box.append(self._load_archive(v, e)))
        finally:
            QApplication.restoreOverrideCursor()
        if not ok:
            return
        d = ArchiveDialog(self, e.name, box[0], not v.img.readonly_reason, self.cfg.value("arcfolder", True, bool))
        if d.exec() == QDialog.DialogCode.Accepted and d.act:
            self.cfg.setValue("arcfolder", d.folder.isChecked())
            self.unpack(d.act == "pc", d.folder.isChecked(), [(e, box[0], d.members())])

    def unpack(self, to_pc, folder, jobs=None, dst=None):
        """書庫をまとめて解凍する。folder なら書庫ごとにサブフォルダーを作る。

        jobs は (項目, 書庫, 解凍するもの) の一覧で、省くと選択中の書庫を全部。
        書庫 1 つずつを「全部成功か、何もしないか」で扱い、失敗したものがあっても残りは続ける。
        """
        v, path, others = self.vol, self.path, 0
        if not v:
            return False
        if jobs is None:
            sel = self.selected()
            jobs = [(e, None, None) for e in sel if self.is_archive(e, True)]
            others = len(sel) - len(jobs)
        if not jobs:
            return False
        if to_pc:
            dst = dst or QFileDialog.getExistingDirectory(self, "解凍先のフォルダーを選ぶ", self.cfg.value("expdir", ""))
            if not dst:
                return False
            self.cfg.setValue("expdir", dst)
        elif not self.prepare_write(v):
            return False
        renamed, added, failed, files, done = [], [], [], 0, 0
        policy = [None]                 # 上書きの答え。「以降もすべて」は残りの書庫にも使う
        stopped = False
        for e, arc, members in jobs:
            box = []

            def one():
                # 先に解凍した書庫の中身で置き換わっていることもあるので、毎回目次から読み直す
                now = v.find(self.resolve(v, path), e.short) if arc is None else e
                if not now or now.is_dir:
                    raise DiskError(f"「{e.name}」が見つかりません")
                a = arc or self._load_archive(v, now)
                ms = a.members if members is None else members
                if not ms:
                    raise DiskError(f"「{e.name}」の中にファイルがありません。")
                if to_pc:
                    box.append(self._unpack_to_pc(now, a, ms, dst, folder, policy))
                else:
                    n, ren, add = self._unpack_to_disk(v, path, now, a, ms, folder, policy)
                    renamed.extend(ren)
                    added.extend(add)
                    box.append(n)

            def many():
                try:
                    one()
                except (DiskError, OSError, MemoryError) as err:
                    if len(jobs) == 1:
                        raise
                    failed.append((e.name, str(err) or "メモリーが足りません"))
            if not self.guard(many):
                stopped = True
                break
            if box:
                files += box[0]
                done += 1
        if to_pc:
            where = f"を {dst} へ"
        else:
            where = "を"
            if done:
                self.after_write(added if v is self.vol and path == self.path else ())
            else:
                self.refresh()
        if stopped and len(jobs) == 1:
            return False                # 理由は表示済み
        name = jobs[0][0].name if len(jobs) == 1 else f"{done} 個の書庫"
        self.flash(("中止しました。" if stopped else "") + f"{name} から {files} 個のファイル{where}解凍しました"
                   + (f" (書庫ではない {others} 個は飛ばしました)" if others else ""))
        self._tell_renamed("解凍し", renamed)
        if failed:
            self.error(f"{len(jobs)} 個のうち {len(failed)} 個の書庫は解凍できませんでした"
                       + (f" ({done} 個は解凍済みです)" if done else "") + "。\n\n"
                       + "\n\n".join(f"■ {n}\n" + " ".join(t.split()) for n, t in failed[:8])
                       + (f"\n\n… ほか {len(failed) - 8} 個" if len(failed) > 8 else ""))
        return not failed and not stopped

    def _overwrite(self, name, policy):
        """既にあるファイルを上書きするか。「すべて中止」なら Cancelled。"""
        act = policy[0]
        if not act:
            act, every = self._ask_overwrite(name)
            if act == "cancel":
                raise Cancelled
            policy[0] = act if every else None
        return act == "yes"

    def _unpack_to_disk(self, v, path, e, arc, members, folder, policy):
        """(ファイル数, 名前の変わったもの, 作った項目) を返す。失敗したら何も書かない。"""
        size = lambda n: -(-n // v.csize)
        renamed, added, count = [], [], 0
        need = sum(size(m.size) for m in members if not m.is_dir)
        if need > v.free_clusters():            # 上書きで空く分は、解凍したあとに実際に書いてみて判断する
            same = 0 if folder else self._replaced(v, path, members)
            if need > v.free_clusters() + same:
                raise DiskError(f"ディスクの空きが足りません (解凍後 {human(need * v.csize)} / 空き {human(v.free_bytes)})。\n"
                                f"「{osdep.OS_NAME} へ解凍」なら、ディスクの空きに関係なく取り出せます。")
        dlg, step = self.progress(f"{e.name} を解凍しています", sum(m.size for m in members))
        made, dirs = set(), {}

        def into(d, parts, mtime=None):
            """parts のフォルダーを (無ければ作って) 返す。書庫の名前と実際の名前が違ってもよいよう覚えておく。"""
            for name in parts:
                key = d, name.casefold()
                if key not in dirs:
                    old = v.find(d, name)
                    if old and not old.is_dir:
                        raise DiskError(f"「{name}」と同じ名前のファイルがあります")
                    c = old.cluster if old else v.mkdir(d, name, mtime)
                    if not old:
                        note(d, name, next(x.name for x in v.list(d) if x.cluster == c and x.is_dir))
                    dirs[key] = c
                d = dirs[key]
            return d

        def note(d, name, got):
            if got.casefold() != name.casefold():
                renamed.append(f"{name} → {got}")
            if d == top:
                added.append(got)
        try:
            files = []                          # 全部を解凍して検査してから書き始める
            for m in members:
                QApplication.processEvents()
                step(0, m.name)
                files.append((m, None if m.is_dir else arc.read(m, step)))
            with v.transaction():
                top = base = self.resolve(v, path)
                if folder:
                    stem = os.path.splitext(e.short)[0] or "ARCHIVE"
                    name, n = stem, 1
                    while v.find(top, name):
                        n += 1
                        tail = f"_{n}"
                        name = fat._cut_sjis(stem.encode("cp932", "replace"), 8 - len(tail)).decode("cp932") + tail
                    base = into(top, (name,))
                for m, data in files:
                    if m.is_dir:
                        into(base, m.path, m.mtime)
                        continue
                    d, name = into(base, m.path[:-1]), m.path[-1]
                    old = v.find(d, name)
                    if old and old.is_dir:
                        raise DiskError(f"「{name}」と同じ名前のフォルダーがあります")
                    if old and (d, name.casefold()) not in made and not self._overwrite(old.name, policy):
                        continue
                    got = v.write_file(d, name, data, m.mtime, m.attr & 0x27 or fat.ATTR_ARCHIVE)
                    made.add((d, name.casefold()))
                    count += 1
                    if not old:
                        note(d, name, got)
        finally:
            dlg.close()
            dlg.deleteLater()
        return count, renamed, added

    def _replaced(self, v, path, members):
        """members を path へ解凍すると上書きされるファイルが、今使っているクラスタの数。"""
        n, top = 0, self.resolve(v, path)
        for p in {tuple(x.casefold() for x in m.path) for m in members if not m.is_dir}:
            d = top
            for name in p[:-1]:
                x = v.find(d, name)
                if not x or not x.is_dir:
                    break
                d = x.cluster
            else:
                x = v.find(d, p[-1])
                n += -(-x.size // v.csize) if x and not x.is_dir else 0
        return n

    def _unpack_to_pc(self, e, arc, members, dst, folder, policy):
        """dst へ解凍してファイル数を返す。隠しフォルダーに全部を解凍し終えてから、目的の場所へ移す。"""
        dlg, step = self.progress(f"{e.name} を解凍しています", sum(m.size for m in members))
        work = tempfile.mkdtemp(prefix=".disk98-", dir=dst)     # 移すだけで済むよう、同じ場所に作る
        try:
            root = os.path.join(work, "x")
            os.mkdir(root)                      # mkdtemp と違い、普通のフォルダーと同じ権限になる
            files, dirs = {}, []
            for m in members:
                step(0, m.name)
                parts = tuple(map(safe_name, m.path))
                p = os.path.join(root, *parts)
                os.makedirs(p if m.is_dir else os.path.dirname(p), exist_ok=True)
                if m.is_dir:
                    dirs.append((parts, m.mtime))
                    continue
                data = arc.read(m, step)
                with open(p, "wb") as f:
                    f.write(data)
                self._set_time(p, m.mtime)
                files[osdep.path_key(p)] = parts
            if folder:
                stem = safe_name(os.path.splitext(e.name)[0])
                for parts, t in reversed(dirs):
                    self._set_time(os.path.join(root, *parts), t)
                out, n = os.path.join(dst, stem), 1
                while os.path.lexists(out):
                    n += 1
                    out = os.path.join(dst, f"{stem}({n})")
                os.rename(root, out)
                return len(files)
            # 既にあるものとの重なりを全部確かめてから動かす
            moves = []
            for parts in files.values():
                to = os.path.join(dst, *parts)
                for i in range(1, len(parts)):
                    q = os.path.join(dst, *parts[:i])
                    if os.path.lexists(q) and not os.path.isdir(q):
                        raise DiskError(f"「{parts[i - 1]}」と同じ名前のファイルがあります")
                if os.path.isdir(to):
                    raise DiskError(f"「{parts[-1]}」と同じ名前のフォルダーがあります")
                if not os.path.lexists(to) or self._overwrite("/".join(parts), policy):
                    moves.append((os.path.join(root, *parts), to))
            new = []
            for parts, t in dirs:
                q = os.path.join(dst, *parts)
                if not os.path.isdir(q):
                    os.makedirs(q)
                    new.append((q, t))
            for a, b in moves:
                os.makedirs(os.path.dirname(b), exist_ok=True)
                os.replace(a, b)
            for q, t in reversed(new):
                self._set_time(q, t)
            return len(moves)
        finally:
            dlg.close()
            dlg.deleteLater()
            shutil.rmtree(work, ignore_errors=True)

    @staticmethod
    def _set_time(p, t):
        if t:
            try:
                os.utime(p, (t.timestamp(),) * 2)
            except (OSError, ValueError, OverflowError):
                pass

    def _tell_renamed(self, what, renamed):
        if renamed:
            QMessageBox.information(self, APP, f"MS-DOS で使える名前 (8 文字 + 拡張子 3 文字) に変えて{what}ました。\n\n"
                                    + "\n".join(renamed[:15]) + (f"\n… ほか {len(renamed) - 15} 個" if len(renamed) > 15 else ""))

    # ---- 取り出し ----
    def extract(self, v, entries, dst, step=lambda n, name=None: None, made=None):
        """entries を dst フォルダへ書き出し、作った項目の一覧を返す。made は、番号を付けて避ける名前。"""
        def put(e, folder, depth):
            if depth > 64:
                raise DiskError("フォルダの階層が壊れています")
            base = safe_name(e.name)
            stem, dot, ext = base.partition(".")
            p, n = os.path.join(folder, base), 1
            while osdep.path_key(p) in made:
                n += 1
                p = os.path.join(folder, f"{stem}({n}){dot}{ext}")
            made.add(osdep.path_key(p))
            step(0, e.name)
            if e.is_dir:
                os.makedirs(p, exist_ok=True)
                for k in v.list(e.cluster):
                    put(k, p, depth + 1)
            else:
                data = v.read_file(e)
                with open(p, "wb") as f:
                    f.write(data)
                step(len(data))
            if e.mtime:
                try:
                    t = e.mtime.timestamp()
                    os.utime(p, (t, t))
                except (OSError, ValueError, OverflowError):
                    pass
            return p
        made = set() if made is None else made
        return [put(e, dst, 0) for e in entries]

    def _total(self, v, entries):
        return sum(k.size for e in entries for _, k in v.walk(e) if not k.is_dir)

    def export_dialog(self):
        if not self.vol:
            return
        if self.query is not None:
            self.found.export()
            return
        items = self.selected() or list(self.model.rows)
        if not items:
            self.flash("取り出すファイルがありません")
            return
        d = QFileDialog.getExistingDirectory(self, "取り出し先のフォルダーを選ぶ", self.cfg.value("expdir", ""))
        if d:
            self.cfg.setValue("expdir", d)
            self.export_to(items, d)

    def export_to(self, items, d):
        hit = [e.name for e in items if os.path.exists(os.path.join(d, safe_name(e.name)))]
        if hit and not self.ask("取り出し先に同じ名前の項目があります。上書きしますか?\n\n" + "\n".join(hit[:10])
                                + ("\n…" if len(hit) > 10 else ""), "上書きする"):
            return

        def work():
            dlg, step = self.progress("取り出しています", self._total(self.vol, items))
            try:
                self.extract(self.vol, items, d, step)
            finally:
                dlg.close()
                dlg.deleteLater()
        if self.guard(work):
            self.flash(f"{len(items)} 個の項目を {d} へ取り出しました")

    def _prepare(self, v, path, items, folder=None):
        """項目を一時フォルダへ書き出し、そのパスの一覧を返す。folder を渡すと、その名前のフォルダにまとめる。

        同じ内容なら前回の結果を使い回す (大きなフォルダのドラッグをやり直したときに待たせない)。
        """
        key = (v, path, tuple(e.raw for e in items), folder, images._signature(v.mount.path))
        if self.prepared and self.prepared[0] == key and all(os.path.exists(p) for p in self.prepared[1]):
            return self.prepared[1]
        box = []

        def work():
            dlg, step = self.progress("準備しています", self._total(v, items))
            try:
                dst = tempfile.mkdtemp(dir=self.tmp)
                if folder is None:
                    box.append(self.extract(v, items, dst, step))
                else:
                    dst = os.path.join(dst, safe_name(folder))
                    os.mkdir(dst)
                    self.extract(v, items, dst, step)
                    box.append([dst])
            finally:
                dlg.close()
                dlg.deleteLater()
        if not self.guard(work):
            return None
        self.prepared = key, box[0]
        return box[0]

    prepared = None

    def _mime(self, cut=False, v=None, path=None, items=None, folder=None):
        """項目を、エクスプローラーへもアプリ内へも渡せるデータにする。既定は一覧で選択中のもの。"""
        if v is None:
            v, path, items = self.vol, self.path, self.selected()
        if not items and folder is None:
            return None
        files = self._prepare(v, path, items, folder)
        if files is None:
            return None
        token = f"{os.getpid()}-{time.time_ns()}"
        md = QMimeData()
        md.setUrls([QUrl.fromLocalFile(p) for p in files])
        md.setData(MIME, QByteArray(token.encode()))
        # ディスク全体 (folder あり) は動かせないので、名前の一覧を None にして区別する
        return md, (v, path, None if folder is not None else [e.short for e in items], cut, token)

    def _internal(self, md, src):
        return bool(src) and md.hasFormat(MIME) and bytes(md.data(MIME)).decode("ascii", "replace") == src[4]

    # ---- ドラッグ&ドロップ ----
    def drag_from_tree(self, tree, v, path):
        """ツリーのフォルダ、またはディスク全体を引き出す。"""
        box = []

        def look():
            if path:
                e = v.find(self.resolve(v, path[:-1]), path[-1])
                if not e:
                    raise DiskError("フォルダーが見つかりません")
                box.append(((path[:-1]), [e], None))
            else:
                name = os.path.splitext(os.path.basename(v.mount.path))[0]
                if len(v.mount.vols) > 1:
                    k = next(i for i, (_, x) in enumerate(v.mount.vols) if x is v)
                    name += f"_{k + 1}"
                box.append(((), v.list(0), name))
        if self.guard(look):
            self.start_drag(tree, v, *box[0])

    @staticmethod
    def _button_down():
        return osdep.button_down()

    def start_drag(self, widget, v, path, items, folder=None):
        r = self._mime(False, v, path, items, folder)
        if not r:
            return
        if not self._button_down():
            # 準備中にボタンが離された。このまま始めると、今カーソルがある場所へ落ちてしまう
            self.flash("取り出す準備ができました。もう一度ドラッグしてください")
            return
        md, self.drag_src = r
        d = QDrag(widget)
        d.setMimeData(md)
        d.setPixmap((self.model.icon(items[0]) if folder is None else
                     glyph(0xE74E if v.img.is_floppy else 0xEDA2)).pixmap(32, 32))
        A = Qt.DropAction
        movable = folder is None and not v.img.readonly_reason
        try:
            d.exec(A.CopyAction | A.MoveAction if movable else A.CopyAction, A.CopyAction)
        finally:
            self.drag_src = None

    drag_src = None

    def accept_drag(self, ev, v, path=None):
        md = ev.mimeData()
        if not md.hasUrls():
            ev.ignore()
            return False
        src = self.drag_src
        same = self._internal(md, src) and src[0] is v
        ctrl = bool(ev.modifiers() & osdep.COPY_KEY)
        if self._internal(md, src):
            whole = src[2] is None
            # 落とせない場所: 空いている所 / ディスク全体を自分自身へ / フォルダを自分自身やその中へ
            inside = same and not whole and path is not None and any(
                path[:len(src[1]) + 1] == src[1] + (n,) for n in self._src_names(src))
            if v is None or (same and whole) or inside:
                ev.ignore()
                return False
        ev.setDropAction(Qt.DropAction.MoveAction if same and not ctrl else Qt.DropAction.CopyAction)
        ev.accept()
        return True

    @staticmethod
    def _src_names(src):
        """ドラッグ中の項目の表示名 (ツリーの位置は表示名で表しているため)。"""
        v, path, names = src[:3]
        try:
            d = MainWindow.resolve(v, path)
            return [e.name for e in v.list(d) if e.short in names]
        except DiskError:
            return []

    def handle_drop(self, ev, v, path):
        if not self.accept_drag(ev, v, path):
            return
        md, src = ev.mimeData(), self.drag_src
        files = [u.toLocalFile() for u in md.urls() if u.isLocalFile()]
        if self._internal(md, src):
            if ev.dropAction() == Qt.DropAction.MoveAction:
                ev.setDropAction(Qt.DropAction.CopyAction)      # 元データは自分で動かすので OLE 側には複写と伝える
                QTimer.singleShot(0, lambda: self.move_items(src, path))
            else:
                self._later_import(files, v, path)
            return
        self._later_import(files, v, path)

    def _later_import(self, files, v, path):
        # ドロップ元 (エクスプローラー) を待たせないよう、イベントから抜けてから処理する
        QTimer.singleShot(0, lambda: self.dropped(files, v, path))

    def dropped(self, files, v, path):
        self.activateWindow()
        imgs = [f for f in files if os.path.isfile(f) and os.path.splitext(f)[1].lower()[1:] in images.ALL_EXTS]
        if v is None:
            self.open_paths([f for f in files if os.path.isfile(f)])
            return
        if imgs and len(imgs) == len(files):
            m = QMessageBox(QMessageBox.Icon.Question, APP, "ディスクイメージがドロップされました。どうしますか?", parent=self)
            o = m.addButton("ディスクとして開く", QMessageBox.ButtonRole.AcceptRole)
            c = m.addButton("ファイルとして取り込む", QMessageBox.ButtonRole.ActionRole)
            m.setEscapeButton(m.addButton("キャンセル", QMessageBox.ButtonRole.RejectRole))
            m.exec()
            if m.clickedButton() is o:
                self.open_paths(files)
            if m.clickedButton() is not c:
                return
        self.import_paths(files, v, path)

    def dragEnterEvent(self, ev):
        self.accept_drag(ev, None)

    def dragMoveEvent(self, ev):
        self.accept_drag(ev, None)

    def dropEvent(self, ev):
        self.handle_drop(ev, None, ())

    def move_items(self, src, path):
        v, spath, names, *_ = src
        if spath == path or not self.prepare_write(v):
            return
        if v not in [x for m in self.mounts for _, x in m.vols]:
            return

        def work():
            with v.transaction():
                s, d = self.resolve(v, spath), self.resolve(v, path)
                for n in names:
                    e = v.find(s, n)
                    if not e:
                        raise DiskError(f"「{n}」が見つかりません")
                    if e.is_dir and e.cluster == d:
                        continue
                    v.move(e, d)
        # 表示中のフォルダ自体が動いた場合は、移った先を開き直す
        moved = [(spath + (n,), path + (n,)) for n in self._src_names(src)]
        here = self.path if self.vol is v else ()
        if self.guard(work):
            for a, b in moved:
                if here[:len(a)] == a:
                    self.path = b + here[len(a):]
            self.after_write(names if self.vol is v and self.path == path else ())
        else:
            self.refresh()

    # ---- クリップボード ----
    def copy_selected(self, cut):
        r = self._mime(cut)
        if r:
            md, self.clip = r
            QApplication.clipboard().setMimeData(md)
            self.flash(f"{len(self.clip[2])} 個の項目を{'切り取りました (貼り付けると移動します)' if cut else 'コピーしました'}")

    def paste(self):
        md = QApplication.clipboard().mimeData()
        if not self.vol or not md or not md.hasUrls():
            self.flash("貼り付けられるファイルがありません")
            return
        files = [u.toLocalFile() for u in md.urls() if u.isLocalFile()]
        src = self.clip
        if self._internal(md, src) and src[3]:
            if src[0] is self.vol:
                self.move_items(src, self.path)
            elif self.prepare_write(src[0]) and self.import_paths(files, self.vol, self.path):
                self._delete_names(src[0], src[1], src[2])
            self.clip = None
            QApplication.clipboard().clear()
            return
        if self._internal(md, src) and src[0] is self.vol and src[1] == self.path:
            self.flash("同じフォルダーには貼り付けられません")
            return
        self.import_paths(files, self.vol, self.path)

    def _delete_names(self, v, path, names):
        def work():
            with v.transaction():
                d = self.resolve(v, path)
                for n in names:
                    e = v.find(d, n)
                    if e:
                        v.delete(e)
        if self.guard(work):
            self.after_write()
            return True
        self.refresh()
        return False

    # ---- 編集 ----
    def new_folder(self):
        v = self.vol
        if not v or not self.prepare_write(v):
            return
        box = []

        def work():
            d = self.cwd
            name, n = "NEWDIR", 1
            while v.find(d, name):
                n += 1
                name = f"NEWDIR{n}"
            v.mkdir(d, name)
            box.append(name)
        if self.guard(work):
            self.after_write(box)
            self.start_rename()

    def start_rename(self):
        sel = self.view.selectionModel().selectedRows()
        if len(sel) == 1 and self.vol and not self.vol.img.readonly_reason:
            self.view.setFocus()
            self.view.edit(sel[0])

    def rename_entry(self, e, name):
        v = self.vol
        if not v or not self.prepare_write(v):
            return

        def work():
            d = self.cwd
            cur = v.find(d, e.short)
            if not cur:
                raise DiskError("ファイルが見つかりません")
            v.rename(d, cur, name)
        if self.guard(work):
            self.after_write([name])

    def delete_selected(self):
        sel, v = self.selected(), self.vol
        if not sel or not v:
            return
        what = f"「{sel[0].name}」" if len(sel) == 1 else f"{len(sel)} 個の項目"
        t = f"{what}をディスクから削除しますか?" + ("\nフォルダーは中身もすべて削除します。" if any(e.is_dir for e in sel) else "")
        if any(e.attr & 5 for e in sel):
            t += "\n\n読み取り専用またはシステムファイルが含まれています。"
        t += "\n\nごみ箱には入りません。"
        if self.ask(t, "削除する") and self.prepare_write(v):
            self._delete_names(v, self.path, [e.short for e in sel])

    def set_attr(self, bit, on):
        sel, v = [e.short for e in self.selected()], self.vol
        if not sel or not self.prepare_write(v):
            self.update_state()
            return

        def work():
            with v.transaction():
                d = self.cwd
                for n in sel:
                    e = v.find(d, n)
                    if e:
                        v.set_meta(e, attr=e.attr | bit if on else e.attr & ~bit)
        self.guard(work)
        self.refresh(sel)

    # ---- ディスク全体 ----
    def new_disk(self):
        dlg = NewDiskDialog(self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        ext = dlg.kind.currentData()
        p, _ = QFileDialog.getSaveFileName(self, "作成するイメージの保存先",
                                           os.path.join(self.cfg.value("dir", ""), "NEWDISK." + ext), f"*.{ext}")
        if p:
            if not p.lower().endswith("." + ext):
                p += "." + ext
                if os.path.exists(p) and not self.ask(f"{os.path.basename(p)} は既にあります。置き換えますか?", "置き換える"):
                    return
            self.create_disk(p, dlg.build)

    def _is_open(self, p):
        return any(osdep.path_key(m.path) == osdep.path_key(os.path.abspath(p)) for m in self.mounts)

    def create_disk(self, p, build):
        if self._is_open(p):
            self.error("そのファイルは今開いています。別の名前にしてください。")
        elif self.guard(lambda: images.write_new_file(p, build())):
            self.open_paths([p])

    def convert(self):
        m = self._current_mount()
        if not m:
            return
        img = self.vol.img if self.vol and self.vol.mount is m else m.disks[0]
        name = os.path.basename(m.path)
        if len(m.disks) > 1:
            name += f" の {m.disks.index(img) + 1} 枚目"
        dlg = SaveAsDialog(self, img, name)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        ext = dlg.ext.currentData()
        base = os.path.splitext(m.path)[0] + (f"-{m.disks.index(img) + 1}" if len(m.disks) > 1 else "")
        if osdep.path_key(f"{base}.{ext}") == osdep.path_key(m.path):
            base += "-2"
        p, _ = QFileDialog.getSaveFileName(self, "保存先 (元のファイルは変わりません)", f"{base}.{ext}", f"*.{ext}")
        if not p:
            return
        if not p.lower().endswith("." + ext):
            p += "." + ext
            if os.path.exists(p) and not self.ask(f"{os.path.basename(p)} は既にあります。置き換えますか?", "置き換える"):
                return
        if self.convert_to(img, p, dlg.kind) and dlg.reopen.isChecked():
            self.open_paths([p])

    def convert_to(self, img, p, kind=None):
        if self._is_open(p):
            self.error("そのファイルは今開いています。別の名前にしてください。")
            return False

        def work():
            dlg, step = self.progress("変換しています", img.size)
            last = [0]

            def cb(pos, _size):
                step(pos - last[0])
                last[0] = pos
            try:
                images.convert(img, p, cb, kind)
            finally:
                dlg.close()
                dlg.deleteLater()
        if self.guard(work):
            self.flash(f"{os.path.basename(p)} を作りました")
            return True
        return False

    def check_disk(self):
        if not self.vol:
            return
        box = []
        if not self.guard(lambda: box.extend(self.vol.check())):
            return
        if self.vol.junk and not self.vol.img.readonly_reason and not self.vol.mount.changed:
            act = self.ask_junk(self.vol, box, False)
            if act == "fix" and self.remove_junk(self.vol):
                self.check_disk()
        elif box:
            self.error(f"{len(box)} 件の問題が見つかりました (検査だけで、修復はしていません)。\n\n" + "\n".join(box[:20])
                       + ("\n…" if len(box) > 20 else ""))
        else:
            QMessageBox.information(self, APP, "問題は見つかりませんでした。")

    def about(self):
        QMessageBox.about(self, APP, f"<b>{APP} {VERSION}</b><p>PC-98 エミュレーターの仮想ディスクを読み書きするファイラー</p>"
                          "<p>FD: D88 / FDI / HDM・XDF などのベタ / NFD / FDD (Virtual98) / DCP・DCU / DIM<br>"
                          "HD: HDI / NHD / THD / HDD (Virtual98) / SLH / HDS・HDN / VHD</p>"
                          "<p>エミュレーターで使用中のディスクには書き込まないでください。</p>"
                          "<p><small>ソースコードは MIT License。配布しているアプリは PyQt6 / Qt を含むため GPL v3 で提供します (無保証)。<br>"
                          "<a href='https://github.com/tetsubs1983/Disk98'>https://github.com/tetsubs1983/Disk98</a></small></p>")

    # ---- メニュー ----
    def _view_menu(self, pos: QPoint):
        m = QMenu(self)
        if self.selected():
            if self.a_unpackp.isEnabled():
                if self.a_arc.isEnabled():
                    m.addAction(self.a_arc)
                m.addActions([self.a_unpack, self.a_unpackf, self.a_unpackp, self.a_unpackpf])
                m.addSeparator()
            for a in (self.a_export, None, self.a_cut, self.a_copy, None, self.a_rename, self.a_delete, self.m_attr):
                m.addSeparator() if a is None else m.addMenu(a) if isinstance(a, QMenu) else m.addAction(a)
        else:
            for a in (self.a_import, self.a_importd, self.a_paste, None, self.a_mkdir, None, self.a_reload, self.a_check):
                m.addSeparator() if a is None else m.addAction(a)
        m.exec(self.view.viewport().mapToGlobal(pos))

    def _tree_menu(self, pos: QPoint):
        it = self.tree.itemAt(pos)
        m = QMenu(self)
        if it:
            self.tree.setCurrentItem(it)
            self._tree_clicked(it, 0)
            for a in (self.a_import, self.a_export, None, self.a_check, self.a_repair, self.a_unprotect, self.a_conv, None, self.a_close):
                m.addSeparator() if a is None else m.addAction(a)
        else:
            m.addActions([self.a_open, self.a_new])
        m.exec(self.tree.viewport().mapToGlobal(pos))

    def closeEvent(self, ev):
        if self.busy:
            ev.ignore()
            return
        self.cfg.setValue("geometry", self.saveGeometry())
        self.cfg.setValue("split", self.split.saveState())
        cb = QApplication.clipboard()
        if self.clip and self._internal(cb.mimeData(), self.clip):
            cb.clear()                      # 一時ファイルを消すので、クリップボードにも残さない
        for m in self.mounts:
            m.close()
        shutil.rmtree(self.tmp, ignore_errors=True)
        super().closeEvent(ev)


def clean_old_temp():
    """異常終了で残った一時フォルダ (2 日以上前の自分のもの) を片付ける。"""
    for d in glob.glob(os.path.join(tempfile.gettempdir(), "disk98-*")):
        try:
            if os.path.isdir(d) and time.time() - os.path.getmtime(d) > 2 * 86400:
                shutil.rmtree(d, ignore_errors=True)
        except OSError:
            pass


def main():
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Disk98.App")
    app = osdep.App(sys.argv)
    app.setApplicationName(APP)
    if f := osdep.ui_font():
        app.setFont(f)
    files = [os.path.abspath(a) for a in sys.argv[1:] if os.path.isfile(a)]
    if osdep.MAC:
        os.chdir(os.path.expanduser("~"))       # Finder から起動すると / なので、保存先の初期値をホームにする
    clean_old_temp()
    w = MainWindow()
    w.show()
    w.open_paths(files)
    app.window = w
    app.open_waiting()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
