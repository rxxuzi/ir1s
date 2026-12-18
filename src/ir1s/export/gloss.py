"""原語の併記。用語集で ``gloss`` を指定した語に、書き出すときに原語を添える。

訳すときにモデルに添えさせると、段落ごとに独立して訳しているので「ここが初出か」が
分からず、付いたり付かなかったりする。そこで訳文には原語を入れさせず、書き出しの
ときに機械的に添える。添え方を変えても、訳し直す必要がない。

添える条件:

- その語が原文に出てきて、指定の訳語が訳文にある。
- ``gloss: first`` なら、章の中で最初の 1 回だけ。``always`` なら、出てくる段落ごとに 1 回。
- 添える原語は、ふつうは本の言語での形。``gloss_lang`` があれば、その言語での形
  (英訳から訳していても「現実界（le réel）」と添えられる)。
- 見出しには添えない。

長い語を先に当てる。``desiring-machine`` (欲望する機械) の中の ``machine`` (機械) を、
別の語として数えないため。
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence

from ..glossary import Entry, Glossary
from . import ExChapter, ExSeg, Mark

GLOSS_KINDS = frozenset({"para", "quote", "verse", "note"})

type Span = tuple[int, int]


def _claim(spans: Iterable[Span], taken: list[Span]) -> Span | None:
    """まだ取られていない範囲をすべて取り、そのうち最初のものを返す。"""
    first = None
    for start, end in spans:
        if all(end <= a or b <= start for a, b in taken):
            taken.append((start, end))
            first = first or (start, end)
    return first


def _present(src: str, entries: Sequence[Entry]) -> list[Entry]:
    """原文に出てくる項目。長い語に含まれる短い語は数えない。"""
    taken: list[Span] = []
    by_length = sorted(entries, key=lambda e: len(e.src), reverse=True)
    return [e for e in by_length if _claim((m.span() for m in e.pattern.finditer(src)), taken)]


def _glossed(tgt: str, end: int, src: str) -> bool:
    """訳文がすでに「訳語（原語）」の形になっているか。"""
    rest = tgt[end : end + len(src) + 1]
    return rest[:1] in "（(" and rest[1:].lower() == src.lower()


def _marks(seg: ExSeg, entries: Sequence[Entry], seen: set[str]) -> list[Mark]:
    tgt = seg.tgt or ""
    taken: list[Span] = []
    marks = []
    for entry in sorted(_present(seg.src, entries), key=lambda e: len(e.tgt), reverse=True):
        spot = _claim((m.span() for m in re.finditer(re.escape(entry.tgt), tgt)), taken)
        wanted = entry.gloss == "always" or (entry.gloss == "first" and entry.id not in seen)
        if spot is None or not wanted:
            continue
        seen.add(entry.id)
        if not _glossed(tgt, spot[1], entry.gloss_src):
            marks.append(Mark(*spot, entry.gloss_src))
    return sorted(marks, key=lambda m: m.start)


def annotate(chapters: Sequence[ExChapter], glossary: Glossary) -> None:
    """各セグメントの ``marks`` に、原語を添える場所を入れる。

    Args:
        chapters: :func:`ir1s.export.load` で読んだセクション。
        glossary: その本の用語集。確定した項目 (``locked``) だけを使う。
    """
    entries = glossary.locked
    if all(e.gloss == "never" for e in entries):
        return
    for chapter in chapters:
        seen: set[str] = set()
        for seg in chapter.segs:
            if seg.tgt and seg.kind in GLOSS_KINDS:
                seg.marks = _marks(seg, entries, seen)


def pieces(tgt: str, marks: Sequence[Mark]) -> list[tuple[str, str | None]]:
    """訳文を (文字列, 添える原語) の列に分ける。原語を添えない部分は None。"""
    out: list[tuple[str, str | None]] = []
    at = 0
    for mark in marks:
        out += [(tgt[at : mark.start], None), (tgt[mark.start : mark.end], mark.src)]
        at = mark.end
    out.append((tgt[at:], None))
    return [(text, src) for text, src in out if text]


def inline(tgt: str, marks: Sequence[Mark]) -> str:
    """原語を「訳語（原語）」の形で入れた訳文。"""
    return "".join(f"{text}（{src}）" if src else text for text, src in pieces(tgt, marks))
