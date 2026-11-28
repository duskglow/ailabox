# Ailabox

Ailabox is self-hosted mail built for finding and organising things. It runs your own
mail server and adds a fast, keyboard-first web app on top of it:

- **Search that understands you.** Field filters (`from:`, `has:attachment`,
  `before:`), full-text and semantic search together, and plain-language questions
  ("invoices from the plumber last spring").
- **Views, not folders.** Saved searches in a sidebar, labels instead of a folder
  tree, bulk actions on everything that matches.
- **Routing that learns.** Your rules run first. After that, Ailabox suggests labels
  and learns from what you accept. Suggestions are applied automatically only when it's
  confident enough for you.
- **Unlimited domains and aliases.** Per-site aliases, catch-alls, and burning an alias
  that leaks.
- **Standard protocols.** IMAP, SMTP and JMAP for any other client, with DKIM, SPF,
  DMARC, MTA-STS and DANE handled by the bundled [Stalwart](https://stalw.art) mail
  server.
- **A real API.** The web app uses the same documented REST API you can script
  against.

!!! warning "Early development"
    Ailabox is not ready for daily use yet. The roadmap is in the
    [architecture](architecture.md) page.

## How it fits together

Stalwart stores and delivers the mail. Ailabox keeps an index of it in PostgreSQL
for search, views, rules and AI features, and makes every change back through JMAP, so
phone and desktop mail apps see the same labels and flags.

Start with [Requirements](requirements.md), then [Install](install.md).
