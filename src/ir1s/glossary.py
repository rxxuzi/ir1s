"""用語集。YAML が正本で、全体 → 著者 → 本の順に重ね、狭い層が勝つ。

置き場所::

    glossary/
      global.yaml           哲学の一般語
      authors/deleuze_guattari.yaml     著者・学派ごと
      books/ao.yaml     その本だけの語と、重ねる層の指定

1 項目は「ひとつの概念」で、訳語と、各言語での呼び名を持つ。英語の本だけなら
``src`` で足りる::

    terms:
      - src: machinic
        tgt: 機械状
        status: locked
        variants: [machinically]
        distinguish: [mechanism]     # 訳語を分ける相手 (id)
        gloss: first                 # 書き出すとき、章の初出に原語を添える

原書と英訳の両方から訳す著者は、``terms`` に言語ごとの形を並べる::

      - id: real
        ja: 現実界
        status: locked
        terms:
          fr: [le réel, réel]
          en: [the Real]
        case: true                   # 大文字小文字を区別する
        avoid: [実在界]               # 使わない訳語
        distinguish: [reality]
        gloss: first
        gloss_lang: fr               # 英訳から訳していても、添える原語は仏語

読み込むときに、訳している本の言語 (``books.lang``) の形だけを取り出す。その言語の
形がない項目は、その本では使わない。

同じ ``id`` (省いたときは ``src`` の小文字) が複数の層にあれば、後の層が勝つ。
本のファイルには ``layers`` (重ねる層) と、``providers: [local]`` のように原文を
送ってよいプロバイダも書ける。

プロンプトに入れるのは ``status: locked`` の語だけ。``candidate`` は 2 人が決めるまで
どこにも使わない。``gloss`` は訳し方に関わらないので、変えても用語集の版
(:attr:`Glossary.version`) は変わらない。
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path

import yaml

from .models import GlossaryFile, Term

LAYER_RE = re.compile(r"^[a-z0-9_]+(?:/[a-z0-9_]+)?$")


class GlossaryError(ValueError):
    """用語集のファイルや層の名前が正しくない。"""


def _load(root: Path, layer: str) -> GlossaryFile:
    # 層の名前はファイルパスになるので、形を限定して外のファイルを読ませない
    if not LAYER_RE.fullmatch(layer):
        raise GlossaryError(f"invalid layer name: {layer!r}")
    path = root / f"{layer}.yaml"
    if not path.is_file():
        return GlossaryFile()
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    try:
        return GlossaryFile.model_validate(data)
    except ValueError as exc:
        raise GlossaryError(f"{path.name}: {exc}") from None


def _form_regex(form: str, case: bool) -> str:
    # 大文字小文字を区別するときも、文頭の "The Real" は拾う
    if case and form[:1].islower():
        return f"[{re.escape(form[0])}{re.escape(form[0].upper())}]{re.escape(form[1:])}"
    return re.escape(form)


def _pattern(forms: Sequence[str], case: bool = False) -> re.Pattern[str]:
    longest_first = sorted(set(forms), key=len, reverse=True)
    alternatives = "|".join(_form_regex(form, case) for form in longest_first)
    return re.compile(rf"(?<!\w)(?:{alternatives})(?:e?s)?(?!\w)", 0 if case else re.IGNORECASE)


@dataclass(frozen=True)
class Entry:
    """層を重ね、本の言語に合わせたあとの 1 項目。

    Attributes:
        id: 概念の名前。
        src: 本の言語での代表の形。
        tgt: 訳語。
        status: ``locked`` か ``candidate``。
        layer: この項目が採られた層 (``global``、``authors/deleuze_guattari``、``books/ao``)。
        pattern: 原文の中でこの語を探す正規表現。語の境界で区切り、規則的な複数形
            (-s、-es) にも当たる。``case`` でなければ大文字小文字を区別しない。
        forms: 本の言語でのすべての形 (``src`` を含む)。
        note: 訳し分けの注意。
        avoid: 使わない訳語。
        distinguish: 訳語を分ける相手の ``id``。
        apart: ``distinguish`` の相手を、プロンプトに出す形にしたもの
            (``mechanism「機械論」``)。
        gloss: 原語を添えるか (``first``、``always``、``never``)。
        gloss_src: 添える原語。
        case: 大文字小文字を区別して探すか。
    """

    id: str
    src: str
    tgt: str
    status: str
    layer: str
    pattern: re.Pattern[str]
    forms: tuple[str, ...] = ()
    note: str = ""
    avoid: tuple[str, ...] = ()
    distinguish: tuple[str, ...] = ()
    apart: tuple[str, ...] = ()
    gloss: str = "never"
    gloss_src: str = ""
    case: bool = False


def term_id(term: Term) -> str:
    """項目の ``id``。省かれていれば ``src`` の小文字。"""
    return term.id or (term.src or "").lower()


def entry_of(term: Term, layer: str, lang: str = "en", file_lang: str = "en") -> Entry | None:
    """用語集の項目を、その言語の本のための形にする。

    Args:
        term: 用語集の項目。
        layer: 項目のある層。
        lang: 訳している本の言語。
        file_lang: ``src`` と ``variants`` の言語 (ファイルの ``lang``)。

    Returns:
        その言語での形がなければ None。

    Raises:
        GlossaryError: ``gloss_lang`` の言語の形がないとき。
    """
    by_lang = {code: list(forms) for code, forms in term.terms.items()}
    if term.src:
        by_lang[file_lang] = [term.src, *term.variants, *by_lang.get(file_lang, [])]
    if term.gloss_lang and term.gloss_lang not in by_lang:
        raise GlossaryError(f"{term_id(term)}: no {term.gloss_lang} form for gloss_lang")
    forms = by_lang.get(lang)
    if not forms:
        return None
    return Entry(
        id=term_id(term),
        src=forms[0],
        tgt=term.tgt,
        status=term.status,
        layer=layer,
        pattern=_pattern(forms, term.case),
        forms=tuple(forms),
        note=term.note,
        avoid=tuple(term.avoid),
        distinguish=tuple(term.distinguish),
        gloss=term.gloss,
        gloss_src=by_lang[term.gloss_lang or lang][0],
        case=term.case,
    )


def _apart(entry: Entry, merged: dict[str, Entry], known: dict[str, str]) -> Entry:
    """``distinguish`` の相手を確かめ、プロンプトに出す形を入れる。"""
    labels = []
    for other in entry.distinguish:
        if other not in known:
            raise GlossaryError(f"{entry.id}: distinguish names an unknown id {other!r}")
        if known[other] == entry.tgt:
            raise GlossaryError(
                f"{entry.id} and {other} must not share the translation {entry.tgt}"
            )
        name = merged[other].src if other in merged else ""
        labels.append(f"{name}「{known[other]}」")
    return replace(entry, apart=tuple(labels))


class Glossary:
    """ある本のために層を重ねた用語集。

    Attributes:
        entries: 原語の順に並んだ項目 (locked と candidate の両方)。
        providers: 本のファイルに書かれた、原文を送ってよいプロバイダ。None ならすべて。
    """

    def __init__(
        self,
        entries: list[Entry],
        providers: list[str] | None = None,
        sources: list[str] | None = None,
        book_file: bool = True,
    ) -> None:
        self.entries = entries
        self.providers = providers
        self.sources = sources or []
        self.book_file = book_file

    @classmethod
    def load(cls, root: Path, book: str, lang: str = "en") -> Glossary:
        """本のファイルが指定する層を順に重ねて読む。

        同じ ``id`` が複数の層にあれば、後の層が勝つ。同じ原語で ``id`` だけが違う
        項目も、後の層のものに置き換える。ファイルがない層は空として扱う。
        本のファイルがないときは ``global`` だけを使う。

        Args:
            root: 用語集のディレクトリ。
            book: 本の ID。``books/<book>.yaml`` を読む。
            lang: 本の言語。この言語での形がある項目だけを使う。

        Raises:
            GlossaryError: 層の名前、YAML の中身、``distinguish`` の指す先が正しくないとき。
        """
        book_layer = f"books/{book}"
        book_file = (root / f"{book_layer}.yaml").is_file()
        own = _load(root, book_layer)
        layers = [*(own.layers if book_file else ["global"]), book_layer]
        merged: dict[str, Entry] = {}
        known: dict[str, str] = {}
        for layer in layers:
            file = _load(root, layer)
            for term in file.terms:
                entry = entry_of(term, layer, lang, file.lang)
                known[term_id(term)] = term.tgt
                same = entry.src.lower() if entry else None
                merged = {k: e for k, e in merged.items() if e.src.lower() != same}
                merged.pop(term_id(term), None)
                if entry:
                    merged[entry.id] = entry
        entries = [_apart(e, merged, known) for e in merged.values()]
        entries.sort(key=lambda e: e.src.lower())
        sources = [x for x in layers if (root / f"{x}.yaml").is_file()]
        return cls(entries, own.providers, sources, book_file)

    def allows(self, provider: str) -> bool:
        """この本の原文を、そのプロバイダに送ってよいか。

        ダミー (``fake``) は原文が外に出ないので、常に送ってよい。
        """
        return provider == "fake" or self.providers is None or provider in self.providers

    @property
    def locked(self) -> list[Entry]:
        """確定した項目だけ。"""
        return [e for e in self.entries if e.status == "locked"]

    def shared(self, book: str) -> list[Entry]:
        """本の層以外の確定項目。

        どのリクエストでも同じなので、system に入れてキャッシュさせる。
        """
        return [e for e in self.locked if e.layer != f"books/{book}"]

    def matching(self, text: str, book: str) -> list[Entry]:
        """本の層の確定項目のうち、text に出てくるもの。段落ごとに user に入れる。"""
        own = (e for e in self.locked if e.layer == f"books/{book}")
        return [e for e in own if e.pattern.search(text)]

    @property
    def version(self) -> str:
        """確定項目の内容から決まる 12 桁のハッシュ。

        訳文ごとに記録して、どの用語集で訳したかをあとで追えるようにする。
        訳し方に関わるもの (原語の形、訳語、使わない訳語、区別する相手、大文字小文字)
        だけから作る。
        """
        payload = [_fingerprint(e) for e in self.locked]
        blob = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
        return hashlib.sha256(blob).hexdigest()[:12]


def _fingerprint(entry: Entry) -> tuple[object, ...]:
    base = (entry.src, entry.tgt, sorted(entry.forms[1:]))
    extra = (sorted(entry.avoid), sorted(entry.apart), entry.case)
    # 追加の指定がない項目は、v0.6 までと同じ値になる (訳し直しを起こさない)
    return base + extra if entry.avoid or entry.apart or entry.case else base


def render(entries: list[Entry]) -> str:
    """プロンプトに入れる形にする。

    ``- 原語 → 訳語（「…」とは訳さない。…「…」と区別する） ※注意`` の形。
    """
    if not entries:
        return "(なし)"
    lines = []
    for entry in entries:
        rules = []
        if entry.avoid:
            rules.append("".join(f"「{word}」" for word in entry.avoid) + "とは訳さない")
        if entry.apart:
            rules.append("、".join(entry.apart) + "と区別する")
        guard = f"（{'。'.join(rules)}）" if rules else ""
        note = f" ※{entry.note}" if entry.note else ""
        lines.append(f"- {entry.src} → {entry.tgt}{guard}{note}")
    return "\n".join(lines)
