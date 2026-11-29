"""A junk detector learned from your own mail.

A small logistic regression over the embeddings the indexer already stores: mail you
(or your old provider) put in spam, and senders you called spam, against mail you kept.
It runs in milliseconds, needs no extra model, and, unlike a language model, can't be
instructed by the text it reads. Retrained once a day.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import timedelta
from typing import Any

import numpy as np
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ailabox.db.models import InstanceSetting, MessageChunk, utcnow

log = logging.getLogger(__name__)

PER_CLASS = 3000
MIN_PER_CLASS = 200
RETRAIN_AFTER = timedelta(hours=24)
VERSION = 2  # bump when training changes: retrains at once instead of within a day
JUNK_AT = 0.97  # the briefing counts mail this likely to be junk as junk

# Per account: (when it was trained, weights, bias). Each process (API, worker) checks
# the stored row's training time, so a retrained model is picked up everywhere.
_cache: dict[uuid.UUID, tuple[str, np.ndarray, float]] = {}

# Mail you kept: in the inbox, archive or a label, never in spam or trash.
KEPT_SQL = """
    NOT ('$junk' = ANY(m.keywords))
    AND NOT (m.mailbox_ids && CAST(:bad AS varchar[]))
    AND m.mailbox_ids && CAST(:good AS varchar[])
    AND NOT EXISTS (SELECT 1 FROM sender_decision d WHERE d.account_id = m.account_id
                    AND d.decision = 'spam' AND d.key IN (m.sender_domain, m.sender_email))
"""
JUNK_SQL = """
    ('$junk' = ANY(m.keywords) OR m.mailbox_ids && CAST(:junk AS varchar[])
     OR EXISTS (SELECT 1 FROM sender_decision d WHERE d.account_id = m.account_id
                AND d.decision = 'spam' AND d.key IN (m.sender_domain, m.sender_email)))
"""


def _key(account_id: uuid.UUID) -> str:
    return f"junk_model:{account_id}"


async def roles(db: AsyncSession, account_id: uuid.UUID) -> dict[str, list[str]]:
    rows = await db.execute(
        text("SELECT jmap_id, role FROM mailbox WHERE account_id = :a"), {"a": account_id}
    )
    junk, bad, good = [], [], []
    for jmap_id, role in rows:
        if role == "junk":
            junk.append(jmap_id)
            bad.append(jmap_id)
        elif role in ("trash", "sent", "drafts"):
            bad.append(jmap_id)
        else:
            good.append(jmap_id)  # inbox, archive, labels
    return {"junk": junk, "bad": bad, "good": good}


async def _sample(
    db: AsyncSession, account_id: uuid.UUID, model: str, where: str, params: dict[str, Any]
) -> list[uuid.UUID]:
    rows = await db.execute(
        text(
            f"""
            SELECT m.id FROM message m
            WHERE m.account_id = :a AND m.embedded_model = :model AND {where}
            ORDER BY random() LIMIT :n
            """  # noqa: S608 - fixed SQL fragments
        ),
        {"a": account_id, "model": model, "n": PER_CLASS, **params},
    )
    return [r[0] for r in rows]


async def vectors(
    db: AsyncSession, ids: list[uuid.UUID], model: str
) -> dict[uuid.UUID, np.ndarray]:
    out: dict[uuid.UUID, np.ndarray] = {}
    for i in range(0, len(ids), 1000):
        rows = await db.execute(
            select(MessageChunk.message_id, MessageChunk.embedding).where(
                MessageChunk.message_id.in_(ids[i : i + 1000]),
                MessageChunk.chunk == 0,
                MessageChunk.model == model,
            )
        )
        for mid, emb in rows:
            out[mid] = np.asarray(emb, dtype=np.float32)
    return out


def fit(
    x: np.ndarray, y: np.ndarray, steps: int = 400, l2: float = 1e-3
) -> tuple[np.ndarray, float]:
    """Logistic regression by gradient descent; classes weighted equally.

    Trained on standardised features (embedding dimensions vary a lot in scale), then
    folded back so the weights apply to raw embeddings.
    """
    mu = x.mean(axis=0)
    sd = x.std(axis=0) + 1e-6
    x = (x - mu) / sd
    w = np.zeros(x.shape[1], dtype=np.float64)
    b = 0.0
    pos = max(1.0, float(y.sum()))
    neg = max(1.0, float(len(y) - y.sum()))
    weight = np.where(y > 0, len(y) / (2 * pos), len(y) / (2 * neg))
    lr = 1.0
    for _ in range(steps):
        p = 1 / (1 + np.exp(-(x @ w + b)))
        g = (p - y) * weight
        w -= lr * (x.T @ g / len(y) + l2 * w)
        b -= lr * float(g.mean())
    return w / sd, b - float(np.sum(w * mu / sd))


def predict(x: np.ndarray, w: np.ndarray, b: float) -> np.ndarray:
    return 1 / (1 + np.exp(-(x @ w + b)))  # type: ignore[no-any-return]


async def train(
    sessionmaker: async_sessionmaker[AsyncSession], account_id: uuid.UUID, model: str
) -> dict[str, Any] | None:
    """Train on a sample of your mail. None if there isn't enough of both kinds yet."""
    async with sessionmaker() as db:
        r = await roles(db, account_id)
        junk_ids = await _sample(db, account_id, model, JUNK_SQL, {"junk": r["junk"]})
        kept_ids = await _sample(
            db, account_id, model, KEPT_SQL, {"bad": r["bad"], "good": r["good"]}
        )
        if len(junk_ids) < MIN_PER_CLASS or len(kept_ids) < MIN_PER_CLASS:
            return None
        vecs = await vectors(db, junk_ids + kept_ids, model)
    junk = [vecs[i] for i in junk_ids if i in vecs]
    kept = [vecs[i] for i in kept_ids if i in vecs]
    if len(junk) < MIN_PER_CLASS or len(kept) < MIN_PER_CLASS:
        return None

    def work() -> dict[str, Any]:
        x = np.vstack(junk + kept).astype(np.float64)
        y = np.array([1.0] * len(junk) + [0.0] * len(kept))
        rng = np.random.default_rng(0)
        order = rng.permutation(len(y))
        x, y = x[order], y[order]
        cut = int(len(y) * 0.8)
        w, b = fit(x[:cut], y[:cut])
        p = predict(x[cut:], w, b) >= JUNK_AT
        truth = y[cut:] > 0
        tp = int((p & truth).sum())
        fp = int((p & ~truth).sum())
        fn = int((~p & truth).sum())
        w, b = fit(x, y)  # the final model uses everything
        return {
            "w": [round(float(v), 6) for v in w],
            "b": float(b),
            "holdout": {
                "precision": round(tp / (tp + fp), 3) if tp + fp else None,
                "recall": round(tp / (tp + fn), 3) if tp + fn else None,
                "size": len(truth),
            },
        }

    result = await asyncio.to_thread(work)
    value = {
        "model": model,
        "version": VERSION,
        "trained_at": utcnow().isoformat(),
        "junk": len(junk),
        "kept": len(kept),
        **result,
    }
    async with sessionmaker() as db:
        row = await db.get(InstanceSetting, _key(account_id))
        if row is None:
            db.add(InstanceSetting(key=_key(account_id), value=value))
        else:
            row.value = value
        await db.commit()
    _cache.pop(account_id, None)
    log.info(
        "Junk detector trained for %s on %d junk and %d kept messages; holdout %s",
        account_id, len(junk), len(kept), result["holdout"],
    )  # fmt: skip
    return value


