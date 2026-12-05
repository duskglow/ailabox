"""Administration → AI: which models Ailabox uses, checked and saved from the app.

Administrators only. What's saved here is stored in the database and wins over the
configuration file (ailabox/ai/runtime.py); every process picks it up within seconds.
"""

from __future__ import annotations

import asyncio
from typing import Literal

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field, SecretStr

from ailabox.ai import runtime
from ailabox.ai.checks import CheckResult, check_embeddings, check_llm
from ailabox.ai.providers import DEFAULT_CLAUDE_MODEL
from ailabox.auth.sessions import DB, AdminPrincipal, AppSettings
from ailabox.config import AISettings
from ailabox.db import engine as db_engine
from ailabox.search.indexer import index_progress

router = APIRouter(prefix="/admin/ai", tags=["ai"])

CHECK_TIMEOUT = 150.0

EmbeddingProvider = Literal["none", "ollama", "openai_compatible"]
LLMProvider = Literal["none", "ollama", "anthropic", "openai_compatible"]


class AIConfigIn(BaseModel):
    embedding_provider: EmbeddingProvider
    embedding_model: str = Field("", max_length=200)
    embedding_url: str = Field("", max_length=500, description="OpenAI-compatible server.")
    embedding_api_key: str | None = Field(
        None, max_length=500, description="Null keeps the saved key; empty removes it."
    )
    llm_provider: LLMProvider
    llm_model: str = Field("", max_length=200)
    llm_url: str = Field("", max_length=500, description="OpenAI-compatible server.")
    api_key: str | None = Field(
        None,
        max_length=500,
        description="Key for the language model (Claude: the Anthropic API key). Null keeps "
        "the saved key; empty removes it.",
    )
    ollama_url: str = Field("", max_length=500)
    llm_temperature: float | None = Field(None, ge=0, le=2)
    llm_disable_thinking: bool = True
    llm_classification: bool = Field(
        False, description="Let the language model read mail to sort it."
    )
    suggest_labels: bool = True
    today_briefing: bool = True
    today_hide_scams: bool = True


class AIConfigOut(BaseModel):
    source: Literal["app", "file"] = Field(
        description="app: saved here; file: from the configuration file (or defaults)."
    )
    embedding_provider: EmbeddingProvider
    embedding_model: str
    embedding_url: str
    has_embedding_api_key: bool
    llm_provider: LLMProvider
    llm_model: str
    llm_url: str
    has_api_key: bool
    ollama_url: str
    llm_temperature: float | None
    llm_disable_thinking: bool
    llm_classification: bool
    suggest_labels: bool
    today_briefing: bool
    today_hide_scams: bool
    default_claude_model: str
    messages: int = Field(description="Your messages.")
    embedded: int = Field(description="Of them, embedded with the current embedding model.")


class CheckOut(BaseModel):
    configured: bool
    ok: bool
    message: str
    seconds: float | None


class AICheckOut(BaseModel):
    embeddings: CheckOut
    llm: list[CheckOut]


def _url(value: str, what: str) -> str:
    value = value.strip().rstrip("/")
    if value and not value.startswith(("http://", "https://")):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"The {what} address should start with http:// or https://.",
        )
    return value


def _candidate(body: AIConfigIn, current: AISettings) -> AISettings:
    """The settings ``body`` describes, keeping saved keys it doesn't replace."""
    api_key = current.api_key if body.api_key is None else SecretStr(body.api_key.strip())
    emb_key = (
        current.embedding_api_key
        if body.embedding_api_key is None
        else SecretStr(body.embedding_api_key.strip())
    )
    embedding_url = _url(body.embedding_url, "embedding server")
    llm_url = _url(body.llm_url, "language model server")
    if body.embedding_provider == "openai_compatible" and not embedding_url:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Enter the embedding server's address."
        )
    if body.llm_provider == "openai_compatible" and not llm_url:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Enter the language model server's address.",
        )
    if body.llm_provider == "anthropic" and not api_key.get_secret_value():
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Enter your Anthropic API key."
        )
    return current.model_copy(
        update={
            "embedding_provider": body.embedding_provider,
            "embedding_model": body.embedding_model.strip() or current.embedding_model,
            "embedding_url": embedding_url,
            "embedding_api_key": emb_key,
            "llm_provider": body.llm_provider,
            "llm_model": body.llm_model.strip(),
            "openai_compatible_url": llm_url,
            "api_key": api_key,
            "ollama_url": _url(body.ollama_url, "Ollama") or current.ollama_url,
            "llm_temperature": body.llm_temperature,
            "llm_disable_thinking": body.llm_disable_thinking,
            "llm_classification": body.llm_classification,
            "suggest_labels": body.suggest_labels,
            "today_briefing": body.today_briefing,
            "today_hide_scams": body.today_hide_scams,
        }
    )


