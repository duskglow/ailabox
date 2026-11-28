# Architecture

```
            Internet ── MX/SMTP/IMAP ──► Stalwart (mail store, source of truth)
                                            ▲  JMAP: sync, push, changes, sending,
                                            │  and administration (domains, accounts)
Browser ─► Caddy (TLS) ─► web (static app)  │
                       └► api (FastAPI) ────┤
                          worker ───────────┘──► PostgreSQL + pgvector (index, views, rules, AI)
                                             └─► Ollama or a cloud model (optional)
```

## Principles

- **Stalwart owns the mail.** Ailabox's database is a derived index plus your
  settings. If the index is lost, a resync rebuilds it.
- **Every change goes through JMAP.** Labels, flags, moves and sending all go through
  JMAP, so IMAP clients stay in step.
- **Labels are JMAP mailboxes.** JMAP lets one message sit in several mailboxes, so
  labels map onto them directly. IMAP clients see labels as folders.
- **The API is the product.** The web app has no private endpoints. Anything it does,
  a script with an API token can do.
- **Multi-account schema.** Every user-owned row has an `account_id`, though the first
  release is single-user.

## Components

| Path | What |
|---|---|
| `backend/ailabox/api/v1` | REST routers |
| `backend/ailabox/auth` | passwords, sessions, CSRF, TOTP, API tokens, login throttling |
| `backend/ailabox/db` | models and migrations |
| `backend/ailabox/config.py` | typed settings (environment variables + TOML) |
| `web/src` | React app |
| `deploy/` | Compose stack, Caddy and Stalwart config |

## Roadmap

1. Infrastructure and skeleton (done)
2. Sync and read: JMAP client, sync worker, conversation list and reader (done).
   New mail arrives by polling (default every 15 seconds), because Stalwart's
   administrator push stream doesn't cover impersonated accounts. Real-time push with
   a per-user credential is planned.
3. Compose and send: identities, attachments, inline images, drafts, undo send (done)
4. Search: query language, full-text and semantic search, natural-language queries, Ask mode (done)
5. Views and rules: saved views, bulk actions, rule engine, command bar actions (done)
6. AI routing: suggestions, feedback, AI views (done)
7. Aliases, snooze, send later, undo send, domain admin (done)
8. Import and migration tools (done)
9. Contacts, calendar, OpenPGP and S/MIME, and the installable app with notifications (done)
