"""SQLite の接続とマイグレーション。

SQL は必ずプレースホルダで書く。値を文字列に埋め込まない。
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path

SCHEMA_VERSION = 1


def now() -> str:
    """現在時刻 (UTC) を ``2026-12-11T06:11:29Z`` の形で返す。"""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def connect(path: Path) -> sqlite3.Connection:
    """DB を開く。なければ作り、スキーマを入れる。

    行は列名で引ける (``row["id"]``)。外部キーは有効、ジャーナルは WAL。

    Raises:
        RuntimeError: DB のスキーマが、この ir1s より新しいとき。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("pragma foreign_keys = on")
    conn.execute("pragma journal_mode = wal")
    _migrate(conn)
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    (version,) = conn.execute("pragma user_version").fetchone()
    if version > SCHEMA_VERSION:
        raise RuntimeError(
            f"database schema v{version} is newer than this ir1s (v{SCHEMA_VERSION})"
        )
    if version == 0:
        schema = resources.files("ir1s").joinpath("schema.sql").read_text(encoding="utf-8")
        conn.executescript(schema)


def book_lang(conn: sqlite3.Connection, book: str) -> str:
    """本の言語 (``books.lang``)。まだ取り込んでいない本なら英語。"""
    row = conn.execute("select lang from books where id = ?", (book,)).fetchone()
    return row["lang"] if row else "en"
