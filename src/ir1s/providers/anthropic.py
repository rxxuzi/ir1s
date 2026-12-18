"""Anthropic の Message Batches API。

- ツールは渡さない。モデルができるのは文章を返すことだけ。
- system (訳し方の指示と共通の用語集) にはキャッシュの印をつける。
  Batch は 5 分以上かかることが多いので、保持時間は 1 時間にする。
- Batch の入出力は相手側に最大 29 日残る。結果を受け取ったら cleanup() で消す。
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any

import anthropic
from anthropic.types.messages import MessageBatchIndividualResponse

from .. import pricing
from ..models import TranslateRequest, TranslateResult
from .base import BatchStatus, ProviderError

COMPLETE = frozenset({"end_turn", "stop_sequence"})  # 最後まで書き終えた応答の stop_reason


def _explain(exc: anthropic.APIError) -> ProviderError:
    """SDK の例外を、画面に出せる短い説明にする。応答の本文は入れない。"""
    if isinstance(exc, anthropic.AuthenticationError):
        return ProviderError(
            "anthropic rejected the API key (HTTP 401); nothing was sent. "
            "Store a valid key with `ir1s key set anthropic` "
            "(the keychain is used before ANTHROPIC_API_KEY)"
        )
    if isinstance(exc, anthropic.APIStatusError):
        request = f", request {exc.request_id}" if exc.request_id else ""
        return ProviderError(
            f"anthropic returned HTTP {exc.status_code} ({type(exc).__name__}{request})"
        )
    return ProviderError(f"could not reach anthropic ({type(exc).__name__})")


@contextmanager
def _api() -> Iterator[None]:
    """SDK の呼び出しを包み、失敗を :class:`ProviderError` に直す。"""
    try:
        yield
    except anthropic.APIError as exc:
        raise _explain(exc) from None


def _params(request: TranslateRequest) -> dict[str, Any]:
    system: dict[str, Any] = {"type": "text", "text": request.system}
    if request.cache_system:
        system["cache_control"] = {"type": "ephemeral", "ttl": "1h"}
    return {
        "model": request.model,
        "max_tokens": request.max_tokens,
        "system": [system],
        "messages": [{"role": "user", "content": request.user}],
    }


def _result(entry: MessageBatchIndividualResponse) -> TranslateResult:
    result = entry.result
    if result.type != "succeeded":
        return TranslateResult(custom_id=entry.custom_id, ok=False, error=result.type)
    message = result.message
    usage = message.usage
    # 出力の上限で切れた応答 (max_tokens) や、モデルが断った応答 (refusal) は失敗にする。
    # 失敗でも課金されるので、トークン数は記録する
    complete = message.stop_reason in COMPLETE
    return TranslateResult(
        custom_id=entry.custom_id,
        ok=complete,
        error="" if complete else str(message.stop_reason),
        text="".join(block.text for block in message.content if block.type == "text"),
        in_tokens=usage.input_tokens,
        out_tokens=usage.output_tokens,
        cache_read_tokens=usage.cache_read_input_tokens or 0,
        cache_write_tokens=usage.cache_creation_input_tokens or 0,
    )


class AnthropicProvider:
    """Message Batches API を使うプロバイダ。

    API の上限は 1 Batch あたり 10 万件 / 256 MB。失敗したときのやり直しが
    軽く済むよう、``max_batch`` はそれよりずっと小さくしてある。

    Args:
        api_key: API キー。
        client: テストで通信を差し替えるためのクライアント。ふつうは渡さない。
    """

    name = "anthropic"
    max_batch = 5000

    def __init__(self, api_key: str, client: anthropic.Anthropic | None = None) -> None:
        self._client = client or anthropic.Anthropic(api_key=api_key, max_retries=3)

    def rates(self, model: str) -> pricing.Rates:
        """Batch の単価。"""
        return pricing.anthropic(model)

    def submit(self, requests: Sequence[TranslateRequest]) -> str:
        """Batch を作り、その ID (``msgbatch_...``) を返す。"""
        payload: Any = [{"custom_id": r.custom_id, "params": _params(r)} for r in requests]
        with _api():
            return self._client.messages.batches.create(requests=payload).id

    def poll(self, handle: str) -> BatchStatus:
        """Batch の処理が終わったか、何件済んだかを確かめる。"""
        with _api():
            batch = self._client.messages.batches.retrieve(handle)
        counts = batch.request_counts
        done = counts.succeeded + counts.errored + counts.canceled + counts.expired
        return BatchStatus(batch.processing_status == "ended", done, done + counts.processing)

    def results(self, handle: str) -> Iterator[TranslateResult]:
        """結果を 1 件ずつ返す。

        エラー・期限切れ・取り消しになったリクエストと、``max_tokens`` で
        途中で切れた応答は ``ok=False`` にする。
        """
        with _api():
            for entry in self._client.messages.batches.results(handle):
                yield _result(entry)

    def cleanup(self, handle: str) -> None:
        """Batch を相手側から削除する。"""
        with _api():
            self._client.messages.batches.delete(handle)
