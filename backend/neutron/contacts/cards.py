"""Contact cards: JSContact (RFC 9553) to Neutron's fields, and back.

Neutron edits a handful of fields: name, email addresses, phone numbers, organization,
job title and notes. A card made in a phone or desktop app can hold much more
(addresses, birthdays, photos). Saving a contact only changes the properties whose
values changed, so everything else on the card stays as it was.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal

EmailLabel = Literal["home", "work", "other"]
PhoneLabel = Literal["mobile", "home", "work", "other"]

EMAIL_RE = re.compile(r"^[^@\s<>]+@[^@\s<>]+$")


@dataclass
class Fields:
    name: str = ""
    emails: list[tuple[str, EmailLabel]] = field(default_factory=list)
    phones: list[tuple[str, PhoneLabel]] = field(default_factory=list)
    organization: str = ""
    title: str = ""
    notes: str = ""


def _ordered(values: Any) -> list[dict[str, Any]]:
    """A JSContact map's values, most preferred first, then in key order."""
    if not isinstance(values, dict):
        return []
    items = [(k, v) for k, v in values.items() if isinstance(v, dict)]
    items.sort(key=lambda kv: (int(kv[1].get("pref") or 101), kv[0]))
    return [v for _, v in items]


def _flags(value: Any) -> set[str]:
    return {k for k, on in value.items() if on} if isinstance(value, dict) else set()


def _email_label(e: dict[str, Any]) -> EmailLabel:
    contexts = _flags(e.get("contexts"))
    if "work" in contexts:
        return "work"
    if "private" in contexts:
        return "home"
    return "other"


def _phone_label(p: dict[str, Any]) -> PhoneLabel:
    if "mobile" in _flags(p.get("features")):
        return "mobile"
    contexts = _flags(p.get("contexts"))
    if "work" in contexts:
        return "work"
    if "private" in contexts:
        return "home"
    return "other"


def card_name(card: dict[str, Any]) -> str:
    name = card.get("name")
    if not isinstance(name, dict):
        return ""
    if full := str(name.get("full") or "").strip():
        return full
    parts = {
        c.get("kind"): str(c.get("value") or "").strip()
        for c in name.get("components") or []
        if isinstance(c, dict)
    }
    return " ".join(p for p in (parts.get("given"), parts.get("given2"), parts.get("surname")) if p)


def fields(card: dict[str, Any]) -> Fields:
    """The fields Neutron shows and edits, read from a card."""
    emails: list[tuple[str, EmailLabel]] = []
    for e in _ordered(card.get("emails")):
        address = str(e.get("address") or "").strip()
        if address:
            emails.append((address, _email_label(e)))
    phones: list[tuple[str, PhoneLabel]] = []
    for p in _ordered(card.get("phones")):
        number = str(p.get("number") or "").strip()
        if number:
            phones.append((number, _phone_label(p)))
    orgs = [str(o.get("name") or "").strip() for o in _ordered(card.get("organizations"))]
    titles = [str(t.get("name") or "").strip() for t in _ordered(card.get("titles"))]
    notes = [str(n.get("note") or "").strip() for n in _ordered(card.get("notes"))]
    return Fields(
        name=card_name(card),
        emails=emails,
        phones=phones,
        organization=next((o for o in orgs if o), ""),
        title=next((t for t in titles if t), ""),
        notes="\n\n".join(n for n in notes if n),
    )


def display_name(f: Fields) -> str:
    return f.name or f.organization or (f.emails[0][0] if f.emails else "") or "(no name)"


def index_row(card: dict[str, Any], account_id: uuid.UUID) -> dict[str, Any]:
    """A ``contact`` row for a card from Stalwart."""
    f = fields(card)
    shown = display_name(f)
    return {
        "account_id": account_id,
        "jmap_id": card["id"],
        "name": shown,
        "sort_key": shown.casefold(),
        "emails": [a for a, _ in f.emails],
        "organization": f.organization,
        "card": card,
    }


# --- writing -----------------------------------------------------------------------


def _email_value(address: str, label: EmailLabel) -> dict[str, Any]:
    value: dict[str, Any] = {"@type": "EmailAddress", "address": address}
    if label == "work":
        value["contexts"] = {"work": True}
    elif label == "home":
        value["contexts"] = {"private": True}
    return value


