"""料金の見積もり。請求の正本は各社のコンソールで、ここの数字は目安。

Anthropic の単価と倍率は 2026-12-11 に公式ドキュメントで確認した値 (USD / 100 万トークン)。

- Batch の単価: https://platform.claude.com/docs/en/build-with-claude/batch-processing
- キャッシュ: https://platform.claude.com/docs/en/build-with-claude/prompt-caching
  1 時間キャッシュへの書き込みは入力単価の 2 倍。読み出しは 0.1 倍
  (Sonnet 5.5 と Opus 5.5 は 0.05 倍)。512 トークンに満たない system はキャッシュされない。

OpenRouter の単価は ``providers.yaml`` に自分で書く (モデルごとに違い、よく変わるため)。
ローカルのモデルは 0 円として扱う。応答に請求額が書かれていれば (OpenRouter)、
見積もりではなくそちらを記録する。

キャッシュが当たるかどうかは保証されないので、見積もりは「すべて当たった場合」と
「一度も当たらない場合」の 2 つを出す。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .models import TranslateResult

BATCH_PRICES: dict[str, tuple[float, float]] = {
    "claude-haiku-5-5": (0.05, 0.25),
    "claude-sonnet-5-5": (1.0, 5.0),
    "claude-opus-5-5": (2.0, 10.0),
}
"""Anthropic のモデルごとの Batch 単価 (入力, 出力)。"""

CACHE_READ = {"claude-sonnet-5-5": 0.05, "claude-opus-5-5": 0.05}
CACHE_READ_DEFAULT = 0.1
CACHE_WRITE_1H = 2.0
CACHE_MIN_TOKENS = 512


class UnknownModelError(KeyError):
    """単価を知らないモデル。"""


@dataclass(frozen=True)
class Rates:
    """あるモデルの単価。

    Attributes:
        prompt: 入力の単価 (USD / 100 万トークン)。
        completion: 出力の単価。
        cache_read: キャッシュから読んだ入力の、入力単価に対する倍率。
        cache_write: キャッシュに書いた入力の、入力単価に対する倍率。
        cache_min: キャッシュされる最短の長さ (トークン)。None ならキャッシュしない。
    """

    prompt: float
    completion: float
    cache_read: float = 1.0
    cache_write: float = 1.0
    cache_min: int | None = None


FREE = Rates(0.0, 0.0)
"""ローカルのモデルとダミーの単価。"""


@dataclass(frozen=True)
class Load:
    """見積もりの入力。

    Attributes:
        requests: リクエストの数。
        system_tokens: 1 リクエストあたりの共通部分 (system) のトークン数。
        user_tokens: 段落ごとの部分 (user) のトークン数の合計。
        output_tokens: 出力トークン数の合計。
    """

    requests: int
    system_tokens: int
    user_tokens: int
    output_tokens: int


@dataclass(frozen=True)
class Estimate:
    """見積もりの結果。

    Attributes:
        requests: リクエストの数。
        system_tokens: 共通部分のトークン数の合計 (全リクエストぶん)。
        user_tokens: 段落ごとの部分のトークン数の合計。
        output_tokens: 出力トークン数の合計。
        expected_usd: キャッシュがすべて当たった場合の費用。
        upper_usd: キャッシュが一度も当たらず、毎回書き込みになった場合の費用。
    """

    requests: int
    system_tokens: int
    user_tokens: int
    output_tokens: int
    expected_usd: float
    upper_usd: float


def anthropic(model: str) -> Rates:
    """Anthropic の Batch の単価。

    Raises:
        UnknownModelError: 単価を知らないモデルのとき。:data:`BATCH_PRICES` に足す。
    """
    if model not in BATCH_PRICES:
        raise UnknownModelError(f"no price for {model}: add it to BATCH_PRICES in pricing.py")
    prompt, completion = BATCH_PRICES[model]
    read = CACHE_READ.get(model, CACHE_READ_DEFAULT)
    return Rates(prompt, completion, read, CACHE_WRITE_1H, CACHE_MIN_TOKENS)


def estimate_tokens(text: str) -> int:
    """トークン数の概算。

    トークナイザを使わない。英数字は 3.5 文字で 1 トークン、それ以外 (日本語など) は
    1 文字 1.2 トークンとして数える。
    """
    ascii_chars = sum(1 for ch in text if ch.isascii())
    return math.ceil(ascii_chars / 3.5 + (len(text) - ascii_chars) * 1.2)


def estimate(rates: Rates, load: Load) -> Estimate:
    """投げる前の費用の見積もり。"""
    total_system = load.system_tokens * load.requests
    if rates.cache_min is None or load.system_tokens < rates.cache_min:
        expected = upper = float(total_system)
    else:
        rest = total_system - load.system_tokens
        expected = load.system_tokens * rates.cache_write + rest * rates.cache_read
        upper = total_system * rates.cache_write
    fixed = load.user_tokens * rates.prompt + load.output_tokens * rates.completion
    return Estimate(
        requests=load.requests,
        system_tokens=total_system,
        user_tokens=load.user_tokens,
        output_tokens=load.output_tokens,
        expected_usd=(expected * rates.prompt + fixed) / 1e6,
        upper_usd=(upper * rates.prompt + fixed) / 1e6,
    )


def actual(rates: Rates, result: TranslateResult) -> float:
    """1 リクエストの費用 (USD)。応答に請求額があればそれを、なければ単価から計算する。"""
    if result.cost_usd is not None:
        return result.cost_usd
    tokens_in = (
        result.in_tokens
        + result.cache_read_tokens * rates.cache_read
        + result.cache_write_tokens * rates.cache_write
    )
    return (tokens_in * rates.prompt + result.out_tokens * rates.completion) / 1e6
