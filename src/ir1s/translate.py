"""翻訳: 訳す段落を選び、リクエストを組み、投げて、結果を取り込む。

文脈には前後の段落の「原文」だけを渡す。訳文を渡さないので段落どうしが互いを待たず、
全段落をまとめて Batch に投げられる。

ふつうの呼び方::

    spec = Spec(book, model, glossary)
    segments = reuse(conn, needing(conn, Scope(book, model)))
    jobs = build_jobs(conn, spec, segments)
    submit(conn, provider, spec, jobs)
    collect(conn, provider, book)      # Batch が終わるまで、あとから何度でも呼べる

訳文の状態 (translations.status):

- ``pending`` 投げて結果を待っている。
- ``done`` 訳文が入った。
- ``failed`` 応答が来なかった、または訳文の形でなかった。
- ``flagged`` qa で引っかかった (:mod:`ir1s.qa`)。
- ``accepted`` 人が直して確定した。
"""

from __future__ import annotations

import math
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass, field
from itertools import batched

from . import pricing
from .db import now
from .glossary import Glossary, render
from .ids import custom_id, parse_custom_id
from .models import TranslateRequest, TranslateResult
from .pricing import Estimate, Load, estimate_tokens
from .prompts import Around, Window, parse_translation, system_prompt, user_prompt
from .providers.base import BatchStatus, Provider
from .queries import (
    FAIL_MISSING,
    INSERT_COPY,
    INSERT_PENDING,
    INSERT_RUN,
    MEMORY_HIT,
    NEEDING,
    OPEN_RUNS,
    STORE_RESULT,
)

CONTEXT_KINDS = frozenset({"para", "quote", "verse", "note"})
VERBATIM = "verbatim"  # 原文をそのまま写した訳の model 欄
MAX_FAILED = 3  # 同じ原文でこの回数失敗した段落は、自動では投げ直さない
OUTPUT_RATIO = 1.8  # 見積もり用: 訳文のトークン数 ÷ 原文のトークン数
MAX_SRC_TOKENS = 5000  # これより長い段落は、訳文が出力の上限に収まらないので投げない
# 出力の上限 (max_tokens)。原文の長さに比例させる。上限に届かなければ費用は変わらないので、
# 余裕をもたせる。日本語の訳文は、英語の原文の 2〜3 倍のトークンになる
OUT_PER_SRC = 6
MIN_OUT_TOKENS = 1024
MAX_OUT_TOKENS = 16000
ERROR_HEAD_CHARS = 120  # 形の合わない応答の、記録しておく先頭の文字数


@dataclass(frozen=True)
class Scope:
    """どの範囲を訳すか。

    Attributes:
        book: 本の ID。
        model: これから使うモデルの ID。``fake`` の下書きをどう扱うかに関わる。
        chapter: このセクションだけに絞る。
        limit: 最大でこの数だけ。
        retry: qa で ``flagged`` になったものも対象にする。
        refresh: 古いプロンプト (``prompt_ver`` と違うもの) か、古い用語集
            (``glossary_ver`` と違うもの) で訳したものも対象にする。
            人が確定した訳 (``accepted``) は除く。
        glossary_ver: いまの用語集の版 (:attr:`ir1s.glossary.Glossary.version`)。
        prompt_ver: いまのプロンプトの版 (:attr:`ir1s.prompts.Window.version`)。
    """

    book: str
    model: str
    chapter: str | None = None
    limit: int | None = None
    retry: bool = False
    refresh: bool = False
    glossary_ver: str = ""
    prompt_ver: str = Window().version


@dataclass(frozen=True)
class Spec:
    """何を、どのモデルと用語集で訳すか。

    Attributes:
        book: 本の ID。
        model: モデルの ID。
        glossary: その本のために重ねた用語集。
        cache: system にプロンプトキャッシュの印をつけるか。
        provider: 送り先のプロバイダの名前。見積もりの単価を決めるのに使う。
        window: 文脈として見せる前後の段落の数。
    """

    book: str
    model: str
    glossary: Glossary
    cache: bool = True
    provider: str = "anthropic"
    window: Window = field(default_factory=Window)


@dataclass(frozen=True)
class Job:
    """1 段落ぶんの仕事。

    Attributes:
        segment_id: 訳すセグメント。
        attempt: そのセグメントで何回目の訳か (1 始まり)。
        src_hash: 投げた時点の原文のハッシュ。
        src_tokens: 原文のトークン数の概算。見積もりに使う。
        request: プロバイダに渡すリクエスト。
    """

    segment_id: str
    attempt: int
    src_hash: str
    src_tokens: int
    request: TranslateRequest


