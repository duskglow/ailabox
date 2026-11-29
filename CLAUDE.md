# CLAUDE.md

Guidance for Claude (and other AI assistants) working on Ailabox, a self-hosted mail
system. Ailabox is a FastAPI backend, a React web app and the Stalwart mail server. The
[README](README.md) has the repository map, and [docs/architecture.md](docs/architecture.md)
explains the design and roadmap. Contributors follow [CONTRIBUTING.md](CONTRIBUTING.md)
and [AI_POLICY.md](AI_POLICY.md). Both apply to you too.

## Safety first

Ailabox holds people's private mail and sends mail in their name.

- **Never send real mail on your own initiative.** Tests and development use invented
  messages to `example.com` addresses, or a local test server. Sending through a real
  account, or to a real address, needs the user to ask for it.
- **Never delete mail, accounts or databases** on a real server unless the user asks.
  Say what will be lost first.
- **Never put real mail, addresses, passwords, tokens or keys in the repository**, in
  logs, or in commit messages. Fixtures are invented.
- **Don't weaken security to make something work**: CSRF checks, the HTML sandbox,
  remote-image blocking, cookie flags, login throttling. Fix the cause instead.

## How the pieces fit

- Stalwart (1.x) stores the mail. Its `config.json` holds only the database
  connection. Everything else (domains, listeners, ACME, accounts, aliases) is a JMAP
  object in its database, managed with `x:*` methods at `/jmap`. The old REST
  management API and TOML config no longer exist. Check
  [Stalwart's docs](https://stalw.art/docs/) rather than memory, which is often 0.x-era.
- Ailabox's database is a rebuildable index plus settings. Every change to mail goes
  through JMAP.
- Every user-data table has `account_id`; every query filters on it.

## Working on the code

- Backend: `backend/ailabox`. Run `pytest`, `ruff check`, `ruff format --check` and
  `mypy ailabox`. Database tests need `AILABOX_TEST_DATABASE_URL`, and they drop
  everything the test role owns. Stalwart tests need a Stalwart of their own, never one
  with real mail: they create and delete accounts and domains and change outgoing
  routing (see `backend/tests/conftest.py`).
- Web: `web/src`. Run `npm run lint` and `npm run build`. After API changes, run
  `npm run gen:api`.
- Settings: add fields with descriptions in `backend/ailabox/config.py`, then
  regenerate `docs/configuration.md` with `ailabox config-docs`.
- Schema changes need an Alembic migration in `backend/ailabox/db/migrations/versions`.

## Security work

Ailabox was created by, and is maintained by, Russell Miller (GitHub `duskglow`), who is
responsible for its security. Vulnerability reports arrive through GitHub's private
vulnerability reporting (see [SECURITY.md](SECURITY.md)). When fixing one, don't describe
the vulnerability in public commit messages or issues before a release fixes it.
