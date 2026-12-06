"""The ``ailabox`` command-line tool."""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import sys
from pathlib import Path
from typing import Annotated, Any

import typer

from ailabox import __version__
from ailabox.config import Settings, get_settings

app = typer.Typer(
    help="Ailabox: self-hosted mail with smart search, views and routing.",
    no_args_is_help=True,
    add_completion=False,
)


def _logging(level: str) -> None:
    logging.basicConfig(
        level=level.upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
    )
    # Every JMAP poll is an HTTP request; only log them when debugging.
    logging.getLogger("httpx").setLevel(logging.DEBUG if level == "debug" else logging.WARNING)


@app.command()
def version() -> None:
    """Print the version."""
    typer.echo(__version__)


@app.command()
def serve(
    reload: Annotated[bool, typer.Option(help="Reload on code changes (development).")] = False,
) -> None:
    """Run the API server."""
    import uvicorn

    settings = get_settings()
    _logging(settings.server.log_level)
    uvicorn.run(
        "ailabox.app:create_app",
        factory=True,
        host=settings.server.host,
        port=settings.server.port,
        reload=reload,
        proxy_headers=True,
        forwarded_allow_ips=",".join(settings.server.trusted_proxies),
        log_level=settings.server.log_level,
    )


@app.command()
def worker() -> None:
    """Run the sync worker (keeps the mail index current)."""
    from ailabox.sync.worker import run_worker

    settings = get_settings()
    _logging(settings.server.log_level)
    run_worker(settings)


@app.command()
def migrate() -> None:
    """Apply database migrations."""
    from ailabox.db.migrate import upgrade

    settings = get_settings()
    _logging("info")
    upgrade(settings.database.url.get_secret_value())
    typer.echo("Database is up to date.")


async def _with_db(fn: Any) -> Any:
    from ailabox.db import engine as db_engine

    db_engine.init_engine(get_settings())
    try:
        async with db_engine.session_factory()() as db:
            return await fn(db)
    finally:
        await db_engine.dispose_engine()


@app.command("ai-check")
def ai_check(
    long: Annotated[
        bool, typer.Option("--long", help="Also time an Ask-sized prompt (~6k tokens).")
    ] = False,
) -> None:
    """Check the configured embedding and language models, and time them."""
    from ailabox.ai.checks import run_checks

    ok = asyncio.run(run_checks(get_settings(), long=long, echo=typer.echo))
    raise typer.Exit(0 if ok else 1)


@app.command()
def reindex(
    embeddings_only: Annotated[
        bool, typer.Option(help="Keep the text index; only redo embeddings.")
    ] = False,
) -> None:
    """Rebuild the search index in the background (e.g. after changing search.language).

    Marks every message for indexing again; the worker works through them newest first.
    Search keeps working meanwhile, with partial results for mail not yet redone.
    """
    from sqlalchemy import update

    from ailabox.db.models import Message

    async def run(db: Any) -> int:
        values: dict[str, Any] = {"embedded_model": None}
        if not embeddings_only:
            values["text_indexed_at"] = None
        result = await db.execute(update(Message).values(**values))
        await db.commit()
        return int(result.rowcount or 0)

    count = asyncio.run(_with_db(run))
    typer.echo(f"Marked {count} messages for reindexing. The worker will pick them up.")


