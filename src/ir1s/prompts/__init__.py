"""プロンプトの組み立てと、応答からの訳文の取り出し。

原文は信頼できない入力として扱う。タグで囲んだデータとして渡し、タグを閉じる文字列が
原文に入っていても枠を抜けられないようエスケープする。応答は ``<translation>`` の
中身だけを使い、それ以外の形は失敗にする。
"""

from __future__ import annotations

import html
import re
from collections.abc import Sequence
from dataclasses import dataclass
from importlib import resources
from string import Template
from typing import NamedTuple

PROMPT_VER = "t4"
"""プロンプトの版。translate_system.md か組み立て方を変えたら上げる。"""

MAX_WINDOW = 10  # 文脈として見せる段落の数の上限 (前後それぞれ)

_TRANSLATION_RE = re.compile(r"<translation>(.*?)</translation>", re.DOTALL)
_WINDOW_RE = re.compile(r"(\d+):(\d+)")


@dataclass(frozen=True)
class Window:
    """文脈として見せる段落の数。

    Attributes:
        before: 訳す段落の前の段落の数。
        after: 訳す段落の後ろの段落の数。
    """

    before: int = 2
    after: int = 2

    @classmethod
    def parse(cls, text: str) -> Window:
        """``2:2`` (前:後) の形の文字列から作る。

        Raises:
            ValueError: 形が違う、または ``MAX_WINDOW`` を超えるとき。
        """
        match = _WINDOW_RE.fullmatch(text.strip())
        if not match:
            raise ValueError(f"expected BEFORE:AFTER (for example 2:2), got {text!r}")
        before, after = int(match[1]), int(match[2])
        if max(before, after) > MAX_WINDOW:
            raise ValueError(f"at most {MAX_WINDOW} paragraphs on each side")
        return cls(before, after)

    @property
    def version(self) -> str:
        """訳文に記録する版 (``t4+2:2``)。プロンプトの版と文脈の幅で決まる。

        文脈の幅を変えたときも、``translate --refresh`` で訳し直せるようにするため。
        """
        return f"{PROMPT_VER}+{self.before}:{self.after}"


class Around(NamedTuple):
    """訳す段落のまわりの原文。

    Attributes:
        before: 直前の段落 (古い順)。
        after: 直後の段落 (本の順)。
    """

    before: Sequence[str] = ()
    after: Sequence[str] = ()


def system_prompt(title: str, author: str, glossary: str) -> str:
    """どのリクエストでも同じになる部分 (訳し方の指示、本の情報、共通の用語集)。

    Args:
        title: 本の題。
        author: 著者。空なら「著者不明」とする。
        glossary: :func:`ir1s.glossary.render` で作った用語集。
    """
    template = resources.files("ir1s.prompts").joinpath("translate_system.md").read_text("utf-8")
    return Template(template).substitute(
        title=title, author=author or "著者不明", glossary=glossary
    )


def _data(text: str) -> str:
    return html.escape(text, quote=False)


def _block(tag: str, paragraphs: Sequence[str]) -> str:
    body = "\n\n".join(_data(p) for p in paragraphs)
    return f"<{tag}>\n{body}\n</{tag}>"


def user_prompt(source: str, kind: str, around: Around, summary: str, glossary: str) -> str:
    """段落ごとに違う部分。

    訳す段落をいちばん最後に置く。前後の文脈は原文だけで、訳文は入れない。

    Args:
        source: 訳す段落の原文。
        kind: セグメントの種類。``<source kind="...">`` としてモデルに見せる。
        around: 前後の段落の原文。
        summary: 章の要約。なければ空。
        glossary: この段落に関わる本固有の用語。なければ空。
    """
    parts = []
    if summary:
        parts.append(_block("summary", [summary]))
    if glossary:
        parts.append(f"<glossary>\n{glossary}\n</glossary>")
    if around.before:
        parts.append(_block("context_before", around.before))
    if around.after:
        parts.append(_block("context_after", around.after))
    parts.append(f'<source kind="{kind}">\n{_data(source)}\n</source>')
    return "\n\n".join(parts)


def parse_translation(text: str) -> str | None:
    """応答から訳文を取り出す。

    Returns:
        訳文。``<translation>`` がない、複数ある、中身が空のときは None。
    """
    found = _TRANSLATION_RE.findall(text)
    if len(found) != 1:
        return None
    return html.unescape(found[0]).strip() or None
