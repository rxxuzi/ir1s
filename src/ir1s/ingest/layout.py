"""ページの割り付け。見開きでスキャンした PDF を、左右 2 ページに分ける。

古い本のスキャンは、PDF の 1 ページに本の 2 ページが並んでいることが多い。そのまま
読むと、同じ高さにある左右の行が 1 行につながり、本文が混ざる。ここで PDF のページを
のど (左右のページのあいだの余白) で切り、左、右の順に別のページとして渡す。

見開きかどうかは本全体で決める (``auto``)。文字のあるページの大半が横長で、中央に
文字のない帯があれば、見開きと見なす。判定が違うときは ``ingest --layout`` で指定する。

のどの位置は、スキャンのずれでページごとに違うので、ページごとに探す。見つからない
ページ (見開きにまたがる図や題) は、本全体の中央値で切る。

スキャンには紙のまわりの余白も写っているので、分けたあとのページは、文字のある範囲に
合わせて高さを取り直す (:func:`reframe`)。柱とページ番号を「ページの上下の端に近い行」
として見つけているので、余白が広いままだと見つからないため。
"""

from __future__ import annotations

from collections.abc import Sequence
from statistics import median

from ..models import Line, PageDump

LAYOUTS = ("auto", "single", "spread")
LANDSCAPE = 1.15  # 幅が高さのこの倍以上なら、横長のページ
CENTER = (0.35, 0.65)  # のどを探す範囲 (ページの幅に対する割合)
MIN_GUTTER = 10.0  # のどと見なす、文字のない帯の幅 (pt)
MIN_LINES = 10  # 断片がこれより少ないページは、判定に使わない
MAJORITY = 0.7  # 文字のあるページのうち、この割合が見開きの形なら見開きと見なす
TOP_AT, FOOT_AT = 0.95, 0.04  # 取り直したページで、いちばん上と下の行が来る高さ (割合)


def gutter(page: PageDump) -> tuple[float, float]:
    """中央付近でいちばん広い、文字のない帯。

    Returns:
        (帯の幅, 帯の中心の x)。中央付近がすべて文字で埋まっていれば、幅は 0。
    """
    lo, hi = CENTER[0] * page.width, CENTER[1] * page.width
    spans = sorted((max(f.x0, lo), min(f.x1, hi)) for f in page.lines if f.x1 > lo and f.x0 < hi)
    best, at = (0.0, page.width / 2), lo
    for start, end in [*spans, (hi, hi)]:
        if start - at > best[0]:
            best = (start - at, (start + at) / 2)
        at = max(at, end)
    return best


def _landscape(page: PageDump) -> bool:
    return page.width >= page.height * LANDSCAPE


def is_spread(pages: Sequence[PageDump]) -> bool:
    """本全体が、見開きでスキャンされた形か。"""
    texty = [p for p in pages if len(p.lines) >= MIN_LINES]
    spreads = [p for p in texty if _landscape(p) and gutter(p)[0] >= MIN_GUTTER]
    return bool(texty) and len(spreads) >= MAJORITY * len(texty)


def _half(page: PageDump, number: int, lo: float, hi: float) -> PageDump:
    """x が lo から hi までの部分を、1 ページとして切り出す。左端が 0 になるようにずらす。"""
    lines = [
        Line(x0=f.x0 - lo, x1=f.x1 - lo, y0=f.y0, y1=f.y1, size=f.size, text=f.text)
        for f in page.lines
        if lo <= (f.x0 + f.x1) / 2 < hi
    ]
    return PageDump(page=number, width=hi - lo, height=page.height, lines=lines)


def split(pages: Sequence[PageDump], every: bool = False) -> list[PageDump]:
    """ページを、のどで左右に分ける。ページ番号は、読む順に振り直す。

    Args:
        pages: PDF のページ。
        every: 縦長のページも分ける。False なら、横長のページだけを分ける (見開きの
            本でも、表紙だけ 1 ページで入っていることがあるため)。
    """
    clear = [x for width, x in map(gutter, pages) if width >= MIN_GUTTER]
    usual = median(clear) if clear else None
    out: list[PageDump] = []
    for page in pages:
        width, x = gutter(page)
        if not every and not _landscape(page):
            out.append(page.model_copy(update={"page": len(out) + 1}))
            continue
        cut = x if width >= MIN_GUTTER or usual is None else usual
        out.append(_half(page, len(out) + 1, 0.0, cut))
        out.append(_half(page, len(out) + 1, cut, page.width))
    return out


def reframe(pages: Sequence[PageDump]) -> list[PageDump]:
    """紙のまわりの余白を除いた高さに取り直す。

    本全体で、いちばん上の行といちばん下の行のふつうの高さ (中央値) を求め、それが
    ページの ``TOP_AT`` と ``FOOT_AT`` に来るように、全ページを同じだけずらす。
    """
    texty = [p for p in pages if len(p.lines) >= MIN_LINES]
    if not texty:
        return list(pages)
    low = median(min(f.y1 for f in p.lines) for p in texty)
    high = median(max(f.y1 for f in p.lines) for p in texty)
    if high <= low:
        return list(pages)
    height = (high - low) / (TOP_AT - FOOT_AT)
    shift = FOOT_AT * height - low
    return [
        PageDump(
            page=p.page,
            width=p.width,
            height=height,
            lines=[f.model_copy(update={"y0": f.y0 + shift, "y1": f.y1 + shift}) for f in p.lines],
        )
        for p in pages
    ]


def arrange(pages: Sequence[PageDump], layout: str = "auto") -> tuple[list[PageDump], bool]:
    """割り付けを決めて、読む順のページにする。

    Args:
        pages: PDF のページ。
        layout: ``single`` (そのまま)、``spread`` (どのページも左右に分ける)、``auto``
            (本全体から決め、見開きなら横長のページを分ける)。

    Returns:
        (読む順のページ, 見開きとして分けたか)。
    """
    if layout == "spread":
        return reframe(split(pages, every=True)), True
    if layout == "auto" and is_spread(pages):
        return reframe(split(pages)), True
    return list(pages), False
