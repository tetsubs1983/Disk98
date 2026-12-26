"""MS-DOS 式のワイルドカード (*.LZH や GAME?.* など) でファイルを探す。"""
from __future__ import annotations

import re

from .fat import compose
from .images import DiskError

_WIDE = str.maketrans("＊？．；　", "*?.; ")


def _regex(p):
    # MS-DOS と同じく、? は「あっても無くてもよい 1 文字」
    return re.compile("".join(".*" if c == "*" else ".?" if c == "?" else re.escape(c) for c in p) + r"\Z", re.S)


def matcher(text):
    """探す言葉から、名前を渡すと合うかを返す関数を作る。空なら None。

    空白か ; で区切ると「どれかに合うもの」。* も ? も無い言葉は、名前の一部として探す。
    """
    tests = []
    for p in re.split(r"[;\s]+", compose(text).translate(_WIDE).casefold()):
        if not p:
            continue
        if "*" not in p and "?" not in p:
            tests.append(lambda name, p=p: p in name)
        elif "." in p:                      # 名前と拡張子を別々に比べる。*.* は拡張子の無いものにも合う
            base, _, ext = p.rpartition(".")
            tests.append(lambda name, b=_regex(base or "*"), e=_regex(ext): (
                lambda s: bool(b.match(s[0]) and e.match(s[1])))(_split(name)))
        else:
            tests.append(lambda name, r=_regex(p): bool(r.match(name)))
    if not tests:
        return None

    def match(*names):
        return any(t(n) for n in {x.casefold() for x in names} for t in tests)
    return match


def _split(name):
    base, dot, ext = name.rpartition(".")
    return (base, ext) if dot else (name, "")


def walk(v, path=(), cluster=0):
    """cluster のフォルダー以下を (入っているフォルダー, Entry) で返す。読めないフォルダーは飛ばして (場所, None)。"""
    seen, todo = set(), [(tuple(path), cluster)]
    while todo:
        p, c = todo.pop()
        if c in seen:                       # 壊れたディスクで同じ所を回らない
            continue
        seen.add(c)
        try:
            items = v.list(c)
        except DiskError:
            yield p, None
            continue
        for e in items:
            yield p, e
        todo += [(p + (e.name,), e.cluster) for e in reversed(items) if e.is_dir and e.cluster]
