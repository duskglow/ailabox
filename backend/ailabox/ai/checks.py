"""Checking the AI providers work, and how fast they are.

Used by ``ailabox ai-check`` and by the Check button in Administration → AI.
"""

from __future__ import annotations

import math
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass

from ailabox.ai.providers import AIError, embedder_from_settings, llm_from_settings
from ailabox.config import AISettings, Settings

CHECK_SCHEMA = {
    "type": "object",
    "properties": {"saying": {"type": "string"}},
    "required": ["saying"],
    "additionalProperties": False,
}
# Something to show that the model is really answering, not just that the server is up.
CHECK_PROMPT = "Give me a fun, one-sentence saying, in the saying field."
SAYING_MAX = 200

# Invented filler, about 6k tokens: the size of an Ask prompt with eight excerpts.
_FILLER = (
    "Excerpt {n}. From: Example Sender <sender{n}@example.com>. Subject: Project update "
    "{n}. The quarterly planning notes mention budgets, schedules, deliveries and a "
    "follow-up meeting on Thursday. Nothing in this excerpt is important. "
)


@dataclass
class CheckResult:
    configured: bool
    ok: bool
    message: str
    seconds: float | None = None


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


async def check_embeddings(ai: AISettings) -> CheckResult:
    embedder = embedder_from_settings(ai)
    if embedder is None:
        return CheckResult(False, True, "Not set up: search by meaning and suggestions are off.")
    try:
        start = time.perf_counter()
        vectors = await embedder.embed(
            ["Your invoice from the plumber is attached.", "Dinner on Saturday?"], "document"
        )
        [query] = await embedder.embed(["bill for plumbing work"], "query")
        took = time.perf_counter() - start
    except AIError as e:
        return CheckResult(True, False, str(e))
    except Exception as e:  # anything else is still a failed check, not a crash
        return CheckResult(True, False, f"{type(e).__name__}: {e}")
    related, unrelated = _cosine(query, vectors[0]), _cosine(query, vectors[1])
    message = (
        f"Model {embedder.model}, {len(query)} dimensions, {took:.2f}s for 3 texts. "
        f"Similarity to a related text {related:.2f}, to an unrelated one {unrelated:.2f}."
    )
    if related <= unrelated:
        return CheckResult(
            True, False, message + " That's the wrong way round: is it an embedding model?", took
        )
    return CheckResult(True, True, message, took)


async def check_llm(ai: AISettings, long: bool = False) -> list[CheckResult]:
    llm = llm_from_settings(ai)
    if llm is None:
        return [CheckResult(False, True, "Not set up: Describe it, Ask and AI sorting are off.")]
    where = "a cloud service" if llm.is_cloud else "your own server"
    prompts = [("Short prompt", CHECK_PROMPT)]
    if long:
        # A fresh prefix each run, so the server's prompt cache can't hide the real cost.
        nonce = secrets.token_hex(8)
        filler = f"Check {nonce}. " + "".join(_FILLER.format(n=n) for n in range(1, 120))
        prompts.append(
            (
                "Ask-sized prompt",
                filler + "\n\n" + CHECK_PROMPT,
            )
        )
    out: list[CheckResult] = []
    for label, prompt in prompts:
        try:
            start = time.perf_counter()
            result = await llm.complete_json(
                "You are a cheerful test endpoint. Answer exactly as asked.",
                prompt,
                CHECK_SCHEMA,
                200,
            )
            took = time.perf_counter() - start
        except AIError as e:
            out.append(CheckResult(True, False, f"{label}: {e}"))
            continue
        except Exception as e:
            out.append(CheckResult(True, False, f"{label}: {type(e).__name__}: {e}"))
            continue
        saying = " ".join(str(result.get("saying") or "").split())
        if len(saying) > SAYING_MAX:
            saying = saying[: SAYING_MAX - 1].rstrip() + "…"
        model = llm.model or "(server default)"
        out.append(
            CheckResult(
                True,
                bool(saying),
                f"{label}: model {model} on {where}, {took:.1f}s. "
                + (f"It says: “{saying}”" if saying else "It answered with nothing."),
                took,
            )
        )
    return out


async def run_checks(settings: Settings, long: bool, echo: Callable[[str], None]) -> bool:
    """``ailabox ai-check``: print the results; True if everything works."""

    def state(r: CheckResult) -> str:
        if not r.configured:
            return "not configured"
        return "OK" if r.ok else "FAILED"

    emb = await check_embeddings(settings.ai)
    echo(f"Embeddings: {state(emb)}. {emb.message}")
    ok = emb.ok
    for r in await check_llm(settings.ai, long):
        echo(f"Language model: {state(r)}. {r.message}")
        ok = ok and r.ok
    return ok
