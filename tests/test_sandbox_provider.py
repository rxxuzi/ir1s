from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import anthropic
import httpx2
import pytest

from ir1s.config import Limits
from ir1s.ingest.pdf import ingest_pdf
from ir1s.ingest.sandbox import IngestError, run_isolated
from ir1s.models import TranslateRequest
from ir1s.providers.anthropic import AnthropicProvider
from ir1s.providers.base import ProviderError

posix = pytest.mark.skipif(os.name != "posix", reason="資源の上限は POSIX だけ")

BATCH = {
    "id": "msgbatch_1",
    "type": "message_batch",
    "processing_status": "ended",
    "request_counts": {"processing": 0, "succeeded": 1, "errored": 1, "canceled": 0, "expired": 0},
    "created_at": "2026-12-11T00:00:00Z",
    "expires_at": "2026-12-12T00:00:00Z",
    "ended_at": None,
    "archived_at": None,
    "cancel_initiated_at": None,
    "results_url": "https://api.anthropic.com/v1/messages/batches/msgbatch_1/results",
}
SUCCEEDED = {
    "custom_id": "demo-ch01-0002-a1",
    "result": {
        "type": "succeeded",
        "message": {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": "claude-sonnet-5-5",
            "content": [{"type": "text", "text": "<translation>訳文。</translation>"}],
            "stop_reason": "end_turn",
            "stop_sequence": None,
            "usage": {
                "input_tokens": 120,
                "output_tokens": 40,
                "cache_read_input_tokens": 3000,
                "cache_creation_input_tokens": 0,
            },
        },
    },
}
ERRORED = {
    "custom_id": "demo-ch01-0004-a1",
    "result": {
        "type": "errored",
        "error": {"type": "error", "error": {"type": "api_error", "message": "x"}},
    },
}
REQUEST = TranslateRequest(
    custom_id="demo-ch01-0002-a1",
    model="claude-sonnet-5-5",
    system="SYSTEM",
    user="USER",
    max_tokens=512,
)
WIRE = {
    "requests": [
        {
            "custom_id": "demo-ch01-0002-a1",
            "params": {
                "model": "claude-sonnet-5-5",
                "max_tokens": 512,
                "system": [
                    {
                        "type": "text",
                        "text": "SYSTEM",
                        "cache_control": {"type": "ephemeral", "ttl": "1h"},
                    }
                ],
                "messages": [{"role": "user", "content": "USER"}],
            },
        }
    ]
}


def test_ingest_rejects_what_is_not_a_pdf(tmp_path: Path) -> None:
    fake = tmp_path / "book.pdf"
    fake.write_bytes(b"PK\x03\x04 not a pdf")
    with pytest.raises(IngestError, match="not a PDF"):
        ingest_pdf(fake, tmp_path / "pages.jsonl")
    big = tmp_path / "big.pdf"
    big.write_bytes(b"%PDF-1.7\n" + b"0" * 2048)
    with pytest.raises(IngestError, match="too large"):
        ingest_pdf(big, tmp_path / "pages.jsonl", Limits(max_file_bytes=1024))


def test_ingest_fails_cleanly_on_a_broken_pdf(tmp_path: Path) -> None:
    broken = tmp_path / "broken.pdf"
    broken.write_bytes(b"%PDF-1.7\n1 0 obj << /Type /Catalog >> endobj\n%%EOF")
    with pytest.raises(IngestError):
        ingest_pdf(broken, tmp_path / "out" / "pages.jsonl")
    assert not list((tmp_path / "out").glob("*.tmp"))


@posix
def test_runaway_parser_is_stopped_by_cpu_limit(tmp_path: Path) -> None:
    limits = Limits(cpu_seconds=1, wall_seconds=30)
    with pytest.raises(IngestError):
        run_isolated("timeit", ["-n", "1", "-r", "1", "while True: pass"], tmp_path / "out", limits)


@posix
def test_memory_hog_is_stopped(tmp_path: Path) -> None:
    limits = Limits(mem_bytes=1024**3, wall_seconds=30)
    args = ["-n", "1", "-r", "1", "bytearray(8 * 1024**3)"]
    with pytest.raises(IngestError):
        run_isolated("timeit", args, tmp_path / "out", limits)


