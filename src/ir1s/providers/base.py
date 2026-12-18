"""プロバイダのインターフェース。

流れは submit → poll → results → cleanup。同期でしか呼べない API をつなぐときは、
submit の中で呼び終えて、poll がすぐ ``ended`` を返すようにする。

相手とのやりとりに失敗したときは、:class:`ProviderError` を投げる。
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Protocol

from ..models import TranslateRequest, TranslateResult
from ..pricing import Rates


class ProviderError(RuntimeError):
    """プロバイダとのやりとりに失敗した。メッセージは、そのまま画面に出せる形にする。

    鍵が違う、相手に届かない、相手がエラーを返した、といった場合。原文や応答の
    中身は入れない。
    """


@dataclass(frozen=True)
class BatchStatus:
    """Batch の進み具合。

    Attributes:
        ended: 処理が終わり、結果を引けるか。
        done: 処理が終わったリクエストの数 (成功も失敗も含む)。
        total: リクエストの総数。分からなければ 0。
    """

    ended: bool
    done: int = 0
    total: int = 0


class Provider(Protocol):
    """翻訳リクエストをまとめて処理する相手。

    Attributes:
        name: プロバイダの名前。runs テーブルに記録する。
        max_batch: 1 回の submit に入れるリクエスト数の上限。
    """

    name: str
    max_batch: int

    def rates(self, model: str) -> Rates:
        """そのモデルの単価。応答に請求額がないときの費用の計算に使う。"""
        ...

    def submit(self, requests: Sequence[TranslateRequest]) -> str:
        """リクエストをまとめて投げる。

        Returns:
            あとで結果を引くためのハンドル。別のプロセスからでも使える文字列にする。
        """
        ...

    def poll(self, handle: str) -> BatchStatus:
        """処理が終わったか、どこまで進んだかを確かめる。"""
        ...

    def results(self, handle: str) -> Iterator[TranslateResult]:
        """結果を 1 件ずつ返す。順序はリクエストと同じとは限らない。"""
        ...

    def cleanup(self, handle: str) -> None:
        """相手側に残っている入出力を消す。"""
        ...