def _phone_value(number: str, label: PhoneLabel) -> dict[str, Any]:
    value: dict[str, Any] = {"@type": "Phone", "number": number}
    if label == "mobile":
        value["features"] = {"mobile": True}
    elif label == "work":
        value["contexts"] = {"work": True}
    elif label == "home":
        value["contexts"] = {"private": True}
    return value


def _properties(f: Fields) -> dict[str, Any]:
    """Each edited JSContact property for these fields; None means remove it."""
    return {
        "name": {"@type": "Name", "full": f.name} if f.name else None,
        "emails": {f"e{i + 1}": _email_value(a, lab) for i, (a, lab) in enumerate(f.emails)}
        or None,
        "phones": {f"p{i + 1}": _phone_value(n, lab) for i, (n, lab) in enumerate(f.phones)}
        or None,
        "organizations": (
            {"o1": {"@type": "Organization", "name": f.organization}} if f.organization else None
        ),
        "titles": {"t1": {"@type": "Title", "name": f.title}} if f.title else None,
        "notes": {"n1": {"@type": "Note", "note": f.notes}} if f.notes else None,
    }


_FIELD_PROPERTY = {
    "name": "name",
    "emails": "emails",
    "phones": "phones",
    "organization": "organizations",
    "title": "titles",
    "notes": "notes",
}


def new_card(f: Fields, address_book_id: str) -> dict[str, Any]:
    card: dict[str, Any] = {
        "@type": "Card",
        "version": "1.0",
        "kind": "individual",
        "addressBookIds": {address_book_id: True},
    }
    card.update({k: v for k, v in _properties(f).items() if v is not None})
    return card


def card_patch(card: dict[str, Any], f: Fields) -> dict[str, Any]:
    """A ContactCard/set patch changing only the properties whose fields changed."""
    current = fields(card)
    wanted = _properties(f)
    patch: dict[str, Any] = {}
    for attr, prop in _FIELD_PROPERTY.items():
        if getattr(current, attr) != getattr(f, attr):
            patch[prop] = wanted[prop]
    return patch


# --- vCard export (RFC 6350) ---------------------------------------------------------


def _escape(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace("\r\n", "\n")
        .replace("\n", "\\n")
        .replace(",", "\\,")
        .replace(";", "\\;")
    )


def _fold(line: str) -> str:
    """Fold a content line at 75 octets without splitting a UTF-8 character."""
    out: list[str] = []
    data = line.encode()
    limit = 75
    while len(data) > limit:
        cut = limit
        while cut > 0 and (data[cut] & 0xC0) == 0x80:
            cut -= 1
        out.append(data[:cut].decode())
        data = data[cut:]
        limit = 74  # continuation lines start with a space
    out.append(data.decode())
    return "\r\n ".join(out)


_EMAIL_TYPE = {"home": ";TYPE=home", "work": ";TYPE=work", "other": ""}
_PHONE_TYPE = {"mobile": ";TYPE=cell", "home": ";TYPE=home", "work": ";TYPE=work", "other": ""}


def to_vcard(card: dict[str, Any]) -> str:
    """A vCard 4.0 holding the fields Neutron knows, for exporting contacts."""
    f = fields(card)
    lines = ["BEGIN:VCARD", "VERSION:4.0"]
    if uid := card.get("uid"):
        lines.append(f"UID:{_escape(str(uid))}")
    lines.append(f"FN:{_escape(display_name(f))}")
    name = card.get("name") if isinstance(card.get("name"), dict) else {}
    parts: dict[str, str] = {}
    for c in (name or {}).get("components") or []:
        if isinstance(c, dict) and c.get("kind") and c.get("kind") not in parts:
            parts[c["kind"]] = str(c.get("value") or "")
    if parts:
        n = [parts.get(k, "") for k in ("surname", "given", "given2", "title", "credential")]
        lines.append("N:" + ";".join(_escape(p) for p in n))
    for address, elabel in f.emails:
        lines.append(f"EMAIL{_EMAIL_TYPE[elabel]}:{_escape(address)}")
    for number, plabel in f.phones:
        lines.append(f"TEL{_PHONE_TYPE[plabel]}:{_escape(number)}")
    if f.organization:
        lines.append(f"ORG:{_escape(f.organization)}")
    if f.title:
        lines.append(f"TITLE:{_escape(f.title)}")
    if f.notes:
        lines.append(f"NOTE:{_escape(f.notes)}")
    lines.append("END:VCARD")
    return "".join(_fold(line) + "\r\n" for line in lines)