def test_child_gets_utf8_and_no_secrets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret")
    out = tmp_path / "out"
    code = "import os, sys; print('é\u00ad享楽', sorted(os.environ), sys.flags.utf8_mode)"
    run_isolated("timeit", ["-n", "1", "-r", "1", "-s", code, "pass"], out, Limits())
    text = out.read_text(encoding="utf-8")
    assert "é\u00ad享楽" in text and "utf8_mode" not in text
    assert "ANTHROPIC_API_KEY" not in text and text.split("] ")[1].startswith("1")


def mock_provider(seen: list[tuple[str, str, Any]]) -> AnthropicProvider:
    """本物の API を呼ばず、通信を差し替えたプロバイダを作る。"""

    def handler(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content) if request.content else None
        seen.append((request.method, request.url.path, body))
        if request.url.path.endswith("/results"):
            lines = "\n".join(json.dumps(x) for x in (SUCCEEDED, ERRORED))
            return httpx2.Response(200, text=lines)
        if request.method == "DELETE":
            return httpx2.Response(200, json={"id": "msgbatch_1", "type": "message_batch_deleted"})
        return httpx2.Response(200, json=BATCH)

    http = httpx2.Client(transport=httpx2.MockTransport(handler))
    client = anthropic.Anthropic(api_key="sk-test", max_retries=0, http_client=http)
    return AnthropicProvider("sk-test", client=client)


def test_anthropic_request_has_no_tools_and_caches_system() -> None:
    seen: list[tuple[str, str, Any]] = []
    assert mock_provider(seen).submit([REQUEST]) == "msgbatch_1"
    assert seen == [("POST", "/v1/messages/batches", WIRE)]


def test_anthropic_results_and_cleanup() -> None:
    seen: list[tuple[str, str, Any]] = []
    provider = mock_provider(seen)
    status = provider.poll("msgbatch_1")
    assert (status.ended, status.done, status.total) == (True, 2, 2)
    first, second = list(provider.results("msgbatch_1"))
    assert first.ok and first.text == "<translation>訳文。</translation>"
    assert (first.in_tokens, first.out_tokens, first.cache_read_tokens) == (120, 40, 3000)
    assert not second.ok and second.error == "errored"
    provider.cleanup("msgbatch_1")
    assert seen[-1][:2] == ("DELETE", "/v1/messages/batches/msgbatch_1")


def failing_provider(status: int) -> AnthropicProvider:
    def handler(request: httpx2.Request) -> httpx2.Response:
        error = {"type": "authentication_error", "message": "invalid x-api-key SECRET-DETAIL"}
        return httpx2.Response(status, json={"type": "error", "error": error})

    http = httpx2.Client(transport=httpx2.MockTransport(handler))
    client = anthropic.Anthropic(api_key="sk-test", max_retries=0, http_client=http)
    return AnthropicProvider("sk-test", client=client)


def test_rejected_key_gives_a_short_error_instead_of_a_traceback() -> None:
    with pytest.raises(
        ProviderError, match=r"rejected the API key.*ir1s key set anthropic"
    ) as info:
        failing_provider(401).submit([REQUEST])
    # 相手の応答の本文は、メッセージに入れない
    assert "SECRET-DETAIL" not in str(info.value)
    with pytest.raises(ProviderError, match="HTTP 500"):
        failing_provider(500).poll("msgbatch_1")
    with pytest.raises(ProviderError, match="HTTP 404"):
        list(failing_provider(404).results("msgbatch_1"))


def test_cut_off_and_refused_answers_fail_but_keep_their_token_counts() -> None:
    from anthropic.types.messages import MessageBatchIndividualResponse

    from ir1s.providers.anthropic import _result

    for reason in ("max_tokens", "refusal"):
        entry = json.loads(json.dumps(SUCCEEDED))
        entry["result"]["message"]["stop_reason"] = reason
        result = _result(MessageBatchIndividualResponse.model_validate(entry))
        # 失敗でも課金されるので、費用を計算できるようにトークン数は残す
        assert (result.ok, result.error) == (False, reason)
        assert (result.in_tokens, result.out_tokens) == (120, 40)
