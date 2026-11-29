"""Embedding and language-model providers.

Everything AI in Ailabox goes through two small interfaces, so the provider is a
configuration choice:

- ``Embedder.embed(texts, kind)``: vectors for semantic search.
- ``LLM.complete_json(system, prompt, schema)``: one structured answer, validated
  against a JSON schema. Used for natural-language search and Ask mode.

Providers: Ollama (local), any OpenAI-compatible server (vLLM, llama.cpp, LM Studio),
and Anthropic's Claude API (language model only). With a cloud provider, the content
passed to it leaves the server; the docs say so wherever that can happen.
"""

from __future__ import annotations

import contextlib
import json
import logging
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, Literal, Protocol

import httpx

from ailabox.config import AISettings

log = logging.getLogger(__name__)

EmbedKind = Literal["document", "query"]

DEFAULT_CLAUDE_MODEL = "claude-opus-5-5"


class AIError(Exception):
    """A provider failed or returned something unusable.

    ``retryable``: the model is unreachable or overloaded right now (no connection, a
    timeout, a server error, rate limiting), so the same request may work later. Work on
    new mail waits for it rather than going ahead without the model. Otherwise the
    problem is with this request, and retrying won't help.
    """

    def __init__(self, message: str, retryable: bool = False):
        super().__init__(message)
        self.retryable = retryable


def _status_error(what: str, r: httpx.Response) -> AIError:
    return AIError(f"{what} failed ({r.status_code}): {r.text[:200]}", r.status_code >= 500)


class Embedder(Protocol):
    model: str

    async def embed(self, texts: list[str], kind: EmbedKind) -> list[list[float]]: ...


class LLM(Protocol):
    model: str
    is_cloud: bool

    async def complete_json(
        self, system: str, prompt: str, schema: dict[str, Any], max_tokens: int = 2000
    ) -> dict[str, Any]: ...


def _prefixed(model: str, texts: list[str], kind: EmbedKind) -> list[str]:
    """Some embedding models are trained with task prefixes and need them."""
    m = model.lower()
    if m.startswith("nomic-embed"):
        prefix = "search_query: " if kind == "query" else "search_document: "
    elif m.startswith(("mxbai-embed", "snowflake-arctic-embed")) and kind == "query":
        prefix = "Represent this sentence for searching relevant passages: "
    else:
        return texts
    return [prefix + t for t in texts]


@dataclass
class OllamaEmbedder:
    url: str
    model: str
    timeout: float = 120.0
    transport: httpx.AsyncBaseTransport | None = None

    async def embed(self, texts: list[str], kind: EmbedKind) -> list[list[float]]:
        with provider_errors("The embedding model"):
            vectors = await self._embed(texts, kind)
        if len(vectors) != len(texts) or not all(isinstance(v, list) and v for v in vectors):
            raise AIError("The embedding model returned the wrong number of vectors.")
        return vectors

    async def _embed(self, texts: list[str], kind: EmbedKind) -> list[list[float]]:
        async with httpx.AsyncClient(timeout=self.timeout, transport=self.transport) as http:
            r = await http.post(
                f"{self.url.rstrip('/')}/api/embed",
                json={"model": self.model, "input": _prefixed(self.model, texts, kind)},
            )
        if r.status_code != 200:
            raise _status_error("Ollama embeddings", r)
        vectors: list[list[float]] = r.json()["embeddings"]
        return vectors


@dataclass
class OpenAICompatibleEmbedder:
    url: str
    model: str
    api_key: str = ""
    timeout: float = 120.0
    transport: httpx.AsyncBaseTransport | None = None

    async def embed(self, texts: list[str], kind: EmbedKind) -> list[list[float]]:
        with provider_errors("The embedding model"):
            vectors = await self._embed(texts, kind)
        if len(vectors) != len(texts) or not all(isinstance(v, list) and v for v in vectors):
            raise AIError("The embedding model returned the wrong number of vectors.")
        return vectors

    async def _embed(self, texts: list[str], kind: EmbedKind) -> list[list[float]]:
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        async with httpx.AsyncClient(timeout=self.timeout, transport=self.transport) as http:
            r = await http.post(
                f"{self.url.rstrip('/')}/v1/embeddings",
                headers=headers,
                json={"model": self.model, "input": _prefixed(self.model, texts, kind)},
            )
        if r.status_code != 200:
            raise _status_error("Embeddings", r)
        data = sorted(r.json()["data"], key=lambda d: d["index"])
        return [d["embedding"] for d in data]


@contextlib.contextmanager
def provider_errors(what: str) -> Iterator[None]:
    """Turn a provider's transport and format failures into AIError, which callers
    handle (retry later, skip the message). Anything else escaping would abort a whole
    batch of mail processing."""
    try:
        yield
    except AIError:
        raise
    except httpx.TimeoutException as e:
        raise AIError(f"{what} took too long to answer.", retryable=True) from e
    except httpx.HTTPError as e:
        raise AIError(
            f"Couldn't reach {what.lower()} ({e.__class__.__name__}).", retryable=True
        ) from e
    except (ValueError, KeyError, IndexError, TypeError, AttributeError) as e:
        raise AIError(f"{what} sent an answer that couldn't be read.") from e


def _parse_json(text: str) -> dict[str, Any]:
    text = text.strip()
    if text.startswith("```"):
        text = text.strip("`").removeprefix("json").strip()
    try:
        value = json.loads(text)
    except ValueError as e:
        raise AIError("The model didn't return valid JSON.") from e
    if not isinstance(value, dict):
        raise AIError("The model returned JSON that isn't an object.")
    return value


