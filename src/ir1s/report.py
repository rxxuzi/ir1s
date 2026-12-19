"""``translate`` と ``collect`` コマンドの下ごしらえと、画面への報告。

CLI の本体 (:mod:`ir1s.cli`) を短く保つために分けてある。画面に出す文は英語。
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

import click

from . import pricing, queries
from . import translate as tr
from .glossary import Glossary
from .ingest.pdf import Ingested
from .models import Settings
from .providers import rates

DEFAULT_MODEL = "claude-sonnet-5-5"
FAILURES_SHOWN = 10  # 失敗の理由を画面に出す段落の数の上限


def model_for(provider: str, given: str | None, settings: Settings) -> str:
    """使うモデルを決める。``--model`` があればそれ、なければプロバイダの既定。

    Raises:
        click.ClickException: ローカルか OpenRouter で、モデルがどこにも書かれていないとき。
    """
    if provider == "fake":
        return "fake"
    if given:
        return given
    defaults = {
        "anthropic": DEFAULT_MODEL,
        "local": settings.local.model,
        "openrouter": settings.openrouter.model,
    }
    if not defaults[provider]:
        raise click.ClickException(
            f"no model for {provider}: pass --model or set {provider}.model in providers.yaml"
        )
    return defaults[provider]


OUTDATED = """
select count(*)
from current_translations as t
inner join segments as s on t.segment_id = s.id
where
  s.book_id = ?
  and t.status in ('done', 'flagged')
  and (t.prompt_ver != ? or t.glossary_ver != ?)
