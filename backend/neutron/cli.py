"""The ``neutron`` command-line tool."""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import sys
from pathlib import Path
from typing import Annotated, Any

import typer

from neutron import __version__
from neutron.config import Settings, get_settings

app = typer.Typer(
    help="Neutron: self-hosted mail with smart search, views and routing.",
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
        "neutron.app:create_app",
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
    from neutron.sync.worker import run_worker

    settings = get_settings()
    _logging(settings.server.log_level)
    run_worker(settings)


@app.command()
def migrate() -> None:
    """Apply database migrations."""
    from neutron.db.migrate import upgrade

    settings = get_settings()
    _logging("info")
    upgrade(settings.database.url.get_secret_value())
    typer.echo("Database is up to date.")


async def _with_db(fn: Any) -> Any:
    from neutron.db import engine as db_engine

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
    from neutron.ai.checks import run_checks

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

    from neutron.db.models import Message

    async def run(db: Any) -> int:
        values: dict[str, Any] = {"embedded_model": None}
        if not embeddings_only:
            values["text_indexed_at"] = None
        result = await db.execute(update(Message).values(**values))
        await db.commit()
        return int(result.rowcount or 0)

    count = asyncio.run(_with_db(run))
    typer.echo(f"Marked {count} messages for reindexing. The worker will pick them up.")


@app.command("setup-token")
def setup_token() -> None:
    """Issue a new setup token for the web setup wizard (only while setup is pending)."""
    from neutron.setup_state import issue_setup_token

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
    from neutron.auth.crypto import validate_password_strength
    from neutron.setup_state import create_admin, needs_setup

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


@app.command()
def openapi(
    output: Annotated[
        Path | None, typer.Option(help="Write to this file instead of stdout.")
    ] = None,
) -> None:
    """Print the OpenAPI schema (used to generate the web client)."""
    from neutron.app import create_app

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
    from neutron.configdocs import render

    text = render()
    if output:
        output.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)


@app.command()
def setup(
    output_dir: Annotated[
        Path, typer.Option(help="Where to write .env, neutron.toml and stalwart/config.toml.")
    ] = Path("."),
    force: Annotated[bool, typer.Option(help="Overwrite existing files.")] = False,
) -> None:
    """Interactive first-time configuration.

    Asks a few questions and writes ``.env``, ``neutron.toml`` and the Stalwart config,
    then checks the database and prints the DNS records to create.
    """
    from neutron.installer import run_setup

    run_setup(output_dir, force=force)


def generate_secret() -> str:
    return secrets.token_urlsafe(32)


if __name__ == "__main__":
    app()
