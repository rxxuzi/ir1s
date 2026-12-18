"""LLM プロバイダ。どれも :class:`ir1s.providers.base.Provider` の形で扱う。

- ``anthropic`` Claude の Message Batches API。
- ``openrouter`` OpenRouter (OpenAI 互換)。いろいろなモデルを従量で使える。
- ``local`` 手元か LAN 内の推論サーバー (Ollama、llama.cpp など)。原文が外に出ない。
- ``fake`` API を呼ばないダミー。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .. import pricing
from ..config import get_api_key, optional_api_key
from ..models import Settings
from .base import Provider
from .chat import ChatProvider, Endpoint, Progress, endpoint_url
from .fake import FakeProvider

NAMES = ("anthropic", "openrouter", "local", "fake")
OPENROUTER_URL = "https://openrouter.ai/api/v1"


def rates(name: str, model: str, settings: Settings) -> pricing.Rates:
    """プロバイダとモデルの単価。API キーは要らない (見積もりだけのときに使う)。

    Raises:
        ir1s.pricing.UnknownModelError: 単価を知らないモデルのとき。
    """
    if name in ("local", "fake"):
        return pricing.FREE
    if name == "anthropic":
        return pricing.anthropic(model)
    price = settings.openrouter.prices.get(model)
    if price is None:
        raise pricing.UnknownModelError(
            f"no price for {model}: add it to openrouter.prices in providers.yaml"
        )
    return pricing.Rates(*price)


def _openrouter_options(settings: Settings, model: str) -> dict[str, Any]:
    conf = settings.openrouter
    prompt, completion = conf.prices[model]
    return {
        "temperature": conf.temperature,
        "provider": {
            "data_collection": conf.data_collection,
            "zdr": conf.zdr,
            "max_price": {"prompt": prompt, "completion": completion},
        },
    }


def _openrouter(settings: Settings, spool: Path, progress: Progress | None) -> ChatProvider:
    conf = settings.openrouter
    endpoint = Endpoint(
        name="openrouter",
        url=endpoint_url(OPENROUTER_URL, allow_private_http=False),
        key=lambda: get_api_key("openrouter"),
        options=lambda model: _openrouter_options(settings, model),
        rates=lambda model: rates("openrouter", model, settings),
        concurrency=conf.concurrency,
        timeout=conf.timeout,
    )
    return ChatProvider(endpoint, spool, progress)


def _local(settings: Settings, spool: Path, progress: Progress | None) -> ChatProvider:
    conf = settings.local
    endpoint = Endpoint(
        name="local",
        url=endpoint_url(conf.base_url, allow_private_http=True),
        key=lambda: optional_api_key("local"),
        options=lambda _model: {"temperature": conf.temperature},
        rates=lambda _model: pricing.FREE,
        concurrency=conf.concurrency,
        timeout=conf.timeout,
    )
    return ChatProvider(endpoint, spool, progress)


def get_provider(
    name: str, settings: Settings, spool: Path, progress: Progress | None = None
) -> Provider:
    """名前からプロバイダを作る。

    Args:
        name: :data:`NAMES` のどれか。
        settings: ``providers.yaml`` の中身。
        spool: 同期型のプロバイダが結果を一時的に置くディレクトリ。
        progress: 同期型のプロバイダが 1 件終えるたびに呼ぶ関数 (済んだ数, 総数)。

    Raises:
        ValueError: 知らない名前、または接続先の URL が正しくないとき。
        ir1s.config.MissingKeyError: Anthropic の API キーが見つからないとき。
            OpenRouter のキーは、送る直前に探す。
    """
    if name == "fake":
        return FakeProvider()
    if name == "anthropic":
        from .anthropic import AnthropicProvider

        return AnthropicProvider(get_api_key("anthropic"))
    if name == "openrouter":
        return _openrouter(settings, spool, progress)
    if name == "local":
        return _local(settings, spool, progress)
    raise ValueError(f"unknown provider: {name} ({' / '.join(NAMES)})")


__all__ = ["NAMES", "FakeProvider", "Provider", "get_provider", "rates"]
