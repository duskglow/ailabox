"""Contacts: the linked mailbox's address book.

Cards live in Stalwart, so phone and desktop apps see the same contacts over CardDAV.
Ailabox keeps an index of them (ailabox/contacts) for the list, search and recipient
suggestions. Changes go to Stalwart first, then the index catches up.
"""

from __future__ import annotations

import re
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Response, UploadFile, status
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import func, or_, select, text

from ailabox.api.v1.mail import Jmap, Linked, WritePrincipal, linked_account
from ailabox.auth.sessions import DB
from ailabox.contacts.cards import (
    EMAIL_RE,
    EmailLabel,
    Fields,
    PhoneLabel,
    card_patch,
    display_name,
    fields,
    new_card,
    to_vcard,
)
from ailabox.contacts.sync import ContactSync
from ailabox.db import engine as db_engine
from ailabox.db.models import Account, Contact
from ailabox.jmap.client import CONTACTS, CONTACTS_PARSE, CORE, JmapClient, JmapError

router = APIRouter(tags=["contacts"])

USING = (CORE, CONTACTS)
MAX_VCARD_FILE = 5 * 1024 * 1024
CREATE_BATCH = 100

# Card properties Ailabox doesn't edit, named for "also on this card".
OTHER_PROPERTIES = {
    "addresses": "postal addresses",
    "anniversaries": "dates",
    "media": "photo",
    "nicknames": "nicknames",
    "onlineServices": "online accounts",
    "links": "links",
    "relatedTo": "related people",
    "keywords": "categories",
}


class EmailItem(BaseModel):
    address: str = Field(min_length=3, max_length=320)
    label: EmailLabel = "other"

    @field_validator("address")
    @classmethod
    def _valid(cls, v: str) -> str:
        v = v.strip()
        if not EMAIL_RE.match(v):
            raise ValueError("Not an email address")
        return v


class PhoneItem(BaseModel):
    number: str = Field(min_length=1, max_length=50)
    label: PhoneLabel = "other"

    @field_validator("number")
    @classmethod
    def _strip(cls, v: str) -> str:
        return v.strip()


class ContactIn(BaseModel):
    name: str = Field(default="", max_length=200)
    emails: list[EmailItem] = Field(default_factory=list, max_length=20)
    phones: list[PhoneItem] = Field(default_factory=list, max_length=20)
    organization: str = Field(default="", max_length=200)
    title: str = Field(default="", max_length=200)
    notes: str = Field(default="", max_length=5000)

    @model_validator(mode="after")
    def _something(self) -> ContactIn:
        for attr in ("name", "organization", "title", "notes"):
            setattr(self, attr, getattr(self, attr).strip())
        if not (self.name or self.emails or self.organization):
            raise ValueError("Give the contact a name, an email address or an organization.")
        return self

    def to_fields(self) -> Fields:
        return Fields(
            name=self.name,
            emails=[(e.address, e.label) for e in self.emails],
            phones=[(p.number, p.label) for p in self.phones if p.number],
            organization=self.organization,
            title=self.title,
            notes=self.notes,
        )


class ContactBrief(BaseModel):
    id: str = Field(description="The card's JMAP id.")
    name: str = Field(description="Shown name: the name, else organization, else email.")
    emails: list[str]
    organization: str


class ContactOut(BaseModel):
    id: str
    display_name: str
    name: str
    emails: list[EmailItem]
    phones: list[PhoneItem]
    organization: str
    title: str
    notes: str
    other: list[str] = Field(
        description="Other details on the card that Ailabox keeps but doesn't edit."
    )


class ContactList(BaseModel):
    contacts: list[ContactBrief]
    total: int


class ImportResult(BaseModel):
    added: int
    skipped: int = Field(description="Already in your contacts (same email address) or invalid.")


class Suggestion(BaseModel):
    name: str
    email: str
    contact: bool = Field(default=False, description="From your contacts, not just your mail.")


def _brief(c: Contact) -> ContactBrief:
    return ContactBrief(id=c.jmap_id, name=c.name, emails=c.emails, organization=c.organization)


def _out(card: dict[str, Any]) -> ContactOut:
    f = fields(card)
    return ContactOut(
        id=card["id"],
        display_name=display_name(f),
        name=f.name,
        emails=[EmailItem(address=a, label=lab) for a, lab in f.emails if EMAIL_RE.match(a)],
        phones=[PhoneItem(number=n, label=lab) for n, lab in f.phones],
        organization=f.organization,
        title=f.title,
        notes=f.notes,
        other=[label for prop, label in OTHER_PROPERTIES.items() if card.get(prop)],
    )


def _like(q: str) -> str:
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _jmap_error(e: JmapError) -> HTTPException:
    return HTTPException(status.HTTP_502_BAD_GATEWAY, detail=f"The mail server said: {e}")


async def _refresh(jmap: JmapClient, account: Account) -> None:
    assert account.jmap_account_id
    await ContactSync(jmap, db_engine.session_factory(), account.id, account.jmap_account_id).sync()