"""


def ingested(book: str, got: Ingested) -> None:
    """取り込んだページの数を知らせる。見開きを分けたときは、そのことも知らせる。"""
    where = f" from {got.spreads} two-page spreads" if got.spreads else ""
    click.echo(f"{book}: extracted {got.pages} pages{where} (sha256 {got.sha256[:12]}…)")


def failures(conn: sqlite3.Connection, book: str) -> None:
    """いま失敗のままになっている段落と、その理由を知らせる。"""
    rows = conn.execute(queries.FAILED, (book,)).fetchall()
    if not rows:
        return
    click.echo(
        f"failed: {len(rows)} paragraph(s); run translate again to retry "
        f"(given up after {tr.MAX_FAILED} failures)"
    )
    for row in rows[:FAILURES_SHOWN]:
        click.echo(f"  {row['segment_id']} (attempt {row['attempt']}): {row['error']}")
    if len(rows) > FAILURES_SHOWN:
        click.echo(f"  ... and {len(rows) - FAILURES_SHOWN} more")


def glossary_note(glossary: Glossary, book: str) -> None:
    """どの層を読んで、確定項目がいくつあるかを表示する。

    本のファイルがないと作者の層が読まれないので、そのときは作り方も示す。
    """
    counts = {layer: 0 for layer in glossary.sources}
    for entry in glossary.locked:
        counts[entry.layer] = counts.get(entry.layer, 0) + 1
    used = ", ".join(f"{layer} {n}" for layer, n in counts.items()) or "none"
    click.echo(f"glossary: {len(glossary.locked)} locked terms ({used})")
    if not glossary.book_file:
        click.echo(
            f"note: glossary/books/{book}.yaml not found, so only global is used; "
            "create it with a line like 'layers: [global, authors/deleuze_guattari]'"
        )


def hint_outdated(conn: sqlite3.Connection, scope: tr.Scope) -> None:
    """古い設定で訳した段落があれば、``--refresh`` で揃えられると知らせる。

    古い設定とは、プロンプトの版、文脈の幅、用語集のどれかがいまと違うこと。
    """
    key = (scope.book, scope.prompt_ver, scope.glossary_ver)
    (n,) = conn.execute(OUTDATED, key).fetchone()
    if n:
        click.echo(
            f"note: {n} paragraph(s) were translated with an older prompt, context or "
            "glossary; add --refresh to redo them"
        )


def reuse(conn: sqlite3.Connection, segments: list[sqlite3.Row]) -> list[sqlite3.Row]:
    """同じ原文の訳を使い回し、使い回した数を表示する。"""
    remaining = tr.reuse(conn, segments)
    if len(remaining) != len(segments):
        n = len(segments) - len(remaining)
        click.echo(f"reused {n} existing translations of identical text")
    return remaining


def verbatim(
    conn: sqlite3.Connection, scope: tr.Scope, segments: list[sqlite3.Row], dry_run: bool
) -> list[sqlite3.Row]:
    """数字や記号だけの段落を、訳さずに原文のまま入れ、その数を表示する。

    ``--dry-run`` のときは何も書かず、見積もりから外すだけにする。
    """
    if dry_run:
        remaining = [seg for seg in segments if tr.has_words(seg["src"])]
    else:
        remaining = tr.keep_verbatim(conn, scope, segments)
    if len(remaining) != len(segments):
        n = len(segments) - len(remaining)
        click.echo(f"copied {n} paragraph(s) without words (numbers, symbols) as they are")
    return remaining


def drop_oversized(segments: list[sqlite3.Row]) -> list[sqlite3.Row]:
    """1 回で訳しきれない長さの段落を外し、その ID を表示する。"""
    too_long = [seg["id"] for seg in segments if not tr.fits(seg)]
    if too_long:
        shown = ", ".join(too_long[:3]) + (" …" if len(too_long) > 3 else "")
        click.echo(f"skipped {len(too_long)} paragraph(s) too long for one request: {shown}")
    return [seg for seg in segments if tr.fits(seg)]


def plan(
    conn: sqlite3.Connection, spec: tr.Spec, segments: list[sqlite3.Row], settings: Settings
) -> tuple[list[tr.Job], pricing.Estimate]:
    """リクエストを組み立てて見積もり、その内容を表示する。

    Raises:
        click.ClickException: 本が登録されていない、または単価を知らないモデルのとき。
    """
    try:
        jobs = tr.build_jobs(conn, spec, segments)
        est = tr.estimate_jobs(jobs, rates(spec.provider, spec.model, settings))
    except (LookupError, pricing.UnknownModelError) as exc:
        raise click.ClickException(str(exc.args[0])) from None
    click.echo(
        f"{spec.book}: {est.requests} paragraphs / {spec.provider} {spec.model} / "
        f"glossary {spec.glossary.version} ({len(spec.glossary.locked)} locked terms)\n"
        f"  input ~{est.system_tokens + est.user_tokens:,} tokens "
        f"({est.system_tokens:,} shared), output ~{est.output_tokens:,} tokens\n"
        f"  estimated cost: ${est.expected_usd:.2f} if the cache hits, "
        f"${est.upper_usd:.2f} if it never does"
    )
    return jobs, est


def _minutes(seconds: float) -> str:
    return f"{seconds / 60:.0f}m" if seconds >= 90 else f"{seconds:.0f}s"


def progress_line(w: tr.Waiting, now: datetime) -> str:
    """処理中の Batch 1 つの進み具合を 1 行にする。

    済んだ割合と経過時間から、残り時間を素朴に見積もる (Batch は一定の速さで
    進むとは限らないので、目安にすぎない)。
    """
    elapsed = (now - datetime.fromisoformat(w.started_at)).total_seconds()
    pct = 100 * w.done / w.total if w.total else 0
    line = f"  batch {w.run_id}: {w.done}/{w.total} done ({pct:.0f}%), {_minutes(elapsed)} elapsed"
    if 0 < w.done < w.total:
        line += f", ~{_minutes(elapsed * (w.total - w.done) / w.done)} left"
    return line


def collected(result: tr.Collected, book: str) -> None:
    """``collect`` の結果と、処理中の Batch の進み具合を表示する。"""
    click.echo(
        f"{book}: {result.done} translated, {result.failed} failed, cost ${result.cost_usd:.2f}"
    )
    now = datetime.now(UTC)
    for waiting in result.waiting:
        click.echo(progress_line(waiting, now))
    if result.waiting:
        click.echo(f"  still running: wait with `ir1s collect {book} --wait`")


def counter(done: int, total: int) -> None:
    """同期型のプロバイダが 1 件訳すたびに、その場で件数を書き換えて表示する。"""
    click.echo(f"\r  translating {done}/{total}", nl=done == total, err=True)
