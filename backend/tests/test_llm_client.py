"""Tests for AnthropicClient's error mapping and truncated-output detection.
No network and no database: the SDK's messages.create is stubbed out.
"""
from types import SimpleNamespace

import anthropic
import httpx
import pytest

from backend.core.exceptions import AgentExecutionError
from backend.services.llm_client import AnthropicClient

_SCHEMA = {"type": "object", "properties": {"answer": {"type": "string"}}}


def _client_returning(monkeypatch, *, response=None, error=None) -> AnthropicClient:
    client = AnthropicClient(api_key="test-key", model="test-model")

    def fake_create(**kwargs):
        if error is not None:
            raise error
        return response

    monkeypatch.setattr(client._client.messages, "create", fake_create)
    return client


def _tool_response(stop_reason: str, payload: dict) -> SimpleNamespace:
    block = SimpleNamespace(type="tool_use", name="result", input=payload)
    return SimpleNamespace(stop_reason=stop_reason, content=[block])


def _status_error(cls, status: int):
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    return cls("boom", response=httpx.Response(status, request=request), body=None)


def test_sdk_retries_are_enabled():
    client = AnthropicClient(api_key="test-key", model="test-model")
    assert client._client.max_retries >= 2


def test_complete_structured_returns_tool_input(monkeypatch):
    client = _client_returning(monkeypatch, response=_tool_response("tool_use", {"answer": "42"}))
    assert client.complete_structured("sys", "prompt", _SCHEMA, "result") == {"answer": "42"}


def test_truncated_output_is_an_error_not_data(monkeypatch):
    client = _client_returning(monkeypatch, response=_tool_response("max_tokens", {"answer": "4"}))
    with pytest.raises(AgentExecutionError, match="truncated"):
        client.complete_structured("sys", "prompt", _SCHEMA, "result", max_tokens=100)


def test_refusal_is_an_error(monkeypatch):
    client = _client_returning(monkeypatch, response=_tool_response("refusal", {}))
    with pytest.raises(AgentExecutionError, match="declined"):
        client.complete_structured("sys", "prompt", _SCHEMA, "result")


@pytest.mark.parametrize(
    ("error", "match"),
    [
        (_status_error(anthropic.RateLimitError, 429), "rate limit"),
        (_status_error(anthropic.InternalServerError, 500), "500"),
        (_status_error(anthropic.BadRequestError, 400), "400"),
        (
            anthropic.APIConnectionError(
                request=httpx.Request("POST", "https://api.anthropic.com/v1/messages")
            ),
            "reach",
        ),
    ],
)
def test_sdk_errors_become_agent_errors(monkeypatch, error, match):
    client = _client_returning(monkeypatch, error=error)
    with pytest.raises(AgentExecutionError, match=match):
        client.complete_structured("sys", "prompt", _SCHEMA, "result")
