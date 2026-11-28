"""`ailabox ai-check`: confirm the AI providers work, and how fast they are."""

from __future__ import annotations

import math
import secrets
import time
from collections.abc import Callable

from ailabox.ai.providers import AIError, embedder_from_settings, llm_from_settings
from ailabox.config import Settings

CHECK_SCHEMA = {
    "type": "object",
    "properties": {"ok": {"type": "boolean"}, "word": {"type": "string"}},
    "required": ["ok", "word"],
    "additionalProperties": False,
}

# Invented filler, about 6k tokens: the size of an Ask prompt with eight excerpts.
_FILLER = (
    "Excerpt {n}. From: Example Sender <sender{n}@example.com>. Subject: Project update "
    "{n}. The quarterly planning notes mention budgets, schedules, deliveries and a "
    "follow-up meeting on Thursday. Nothing in this excerpt is important. "
)


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


async def run_checks(settings: Settings, long: bool, echo: Callable[[str], None]) -> bool:
    ok = True
    embedder = embedder_from_settings(settings.ai)
    if embedder is None:
        echo("Embeddings: not configured (search by meaning is off).")
    else:
        try:
            start = time.perf_counter()
            vectors = await embedder.embed(
                ["Your invoice from the plumber is attached.", "Dinner on Saturday?"],
                "document",
            )
            [query] = await embedder.embed(["bill for plumbing work"], "query")
            took = time.perf_counter() - start
            related, unrelated = _cosine(query, vectors[0]), _cosine(query, vectors[1])
            echo(
                f"Embeddings: OK. Model {embedder.model}, {len(query)} dimensions, "
                f"{took:.2f}s for 3 texts."
            )
            echo(
                f"  Similarity to a related text {related:.2f}, to an unrelated one "
                f"{unrelated:.2f}" + ("" if related > unrelated else "  <- unexpected order!")
            )
            if related <= unrelated:
                ok = False
        except AIError as e:
            echo(f"Embeddings: FAILED. {e}")
            ok = False
        except Exception as e:
            echo(f"Embeddings: FAILED. {type(e).__name__}: {e}")
            ok = False

    llm = llm_from_settings(settings.ai)
    if llm is None:
        echo("Language model: not configured (Describe it and Ask are off).")
        return ok
    where = "cloud" if llm.is_cloud else "your own server"
    prompts = [("short", "Reply with ok set to true and word set to 'ailabox'.")]
    if long:
        # A fresh prefix each run, so the server's prompt cache can't hide the real cost.
        nonce = secrets.token_hex(8)
        filler = f"Check {nonce}. " + "".join(_FILLER.format(n=n) for n in range(1, 120))
        prompts.append(
            ("Ask-sized", filler + "\n\nReply with ok set to true and word set to 'ailabox'.")
        )
    for label, prompt in prompts:
        try:
            start = time.perf_counter()
            result = await llm.complete_json(
                "You are a test endpoint. Answer exactly as asked.", prompt, CHECK_SCHEMA, 200
            )
            took = time.perf_counter() - start
            good = result.get("ok") is True and str(result.get("word", "")).lower() == "ailabox"
            echo(
                f"Language model ({label} prompt): {'OK' if good else 'ANSWERED WRONGLY'}. "
                f"Model {llm.model or '(server default)'} on {where}, {took:.1f}s."
            )
            if not good:
                echo(f"  Got: {result}")
                ok = False
        except AIError as e:
            echo(f"Language model ({label} prompt): FAILED. {e}")
            ok = False
        except Exception as e:
            echo(f"Language model ({label} prompt): FAILED. {type(e).__name__}: {e}")
            ok = False
    return ok
