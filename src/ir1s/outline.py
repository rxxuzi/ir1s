"""セクション (章や論文) の名前、題、訳すかどうかの既定を決める。

セクションの slug は ID の一部になる:

- ``chNN`` 「Chapter N」の見出しがある章。
- ``preface``、``notes``、``contents`` など、見出しだけで分かるもの (:data:`KNOWN`)。
- 題から作った名前 (``notes_on_method`` など)。論文集の各論文がこれになる。
- ``sNN`` 本文とは見なさなかったもの (扉、奥付、図版など)。既定では訳さない。
- ``front`` 最初の見出しより前。

題は、目次と柱にきれいな形があればそれを使う。見出しそのものは OCR で字間が
割れやすい (``D e l i ghted to D eath``) ため。
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from itertools import pairwise

from .clean import despace, fix_text
from .models import Row

SECTION_DELTA = 3.0  # ページ先頭で本文よりこれだけ (pt) 大きい見出しは、新しいセクション
MIN_HEAD_PAGES = 2  # 柱のあるページがこれだけあれば、本文と見なして訳す
MIN_WORDS = 1000  # 柱がなくても、これだけ語数があれば訳す
MIN_WORDS_NO_HEADS = 300  # 柱が 1 つもない PDF (論文 1 本など) で、訳す対象にする語数
MIN_KEY = 4  # これより短い題は、偶然の一致を避けるため目次から探さない

# OCR で字間が割れた "C hapter 1 0" も拾う
CHAPTER_RE = re.compile(r"^c\s*h\s*a\s*p\s*t\s*e\s*r\s+((?:\d\s*)+|[ivxlc]+)$", re.IGNORECASE)
CHAPTER_SLUG = re.compile(r"^ch\d{2,}$")
_NOTE_MARK = re.compile(r"\s\d{1,3}$")
_GLUED = re.compile(r"[a-z][A-Z]")
_ROMAN = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100}
# OCR が取り違えやすい文字 (l と I、1 と I、0 と O) を同じものとして比べる
_CONFUSABLE = str.maketrans("l10", "iio")

# 見出しだけで判断できるセクション: (表示名, 既定で訳すか)
KNOWN: dict[str, tuple[str, bool]] = {
    "preface": ("Preface", True),
    "foreword": ("Foreword", True),
    "introduction": ("Introduction", True),
    "prologue": ("Prologue", True),
    "epilogue": ("Epilogue", True),
    "conclusion": ("Conclusion", True),
    "afterword": ("Afterword", True),
    "postscript": ("Postscript", True),
    "appendix": ("Appendix", True),
    "notes": ("Notes", True),
    "contents": ("Contents", False),
    "acknowledgements": ("Acknowledgements", False),
    "acknowledgments": ("Acknowledgments", False),
    "abbreviations": ("Abbreviations", False),
    "referencecodes": ("Reference codes", False),
    "listofsources": ("List of sources", False),
    "bibliography": ("Bibliography", False),
    "references": ("References", False),
    "index": ("Index", False),
    "nameindex": ("Name index", False),
    "subjectindex": ("Subject index", False),
    "indexofnames": ("Index of names", False),
    "indexofsubjects": ("Index of subjects", False),
}


@dataclass
class Seg:
    """1 つのセグメント (段落、見出し、区切り)。

    Attributes:
        kind: 種類。:mod:`ir1s.structure` の説明を参照。
        text: 原文。``verse`` だけ改行を含む。
        page_from: 始まりのページ (PDF の中での番号)。
        page_to: 終わりのページ。
    """

    kind: str
    text: str
    page_from: int
    page_to: int


@dataclass
class Section:
    """章、論文、または前付け・後付けのひとまとまり。

    Attributes:
        slug: ID に使う名前。モジュールの説明を参照。
        title: 表示用の題。
        translate: 既定で訳す対象にするか。
        segs: セグメント。``front`` 以外は、先頭が題の ``heading``。
        heads: このセクションのページに出てきた柱と、その回数。
    """

    slug: str
    title: str
    translate: bool
    segs: list[Seg] = field(default_factory=list)
    heads: Counter[str] = field(default_factory=Counter)


def _loose(text: str) -> str:
    return despace(text).translate(_CONFUSABLE)


def _chapter_number(raw: str) -> int:
    digits = re.sub(r"\s", "", raw)
    if digits.isdigit():
        return int(digits)
    total = 0
    for a, b in pairwise([*(_ROMAN[c] for c in digits.lower()), 0]):
        total += -a if a < b else a
    return total


def section_from(lead: Sequence[Row], body: float, n: int, sunk: bool) -> Section | None:
    """ページ先頭の見出しの行から、新しいセクションを作る。

    Args:
        lead: ページ先頭の見出しの行。
        body: 本文の文字サイズ (pt)。
        n: これまでのセクションの数。仮の slug (``sNN``) に使う。
        sunk: 題のあとに大きな空きがあったか。あれば、文字の大きさに関係なく
            セクションの始まりと見なす。

    Returns:
        新しいセクション。ただの小見出しなら None。
    """
    match = CHAPTER_RE.match(lead[0].text)
    if match:
        number = _chapter_number(match.group(1))
        title = fix_text(" ".join(r.text for r in lead[1:])) or f"Chapter {number}"
        return Section(f"ch{number:02d}", title, True)
    if not sunk and max(r.size for r in lead) < body + SECTION_DELTA:
        return None
    title = fix_text(" ".join(r.text for r in lead))
    key = despace(title)
    if key in KNOWN:
        nice, translate = KNOWN[key]
        return Section(key, nice, translate)
    return Section(f"s{n:02d}", title, False)


def back_matter(head: str) -> Section | None:
    """柱が後付け (索引、文献など) を示していれば、そのセクションを作る。

    索引には題の見出しがなく、柱にしか名前が出ない本がある。
    """
    key = despace(head)
    if key in KNOWN and not KNOWN[key][1]:
        return Section(key, KNOWN[key][0], False)
    return None


@dataclass(frozen=True)
class _Toc:
    """目次のページの文字列と、その中から題を探すための索引。

    目次は項目の組み方 (字下げ、ページ番号の位置、折り返し) が本ごとに違うので、
    項目には分けない。全体を 1 本の文字列につなぎ、比較用のキーが現れる場所を
    探して、元の文字列のその範囲を題として取り出す。

    Attributes:
        text: 目次の行を空白でつないだもの。
        loose: text を比較用のキーにしたもの。
        origin: loose の各文字が、text の何文字目から来たか。
    """

    text: str
    loose: str
    origin: list[int]

    @classmethod
    def of(cls, lines: Sequence[str]) -> _Toc:
        text = " ".join(lines)
        kept = [(i, _loose(ch)) for i, ch in enumerate(text)]
        origin = [i for i, key in kept if key]
        return cls(text, "".join(key for _, key in kept), origin)

    def find(self, key: str) -> str | None:
        at = self.loose.find(key) if len(key) >= MIN_KEY else -1
        if at < 0:
            return None
        start, end = self.origin[at], self.origin[at + len(key) - 1] + 1
        while start > 0 and not self.text[start - 1].isspace():
            start -= 1
        while end < len(self.text) and not self.text[end].isspace():
            end += 1
        title = _tidy(fix_text(self.text[start:end]))
        # 語の途中に当たっただけ (notes と footnotes) なら採らない
        return title if _loose(title) == key else None


def _head_titles(section: Section, book_key: str) -> dict[str, str]:
    """柱から {比較用のキー: いちばん字間が割れていない形} を作る。書名の柱は除く。"""
    variants: dict[str, list[str]] = {}
    for head in section.heads:
        key = _loose(head)
        if key and key != book_key:
            variants.setdefault(key, []).append(head)
    return {key: min(forms, key=lambda v: (v.count(" "), v)) for key, forms in variants.items()}


def _clean_title(section: Section, toc: _Toc, book_key: str) -> str | None:
    """目次か柱にある、同じ題のきれいな形。なければ None。"""
    # 見出しの末尾に残る数字は注番号のことがあるので、外した形でも探す
    keys = [_loose(section.title), _loose(_NOTE_MARK.sub("", section.title))]
    heads = _head_titles(section, book_key)
    found = [*map(toc.find, keys), *map(heads.get, keys)]
    hits = [title for title in found if title]
    return min(hits, key=_ocr_damage) if hits else None


def _ocr_damage(title: str) -> int:
    """題の傷み具合。字間が割れた 1 文字の語と、語がくっついた跡 (``DeadGod``) を数える。

    柱によくある全部大文字の形は、読めるが題としては崩れているので 1 点とする。
    """
    return sum(len(w) == 1 for w in title.split()) + len(_GLUED.findall(title)) + title.isupper()


def _tidy(title: str) -> str:
    """題にだけかける OCR の手直し (``S ystem`` → ``System``、``Editors ' `` → ``Editors' ``)。

    1 文字の大文字のあとに小文字が続く形をつなぐ。A と I は単語として現れるので触らない。
    """
    title = re.sub(r"\b([B-HJ-Z]) (?=[a-z])", r"\1", title)
    return re.sub(r"(\w) ' ", r"\1' ", title)


def _words(section: Section) -> int:
    return sum(len(s.text.split()) for s in section.segs if s.kind not in ("heading", "break"))


def _worth(section: Section, any_heads: bool) -> bool:
    """名前の分からないセクションを、本文と見なして訳すか。

    本文のページには柱があり、扉や奥付にはない、という組版の習慣を使う。
    """
    if not any_heads:
        return _words(section) >= MIN_WORDS_NO_HEADS
    return sum(section.heads.values()) >= MIN_HEAD_PAGES or _words(section) >= MIN_WORDS


def _slug(title: str, used: set[str], n: int) -> str:
    words = re.findall(r"[a-z0-9]+", title.lower())
    garbled = sum(len(w) == 1 for w in words) > len(words) / 2
    slug = ("" if garbled else "_").join(words)[:24].strip("_") or f"s{n:02d}"
    if slug in used or slug in KNOWN or CHAPTER_SLUG.match(slug):
        slug = f"{slug[:20]}_{n}"
    used.add(slug)
    return slug


def finish(sections: Sequence[Section], toc_lines: Sequence[str]) -> None:
    """組み立て終わったセクションの題、slug、訳すかどうかを決める。

    章 (``chNN``) と :data:`KNOWN` のセクションは、題をきれいにするだけで、
    slug と訳すかどうかは変えない。それ以外は :func:`_worth` で本文かどうかを
    判断し、本文なら題から slug を作る。

    Args:
        sections: 出てきた順のセクション。その場で書き換える。
        toc_lines: 目次のページの行。
    """
    toc = _Toc.of(toc_lines)
    totals = Counter(_loose(head) for s in sections for head in s.heads.elements())
    # いちばん多い柱は書名 (偶数ページの柱) と見なして、題の候補から外す
    book_key = totals.most_common(1)[0][0] if totals else ""
    any_heads = bool(totals)
    used = {s.slug for s in sections}
    for n, section in enumerate(sections):
        if section.slug in KNOWN:
            continue
        named = section.slug != "front"
        title = _clean_title(section, toc, book_key) if named else None
        if title:
            section.title = section.segs[0].text = title
        if CHAPTER_SLUG.match(section.slug):
            continue
        section.translate = _worth(section, any_heads)
        if named and section.translate:
            used.discard(section.slug)
            section.slug = _slug(section.title, used, n)
