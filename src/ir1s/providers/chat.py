"""OpenAI 互換の Chat Completions API。ローカルの推論サーバーと OpenRouter に使う。

どちらにも Batch はないので、``submit`` の中で同時に数件ずつ呼び終え、結果を
``data/spool/<handle>.jsonl`` に 1 件ずつ書く。``results`` はそれを読み、
``cleanup`` で消す。途中でプロセスが落ちても、書けたぶんは ``collect`` で取り込める。

通信は標準ライブラリ (urllib) だけで行う。安全のために:

- ツールは渡さない。送るのは system と user のメッセージだけ。
- リダイレクトには従わない (Authorization ヘッダを別のホストに渡さないため)。
- 平文の http は、ループバックと私設ネットワークのアドレスにだけ使える。
- エラーの文には HTTP の状態コードだけを書き、応答の本文は書かない。
- 応答の大きさに上限を設ける。
"""

from __future__ import annotations

import ipaddress
import json
import re
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from ..models import TranslateRequest, TranslateResult
from ..pricing import Rates
from .base import BatchStatus

RETRIES = 4
RETRY_STATUS = frozenset({408, 409, 425, 429, 500, 502, 503, 504})
BACKOFF = 2.0  # 秒。再試行のたびに倍にする
MAX_WAIT = 60.0
MAX_RESPONSE = 4 * 1024 * 1024
CHUNK = 200  # 1 回の submit の件数。落ちたときに失うぶんを小さくする
HANDLE_RE = re.compile(r"^[a-z]+-[0-9a-f]{16}$")
CGNAT = ipaddress.ip_network("100.64.0.0/10")  # Tailscale などが使うアドレス


Progress = Callable[[int, int], None]


class ChatError(RuntimeError):
    """1 リクエストが、再試行しても成功しなかった。"""


def _private(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_loopback or ip.is_private or (ip.version == 4 and ip in CGNAT)


def endpoint_url(base: str, allow_private_http: bool) -> str:
    """API の根元 (``.../v1``) から、Chat Completions の URL を作る。

    Args:
        base: API の根元。
        allow_private_http: ループバックと私設ネットワークのアドレスなら http を許す。

    Raises:
        ValueError: http(s) でない、ホストがない、URL に資格情報が入っている、
            または許されない http のとき。
    """
    parts = urlsplit(base)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError(f"not an http(s) URL: {base!r}")
    if parts.username or parts.password:
        raise ValueError("do not put credentials in the URL; use `ir1s key set`")
    if parts.scheme == "http" and not (allow_private_http and _private(parts.hostname)):
        raise ValueError(
            "plain http is only allowed for loopback or private-network addresses; "
            f"use https or an IP address: {base!r}"
        )
    return base.rstrip("/") + "/chat/completions"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args: Any, **_kwargs: Any) -> None:
        return None


@dataclass(frozen=True)
class Endpoint:
    """1 つの API の接続先と、その使い方。

    Attributes:
        name: プロバイダの名前 (``local``、``openrouter``)。
        url: Chat Completions の URL (:func:`endpoint_url`)。
        key: API キーを返す関数。キーが要らなければ None を返す。呼ぶのは送る直前だけ。
        options: モデル名を受け取り、リクエストの本体に足す項目を返す関数。
        rates: モデル名を受け取り、単価を返す関数。
        concurrency: 同時に投げるリクエストの数。
        timeout: 1 リクエストを待つ秒数。
    """

    name: str
    url: str
    key: Callable[[], str | None]
    options: Callable[[str], dict[str, Any]]
    rates: Callable[[str], Rates]
    concurrency: int
    timeout: float


def _wait(attempt: int, exc: urllib.error.HTTPError | None) -> float:
    header = str(exc.headers.get("Retry-After", "")) if exc is not None else ""
    if header.isdigit():
        return min(float(header), MAX_WAIT)
    return min(BACKOFF * 2.0**attempt, MAX_WAIT)


def _fail(custom_id: str, error: str) -> TranslateResult:
    return TranslateResult(custom_id=custom_id, ok=False, error=error)