async def _default_book(jmap: JmapClient, account: Account) -> str:
    args = {"accountId": account.jmap_account_id, "ids": None}
    books = (await jmap.call("AddressBook/get", args, USING))["list"]
    if not books:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="The mailbox has no address book.")
    return str(next((b for b in books if b.get("isDefault")), books[0])["id"])


async def _card(jmap: JmapClient, account: Account, contact_id: str) -> dict[str, Any]:
    try:
        result = await jmap.call(
            "ContactCard/get", {"accountId": account.jmap_account_id, "ids": [contact_id]}, USING
        )
    except JmapError as e:
        raise _jmap_error(e) from e
    if not result.get("list"):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="No such contact.")
    card: dict[str, Any] = result["list"][0]
    return card


async def _set(jmap: JmapClient, account: Account, args: dict[str, Any]) -> dict[str, Any]:
    try:
        result = await jmap.call(
            "ContactCard/set", {"accountId": account.jmap_account_id, **args}, USING
        )
    except JmapError as e:
        raise _jmap_error(e) from e
    problems = {**(result.get("notCreated") or {}), **(result.get("notUpdated") or {})}
    problems.update(result.get("notDestroyed") or {})
    if problems:
        problem = next(iter(problems.values()))
        if problem.get("type") == "notFound":
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="No such contact.")
        reason = problem.get("description") or problem.get("type")
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY, detail=f"The mail server refused it: {reason}"
        )
    return result


# --- list and search -------------------------------------------------------------------


