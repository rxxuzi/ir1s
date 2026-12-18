"""品質検査。ルールで引っかかった訳文に ``flagged`` の印をつける。

ルール:

- ``untranslated`` 訳文に英語が 4 語以上続いている。または、小文字の英単語
  (5 文字以上) が 1 つ残っている。括弧の中 (原語の併記、参照記号、訳注) は
  数えない。文献情報のある段落 (注) は、原文のまま残す決まりなので検査しない。
- ``meta`` 断り文、説明、タグなど、訳文以外の文が混じっている。
- ``glossary`` 確定した用語が原文にあるのに、指定の訳語が訳文にない。
- ``avoid`` 確定した用語が原文にあり、用語集で「使わない」とした訳語が訳文にある。
- ``length`` 訳文の長さが、同じ章の中央値から大きく外れている。

何度実行しても同じ結果になる。人が確定した訳 (``accepted``) は検査しない。
"""

from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from collections.abc import Sequence
from statistics import median

from .db import now
from .glossary import Entry, Glossary

RATIO_FACTOR = 2.5  # 章の中央値からこの倍率を超えて長い・短い訳は疑う
RATIO_MIN_WORDS = 8  # これより短い原文は、長さの比がぶれるので検査しない
RATIO_MIN_SAMPLES = 5  # 章の標本がこれより少なければ、中央値を出さない
_ANNOTATION = re.compile(r"[（(\[【][^）)\]】]*[）)\]】]")
_ASCII_RUN = re.compile(r"(?:[A-Za-z][A-Za-z'’-]*[\s,;:]+){3}[A-Za-z]")
# AI や DNA のような略語、数式の u や Au は当たらない
_STRAY = re.compile(r"(?<![A-Za-z'’-])[a-z]{5,}(?![A-Za-z'’-])")
_BIBLIO = re.compile(
    r"\b(?:ibid|op\. ?cit|pp?\. ?\d|trans\.|eds?\.|vol\. ?\d|[A-Z][a-z]+: [A-Z][\w .&]+, \d{4})"
)
_META = re.compile(
    r"申し訳|翻訳者注|以下(?:は|に).{0,10}(?:翻訳|訳文)|Here is|As an AI"
    r"|</?(?:translation|source|context|summary|glossary)"
)

TO_CHECK = """
select
  t.segment_id,
  t.attempt,
  t.tgt,
  s.src,
  s.chapter
from current_translations as t
inner join segments as s on t.segment_id = s.id
where s.book_id = ? and t.status in ('done', 'flagged')
"""
INSERT_FINDING = """
insert into qa_findings (segment_id, attempt, rule, detail, created_at)
values (?, ?, ?, ?, ?)
"""


def ratio(src: str, tgt: str) -> float:
    """長さの比 (訳文の文字数 ÷ 原文の語数)。"""
    return len(tgt) / max(1, len(src.split()))


def _terms(src: str, tgt: str, locked: Sequence[Entry]) -> list[tuple[str, str]]:
    present = [e for e in locked if e.pattern.search(src)]
    # 原文にある用語の、指定どおりの訳語は先に取り除く。「現実界」の中の「現実」や、
    # 同じ段落の reality にあてた「現実」を、the Real の誤訳と数えないため
    rest = tgt
    for entry in sorted(present, key=lambda e: len(e.tgt), reverse=True):
        rest = rest.replace(entry.tgt, "")
    # 原文のまま残した文献情報の中の語 (論文名の Instincts) は、訳語がなくてよい
    kept = _BIBLIO.search(_ANNOTATION.sub("", src)) is not None
    findings = []
    for entry in present:
        if entry.tgt not in tgt and not (kept and entry.pattern.search(tgt)):
            findings.append(("glossary", f"{entry.src} → {entry.tgt} not used"))
        used = [word for word in entry.avoid if word in rest]
        if used:
            findings.append(("avoid", f"{entry.src}: {'、'.join(used)} used (use {entry.tgt})"))
    return findings


def check(
    src: str, tgt: str, locked: Sequence[Entry], chapter_median: float | None
) -> list[tuple[str, str]]:
    """1 つの訳文を検査する。

    Args:
        src: 原文。
        tgt: 訳文。
        locked: 確定した用語。
        chapter_median: 同じ章の長さの比の中央値。None なら長さは検査しない。

    Returns:
        (ルール名, 説明) の列。問題がなければ空。
    """
    findings = []
    bare = _ANNOTATION.sub("", tgt)
    left = _ASCII_RUN.search(bare) or _STRAY.search(bare)
    if left and not _BIBLIO.search(_ANNOTATION.sub("", src)):
        findings.append(("untranslated", f"left in English: {left.group(0)[:40]}"))
    if _META.search(tgt):
        findings.append(("meta", "text other than the translation (refusal, commentary or tags)"))
    findings += _terms(src, tgt, locked)
    if chapter_median and len(src.split()) >= RATIO_MIN_WORDS:
        value = ratio(src, tgt)
        if not chapter_median / RATIO_FACTOR <= value <= chapter_median * RATIO_FACTOR:
            findings.append(
                ("length", f"length ratio {value:.1f} (chapter median {chapter_median:.1f})")
            )
    return findings


def _medians(rows: Sequence[sqlite3.Row]) -> dict[str, float]:
    """章ごとの長さの比の中央値。短い段落と、標本の少ない章は除く。"""
    by_chapter: dict[str, list[float]] = defaultdict(list)
    for row in rows:
        if len(row["src"].split()) >= RATIO_MIN_WORDS:
            by_chapter[row["chapter"]].append(ratio(row["src"], row["tgt"]))
    return {ch: median(v) for ch, v in by_chapter.items() if len(v) >= RATIO_MIN_SAMPLES}


def _record(conn: sqlite3.Connection, row: sqlite3.Row, findings: list[tuple[str, str]]) -> None:
    key = (row["segment_id"], row["attempt"])
    conn.execute("delete from qa_findings where segment_id = ? and attempt = ?", key)
    conn.executemany(INSERT_FINDING, [(*key, rule, detail, now()) for rule, detail in findings])
    conn.execute(
        "update translations set status = ? where segment_id = ? and attempt = ?",
        ("flagged" if findings else "done", *key),
    )


def run(conn: sqlite3.Connection, book: str, glossary: Glossary) -> tuple[int, int]:
    """その本の、いま使っている訳文をすべて検査する。

    問題があれば ``flagged`` に、なければ ``done`` に戻す。見つけた問題は
    qa_findings に入れ直す。

    Returns:
        (検査した数, ``flagged`` にした数)。
    """
    rows = conn.execute(TO_CHECK, (book,)).fetchall()
    medians = _medians(rows)
    locked = glossary.locked
    flagged = 0
    with conn:
        for row in rows:
            findings = check(row["src"], row["tgt"], locked, medians.get(row["chapter"]))
            _record(conn, row, findings)
            flagged += bool(findings)
    return len(rows), flagged
