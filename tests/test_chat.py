"""ローカルと OpenRouter のプロバイダ。手元に本物の HTTP サーバーを立てて確かめる。"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from ir1s import config, providers
from ir1s.cli import main
from ir1s.models import Settings, TranslateRequest
from ir1s.providers import chat
from ir1s.providers.chat import ChatProvider, Endpoint, endpoint_url, parse_response

Reply = Callable[[dict[str, Any]], tuple[int, dict[str, str], bytes]]


def ok(text: str, cost: float | None = None) -> bytes:
    usage: dict[str, Any] = {
        "prompt_tokens": 1200,
        "completion_tokens": 80,
        "prompt_tokens_details": {"cached_tokens": 1000},
    }
    if cost is not None:
        usage["cost"] = cost
    body = {"choices": [{"message": {"content": text}, "finish_reason": "stop"}], "usage": usage}
    return json.dumps(body).encode()


@pytest.fixture
def server() -> Iterator[tuple[str, list[dict[str, Any]], list[Reply]]]:
    """受け取ったリクエストを記録し、replies の先頭から順に応答するサーバー。"""
    seen: list[dict[str, Any]] = []
    replies: list[Reply] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append({"path": self.path, "auth": self.headers.get("Authorization"), **body})
            reply = replies.pop(0) if len(replies) > 1 else replies[0]
            status, headers, data = reply(body)
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_args: Any) -> None:
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}/v1", seen, replies
    httpd.shutdown()


def make(base: str, spool: Path, key: str | None = None) -> ChatProvider:
    endpoint = Endpoint(
        name="local",
        url=endpoint_url(base, allow_private_http=True),
        key=lambda: key,
        options=lambda _m: {"temperature": 0.3},
        rates=lambda _m: providers.pricing.FREE,
        concurrency=2,
        timeout=5,
    )
    return ChatProvider(endpoint, spool)


def request(n: int) -> TranslateRequest:
    return TranslateRequest(
        custom_id=f"b-ch01-{n:04d}-a1", model="m", system="SYS", user=f"U{n}", max_tokens=99
    )


@pytest.mark.parametrize(
    ("url", "private_ok"),
    [
        ("http://127.0.0.1:11434/v1", True),
        ("http://localhost:8080/v1", True),
        ("http://192.168.1.20:11434/v1", True),
        ("http://100.101.102.103:11434/v1", True),
        ("https://gpu.example.com/v1", True),
        ("https://openrouter.ai/api/v1", False),
    ],
)
def test_allowed_urls(url: str, private_ok: bool) -> None:
    assert endpoint_url(url, private_ok).endswith("/chat/completions")


@pytest.mark.parametrize(
    ("url", "private_ok"),
    [
        ("http://gamingpc.local:11434/v1", True),
        ("http://8.8.8.8/v1", True),
        ("http://127.0.0.1/v1", False),
        ("file:///etc/passwd", True),
        ("https://user:pass@example.com/v1", True),
        ("ftp://127.0.0.1/v1", True),
    ],
)
def test_refused_urls(url: str, private_ok: bool) -> None:
    with pytest.raises(ValueError):
        endpoint_url(url, private_ok)


def test_round_trip_through_the_spool(server: Any, tmp_path: Path) -> None:
    base, seen, replies = server
    replies.append(
        lambda body: (200, {}, ok(f"<translation>{body['messages'][1]['content']}</translation>"))
    )
    provider = make(base, tmp_path / "spool", key="k-123")
    handle = provider.submit([request(1), request(2)])
    assert provider.poll(handle) == chat.BatchStatus(True, 2, 2)
    results = list(provider.results(handle))
    assert [r.text for r in results] == [
        "<translation>U1</translation>",
        "<translation>U2</translation>",
    ]
    assert (results[0].in_tokens, results[0].cache_read_tokens, results[0].out_tokens) == (
        200,
        1000,
        80,
    )
    first = seen[0]
    assert first["path"] == "/v1/chat/completions" and first["auth"] == "Bearer k-123"
    assert first["messages"][0] == {"role": "system", "content": "SYS"}
    assert "tools" not in first and first["temperature"] == 0.3 and first["max_tokens"] == 99
    provider.cleanup(handle)
    assert list(provider.results(handle)) == []


def test_retries_then_gives_up_without_leaking_the_body(
    server: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base, seen, replies = server
    monkeypatch.setattr(chat, "BACKOFF", 0.0)
    replies.extend(
        [
            lambda _b: (503, {}, b"busy"),
            lambda _b: (429, {"Retry-After": "0"}, b"slow down"),
            lambda _b: (200, {}, ok("<translation>やっと</translation>")),
        ]
    )
    provider = make(base, tmp_path)
    (result,) = provider.results(provider.submit([request(1)]))
    assert result.ok and len(seen) == 3

    replies.clear()
    replies.append(lambda _b: (400, {}, b"secret source text echoed back"))
    (result,) = provider.results(provider.submit([request(2)]))
    assert (result.ok, result.error) == (False, "http_400")


def test_redirects_are_not_followed(server: Any, tmp_path: Path) -> None:
    base, seen, replies = server
    replies.append(lambda _b: (307, {"Location": "http://127.0.0.1:9/steal"}, b""))
    (result,) = make(base, tmp_path, key="k").results(
        make(base, tmp_path, key="k").submit([request(1)])
    )
    assert (result.ok, result.error) == (False, "http_307") and len(seen) == 1


def test_parse_response() -> None:
    cut = {"choices": [{"message": {"content": "<translation>途"}, "finish_reason": "length"}]}
    assert parse_response("x", cut).error == "max_tokens"
    assert parse_response("x", {"oops": 1}).error == "bad_response"
    assert parse_response("x", json.loads(ok("t", cost=0.004))).cost_usd == 0.004


def test_handle_must_look_like_ours(tmp_path: Path) -> None:
    provider = make("http://127.0.0.1:1/v1", tmp_path)
    with pytest.raises(ValueError):
        list(provider.results("../../etc/passwd"))


def test_openrouter_request_shape(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    settings = Settings.model_validate({"openrouter": {"prices": {"v/m": [0.2, 0.6]}}})
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-key")
    monkeypatch.setattr(config, "_from_keyring", lambda _p: None)
    provider = providers.get_provider("openrouter", settings, tmp_path)
    assert isinstance(provider, ChatProvider)
    body = provider._body(request(1).model_copy(update={"model": "v/m"}))
    assert body["provider"] == {
        "data_collection": "deny",
        "zdr": True,
        "max_price": {"prompt": 0.2, "completion": 0.6},
    }
    assert provider.rates("v/m") == providers.pricing.Rates(0.2, 0.6)
    with pytest.raises(providers.pricing.UnknownModelError):
        providers.rates("openrouter", "v/other", settings)


def test_settings_file(tmp_path: Path) -> None:
    path = tmp_path / "providers.yaml"
    assert config.load_settings(path) == Settings()
    path.write_text(
        "local:\n  base_url: http://192.168.0.9:8080/v1\n  model: m\n", encoding="utf-8"
    )
    assert config.load_settings(path).local.model == "m"
    path.write_text("local:\n  concurrency: 0\n", encoding="utf-8")
    with pytest.raises(config.SettingsError):
        config.load_settings(path)


def test_local_only_book_is_refused_elsewhere(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "glossary" / "books").mkdir(parents=True)
    (tmp_path / "glossary" / "books" / "nl.yaml").write_text(
        "providers: [local]\n", encoding="utf-8"
    )
    runner = CliRunner()
    for name in ("anthropic", "openrouter"):
        out = runner.invoke(main, ["translate", "nl", "--provider", name, "--dry-run"])
        assert out.exit_code != 0 and "refused: nl may only be sent to local" in out.output
    out = runner.invoke(main, ["translate", "nl", "--provider", "local", "--dry-run"])
    assert "no model for local" in out.output


def test_local_progress_is_reported(server: Any, tmp_path: Path) -> None:
    base, _seen, replies = server
    replies.append(lambda _b: (200, {}, ok("<translation>訳</translation>")))
    calls: list[tuple[int, int]] = []
    endpoint = make(base, tmp_path)._ep
    provider = ChatProvider(endpoint, tmp_path, lambda d, t: calls.append((d, t)))
    provider.submit([request(n) for n in range(1, 4)])
    assert calls == [(1, 3), (2, 3), (3, 3)]
