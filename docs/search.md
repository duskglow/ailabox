# Search

Type in the search box above the message list, or press <kbd>/</kbd> to jump there.
<kbd>Esc</kbd> clears the search.

## Words and phrases

Plain words search subjects, people, attachment names and the text of messages, and
every word must match. Word endings are handled, so `invoices` also finds `invoice`.
Put words in quotes to find them in that order: `"lease renewal"`.

## Filters

| Filter | Finds |
|---|---|
| `from:ann` · `from:ann@example.com` | messages from a person or address |
| `to:bob` | messages to, cc or bcc someone |
| `cc:` · `bcc:` | only those fields |
| `subject:invoice` | words in the subject |
| `label:receipts` · `label:Receipts/Hardware` | a label (nested labels by path) |
| `in:inbox` · `in:sent` · `in:drafts` · `in:archive` · `in:trash` · `in:spam` · `in:snoozed` · `in:scheduled` · `in:anywhere` | a folder |
| `is:unread` · `is:read` · `is:starred` · `is:draft` · `is:answered` | flags |
| `is:awaiting` | conversations where you wrote last, over two days ago, with no reply since |
| `tag:needs-reply` | mail the language model thinks needs a reply from you ([AI routing](routing.md)) |
| `has:suggestion` | mail with a label suggestion waiting for you |
| `has:attachment` | messages with files |
| `has:list` | mailing lists and newsletters |
| `filename:pdf` · `filename:invoice` | attachment names |
| `after:2026-01-15` · `before:2026-02` | received on or after, or before, a date |
| `newer_than:2w` · `older_than:6m` | relative dates: `d` days, `w` weeks, `m` months, `y` years |
| `larger:5M` · `smaller:200K` | message size |
| `list:news.example.com` | mailing-list messages (List-Id) |

## Combining

- Terms are combined with AND: `from:ann has:attachment`.
- `OR` (in capitals) gives alternatives: `from:bank OR from:card`.
- A leading `-` or `NOT` excludes: `invoice -from:ann`.
- Parentheses group: `(from:bank OR from:card) is:unread`.

Messages in Trash and Spam are left out unless you name a folder, for example
`in:trash`, or use `in:anywhere`.

Neutron shows how it read your search as chips under the box. If part of a search
can't be understood (a label that doesn't exist, a date it can't read), it says so,
and that part matches nothing.

## Ranking

With words in the search, the best matches come first: words in the subject count
more than words in the people, which count more than words in the body. Choose
**Newest** to sort by date instead. A search made only of filters is always sorted
newest first.

## Search by meaning

With an [embedding model](ai.md) configured, searches also find messages that mean
the same thing without using the same words. "invoice from the plumber" can find
"your bill from Ace Plumbing". A **+ meaning** badge shows when this was used.

## Describe it, and Ask

With a [language model](ai.md) configured, two more options appear:

- **Describe it** turns a description such as "receipts from last spring over $100"
  into a search, and shows you the search so you can change it.
- **Ask** answers a question from your mail ("When does my lease end?"), citing the
  messages it used. Answers can be wrong, so check the sources.

## Indexing

New mail is searchable by subject straight away. Its text is indexed in the
background a few seconds later. When you first connect a large mailbox, a progress
line shows how far indexing has got.

To rebuild the index, for example after changing `search.language`, run:

```bash
docker compose exec api neutron reindex
```
