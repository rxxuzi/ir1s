"""PDF の取り込み。

パーサは子プロセスで動かし、その出力は 1 行ずつ型検証してから受け入れる。
見開きでスキャンした PDF は、ここで左右のページに分ける (:mod:`ir1s.ingest.layout`)。
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import NamedTuple

from pydantic import ValidationError

from ..config import Limits
from ..models import PageDump
from .layout import arrange
from .sandbox import IngestError, run_isolated


def sha256_file(path: Path) -> str:
    """ファイルの SHA-256 (16 進)。同じ本の別の版が混ざったときに気づくために記録する。"""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _check(src: Path, limits: Limits) -> None:
    if not src.is_file():
        raise IngestError(f"not a file: {src.name}")
    if src.stat().st_size > limits.max_file_bytes:
        raise IngestError(f"file too large (limit {limits.max_file_bytes >> 20} MB)")
    with src.open("rb") as fh:
        if b"%PDF-" not in fh.read(1024):
            raise IngestError("not a PDF (no %PDF- header)")


def _validate(raw: Path) -> list[PageDump]:
    pages = []
    with raw.open(encoding="utf-8") as fin:
        for line in fin:
            try:
                pages.append(PageDump.model_validate_json(line))
            except ValidationError as exc:
                msg = exc.errors()[0]["msg"]
                raise IngestError(f"unexpected parser output: {msg}") from None
    return pages


class Ingested(NamedTuple):
    """取り込みの結果。

    Attributes:
        pages: 書き出したページの数 (見開きを分けたあとの数)。
        sha256: 入力ファイルの SHA-256。
        spreads: 見開きとして左右に分けたなら、PDF のページ数。分けていなければ 0。
    """

    pages: int
    sha256: str
    spreads: int


def ingest_pdf(
    src: Path, out: Path, limits: Limits | None = None, layout: str = "auto"
) -> Ingested:
    """PDF からページごとの行を取り出して JSONL に書く。

    Args:
        src: 入力の PDF。信頼できないファイルとして扱う。
        out: 出力先 (``pages.jsonl``)。親ディレクトリがなければ作る。
        limits: 資源の上限。None なら既定値。
        layout: ページの割り付け (:func:`ir1s.ingest.layout.arrange`)。

    Raises:
        IngestError: PDF でない、大きすぎる、パーサが失敗した、1 ページも取れなかったとき。
        FileNotFoundError: src がないとき。
    """
    limits = limits or Limits()
    src = src.resolve(strict=True)
    _check(src, limits)
    out.parent.mkdir(parents=True, exist_ok=True)
    raw = out.with_suffix(".tmp")
    try:
        run_isolated("ir1s.ingest._pdf_worker", [str(src), str(limits.max_pages)], raw, limits)
        dumps = _validate(raw)
    finally:
        raw.unlink(missing_ok=True)
    if not dumps:
        raise IngestError("no pages could be extracted")
    pages, spread = arrange(dumps, layout)
    with out.open("w", encoding="utf-8") as fout:
        fout.writelines(page.model_dump_json() + "\n" for page in pages)
    return Ingested(len(pages), sha256_file(src), len(dumps) if spread else 0)