def parse_response(custom_id: str, data: Any) -> TranslateResult:
    """Chat Completions の応答を :class:`TranslateResult` にする。

    出力の上限で切れた応答 (``finish_reason`` が ``length``) は失敗にする。
    OpenRouter が ``usage.cost`` に書く請求額があれば、それを記録する。
    """
    try:
        choice = data["choices"][0]
        text = choice["message"]["content"] or ""
        usage = data.get("usage") or {}
    except (KeyError, IndexError, TypeError):
        return _fail(custom_id, "bad_response")
    # 出力の上限で切れた応答は失敗にする。失敗でも課金されるので、トークン数は記録する
    cut = choice.get("finish_reason") == "length"
    cached = int((usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
    cost = usage.get("cost")
    return TranslateResult(
        custom_id=custom_id,
        ok=not cut,
        error="max_tokens" if cut else "",
        text=text,
        in_tokens=max(0, int(usage.get("prompt_tokens") or 0) - cached),
        out_tokens=int(usage.get("completion_tokens") or 0),
        cache_read_tokens=cached,
        cost_usd=float(cost) if isinstance(cost, int | float) else None,
    )


class ChatProvider:
    """OpenAI 互換の API を、Batch と同じ形 (submit → results → cleanup) で使う。

    Args:
        endpoint: 接続先と使い方。
        spool: 結果を一時的に置くディレクトリ。
        progress: 1 件終わるたびに (済んだ数, 総数) で呼ばれる関数。

    Attributes:
        name: プロバイダの名前。
        max_batch: 1 回の submit の件数。
    """

    max_batch = CHUNK

    def __init__(self, endpoint: Endpoint, spool: Path, progress: Progress | None = None) -> None:
        self.name = endpoint.name
        self._ep = endpoint
        self._spool = spool
        self._progress = progress or (lambda _done, _total: None)
        self._opener = urllib.request.build_opener(_NoRedirect)

    def rates(self, model: str) -> Rates:
        """そのモデルの単価。"""
        return self._ep.rates(model)

    def _path(self, handle: str) -> Path:
        if not HANDLE_RE.fullmatch(handle):
            raise ValueError(f"malformed handle: {handle!r}")
        return self._spool / f"{handle}.jsonl"

    def submit(self, requests: Sequence[TranslateRequest]) -> str:
        """全部を呼び終えてから返す。結果は 1 件ずつスプールに書く。"""
        handle = f"{self.name}-{uuid.uuid4().hex[:16]}"
        self._spool.mkdir(mode=0o700, parents=True, exist_ok=True)
        key = self._ep.key()
        with (
            self._path(handle).open("w", encoding="utf-8") as out,
            ThreadPoolExecutor(self._ep.concurrency) as pool,
        ):
            for n, result in enumerate(pool.map(lambda r: self._one(r, key), requests), 1):
                out.write(result.model_dump_json() + "\n")
                out.flush()
                self._progress(n, len(requests))
        return handle

    def poll(self, handle: str) -> BatchStatus:
        """submit が返った時点で終わっている。件数はスプールの行数。"""
        path = self._path(handle)
        n = sum(1 for _ in path.open(encoding="utf-8")) if path.is_file() else 0
        return BatchStatus(True, n, n)

    def results(self, handle: str) -> Iterator[TranslateResult]:
        """スプールから結果を読む。ファイルがなければ何も返さない。"""
        path = self._path(handle)
        if not path.is_file():
            return
        with path.open(encoding="utf-8") as fh:
            for line in fh:
                yield TranslateResult.model_validate_json(line)

    def cleanup(self, handle: str) -> None:
        """スプールのファイルを消す。"""
        self._path(handle).unlink(missing_ok=True)

    def _body(self, request: TranslateRequest) -> dict[str, Any]:
        return {
            "model": request.model,
            "max_tokens": request.max_tokens,
            "messages": [
                {"role": "system", "content": request.system},
                {"role": "user", "content": request.user},
            ],
            **self._ep.options(request.model),
        }

    def _one(self, request: TranslateRequest, key: str | None) -> TranslateResult:
        try:
            data = self._post(self._body(request), key)
        except ChatError as exc:
            return _fail(request.custom_id, str(exc))
        return parse_response(request.custom_id, data)

    def _post(self, body: dict[str, Any], key: str | None) -> Any:
        headers = {"Content-Type": "application/json"}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        payload = json.dumps(body).encode("utf-8")
        for attempt in range(RETRIES + 1):
            # URL の形 (http(s) だけ) は endpoint_url で確かめてある
            request = urllib.request.Request(  # noqa: S310
                self._ep.url, payload, headers, method="POST"
            )
            try:
                return self._send(request)
            except urllib.error.HTTPError as exc:
                if exc.code not in RETRY_STATUS or attempt == RETRIES:
                    raise ChatError(f"http_{exc.code}") from None
                time.sleep(_wait(attempt, exc))
            except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
                if attempt == RETRIES:
                    raise ChatError(f"network_{type(exc).__name__}") from None
                time.sleep(_wait(attempt, None))
        raise ChatError("unreachable")

    def _send(self, request: urllib.request.Request) -> Any:
        with self._opener.open(request, timeout=self._ep.timeout) as response:
            raw = response.read(MAX_RESPONSE + 1)
        if len(raw) > MAX_RESPONSE:
            raise ChatError("response_too_large")
        try:
            return json.loads(raw)
        except ValueError:
            raise ChatError("bad_json") from None
