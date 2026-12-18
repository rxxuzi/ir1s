"""対訳 EPUB 3。訳文の段落のすぐ後ろに、原文を小さい文字で置く。

まだ訳のない段落は、原文だけを灰色で出す。訳文も原文も lxml のテキストノードとして
書くので、タグとして解釈されることはない。スクリプトは一切入れない。

用語集で ``gloss`` を指定した語には、原語をルビ (``<ruby>``) で添える。ルビを表示
できないリーダーでは「訳語（原語）」と表示される。

中身::

    mimetype
    META-INF/container.xml
    OEBPS/content.opf      本の情報と、ファイルの一覧
    OEBPS/nav.xhtml        目次
    OEBPS/style.css
    OEBPS/<章>.xhtml
"""

from __future__ import annotations

import sqlite3
import uuid
import zipfile
from collections.abc import Sequence
from pathlib import Path

from lxml import etree

from .. import xmlsafe
from ..db import now
from ..glossary import Glossary
from . import ExChapter, ExSeg, Mark, load
from .gloss import annotate, pieces

XHTML = "http://www.w3.org/1999/xhtml"
EPUB = "http://www.idpf.org/2007/ops"
OPF = "http://www.idpf.org/2007/opf"
DC = "http://purl.org/dc/elements/1.1/"
CONTAINER = "urn:oasis:names:tc:opendocument:xmlns:container"
XML_NS = "http://www.w3.org/XML/1998/namespace"
XHTML_TYPE = "application/xhtml+xml"

CSS = """\
body { line-height: 1.8; margin: 0 4%; }
h1 { font-size: 1.3em; margin: 2em 0 0.3em; }
p { margin: 0; text-indent: 1em; }
p.quote, p.verse { margin: 0.8em 0 0 2em; text-indent: 0; }
p.note { font-size: 0.9em; text-indent: 0; margin-top: 0.6em; }
p.break { text-align: center; text-indent: 0; margin: 1.2em 0; }
p.pending { color: #888; }
.src { font-size: 0.72em; line-height: 1.5; color: #666; text-indent: 0; margin: 0.25em 0 1em; }
h1 + .src { margin-bottom: 2em; }
rt { font-size: 0.5em; }
"""


def _x(tag: str) -> str:
    return f"{{{XHTML}}}{tag}"


def _serialize(root: etree._Element, doctype: str | None = None) -> bytes:
    if doctype is None:
        return bytes(etree.tostring(root, xml_declaration=True, encoding="UTF-8"))
    return bytes(etree.tostring(root, xml_declaration=True, encoding="UTF-8", doctype=doctype))


def _page(title: str) -> tuple[etree._Element, etree._Element]:
    """空の XHTML ページを作る。(html 要素, body 要素) を返す。"""
    html = etree.Element(_x("html"), nsmap=xmlsafe.nsmap(XHTML, epub=EPUB))
    html.set("lang", "ja")
    html.set(f"{{{XML_NS}}}lang", "ja")
    head = etree.SubElement(html, _x("head"))
    etree.SubElement(head, _x("meta")).set("charset", "utf-8")
    etree.SubElement(head, _x("title")).text = xmlsafe.text(title)
    link = etree.SubElement(head, _x("link"))
    link.set("rel", "stylesheet")
    link.set("type", "text/css")
    link.set("href", "style.css")
    return html, etree.SubElement(html, _x("body"))


def _append(el: etree._Element, value: str) -> None:
    """テキストを末尾に足す。改行 (詩) は ``<br/>`` にする。"""
    for n, line in enumerate(xmlsafe.text(value).split("\n")):
        if n:
            etree.SubElement(el, _x("br"))
        if len(el):
            el[-1].tail = (el[-1].tail or "") + line
        else:
            el.text = (el.text or "") + line


def _ruby(el: etree._Element, base: str, reading: str) -> None:
    ruby = etree.SubElement(el, _x("ruby"))
    ruby.text = xmlsafe.text(base)
    # rp は、ルビを表示できないリーダーで「訳語（原語）」と見せるためのもの
    etree.SubElement(ruby, _x("rp")).text = "（"
    etree.SubElement(ruby, _x("rt")).text = xmlsafe.text(reading)
    etree.SubElement(ruby, _x("rp")).text = "）"


def _block(
    parent: etree._Element,
    value: str,
    cls: str,
    marks: Sequence[Mark] = (),
    lang: str | None = None,
) -> None:
    """テキストのブロックを足す。見出し (``heading``) は ``<h1>``、ほかは ``<p>``。

    Args:
        parent: 足す先の要素。
        value: 中身のテキスト。
        cls: class 属性。
        marks: 原語を添える場所。
        lang: 中身の言語。訳文 (日本語) なら None。
    """
    el = etree.SubElement(parent, _x("h1" if cls.startswith("heading") else "p"))
    el.set("class", cls)
    if lang:
        el.set("lang", lang)
        el.set(f"{{{XML_NS}}}lang", lang)
    for text, src in pieces(value, marks):
        if src:
            _ruby(el, text, src)
        else:
            _append(el, text)


def _segment(body: etree._Element, seg: ExSeg, src_lang: str) -> None:
    if seg.kind == "break":
        _block(body, "＊", "break")
    elif not seg.tgt:
        _block(body, seg.src, f"{seg.kind} pending", lang=src_lang)
    else:
        _block(body, seg.tgt, seg.kind, seg.marks)
        _block(body, seg.src, "src", lang=src_lang)