@dataclass(frozen=True)
class Waiting:
    """処理中の Batch 1 つの進み具合。

    Attributes:
        run_id: runs テーブルの ID。
        done: 処理が終わったリクエストの数。
        total: リクエストの総数。
        started_at: 投げた時刻 (UTC、ISO 8601)。
    """

    run_id: int
    done: int
    total: int
    started_at: str


@dataclass
class Collected:
    """:func:`collect` の集計。

    Attributes:
        done: 訳文が入った数。
        failed: 失敗にした数。
        waiting: まだ処理が終わっていない Batch の進み具合。
        cost_usd: 取り込んだぶんの費用。
    """

    done: int = 0
    failed: int = 0
    waiting: list[Waiting] = field(default_factory=list)
    cost_usd: float = 0.0

    @property
    def waiting_runs(self) -> int:
        """まだ処理が終わっていない Batch の数。"""
        return len(self.waiting)


def needing(conn: sqlite3.Connection, scope: Scope) -> list[sqlite3.Row]:
    """訳す必要のあるセグメントを、本の順に返す。

    いまの原文に対する ``pending`` / ``done`` / ``accepted`` の訳がないものが対象。
    原文が変わったセグメントは、古い訳があっても対象になる。訳さないセクションと
    区切りは除く。同じ原文で ``MAX_FAILED`` 回失敗したものは、暴走を防ぐために除く。

    ダミーのプロバイダ (``fake``) が入れた訳は下書きとして扱い、本物のモデルで
    訳すときには「まだ訳がない」ものと見なす。
    """
    params = {
        "book": scope.book,
        "model": scope.model,
        "chapter": scope.chapter,
        "retry": int(scope.retry),
        "refresh": int(scope.refresh),
        "prompt_ver": scope.prompt_ver,
        "glossary_ver": scope.glossary_ver,
        "max_failed": MAX_FAILED,
        "limit": -1 if scope.limit is None else scope.limit,
    }
    return conn.execute(NEEDING, params).fetchall()


def fits(seg: sqlite3.Row) -> bool:
    """1 回のリクエストで訳しきれる長さか。

    段落の切れ目がない実験的なテクストでは、数千語が 1 段落になることがある。
    そのまま投げると出力が途中で切れ、失敗を繰り返して費用だけがかかる。
    """
    return estimate_tokens(seg["src"]) <= MAX_SRC_TOKENS


def _next_attempt(conn: sqlite3.Connection, segment_id: str) -> int:
    (last,) = conn.execute(
        "select coalesce(max(attempt), 0) from translations where segment_id = ?", (segment_id,)
    ).fetchone()
    return int(last) + 1


def _copy(conn: sqlite3.Connection, seg: sqlite3.Row, hit: sqlite3.Row) -> None:
    row = (
        seg["id"],
        _next_attempt(conn, seg["id"]),
        seg["src_hash"],
        hit["model"],
        hit["prompt_ver"],
        hit["glossary_ver"],
        hit["tgt"],
        hit["status"],
        now(),
    )
    conn.execute(INSERT_COPY, row)


def reuse(conn: sqlite3.Connection, segments: Sequence[sqlite3.Row]) -> list[sqlite3.Row]:
    """同じ原文の訳がすでにあれば、写して使う (翻訳メモリ)。

    structure をやり直してセグメントの ID がずれたときや、同じ文が何度も出てくる
    ときに、訳し直しの費用をかけずに済む。人が確定した訳 (``accepted``) を優先する。

    Returns:
        使い回せる訳がなく、訳す必要が残ったセグメント。
    """
    remaining = []
    with conn:
        for seg in segments:
            hit = conn.execute(MEMORY_HIT, (seg["src_hash"],)).fetchone()
            if hit is None:
                remaining.append(seg)
            else:
                _copy(conn, seg, hit)
    return remaining


def has_words(text: str) -> bool:
    """訳すべき語を含むか。節の番号のように数字や記号だけの段落は訳さない。"""
    return any(ch.isalpha() for ch in text)


