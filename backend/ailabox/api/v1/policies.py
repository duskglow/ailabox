"""Policies (administrators) and each user's managed settings (ailabox/policy.py)."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field

from ailabox import policy
from ailabox.api.v1.mail import ReadPrincipal, WritePrincipal
from ailabox.auth.sessions import DB, AdminPrincipal, AppSettings
from ailabox.translate.base import NAMES

router = APIRouter(tags=["policies"])


class PolicyOut(BaseModel):
    key: str
    kind: Literal["preference", "permission"]
    type: Literal["bool", "languages", "domains"]
    group: str
    label: str
    help: str
    built_in: Any = Field(description="The value when no administrator has set a policy.")
    policy: dict[str, Any] | None = Field(
        description='None: the built-in default applies. Preferences: {"mode": "user", '
        '"default": v} (each user chooses) or {"mode": "set", "value": v} (locked for '
        'everyone). Permissions: {"allowed": bool}, or {"domains": "all" | [names]} for '
        'aliases. For security.require_2fa, "allowed" means required.'
    )


class PolicyIn(BaseModel):
    policy: dict[str, Any] | None = Field(
        description="The new policy, or None to go back to the built-in default."
    )


class SettingOut(BaseModel):
    key: str
    type: Literal["bool", "languages", "domains"]
    group: str
    label: str
    help: str
    value: Any
    locked: bool = Field(description="Set by an administrator for everyone.")
    default: Any = Field(description="What applies when you haven't chosen.")
    chosen: bool = Field(description="You've made your own choice.")


class AbilitiesOut(BaseModel):
    import_mail: bool
    api_tokens: bool
    alias_domains: Literal["all"] | list[str] = Field(
        description='Domains you may create addresses on: "all", or a list (maybe empty).'
    )


class MySettingsOut(BaseModel):
    settings: list[SettingOut]
    can: AbilitiesOut
    llm_configured: bool = Field(description="The server has a language model set up.")
    languages: dict[str, str] = Field(description="Language names by code.")


class MySettingsIn(BaseModel):
    choices: dict[str, Any] = Field(
        description="Setting key to your choice; null goes back to the default."
    )


def _bad(e: policy.PolicyError) -> HTTPException:
    return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(e))


@router.get("/admin/policies", response_model=list[PolicyOut])
async def list_policies(
    principal: AdminPrincipal, db: DB, settings: AppSettings
) -> list[PolicyOut]:
    """Every managed setting, with what administrators decided for it."""
    found = await policy.policies(db)
    return [
        PolicyOut(
            key=d.key,
            kind=d.kind,
            type=d.type,
            group=d.group,
            label=d.label,
            help=d.help,
            built_in=d.code_default(settings),
            policy=found.get(d.key),
        )
        for d in policy.DEFINITIONS
    ]


@router.put("/admin/policies/{key}", response_model=list[PolicyOut])
async def set_policy(
    key: str, body: PolicyIn, principal: AdminPrincipal, db: DB, settings: AppSettings
) -> list[PolicyOut]:
    if key not in policy.BY_KEY:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="No such setting.")
    try:
        await policy.set_policy(db, key, body.policy, principal.user.id)
    except policy.PolicyError as e:
        raise _bad(e) from e
    return await list_policies(principal, db, settings)


async def _mine(principal: ReadPrincipal, db: DB, settings: AppSettings) -> MySettingsOut:
    prefs = await policy.preferences(db, principal.account_id, settings)
    admin = principal.user.is_admin
    mine = principal.account_id
    return MySettingsOut(
        settings=[
            SettingOut(
                key=d.key,
                type=d.type,
                group=d.group,
                label=d.label,
                help=d.help,
                value=prefs[d.key].value,
                locked=prefs[d.key].locked,
                default=prefs[d.key].default,
                chosen=prefs[d.key].chosen,
            )
            for d in policy.DEFINITIONS
            if d.kind == "preference"
        ],
        can=AbilitiesOut(
            import_mail=await policy.allowed(
                db, "import.own_mail", is_admin=admin, account_id=mine
            ),
            api_tokens=await policy.allowed(
                db, "security.api_tokens", is_admin=admin, account_id=mine
            ),
            alias_domains=await policy.alias_domains(db, is_admin=admin, account_id=mine),
        ),
        llm_configured=settings.ai.llm_provider != "none",
        languages=NAMES,
    )


@router.get("/me/settings", response_model=MySettingsOut)
async def my_settings(principal: ReadPrincipal, db: DB, settings: AppSettings) -> MySettingsOut:
    """Your managed settings as they apply to you, and what you're allowed to do."""
    return await _mine(principal, db, settings)


@router.patch("/me/settings", response_model=MySettingsOut)
async def choose(
    body: MySettingsIn, principal: WritePrincipal, db: DB, settings: AppSettings
) -> MySettingsOut:
    """Make your own choices. Settings your administrator set for everyone are refused."""
    try:
        await policy.choose(db, principal.account_id, body.choices, settings)
    except policy.PolicyError as e:
        locked = "set by your administrator" in str(e)
        raise HTTPException(
            status.HTTP_409_CONFLICT if locked else status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(e),
        ) from e
    return await _mine(principal, db, settings)
