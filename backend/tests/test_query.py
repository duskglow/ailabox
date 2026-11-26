"""The search query language: parsing and SQL compilation (no database)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from neutron.search.query import (
    And,
    Compiler,
    Cond,
    Not,
    Or,
    build_mailboxes,
    chips,
    parse,
    parse_date,
    parse_relative,
    parse_size,
    text_terms,
)

MAILBOXES = build_mailboxes(
    [
        ("i", "Inbox", "inbox", None),
        ("t", "Deleted Items", "trash", None),
        ("j", "Junk Mail", "junk", None),
        ("r", "Receipts", None, None),
        ("c", "Hardware", None, "r"),
    ]
)


def test_fields_phrases_and_negation() -> None:
    n = parse('from:ann subject:"lunch plans" has:attachment -label:receipts invoice')
    assert n == And(
        [
            Cond("from", "ann"),
            Cond("subject", "lunch plans", phrase=True),
            Cond("has", "attachment"),
            Not(Cond("label", "receipts")),
            Cond(None, "invoice"),
        ]
    )
    assert text_terms(n) == ["lunch plans", "invoice"]


def test_or_and_groups() -> None:
    assert parse("(from:bank OR from:card) is:unread") == And(
        [Or([Cond("from", "bank"), Cond("from", "card")]), Cond("is", "unread")]
    )
    assert parse("-(a OR b) c") == And(
        [Not(Or([Cond(None, "a"), Cond(None, "b")])), Cond(None, "c")]
    )
    assert parse("NOT spam") == Not(Cond(None, "spam"))


@pytest.mark.parametrize(
    "q",
    ["a OR", "OR a", '"unterminated', ")(", "from:", "((a", "-", "a AND AND b", "   "],
)
def test_malformed_queries_never_raise(q: str) -> None:
    node = parse(q)
    compiled = Compiler(MAILBOXES).compile(node)
    assert isinstance(compiled.where, str)


def test_trailing_or_does_not_match_everything() -> None:
    assert parse("a OR") == Cond(None, "a")


def test_unknown_fields_are_text() -> None:
    assert parse("re:invoice") == Cond(None, "re:invoice")
    assert parse("https://example.com/x") == Cond(None, "https://example.com/x")
    assert parse("older:2025-01-01") == Cond("before", "2025-01-01")


def test_values_are_bound_never_inlined() -> None:
    nasty = "x'; DROP TABLE message; --"
    c = Compiler(MAILBOXES).compile(parse(f'from:"{nasty}" subject:{nasty} {nasty}'))
    assert "DROP" not in c.where
    assert any("DROP" in str(v) for v in c.params.values())


def test_like_wildcards_are_escaped() -> None:
    c = Compiler(MAILBOXES).compile(parse("subject:100%_off"))
    assert "%100\\%\\_off%" in c.params.values()


def test_default_scope_hides_trash_and_spam() -> None:
    c = Compiler(MAILBOXES).compile(parse("hello"))
    assert ["t", "j"] in c.params.values()
    c = Compiler(MAILBOXES).compile(parse("hello in:anywhere"))
    assert ["t", "j"] not in c.params.values()
    c = Compiler(MAILBOXES).compile(parse("in:trash"))
    assert ["t"] in c.params.values()


def test_labels_by_name_path_and_role() -> None:
    for q, ids in [
        ("label:receipts", ["r"]),
        ("label:Receipts/Hardware", ["c"]),
        ("in:spam", ["j"]),
        ("in:bin", ["t"]),
        ("in:INBOX", ["i"]),
    ]:
        c = Compiler(MAILBOXES).compile(parse(q))
        assert ids in c.params.values(), q
    c = Compiler(MAILBOXES).compile(parse("label:nope"))
    assert "FALSE" in c.where and c.warnings


def test_dates_sizes_and_flags() -> None:
    now = datetime(2026, 11, 26, tzinfo=UTC)
    c = Compiler(MAILBOXES, now=now).compile(
        parse("after:2026/01/15 before:2026-02 newer_than:2w larger:5M smaller:100k is:unread")
    )
    values = list(c.params.values())
    assert datetime(2026, 1, 15, tzinfo=UTC) in values
    assert datetime(2026, 2, 1, tzinfo=UTC) in values
    assert datetime(2026, 11, 12, tzinfo=UTC) in values
    assert 5 * 1024 * 1024 in values and 100 * 1024 in values
    assert "NOT m.is_seen" in c.where
    assert "m.list_id IS NOT NULL" in Compiler(MAILBOXES).compile(parse("has:list")).where
    bad = Compiler(MAILBOXES).compile(parse("after:someday larger:huge is:sparkly"))
    assert len(bad.warnings) == 3


def test_helpers() -> None:
    assert parse_size("1.5k") == 1536
    assert parse_size("nope") is None
    assert parse_date("2026") == datetime(2026, 1, 1, tzinfo=UTC)
    assert parse_relative("3d", datetime(2026, 1, 10, tzinfo=UTC)) == datetime(
        2026, 1, 7, tzinfo=UTC
    )
    assert [(c.field, c.value, c.negated) for c in chips(parse("a -from:b"))] == [
        (None, "a", False),
        ("from", "b", True),
    ]


def test_ignore_text_keeps_structure_only() -> None:
    c = Compiler(MAILBOXES, ignore_text=True).compile(parse("invoice from:ann -spam"))
    assert "search_tsv" not in c.where
    assert "jsonb_array_elements" in c.where