def keep_verbatim(
    conn: sqlite3.Connection, scope: Scope, segments: Sequence[sqlite3.Row]
) -> list[sqlite3.Row]:
    """語を含まない段落は、原文をそのまま訳文として入れる。

    番号つきの断章でできた本では、「63」だけの段落が数十できる。モデルに投げると、
    前後の段落を文脈として毎回送るので、何も訳さないのに費用がかかる。

    Returns:
        訳す必要が残ったセグメント。
    """
    remaining = []
    with conn:
        for seg in segments:
            if has_words(seg["src"]):
                remaining.append(seg)
                continue
            row = (
                seg["id"],
                _next_attempt(conn, seg["id"]),
                seg["src_hash"],
                VERBATIM,
                scope.prompt_ver,
                scope.glossary_ver,
                seg["src"],
                "done",
                now(),
            )
            conn.execute(INSERT_COPY, row)
    return remaining


def _chapter(conn: sqlite3.Connection, book: str, chapter: str) -> tuple[str, list[sqlite3.Row]]:
    row = conn.execute(
        "select summary from chapters where book_id = ? and chapter = ?", (book, chapter)
    ).fetchone()
    siblings = conn.execute(
        "select ord, kind, src from segments where book_id = ? and chapter = ? order by ord",
        (book, chapter),
    ).fetchall()
    return row["summary"] or "", siblings


def _job(
    conn: sqlite3.Connection,
    spec: Spec,
    system: str,
    seg: sqlite3.Row,
    chapter: tuple[str, list[sqlite3.Row]],
) -> Job:
    summary, siblings = chapter
    prose = [s for s in siblings if s["kind"] in CONTEXT_KINDS]
    before = [s["src"] for s in prose if s["ord"] < seg["ord"]]
    after = [s["src"] for s in prose if s["ord"] > seg["ord"]]
    window = spec.window
    around = Around(before[len(before) - window.before :], after[: window.after])
    terms = spec.glossary.matching(seg["src"], spec.book)
    attempt = _next_attempt(conn, seg["id"])
    src_tokens = estimate_tokens(seg["src"])
    request = TranslateRequest(
        custom_id=custom_id(seg["id"], attempt),
        model=spec.model,
        system=system,
        user=user_prompt(seg["src"], seg["kind"], around, summary, render(terms) if terms else ""),
        max_tokens=min(MAX_OUT_TOKENS, max(MIN_OUT_TOKENS, src_tokens * OUT_PER_SRC)),
        cache_system=spec.cache,
    )
    return Job(seg["id"], attempt, seg["src_hash"], src_tokens, request)


def build_jobs(conn: sqlite3.Connection, spec: Spec, segments: Sequence[sqlite3.Row]) -> list[Job]:
    """セグメントごとのリクエストを組み立てる。

    system は全リクエストで同じ (訳し方の指示、本の情報、共通の用語集)。
    user には、章の要約、その段落に出てくる本固有の用語、前後の段落の原文
    (``spec.window`` の数だけ)、訳す段落を入れる。

    Raises:
        LookupError: 本が登録されていないとき。
    """
    meta = conn.execute("select title, author from books where id = ?", (spec.book,)).fetchone()
    if meta is None:
        raise LookupError(f"unknown book: {spec.book}")
    shared = render(spec.glossary.shared(spec.book))
    system = system_prompt(meta["title"], meta["author"], shared)
    names = {seg["chapter"] for seg in segments}
    chapters = {name: _chapter(conn, spec.book, name) for name in names}
    return [_job(conn, spec, system, seg, chapters[seg["chapter"]]) for seg in segments]


def estimate_jobs(jobs: Sequence[Job], rates: pricing.Rates) -> Estimate:
    """投げる前の見積もり。出力は原文のトークン数の ``OUTPUT_RATIO`` 倍と見なす。"""
    load = Load(
        requests=len(jobs),
        system_tokens=estimate_tokens(jobs[0].request.system) if jobs else 0,
        user_tokens=sum(estimate_tokens(j.request.user) for j in jobs),
        output_tokens=math.ceil(sum(j.src_tokens for j in jobs) * OUTPUT_RATIO),
    )
    return pricing.estimate(rates, load)


def _open_run(
    conn: sqlite3.Connection, provider: Provider, spec: Spec, chunk: Sequence[Job]
) -> int:
    versions = (spec.window.version, spec.glossary.version)
    with conn:
        run_id = conn.execute(
            INSERT_RUN, (spec.book, provider.name, spec.model, len(chunk), now())
        ).lastrowid
        if run_id is None:
            raise RuntimeError("could not record the run")
        rows = [
            (j.segment_id, j.attempt, j.src_hash, spec.model, *versions, run_id, now())
            for j in chunk
        ]
        conn.executemany(INSERT_PENDING, rows)
    return run_id


