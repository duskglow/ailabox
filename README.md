# Ailabox

Self-hosted mail that helps you deal with your mail, not just store it. Ailabox runs on
the [Stalwart](https://stalw.art) mail server, so IMAP, SMTP and JMAP clients keep
working, and adds a web app with search that understands what you mean, a daily
briefing, scam checks, and tools for clearing a large mailbox. AI is optional, and
can run entirely on your own hardware.

> [!WARNING]
> **Alpha.** Ailabox works, but it's new: expect bugs and rough edges, and don't rely
> on it for important mail yet. Keep your current provider running, and keep backups.
> Please [report problems](https://github.com/duskglow/ailabox/issues).

## What it does

- **Today**: a short written summary of the day's mail, what needs a reply or an
  action, subscriptions and junk, with every sentence linking to its messages.
- **Search** by words and by meaning, in plain language ("invoices from the plumber
  last spring"), plus **Ask**, which answers questions from your mail.
- **Scam checks** on every message (deceptive links, look-alike domains, failed sender
  authentication, borrowed names, dangerous attachments), with warnings that say why.
- **Cleaning up a big mailbox**: **Senders** (decide once per sender, for thousands of
  messages at a time) and **Sort** (label suggestions for mail you already have).
- **Rules, saved views and labels**, and label suggestions that learn from how you
  file mail.
- **Translation** of mail in languages you don't read, on your own server.
- **Import** from Proton (through Bridge), Gmail or any IMAP server, and mbox files.
- Unlimited **domains and aliases**, an outgoing **relay** for home servers,
  **certificates** from Let's Encrypt, **OpenPGP and S/MIME**, **contacts and
  calendar**, snooze, send later and undo send, an installable phone app, and a
  documented **REST API**.

## Quick start

```bash
git clone https://github.com/duskglow/ailabox.git
cd ailabox/deploy
docker run --rm -it --user "$(id -u):$(id -g)" -v "$PWD:/deploy" -w /deploy \
  ghcr.io/duskglow/ailabox-api setup
docker compose up -d
```

Then open the web host you chose and follow the setup screen. The full guide is in
[docs/install.md](docs/install.md).

## Repository

| Path | What |
|---|---|
| [`backend/`](backend/) | Python API server and `ailabox` CLI (FastAPI, SQLAlchemy, Alembic) |
| [`web/`](web/) | Web app (React, TypeScript, Vite) |
| [`deploy/`](deploy/) | Docker Compose stack, Caddy and Stalwart configuration |
| [`docs/`](docs/) | Documentation site (MkDocs) |

## Documentation

- [Requirements](docs/requirements.md) and [Install](docs/install.md)
- [DNS and deliverability](docs/dns.md), and [running at home](docs/home-server.md)
- [Moving from Proton or another provider](docs/migration.md)
- [Today and scam checks](docs/today.md), [Senders](docs/senders.md),
  [Search](docs/search.md), [Translation](docs/translation.md)
- [AI providers](docs/ai.md) and the [configuration reference](docs/configuration.md)
- [Backup, restore and moving](docs/backup.md)
- [API](docs/api.md) and [architecture](docs/architecture.md)

## Contributing and security

See [CONTRIBUTING.md](CONTRIBUTING.md). Contributors sign the
[Contributor License Agreement](CLA.md) once, and follow the
[code of conduct](CODE_OF_CONDUCT.md) and the [AI use policy](AI_POLICY.md). Please
report vulnerabilities privately as described in [SECURITY.md](SECURITY.md).

## Licensing

Ailabox is created and maintained by Russell Miller
([@duskglow](https://github.com/duskglow)) and is dual-licensed:

- **Open source:** the [GNU Affero General Public License v3.0 or later](LICENSE). You
  may use, modify and self-host Ailabox freely. If you offer a modified version to
  users over a network, you must make your modified source available to them under the
  same license.
- **Commercial:** for uses where the AGPL's terms don't work for you, such as
  proprietary products or hosted services that can't publish their changes, a
  commercial license is available from the copyright holder.

See [NOTICE](NOTICE).
