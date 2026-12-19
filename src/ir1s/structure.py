"""構造化: 行の並びを、セクション (章や論文) と段落 (セグメント) に分ける。

セクションの切れ目は 3 通りに見つける:

1. ページ先頭の、本文より大きい見出し (「Chapter 1」や「Preface」)。
2. ページ先頭の短い題と、そのあとの大きな空き。論文集のように、題が本文と
   同じ大きさで組まれている本のため。柱のないページでだけ見る。
3. 柱が「Index」などの後付けに変わったところ。

段落の切れ目は、字下げ・行間・行の長さから決める。pdfminer のテキストボックスは
OCR 済み PDF では順序が崩れることがあるので使わない。

セグメントの種類:

- ``heading`` 見出し。各セクションの先頭には、その題が入る。
- ``para`` ふつうの段落。
- ``quote`` 全体が字下げされた引用。
- ``verse`` 短い行が続く詩。改行を保つ。
- ``note`` Notes セクションの段落。
- ``break`` 「*」だけの区切り。訳さない。

セクションの名前と、訳すかどうかの既定は :mod:`ir1s.outline` が決める。
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import pairwise
from typing import NamedTuple

from .clean import SOFT_HYPHEN, Hyphens, despace, fix_text, join_lines
from .ids import segment_id, src_hash
from .models import CleanPage, Row
from .outline import Section, Seg, back_matter, finish, section_from

# しきい値は pt か、ふつうの行間に対する倍率。本文 10pt 前後、行間 12〜14pt の組版で確かめた値
HEADING_DELTA = 1.0  # 本文よりこれだけ大きい行は見出し
INDENT = 4.0  # これ以上の左端の差は字下げ
GAP_FACTOR = 1.3  # ふつうの行間のこの倍を超えたら、段落の切れ目
TIGHT_FACTOR = 1.3  # 中央揃えの行どうしは、行間が本文の字の大きさのこの倍以内なら続ける
SINK_FACTOR = 2.6  # 題と本文のあいだがこの倍より空いていれば、セクションの始まり
MAX_TITLE_ROWS = 4
MAX_TITLE_CHARS = (
    160  # 題の長さの上限。字間が割れると語数は当てにならないので、空白を除いた文字数で見る
)
MIN_BODY_ROWS = 3  # 題のあとに本文がこれだけ続かないページは、扉と見なして題を探さない
TERMINAL = (".", "?", "!", ":", '"', "'", "’", "”", ")", "]", "…")
OPENERS = "'\"‘“[("
BREAK_RE = re.compile(r"^[*\u2217\u2731\s]{1,9}$")

UPSERT_CHAPTER = """
insert into chapters (book_id, chapter, ord, title, translate)
values (?, ?, ?, ?, ?)
on conflict (book_id, chapter) do update set
  ord = excluded.ord,
  title = excluded.title
"""
INSERT_SEGMENT = """
insert into segments (id, book_id, chapter, ord, kind, src, src_hash, page_from, page_to)
values (?, ?, ?, ?, ?, ?, ?, ?, ?)
"""
DROP_EMPTY_CHAPTERS = """
delete from chapters
where
  book_id = :book
  and chapter not in (
    select distinct chapter
    from segments
    where book_id = :book
  )
