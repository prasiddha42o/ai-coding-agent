"""Tests for OllamaClient against a fake Ollama server (httpx.MockTransport).
No Ollama install, network, or database needed."""
import json

import httpx
import pytest

from backend.core.exceptions import AgentExecutionError
from backend.services.llm_client import OllamaClient

_SCHEMA = {"type": "object", "properties": {"answer": {"type": "string"}}, "required": ["answer"]}


def _client(handler) -> OllamaClient:
    return OllamaClient(
        base_url="http://ollama.test",
        model="qwen2.5-coder:7b",
        num_ctx=16_384,
        timeout_seconds=5,
        transport=httpx.MockTransport(handler),
    )


def _reply(content: str, done_reason: str = "stop") -> httpx.Response:
    return httpx.Response(
        200, json={"message": {"role": "assistant", "content": content}, "done": True, "done_reason": done_reason}
    )


def test_structured_request_and_response():
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["body"] = json.loads(request.content)
        return _reply('{"answer": "42"}')

    result = _client(handler).complete_structured("sys", "prompt", _SCHEMA, "result", max_tokens=500)

    assert result == {"answer": "42"}
    body = seen["body"]
    assert seen["path"] == "/api/chat"
    assert body["model"] == "qwen2.5-coder:7b"
    assert body["stream"] is False
    assert body["format"]["additionalProperties"] is False
    assert body["options"]["num_ctx"] == 16_384  # default context would truncate prompts
    assert body["options"]["num_predict"] == 500
    assert [m["role"] for m in body["messages"]] == ["system", "user"]
    assert "JSON schema" in body["messages"][1]["content"]


def test_truncated_output_is_an_error():
    client = _client(lambda request: _reply('{"answer": "4', done_reason="length"))
    with pytest.raises(AgentExecutionError, match="truncated"):
        client.complete_structured("sys", "prompt", _SCHEMA, "result")


def test_invalid_json_is_an_error():
    client = _client(lambda request: _reply("Sure! Here's the JSON you asked for"))
    with pytest.raises(AgentExecutionError, match="invalid JSON"):
        client.complete_structured("sys", "prompt", _SCHEMA, "result")


def test_missing_model_says_how_to_pull_it():
    client = _client(lambda request: httpx.Response(404, json={"error": "model not found"}))
    with pytest.raises(AgentExecutionError, match="ollama pull qwen2.5-coder:7b"):
        client.complete_structured("sys", "prompt", _SCHEMA, "result")


def test_server_not_running_is_explained():
    def handler(request):
        raise httpx.ConnectError("connection refused", request=request)

    with pytest.raises(AgentExecutionError, match="ollama serve"):
        _client(handler).complete_structured("sys", "prompt", _SCHEMA, "result")


def test_timeout_is_explained():
    def handler(request):
        raise httpx.ReadTimeout("too slow", request=request)

    with pytest.raises(AgentExecutionError, match="timed out"):
        _client(handler).complete_structured("sys", "prompt", _SCHEMA, "result")


def test_provider_selection(monkeypatch):
    from backend.core.config import get_settings
    from backend.services import llm_client

    monkeypatch.setattr(llm_client, "_client", None)
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    get_settings.cache_clear()
    try:
        assert isinstance(llm_client.get_llm_client(), OllamaClient)
    finally:
        get_settings.cache_clear()
        monkeypatch.setattr(llm_client, "_client", None)