@app.command("import-file")
def import_file(
    path: Annotated[Path, typer.Argument(help="An mbox file, or a Maildir directory.")],
    into: Annotated[
        str | None,
        typer.Option(
            help="For an mbox: the folder or label to put its mail in (default: the file's "
            "name, so Sent.mbox goes to Sent)."
        ),
    ] = None,
    address: Annotated[
        str | None,
        typer.Option(help="The linked mailbox to import into, if there's more than one."),
    ] = None,
) -> None:
    """Import mail from an mbox file or a Maildir into a linked mailbox.

    Run it where Ailabox can read the file (for Docker, mount it into the api container).
    Nothing is stored twice: running it again only adds what's new.
    """
    from sqlalchemy import select

    from ailabox.db import engine as db_engine
    from ailabox.db.models import Account, ImportJob
    from ailabox.importer.engine import run_job, totals
    from ailabox.stalwart import client_for

    settings = get_settings()
    kind = "maildir" if path.is_dir() else "mbox"
    shown: dict[str, int] = {}

    def progress(folder: str, done: int, total: int) -> None:
        step = max(total // 10, 1)
        if done == total or done // step != shown.get(folder, -1):
            shown[folder] = done // step
            typer.echo(f"  {folder}: {done:,} of {total:,}")

    async def run() -> int:
        db_engine.init_engine(settings)
        jmap = client_for(settings)
        try:
            sessions = db_engine.session_factory()
            async with sessions() as db:
                query = select(Account).where(Account.jmap_account_id.is_not(None))
                if address:
                    query = query.where(Account.email_address == address.strip().lower())
                accounts = list(await db.scalars(query))
                if len(accounts) != 1:
                    typer.echo(
                        "No linked mailbox found."
                        if not accounts
                        else "More than one mailbox is linked; choose one with --address.",
                        err=True,
                    )
                    return 1
                job = ImportJob(
                    account_id=accounts[0].id,
                    name=f"{kind} {path.name}",
                    kind=kind,
                    source={"path": str(path.resolve()), **({"into": into} if into else {})},
                    status="running",
                    cancel_requested=False,
                    problems=[],
                )
                db.add(job)
                await db.commit()
                job_id = job.id
            typer.echo(f"Importing {path} into {accounts[0].email_address}...")
            final = await run_job(jmap, sessions, settings, job_id, progress=progress)
            async with sessions() as db:
                t = await totals(db, job_id)
                job_row = await db.get(ImportJob, job_id)
                error = job_row.error if job_row else None
            typer.echo(
                f"{final}: {t['imported']:,} stored, {t['linked']:,} already there (labelled), "
                f"{t['skipped']:,} skipped, {t['failed']:,} failed."
            )
            if error:
                typer.echo(error, err=True)
            return 0 if final == "done" else 1
        finally:
            await jmap.aclose()
            await db_engine.dispose_engine()

    raise typer.Exit(asyncio.run(run()))


@app.command("enable-dav")
def enable_dav() -> None:
    """Let phone and desktop apps sync contacts and calendars (CardDAV and CalDAV).

    Adds the Stalwart listener that the web proxy forwards /dav to. Restart Stalwart
    afterwards so it opens it.
    """
    from ailabox.stalwart import client_for, ensure_dav_listener

    async def run() -> bool:
        async with client_for(get_settings()) as jmap:
            return await ensure_dav_listener(jmap)

    if asyncio.run(run()):
        typer.echo("Added. Restart Stalwart to open it: docker compose restart stalwart")
    else:
        typer.echo("Already set up.")


@app.command("setup-token")
def setup_token() -> None:
    """Issue a new setup token for the web setup wizard (only while setup is pending)."""
    from ailabox.setup_state import issue_setup_token

    settings = get_settings()

    async def run(db: Any) -> str | None:
        return await issue_setup_token(db, settings)

    token = asyncio.run(_with_db(run))
    if token:
        typer.echo(token)
    elif settings.security.setup_token.get_secret_value():
        typer.echo("The setup token is set in configuration (security.setup_token).")
    else:
        typer.echo("Setup is already complete.")


@app.command("create-admin")
def create_admin_cmd(
    username: Annotated[str, typer.Option(prompt=True)],
    password: Annotated[str, typer.Option(prompt=True, hide_input=True, confirmation_prompt=True)],
) -> None:
    """Create the first administrator without the web wizard."""
    from ailabox.auth.crypto import validate_password_strength
    from ailabox.setup_state import create_admin, needs_setup

    if problem := validate_password_strength(password):
        typer.echo(problem, err=True)
        raise typer.Exit(1)

    async def run(db: Any) -> bool:
        if not await needs_setup(db):
            return False
        await create_admin(db, username, password)
        await db.commit()
        return True

    if asyncio.run(_with_db(run)):
        typer.echo(f"Created administrator {username}.")
    else:
        typer.echo("An administrator already exists.", err=True)
        raise typer.Exit(1)


@app.command("risk-report")
def risk_report(
    examples: Annotated[int, typer.Option(help="False alarms to show, at random.")] = 10,
) -> None:
    """How the scam checks score your own mail: junk against mail you kept. Read-only."""
    from sqlalchemy import select

    from ailabox.db.models import Account
    from ailabox.risk.report import report

    async def run(db: Any) -> None:
        for account in await db.scalars(select(Account)):
            typer.echo(f"== {account.email_address or account.id}")
            await report(db, account.id, typer.echo, examples)

    asyncio.run(_with_db(run))


@app.command("day-report")
def day_report(
    day: Annotated[
        str, typer.Option(help="The day, YYYY-MM-DD. Default: today, in each account's zone.")
    ] = "",
    tz: Annotated[str, typer.Option(help="Time zone. Default: the one Today last used.")] = "",
) -> None:
    """One day's Day View records, as a card would group them, and its count. Read-only."""
    from datetime import date as date_type
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from sqlalchemy import select

    from ailabox.ai.records import report
    from ailabox.db.models import Account, Brief

    async def run(db: Any) -> None:
        for account in await db.scalars(select(Account).where(Account.jmap_account_id.isnot(None))):
            zone = tz or await db.scalar(
                select(Brief.tz).where(Brief.account_id == account.id)
                .order_by(Brief.day.desc()).limit(1)
            ) or "UTC"  # fmt: skip
            when = date_type.fromisoformat(day) if day else datetime.now(ZoneInfo(zone)).date()
            typer.echo(f"== {account.email_address or account.id}")
            await report(db, account.id, when, zone, typer.echo)

    asyncio.run(_with_db(run))


@app.command("day-backfill")
def day_backfill(
    days: Annotated[int, typer.Option(help="How far back, in days.")] = 30,
    everything: Annotated[
        bool, typer.Option("--all", help="Redo every record, not only older ones.")
    ] = False,
) -> None:
    """Queue Day View records to be made again: by default for mail with none, or with one
    made by older questions. The worker does them after new mail, newest first."""
    from ailabox.ai.records import queue

    async def run(db: Any) -> None:
        n = await queue(db, days, everything)
        await db.commit()
        typer.echo(f"{n} messages queued")

    asyncio.run(_with_db(run))


@app.command()
def openapi(
    output: Annotated[
        Path | None, typer.Option(help="Write to this file instead of stdout.")
    ] = None,
) -> None:
    """Print the OpenAPI schema (used to generate the web client)."""
    from ailabox.app import create_app

    schema = create_app(Settings()).openapi()
    text = json.dumps(schema, indent=2) + "\n"
    if output:
        output.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)


@app.command("config-docs")
def config_docs(
    output: Annotated[
        Path | None, typer.Option(help="Write to this file instead of stdout.")
    ] = None,
) -> None:
    """Generate the configuration reference (Markdown) from the settings model."""
    from ailabox.configdocs import render

    text = render()
    if output:
        output.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)


@app.command()
def setup(
    output_dir: Annotated[
        Path, typer.Option(help="Where to write .env, ailabox.toml and stalwart/config.toml.")
    ] = Path("."),
    force: Annotated[bool, typer.Option(help="Overwrite existing files.")] = False,
) -> None:
    """Interactive first-time configuration.

    Asks a few questions and writes ``.env``, ``ailabox.toml`` and the Stalwart config,
    then checks the database and prints the DNS records to create.
    """
    from ailabox.installer import run_setup

    run_setup(output_dir, force=force)


def generate_secret() -> str:
    return secrets.token_urlsafe(32)


if __name__ == "__main__":
    app()
