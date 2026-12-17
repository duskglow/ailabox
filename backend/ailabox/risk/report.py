"""How well the scam checks do on your own mail (``ailabox risk-report``). Read-only.

Your mailbox already says what's junk: what you (or your old provider) put in spam, and
senders you called spam. Everything you kept in the inbox, archive or labels is the
other side. That isn't the same as "scam" (most spam isn't phishing), so read the
numbers as: how often the checks flag mail you kept (false alarms, which matter most),
and how much of your junk they catch.
"""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Callable
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ailabox.db.models import InstanceSetting
from ailabox.risk import learned
from ailabox.risk.score import combine

LEVELS = ("ok", "suspicious", "scam")


async def report(
    db: AsyncSession,
    account_id: uuid.UUID,
    echo: Callable[[str], Any],
    examples: int = 10,
) -> dict[str, Any]:
    r = await learned.roles(db, account_id)
    params = {"a": account_id, "junk": r["junk"], "bad": r["bad"], "good": r["good"]}
    pending = await db.scalar(
        text("SELECT count(*) FROM message WHERE account_id = :a AND risk_pending"),
        {"a": account_id},
    )
    out: dict[str, Any] = {"pending": int(pending or 0)}
    echo(f"Messages still waiting for the checks: {out['pending']}")
    for name, where in (("junk", learned.JUNK_SQL), ("kept", learned.KEPT_SQL)):
        rows = (
            await db.execute(
                text(
                    f"""
                    SELECT coalesce(r.level, 'unscored') AS level, count(*) AS n
                    FROM message m LEFT JOIN message_risk r ON r.message_id = m.id
                    WHERE m.account_id = :a AND {where}
                    GROUP BY 1
                    """  # noqa: S608 - fixed SQL fragments
                ),
                params,
            )
        ).all()
        levels = {row.level: int(row.n) for row in rows}
        total = sum(v for k, v in levels.items() if k != "unscored")
        codes = Counter(
            {
                row.code: int(row.n)
                for row in (
                    await db.execute(
                        text(
                            f"""
                            SELECT f->>'code' AS code, count(*) AS n
                            FROM message m JOIN message_risk r ON r.message_id = m.id,
                                 jsonb_array_elements(r.reasons) f
                            WHERE m.account_id = :a AND {where}
                            GROUP BY 1
                            """  # noqa: S608 - fixed SQL fragments
                        ),
                        params,
                    )
                ).all()
            }
        )
        out[name] = {"levels": levels, "codes": dict(codes)}
        echo(f"\n{name.upper()}: {total} scored ({levels.get('unscored', 0)} not yet)")
        for level in LEVELS:
            n = levels.get(level, 0)
            echo(f"  {level:<11} {n:>8}  {100 * n / total:5.1f}%" if total else f"  {level}: 0")
        echo("  How often each check fired:")
        for code, n in codes.most_common():
            echo(f"    {code:<24} {n:>8}  {100 * n / total:5.2f}%" if total else "")
    # False alarms are what matter most: show some kept mail called a scam, and why.
    rows = (
        await db.execute(
            text(
                f"""
                SELECT m.sender_domain, r.score, r.reasons FROM message m
                JOIN message_risk r ON r.message_id = m.id
                WHERE m.account_id = :a AND r.level = 'scam' AND {learned.KEPT_SQL}
                ORDER BY random() LIMIT :n
                """  # noqa: S608 - fixed SQL fragments
            ),
            {**params, "n": examples},
        )
    ).all()
    if rows:
        echo(f"\nKept mail scored as a scam (up to {examples}, at random):")
        for row in rows:
            details = "; ".join(str(f.get("detail", "")) for f in row.reasons[:3])
            echo(f"  [{row.score}] {row.sender_domain}: {details}")
    out["verdicts"] = await _verdicts(db, account_id, echo, examples)
    model = await db.get(InstanceSetting, f"junk_model:{account_id}")
    if model is not None and model.value.get("w"):
        holdout: dict[str, Any] = dict(model.value.get("holdout") or {})  # type: ignore[call-overload]
        echo(
            f"\nLearned junk detector ({model.value.get('junk')} junk / "
            f"{model.value.get('kept')} kept, trained {model.value.get('trained_at')}): "
            f"on held-out mail, precision {holdout.get('precision')}, "
            f"recall {holdout.get('recall')} at {learned.JUNK_AT}"
        )
        out["learned"] = holdout
    else:
        echo("\nLearned junk detector: not trained yet (needs embeddings of junk and kept mail).")
    return out


async def _verdicts(
    db: AsyncSession, account_id: uuid.UUID, echo: Callable[[str], Any], examples: int
) -> dict[str, dict[str, int]]:
    """Your verdicts ("this is a scam", "not a scam") against what the checks said."""
    rows = (
        await db.execute(
            text(
                "SELECT m.sender_domain, r.verdict, r.reasons FROM message_risk r "
                "JOIN message m ON m.id = r.message_id "
                "WHERE r.account_id = :a AND r.verdict IS NOT NULL ORDER BY r.verdict_at DESC"
            ),
            {"a": account_id},
        )
    ).all()
    table: dict[str, dict[str, int]] = {}
    disagree: list[tuple[str, str, str, list[dict[str, Any]]]] = []
    for row in rows:
        checks = combine(row.reasons).level
        by = table.setdefault(row.verdict, {})
        by[checks] = by.get(checks, 0) + 1
        if (row.verdict == "scam") != (checks == "scam"):
            disagree.append((row.verdict, checks, row.sender_domain or "?", row.reasons))
    if not rows:
        echo("\nYour verdicts: none yet (This is a scam / Not a scam on a message).")
        return table
    echo("\nYour verdicts, and what the checks said:")
    for verdict, by in sorted(table.items()):
        said = ", ".join(f"{level} {by.get(level, 0)}" for level in LEVELS)
        name = "scam" if verdict == "scam" else "not a scam"
        echo(f"  {name:<11} {sum(by.values()):>6}  ({said})")
    if disagree:
        echo(f"\nWhere you and the checks disagree (latest {examples}):")
        for verdict, checks, domain, reasons in disagree[:examples]:
            details = "; ".join(str(f.get("detail", "")) for f in reasons[:3]) or "nothing found"
            echo(f"  you: {verdict}, checks: {checks}  {domain}: {details}")
    return table