def _chapter(chapter: ExChapter, src_lang: str) -> bytes:
    html, body = _page(chapter.title_ja or chapter.title)
    for seg in chapter.segs:
        _segment(body, seg, src_lang)
    return _serialize(html, "<!DOCTYPE html>")


def _nav(title: str, chapters: list[ExChapter]) -> bytes:
    html, body = _page(title)
    nav = etree.SubElement(body, _x("nav"))
    nav.set(f"{{{EPUB}}}type", "toc")
    etree.SubElement(nav, _x("h1")).text = "目次"
    ol = etree.SubElement(nav, _x("ol"))
    for chapter in chapters:
        a = etree.SubElement(etree.SubElement(ol, _x("li")), _x("a"))
        a.set("href", f"{chapter.slug}.xhtml")
        a.text = xmlsafe.text(chapter.title_ja or chapter.title)
    return _serialize(html, "<!DOCTYPE html>")


def _metadata(pkg: etree._Element, meta: sqlite3.Row, title: str) -> None:
    el = etree.SubElement(pkg, f"{{{OPF}}}metadata")
    ident = etree.SubElement(el, f"{{{DC}}}identifier")
    ident.set("id", "pub-id")
    # 同じ本 (同じ入力ファイル) なら、書き出し直しても同じ識別子になる
    name = f"ir1s:{meta['id']}:{meta['source_sha256']}"
    ident.text = f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, name)}"
    etree.SubElement(el, f"{{{DC}}}title").text = xmlsafe.text(title)
    etree.SubElement(el, f"{{{DC}}}language").text = "ja"
    if meta["author"]:
        etree.SubElement(el, f"{{{DC}}}creator").text = xmlsafe.text(meta["author"])
    modified = etree.SubElement(el, f"{{{OPF}}}meta")
    modified.set("property", "dcterms:modified")
    modified.text = now()


def _item(manifest: etree._Element, item_id: str, href: str, media: str) -> etree._Element:
    el = etree.SubElement(manifest, f"{{{OPF}}}item")
    el.set("id", item_id)
    el.set("href", href)
    el.set("media-type", media)
    return el


def _opf(meta: sqlite3.Row, title: str, chapters: list[ExChapter]) -> bytes:
    pkg = etree.Element(f"{{{OPF}}}package", nsmap=xmlsafe.nsmap(OPF, dc=DC))
    pkg.set("version", "3.0")
    pkg.set("unique-identifier", "pub-id")
    _metadata(pkg, meta, title)
    manifest = etree.SubElement(pkg, f"{{{OPF}}}manifest")
    spine = etree.SubElement(pkg, f"{{{OPF}}}spine")
    _item(manifest, "nav", "nav.xhtml", XHTML_TYPE).set("properties", "nav")
    _item(manifest, "css", "style.css", "text/css")
    for chapter in chapters:
        # XML の ID は数字で始められないので、slug に接頭辞をつける
        _item(manifest, f"sec-{chapter.slug}", f"{chapter.slug}.xhtml", XHTML_TYPE)
        etree.SubElement(spine, f"{{{OPF}}}itemref").set("idref", f"sec-{chapter.slug}")
    return _serialize(pkg)


def _container() -> bytes:
    root = etree.Element(f"{{{CONTAINER}}}container", nsmap=xmlsafe.nsmap(CONTAINER))
    root.set("version", "1.0")
    rootfiles = etree.SubElement(root, f"{{{CONTAINER}}}rootfiles")
    rootfile = etree.SubElement(rootfiles, f"{{{CONTAINER}}}rootfile")
    rootfile.set("full-path", "OEBPS/content.opf")
    rootfile.set("media-type", "application/oebps-package+xml")
    return _serialize(root)


def export_epub(
    conn: sqlite3.Connection,
    book: str,
    out: Path,
    only: str | None = None,
    glossary: Glossary | None = None,
) -> Path:
    """対訳 EPUB を書き出す。

    Args:
        conn: DB。
        book: 本の ID。
        out: 出力ファイル。親ディレクトリがなければ作る。
        only: このセクションだけを出す。None なら訳す対象の全セクション。
        glossary: 原語を添えるための用語集。None なら添えない。

    Returns:
        書き出したファイルのパス。

    Raises:
        LookupError: 本やセクションが見つからないとき。
    """
    meta, chapters = load(conn, book, only)
    if glossary:
        annotate(chapters, glossary)
    title = f"{meta['title']}（対訳）"
    files: dict[str, bytes | str] = {
        "META-INF/container.xml": _container(),
        "OEBPS/content.opf": _opf(meta, title, chapters),
        "OEBPS/nav.xhtml": _nav(title, chapters),
        "OEBPS/style.css": CSS,
    }
    for chapter in chapters:
        files[f"OEBPS/{chapter.slug}.xhtml"] = _chapter(chapter, meta["lang"])
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w") as archive:
        # EPUB の決まり: mimetype は先頭に、無圧縮で置く
        archive.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip", zipfile.ZIP_STORED)
        for name, data in files.items():
            archive.writestr(name, data, zipfile.ZIP_DEFLATED)
    return out
