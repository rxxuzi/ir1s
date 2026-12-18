"""API を呼ばないダミーのプロバイダ。テストと、通しの動作確認に使う。"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Sequence

from ..models import TranslateRequest, TranslateResult
from ..pricing import FREE, Rates, estimate_tokens
from .base import BatchStatus

_SOURCE_RE = re.compile(r"<source[^>]*>\n(.*)\n</source>", re.DOTALL)


def echo(request: TranslateRequest) -> str:
    """原文に「【仮訳】」をつけてそのまま返す。qa が訳し漏れを見つけられることも確かめられる。"""
    match = _SOURCE_RE.search(request.user)
    source = match.group(1) if match else ""
    return f"<translation>【仮訳】{source}</translation>"


class FakeProvider:
    """submit した時点で結果ができているプロバイダ。

    結果はメモリに持つので、同じプロセスの中でしか引けない。

    Args:
        respond: リクエストから応答の全文を作る関数。既定は :func:`echo`。

    Attributes:
        cleaned: cleanup されたハンドル。テストで確かめるためのもの。
    """

    name = "fake"
    max_batch = 1000

    def __init__(self, respond: Callable[[TranslateRequest], str] = echo) -> None:
        self._respond = respond
        self._store: dict[str, list[TranslateResult]] = {}
        self.cleaned: list[str] = []

    def _result(self, request: TranslateRequest) -> TranslateResult:
        text = self._respond(request)
        return TranslateResult(
            custom_id=request.custom_id,
            ok=True,
            text=text,
            in_tokens=estimate_tokens(request.user),
            out_tokens=estimate_tokens(text),
        )

    def rates(self, model: str) -> Rates:
        """常に 0 円。"""
        return FREE

    def submit(self, requests: Sequence[TranslateRequest]) -> str:
        """応答をその場で作って覚えておく。"""
        handle = f"fake-{len(self._store) + len(self.cleaned) + 1}"
        self._store[handle] = [self._result(r) for r in requests]
        return handle

    def poll(self, handle: str) -> BatchStatus:
        """覚えているハンドルなら終わっている。"""
        n = len(self._store.get(handle, []))
        return BatchStatus(handle in self._store, n, n)

    def results(self, handle: str) -> Iterator[TranslateResult]:
        """覚えている結果を返す。"""
        yield from self._store[handle]

    def cleanup(self, handle: str) -> None:
        """結果を忘れる。"""
        self._store.pop(handle, None)
        self.cleaned.append(handle)
