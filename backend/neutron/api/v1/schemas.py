"""Response models shared between routers."""

from __future__ import annotations

import uuid

from pydantic import BaseModel

from neutron.db.models import User


class UserOut(BaseModel):
    id: uuid.UUID
    account_id: uuid.UUID
    username: str
    is_admin: bool
    totp_enabled: bool

    @classmethod
    def from_user(cls, user: User) -> UserOut:
        return cls(
            id=user.id,
            account_id=user.account_id,
            username=user.username,
            is_admin=user.is_admin,
            totp_enabled=user.totp_enabled,
        )
