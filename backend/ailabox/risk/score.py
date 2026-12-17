"""Combining findings into a score and a level.

- **scam**: a score of at least ``SCAM_AT`` that includes at least one *hard* finding
  (evidence that doesn't depend on judgement: a look-alike domain, DMARC failing, a
  program disguised as a document...). Left out of the Today briefing.
- **suspicious**: a score of at least ``SUSPICIOUS_AT``. Shown, with a warning.
- **ok**: everything else.

The language model's opinion is one more finding, never a hard one, so it can push a
message up a level but can't make a scam out of judgement alone, and nothing it says
lowers the score.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ailabox.risk.checks import Finding

# Bump when checks change in a way worth re-scoring existing mail for (a migration sets
# risk_pending again).
VERSION = 3
SCAM_AT = 60
SUSPICIOUS_AT = 30
MAX_SCORE = 100
MODEL_HIGH = 0.8
MODEL_SOME = 0.5


@dataclass
class Result:
    score: int
    level: str
    reasons: list[dict[str, Any]]


def model_finding(likelihood: float | None, reason: str) -> Finding | None:
    if likelihood is None:
        return None
    reason = " ".join(str(reason).split())[:300]
    if likelihood >= MODEL_HIGH:
        return Finding("model", 25, f"The language model thinks this is likely a scam: {reason}")
    if likelihood >= MODEL_SOME:
        return Finding("model", 10, f"The language model has doubts about it: {reason}")
    return None


def with_verdict(level: str, verdict: str | None) -> str:
    """The level to show: yours, if you gave one (ailabox/risk/verdict.py)."""
    if verdict == "scam":
        return "scam"
    if verdict == "ok":
        return "ok"
    return level


def combine(findings: list[Finding] | list[dict[str, Any]]) -> Result:
    items = [f.as_dict() if isinstance(f, Finding) else dict(f) for f in findings]
    # One finding per code: the strongest.
    best: dict[str, dict[str, Any]] = {}
    for f in items:
        code = str(f.get("code", ""))
        if code not in best or int(best[code].get("weight", 0)) < int(f.get("weight", 0)):
            best[code] = f
    reasons = sorted(best.values(), key=lambda f: -int(f.get("weight", 0)))
    score = min(MAX_SCORE, sum(max(0, int(f.get("weight", 0))) for f in reasons))
    hard = any(bool(f.get("hard")) for f in reasons)
    if score >= SCAM_AT and hard:
        level = "scam"
    elif score >= SUSPICIOUS_AT:
        level = "suspicious"
    else:
        level = "ok"
    return Result(score, level, reasons)
