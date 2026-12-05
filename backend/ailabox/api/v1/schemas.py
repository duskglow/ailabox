"""Response models shared between routers."""

from __future__ import annotations

import uuid

from pydantic import BaseModel, Field

from ailabox.db.models import User


class UserOut(BaseModel):
    id: uuid.UUID
    account_id: uuid.UUID
    username: str
    is_admin: bool
    totp_enabled: bool
    must_change_password: bool = Field(
        False,
        description="Signed in with a temporary password from an administrator: until a new "
        "one is chosen, only changing it (and signing out) works.",
    )
    must_set_up_2fa: bool = Field(
        False,
        description="Two-step sign-in is required and not set up yet: until it is, only "
        "setting it up (and signing out) works.",
    )

    @classmethod
    def from_user(cls, user: User, must_set_up_2fa: bool = False) -> UserOut:
        return cls(
            id=user.id,
            account_id=user.account_id,
            username=user.username,
            is_admin=user.is_admin,
            totp_enabled=user.totp_enabled,
            must_change_password=user.must_change_password,
            must_set_up_2fa=must_set_up_2fa,
        )
