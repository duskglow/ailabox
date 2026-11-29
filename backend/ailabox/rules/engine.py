"""Rules: when new mail matches a search, act on it.

A rule's condition is a query in the search language, so anything you can search for
you can filter on. Rules run in order on newly arrived inbox mail, once its text is
indexed (or after a short wait if indexing is slow), so body words count. A rule
marked ``stop`` keeps later rules from seeing the messages it matched.

Only mail that arrived in the last day is considered, so linking a mailbox or
importing an archive never runs rules over old mail. To apply a rule to existing
mail, use "apply now", which goes through the same actions explicitly.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ailabox import senders
from ailabox.db.models import Mailbox, Message, Rule, RuleLog, utcnow
from ailabox.jmap.client import JmapClient
from ailabox.mail.service import MailError, apply_action
from ailabox.search.engine import _mailboxes, matching_messages

log = logging.getLogger(__name__)

# Action types and the mail action each one performs, in the order they're applied:
# labels first (so archiving keeps the label), then flags, then moves.
ACTION_ORDER = ["add_label", "read", "star", "archive", "spam", "trash"]
ACTION_TO_MAIL = {
    "add_label": "add_label",
    "read": "read",
    "star": "flag",
    "archive": "archive",
    "spam": "spam",
    "trash": "trash",
}
FINAL = {"spam", "trash"}  # these replace every mailbox, so at most one, and last
READY_AFTER_SECONDS = 120  # run even if text indexing hasn't finished by then
MAX_APPLY_NOW = 10_000


class RuleError(ValueError):
    pass


async def validate_actions(
    db: AsyncSession, account_id: uuid.UUID, actions: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Check and normalise a rule's actions. Raises RuleError with a readable reason."""
    if not actions:
        raise RuleError("A rule needs at least one action.")
    cleaned: list[dict[str, Any]] = []
    seen: set[str] = set()
    for a in actions:
        kind = a.get("type")
        if kind not in ACTION_TO_MAIL:
            raise RuleError(f"Unknown action '{kind}'.")
        if kind == "add_label":
            try:
                mailbox_id = uuid.UUID(str(a.get("mailbox_id")))
            except ValueError as e:
                raise RuleError("Choose a label for 'add label'.") from e
            mb = await db.get(Mailbox, mailbox_id)
            if mb is None or mb.account_id != account_id or mb.role is not None:
                raise RuleError("That label doesn't exist.")
            key = f"add_label:{mailbox_id}"
            item = {"type": kind, "mailbox_id": str(mailbox_id)}
        else:
            key = kind
            item = {"type": kind}
        if key not in seen:
            seen.add(key)
            cleaned.append(item)
    if len({c["type"] for c in cleaned} & FINAL) > 1:
        raise RuleError("A rule can move mail to Spam or to Trash, not both.")
    cleaned.sort(key=lambda c: ACTION_ORDER.index(c["type"]))
    return cleaned


async def apply_rule_actions(
    db: AsyncSession,
    sessionmaker: async_sessionmaker[AsyncSession],
    jmap: JmapClient,
    account_id: uuid.UUID,
    jmap_account: str,
    message_ids: list[uuid.UUID],
    actions: list[dict[str, Any]],
) -> None:
    for action in sorted(actions, key=lambda c: ACTION_ORDER.index(c["type"])):
        # Re-read the rows: each step changes mailboxes and keywords.
        messages = list(await db.scalars(select(Message).where(Message.id.in_(message_ids))))
        if not messages:
            return
        mailbox_id = uuid.UUID(action["mailbox_id"]) if action.get("mailbox_id") else None
        await apply_action(
            db,
            sessionmaker,
            jmap,
            account_id,
            jmap_account,
            messages,
            ACTION_TO_MAIL[action["type"]],  # type: ignore[arg-type]
            mailbox_id,
        )


async def run_pending(
    jmap: JmapClient,
    sessionmaker: async_sessionmaker[AsyncSession],
    account_id: uuid.UUID,
    jmap_account: str,
    language: str,
) -> int:
    """Run rules over newly arrived mail that's ready. Returns messages processed."""
    async with sessionmaker() as db:
        pending = list(
            (
                await db.execute(
                    text(
                        """
                        SELECT id FROM message
                        WHERE account_id = :a AND rules_pending
                          AND (text_indexed_at IS NOT NULL
                               OR updated_at < now() - make_interval(secs => :wait))
                        ORDER BY received_at
                        LIMIT 200
                        """
                    ),
                    {"a": account_id, "wait": READY_AFTER_SECONDS},
                )
            ).scalars()
        )
        if not pending:
            return 0
        rules = list(
            await db.scalars(
                select(Rule)
                .where(Rule.account_id == account_id, Rule.enabled.is_(True))
                .order_by(Rule.position, Rule.created_at)
            )
        )
        remaining = list(pending)
        mailboxes = await _mailboxes(db, account_id)
        for rule in rules:
            if not remaining:
                break
            matches = await matching_messages(
                db,
                account_id,
                rule.query,
                language=language,
                limit=len(remaining),
                within=remaining,
                mailboxes=mailboxes,
            )
            if not matches.message_ids:
                continue
            try:
                await apply_rule_actions(
                    db, sessionmaker, jmap, account_id, jmap_account, matches.message_ids,
                    rule.actions,
                )  # fmt: skip
            except MailError as e:
                log.warning("Rule %s (%s) failed: %s", rule.id, rule.name, e)
                continue
            now = utcnow()
            db.add_all(
                RuleLog(
                    account_id=account_id,
                    rule_id=rule.id,
                    message_id=mid,
                    actions=rule.actions,
                    created_at=now,
                )
                for mid in matches.message_ids
            )
            rule.match_count += len(matches.message_ids)
            rule.last_matched_at = now
            if rule.stop:
                matched = set(matches.message_ids)
                remaining = [m for m in remaining if m not in matched]
            await db.commit()
            # Labels may have been created or mail moved; refresh for the next rule.
            mailboxes = await _mailboxes(db, account_id)
        # Then what you've decided about senders (ailabox/senders.py), for mail no rule
        # stopped at.
        try:
            await senders.apply_to_new(db, sessionmaker, jmap, account_id, jmap_account, remaining)
        except MailError as e:
            log.warning("Sender decisions failed for account %s: %s", account_id, e)
        await db.execute(update(Message).where(Message.id.in_(pending)).values(rules_pending=False))
        await db.commit()
        return len(pending)


async def apply_now(
    db: AsyncSession,
    sessionmaker: async_sessionmaker[AsyncSession],
    jmap: JmapClient,
    account_id: uuid.UUID,
    jmap_account: str,
    rule: Rule,
    language: str,
) -> tuple[int, bool]:
    """Apply a rule to existing mail. Returns (messages changed, whether capped)."""
    matches = await matching_messages(
        db, account_id, rule.query, language=language, limit=MAX_APPLY_NOW
    )
    if matches.message_ids:
        await apply_rule_actions(
            db, sessionmaker, jmap, account_id, jmap_account, matches.message_ids, rule.actions
        )
    return len(matches.message_ids), matches.truncated
