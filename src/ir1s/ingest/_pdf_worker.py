"""隔離された子プロセスの中で PDF を読み、1 ページ 1 行の JSON を標準出力に書く。

使い方: ``python -I -m ir1s.ingest._pdf_worker <pdf> <max_pages>``

出力の形は :class:`ir1s.models.PageDump`。親プロセスが 1 行ずつ検証する。
"""

from __future__ import annotations

import json
import sys
from collections.abc import Iterator
from statistics import median
from typing import Any

from pdfminer.high_level import extract_pages
from pdfminer.layout import LTChar, LTTextContainer, LTTextLineHorizontal


def _text_lines(page: Any) -> Iterator[Any]:
    for box in page:
        if isinstance(box, LTTextContainer):
            yield from (line for line in box if isinstance(line, LTTextLineHorizontal))


def _record(line: Any) -> dict[str, Any] | None:
    """1 行を辞書にする。回転した文字は捨てる。

    雑誌のアーカイブは、余白に「Downloaded by ...」のような透かしを 90 度回して
    入れることが多い。pdfminer はそれを 1 文字ずつの行として本文に混ぜてしまう。
    """
    upright = [c for c in line if not isinstance(c, LTChar) or c.upright]
    chars = [c for c in upright if isinstance(c, LTChar)]
    text = "".join(c.get_text() for c in upright).strip("\n")
    if not chars or not text.strip():
        return None
    sizes = [c.size for c in chars if c.get_text().strip()]
    return {
        "x0": round(min(c.x0 for c in chars), 2),
        "x1": round(max(c.x1 for c in chars), 2),
        "y0": round(min(c.y0 for c in chars), 2),
        "y1": round(max(c.y1 for c in chars), 2),
        "size": round(median(sizes), 2) if sizes else 0.0,
        "text": text,
    }


def main(argv: list[str]) -> int:
    """PDF を読んで標準出力に書く。終了コードを返す。"""
    path, max_pages = argv[1], int(argv[2])
    for number, page in enumerate(extract_pages(path, maxpages=max_pages), 1):
        lines = [r for r in map(_record, _text_lines(page)) if r]
        record = {"page": number, "width": page.width, "height": page.height, "lines": lines}
        sys.stdout.write(json.dumps(record, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
