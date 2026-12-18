"""自作リーダー用の JSON。

``manifest.json`` (本の情報と章の一覧) と、章ごとの ``chapters/<slug>.json`` に分ける。
リーダーは目次を出すのに manifest だけ読めばよく、本文は開いた章だけ読めばよい。
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from ..db import now
from . import ExChapter, load


def _write(path: Path, data: dict[str, Any]) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def _body(chapter: ExChapter) -> dict[str, Any]:
    return {
        "id": chapter.slug,
        "title": chapter.title,
        "title_ja": chapter.title_ja,
        "segments": [
            {
                "id": s.id,
                "kind": s.kind,
                "src": s.src,
                "tgt": s.tgt,
                "status": s.status,
                "page": s.page,
            }
            for s in chapter.segs
        ],
    }


def _entry(chapter: ExChapter) -> dict[str, Any]:
    return {
        "id": chapter.slug,
        "title": chapter.title,
        "title_ja": chapter.title_ja,
        "file": f"chapters/{chapter.slug}.json",
        "segments": len(chapter.segs),
        "translated": sum(1 for s in chapter.segs if s.tgt),
    }


def export_json(
    conn: sqlite3.Connection, book: str, out_dir: Path, only: str | None = None
) -> Path:
    """JSON を書き出す。

    Args:
        conn: DB。
        book: 本の ID。
        out_dir: 出力先のディレクトリ。なければ作る。
        only: このセクションだけを出す。None なら訳す対象の全セクション。

    Returns:
        ``manifest.json`` のパス。

    Raises:
        LookupError: 本やセクションが見つからないとき。
    """
    meta, chapters = load(conn, book, only)
    (out_dir / "chapters").mkdir(parents=True, exist_ok=True)
    for chapter in chapters:
        _write(out_dir / "chapters" / f"{chapter.slug}.json", _body(chapter))
    manifest = {
        "book": {
            "id": book,
            "title": meta["title"],
            "author": meta["author"],
            "lang": meta["lang"],
        },
        "target_lang": "ja",
        "generated_at": now(),
        "chapters": [_entry(c) for c in chapters],
    }
    _write(out_dir / "manifest.json", manifest)
    return out_dir / "manifest.json"
