"""AI providers against mock servers shaped like llama.cpp / OpenAI-compatible APIs."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from ailabox.ai import checks
from ailabox.ai.providers import (
    AIError,
    OpenAICompatibleEmbedder,
    OpenAICompatibleLLM,
    embedder_from_settings,
    llm_from_settings,
)
from ailabox.config import AISettings, Settings


def _recorder(handler: Any) -> tuple[httpx.MockTransport, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def wrapped(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        result: httpx.Response = handler(request)
        return result

    return httpx.MockTransport(wrapped), seen


async def test_embeddings_request_shape_and_order() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        # Reply out of order, as servers may; the client must sort by index.
        data = [{"index": i, "embedding": [float(i), 1.0]} for i in range(len(body["input"]))]
        return httpx.Response(200, json={"data": list(reversed(data))})

    transport, seen = _recorder(handler)
    emb = OpenAICompatibleEmbedder(
        "http://gpu:8081/", "nomic-embed-text-v1.5", "k1", transport=transport
    )
    vectors = await emb.embed(["a", "b"], "document")
    assert vectors == [[0.0, 1.0], [1.0, 1.0]]
    req = seen[0]
    assert str(req.url) == "http://gpu:8081/v1/embeddings"
    assert req.headers["authorization"] == "Bearer k1"
    assert json.loads(req.content)["input"] == ["search_document: a", "search_document: b"]
    await emb.embed(["q"], "query")
    assert json.loads(seen[1].content)["input"] == ["search_query: q"]


async def test_embeddings_errors_are_reported() -> None:
    transport, _ = _recorder(lambda r: httpx.Response(503, text="loading model"))
    emb = OpenAICompatibleEmbedder("http://gpu:8081", "m", transport=transport)
    with pytest.raises(AIError, match="503"):
        await emb.embed(["a"], "document")


async def test_llm_requests_json_schema_and_parses() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["response_format"]["type"] == "json_schema"
        assert body["response_format"]["json_schema"]["schema"]["required"] == ["q"]
        assert body["messages"][0]["role"] == "system"
        assert body["chat_template_kwargs"] == {"enable_thinking": False}
        assert body["temperature"] == 0.3
        content = '```json\n{"q": "from:ann"}\n```'  # some models wrap JSON in a fence
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    transport, seen = _recorder(handler)
    llm = OpenAICompatibleLLM(
        "http://gpu:8080", "qwen3-14b", "k2", transport=transport, temperature=0.3
    )
    schema = {"type": "object", "properties": {"q": {"type": "string"}}, "required": ["q"]}
    assert await llm.complete_json("sys", "prompt", schema) == {"q": "from:ann"}
    assert str(seen[0].url) == "http://gpu:8080/v1/chat/completions"
    assert seen[0].headers["authorization"] == "Bearer k2"


async def test_llm_rejects_non_json() -> None:
    transport, _ = _recorder(
        lambda r: httpx.Response(200, json={"choices": [{"message": {"content": "Sure!"}}]})
    )
    llm = OpenAICompatibleLLM("http://gpu:8080", "m", transport=transport)
    with pytest.raises(AIError, match="valid JSON"):
        await llm.complete_json("s", "p", {"type": "object"})


def test_separate_embedding_server_settings() -> None:
    ai = AISettings(
        embedding_provider="openai_compatible",
        llm_provider="openai_compatible",
        openai_compatible_url="http://gpu:8080",
        api_key="llm-key",  # type: ignore[arg-type]
        embedding_url="http://gpu:8081",
        embedding_api_key="emb-key",  # type: ignore[arg-type]
        embedding_model="nomic-embed-text-v1.5",
        llm_model="qwen3-14b",
    )
    emb = embedder_from_settings(ai)
    llm = llm_from_settings(ai)
    assert isinstance(emb, OpenAICompatibleEmbedder) and isinstance(llm, OpenAICompatibleLLM)
    assert (emb.url, emb.api_key) == ("http://gpu:8081", "emb-key")
    assert (llm.url, llm.api_key) == ("http://gpu:8080", "llm-key")

    shared = AISettings(
        embedding_provider="openai_compatible",
        openai_compatible_url="http://gpu:8080",
        api_key="one-key",  # type: ignore[arg-type]
    )
    emb = embedder_from_settings(shared)
    assert isinstance(emb, OpenAICompatibleEmbedder)
    assert (emb.url, emb.api_key) == ("http://gpu:8080", "one-key")


async def test_ai_check_reports(monkeypatch: pytest.MonkeyPatch) -> None:
    class Emb:
        model = "fake"

        async def embed(self, texts: list[str], kind: str) -> list[list[float]]:
            return [[1.0, 0.0] if ("invoice" in t or "bill" in t) else [0.0, 1.0] for t in texts]

    class LLM:
        model = "fake-llm"
        is_cloud = False

        def __init__(self) -> None:
            self.answer: dict[str, Any] = {"saying": "  A watched\ninbox never empties. "}

        async def complete_json(self, *a: Any, **k: Any) -> dict[str, Any]:
            return self.answer

    llm = LLM()
    monkeypatch.setattr(checks, "embedder_from_settings", lambda ai: Emb())
    monkeypatch.setattr(checks, "llm_from_settings", lambda ai: llm)
    lines: list[str] = []
    assert await checks.run_checks(Settings(), long=True, echo=lines.append)
    assert any(line.startswith("Embeddings: OK") for line in lines)
    said = [line for line in lines if "Language model: OK" in line]
    assert len(said) == 2 and "It says: “A watched inbox never empties.”" in said[0]

    # A long saying is cut short; an empty one fails the check.
    llm.answer = {"saying": "ha " * 200}
    [long_one] = await checks.check_llm(Settings().ai)
    assert long_one.ok and long_one.message.endswith("…”")
    assert len(long_one.message.split("It says: ")[1]) <= checks.SAYING_MAX + 2
    llm.answer = {"saying": " "}
    [empty] = await checks.check_llm(Settings().ai)
    assert not empty.ok and "nothing" in empty.message
