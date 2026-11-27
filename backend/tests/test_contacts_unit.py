"""Contact cards: reading JSContact, minimal patches, vCard export."""

from __future__ import annotations

import uuid

from neutron.contacts.cards import Fields, card_patch, fields, index_row, new_card, to_vcard

PHONE_CARD = {
    "@type": "Card",
    "version": "1.0",
    "id": "c1",
    "uid": "urn:uuid:0d6f0b8e-1111-4222-8333-944455556666",
    "name": {
        "components": [
            {"kind": "given", "value": "Ada"},
            {"kind": "surname", "value": "Example"},
        ]
    },
    "emails": {
        "b": {"address": "ada@home.example", "contexts": {"private": True}},
        "a": {"address": "ada@work.example", "contexts": {"work": True}, "pref": 1},
    },
    "phones": {"p": {"number": "+1 555 0100", "features": {"mobile": True, "voice": True}}},
    "organizations": {"o": {"name": "Example Co"}},
    "addresses": {"x": {"full": "1 Example Street"}},
    "notes": {"n": {"note": "Line one\nline two"}},
}


def test_fields_from_a_phone_card() -> None:
    f = fields(PHONE_CARD)
    assert f.name == "Ada Example"  # built from components when there's no full name
    assert f.emails == [("ada@work.example", "work"), ("ada@home.example", "home")]  # pref first
    assert f.phones == [("+1 555 0100", "mobile")]
    assert f.organization == "Example Co"
    assert f.notes == "Line one\nline two"


def test_index_row_names_fall_back() -> None:
    account = uuid.uuid4()
    row = index_row(PHONE_CARD, account)
    assert (row["name"], row["sort_key"]) == ("Ada Example", "ada example")
    assert row["emails"] == ["ada@work.example", "ada@home.example"]
    org_only = index_row({"id": "c2", "organizations": {"o": {"name": "Acme"}}}, account)
    assert org_only["name"] == "Acme"
    email_only = index_row({"id": "c3", "emails": {"e": {"address": "x@example.com"}}}, account)
    assert email_only["name"] == "x@example.com"


def test_patch_changes_only_what_changed() -> None:
    f = fields(PHONE_CARD)
    assert card_patch(PHONE_CARD, f) == {}  # nothing changed: the card is left alone
    f.title = "Engineer"
    f.phones.append(("+1 555 0199", "work"))
    patch = card_patch(PHONE_CARD, f)
    assert set(patch) == {"titles", "phones"}  # name components and addresses are untouched
    assert patch["titles"] == {"t1": {"@type": "Title", "name": "Engineer"}}
    assert patch["phones"]["p2"] == {
        "@type": "Phone",
        "number": "+1 555 0199",
        "contexts": {"work": True},
    }
    f.organization = ""
    assert card_patch(PHONE_CARD, f)["organizations"] is None  # removes the property


def test_new_card() -> None:
    card = new_card(Fields(name="Bo", emails=[("bo@example.com", "other")]), "book1")
    assert card["addressBookIds"] == {"book1": True}
    assert card["name"] == {"@type": "Name", "full": "Bo"}
    assert card["emails"] == {"e1": {"@type": "EmailAddress", "address": "bo@example.com"}}
    assert "phones" not in card and "notes" not in card


def test_vcard_export_escapes_and_folds() -> None:
    card = dict(PHONE_CARD)
    card["notes"] = {"n": {"note": "Semi; comma, slash\\ and a very long note " + "x" * 80}}
    out = to_vcard(card)
    assert out.startswith("BEGIN:VCARD\r\nVERSION:4.0\r\n") and out.endswith("END:VCARD\r\n")
    assert "FN:Ada Example\r\n" in out
    assert "N:Example;Ada;;;\r\n" in out
    assert "EMAIL;TYPE=work:ada@work.example\r\n" in out
    assert "TEL;TYPE=cell:+1 555 0100\r\n" in out
    unfolded = out.replace("\r\n ", "")
    assert "NOTE:Semi\\; comma\\, slash\\\\ and a very long note " in unfolded
    assert all(len(line.encode()) <= 75 for line in out.split("\r\n"))


def test_vcard_folding_keeps_utf8_whole() -> None:
    out = to_vcard({"id": "c", "name": {"full": "é" * 60}})
    for line in out.split("\r\n"):
        line.encode().decode()  # every folded piece is valid UTF-8
        assert len(line.encode()) <= 75
    assert "FN:" + "é" * 60 in out.replace("\r\n ", "")
