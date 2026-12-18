"""Anthropic の Message Batches API。

- ツールは渡さない。モデルができるのは文章を返すことだけ。
- system (訳し方の指示と共通の用語集) にはキャッシュの印をつける。
  Batch は 5 分以上かかることが多いので、保持時間は 1 時間にする。
- Batch の入出力は相手側に最大 29 日残る。結果を受け取ったら cleanup() で消す。
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from typing import Any

import anthropic
from anthropic.types.messages import MessageBatchIndividualResponse

from .. import pricing
from ..models import TranslateRequest, TranslateResult
from .base import BatchStatus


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
    if message.stop_reason == "max_tokens":
        return TranslateResult(custom_id=entry.custom_id, ok=False, error="max_tokens")
    usage = message.usage
    return TranslateResult(
        custom_id=entry.custom_id,
        ok=True,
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
        return self._client.messages.batches.create(requests=payload).id

    def poll(self, handle: str) -> BatchStatus:
        """Batch の処理が終わったか、何件済んだかを確かめる。"""
        batch = self._client.messages.batches.retrieve(handle)
        counts = batch.request_counts
        done = counts.succeeded + counts.errored + counts.canceled + counts.expired
        return BatchStatus(batch.processing_status == "ended", done, done + counts.processing)

    def results(self, handle: str) -> Iterator[TranslateResult]:
        """結果を 1 件ずつ返す。

        エラー・期限切れ・取り消しになったリクエストと、``max_tokens`` で
        途中で切れた応答は ``ok=False`` にする。
        """
        for entry in self._client.messages.batches.results(handle):
            yield _result(entry)

    def cleanup(self, handle: str) -> None:
        """Batch を相手側から削除する。"""
        self._client.messages.batches.delete(handle)
