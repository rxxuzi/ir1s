"""コマンドライン。工程の名前がそのままサブコマンドになる。

ひととおりの流れ::

    ir1s ingest book.pdf --book ao --title "..." --author "..."
    ir1s clean ao
    ir1s structure ao
    ir1s status ao
    ir1s translate ao --chapter ch01 --dry-run
    ir1s translate ao --chapter ch01
    ir1s collect ao --wait
    ir1s qa ao
    ir1s export ao --format epub

画面に本文やプロンプトは出さない (``show`` だけは別)。出すのは ID、件数、
トークン数、費用だけ。

画面に出る文 (メッセージ、エラー、``--help``) は英語にする。そのため、コマンドの
docstring だけは英語で書いてある。
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import click
from pydantic import BaseModel

from . import __version__, config, db
from . import clean as clean_mod
from . import qa as qa_mod
from . import report as rp
from . import structure as structure_mod
from . import translate as tr
from .export.epub import export_epub
from .export.jsonout import export_json
from .export.text import export_text
from .export.xliff import export_xliff
from .glossary import Glossary, GlossaryError
from .ids import check_slug
from .ingest.pdf import ingest_pdf
from .ingest.sandbox import IngestError
from .models import CleanPage, PageDump, Settings
from .prompts import Window
from .providers import NAMES, Provider, get_provider

POLL_SECONDS = 30

UPSERT_BOOK = """
insert into books (id, title, author, lang, source_sha256, created_at)
values (:book, :title, :author, :lang, :sha, :now)
on conflict (id) do update set
  title = excluded.title,
  author = excluded.author,
  lang = excluded.lang,
  source_sha256 = excluded.source_sha256
"""
STATUS = """
with pending as (
  select
    s.chapter,
    count(*) as n
  from translations as t
  inner join segments as s on t.segment_id = s.id
  where s.book_id = :book and t.status = 'pending'
  group by s.chapter
)

select
  c.chapter,
  c.title,
  c.translate,
  count(s.id) as segs,
  coalesce(sum(length(s.src) - length(replace(s.src, ' ', '')) + 1), 0) as words,
  coalesce(sum(t.status in ('done', 'accepted')), 0) as ok,
  coalesce(sum(t.status = 'flagged'), 0) as flagged,
  coalesce(p.n, 0) as pending
from chapters as c
left join segments as s
  on c.book_id = s.book_id and c.chapter = s.chapter and s.kind != 'break'
left join current_translations as t on s.id = t.segment_id
left join pending as p on c.chapter = p.chapter
where c.book_id = :book
group by c.chapter
order by c.ord
"""
SHOW = """
select
  s.id,
  s.kind,
  s.src,
  t.tgt
from segments as s
left join current_translations as t on s.id = t.segment_id
where s.book_id = ? and s.chapter = ? and s.ord >= ?
order by s.ord
limit ?
"""
FINDINGS = """
select
  f.rule,
  count(*) as n
