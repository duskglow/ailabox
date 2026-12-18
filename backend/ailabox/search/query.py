"""Ailabox's search query language.

    from:ann subject:"lunch plans" has:attachment after:2026-01-01 -label:receipts
    (from:bank OR from:card) is:unread invoice

Words without a field search subjects, people, attachment names and message text.
Terms are ANDed; ``OR`` (upper-case) and parentheses combine them; ``-term`` or ``NOT``
negates. Unknown fields are treated as plain words, so ``re:`` or a URL still works.

Mail in Trash and Spam is left out unless the query names a location (``in:trash``,
``in:anywhere``, ``label:...``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

# --- syntax tree -----------------------------------------------------------------------


@dataclass
class Cond:
    field: str | None  # None: free text
    value: str
    phrase: bool = False


@dataclass
class Not:
    node: Node


@dataclass
class And:
    nodes: list[Node]


@dataclass
class Or:
    nodes: list[Node]


Node = Cond | Not | And | Or

FIELDS = {
    "from", "to", "cc", "bcc", "subject", "label", "in", "is", "has", "before", "after",
    "older_than", "newer_than", "larger", "smaller", "list", "filename", "body", "tag",
    "risk", "lang",
}  # fmt: skip
ALIASES = {"older": "before", "newer": "after", "size": "larger", "since": "after"}

_TOKEN = re.compile(
    r"""\s*(?:
        (?P<lparen>\()|
        (?P<rparen>\))|
        (?P<term>-?(?:[A-Za-z_]+:)?(?:"[^"]*"?|[^\s()"]+))|
        (?P<quoted>-?"[^"]*"?)
    )""",
    re.VERBOSE,
)


class QueryError(ValueError):
    pass


def _tokens(q: str) -> list[str]:
    out: list[str] = []
    pos = 0
    q = q.strip()
    while pos < len(q):
        m = _TOKEN.match(q, pos)
        if not m or m.end() == pos:
            # Stray character (e.g. a lone quote); skip it.
            pos += 1
            continue
        out.append(m.group().strip())
        pos = m.end()
    return [t for t in out if t]


def _cond(token: str) -> Node:
    negated = token.startswith("-") and len(token) > 1
    if negated:
        token = token[1:]
    fld: str | None = None
    m = re.match(r"^([A-Za-z_]+):(.*)$", token)
    if m:
        name = m.group(1).lower()
        name = ALIASES.get(name, name)
        if name in FIELDS and m.group(2) != "":
            fld, token = name, m.group(2)
    phrase = token.startswith('"')
    value = token.strip('"')
    node: Node = Cond(fld, value, phrase=phrase and " " in value)
    return Not(node) if negated else node


class _Parser:
    def __init__(self, tokens: list[str]):
        self.tokens = tokens
        self.i = 0

    def peek(self) -> str | None:
        return self.tokens[self.i] if self.i < len(self.tokens) else None

    def take(self) -> str:
        t = self.tokens[self.i]
        self.i += 1
        return t

    def parse(self) -> Node:
        node = self.or_expr()
        while self.peek() is not None:  # unbalanced ")" etc.: keep going
            self.take()
            more = self.or_expr()
            node = And([node, more])
        return node

    def or_expr(self) -> Node:
        nodes = [self.and_expr()]
        while self.peek() == "OR":
            self.take()
            nodes.append(self.and_expr())
        # An empty side ("a OR", "OR b") would match everything; drop it.
        nodes = [n for n in nodes if not (isinstance(n, And) and not n.nodes)]
        if not nodes:
            return And([])
        return nodes[0] if len(nodes) == 1 else Or(nodes)

    def and_expr(self) -> Node:
        nodes: list[Node] = []
        while (t := self.peek()) is not None and t not in ("OR", ")"):
            if t == "AND":
                self.take()
                continue
            nodes.append(self.unary())
        if not nodes:
            return And([])
        return nodes[0] if len(nodes) == 1 else And(nodes)

    def unary(self) -> Node:
        t = self.take()
        if t in ("NOT", "-"):
            if self.peek() is None:
                return And([])
            return Not(self.unary())
        if t in ("(", "-("):
            inner = self.or_expr()
            if self.peek() == ")":
                self.take()
            return Not(inner) if t == "-(" else inner
        return _cond(t)


def parse(q: str) -> Node:
    tokens = _tokens(q)
    # "-(" arrives as "-" then "("; join them so negating a group works.
    joined: list[str] = []
    for t in tokens:
        if t == "(" and joined and joined[-1] == "-":
            joined[-1] = "-("
        else:
            joined.append(t)
    return _Parser(joined).parse()


# --- helpers ---------------------------------------------------------------------------


def text_terms(node: Node, negated: bool = False) -> list[str]:
    """Positive free-text words and phrases, for ranking and semantic search."""
    if isinstance(node, Cond):
        if node.field in (None, "body", "subject") and not negated:
            return [node.value]
        return []
    if isinstance(node, Not):
        return text_terms(node.node, not negated)
    return [t for n in node.nodes for t in text_terms(n, negated)]


def mentions_location(node: Node) -> bool:
    if isinstance(node, Cond):
        return node.field in ("in", "label")
    if isinstance(node, Not):
        return mentions_location(node.node)
    return any(mentions_location(n) for n in node.nodes)


@dataclass
class Chip:
    field: str | None
    value: str
    negated: bool


def chips(node: Node, negated: bool = False) -> list[Chip]:
    """A flat list of conditions, for showing the query back to the user."""
    if isinstance(node, Cond):
        return [Chip(node.field, node.value, negated)]
    if isinstance(node, Not):
        return chips(node.node, not negated)
    return [c for n in node.nodes for c in chips(n, negated)]


_SIZE = re.compile(r"^(\d+(?:\.\d+)?)\s*([kmg]?)b?$", re.IGNORECASE)
_RELATIVE = re.compile(r"^(\d+)\s*([dwmy])$", re.IGNORECASE)


def parse_size(value: str) -> int | None:
    m = _SIZE.match(value.strip())
    if not m:
        return None
    mult = {"": 1, "k": 1024, "m": 1024**2, "g": 1024**3}[m.group(2).lower()]
    return int(float(m.group(1)) * mult)


def parse_date(value: str) -> datetime | None:
    v = value.strip().replace("/", "-")
    for fmt in ("%Y-%m-%d", "%Y-%m", "%Y"):
        try:
            return datetime.strptime(v, fmt).replace(tzinfo=UTC)
        except ValueError:
            continue
    if v.lower() == "today":
        return datetime.combine(date.today(), datetime.min.time(), tzinfo=UTC)
    if v.lower() == "yesterday":
        return datetime.combine(date.today() - timedelta(days=1), datetime.min.time(), tzinfo=UTC)
    return None


def parse_relative(value: str, now: datetime) -> datetime | None:
    m = _RELATIVE.match(value.strip())
    if not m:
        return None
    n, unit = int(m.group(1)), m.group(2).lower()
    days = {"d": 1, "w": 7, "m": 30, "y": 365}[unit] * n
    return now - timedelta(days=days)


# --- compilation to SQL ----------------------------------------------------------------

ROLE_NAMES = {
    "inbox": "inbox", "sent": "sent", "drafts": "drafts", "draft": "drafts", "trash": "trash",
    "bin": "trash", "deleted": "trash", "spam": "junk", "junk": "junk", "archive": "archive",
    "archived": "archive", "snoozed": "snoozed", "scheduled": "scheduled",
}  # fmt: skip


@dataclass
class MailboxInfo:
    jmap_id: str
    name: str
    role: str | None
    path: str  # "Parent/Child"


@dataclass
class Compiled:
    where: str
    params: dict[str, Any]
    terms: list[str]
    warnings: list[str] = field(default_factory=list)


class Compiler:
    """Turns a syntax tree into a SQL condition on table alias ``m`` (message).

    Every value is a bound parameter; field names and SQL come only from this module.
    """

    def __init__(
        self,
        mailboxes: list[MailboxInfo],
        language: str = "english",
        now: datetime | None = None,
        ignore_text: bool = False,
    ):
        self.mailboxes = mailboxes
        self.language = language
        self.now = now or datetime.now(UTC)
        self.ignore_text = ignore_text
        self.params: dict[str, Any] = {"lang": language}
        self.warnings: list[str] = []
        self._n = 0

    def _p(self, value: Any) -> str:
        self._n += 1
        name = f"q{self._n}"
        self.params[name] = value
        return f":{name}"

    @staticmethod
    def _like(value: str) -> str:
        escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        return f"%{escaped}%"

    def compile(self, node: Node, include_default_scope: bool = True) -> Compiled:
        where = self._node(node)
        if include_default_scope and not mentions_location(node):
            hidden = [b.jmap_id for b in self.mailboxes if b.role in ("trash", "junk")]
            if hidden:
                where = f"({where}) AND NOT (m.mailbox_ids && CAST({self._p(hidden)} AS varchar[]))"
        return Compiled(where, self.params, text_terms(node), self.warnings)

    def _node(self, node: Node) -> str:
        if isinstance(node, And):
            if not node.nodes:
                return "TRUE"
            return "(" + " AND ".join(self._node(n) for n in node.nodes) + ")"
        if isinstance(node, Or):
            return "(" + " OR ".join(self._node(n) for n in node.nodes) + ")"
        if isinstance(node, Not):
            inner = node.node
            if self.ignore_text and isinstance(inner, Cond) and inner.field is None:
                return "TRUE"
            if isinstance(inner, Cond) and inner.field in (None, "body"):
                return self._text(inner.value, inner.phrase, negate=True)
            return f"NOT ({self._node(inner)})"
        return self._cond(node)

    def _text(self, value: str, phrase: bool, negate: bool = False) -> str:
        """Words in the text. A stop word on its own ("on", "the") becomes an empty
        query, which matches nothing, so it is left out rather than emptying the search,
        and excluding one (-on) excludes nothing."""
        if self.ignore_text:
            return "TRUE"
        fn = "phraseto_tsquery" if phrase else "plainto_tsquery"
        v, like = self._p(value), self._p(self._like(value))
        q = f"{fn}(CAST(:lang AS regconfig), {v})"
        # Messages not yet text-indexed still match on subject and preview.
        match = (
            f"(m.search_tsv @@ {q} OR "
            f"(m.search_tsv IS NULL AND (m.subject ILIKE {like} OR m.preview ILIKE {like})))"
        )
        if negate:
            return f"NOT (numnode({q}) > 0 AND {match})"
        return f"(numnode({q}) = 0 OR {match})"

    def _people(self, columns: str, value: str) -> str:
        p = self._p(self._like(value))
        return (
            f"EXISTS (SELECT 1 FROM jsonb_array_elements({columns}) a "  # noqa: S608 - columns are constants; values are bound
            f"WHERE a->>'email' ILIKE {p} OR a->>'name' ILIKE {p})"
        )

    def _mailboxes(self, value: str) -> list[str] | None:
        v = value.strip().lower()
        if v in ("anywhere", "all", "*"):
            return None
        role = ROLE_NAMES.get(v)
        found = [
            b.jmap_id
            for b in self.mailboxes
            if (role and b.role == role) or b.name.lower() == v or b.path.lower() == v
        ]
        if not found:
            self.warnings.append(f"No label or folder named '{value}'.")
        return found

    def _awaiting(self) -> str:
        """You wrote last in the conversation, over two days ago, and no reply since."""
        sent = [b.jmap_id for b in self.mailboxes if b.role == "sent"]
        if not sent:
            return "FALSE"
        return (
            f"(m.mailbox_ids && CAST({self._p(sent)} AS varchar[]) "  # noqa: S608 - values are bound
            f"AND m.received_at < {self._p(self.now - timedelta(days=2))} "
            "AND NOT EXISTS (SELECT 1 FROM message o WHERE o.account_id = m.account_id "
            "AND o.thread_jmap_id = m.thread_jmap_id AND o.received_at > m.received_at))"
        )

    def _cond(self, c: Cond) -> str:
        f, v = c.field, c.value
        if f is None or f == "body":
            return self._text(v, c.phrase)
        if f == "from":
            return self._people('m."from"', v)
        if f == "to":
            return self._people('m."to" || m.cc || m.bcc', v)
        if f in ("cc", "bcc"):
            return self._people(f"m.{f}", v)
        if f == "subject":
            return f"m.subject ILIKE {self._p(self._like(v))}"
        if f in ("label", "in"):
            ids = self._mailboxes(v)
            if ids is None:
                return "TRUE"
            if not ids:
                return "FALSE"
            return f"m.mailbox_ids && CAST({self._p(ids)} AS varchar[])"
        if f == "is":
            flags = {
                "unread": "NOT m.is_seen", "read": "m.is_seen", "starred": "m.is_flagged",
                "flagged": "m.is_flagged", "draft": "m.is_draft", "answered": "m.is_answered",
                "replied": "m.is_answered",
            }  # fmt: skip
            if v.lower() in flags:
                return flags[v.lower()]
            if v.lower() in ("awaiting", "waiting"):
                return self._awaiting()
            self.warnings.append(f"Unknown is:{v} (try unread, read, starred, draft, awaiting).")
            return "FALSE"
        if f == "has":
            if v.lower() in ("attachment", "attachments", "file", "files"):
                return "m.has_attachment"
            if v.lower() in ("star", "flag"):
                return "m.is_flagged"
            if v.lower() in ("list", "newsletter", "unsubscribe"):
                return "m.list_id IS NOT NULL"
            if v.lower() in ("suggestion", "suggestions"):
                return (
                    "EXISTS (SELECT 1 FROM suggestion s "
                    "WHERE s.message_id = m.id AND s.status = 'pending')"
                )
            self.warnings.append(f"Unknown has:{v} (try has:attachment or has:list).")
            return "FALSE"
        if f in ("before", "after"):
            when = parse_date(v) or parse_relative(v, self.now)
            if when is None:
                self.warnings.append(f"Couldn't read the date '{v}' (use YYYY-MM-DD).")
                return "FALSE"
            op = "<" if f == "before" else ">="
            return f"m.received_at {op} {self._p(when)}"
        if f in ("older_than", "newer_than"):
            when = parse_relative(v, self.now)
            if when is None:
                self.warnings.append(f"Couldn't read '{v}' (use e.g. 7d, 2w, 6m, 1y).")
                return "FALSE"
            op = "<" if f == "older_than" else ">="
            return f"m.received_at {op} {self._p(when)}"
        if f in ("larger", "smaller"):
            size = parse_size(v)
            if size is None:
                self.warnings.append(f"Couldn't read the size '{v}' (use e.g. 5M, 200K).")
                return "FALSE"
            return f"m.size {'>=' if f == 'larger' else '<'} {self._p(size)}"
        if f == "tag":
            return f"CAST({self._p(v.lower())} AS varchar) = ANY(m.ai_tags)"
        if f == "lang":
            # lang:tr or lang:turkish
            from ailabox.translate.base import NAMES

            code = {n.lower(): c for c, n in NAMES.items()}.get(v.lower(), v.lower())
            return f"m.lang = {self._p(code)}"
        if f == "risk":
            # risk:scam, risk:suspicious, or risk:any for both.
            levels = {"scam": ["scam"], "suspicious": ["suspicious"],
                      "any": ["scam", "suspicious"]}.get(v.lower())  # fmt: skip
            if levels is None:
                self.warnings.append(f"Unknown risk:{v} (try risk:scam or risk:suspicious).")
                return "FALSE"
            return (
                "EXISTS (SELECT 1 FROM message_risk r WHERE r.message_id = m.id "  # noqa: S608
                f"AND r.level = ANY(CAST({self._p(levels)} AS varchar[])))"
            )
        if f == "list":
            return f"m.list_id ILIKE {self._p(self._like(v))}"
        if f == "filename":
            return (
                "EXISTS (SELECT 1 FROM unnest(m.attachment_names) n "  # noqa: S608 - value is bound
                f"WHERE n ILIKE {self._p(self._like(v))})"
            )
        return self._text(f"{f}:{v}", False)


def build_mailboxes(rows: list[tuple[str, str, str | None, str | None]]) -> list[MailboxInfo]:
    """(jmap_id, name, role, parent_jmap_id) rows → MailboxInfo with full paths."""
    by_id = {r[0]: r for r in rows}

    def path(jmap_id: str, depth: int = 0) -> str:
        _, name, _, parent = by_id[jmap_id]
        if parent and parent in by_id and depth < 10:
            return f"{path(parent, depth + 1)}/{name}"
        return name

    return [MailboxInfo(r[0], r[1], r[2], path(r[0])) for r in rows]


__all__ = ["Compiled", "Compiler", "QueryError", "build_mailboxes", "chips", "parse"]
