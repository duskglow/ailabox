"""What administrators decide for everyone, and what each user decides for themselves.

Users can do anything unless an administrator turns it off. Two kinds of setting are
managed here:

- **Preferences**: a value each user may choose (does the language model read my mail?).
  The administrator either leaves it to each user, with a default for those who haven't
  chosen (``{"mode": "user", "default": v}``), or sets it for everyone, which locks it
  (``{"mode": "set", "value": v}``).
- **Permissions**: something users may or may not do (import mail, create aliases).
  ``{"allowed": bool}``, or for aliases ``{"domains": "all" | [names]}``. Administrators are
  never restricted.

A user's own choices are kept in ``Account.preferences["managed"]``. Policies are kept in
the ``policy`` table, scoped to everyone for now (``scope="all"``); per-user overrides and
groups only add scopes.

Settings that are purely personal (sending, notifications, keys) aren't managed here.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from ailabox.config import Settings
from ailabox.db.models import Account, Policy, utcnow

Kind = Literal["preference", "permission"]
ValueType = Literal["bool", "languages", "domains"]
CACHE_SECONDS = 10.0
SCOPE_ALL = "all"
SCOPE_ACCOUNT = "account"  # one person's exceptions (scope_id: their account)
MANAGED = "managed"  # the key in Account.preferences holding a user's own choices
MAX_LANGUAGES = 50


@dataclass(frozen=True)
class Definition:
    key: str
    kind: Kind
    type: ValueType
    group: str
    label: str
    help: str

    def code_default(self, settings: Settings | None = None) -> Any:
        """The value before any administrator or user has chosen one."""
        if self.key in FIXED_DEFAULTS:
            return FIXED_DEFAULTS[self.key]
        assert settings is not None, self.key  # the AI switches come from [ai]
        ai = settings.ai
        return {
            "ai.read_mail": ai.llm_classification,
            "ai.suggest_labels": ai.suggest_labels,
            "ai.today_briefing": ai.today_briefing,
            "ai.today_hide_scams": ai.today_hide_scams,
        }[self.key]


FIXED_DEFAULTS: dict[str, Any] = {
    "translate.read_languages": ["en"],
    "import.own_mail": True,
    # The server makes the connection: an address on its own network could be a service
    # that should only be reachable from the server. Allowed per person as an exception.
    "import.local_network": False,
    "aliases.create": "all",
    "security.api_tokens": True,
    "security.require_2fa": False,
}


DEFINITIONS: tuple[Definition, ...] = (
    Definition(
        "ai.read_mail", "preference", "bool", "AI",
        "Let the language model read my mail",
        "Subjects and excerpts, to help sort mail, suggest categories for senders, point "
        "out mail that needs a reply or an action, judge whether it looks like a scam, and "
        "write the notes Today is built from.",
    ),
    Definition(
        "ai.suggest_labels", "preference", "bool", "AI",
        "Suggest labels for new mail",
        "By comparing it with mail already labelled. Uses the embedding model only.",
    ),
    Definition(
        "ai.today_briefing", "preference", "bool", "AI",
        "Write a summary of the day's mail on Today",
        "Needs the language model to be allowed to read mail.",
    ),
    Definition(
        "ai.today_hide_scams", "preference", "bool", "AI",
        "Leave likely scams out of Today",
        "They're counted, not shown.",
    ),
    Definition(
        "translate.read_languages", "preference", "languages", "Translation",
        "Languages I read",
        "Mail in these languages isn't offered for translation.",
    ),
    Definition(
        "import.own_mail", "permission", "bool", "Mail",
        "Import their own mail",
        "From Gmail, IMAP servers and mbox or Maildir files, into their own mailbox.",
    ),
    Definition(
        "import.local_network", "permission", "bool", "Mail",
        "Import from the server's own network",
        "For example from Proton Mail Bridge on another computer at home. The server makes "
        "the connection, so this also reaches services only the server should. Off unless "
        "you allow it; administrators always may.",
    ),
    Definition(
        "aliases.create", "permission", "domains", "Mail",
        "Create their own addresses and aliases",
        "On every domain, or only the ones chosen here.",
    ),
    Definition(
        "security.api_tokens", "permission", "bool", "Security",
        "Create API tokens",
        "For scripts and other apps. When this is off, users' existing tokens stop working.",
    ),
    Definition(
        "security.require_2fa", "permission", "bool", "Security",
        "Require two-step sign-in",
        "Everyone must set up an authenticator app; until they do, they can only set it up. "
        "This applies to administrators too.",
    ),
)  # fmt: skip
BY_KEY = {d.key: d for d in DEFINITIONS}


class PolicyError(ValueError):
    """A policy or a choice that doesn't fit its setting."""


# --- values ------------------------------------------------------------------------------