from qa_findings as f
inner join segments as s on f.segment_id = s.id
where s.book_id = ?
group by f.rule
order by n desc
"""


@dataclass
class Ctx:
    """全コマンドで共有するもの。

    Attributes:
        paths: ファイルの置き場所。
    """

    paths: config.Paths

    def conn(self) -> sqlite3.Connection:
        """DB を開く。"""
        return db.connect(self.paths.db)

    def settings(self) -> Settings:
        """``providers.yaml`` を読む。中身が正しくなければ、エラーにして終わる。"""
        try:
            return config.load_settings(self.paths.settings)
        except config.SettingsError as exc:
            raise click.ClickException(str(exc)) from None

    def provider(self, name: str, settings: Settings) -> Provider:
        """プロバイダを作る。キーや URL が正しくなければ、エラーにして終わる。"""
        try:
            return get_provider(name, settings, self.paths.spool, rp.counter)
        except (config.MissingKeyError, ValueError) as exc:
            raise click.ClickException(str(exc)) from None

    def glossary(self, book: str) -> Glossary:
        """その本の用語集を読む。中身が正しくなければ、エラーにして終わる。"""
        try:
            return Glossary.load(self.paths.glossary_dir, book, db.book_lang(self.conn(), book))
        except GlossaryError as exc:
            raise click.ClickException(str(exc)) from None


@dataclass(frozen=True)
class TranslateOpts:
    """``translate`` コマンドのオプション。意味は各オプションの help を参照。"""

    chapter: str | None
    limit: int | None
    provider_name: str
    model: str | None
    dry_run: bool
    max_cost: float
    retry: bool
    refresh: bool
    no_cache: bool
    context: Window


def _book(_ctx: click.Context, _param: click.Parameter, value: str) -> str:
    try:
        return check_slug(value, "book")
    except ValueError as exc:
        raise click.BadParameter(str(exc)) from None


def _window(_ctx: click.Context, _param: click.Parameter, value: str) -> Window:
    try:
        return Window.parse(value)
    except ValueError as exc:
        raise click.BadParameter(str(exc)) from None


def _read[M: BaseModel](path: Path, model: type[M], hint: str) -> list[M]:
    if not path.is_file():
        raise click.ClickException(hint)
    with path.open(encoding="utf-8") as fh:
        return [model.model_validate_json(line) for line in fh]


book_arg = click.argument("book", callback=_book)
provider_opt = click.option(
    "--provider", "provider_name", type=click.Choice(NAMES), default="anthropic", show_default=True
)


@click.group()
@click.version_option(__version__)
@click.option(
    "--data-dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=Path("data"),
    envvar="IR1S_DATA",
    show_default=True,
    help="Where per-book working files and the database live.",
)
@click.option(
    "--glossary-dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=Path("glossary"),
    envvar="IR1S_GLOSSARY",
    show_default=True,
    help="Where the glossary YAML files live.",
)
@click.option(
    "--providers",
    "settings",
    type=click.Path(dir_okay=False, path_type=Path),
    default=Path("providers.yaml"),
    envvar="IR1S_PROVIDERS",
    show_default=True,
    help="Settings for the local and OpenRouter providers.",
)
@click.pass_context
def main(ctx: click.Context, data_dir: Path, glossary_dir: Path, settings: Path) -> None:
    """Translate books you own into Japanese, paragraph by paragraph."""
    ctx.obj = Ctx(config.Paths(data_dir, glossary_dir, settings))


@main.command()
@click.argument("source", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--book", required=True, callback=_book, help="Book id (a-z, 0-9, _).")
@click.option("--title", required=True, help="Title, used in prompts and the EPUB.")
@click.option("--author", default="", help="Author.")
@click.option("--lang", default="en", show_default=True, help="Source language.")
@click.pass_obj
def ingest(ctx: Ctx, /, source: Path, **meta: str) -> None:
    """Extract lines from a PDF, page by page, in a resource-limited subprocess."""
    if source.suffix.lower() != ".pdf":
        raise click.ClickException("only PDF input is supported for now")
    book = meta["book"]
    try:
        pages, sha = ingest_pdf(source, ctx.paths.pages(book))
    except IngestError as exc:
        raise click.ClickException(str(exc)) from None
    with ctx.conn() as conn:
        conn.execute(UPSERT_BOOK, {**meta, "sha": sha, "now": db.now()})
    click.echo(f"{book}: extracted {pages} pages (sha256 {sha[:12]}…)")


@main.command()
@book_arg
@click.pass_obj
def clean(ctx: Ctx, book: str) -> None:
    """Merge fragments into lines and strip running heads and page numbers."""
    dumps = _read(ctx.paths.pages(book), PageDump, f"run ingest first: {book}")
    pages, body = clean_mod.clean_pages(dumps)
    with ctx.paths.clean(book).open("w", encoding="utf-8") as fh:
        fh.writelines(page.model_dump_json() + "\n" for page in pages)
    heads = sum(1 for p in pages if p.head)
    click.echo(f"{book}: body size {body}pt, running heads removed on {heads}/{len(pages)} pages")


@main.command()
@book_arg
@click.pass_obj
def structure(ctx: Ctx, book: str) -> None:
    """Split the text into sections and paragraphs and store them."""
    pages = _read(ctx.paths.clean(book), CleanPage, f"run clean first: {book}")
    conn = ctx.conn()
    if conn.execute("select 1 from books where id = ?", (book,)).fetchone() is None:
        raise click.ClickException(f"unknown book: {book}")
    body = clean_mod.body_size(row for page in pages for row in page.rows)
    sections = structure_mod.build(pages, body)
    count = structure_mod.store(conn, book, sections)
    click.echo(f"{book}: {len(sections)} sections, {count} segments")


@main.command()
@book_arg
@click.pass_obj
def status(ctx: Ctx, book: str) -> None:
    """Show progress per section."""
    rows = ctx.conn().execute(STATUS, {"book": book}).fetchall()
    if not rows:
        raise click.ClickException(f"no segments: {book}")
    click.echo(
        f"{'section':<26}{'on':>3}{'paras':>7}{'words':>8}{'done':>6}{'flag':>6}{'wait':>6}  title"
    )
    for r in rows:
        mark = "x" if r["translate"] else "-"
        click.echo(
            f"{r['chapter']:<26}{mark:>3}{r['segs']:>7}{r['words']:>8}"
            f"{r['ok']:>6}{r['flagged']:>6}{r['pending']:>6}  {r['title'][:40]}"
        )
    on = [r for r in rows if r["translate"]]
    segs, words = sum(r["segs"] for r in on), sum(r["words"] for r in on)
    click.echo(f"to translate: {len(on)} sections, {segs} paragraphs, {words} words")


@main.command()
@book_arg
@click.option("--on", "turn_on", multiple=True, help="Section to translate (repeatable).")
@click.option("--off", "turn_off", multiple=True, help="Section to skip (repeatable).")
@click.pass_obj
def chapters(ctx: Ctx, book: str, turn_on: tuple[str, ...], turn_off: tuple[str, ...]) -> None:
    """Choose which sections get translated."""
    changes = [(1, name) for name in turn_on] + [(0, name) for name in turn_off]
    with ctx.conn() as conn:
        for flag, name in changes:
            cur = conn.execute(
                "update chapters set translate = ? where book_id = ? and chapter = ?",
                (flag, book, name),
            )
            if not cur.rowcount:
                raise click.ClickException(f"no such section: {name}")
    click.echo(f"{book}: {len(turn_on)} turned on, {len(turn_off)} turned off")


@main.command()
@book_arg
@click.argument("chapter")
@click.option("-n", "count", default=5, show_default=True, help="How many to show.")
@click.option(
    "--from", "start", default=1, show_default=True, help="Start at this paragraph number."
)
@click.pass_obj
def show(ctx: Ctx, book: str, chapter: str, count: int, start: int) -> None:
    """Print paragraphs so you can check how the text was split."""
    for r in ctx.conn().execute(SHOW, (book, chapter, start, count)):
        click.echo(f"[{r['id']}] {r['kind']}\n{r['src']}")
        if r["tgt"]:
            click.echo(f"→ {r['tgt']}")
        click.echo()


@main.command()
@book_arg
@click.option("--chapter", help="Only this section.")
@click.option("--limit", type=click.IntRange(min=1), help="At most this many paragraphs.")
@provider_opt
@click.option(
    "--model", help="Model id. Defaults: anthropic claude-sonnet-5-5; others from providers.yaml."
)
@click.option(
    "--dry-run", is_flag=True, help="Print counts and the cost estimate without sending anything."
)
@click.option(
    "--max-cost",
    type=float,
    default=5.0,
    show_default=True,
    help="Refuse to send if the upper cost estimate (USD) exceeds this.",
)
@click.option("--retry", is_flag=True, help="Also retranslate paragraphs that qa flagged.")
@click.option(
    "--refresh",
    is_flag=True,
    help="Also retranslate paragraphs done with an older prompt, context or glossary.",
)
@click.option("--no-cache", is_flag=True, help="Do not use prompt caching.")
@click.option(
    "--context",
    callback=_window,
    default="2:2",
    show_default=True,
    help="Paragraphs of source text shown before:after the one being translated.",
)
@click.pass_obj
def translate(ctx: Ctx, /, book: str, **options: Any) -> None:
    """Send paragraphs for translation; fetch Anthropic batch results with collect."""
    opts = TranslateOpts(**options)
    settings, glossary = ctx.settings(), ctx.glossary(book)
    if not glossary.allows(opts.provider_name):
        raise click.ClickException(
            f"refused: {book} may only be sent to {', '.join(glossary.providers or [])} "
            f"(providers in glossary/books/{book}.yaml)"
        )
    model = rp.model_for(opts.provider_name, opts.model, settings)
    conn = ctx.conn()
    spec = tr.Spec(book, model, glossary, not opts.no_cache, opts.provider_name, opts.context)
    versions = (glossary.version, opts.context.version)
    scope = tr.Scope(book, model, opts.chapter, opts.limit, opts.retry, opts.refresh, *versions)
    rp.glossary_note(glossary, book)
    segments = tr.needing(conn, scope)
    # 訳し直すときは、古い訳を使い回すと意味がない
    if not (opts.dry_run or opts.refresh):
        segments = rp.reuse(conn, segments)
    segments = rp.drop_oversized(segments)
    if not opts.refresh:
        rp.hint_outdated(conn, scope)
    if not segments:
        click.echo("nothing to translate")
        return
    jobs, est = rp.plan(conn, spec, segments, settings)
    if opts.dry_run:
        return
    if est.upper_usd > opts.max_cost:
        raise click.ClickException(
            f"upper estimate ${est.upper_usd:.2f} exceeds --max-cost ${opts.max_cost:.2f}; "
            "nothing was sent"
        )
    provider = ctx.provider(opts.provider_name, settings)
    runs = tr.submit(conn, provider, spec, jobs)
    click.echo(f"  submitted as {len(runs)} batch(es)")
    rp.collected(tr.collect(conn, provider, book), book)


@main.command()
@book_arg
@provider_opt
@click.option("--wait", is_flag=True, help="Check every 30 seconds until every batch has finished.")
@click.pass_obj
def collect(ctx: Ctx, book: str, provider_name: str, wait: bool) -> None:
    """Store the results of finished batches and delete them from the provider."""
    provider = ctx.provider(provider_name, ctx.settings())
    conn = ctx.conn()
    while True:
        result = tr.collect(conn, provider, book)
        rp.collected(result, book)
        if not (wait and result.waiting_runs):
            return
        time.sleep(POLL_SECONDS)


@main.command()
@book_arg
@click.pass_obj
def qa(ctx: Ctx, book: str) -> None:
    """Check translations against the rules and flag the suspicious ones."""
    conn = ctx.conn()
    checked, flagged = qa_mod.run(conn, book, ctx.glossary(book))
    click.echo(f"{book}: checked {checked}, flagged {flagged}")
    for row in conn.execute(FINDINGS, (book,)):
        click.echo(f"  {row['rule']}: {row['n']}")


@main.command()
@book_arg
@click.option(
    "--format",
    "fmt",
    type=click.Choice(["epub", "xliff", "json", "txt"]),
    default="epub",
    show_default=True,
)
@click.option("--chapter", help="Only this section (even one that is switched off).")
@click.option(
    "-o",
    "--output",
    type=click.Path(path_type=Path),
    help="Write here instead of data/<book>/out/ (a directory for json).",
)
@click.pass_obj
def export(ctx: Ctx, book: str, fmt: str, chapter: str | None, output: Path | None) -> None:
    """Write a bilingual EPUB, XLIFF 2.1, JSON for a reader app, or plain text."""
    out = ctx.paths.out_dir(book)
    stem = f"{book}-{chapter}" if chapter else book
    writers: dict[str, tuple[Callable[..., Path], Path]] = {
        "epub": (export_epub, out / f"{stem}.epub"),
        "xliff": (export_xliff, out / f"{stem}.xlf"),
        "json": (export_json, out / f"{stem}-json"),
        "txt": (export_text, out / f"{stem}.txt"),
    }
    write, target = writers[fmt]
    # 原語の併記は読むための形式だけ。XLIFF と JSON には、訳文をそのまま出す
    extra = {"glossary": ctx.glossary(book)} if fmt in {"epub", "txt"} else {}
    try:
        path = write(ctx.conn(), book, output or target, chapter, **extra)
    except LookupError as exc:
        raise click.ClickException(str(exc.args[0])) from None
    click.echo(f"wrote {path}")


@main.group()
def key() -> None:
    """Manage API keys in the OS keychain."""


@key.command("set")
@click.argument("provider", type=click.Choice(sorted(config.ENV_KEYS)))
def key_set(provider: str) -> None:
    """Prompt for a key (hidden) and store it in the keychain."""
    secret = click.prompt(f"{provider} API key", hide_input=True).strip()
    try:
        config.set_api_key(provider, secret)
    except Exception as exc:
        # キーチェーンのバックエンドごとに違う例外が出る。種類だけ見せて環境変数に誘導する
        env = config.ENV_KEYS[provider]
        raise click.ClickException(
            f"keychain unavailable ({type(exc).__name__}): set {env} instead"
        ) from None
    click.echo(f"{provider}: stored ({config.mask(secret)})")


if __name__ == "__main__":
    main()