@router.get("/contacts", response_model=ContactList)
async def list_contacts(
    account: Linked,
    db: DB,
    q: Annotated[str, Query(max_length=100)] = "",
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ContactList:
    """Contacts in name order. ``q`` matches names, organizations, emails and phones."""
    where = [Contact.account_id == account.id]
    if q.strip():
        pattern = _like(q.strip())
        where.append(
            or_(
                Contact.name.ilike(pattern),
                Contact.organization.ilike(pattern),
                func.array_to_string(Contact.emails, " ").ilike(pattern),
                Contact.card["phones"].astext.ilike(pattern),
            )
        )
    total = (await db.execute(select(func.count()).select_from(Contact).where(*where))).scalar_one()
    rows = (
        await db.execute(
            select(Contact).where(*where).order_by(Contact.sort_key).limit(limit).offset(offset)
        )
    ).scalars()
    return ContactList(contacts=[_brief(c) for c in rows], total=total)


_FROM_CONTACTS_SQL = text(
    """
    SELECT c.name, c.organization, e AS email,
           (e ILIKE :prefix OR c.name ILIKE :prefix) AS starts
    FROM contact c, unnest(c.emails) AS e
    WHERE c.account_id = :a AND (e ILIKE :q OR c.name ILIKE :q OR c.organization ILIKE :q)
    ORDER BY starts DESC, c.sort_key
    LIMIT :limit
    """
)

_FROM_MAIL_SQL = text(
    """
    SELECT addr->>'email' AS email,
           max(addr->>'name') AS name,
           count(*) AS n,
           max(received_at) AS last
    FROM message,
         LATERAL jsonb_array_elements("from" || "to" || cc) AS addr
    WHERE account_id = :a
      AND (addr->>'email' ILIKE :q OR addr->>'name' ILIKE :q)
    GROUP BY addr->>'email'
    ORDER BY n DESC, last DESC
    LIMIT :limit
    """
)


@router.get("/contacts/suggest", response_model=list[Suggestion])
async def suggest(
    account: Linked,
    db: DB,
    q: Annotated[str, Query(min_length=1, max_length=100)],
    limit: Annotated[int, Query(ge=1, le=20)] = 8,
) -> list[Suggestion]:
    """Addresses that match: your contacts first, then people from your mail, most
    frequent first."""
    params = {
        "a": account.id,
        "q": _like(q),
        "prefix": _like(q)[1:],  # matches at the start
        "limit": limit,
    }
    out: list[Suggestion] = []
    seen: set[str] = set()
    for r in await db.execute(_FROM_CONTACTS_SQL, params):
        if r.email and r.email.lower() not in seen:
            seen.add(r.email.lower())
            name = "" if r.name == r.email else r.name
            out.append(Suggestion(name=name, email=r.email, contact=True))
    if len(out) < limit:
        for r in await db.execute(_FROM_MAIL_SQL, params):
            if r.email and r.email.lower() not in seen:
                seen.add(r.email.lower())
                out.append(Suggestion(name=r.name or "", email=r.email))
    return out[:limit]


@router.get("/contacts/lookup", response_model=ContactBrief | None)
async def lookup(
    account: Linked, db: DB, email: Annotated[str, Query(min_length=3, max_length=320)]
) -> ContactBrief | None:
    """The contact with this email address, or null."""
    row = (
        await db.execute(
            select(Contact)
            .where(
                Contact.account_id == account.id,
                text("EXISTS (SELECT 1 FROM unnest(contact.emails) e WHERE lower(e) = :e)"),
            )
            .params(e=email.strip().lower())
            .order_by(Contact.sort_key)
            .limit(1)
        )
    ).scalar_one_or_none()
    return _brief(row) if row else None


@router.get(
    "/contacts/export",
    response_class=Response,
    responses={200: {"content": {"text/vcard": {}}, "description": "All contacts as vCards."}},
)
async def export(account: Linked, db: DB, jmap: Jmap) -> Response:
    """Download every contact as one vCard (.vcf) file."""
    await _refresh(jmap, account)
    cards = (
        await db.execute(
            select(Contact.card).where(Contact.account_id == account.id).order_by(Contact.sort_key)
        )
    ).scalars()
    return Response(
        "".join(to_vcard(c) for c in cards),
        media_type="text/vcard",
        headers={"Content-Disposition": 'attachment; filename="contacts.vcf"'},
    )


# --- one contact -----------------------------------------------------------------------


@router.get("/contacts/{contact_id}", response_model=ContactOut)
async def get_contact(contact_id: str, account: Linked, jmap: Jmap) -> ContactOut:
    return _out(await _card(jmap, account, contact_id))


@router.post("/contacts", response_model=ContactOut, status_code=status.HTTP_201_CREATED)
async def create_contact(
    body: ContactIn, principal: WritePrincipal, db: DB, jmap: Jmap
) -> ContactOut:
    account = await linked_account(principal, db)
    book = await _default_book(jmap, account)
    result = await _set(jmap, account, {"create": {"c": new_card(body.to_fields(), book)}})
    contact_id = result["created"]["c"]["id"]
    await _refresh(jmap, account)
    return _out(await _card(jmap, account, contact_id))


@router.put("/contacts/{contact_id}", response_model=ContactOut)
async def update_contact(
    contact_id: str, body: ContactIn, principal: WritePrincipal, db: DB, jmap: Jmap
) -> ContactOut:
    """Save a contact. Only the fields that changed are written, so details added in
    another app stay."""
    account = await linked_account(principal, db)
    card = await _card(jmap, account, contact_id)
    patch = card_patch(card, body.to_fields())
    if not patch:
        return _out(card)
    await _set(jmap, account, {"update": {contact_id: patch}})
    await _refresh(jmap, account)
    return _out(await _card(jmap, account, contact_id))


@router.delete("/contacts/{contact_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_contact(contact_id: str, principal: WritePrincipal, db: DB, jmap: Jmap) -> None:
    account = await linked_account(principal, db)
    await _set(jmap, account, {"destroy": [contact_id]})
    await _refresh(jmap, account)


# --- import ------------------------------------------------------------------------------


def _is_duplicate(card: dict[str, Any], emails: set[str], names: set[str]) -> bool:
    f = fields(card)
    addresses = {a.lower() for a, _ in f.emails}
    if addresses:
        return bool(addresses & emails)
    return display_name(f).casefold() in names


@router.post("/contacts/import", response_model=ImportResult)
async def import_vcards(
    file: UploadFile, principal: WritePrincipal, db: DB, jmap: Jmap
) -> ImportResult:
    """Add the contacts in a vCard (.vcf) file, skipping ones you already have."""
    account = await linked_account(principal, db)
    assert account.jmap_account_id
    data = await file.read(MAX_VCARD_FILE + 1)
    if len(data) > MAX_VCARD_FILE:
        raise HTTPException(
            status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="The file is over 5 MB."
        )
    if not re.search(rb"BEGIN:VCARD", data, re.IGNORECASE):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, detail="That isn't a vCard file."
        )
    await _refresh(jmap, account)
    try:
        blob = await jmap.upload(account.jmap_account_id, data, "text/vcard")
        parsed = await jmap.call(
            "ContactCard/parse",
            {"accountId": account.jmap_account_id, "blobIds": [blob["blobId"]]},
            (CORE, CONTACTS, CONTACTS_PARSE),
        )
    except JmapError as e:
        raise _jmap_error(e) from e
    cards: list[dict[str, Any]] = (parsed.get("parsed") or {}).get(blob["blobId"]) or []
    existing = (
        await db.execute(
            select(Contact.emails, Contact.name).where(Contact.account_id == account.id)
        )
    ).all()
    emails = {e.lower() for row in existing for e in row.emails}
    names = {row.name.casefold() for row in existing}
    book = await _default_book(jmap, account)
    fresh: list[dict[str, Any]] = []
    skipped = len(parsed.get("notParsable") or []) + len(parsed.get("notFound") or [])
    for card in cards:
        if _is_duplicate(card, emails, names):
            skipped += 1
            continue
        f = fields(card)
        emails.update(a.lower() for a, _ in f.emails)
        names.add(display_name(f).casefold())
        card = {k: v for k, v in card.items() if k not in ("id", "addressBookIds")}
        card["addressBookIds"] = {book: True}
        fresh.append(card)
    added = 0
    for i in range(0, len(fresh), CREATE_BATCH):
        batch = {f"c{n}": c for n, c in enumerate(fresh[i : i + CREATE_BATCH])}
        try:
            result = await jmap.call(
                "ContactCard/set",
                {"accountId": account.jmap_account_id, "create": batch},
                USING,
            )
        except JmapError as e:
            raise _jmap_error(e) from e
        added += len(result.get("created") or {})
        skipped += len(result.get("notCreated") or {})
    await _refresh(jmap, account)
    return ImportResult(added=added, skipped=skipped)
