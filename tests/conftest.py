from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from ir1s import db, structure
from ir1s.outline import Section, Seg


@pytest.fixture
def conn(tmp_path: Path) -> sqlite3.Connection:
    return db.connect(tmp_path / "ir1s.db")


@pytest.fixture
def glossary_dir(tmp_path: Path) -> Path:
    root = tmp_path / "glossary"
    (root / "books").mkdir(parents=True)
    (root / "global.yaml").write_text(
        "terms:\n"
        "  - {src: transcendental, tgt: 超越論的, status: locked}\n"
        "  - {src: noumenon, tgt: ヌーメノン, status: candidate}\n",
        encoding="utf-8",
    )
    (root / "books" / "demo.yaml").write_text(
        "layers: [global]\nterms:\n  - {src: the Outside, tgt: 〈外〉, status: locked}\n",
        encoding="utf-8",
    )
    return root


@pytest.fixture
def book(conn: sqlite3.Connection) -> str:
    """2 章だけの小さな本。front は訳さない設定。"""
    with conn:
        conn.execute(
            "insert into books (id, title, author, lang, source_sha256, created_at) "
            "values ('demo', 'Demo', 'A. Author', 'en', 'abc', '2026-01-01T00:00:00Z')"
        )
    sections = [
        Section("front", "Front matter", False, [Seg("para", "Copyright page.", 1, 1)]),
        Section(
            "ch01",
            "First things",
            True,
            [
                Seg("heading", "First things", 2, 2),
                Seg("para", "Reason must be transcendental, or so the story goes for Kant.", 2, 2),
                Seg("break", "*", 2, 2),
                Seg("verse", "The lamps are counted\nbut no one counts the night", 3, 3),
                Seg(
                    "para",
                    "What arrives from the Outside is <b>not</b> an argument & never was.",
                    3,
                    3,
                ),
            ],
        ),
    ]
    structure.store(conn, "demo", sections)
    return "demo"
