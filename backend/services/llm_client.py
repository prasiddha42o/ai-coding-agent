"""Provider-agnostic LLM client used by every agent in the pipeline.

Agents call `complete()` / `complete_structured()` against this interface
rather than an SDK directly, so the model/provider can change (or fall back
to a deterministic mock when no API key is configured) without touching
agent logic.
"""
import abc
import copy
import json
import logging
from typing import Any, Literal

import anthropic
import httpx

from backend.core.config import get_settings
from backend.core.exceptions import AgentExecutionError

logger = logging.getLogger(__name__)

# The SDK itself retries connection errors, 408/409/429 and 5xx with
# exponential backoff (honouring retry-after); only what's left after that
# reaches us. A second retry layer on top would just multiply the wait.
_MAX_RETRIES = 3

# On a safety-classifier decline, the API re-runs the request on a fallback
# model inside the same call ("default" picks it by refusal category), so a
# false positive on ordinary code doesn't fail the whole pipeline stage.
_FALLBACK_BETA = "server-side-fallback-2026-07-01"

Effort = Literal["low", "medium", "high", "xhigh", "max"]


class LLMClient(abc.ABC):
    @abc.abstractmethod
    def complete(self, system: str, prompt: str, max_tokens: int = 16_000) -> str:
        """Free-form text completion."""

    @abc.abstractmethod
    def complete_structured(
        self,
        system: str,
        prompt: str,
        schema: dict[str, Any],
        schema_name: str,
        max_tokens: int = 16_000,
        effort: Effort = "high",
    ) -> dict[str, Any]:
        """Completion constrained to the given JSON schema.

        Implemented with structured outputs (`output_config.format`): the
        API constrains generation to the schema itself, which is far more
        reliable than "please respond with JSON" prompting. `max_tokens`
        covers the model's thinking as well as its answer.
        """


def strict_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Structured outputs require `additionalProperties: false` on every
    object; the agents' schemas leave it implicit. Returns a copy."""
    schema = copy.deepcopy(schema)

    def visit(node: Any) -> None:
        if isinstance(node, dict):
            if node.get("type") == "object":
                node["additionalProperties"] = False
            for value in node.values():
                visit(value)
        elif isinstance(node, list):
            for item in node:
                visit(item)

    visit(schema)
    return schema


class AnthropicClient(LLMClient):
    def __init__(self, api_key: str, model: str):
        self._client = anthropic.Anthropic(api_key=api_key, max_retries=_MAX_RETRIES)
        self._model = model

    def _create(self, **kwargs: Any) -> Any:
        # Streamed (and collected with get_final_message) rather than a plain
        # create(): code generation needs a large max_tokens for full-file
        # rewrites plus thinking, and the SDK refuses long non-streaming
        # requests to avoid HTTP timeouts.
        try:
            with self._client.beta.messages.stream(
                model=self._model,
                betas=[_FALLBACK_BETA],
                fallbacks="default",
                **kwargs,
            ) as stream:
                response = stream.get_final_message()
        except anthropic.RateLimitError as exc:
            raise AgentExecutionError("LLM rate limit exceeded — try again shortly") from exc
        except anthropic.APIStatusError as exc:
            raise AgentExecutionError(f"LLM request failed ({exc.status_code}): {exc.message}") from exc
        except anthropic.APIConnectionError as exc:
            raise AgentExecutionError("Could not reach the LLM provider") from exc

        # A response cut off at max_tokens is incomplete — for code
        # generation, truncated file contents that would overwrite the real
        # file — so it must be an error, not data.
        if response.stop_reason == "max_tokens":
            raise AgentExecutionError(
                f"LLM output was truncated at max_tokens={kwargs.get('max_tokens')}; "
                "try a smaller request"
            )
        if response.stop_reason == "refusal":
            raise AgentExecutionError("The model declined this request")
        return response

    @staticmethod
    def _text(response: Any) -> str:
        return "".join(block.text for block in response.content if block.type == "text")

    def complete(self, system: str, prompt: str, max_tokens: int = 16_000) -> str:
        response = self._create(
            max_tokens=max_tokens,
            system=system,
            messages=[{"role": "user", "content": prompt}],
        )
        return self._text(response)

    def complete_structured(
        self,
        system: str,
        prompt: str,
        schema: dict[str, Any],
        schema_name: str,
        max_tokens: int = 16_000,
        effort: Effort = "high",
    ) -> dict[str, Any]:
        response = self._create(
            max_tokens=max_tokens,
            system=system,
            messages=[{"role": "user", "content": prompt}],
            output_config={
                "effort": effort,
                "format": {"type": "json_schema", "schema": strict_schema(schema)},
            },
        )
        try:
            result = json.loads(self._text(response))
        except json.JSONDecodeError as exc:
            raise AgentExecutionError(f"Model returned invalid JSON for {schema_name}") from exc
        if not isinstance(result, dict):
            raise AgentExecutionError(f"Model did not return a structured {schema_name} object")
        return result