"""


class _Metrics(NamedTuple):
    left: float
    right: float
    pitch: float


@dataclass
class _Line:
    text: str
    ind: float
    short15: bool
    short40: bool
    page: int
    centered: bool = False


def _metrics(rows: Sequence[Row], body: float) -> _Metrics:
    """ページの左マージン、右マージン、ふつうの行間を測る。

    断片や外れ値に引きずられないよう、最小・最大ではなく分位点で取る。
    行間は中央値ではなく上位 1/4 の値にする。注のように行間が不ぞろいなページで、
    段落を切りすぎないため。
    """
    text_rows = [r for r in rows if r.size < body + HEADING_DELTA and len(r.text) > 3] or list(rows)
    lefts = sorted(r.x0 for r in text_rows)
    rights = sorted(r.x1 for r in text_rows)
    gaps = sorted(a.y1 - b.y1 for a, b in pairwise(rows) if 0 < a.y1 - b.y1 < 3 * body)
    return _Metrics(
        left=lefts[int(len(lefts) * 0.05)],
        right=rights[min(len(rights) - 1, int(len(rights) * 0.95))],
        pitch=gaps[int(len(gaps) * 0.75)] if gaps else body * 1.25,
    )


def _starts_new(
    para: Sequence[_Line], same_page: bool, gap: float, line: _Line, pitch: float
) -> bool:
    """この行から新しい段落が始まるかを決める。

    Args:
        para: いま組み立てている段落の行。
        same_page: 直前の本文行が同じページにあるか。
        gap: 直前の行との行間 (同じページのときだけ意味がある)。
        line: 判定する行。
        pitch: このページのふつうの行間。
    """
    if not para:
        return True
    last = para[-1]
    ends_sentence = last.text.rstrip(SOFT_HYPHEN).endswith(TERMINAL)
    final = last.short15 and ends_sentence
    if not same_page:
        return _starts_new_page(para, line, final)
    if gap > GAP_FACTOR * pitch:
        return True
    if line.ind > last.ind + INDENT:
        # 箇条書きのぶら下げ字下げは、前の行が文の途中で右端まで届いているので続きと見なす
        return last.short15 or ends_sentence
    if len(para) >= 2 and line.ind < para[1].ind - INDENT:
        return True
    return final and (
        line.text[:1].isupper() or line.text[:1].isdigit() or line.text[:1] in OPENERS
    )


def _is_centered(row: Row, metrics: _Metrics) -> bool:
    """中央揃えの行か。両端が版面の内側にあり、中心が版面の中心に近い。

    段落の 1 行目の字下げは右端まで届くので、中央揃えとは見なさない。
    """
    inside = row.x0 > metrics.left + INDENT and row.x1 < metrics.right - INDENT
    middle = (metrics.left + metrics.right) / 2
    return inside and abs((row.x0 + row.x1) / 2 - middle) <= 3 * INDENT


def _centered_break(para: Sequence[_Line], line: _Line, gap: float, body: float) -> bool | None:
    """中央揃えの行がからむときの段落の切れ目。当てはまらなければ None。

    献辞や扉は行ごとに左端が違うので、字下げの規則では 1 行ずつ切れてしまう。左端の
    そろわない中央揃えの行どうしが本文の行間で並んでいれば、続ける。1 行だけの短い
    中央揃えの行 (「PROLOGUE」のような題) と、その下の字下げで始まる段落はつなげない。
    それ以外は、これまでの規則で決める。OCR の本では、引用やノンブルも中央揃えに
    見えることがあるので、切るほうには使わない。
    """
    if not para:
        return None
    last = para[-1]
    if line.centered and last.centered and abs(line.ind - last.ind) > INDENT:
        return False if 0 < gap <= TIGHT_FACTOR * body else None
    if len(para) == 1 and last.centered and last.short40 and line.ind > INDENT:
        return True
    return None


def _starts_new_page(para: Sequence[_Line], line: _Line, final: bool) -> bool:
    if final:
        return True
    if len(para) >= 2 and abs(line.ind - para[1].ind) <= INDENT:
        return False
    return line.ind > INDENT


def _make_seg(para: Sequence[_Line], section: str, hyphens: Hyphens) -> Seg | None:
    if len(para) >= 2 and all(r.short40 for r in para):
        kind, text = "verse", "\n".join(filter(None, (fix_text(r.text) for r in para)))
    else:
        text = fix_text(join_lines([r.text for r in para], hyphens))
        if len(para) >= 2 and min(r.ind for r in para) > INDENT:
            kind = "quote"
        else:
            kind = "note" if section == "notes" else "para"
    return Seg(kind, text, para[0].page, para[-1].page) if text else None


def _sunk(rows: Sequence[Row], pitch: float) -> int:
    """ページ先頭の「題」の行数を返す。題のあとに大きな空きがなければ 0。

    章や論文の最初のページは、短い題のあとを数行ぶん空けて本文を始めることが多い。
    文の途中で終わる行 (前のページから続く段落の最後) は題と見なさない。
    """
    last = min(MAX_TITLE_ROWS, len(rows) - MIN_BODY_ROWS)
    for k in range(1, last + 1):
        if rows[k - 1].y1 - rows[k].y1 <= SINK_FACTOR * pitch:
            continue
        chars = sum(len(despace(r.text)) for r in rows[:k])
        ends_like_prose = rows[k - 1].text.endswith((".", ",", ";"))
        return k if chars <= MAX_TITLE_CHARS and not ends_like_prose else 0
    return 0


class _Book:
    """ページを順に受け取り、セクションと段落を組み立てる。"""

    def __init__(self, body: float, hyphens: Hyphens) -> None:
        self.body = body
        self.hyphens = hyphens
        self.sections = [Section("front", "Front matter", False)]
        self.toc: list[str] = []
        self.para: list[_Line] = []
        self.in_heading = False

    def flush(self) -> None:
        if not self.para:
            return
        seg = _make_seg(self.para, self.sections[-1].slug, self.hyphens)
        if seg:
            self.sections[-1].segs.append(seg)
        self.para.clear()

    def add_page(self, page: CleanPage) -> None:
        metrics = _metrics(page.rows, self.body)
        start = self._open_section(page, metrics.pitch)
        if page.head:
            self._follow_head(page.head, page.page)
        self.in_heading = False
        prev: Row | None = None
        for row in page.rows[start:]:
            prev = self._add_row(row, prev, page.page, metrics)

    def _append(self, section: Section, page: int) -> None:
        self.flush()
        if section.slug in {s.slug for s in self.sections}:
            section.slug = f"{section.slug[:20]}_{len(self.sections)}"
        section.segs.append(Seg("heading", section.title, page, page))
        self.sections.append(section)

    def _open_section(self, page: CleanPage, pitch: float) -> int:
        """ページ先頭の見出しがセクションの始まりなら開き、使った行数を返す。"""
        rows = page.rows
        sunk = 0 if page.head else _sunk(rows, pitch)
        big = 0
        while big < len(rows) and rows[big].size >= self.body + HEADING_DELTA:
            big += 1
        n = max(sunk, big)
        if not n:
            return 0
        section = section_from(rows[:n], self.body, len(self.sections), bool(sunk))
        if section is None:
            return 0
        self._append(section, page.page)
        return n

    def _follow_head(self, head: str, page: int) -> None:
        section = back_matter(head)
        if section and section.slug != self.sections[-1].slug:
            self._append(section, page)
        self.sections[-1].heads[head] += 1

    def _add_row(self, row: Row, prev: Row | None, page: int, metrics: _Metrics) -> Row | None:
        """1 行を取り込む。次の行にとっての「直前の本文行」を返す。"""
        if row.size >= self.body + HEADING_DELTA:
            self._add_heading(fix_text(row.text), page)
            return None
        self.in_heading = False
        if BREAK_RE.match(row.text):
            self.flush()
            self.sections[-1].segs.append(Seg("break", "*", page, page))
            return None
        if self.sections[-1].slug == "contents":
            self.toc.append(row.text)
        line = _Line(
            text=row.text,
            ind=row.x0 - metrics.left,
            short15=row.x1 < metrics.right - 15,
            short40=row.x1 < metrics.right - 40,
            page=page,
            centered=_is_centered(row, metrics),
        )
        gap = prev.y1 - row.y1 if prev else 0.0
        brk = _centered_break(self.para, line, gap, self.body)
        if brk is None:
            brk = _starts_new(self.para, prev is not None, gap, line, metrics.pitch)
        if brk:
            self.flush()
        self.para.append(line)
        return row

    def _add_heading(self, text: str, page: int) -> None:
        self.flush()
        if self.in_heading:
            self.sections[-1].segs[-1].text += " " + text
        else:
            self.sections[-1].segs.append(Seg("heading", text, page, page))
        self.in_heading = True


def build(pages: Sequence[CleanPage], body: float) -> list[Section]:
    """クリーニング済みのページから、セクションとセグメントを組み立てる。

    Args:
        pages: clean の出力。
        body: 本文の文字サイズ (pt)。

    Returns:
        出てきた順のセクション。セグメントが 1 つもないものは含まない。
    """
    hyphens = Hyphens.survey([row.text for page in pages for row in page.rows])
    book = _Book(body, hyphens)
    for page in pages:
        if page.rows:
            book.add_page(page)
    book.flush()
    sections = [s for s in book.sections if s.segs]
    finish(sections, book.toc)
    return sections


def _insert_section(conn: sqlite3.Connection, book: str, order: int, section: Section) -> int:
    conn.execute(UPSERT_CHAPTER, (book, section.slug, order, section.title, int(section.translate)))
    rows = [
        (
            segment_id(book, section.slug, n),
            book,
            section.slug,
            n,
            seg.kind,
            seg.text,
            src_hash(seg.text),
            seg.page_from,
            seg.page_to,
        )
        for n, seg in enumerate(section.segs, 1)
    ]
    conn.executemany(INSERT_SEGMENT, rows)
    return len(rows)


def store(conn: sqlite3.Connection, book: str, sections: Sequence[Section]) -> int:
    """その本のセグメントを入れ替える。

    章の ``translate`` フラグと要約は、同じ slug の章がすでにあれば引き継ぐ。
    訳文 (translations) には触れない。ID がずれた訳文は、原文のハッシュが
    同じなら :func:`ir1s.translate.reuse` で使い回される。

    Returns:
        入れたセグメントの数。
    """
    with conn:
        conn.execute("delete from segments where book_id = ?", (book,))
        count = sum(_insert_section(conn, book, n, s) for n, s in enumerate(sections))
        conn.execute(DROP_EMPTY_CHAPTERS, {"book": book})
    return count
