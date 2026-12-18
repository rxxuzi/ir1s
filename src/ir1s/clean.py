"""クリーニング: 断片を行にまとめ、柱とページ番号を外し、OCR 由来の空白を直す。

ここで直すのは、機械的に確実に直せるものだけ。語の途中に入った余計な空白
(``u tter``) は辞書なしでは直せないので、翻訳のときに LLM に読み替えさせる。

行末のハイフンは、語を切った跡 (``inhu-`` + ``manity``) と複合語のハイフン
(``desiring-`` + ``machines``) の 2 通りがある。辞書を持たないので、同じ本の中の
ほかの場所での書かれ方から見分ける (:class:`Hyphens`)。
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from .models import CleanPage, Line, PageDump, Row

SOFT_HYPHEN = "\u00ad"
ROW_TOLERANCE = 2.5  # 同じ行と見なす高さの差 (pt)
HEAD_ZONE = 0.90  # ページの高さのこの割合より上が、柱のある帯
FOOT_ZONE = 0.08  # この割合より下が、ノンブルのある帯
HEADING_DELTA = 1.0  # 本文よりこれだけ (pt) 大きい行は見出しなので、柱と見なさない
HEAD_SMALLER_BY = 0.5  # 柱は本文よりこれだけ (pt) 小さい
HEAD_MIN_PAGES = 2  # このページ数以上で柱だった文字列は、文字サイズに関係なく柱と見なす
MAX_HEAD_WORDS = 8  # 柱と見なす行の語数の上限 (ページ番号を除く)
HEAD_MIN_CHARS = 4  # 短すぎる文字列は、偶然の一致を避けるため対象にしない

BREAK_MIN = 5  # 語を切った跡がこの数以上確かめられたら、行末で語を切る組版と見なす
BREAK_RATIO = 2  # かつ、確かめられた複合語のこの倍以上あること

_ARABIC = re.compile(r"^\d+$")
# "civil" のような、ローマ数字の文字だけでできた単語を数字と見なさないための厳密な形
_ROMAN = re.compile(r"^(?=[ivxlc])c{0,3}(?:xc|xl|l?x{0,3})(?:ix|iv|v?i{0,3})$")


def norm_ws(text: str) -> str:
    """NFC に正規化し、連続する空白を 1 つにまとめる。"""
    return " ".join(unicodedata.normalize("NFC", text).split())


def despace(text: str) -> str:
    """英数字だけを小文字で残す。字間が割れた文字列どうしを比べるために使う。"""
    return re.sub(r"[^a-z0-9]", "", text.lower())


def is_folio(token: str) -> bool:
    """ページ番号に見えるか (アラビア数字か、小文字のローマ数字)。"""
    return bool(_ARABIC.match(token) or _ROMAN.match(token))


def strip_folio(text: str) -> str:
    """柱の両端からページ番号を外す。

    OCR で割れた番号 (``xvi i i``、``1 86``) も外す。番号だけの行は空文字列になる。
    """
    tokens = text.split()
    while tokens and is_folio(tokens[0]):
        tokens.pop(0)
    while tokens and is_folio(tokens[-1]):
        tokens.pop()
    return " ".join(tokens)


def _row(group: list[Line]) -> Row | None:
    group.sort(key=lambda ln: ln.x0)
    text = norm_ws(" ".join(ln.text for ln in group))
    if not text:
        return None
    longest = max(group, key=lambda ln: len(ln.text))
    return Row(
        x0=min(ln.x0 for ln in group),
        x1=max(ln.x1 for ln in group),
        y1=max(ln.y1 for ln in group),
        size=longest.size,
        text=text,
    )


def merge_rows(lines: Iterable[Line]) -> list[Row]:
    """同じ高さにある断片を、左から順につないで 1 行にする。

    OCR 済みの PDF では 1 行がいくつかの断片に分かれていることがある。
    高さの差が ``ROW_TOLERANCE`` pt 以内なら同じ行と見なす。

    Returns:
        上から順に並んだ行。空の行は含まない。
    """
    groups: list[list[Line]] = []
    for line in sorted(lines, key=lambda ln: (-ln.y1, ln.x0)):
        if groups and abs(groups[-1][0].y1 - line.y1) <= ROW_TOLERANCE:
            groups[-1].append(line)
        else:
            groups.append([line])
    return [row for row in map(_row, groups) if row]


def body_size(lines: Iterable[Line | Row]) -> float:
    """本文の文字サイズ (pt)。文字数で重みをつけた最頻値。

    見出しや柱を「本文より大きい・小さい」で見分けるための基準になる。
    """
    counts: Counter[float] = Counter()
    for line in lines:
        counts[round(line.size, 1)] += len(line.text)
    return counts.most_common(1)[0][0] if counts else 10.0


def clean_page(page: PageDump, body: float) -> CleanPage:
    """1 ページから柱とノンブルを外す。

    ページの上 10% にある本文より小さい文字を柱、下 8% にある数字だけの行を
    ノンブルと見なす。章の先頭ページの「Chapter 1」は本文より大きいので残る。

    Args:
        page: ingest の出力。
        body: 本文の文字サイズ (:func:`body_size`)。
    """
    head_parts: list[str] = []
    rows: list[Row] = []
    for row in merge_rows(page.lines):
        if row.y1 > page.height * HEAD_ZONE and row.size < body - HEAD_SMALLER_BY:
            head_parts.append(row.text)
        elif row.y1 >= page.height * FOOT_ZONE or strip_folio(row.text):
            rows.append(row)
    head = strip_folio(" ".join(head_parts)) or None
    return CleanPage(page=page.page, width=page.width, height=page.height, head=head, rows=rows)


def _in_margin(page: CleanPage, row: Row, body: float) -> bool:
    """上下の余白にある、本文より大きくない行か。章の見出し (「Chapter 1」) は除く。"""
    in_zone = row.y1 > page.height * HEAD_ZONE or row.y1 < page.height * FOOT_ZONE
    return in_zone and row.size < body + HEADING_DELTA


def _folio_line(text: str) -> bool:
    """ページ番号のついた短い行か (``THE ARTICLE TITLE 4 7 3``、``472 JOURNAL NAME``)。"""
    rest = strip_folio(text)
    return bool(rest) and rest != text and len(rest.split()) <= MAX_HEAD_WORDS


def _strip_known_heads(page: CleanPage, keys: set[str], body: float) -> CleanPage:
    found = [
        r for r in page.rows if _in_margin(page, r, body) and despace(strip_folio(r.text)) in keys
    ]
    if not found:
        return page
    rows = [r for r in page.rows if r not in found]
    head = page.head or strip_folio(" ".join(r.text for r in found)) or None
    return page.model_copy(update={"head": head, "rows": rows})


def _recurring(pages: Sequence[CleanPage], body: float) -> set[str]:
    """2 ページ以上に出てくる柱の文字列 (比較用のキー)。

    文字サイズで見つけた柱に加えて、上下の余白にあるページ番号つきの短い行も数える。
    雑誌の論文は、柱をページの下に置くことがあるため。
    """
    counts = Counter(despace(p.head) for p in pages if p.head)
    for page in pages:
        margins = {
            despace(strip_folio(r.text))
            for r in page.rows
            if _in_margin(page, r, body) and _folio_line(r.text)
        }
        counts.update(margins)
    return {key for key, n in counts.items() if n >= HEAD_MIN_PAGES and len(key) >= HEAD_MIN_CHARS}


def clean_pages(pages: Sequence[PageDump]) -> tuple[list[CleanPage], float]:
    """全ページをクリーニングする。(ページの列, 本文の文字サイズ) を返す。

    OCR 済みの PDF では文字サイズが行ごとにぶれて、柱が本文と同じ大きさに見える
    ことがある。そこで 2 回に分けて外す。まず文字サイズで柱を見つけ、次に、
    2 ページ以上で柱だった文字列と同じ余白の行を、大きさに関係なく柱として外す。
    """
    body = body_size(line for page in pages for line in page.lines)
    cleaned = [clean_page(p, body) for p in pages]
    keys = _recurring(cleaned, body)
    return [_strip_known_heads(p, keys, body) for p in cleaned], body


_WORD = re.compile(r"[^\W\d_]+")
_COMPOUND = re.compile(r"[^\W\d_]+-[^\W\d_]+")
_LEFT = re.compile(r"(?<![^\W_])([^\W\d_]+)-$")
_RIGHT = re.compile(r"[^\W\d_]+")


def _halves(line: str, following: str) -> tuple[str, str] | None:
    """行末のハイフンをはさんだ左右の断片。語の途中で切れた形でなければ None。"""
    left, right = _LEFT.search(line), _RIGHT.match(following)
    if not left or not right:
        return None
    a, b = left.group(1), right.group(0)
    # 実験的なテクストの "sCRAmbhng" のような崩れた語には手を出さない
    if len(a) < 2 or len(b) < 2 or not a[1:].islower() or not b.islower():
        return None
    return a, b


@dataclass
class Hyphens:
    """行末のハイフンが語を切った跡かどうかを、同じ本の書かれ方から見分ける。

    Attributes:
        words: 行の途中に出てくる語と、その回数 (小文字)。
        compounds: 行の途中に出てくるハイフンつきの語と、その回数 (小文字)。
        splits_words: この本が、行末で語を切る組版か。:meth:`survey` が決める。
    """

    words: Counter[str] = field(default_factory=Counter)
    compounds: Counter[str] = field(default_factory=Counter)
    splits_words: bool = False

    @classmethod
    def survey(cls, rows: Sequence[str]) -> Hyphens:
        """本のすべての行から、語とハイフンつきの語を数える。

        行末のハイフンにかかる断片 (``inhu-`` と次の行の ``manity``) は、語として数えない。
        """
        found = cls()
        pairs: list[tuple[str, str]] = []
        after_break = False
        for i, text in enumerate(rows):
            pair = _halves(text, rows[i + 1]) if i + 1 < len(rows) else None
            tokens = _WORD.findall(text)[int(after_break) : -1 if pair else None]
            found.words.update(t.lower() for t in tokens)
            found.compounds.update(m.lower() for m in _COMPOUND.findall(text))
            if pair:
                pairs.append(pair)
            after_break = pair is not None
        found._judge(pairs)
        return found

    def _judge(self, pairs: Sequence[tuple[str, str]]) -> None:
        keys = [(a.lower(), b.lower()) for a, b in pairs]
        kept = sum(1 for a, b in keys if self.compounds[f"{a}-{b}"])
        joined = sum(1 for a, b in keys if not self.compounds[f"{a}-{b}"] and self.words[a + b])
        self.splits_words = joined >= BREAK_MIN and joined >= BREAK_RATIO * kept

    def is_break(self, left: str, right: str) -> bool:
        """``left-`` + ``right`` を、ハイフンを消してつないでよいか。

        1. ハイフンつきの形が行の途中にもあれば、複合語なので残す (``self-organizing``)。
        2. つないだ形が行の途中にあれば、つなぐ (``deterri-torialization``)。
        3. どちらもなければ、行末で語を切る組版の本に限り、左右の断片がどちらも
           単独の語として出てこないときだけつなぐ (``inhu-manity``)。
        """
        a, b = left.lower(), right.lower()
        if self.compounds[f"{a}-{b}"]:
            return False
        if self.words[a + b]:
            return True
        return self.splits_words and not self.words[a] and not self.words[b]


def join_lines(texts: Sequence[str], hyphens: Hyphens | None = None) -> str:
    """行をつないで段落にする。

    行末がソフトハイフンなら語をつなぎ直す (``pseudo-com`` + ``munication``)。
    行末が語に続くハイフンなら、空白なしでつなぐ。ハイフンは、語を切った跡だと
    見分けられたときだけ消し (``inhu-`` + ``manity``)、そうでなければ残す
    (``flood-`` + ``gates``)。

    Args:
        texts: 段落の行。
        hyphens: 本全体の調査結果。None なら、行末のハイフンはすべて残す。
    """
    out = ""
    for text in texts:
        if not out:
            out = text
        elif out.endswith(SOFT_HYPHEN):
            out = out[:-1] + text
        elif re.search(r"\w-$", out) and text[:1].islower():
            pair = _halves(out, text) if hyphens else None
            out = (out[:-1] if pair and hyphens and hyphens.is_break(*pair) else out) + text
        else:
            out += " " + text
    return out


def fix_text(text: str) -> str:
    """OCR 由来の空白のうち、確実に直せるものを直す。

    句読点の前の空白、括弧の内側の空白、``. . .`` と割れた省略記号を直し、
    残ったソフトハイフンを消す。
    """
    text = text.replace(SOFT_HYPHEN, "")
    text = re.sub(r"\s*\.(?:\s+\.)+", " ...", text)
    text = re.sub(r"\s+([,;:!?])", r"\1", text)
    text = re.sub(r"\s+\.(?!\.)", ".", text)
    text = re.sub(r"([(\[])\s+", r"\1", text)
    text = re.sub(r"\s+([)\]])", r"\1", text)
    return norm_ws(text)