def check_value(defn: Definition, value: Any) -> Any:
    """``value`` as stored for ``defn``, or PolicyError."""
    if defn.type == "bool":
        if not isinstance(value, bool):
            raise PolicyError(f"{defn.key} is on or off (true or false).")
        return value
    if defn.type == "languages":
        if not isinstance(value, list) or len(value) > MAX_LANGUAGES:
            raise PolicyError(f"{defn.key} is a list of language codes.")
        out = []
        for code in value:
            code = str(code).strip().lower()
            if not (2 <= len(code) <= 8) or not code.replace("-", "").isalpha():
                raise PolicyError(f"{code!r} isn't a language code.")
            if code not in out:
                out.append(code)
        return out
    # domains: "all", or a list of domain names
    if value == "all":
        return "all"
    if not isinstance(value, list) or len(value) > 500:
        raise PolicyError(f'{defn.key} is "all" or a list of domain names.')
    return sorted({str(d).strip().lower() for d in value if str(d).strip()})


def check_policy(defn: Definition, policy: Any) -> dict[str, Any]:
    """A policy as stored for ``defn``, or PolicyError."""
    if not isinstance(policy, dict):
        raise PolicyError("A policy is an object.")
    if defn.kind == "preference":
        mode = policy.get("mode")
        if mode == "user":
            return {"mode": "user", "default": check_value(defn, policy.get("default"))}
        if mode == "set":
            return {"mode": "set", "value": check_value(defn, policy.get("value"))}
        raise PolicyError('A preference\'s policy has mode "user" (each user chooses) or "set".')
    if defn.type == "domains":
        return {"domains": check_value(defn, policy.get("domains"))}
    allowed = policy.get("allowed")
    if not isinstance(allowed, bool):
        raise PolicyError("A permission's policy says whether it's allowed (true or false).")
    return {"allowed": allowed}


# --- policies ----------------------------------------------------------------------------

# (when read, everyone's policies by key, each account's exceptions by account and key)
_Cache = tuple[float, dict[str, dict[str, Any]], dict[uuid.UUID, dict[str, dict[str, Any]]]]
_cache: _Cache | None = None


def forget() -> None:
    global _cache
    _cache = None


async def _load(db: AsyncSession) -> _Cache:
    global _cache
    if _cache is not None and time.monotonic() - _cache[0] < CACHE_SECONDS:
        return _cache
    rows = await db.execute(
        select(Policy.key, Policy.scope, Policy.scope_id, Policy.value).where(
            Policy.key.in_(BY_KEY), Policy.scope.in_([SCOPE_ALL, SCOPE_ACCOUNT])
        )
    )
    everyone: dict[str, dict[str, Any]] = {}
    accounts: dict[uuid.UUID, dict[str, dict[str, Any]]] = {}
    for key, scope, scope_id, value in rows:
        try:
            checked = check_policy(BY_KEY[key], value)
        except PolicyError:
            continue  # unreadable: as if not set
        if scope == SCOPE_ALL:
            everyone[key] = checked
        elif scope_id is not None:
            accounts.setdefault(scope_id, {})[key] = checked
    _cache = (time.monotonic(), everyone, accounts)
    return _cache


async def policies(db: AsyncSession) -> dict[str, dict[str, Any]]:
    """Everyone's policies, by key (cached for a few seconds per process)."""
    return (await _load(db))[1]


async def exceptions(db: AsyncSession, account_id: uuid.UUID) -> dict[str, dict[str, Any]]:
    """One account's exceptions to everyone's policies, by key."""
    return (await _load(db))[2].get(account_id, {})


async def _policy_for(
    db: AsyncSession, account_id: uuid.UUID | None, key: str
) -> dict[str, Any] | None:
    """The policy that applies to an account: its exception, or everyone's."""
    _, everyone, accounts = await _load(db)
    if account_id is not None and key in accounts.get(account_id, {}):
        return accounts[account_id][key]
    return everyone.get(key)


async def _upsert(
    db: AsyncSession,
    key: str,
    scope: str,
    scope_id: uuid.UUID | None,
    policy: dict[str, Any] | None,
    user_id: uuid.UUID | None,
) -> None:
    defn = BY_KEY.get(key)
    if defn is None:
        raise PolicyError(f"There's no setting {key!r}.")
    same = [Policy.key == key, Policy.scope == scope]
    same.append(Policy.scope_id.is_(None) if scope_id is None else Policy.scope_id == scope_id)
    if policy is None:
        await db.execute(delete(Policy).where(*same))
    else:
        value = check_policy(defn, policy)
        stmt = insert(Policy).values(
            key=key, scope=scope, scope_id=scope_id, value=value, updated_at=utcnow(),
            updated_by=user_id,
        )  # fmt: skip
        await db.execute(
            stmt.on_conflict_do_update(
                index_elements=["key", "scope"] + ([] if scope_id is None else ["scope_id"]),
                index_where=(
                    Policy.scope_id.is_(None) if scope_id is None else Policy.scope_id.isnot(None)
                ),
                set_={"value": value, "updated_at": utcnow(), "updated_by": user_id},
            )
        )
    await db.commit()
    forget()


async def set_policy(
    db: AsyncSession, key: str, policy: dict[str, Any] | None, user_id: uuid.UUID | None
) -> None:
    """Set everyone's policy for key (None: back to the built-in default). Commits."""
    await _upsert(db, key, SCOPE_ALL, None, policy, user_id)


