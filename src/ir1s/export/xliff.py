"""XLIFF 2.1。OmegaT などで人が訳文を直すための中間形式。

章が ``<file>``、セグメントが ``<unit>`` になる。unit の id は NMTOKEN なので、
セグメント ID の ``/`` を ``-`` に置き換えたものを使う (:func:`ir1s.ids.unit_id`)。
区切り (``break``) は出さない。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from lxml import etree

from .. import xmlsafe
from ..ids import unit_id
from . import ExSeg, load

NS = "urn:oasis:names:tc:xliff:document:2.0"
XML_NS = "http://www.w3.org/XML/1998/namespace"
_STATE = {"accepted": "reviewed", "done": "translated", "flagged": "translated"}


def _text(parent: etree._Element, tag: str, value: str) -> None:
    el = etree.SubElement(parent, f"{{{NS}}}{tag}")
    el.set(f"{{{XML_NS}}}space", "preserve")
    el.text = xmlsafe.text(value)


def _unit(parent: etree._Element, seg: ExSeg) -> None:
    unit = etree.SubElement(parent, f"{{{NS}}}unit")
    unit.set("id", unit_id(seg.id))
    unit.set("type", f"ir1s:{seg.kind}")
    segment = etree.SubElement(unit, f"{{{NS}}}segment")
    segment.set("state", _STATE.get(seg.status or "", "initial"))
    _text(segment, "source", seg.src)
    if seg.tgt:
        _text(segment, "target", seg.tgt)


def export_xliff(conn: sqlite3.Connection, book: str, out: Path, only: str | None = None) -> Path:
    """XLIFF を書き出す。

    訳文の状態は ``state`` に写す: 訳文なしは ``initial``、``done`` と ``flagged`` は
    ``translated``、``accepted`` は ``reviewed``。

    Args:
        conn: DB。
        book: 本の ID。
        out: 出力ファイル。親ディレクトリがなければ作る。
        only: このセクションだけを出す。None なら訳す対象の全セクション。

    Returns:
        書き出したファイルのパス。

    Raises:
        LookupError: 本やセクションが見つからないとき。
    """
    meta, chapters = load(conn, book, only)
    root = etree.Element(f"{{{NS}}}xliff", nsmap=xmlsafe.nsmap(NS))
    root.set("version", "2.1")
    root.set("srcLang", meta["lang"])
    root.set("trgLang", "ja")
    for chapter in chapters:
        file_el = etree.SubElement(root, f"{{{NS}}}file")
        file_el.set("id", chapter.slug)
        file_el.set("original", f"{book}/{chapter.slug}")
        for seg in chapter.segs:
            if seg.kind != "break":
                _unit(file_el, seg)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(etree.tostring(root, xml_declaration=True, encoding="UTF-8", pretty_print=True))
    return out
