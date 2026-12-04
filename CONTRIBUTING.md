# Contributing

Thanks for helping. Mail is full of odd formats, odd servers and odd failures, and every
report from a real setup makes Ailabox better.

## Project status

Ailabox is in early development and not ready for daily use. Until it is, the most
valuable contributions are bug reports with clear steps to reproduce, fixes with tests,
and documentation corrections. Please open an issue to discuss a large feature before
building it. The roadmap is in [docs/architecture.md](https://github.com/duskglow/ailabox/blob/main/docs/architecture.md).

## Contributor License Agreement

Ailabox is available under the AGPL and under commercial licenses. So that both stay
possible, every contributor signs the [Contributor License Agreement](https://github.com/duskglow/ailabox/blob/main/CLA.md) once.
You keep your copyright. The CLA bot asks you to sign by commenting on your first pull
request, and it can't be merged until you do.

## Conduct

Be professional, keep discussions technical, and keep politics out of the project
entirely. See [CODE_OF_CONDUCT.md](https://github.com/duskglow/ailabox/blob/main/CODE_OF_CONDUCT.md).

## Using AI tools

AI-assisted contributions are welcome. You remain responsible for everything you
submit: test it, review it, and keep commit messages factual. See
[AI_POLICY.md](https://github.com/duskglow/ailabox/blob/main/AI_POLICY.md).

## Setup

You need Python 3.12+, Node 22+ and a PostgreSQL 16+ database with pgvector, for the
database tests. Tesseract (`apt install tesseract-ocr`) is optional: without it, the
tests of reading text in pictures are skipped.

```bash
# Backend
cd backend
python -m venv .venv && .venv/bin/pip install -e ".[dev]"
export AILABOX_TEST_DATABASE_URL=postgresql+asyncpg://ailabox:ailabox@localhost:5432/ailabox_test
.venv/bin/pytest
.venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/mypy ailabox

# Web
cd web
npm install
npm run dev          # proxies /api to http://localhost:8000
npm run lint && npm run build
```

Quick PostgreSQL for development:

```bash
docker run -d --name ailabox-pg -p 5432:5432 \
  -e POSTGRES_USER=ailabox -e POSTGRES_PASSWORD=ailabox -e POSTGRES_DB=ailabox_test \
  pgvector/pgvector:0.8.7-pg17-trixie
```

The database tests drop everything the test role owns, so never point
`AILABOX_TEST_DATABASE_URL` at a database you care about.

## Ground rules

* **Stalwart owns the mail.** Changes to mail (labels, flags, moves, sending) go through
  JMAP to Stalwart, never only to Ailabox's database. Ailabox's database is an index and
  settings, and must be rebuildable from Stalwart.
* **Never lose or leak mail.** A failure must leave mail where it was. Logs and error
  messages never include message bodies, passwords or tokens.
* **Treat every message as hostile.** HTML is sanitised and rendered in a sandbox,
  remote content is blocked by default, and parsers must cope with malformed input
  without crashing.
* **No silent cloud calls.** AI features use only providers the user has turned on, for
  the features they turned them on for.
* **The API is the product.** The web app uses only the documented `/api/v1` API, with
  no private endpoints. Every endpoint has request and response models.
* **Multi-account from the start.** Every table holding user data has an `account_id`,
  and every query filters on it.
* **Compatible upgrades.** Schema changes come with an Alembic migration that upgrades
  existing installations. Configuration options keep working, or fail at startup with a
  clear message.
* **Test fixtures are invented.** Never commit real messages or addresses, even
  redacted. Use `example.com`, `example.net` and `example.org`.
* **License-compatible code only.** Third-party code must be under a license compatible
  with both the AGPL and Ailabox's commercial licensing (MIT, BSD, Apache-2.0 and
  similar). No GPL or AGPL code from other projects.

## Before opening a pull request

* The checks above pass.
* New behaviour has tests, and bugs get a regression test.
* If you changed the API, run `npm run gen:api` in `web/` and commit the generated files.
* If you changed settings, run `ailabox config-docs --output ../docs/configuration.md`.
* Add a line to `CHANGELOG.md` under **Unreleased**.

## Reporting a problem

Please include:
* the Ailabox and Stalwart versions, and how you installed them;
* what you did, what you expected, and what happened;
* `docker compose logs api --tail 200` around the problem;
* for mail that rendered or parsed wrongly, a minimal *invented* message that shows
  the same problem, not the real one.

Never post real messages, passwords, API tokens or private keys publicly. Report security
problems privately as described in [SECURITY.md](https://github.com/duskglow/ailabox/blob/main/SECURITY.md).
