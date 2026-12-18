"""LLM providers: none (default), Anthropic (BYOK), Ollama (local).

Each provider does one thing: given a system prompt, a user message and a
JSON schema, return the model's JSON text. Validation, retries and fallback
live in app.llm.parser, so providers stay thin and swappable.

Errors are normalized to two types so callers never see SDK/HTTP details:
- LLMUnavailable: couldn't get an answer (no credentials, network, rate
  limit, server error). The caller falls back to the rule parser's result.
- LLMOutputError: got an answer but it's unusable (refusal, truncation, no
  JSON). Retryable once by the parser.
Messages are generic on purpose: no prompt text, no key material.
"""

import logging
from functools import lru_cache
from typing import Any, Protocol

import anthropic
import httpx

from app.config import settings
from app.llm.query_schema import LLMOutputError

logger = logging.getLogger(__name__)

ANTHROPIC_DEFAULT_MODEL = "claude-opus-5-5"
OLLAMA_DEFAULT_MODEL = "qwen2.5:7b"
# Parsing a one-line question into a small JSON object. Room for adaptive
# thinking plus the answer; far below the non-streaming timeout risk zone.
ANTHROPIC_MAX_TOKENS = 4096


class LLMUnavailable(RuntimeError):
    """The provider couldn't be reached or refused the request (auth, network, rate limit, 5xx)."""


class LLMProvider(Protocol):
    name: str

    async def complete_json(self, system: str, user: str, schema: dict[str, Any]) -> str: ...


class AnthropicProvider:
    name = "anthropic"

    def __init__(self, api_key: str | None, model: str | None, timeout_seconds: float) -> None:
        self._api_key = api_key
        self._model = model or ANTHROPIC_DEFAULT_MODEL
        self._timeout = timeout_seconds
        self._client: anthropic.AsyncAnthropic | None = None

    def _get_client(self) -> anthropic.AsyncAnthropic:
        if self._client is None:
            kwargs: dict[str, Any] = {"timeout": self._timeout}
            if self._api_key:
                kwargs["api_key"] = self._api_key
            # Without an explicit key the SDK resolves ANTHROPIC_API_KEY or an
            # `ant auth login` profile itself.
            self._client = anthropic.AsyncAnthropic(**kwargs)
        return self._client

    async def complete_json(self, system: str, user: str, schema: dict[str, Any]) -> str:
        try:
            response = await self._get_client().beta.messages.create(
                model=self._model,
                max_tokens=ANTHROPIC_MAX_TOKENS,
                system=system,
                messages=[{"role": "user", "content": user}],
                # Structured outputs: decoding is constrained to the schema.
                # Low effort: a short translation task, not deep reasoning.
                output_config={
                    "format": {"type": "json_schema", "schema": schema},
                    "effort": "low",
                },
                # If a safety classifier declines (security vocabulary like
                # "escalate to Global Admin" can trip one), the API re-runs
                # the request on a fallback model inside the same call.
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
        except anthropic.AuthenticationError as exc:
            raise LLMUnavailable("Anthropic authentication failed (check ANTHROPIC_API_KEY)") from exc
        except anthropic.PermissionDeniedError as exc:
            raise LLMUnavailable("Anthropic key lacks permission for this request") from exc
        except anthropic.RateLimitError as exc:
            raise LLMUnavailable("Anthropic rate limit reached") from exc
        except anthropic.BadRequestError as exc:
            # Our own request shape was rejected (e.g. unknown model name).
            logger.error("Anthropic rejected the request: %s", exc.message)
            raise LLMUnavailable("Anthropic rejected the request") from exc
        except anthropic.APIStatusError as exc:
            raise LLMUnavailable(f"Anthropic API error ({exc.status_code})") from exc
        except anthropic.APIConnectionError as exc:  # includes APITimeoutError
            raise LLMUnavailable("Couldn't reach the Anthropic API") from exc
        except anthropic.AnthropicError as exc:  # e.g. no credentials configured
            raise LLMUnavailable("Anthropic client is not configured") from exc

        if response.stop_reason == "refusal":
            raise LLMOutputError("the model declined to answer")
        if response.stop_reason == "max_tokens":
            raise LLMOutputError("the model's answer was cut off")
        text = next((block.text for block in response.content if block.type == "text"), None)
        if not text:
            raise LLMOutputError("the model returned no JSON")
        return text


class OllamaProvider:
    name = "ollama"

    def __init__(
        self,
        base_url: str,
        model: str | None,
        timeout_seconds: float,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = base_url
        self._model = model or OLLAMA_DEFAULT_MODEL
        self._timeout = timeout_seconds
        self._transport = transport  # tests inject httpx.MockTransport

    async def complete_json(self, system: str, user: str, schema: dict[str, Any]) -> str:
        body = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "format": schema,  # Ollama constrains decoding to this JSON schema
            "stream": False,
            "options": {"temperature": 0},
        }
        try:
            async with httpx.AsyncClient(timeout=self._timeout, transport=self._transport) as client:
                response = await client.post(f"{self._base_url}/api/chat", json=body)
        except httpx.HTTPError as exc:
            raise LLMUnavailable(f"Couldn't reach Ollama at {self._base_url}") from exc
        if response.status_code != 200:
            raise LLMUnavailable(f"Ollama returned HTTP {response.status_code}")
        try:
            content = response.json()["message"]["content"]
        except (ValueError, KeyError, TypeError) as exc:
            raise LLMOutputError("unexpected response shape from Ollama") from exc
        if not isinstance(content, str) or not content.strip():
            raise LLMOutputError("the model returned no JSON")
        return content


@lru_cache(maxsize=1)
def get_provider() -> LLMProvider | None:
    """The configured provider, or None for LLM_PROVIDER=none. Cached so clients are reused."""
    if settings.llm_provider == "anthropic":
        key = settings.anthropic_api_key.get_secret_value() if settings.anthropic_api_key else None
        return AnthropicProvider(key, settings.llm_model, settings.llm_timeout_seconds)
    if settings.llm_provider == "ollama":
        return OllamaProvider(settings.ollama_base_url, settings.llm_model, settings.llm_timeout_seconds)
    return None
