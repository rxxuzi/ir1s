"""XML の読み書きは、このモジュールを通す。

読む側: 外部エンティティ・DTD・ネットワークを切ったパーサだけを使う
(XXE とエンティティ展開による攻撃を防ぐ)。

書く側: 訳文や原文は必ずテキストノードとして入れる。文字列をつないで XML を
作らない。こうすれば、訳文に ``<script>`` が入っていてもタグにならない。
"""

from __future__ import annotations

import re
from typing import Any

from lxml import etree

_ILLEGAL = re.compile("[^\u0009\u000a\u000d\u0020-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")


def nsmap(default: str, **prefixed: str) -> Any:
    """既定の名前空間つきの nsmap を作る。

    lxml は既定の名前空間を None のキーで受け取るが、lxml-stubs の型がそれを
    知らないので Any で返す。

    Args:
        default: 既定の名前空間の URI。
        **prefixed: 接頭辞つきの名前空間 (``epub="http://..."`` など)。
    """
    return {None: default, **prefixed}


def parser() -> etree.XMLParser:
    """信頼できない XML を読むためのパーサ。呼ぶたびに新しく作る。"""
    return etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        load_dtd=False,
        dtd_validation=False,
        huge_tree=False,
        remove_pis=True,
    )


def parse(data: bytes) -> etree._Element:
    """信頼できない XML を読んで、ルート要素を返す。

    Raises:
        lxml.etree.XMLSyntaxError: 整形式でないとき。
    """
    return etree.fromstring(data, parser())


def text(value: str) -> str:
    """XML 1.0 に入れられない制御文字を落とす。

    OCR や LLM の出力に紛れることがあり、そのままでは lxml が例外を出す。
    """
    return _ILLEGAL.sub("", value)
