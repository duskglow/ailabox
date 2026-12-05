"""Importing mail from another provider over IMAP (Proton Mail Bridge included).

Anyone may import into their own mailbox unless an administrator turned it off
(policy import.own_mail); only administrators may import from addresses on the server's
own network. The worker runs imports one at a time; these endpoints start,
watch, re-run and cancel them. The source password is stored encrypted so an import
can be run again later to pick up new mail (for example during a cutover week), and is
deleted with the import.
"""

from __future__ import annotations

import asyncio
import socket
import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError

from ailabox import keys, policy
from ailabox.auth.sessions import DB, AppSettings, Principal, require_scope
from ailabox.db.models import Account, ImportFolder, ImportJob
from ailabox.importer.engine import SECRET_CONTEXT, totals
from ailabox.importer.folders import plan_folders
from ailabox.importer.sources import ImapSettings, ImapSource, SourceError
from ailabox.mail.proxy import is_public

router = APIRouter(prefix="/imports", tags=["imports"])


async def _may_import(
    principal: Annotated[Principal, Depends(require_scope("mail:write"))], db: DB
) -> Principal:
    """Anyone may import into their own mailbox, unless an administrator turned it off."""
    if not await policy.allowed(
        db, "import.own_mail", is_admin=principal.user.is_admin, account_id=principal.account_id
    ):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, detail="Your administrator has turned off importing mail."
        )
    return principal


ImportPrincipal = Annotated[Principal, Depends(_may_import)]

CHECK_TIMEOUT = 90
SIZE_TIMEOUT = 600  # reading every message's size takes a while on a big mailbox
# Ailabox's own index per message: metadata and search words, the message text, and
# embedding chunks (about 4.5 KB each, one to eight per message).
INDEX_BYTES_LOW = 10 * 1024
INDEX_BYTES_HIGH = 20 * 1024
INDEX_BYTES_NO_EMBEDDINGS = 6 * 1024


class ImapIn(BaseModel):
    host: str = Field(min_length=1, max_length=253)
    port: int = Field(default=993, ge=1, le=65535)
    security: Literal["tls", "starttls", "none"] = Field(
        default="tls",
        description="tls: encrypted from the start (port 993); starttls: upgraded (143, "
        "or 1143 for Proton Mail Bridge); none: unencrypted.",
    )
    verify_tls: bool = Field(
        default=True,
        description="Check the server's certificate. Proton Mail Bridge uses its own, so "
        "turn this off for Bridge.",
    )
    username: str = Field(min_length=1, max_length=320)
    password: str = Field(min_length=1, max_length=1000)


class ImportIn(ImapIn):
    name: str = Field(default="", max_length=200)


class RunIn(BaseModel):
    password: str | None = Field(
        default=None, max_length=1000, description="Replace the stored password."
    )


class FolderPreview(BaseModel):
    name: str
    kind: Literal["role", "label", "all", "skip"]
    target: str
    note: str
    count: int | None


class CheckOut(BaseModel):
    folders: list[FolderPreview]


class SizeOut(BaseModel):
    messages: int
    bytes: int = Field(description="The mail itself, as the source reports its size.")
    exact: bool = Field(
        description="Measured from an All Mail folder (plus Trash and Spam), so each message "
        "counts once. False: every folder added up, so mail in several folders counts "
        "more than once and this is an upper bound."
    )
    folders: list[str] = Field(description="The folders measured.")
    index_low: int = Field(description="Rough size of Ailabox's own index for this mail.")
    index_high: int
    index_now: int | None = Field(description="Ailabox's database today, if it can tell.")


class Totals(BaseModel):
    imported: int = Field(description="Stored as new messages.")
    linked: int = Field(description="Already there (seen in another folder); label added.")
    skipped: int = Field(description="Duplicates within a folder, or deleted at the source.")
    failed: int


class FolderOut(FolderPreview):
    imported: int
    linked: int
    skipped: int
    failed: int
    done: int = Field(description="Messages read from this folder so far.")


class Problem(BaseModel):
    folder: str
    uid: int
    error: str


class ImportOut(BaseModel):
    id: uuid.UUID
    name: str
    kind: str
    source: str = Field(description="Where it imports from, e.g. user@host:993.")
    status: Literal["queued", "running", "done", "failed", "cancelled"]
    error: str | None
    password_stored: bool
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    totals: Totals


class ImportDetail(ImportOut):
    folders: list[FolderOut]
    problems: list[Problem]


