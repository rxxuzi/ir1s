"""プレーンテキスト。取り込みと訳の様子を、エディタでざっと確かめるためのもの。

各セグメントの前に ``[番号 種類 p.ページ]`` の行を置くので、段落がどこで切れたかが
分かる。訳文があればその下に、原文を ``>`` つきで添える。訳文がなければ原文だけを出す。
用語集で ``gloss`` を指定した語には、「訳語（原語）」の形で原語を添える。

例::

    ========================================================================
    Notes on Method  [essays/notes_on_method]
    ========================================================================

    [0002 para p.135]
    E・M・シオランの試論「自己に反して考える」は、こう始まる。
    > E. M. Cioran's essay, 'Thinking Against Oneself', begins:
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from ..glossary import Glossary
from . import ExChapter, ExSeg, load
from .gloss import annotate, inline

RULE = "=" * 72


def _quoted(text: str) -> str:
    return "\n".join(f"> {line}" for line in text.split("\n"))


def _segment(seg: ExSeg) -> str:
    label = f"[{seg.id.rsplit('/', 1)[1]} {seg.kind} p.{seg.page}]"
    if seg.kind == "break":
        return f"{label}\n* * *"
    if not seg.tgt:
        return f"{label}\n{seg.src}"
    return f"{label}\n{inline(seg.tgt, seg.marks)}\n{_quoted(seg.src)}"


def _chapter(book: str, chapter: ExChapter) -> str:
    head = f"{RULE}\n{chapter.title}  [{book}/{chapter.slug}]\n{RULE}"
    return "\n\n".join([head, *map(_segment, chapter.segs)])


def export_text(
    conn: sqlite3.Connection,
    book: str,
    out: Path,
    only: str | None = None,
    glossary: Glossary | None = None,
) -> Path:
    """テキストを書き出す (UTF-8)。

    Args:
        conn: DB。
        book: 本の ID。
        out: 出力ファイル。親ディレクトリがなければ作る。
        only: このセクションだけを出す。None なら訳す対象の全セクション。
        glossary: 原語を添えるための用語集。None なら添えない。

    Returns:
        書き出したファイルのパス。

    Raises:
        LookupError: 本やセクションが見つからないとき。
    """
    _, chapters = load(conn, book, only)
    if glossary:
        annotate(chapters, glossary)
    out.parent.mkdir(parents=True, exist_ok=True)
    body = "\n\n\n".join(_chapter(book, c) for c in chapters)
    out.write_text(body + "\n", encoding="utf-8")
    return out