async def set_exception(
    db: AsyncSession,
    account_id: uuid.UUID,
    key: str,
    policy: dict[str, Any] | None,
    user_id: uuid.UUID | None,
) -> None:
    """Set one account's exception for key (None: the same as everyone). Commits."""
    await _upsert(db, key, SCOPE_ACCOUNT, account_id, policy, user_id)


async def forget_account(db: AsyncSession, account_id: uuid.UUID) -> None:
    """Remove an account's exceptions (the account is being removed). Doesn't commit."""
    await db.execute(
        delete(Policy).where(Policy.scope == SCOPE_ACCOUNT, Policy.scope_id == account_id)
    )
    forget()


# --- what applies to one account ---------------------------------------------------------


@dataclass
class Effective:
    key: str
    value: Any
    locked: bool  # set by an administrator, for everyone or for this person
    default: Any  # what applies when the user hasn't chosen
    chosen: bool  # the user has made their own choice


def _own(account: Account | None) -> dict[str, Any]:
    prefs = (account.preferences or {}) if account else {}
    own = prefs.get(MANAGED)
    return own if isinstance(own, dict) else {}


def resolve(
    defn: Definition, policy: dict[str, Any] | None, own: dict[str, Any], settings: Settings
) -> Effective:
    """A preference's value: locked policy, then the user's choice, then the default.

    policy is the one that applies to this person: their exception, or everyone's.
    """
    code = defn.code_default(settings)
    if policy and policy.get("mode") == "set":
        return Effective(defn.key, policy["value"], True, policy["value"], False)
    default = policy["default"] if policy and policy.get("mode") == "user" else code
    if defn.key in own:
        try:
            return Effective(defn.key, check_value(defn, own[defn.key]), False, default, True)
        except PolicyError:
            pass  # a stored choice that no longer fits: as if not chosen
    return Effective(defn.key, default, False, default, False)


async def preferences(
    db: AsyncSession, account_id: uuid.UUID, settings: Settings
) -> dict[str, Effective]:
    """Every managed preference as it applies to the account."""
    own = _own(await db.get(Account, account_id))
    return {
        d.key: resolve(d, await _policy_for(db, account_id, d.key), own, settings)
        for d in DEFINITIONS
        if d.kind == "preference"
    }


async def value(db: AsyncSession, account_id: uuid.UUID, key: str, settings: Settings) -> Any:
    """One managed preference's value for the account."""
    defn = BY_KEY[key]
    if defn.kind != "preference":
        raise KeyError(key)
    policy = await _policy_for(db, account_id, key)
    return resolve(defn, policy, _own(await db.get(Account, account_id)), settings).value


async def choose(
    db: AsyncSession, account_id: uuid.UUID, choices: dict[str, Any], settings: Settings
) -> None:
    """Save a user's own choices (None forgets one). Locked keys raise PolicyError."""
    account = await db.get(Account, account_id)
    if account is None:
        raise PolicyError("No such account.")
    own = dict(_own(account))
    for key, chosen in choices.items():
        defn = BY_KEY.get(key)
        if defn is None or defn.kind != "preference":
            raise PolicyError(f"There's no setting {key!r} to choose.")
        if resolve(defn, await _policy_for(db, account_id, key), own, settings).locked:
            raise PolicyError(f"{defn.label} is set by your administrator.")
        if chosen is None:
            own.pop(key, None)
        else:
            own[key] = check_value(defn, chosen)
    account.preferences = {**(account.preferences or {}), MANAGED: own}
    await db.commit()


async def may_use_llm(db: AsyncSession, account_id: uuid.UUID, settings: Settings) -> bool:
    """A language model is set up, and this account lets it read its mail."""
    if settings.ai.llm_provider == "none":
        return False
    return bool(await value(db, account_id, "ai.read_mail", settings))


# --- permissions -------------------------------------------------------------------------


async def allowed(
    db: AsyncSession, key: str, *, is_admin: bool, account_id: uuid.UUID | None = None
) -> bool:
    """Whether a user may do key: their exception, or everyone's policy, or the
    built-in default. Administrators always may."""
    defn = BY_KEY[key]
    if defn.kind != "permission" or defn.type != "bool":
        raise KeyError(key)
    if key == "security.require_2fa":
        raise KeyError(key)  # a requirement, not a permission: see required_2fa()
    if is_admin:
        return True
    policy = await _policy_for(db, account_id, key)
    return bool(policy["allowed"]) if policy else bool(defn.code_default())


async def alias_domains(
    db: AsyncSession, *, is_admin: bool, account_id: uuid.UUID | None = None
) -> Literal["all"] | list[str]:
    """The domains a user may create addresses on: "all", or a list (maybe empty)."""
    if is_admin:
        return "all"
    policy = await _policy_for(db, account_id, "aliases.create")
    domains = policy["domains"] if policy else "all"
    return "all" if domains == "all" else list(domains)


async def required_2fa(db: AsyncSession, account_id: uuid.UUID | None = None) -> bool:
    """Whether this person (or everyone) must use two-step sign-in."""
    policy = await _policy_for(db, account_id, "security.require_2fa")
    return bool(policy["allowed"]) if policy else False
