"""翻译引擎测试：OpenAI 兼容后端、Token 统计、成本预估。

云端用本地 stub server，不依赖真实 API Key 与网络。
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from hardsub.backends.translate.base import TokenUsage, TranslateItem, estimate_cost
from hardsub.backends.translate.ollama import OllamaBackend
from hardsub.backends.translate.openai_compat import OpenAICompatBackend, OpenAICompatError
from hardsub.config import OpenAICompatCfg, OllamaCfg


# --------------------------------------------------------------------------- 计费


def test_usage_accumulates() -> None:
    u = TokenUsage()
    u.add(100, 40)
    u.add(50, 10)
    assert u.to_dict() == {
        "prompt_tokens": 150, "completion_tokens": 50, "total_tokens": 200, "requests": 2,
    }


def test_estimate_cost_known_model() -> None:
    u = TokenUsage(prompt_tokens=1_000_000, completion_tokens=0)
    cost = estimate_cost("gpt-4o-mini", u)
    assert cost["known"] is True
    assert cost["usd"] == pytest.approx(0.15)
    assert cost["cny"] == pytest.approx(0.15 * 7.2)


def test_estimate_cost_unknown_model_is_free() -> None:
    cost = estimate_cost("qwen2.5:7b-instruct", TokenUsage(10, 10))
    assert cost["known"] is False
    assert cost["usd"] == 0.0


def test_estimate_cost_matches_substring() -> None:
    assert estimate_cost("openai/gpt-4o-2024", TokenUsage())["known"] is True
    assert estimate_cost("qwen-max-latest", TokenUsage())["known"] is True


# --------------------------------------------------------------------------- stub server


class _Stub:
    """极简 OpenAI 兼容服务：按预设脚本返回。"""

    def __init__(self, responses: list[tuple[int, dict]]) -> None:
        self.responses = responses
        self.calls: list[dict] = []
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length)
                stub.calls.append({
                    "path": self.path,
                    "auth": self.headers.get("Authorization"),
                    "body": json.loads(body or b"{}"),
                })
                index = min(len(stub.calls) - 1, len(stub.responses) - 1)
                code, payload = stub.responses[index]
                data = json.dumps(payload).encode() if payload is not None else b""
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args) -> None:
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self) -> "_Stub":
        self.thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self.server.shutdown()

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.server.server_port}/v1"


def _ok_payload(lines: list[str], prompt_tokens: int, completion_tokens: int) -> dict:
    content = "\n".join(f"{i}. {t}" for i, t in enumerate(lines, 1))
    return {
        "choices": [{"message": {"content": content}}],
        "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens},
    }


# --------------------------------------------------------------------------- OpenAI 兼容


def test_openai_success_and_usage() -> None:
    with _Stub([(200, _ok_payload(["Hello", "World"], 120, 30))]) as stub:
        be = OpenAICompatBackend(
            cfg=OpenAICompatCfg(endpoint=stub.base, model="gpt-4o-mini", api_key="sk-test"),
        )
        out = be.translate([TranslateItem("s0001", "你好"), TranslateItem("s0002", "世界")])
    assert out == ["Hello", "World"]
    assert stub.calls[0]["path"] == "/v1/chat/completions"
    assert stub.calls[0]["auth"] == "Bearer sk-test"
    assert stub.calls[0]["body"]["model"] == "gpt-4o-mini"
    assert be.usage.prompt_tokens == 120
    assert be.usage.completion_tokens == 30


def test_openai_missing_key_not_available() -> None:
    be = OpenAICompatBackend(cfg=OpenAICompatCfg(endpoint="https://x/v1", model="m", api_key=""))
    ok, why = be.available()
    assert ok is False and "API Key" in why


def test_openai_401_raises_without_retry() -> None:
    with _Stub([(401, {"error": "invalid api key"})]) as stub:
        be = OpenAICompatBackend(
            cfg=OpenAICompatCfg(endpoint=stub.base, model="gpt-4o-mini", api_key="bad"),
            retries=2,
        )
        with pytest.raises(OpenAICompatError) as excinfo:
            be.translate([TranslateItem("s0001", "你好")])
    assert "API Key 无效" in str(excinfo.value)
    assert len(stub.calls) == 1, "401 不应重试"


def test_openai_429_retries_then_raises() -> None:
    with _Stub([(429, {"error": "rate limited"})]) as stub:
        be = OpenAICompatBackend(
            cfg=OpenAICompatCfg(endpoint=stub.base, model="gpt-4o-mini", api_key="sk"),
            retries=2,
        )
        be_retries_backoff = 0.0
        import hardsub.backends.translate.openai_compat as mod

        orig = mod.time.sleep
        mod.time.sleep = lambda s: be_retries_backoff  # 跳过退避等待
        try:
            with pytest.raises(OpenAICompatError) as excinfo:
                be.translate([TranslateItem("s0001", "你好")])
        finally:
            mod.time.sleep = orig
    assert "限流" in str(excinfo.value)
    assert len(stub.calls) == 3, "429 应重试到 retries+1 次"


def test_openai_bad_count_raises() -> None:
    with _Stub([(200, {"choices": [{"message": {"content": "1. only one"}}], "usage": {}})]) as stub:
        be = OpenAICompatBackend(cfg=OpenAICompatCfg(endpoint=stub.base, model="m", api_key="k"))
        with pytest.raises(OpenAICompatError, match="条数不符"):
            be.translate([TranslateItem("s0001", "a"), TranslateItem("s0002", "b")])


def test_openai_usage_falls_back_to_zero_when_absent() -> None:
    with _Stub([(200, {"choices": [{"message": {"content": "1. Hi"}}]})]) as stub:
        be = OpenAICompatBackend(cfg=OpenAICompatCfg(endpoint=stub.base, model="m", api_key="k"))
        be.translate([TranslateItem("s0001", "你好")])
    assert be.usage.total_tokens == 0


# --------------------------------------------------------------------------- Ollama


def test_ollama_uses_override_model_and_usage() -> None:
    with _Stub([(200, {"message": {"content": "1. Hello"}, "prompt_eval_count": 88, "eval_count": 12})]) as stub:
        be = OllamaBackend(
            cfg=OllamaCfg(endpoint=stub.base.rstrip("/v1"), model="qwen2.5:3b-instruct"),
            model_override="qwen2.5:7b-instruct",
        )
        out = be.translate([TranslateItem("s0001", "你好")])
    assert out == ["Hello"]
    assert stub.calls[0]["path"] == "/api/chat"
    assert stub.calls[0]["body"]["model"] == "qwen2.5:7b-instruct", "应使用界面选择的模型"
    assert be.usage.prompt_tokens == 88
    assert be.usage.completion_tokens == 12
