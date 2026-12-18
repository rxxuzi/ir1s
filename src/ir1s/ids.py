"""ID の決まり。

セグメント ID は ``<book>/<chapter>/<ord>`` (例: ``ao/ch03/0042``)。
外部 API に渡す custom_id と XLIFF の unit id は ``/`` を ``-`` に置き換えた形にする
(Anthropic の custom_id は ``^[a-zA-Z0-9_-]{1,64}$`` しか受け付けない)。
そのため book と chapter の slug には ``-`` を使わせない。
"""

from __future__ import annotations

import hashlib
import re
import unicodedata

SLUG_RE = re.compile(r"^[a-z0-9_]{1,24}$")
CUSTOM_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")


def check_slug(value: str, what: str = "slug") -> str:
    """slug の形を確かめて、そのまま返す。

    slug はファイルパスと ID の一部になるので、使える文字を絞る。

    Args:
        value: 確かめる文字列。
        what: エラーメッセージに出す呼び名 (``book`` など)。

    Raises:
        ValueError: 英小文字・数字・アンダースコアの 1〜24 文字でないとき。
    """
    if not SLUG_RE.fullmatch(value):
        raise ValueError(f"{what} must be 1-24 characters of a-z, 0-9 and _: {value!r}")
    return value


def segment_id(book: str, chapter: str, ordinal: int) -> str:
    """セグメント ID を作る。ordinal は章の中での 1 始まりの連番。"""
    return f"{check_slug(book, 'book')}/{check_slug(chapter, 'chapter')}/{ordinal:04d}"


def src_hash(text: str) -> str:
    """原文のハッシュ (NFC 正規化した UTF-8 の SHA-256)。

    原文が変わったかどうかの判定と、同じ原文の訳の使い回しに使う。
    """
    return hashlib.sha256(unicodedata.normalize("NFC", text).encode("utf-8")).hexdigest()


def unit_id(seg_id: str) -> str:
    """XLIFF の unit id。NMTOKEN に ``/`` は使えないので ``-`` にする。"""
    return seg_id.replace("/", "-")


def custom_id(seg_id: str, attempt: int) -> str:
    """Batch に渡す custom_id (例: ``ao-ch03-0042-a1``)。

    Raises:
        ValueError: API が受け付けない形になるとき。
    """
    cid = f"{unit_id(seg_id)}-a{attempt}"
    if not CUSTOM_ID_RE.fullmatch(cid):
        raise ValueError(f"cannot make a custom_id from {seg_id!r}")
    return cid


def parse_custom_id(cid: str) -> tuple[str, int]:
    """custom_id を (セグメント ID, attempt) に戻す。

    Raises:
        ValueError: :func:`custom_id` が作る形でないとき。
    """
    try:
        book, chapter, ordinal, attempt = cid.split("-")
        if not attempt.startswith("a"):
            raise ValueError
        return f"{book}/{chapter}/{ordinal}", int(attempt[1:])
    except ValueError:
        raise ValueError(f"malformed custom_id: {cid!r}") from None