async def _source_allowed(body: ImapIn, principal: Principal, db: DB) -> None:
    """Import from servers on the internet, unless allowed the server's own network.

    The server makes the connection, so an address on its own network (a database, an
    admin page, the mail server's management port) would be reachable through it.
    Administrators always may (Proton Mail Bridge on another computer); others only as an
    exception (policy import.local_network).
    """
    if await policy.allowed(
        db, "import.local_network", is_admin=principal.user.is_admin,
        account_id=principal.account_id,
    ):  # fmt: skip
        return
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(
            body.host.strip().strip("[]"), body.port, type=socket.SOCK_STREAM
        )
    except (socket.gaierror, UnicodeError) as e:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, detail=f"Can't find {body.host}."
        ) from e
    if not infos or not all(is_public(str(info[4][0])) for info in infos):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            detail=f"{body.host} is on the server's own network. Importing from there needs "
            "an administrator's permission (for example for Proton Mail Bridge on another "
            "computer).",
        )


def _settings(body: ImapIn) -> ImapSettings:
    return ImapSettings(
        host=body.host.strip(),
        port=body.port,
        security=body.security,
        verify_tls=body.verify_tls,
        username=body.username.strip(),
        password=body.password,
    )


def _source_label(job: ImportJob) -> str:
    s = job.source
    if job.kind == "imap":
        return f"{s.get('username')}@{s.get('host')}:{s.get('port')}"
    return str(s.get("path", ""))


async def _out(db: DB, job: ImportJob) -> ImportOut:
    return ImportOut(
        id=job.id,
        name=job.name,
        kind=job.kind,
        source=_source_label(job),
        status=job.status,
        error=job.error,
        password_stored=bool(job.secret),
        created_at=job.created_at,
        started_at=job.started_at,
        finished_at=job.finished_at,
        totals=Totals(**await totals(db, job.id)),
    )


def _target(principal: Principal, for_account: uuid.UUID | None) -> uuid.UUID:
    """Whose mailbox: your own, or (administrators) someone else's."""
    if for_account is None or for_account == principal.account_id:
        return principal.account_id
    if not principal.user.is_admin:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, detail="Only administrators import for someone else."
        )
    return for_account


FOR_ACCOUNT = Query(
    None, description="Administrators: the account to import into, instead of your own."
)


async def _job(db: DB, principal: ImportPrincipal, job_id: uuid.UUID) -> ImportJob:
    job = await db.get(ImportJob, job_id)
    if job is None or (job.account_id != principal.account_id and not principal.user.is_admin):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="No such import.")
    return job


@router.post("/check", response_model=CheckOut)
async def check_source(body: ImapIn, principal: ImportPrincipal, db: DB) -> CheckOut:
    """Sign in to the source and show where each folder's mail would go. Changes nothing."""
    await _source_allowed(body, principal, db)

    def look() -> CheckOut:
        src = ImapSource(_settings(body))
        try:
            folders = src.folders()
        finally:
            src.close()
        counts = {f.name: f.count for f in folders}
        return CheckOut(
            folders=[
                FolderPreview(
                    name=p.name, kind=p.kind, target=p.target, note=p.note, count=counts.get(p.name)
                )
                for p in plan_folders([(f.name, f.flags, f.delimiter) for f in folders])
            ]
        )

    try:
        return await asyncio.wait_for(asyncio.to_thread(look), CHECK_TIMEOUT)
    except SourceError as e:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(e)) from e
    except TimeoutError as e:
        raise HTTPException(
            status.HTTP_504_GATEWAY_TIMEOUT, detail="The server took too long to answer."
        ) from e


@router.post("", response_model=ImportOut, status_code=status.HTTP_201_CREATED)
async def start_import(
    body: ImportIn,
    principal: ImportPrincipal,
    db: DB,
    settings: AppSettings,
    for_account: uuid.UUID | None = FOR_ACCOUNT,
) -> ImportOut:
    """Start importing. The worker begins within a few seconds."""
    await _source_allowed(body, principal, db)
    account = await db.get(Account, _target(principal, for_account))
    if account is None or not account.jmap_account_id:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Link a mailbox first.")
    await keys.load_secret_key(db, settings)
    s = _settings(body)
    job = ImportJob(
        account_id=account.id,
        name=body.name.strip() or f"{s.username} on {s.host}",
        kind="imap",
        source={
            "host": s.host,
            "port": s.port,
            "security": s.security,
            "verify_tls": s.verify_tls,
            "username": s.username,
        },
        secret=keys.encrypt(body.password, SECRET_CONTEXT),
        status="queued",
        cancel_requested=False,
        problems=[],
    )
    db.add(job)
    await db.commit()
    return await _out(db, job)


@router.get("", response_model=list[ImportOut])
async def list_imports(
    principal: ImportPrincipal, db: DB, for_account: uuid.UUID | None = FOR_ACCOUNT
) -> list[ImportOut]:
    jobs = await db.scalars(
        select(ImportJob)
        .where(ImportJob.account_id == _target(principal, for_account))
        .order_by(ImportJob.created_at.desc())
    )
    return [await _out(db, j) for j in jobs]


