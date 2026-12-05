"""Personal API tokens for scripts and other clients."""

from __future__ import annotations

import uuid
from datetime import datetime

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from ailabox import policy
from ailabox.auth.crypto import new_api_token
from ailabox.auth.sessions import DB, SessionPrincipal
from ailabox.db.models import ApiToken, utcnow

router = APIRouter(prefix="/tokens", tags=["tokens"])

# Scopes grow as the API grows. "*" grants everything the user can do.
KNOWN_SCOPES = frozenset({"*", "mail:read", "mail:write", "mail:send", "admin"})


class TokenIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    scopes: list[str] = Field(default_factory=lambda: ["*"])
    expires_at: datetime | None = None


class TokenOut(BaseModel):
    id: uuid.UUID
    name: str
    prefix: str
    scopes: list[str]
    created_at: datetime
    last_used_at: datetime | None
    expires_at: datetime | None

    @classmethod
    def from_row(cls, t: ApiToken) -> TokenOut:
        return cls(
            id=t.id,
            name=t.name,
            prefix=t.prefix,
            scopes=list(t.scopes),
            created_at=t.created_at,
            last_used_at=t.last_used_at,
            expires_at=t.expires_at,
        )


class TokenCreated(TokenOut):
    token: str = Field(description="The token itself. Shown only once.")


@router.get("", response_model=list[TokenOut])
async def list_tokens(principal: SessionPrincipal, db: DB) -> list[TokenOut]:
    rows = await db.scalars(
        select(ApiToken)
        .where(ApiToken.account_id == principal.account_id, ApiToken.user_id == principal.user.id)
        .order_by(ApiToken.created_at.desc())
    )
    return [TokenOut.from_row(t) for t in rows]


@router.post("", response_model=TokenCreated, status_code=status.HTTP_201_CREATED)
async def create_token(body: TokenIn, principal: SessionPrincipal, db: DB) -> TokenCreated:
    if not await policy.allowed(
        db, "security.api_tokens", is_admin=principal.user.is_admin, account_id=principal.account_id
    ):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, detail="Your administrator has turned off API tokens."
        )
    unknown = set(body.scopes) - KNOWN_SCOPES
    if unknown:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, detail=f"Unknown scopes: {sorted(unknown)}"
        )
    if "admin" in body.scopes and not principal.user.is_admin:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, detail="Only administrators can grant admin."
        )
    if body.expires_at is not None and body.expires_at <= utcnow():
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Expiry is in the past.")
    token, prefix, token_hash = new_api_token()
    row = ApiToken(
        account_id=principal.account_id,
        user_id=principal.user.id,
        name=body.name,
        prefix=prefix,
        token_hash=token_hash,
        scopes=sorted(set(body.scopes)),
        expires_at=body.expires_at,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return TokenCreated(**TokenOut.from_row(row).model_dump(), token=token)


@router.delete("/{token_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_token(token_id: uuid.UUID, principal: SessionPrincipal, db: DB) -> None:
    row = await db.get(ApiToken, token_id)
    if row is None or row.account_id != principal.account_id or row.user_id != principal.user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Token not found.")
    await db.delete(row)
    await db.commit()