@dataclass
class OllamaLLM:
    url: str
    model: str
    timeout: float = 180.0
    is_cloud: bool = False
    transport: httpx.AsyncBaseTransport | None = None
    disable_thinking: bool = True
    temperature: float | None = None

    async def complete_json(
        self, system: str, prompt: str, schema: dict[str, Any], max_tokens: int = 2000
    ) -> dict[str, Any]:
        with provider_errors("The language model"):
            return await self._complete_json(system, prompt, schema, max_tokens)

    async def _complete_json(
        self, system: str, prompt: str, schema: dict[str, Any], max_tokens: int
    ) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=self.timeout, transport=self.transport) as http:
            r = await http.post(
                f"{self.url.rstrip('/')}/api/chat",
                json={
                    "model": self.model,
                    "stream": False,
                    **({"think": False} if self.disable_thinking else {}),
                    "format": schema,
                    "options": {
                        "num_predict": max_tokens,
                        **(
                            {"temperature": self.temperature}
                            if self.temperature is not None
                            else {}
                        ),
                    },
                    "messages": [
                        {"role": "system", "content": system},
                        {"role": "user", "content": prompt},
                    ],
                },
            )
        if r.status_code != 200:
            raise _status_error("Ollama", r)
        return _parse_json(r.json()["message"]["content"])


@dataclass
class OpenAICompatibleLLM:
    url: str
    model: str
    api_key: str = ""
    timeout: float = 180.0
    is_cloud: bool = False
    transport: httpx.AsyncBaseTransport | None = None
    disable_thinking: bool = True
    temperature: float | None = None

    async def complete_json(
        self, system: str, prompt: str, schema: dict[str, Any], max_tokens: int = 2000
    ) -> dict[str, Any]:
        with provider_errors("The language model"):
            return await self._complete_json(system, prompt, schema, max_tokens)

    async def _complete_json(
        self, system: str, prompt: str, schema: dict[str, Any], max_tokens: int
    ) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        async with httpx.AsyncClient(timeout=self.timeout, transport=self.transport) as http:
            r = await http.post(
                f"{self.url.rstrip('/')}/v1/chat/completions",
                headers=headers,
                json={
                    "model": self.model,
                    "max_tokens": max_tokens,
                    **({"temperature": self.temperature} if self.temperature is not None else {}),
                    "messages": [
                        {"role": "system", "content": system},
                        {"role": "user", "content": prompt},
                    ],
                    "response_format": {
                        "type": "json_schema",
                        "json_schema": {"name": "answer", "schema": schema, "strict": True},
                    },
                    # Models with a thinking mode (Qwen3 and others) otherwise reason at
                    # length before a short JSON answer, and can run out of tokens.
                    # llama.cpp and vLLM pass this to the chat template.
                    **(
                        {"chat_template_kwargs": {"enable_thinking": False}}
                        if self.disable_thinking
                        else {}
                    ),
                },
            )
        if r.status_code != 200:
            raise _status_error("Language model", r)
        return _parse_json(r.json()["choices"][0]["message"]["content"])


class AnthropicLLM:
    """Claude through the official SDK, with structured JSON output.

    Refusal fallbacks are enabled (server-side ``fallbacks: "default"``), so a request
    a safety classifier declines is retried on a suitable model instead of failing.
    """

    is_cloud = True

    def __init__(self, api_key: str, model: str = DEFAULT_CLAUDE_MODEL):
        from anthropic import AsyncAnthropic

        self.model = model or DEFAULT_CLAUDE_MODEL
        self._client = AsyncAnthropic(api_key=api_key or None, max_retries=2, timeout=120.0)

    async def complete_json(
        self, system: str, prompt: str, schema: dict[str, Any], max_tokens: int = 2000
    ) -> dict[str, Any]:
        import anthropic

        try:
            response = await self._client.beta.messages.create(
                model=self.model,
                max_tokens=max_tokens,
                system=system,
                messages=[{"role": "user", "content": prompt}],
                output_config={
                    "effort": "low",
                    "format": {"type": "json_schema", "schema": schema},
                },
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
        except anthropic.RateLimitError as e:
            raise AIError(
                "Claude is rate-limiting requests; try again shortly.", retryable=True
            ) from e
        except anthropic.AuthenticationError as e:
            raise AIError("The Claude API key was rejected.") from e
        except anthropic.APIStatusError as e:
            raise AIError(
                f"Claude API error {e.status_code}: {e.message}", e.status_code >= 500
            ) from e
        except anthropic.APIConnectionError as e:
            raise AIError("Couldn't reach the Claude API.", retryable=True) from e
        if response.stop_reason == "refusal":
            raise AIError("The model declined this request.")
        if response.stop_reason == "max_tokens":
            raise AIError("The answer was too long and got cut off.")
        text = next((b.text for b in response.content if b.type == "text"), "")
        return _parse_json(text)


def embedder_from_settings(ai: AISettings) -> Embedder | None:
    if ai.embedding_provider == "ollama":
        return OllamaEmbedder(ai.ollama_url, ai.embedding_model)
    if ai.embedding_provider == "openai_compatible":
        url, key = ai.embedding_endpoint()
        return OpenAICompatibleEmbedder(url, ai.embedding_model, key)
    return None


def llm_from_settings(ai: AISettings) -> LLM | None:
    if ai.llm_provider == "ollama":
        return OllamaLLM(
            ai.ollama_url,
            ai.llm_model,
            disable_thinking=ai.llm_disable_thinking,
            temperature=ai.llm_temperature,
        )
    if ai.llm_provider == "openai_compatible":
        return OpenAICompatibleLLM(
            ai.openai_compatible_url,
            ai.llm_model,
            ai.api_key.get_secret_value(),
            disable_thinking=ai.llm_disable_thinking,
            temperature=ai.llm_temperature,
        )
    if ai.llm_provider == "anthropic":
        return AnthropicLLM(ai.api_key.get_secret_value(), ai.llm_model)
    return None
