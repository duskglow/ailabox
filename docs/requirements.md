# Requirements

## Server

| | Minimum | Comfortable |
|---|---|---|
| CPU | 2 cores | 4 cores |
| Memory | 2 GB (no local AI) | 4 GB with local embeddings; 16 GB+ and a GPU for a local language model |
| Disk | 20 GB plus your mail | SSD; plan for about twice your mailbox size (mail, index and embeddings) |
| OS | Any Linux with Docker Engine 24+ and Compose v2.20+ | |

## Network

To receive and send mail directly you need:

- a **static public IPv4 address** with **reverse DNS (PTR)** you can set,
- inbound ports **25, 80, 443, 465, 587, 993** (and 4190 for ManageSieve),
- outbound port **25**, which many home ISPs and some cloud providers block.

If you can't send on port 25, or your address is on a residential range, send through
a relay (smarthost). See [DNS and deliverability](dns.md).

None of this is needed on the machine itself: a server at home can receive through a
small VPS and send through a relay. See [Running at home](home-server.md).

## Domains

A domain you control with access to its DNS records. Ailabox needs two host names,
for example:

- `mail.example.com` for the web app,
- `mx.example.com` for the mail server (MX, IMAP, SMTP).

## PostgreSQL

PostgreSQL 16 or newer with the [pgvector](https://github.com/pgvector/pgvector) and
`pg_trgm` extensions. The `bundled-db` profile provides one. You can also use an
existing server; installing `vector` needs a superuser once.

## AI (optional)

Everything works without AI. For semantic search you need an embedding model, and
for natural-language search, Ask mode and routing suggestions you need a language
model. Both can be local or a cloud API. See [AI providers](ai.md).
