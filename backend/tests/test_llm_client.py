"""Tests for AnthropicClient: structured-output parsing, strict schemas,
truncated/refused output detection, and error mapping. No network and no
database: the SDK's beta.messages.stream is stubbed out."""
import contextlib
import json
from types import SimpleNamespace

import anthropic
import httpx2
import pytest

from backend.core.exceptions import AgentExecutionError
from backend.services.llm_client import AnthropicClient, strict_schema

_SCHEMA = {"type": "object", "properties": {"answer": {"type": "string"}}}


def _client(monkeypatch, *, response=None, error=None, captured: dict | None = None) -> AnthropicClient:
    client = AnthropicClient(api_key="test-key", model="test-model")

    @contextlib.contextmanager
    def fake_stream(**kwargs):
        if captured is not None:
            captured.update(kwargs)
        if error is not None:
            raise error
        yield SimpleNamespace(get_final_message=lambda: response)

    monkeypatch.setattr(client._client.beta.messages, "stream", fake_stream)
    return client


def _response(stop_reason: str, text: str) -> SimpleNamespace:
    return SimpleNamespace(
        stop_reason=stop_reason,
        content=[
            SimpleNamespace(type="thinking", thinking=""),
            SimpleNamespace(type="text", text=text),
        ],
    )


def _status_error(cls, status: int):
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    return cls("boom", response=httpx2.Response(status, request=request), body=None)


def test_sdk_retries_are_enabled():
    client = AnthropicClient(api_key="test-key", model="test-model")
    assert client._client.max_retries >= 2


def test_complete_structured_parses_json_and_sends_strict_schema(monkeypatch):
    captured: dict = {}
    client = _client(
        monkeypatch, response=_response("end_turn", json.dumps({"answer": "42"})), captured=captured
    )

    result = client.complete_structured("sys", "prompt", _SCHEMA, "result", effort="low")

    assert result == {"answer": "42"}
    assert captured["model"] == "test-model"
    assert captured["fallbacks"] == "default"
    assert captured["output_config"]["effort"] == "low"
    sent_schema = captured["output_config"]["format"]["schema"]
    assert sent_schema["additionalProperties"] is False
    assert "tool_choice" not in captured  # forced tool use 400s on current models


def test_strict_schema_marks_every_object_and_copies():
    schema = {
        "type": "object",
        "properties": {
            "items": {"type": "array", "items": {"type": "object", "properties": {"x": {"type": "string"}}}}
        },
    }
    strict = strict_schema(schema)

    assert strict["additionalProperties"] is False
    assert strict["properties"]["items"]["items"]["additionalProperties"] is False
    assert "additionalProperties" not in schema  # original untouched


def test_invalid_json_is_an_error(monkeypatch):
    client = _client(monkeypatch, response=_response("end_turn", "not json"))
    with pytest.raises(AgentExecutionError, match="invalid JSON"):
        client.complete_structured("sys", "prompt", _SCHEMA, "result")


def test_truncated_output_is_an_error_not_data(monkeypatch):
    client = _client(monkeypatch, response=_response("max_tokens", '{"answer": "4'))
    with pytest.raises(AgentExecutionError, match="truncated"):
        client.complete_structured("sys", "prompt", _SCHEMA, "result", max_tokens=100)


def test_refusal_is_an_error(monkeypatch):
    client = _client(monkeypatch, response=_response("refusal", ""))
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
                request=httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
            ),
            "reach",
        ),
    ],
)
def test_sdk_errors_become_agent_errors(monkeypatch, error, match):
    client = _client(monkeypatch, error=error)
    with pytest.raises(AgentExecutionError, match=match):
        client.complete_structured("sys", "prompt", _SCHEMA, "result")