class OllamaClient(LLMClient):
    """A local model served by Ollama (https://ollama.com): free, no API key,
    and the code never leaves the machine.

    Uses Ollama's native /api/chat with `format` set to the JSON schema, so
    generation is constrained to the schema much like structured outputs.
    The schema is also restated in the prompt, which noticeably helps small
    models fill it sensibly rather than just validly.

    Expect weaker plans and code than a frontier model, especially on
    multi-file changes. The rest of the pipeline (review, tests, the user's
    approval of real diffs) is what keeps that safe.
    """

    def __init__(
        self,
        base_url: str,
        model: str,
        num_ctx: int,
        timeout_seconds: float,
        transport: httpx.BaseTransport | None = None,
    ):
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._num_ctx = num_ctx
        self._http = httpx.Client(
            base_url=self._base_url, timeout=timeout_seconds, transport=transport
        )

    def _chat(self, system: str, prompt: str, max_tokens: int, format_: Any = None) -> str:
        body: dict[str, Any] = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": prompt},
            ],
            "stream": False,
            "options": {
                # Ollama's default context (a few thousand tokens) silently
                # truncates the repository context these prompts carry.
                "num_ctx": self._num_ctx,
                "num_predict": max_tokens,
                "temperature": 0,
            },
        }
        if format_ is not None:
            body["format"] = format_

        try:
            response = self._http.post("/api/chat", json=body)
        except httpx.TimeoutException as exc:
            raise AgentExecutionError(
                f"Ollama timed out — the model may be too slow for this request ({self._model})"
            ) from exc
        except httpx.HTTPError as exc:
            raise AgentExecutionError(
                f"Could not reach Ollama at {self._base_url} — is `ollama serve` running?"
            ) from exc

        if response.status_code == 404:
            raise AgentExecutionError(
                f"Ollama model '{self._model}' is not installed — run `ollama pull {self._model}`"
            )
        if response.status_code >= 400:
            raise AgentExecutionError(
                f"Ollama request failed ({response.status_code}): {response.text[:300]}"
            )

        data = response.json()
        if data.get("done_reason") == "length":
            raise AgentExecutionError(
                f"LLM output was truncated at max_tokens={max_tokens}; try a smaller request"
            )
        return (data.get("message") or {}).get("content") or ""

    def complete(self, system: str, prompt: str, max_tokens: int = 16_000) -> str:
        return self._chat(system, prompt, max_tokens)

    def complete_structured(
        self,
        system: str,
        prompt: str,
        schema: dict[str, Any],
        schema_name: str,
        max_tokens: int = 16_000,
        effort: Effort = "high",  # no equivalent setting in Ollama; ignored
    ) -> dict[str, Any]:
        strict = strict_schema(schema)
        prompt_with_schema = (
            f"{prompt}\n\nRespond with only a JSON object ({schema_name}) matching "
            f"this JSON schema:\n{json.dumps(strict)}"
        )
        text = self._chat(system, prompt_with_schema, max_tokens, format_=strict)
        try:
            result = json.loads(text)
        except json.JSONDecodeError as exc:
            raise AgentExecutionError(f"Model returned invalid JSON for {schema_name}") from exc
        if not isinstance(result, dict):
            raise AgentExecutionError(f"Model did not return a structured {schema_name} object")
        return result


class MockClient(LLMClient):
    """Deterministic offline stand-in used when no API key is configured.

    Lets the rest of the pipeline (routes, orchestration, tests) run
    end-to-end without live model credentials — it returns schema-shaped
    but empty/placeholder data rather than raising.
    """

    def complete(self, system: str, prompt: str, max_tokens: int = 16_000) -> str:
        return "[mock response — set ANTHROPIC_API_KEY or LLM_PROVIDER=ollama for real completions]"

    def complete_structured(
        self,
        system: str,
        prompt: str,
        schema: dict[str, Any],
        schema_name: str,
        max_tokens: int = 16_000,
        effort: Effort = "high",
    ) -> dict[str, Any]:
        return _mock_value_for_schema(schema)


def _mock_value_for_schema(schema: dict[str, Any]) -> Any:
    schema_type = schema.get("type", "object")
    if schema_type == "object":
        return {
            key: _mock_value_for_schema(sub_schema)
            for key, sub_schema in schema.get("properties", {}).items()
        }
    if schema_type == "array":
        return []
    if schema_type == "string":
        return schema.get("default", "")
    if schema_type in ("integer", "number"):
        return schema.get("default", 0)
    if schema_type == "boolean":
        return schema.get("default", False)
    return None


_client: LLMClient | None = None


def get_llm_client() -> LLMClient:
    global _client
    if _client is not None:
        return _client

    settings = get_settings()
    if settings.llm_provider == "anthropic" and settings.anthropic_api_key:
        _client = AnthropicClient(settings.anthropic_api_key, settings.anthropic_model)
    elif settings.llm_provider == "ollama":
        _client = OllamaClient(
            base_url=settings.ollama_base_url,
            model=settings.ollama_model,
            num_ctx=settings.ollama_num_ctx,
            timeout_seconds=settings.ollama_timeout_seconds,
        )
    else:
        if settings.llm_provider == "anthropic":
            logger.warning("ANTHROPIC_API_KEY not set — falling back to the mock LLM client")
        _client = MockClient()
    return _client