async def _out(db: DB, principal: AdminPrincipal, ai: AISettings) -> AIConfigOut:
    model = ai.embedding_model if ai.embedding_provider != "none" else None
    progress = await index_progress(db, principal.account_id, model)
    return AIConfigOut(
        source="app" if await runtime.saved_at(db) else "file",
        embedding_provider=ai.embedding_provider,
        embedding_model=ai.embedding_model,
        embedding_url=ai.embedding_url or ai.openai_compatible_url,
        has_embedding_api_key=bool(
            ai.embedding_api_key.get_secret_value() or ai.api_key.get_secret_value()
        ),
        llm_provider=ai.llm_provider,
        llm_model=ai.llm_model,
        llm_url=ai.openai_compatible_url,
        has_api_key=bool(ai.api_key.get_secret_value()),
        ollama_url=ai.ollama_url,
        llm_temperature=ai.llm_temperature,
        llm_disable_thinking=ai.llm_disable_thinking,
        llm_classification=ai.llm_classification,
        suggest_labels=ai.suggest_labels,
        today_briefing=ai.today_briefing,
        today_hide_scams=ai.today_hide_scams,
        default_claude_model=DEFAULT_CLAUDE_MODEL,
        messages=progress.get("total", 0),
        embedded=progress.get("embedded", 0),
    )


def _check_out(r: CheckResult) -> CheckOut:
    return CheckOut(configured=r.configured, ok=r.ok, message=r.message, seconds=r.seconds)


@router.get("", response_model=AIConfigOut)
async def get_ai(principal: AdminPrincipal, db: DB, settings: AppSettings) -> AIConfigOut:
    """The AI settings in use. API keys are never shown, only whether there is one."""
    return await _out(db, principal, settings.ai)


@router.post("/check", response_model=AICheckOut)
async def check_ai(
    body: AIConfigIn, principal: AdminPrincipal, settings: AppSettings
) -> AICheckOut:
    """Try these settings (before saving them): embed a few texts, ask a short question."""
    candidate = _candidate(body, settings.ai)

    async def both() -> AICheckOut:
        emb, llm = await asyncio.gather(check_embeddings(candidate), check_llm(candidate))
        return AICheckOut(embeddings=_check_out(emb), llm=[_check_out(r) for r in llm])

    try:
        return await asyncio.wait_for(both(), CHECK_TIMEOUT)
    except TimeoutError as e:
        raise HTTPException(
            status.HTTP_504_GATEWAY_TIMEOUT, detail="The models took too long to answer."
        ) from e


@router.put("", response_model=AIConfigOut)
async def save_ai(
    body: AIConfigIn, principal: AdminPrincipal, db: DB, settings: AppSettings
) -> AIConfigOut:
    """Save the AI settings. They apply within seconds everywhere, without a restart."""
    candidate = _candidate(body, settings.ai)
    await runtime.save(db, candidate)
    await runtime.apply(settings, db_engine.session_factory())
    return await _out(db, principal, settings.ai)


@router.delete("", response_model=AIConfigOut)
async def reset_ai(principal: AdminPrincipal, db: DB, settings: AppSettings) -> AIConfigOut:
    """Forget the settings saved here; the configuration file's apply again."""
    await runtime.reset(db)
    await runtime.apply(settings, db_engine.session_factory())
    return await _out(db, principal, settings.ai)