def _cancel_run(conn: sqlite3.Connection, run_id: int) -> None:
    with conn:
        conn.execute("delete from translations where run_id = ?", (run_id,))
        conn.execute(
            "update runs set status = 'failed', finished_at = ? where id = ?", (now(), run_id)
        )


def submit(
    conn: sqlite3.Connection, provider: Provider, spec: Spec, jobs: Sequence[Job]
) -> list[int]:
    """リクエストを ``provider.max_batch`` 件ずつに分けて投げる。

    先に DB へ ``pending`` を書いてから投げる。投げたのに記録がない、という状態を
    作らないため。投げるのに失敗したら、その Batch の ``pending`` は取り消す。

    Returns:
        作った run の ID。

    Raises:
        Exception: プロバイダが投げた例外をそのまま通す。そこまでに投げ終えた
            Batch は記録に残り、:func:`collect` で取り込める。
    """
    run_ids = []
    for chunk in batched(jobs, provider.max_batch):
        run_id = _open_run(conn, provider, spec, chunk)
        try:
            handle = provider.submit([j.request for j in chunk])
        except BaseException:
            # Ctrl-C も含める。pending のまま残ると、その段落が二度と訳されない
            _cancel_run(conn, run_id)
            raise
        with conn:
            conn.execute("update runs set batch_id = ? where id = ?", (handle, run_id))
        run_ids.append(run_id)
    return run_ids


def _format_error(text: str) -> str:
    """``<translation>`` の形になっていない応答の、失敗の理由。

    あとで原因が分かるように、応答の先頭を少しだけ残す (DB の中だけ。画面には
    ``status`` で出る)。
    """
    head = " ".join(text.split())[:ERROR_HEAD_CHARS]
    return f"format: {head}" if head else "format: empty response"


def _store(
    conn: sqlite3.Connection, run_id: int, result: TranslateResult, cost: float
) -> bool | None:
    """結果を 1 件入れる。訳文が入れば True、失敗にしたら False、無視したら None。"""
    try:
        segment_id, attempt = parse_custom_id(result.custom_id)
    except ValueError:
        return None
    tgt = parse_translation(result.text) if result.ok else None
    params = {
        "tgt": tgt,
        "status": "done" if tgt else "failed",
        "error": None if tgt else (result.error or _format_error(result.text)),
        "in_tokens": result.in_tokens + result.cache_read_tokens + result.cache_write_tokens,
        "out_tokens": result.out_tokens,
        "cost": cost,
        "segment_id": segment_id,
        "attempt": attempt,
        "run_id": run_id,
    }
    # 応答に書かれた ID は信用しない。この run が投げた pending の行にしか当たらない
    if not conn.execute(STORE_RESULT, params).rowcount:
        return None
    return tgt is not None


def _collect_run(
    conn: sqlite3.Connection, provider: Provider, run: sqlite3.Row, total: Collected
) -> None:
    spent = 0.0
    rates = provider.rates(run["model"])
    for result in provider.results(run["batch_id"]):
        cost = pricing.actual(rates, result)
        stored = _store(conn, run["id"], result, cost)
        if stored is None:
            continue
        spent += cost
        total.done += stored
        total.failed += not stored
    total.failed += conn.execute(FAIL_MISSING, (run["id"],)).rowcount
    total.cost_usd += spent
    conn.execute(
        "update runs set status = 'finished', finished_at = ?, cost_usd = ? where id = ?",
        (now(), spent, run["id"]),
    )


def collect(conn: sqlite3.Connection, provider: Provider, book: str) -> Collected:
    """終わった Batch の結果を取り込み、相手側のデータを消す。

    まだ処理中の Batch は飛ばすので、終わるまで何度呼んでもよい。訳文の形でない
    応答と、結果が返らなかったリクエストは ``failed`` にする。1 つの Batch の
    取り込みは 1 つのトランザクションで行う。
    """
    total = Collected()
    for run in conn.execute(OPEN_RUNS, (book, provider.name)).fetchall():
        handle = run["batch_id"]
        status = provider.poll(handle) if handle else BatchStatus(False)
        if not status.ended:
            size = status.total or run["n_requests"]
            total.waiting.append(Waiting(run["id"], status.done, size, run["started_at"]))
            continue
        with conn:
            _collect_run(conn, provider, run, total)
        provider.cleanup(handle)
    return total
