"""書き出し。DB から、章ごとの原文と「いま使う訳文」を読んで形式ごとに出す。

- :mod:`ir1s.export.epub` 対訳 EPUB 3。
- :mod:`ir1s.export.xliff` XLIFF 2.1。
- :mod:`ir1s.export.jsonout` 自作リーダー用の JSON。
- :mod:`ir1s.export.text` 中身を確かめるためのプレーンテキスト。

どの形式も、訳す対象のセクション (chapters.translate = 1) だけを出す。セクションを
名指ししたときは、訳す対象でなくてもそれだけを出す。

読むための形式 (EPUB とテキスト) では、用語集で指定した語に原語を添える
(:mod:`ir1s.export.gloss`)。XLIFF と JSON には、訳文をそのまま出す。
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field

BOOK = """
select
  id,
  title,
  author,
  lang,
  source_sha256
from books
where id = ?
"""
BOOK_SEGMENTS = """
select
  s.id,
  s.chapter,
  s.kind,
  s.src,
  s.page_from,
  c.title,
  t.tgt,
  t.status
from segments as s
inner join chapters as c on s.book_id = c.book_id and s.chapter = c.chapter
left join current_translations as t on s.id = t.segment_id
where
  s.book_id = :book
  and ((:chapter is null and c.translate = 1) or s.chapter = :chapter)
order by c.ord, s.ord
"""


@dataclass(frozen=True)
class Mark:
    """訳文の中で、原語を添える場所。

    Attributes:
        start: 訳語の始まり (訳文の中の位置)。
        end: 訳語の終わり。
        src: 添える原語。
    """

    start: int
    end: int
    src: str


@dataclass
class ExSeg:
    """書き出す 1 セグメント。

    Attributes:
        id: セグメント ID。
        kind: 種類 (:mod:`ir1s.structure` を参照)。
        src: 原文。
        tgt: いま使う訳文。まだなければ None。
        status: その訳文の状態。訳文がなければ None。
        page: 原文が始まるページ。
        marks: 原語を添える場所 (:func:`ir1s.export.gloss.annotate` が入れる)。
    """

    id: str
    kind: str
    src: str
    tgt: str | None
    status: str | None
    page: int
    marks: list[Mark] = field(default_factory=list)


@dataclass
class ExChapter:
    """書き出す 1 章。

    Attributes:
        slug: 章の名前 (``ch03`` など)。ファイル名にも使う。
        title: 原語の題。
        segs: セグメント。
    """

    slug: str
    title: str
    segs: list[ExSeg] = field(default_factory=list)

    @property
    def title_ja(self) -> str | None:
        """題の訳 (先頭の見出しの訳文)。まだなければ None。"""
        first = self.segs[0] if self.segs else None
        return first.tgt if first and first.kind == "heading" else None


def load(
    conn: sqlite3.Connection, book: str, only: str | None = None
) -> tuple[sqlite3.Row, list[ExChapter]]:
    """書き出す中身を読む。

    Args:
        conn: DB。
        book: 本の ID。
        only: このセクションだけを読む。None なら訳す対象の全セクション。

    Returns:
        (books の行, 本の順に並んだセクション)。

    Raises:
        LookupError: 本が登録されていない、またはそのセクションがないとき。
    """
    meta = conn.execute(BOOK, (book,)).fetchone()
    if meta is None:
        raise LookupError(f"unknown book: {book}")
    chapters: dict[str, ExChapter] = {}
    for row in conn.execute(BOOK_SEGMENTS, {"book": book, "chapter": only}):
        chapter = chapters.setdefault(row["chapter"], ExChapter(row["chapter"], row["title"]))
        chapter.segs.append(
            ExSeg(row["id"], row["kind"], row["src"], row["tgt"], row["status"], row["page_from"])
        )
    if only and not chapters:
        raise LookupError(f"no such section: {only}")
    return meta, list(chapters.values())