async def maybe_train(
    sessionmaker: async_sessionmaker[AsyncSession], account_id: uuid.UUID, model: str | None
) -> None:
    if not model:
        return
    async with sessionmaker() as db:
        row = await db.get(InstanceSetting, _key(account_id))
    same = row is not None and row.value.get("version") == VERSION
    if row is not None and same and row.value.get("model") == model:
        try:
            from datetime import datetime

            trained = datetime.fromisoformat(str(row.value.get("trained_at")))
        except ValueError:
            trained = None
        # Untrainable (too little mail) is remembered too, so it isn't retried constantly.
        if trained and utcnow() - trained < RETRAIN_AFTER:
            return
    try:
        result = await train(sessionmaker, account_id, model)
    except Exception:
        log.exception("Junk detector: training failed for %s", account_id)
        result = None
    if result is None:
        async with sessionmaker() as db:
            value: dict[str, object] = {
                "model": model,
                "version": VERSION,
                "trained_at": utcnow().isoformat(),
                "w": None,
            }
            row = await db.get(InstanceSetting, _key(account_id))
            if row is None:
                db.add(InstanceSetting(key=_key(account_id), value=value))
            elif not row.value.get("w") or row.value.get("model") != model:
                row.value = value
            else:
                row.value = {**row.value, "trained_at": value["trained_at"]}
            await db.commit()


async def junk_probability(
    db: AsyncSession, account_id: uuid.UUID, ids: list[uuid.UUID], model: str | None
) -> dict[uuid.UUID, float]:
    """How likely each message is junk, for those embedded with the trained model."""
    if not model or not ids:
        return {}
    row = await db.get(InstanceSetting, _key(account_id))
    if row is None or row.value.get("model") != model or not row.value.get("w"):
        return {}
    stamp = f"{model}|{row.value.get('version')}|{row.value.get('trained_at')}"
    cached = _cache.get(account_id)
    if cached is None or cached[0] != stamp:
        weights = np.asarray(row.value["w"], dtype=np.float64)
        cached = (stamp, weights, float(str(row.value["b"])))
        _cache[account_id] = cached
    _, w, b = cached
    vecs = await vectors(db, ids, model)
    if not vecs:
        return {}
    keys = list(vecs)
    x = np.vstack([vecs[k] for k in keys]).astype(np.float64)
    if x.shape[1] != w.shape[0]:
        return {}
    probs = predict(x, w, b)
    return {k: float(p) for k, p in zip(keys, probs, strict=True)}