@router.get("/{job_id}", response_model=ImportDetail)
async def get_import(job_id: uuid.UUID, principal: ImportPrincipal, db: DB) -> ImportDetail:
    """An import with per-folder progress, to compare with the source's counts."""
    job = await _job(db, principal, job_id)
    folders = await db.scalars(
        select(ImportFolder).where(ImportFolder.job_id == job.id).order_by(ImportFolder.position)
    )
    return ImportDetail(
        **(await _out(db, job)).model_dump(),
        folders=[
            FolderOut(
                name=f.name,
                kind=f.kind,
                target=f.target,
                note="",
                count=f.source_count,
                imported=f.imported,
                linked=f.linked,
                skipped=f.skipped,
                failed=f.failed,
                done=f.imported + f.linked + f.skipped + f.failed,
            )
            for f in folders
        ],
        problems=[Problem(**p) for p in job.problems],
    )


@router.post("/{job_id}/run", response_model=ImportOut)
async def rerun_import(
    job_id: uuid.UUID, body: RunIn, principal: ImportPrincipal, db: DB, settings: AppSettings
) -> ImportOut:
    """Run it again: picks up mail that arrived since, or resumes after a failure."""
    job = await _job(db, principal, job_id)
    if job.status in ("queued", "running"):
        raise HTTPException(status.HTTP_409_CONFLICT, detail="It's already running.")
    if body.password:
        await keys.load_secret_key(db, settings)
        job.secret = keys.encrypt(body.password, SECRET_CONTEXT)
    if job.kind == "imap" and not job.secret:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Enter the password.")
    job.status, job.error, job.cancel_requested = "queued", None, False
    await db.commit()
    return await _out(db, job)


@router.post("/{job_id}/cancel", response_model=ImportOut)
async def cancel_import(job_id: uuid.UUID, principal: ImportPrincipal, db: DB) -> ImportOut:
    """Stop after the current batch. Mail imported so far stays; run it again to continue."""
    job = await _job(db, principal, job_id)
    if job.status == "queued":
        job.status = "cancelled"
    elif job.status == "running":
        job.cancel_requested = True
    await db.commit()
    return await _out(db, job)


@router.delete("/{job_id}", status_code=status.HTTP_204_NO_CONTENT)
async def forget_import(job_id: uuid.UUID, principal: ImportPrincipal, db: DB) -> Response:
    """Forget an import and its stored password. Imported mail stays."""
    job = await _job(db, principal, job_id)
    if job.status in ("queued", "running"):
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Cancel it first.")
    await db.delete(job)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/size", response_model=SizeOut)
async def measure_source(
    body: ImapIn, principal: ImportPrincipal, db: DB, settings: AppSettings
) -> SizeOut:
    """How much mail the source holds, from the sizes it reports. Nothing is downloaded."""
    await _source_allowed(body, principal, db)

    def measure() -> tuple[int, int, bool, list[str]]:
        src = ImapSource(_settings(body))
        try:
            found = src.folders()
            plans = plan_folders([(f.name, f.flags, f.delimiter) for f in found])
            every = [p for p in plans if p.kind == "all"]
            if every:
                # All Mail holds each message once; Trash and Spam usually aren't in it.
                chosen = [every[0].name] + [
                    p.name for p in plans if p.kind == "role" and p.target in ("trash", "junk")
                ]
            else:
                chosen = [p.name for p in plans if p.kind != "skip"]
            messages = total = 0
            for name in chosen:
                n, size = src.folder_size(name)
                messages, total = messages + n, total + size
            return messages, total, bool(every), chosen
        finally:
            src.close()

    try:
        messages, total, exact, chosen = await asyncio.wait_for(
            asyncio.to_thread(measure), SIZE_TIMEOUT
        )
    except SourceError as e:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(e)) from e
    except TimeoutError as e:
        raise HTTPException(
            status.HTTP_504_GATEWAY_TIMEOUT, detail="The server took too long to answer."
        ) from e
    embeddings = settings.ai.embedding_provider != "none"
    low = INDEX_BYTES_LOW if embeddings else INDEX_BYTES_NO_EMBEDDINGS
    high = INDEX_BYTES_HIGH if embeddings else INDEX_BYTES_NO_EMBEDDINGS * 2
    try:
        now = await db.scalar(text("SELECT pg_database_size(current_database())"))
    except SQLAlchemyError:  # only a nicety; some database hosts don't allow it
        now = None
    return SizeOut(
        messages=messages,
        bytes=total,
        exact=exact,
        folders=chosen,
        index_low=messages * low,
        index_high=messages * high,
        index_now=int(now) if now is not None else None,
    )
