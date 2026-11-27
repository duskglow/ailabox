"""Async JMAP client (RFC 8620, RFC 8621) for Stalwart.

Neutron talks to Stalwart over its internal HTTP listener with an administrator
credential and acts on a user's data by passing that user's ``accountId``
(Stalwart's impersonation). Stalwart's session object advertises public
``https://<hostname>/...`` URLs; this client keeps only their paths and sends every
request to the configured internal base URL instead.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx

log = logging.getLogger(__name__)

CORE = "urn:ietf:params:jmap:core"
MAIL = "urn:ietf:params:jmap:mail"
SUBMISSION = "urn:ietf:params:jmap:submission"
CONTACTS = "urn:ietf:params:jmap:contacts"  # RFC 9610
CONTACTS_PARSE = "urn:ietf:params:jmap:contacts:parse"
CALENDARS = "urn:ietf:params:jmap:calendars"  # draft-ietf-jmap-calendars
CALENDARS_PARSE = "urn:ietf:params:jmap:calendars:parse"
STALWART = "urn:stalwart:jmap"

Invocation = list[Any]  # [name, arguments, call id]


class JmapError(Exception):
    """A request-level or method-level JMAP error."""

    def __init__(self, error_type: str, description: str = "", method: str = ""):
        self.type = error_type
        self.description = description
        self.method = method
        where = f" in {method}" if method else ""
        super().__init__(f"JMAP {error_type}{where}: {description}".rstrip(": "))


@dataclass
class Session:
    api_path: str
    upload_path: str  # contains {accountId}
    download_path: str  # contains {accountId}, {blobId}, {name}, {type}
    event_source_path: str  # contains {types}, {closeafter}, {ping}
    state: str
    username: str
    capabilities: dict[str, Any]
    primary_accounts: dict[str, str]


def _path(url: str) -> str:
    """Keep the path and query of a session URL, dropping scheme and host."""
    parts = urlsplit(url)
    return parts.path + (f"?{parts.query}" if parts.query else "")


def _fill(template: str, **values: str) -> str:
    for key, value in values.items():
        template = template.replace("{" + key + "}", value)
    return template


class JmapClient:
    def __init__(
        self,
        base_url: str,
        username: str,
        password: str,
        *,
        timeout: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self._http = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            auth=(username, password),
            timeout=timeout,
            transport=transport,
            follow_redirects=True,
        )
        self._session: Session | None = None
        self._session_lock = asyncio.Lock()

    async def aclose(self) -> None:
        await self._http.aclose()

    async def __aenter__(self) -> JmapClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    # --- session -------------------------------------------------------------------

    async def session(self, refresh: bool = False) -> Session:
        async with self._session_lock:
            if self._session is None or refresh:
                r = await self._http.get("/.well-known/jmap")
                r.raise_for_status()
                data = r.json()
                self._session = Session(
                    api_path=_path(data["apiUrl"]),
                    upload_path=_path(data["uploadUrl"]),
                    download_path=_path(data["downloadUrl"]),
                    event_source_path=_path(data["eventSourceUrl"]),
                    state=data.get("state", ""),
                    username=data.get("username", ""),
                    capabilities=data.get("capabilities", {}),
                    primary_accounts=data.get("primaryAccounts", {}),
                )
            return self._session

    # --- method calls --------------------------------------------------------------

    async def request(
        self, calls: Sequence[Invocation], using: Sequence[str] = (CORE, MAIL)
    ) -> list[Invocation]:
        """Send method calls and return the responses. Raises on request-level errors."""
        session = await self.session()
        r = await self._http.post(
            session.api_path, json={"using": list(using), "methodCalls": list(calls)}
        )
        if r.status_code >= 400:
            try:
                problem = r.json()
                raise JmapError(problem.get("type", str(r.status_code)), problem.get("detail", ""))
            except ValueError:
                r.raise_for_status()
        body = r.json()
        if session.state and body.get("sessionState") and body["sessionState"] != session.state:
            self._session = None  # refetch next time
        responses: list[Invocation] = body["methodResponses"]
        return responses

    async def call(
        self, method: str, args: dict[str, Any], using: Sequence[str] = (CORE, MAIL)
    ) -> dict[str, Any]:
        """Make one method call and return its arguments, raising on a method error."""
        (name, result, _), *_ = await self.request([[method, args, "0"]], using)
        if name == "error":
            raise JmapError(result.get("type", "unknown"), result.get("description", ""), method)
        return dict(result)

    # --- blobs ---------------------------------------------------------------------

    async def download(
        self, account_id: str, blob_id: str, name: str = "blob", content_type: str = ""
    ) -> httpx.Response:
        """Download a blob. The caller must close the returned (streaming) response."""
        session = await self.session()
        path = _fill(
            session.download_path,
            accountId=account_id,
            blobId=blob_id,
            name=name,
            type=content_type or "application/octet-stream",
        )
        req = self._http.build_request("GET", path)
        resp = await self._http.send(req, stream=True)
        if resp.status_code >= 400:
            await resp.aclose()
            raise JmapError("blobNotFound" if resp.status_code == 404 else str(resp.status_code))
        return resp

    async def upload(self, account_id: str, data: bytes, content_type: str) -> dict[str, Any]:
        session = await self.session()
        path = _fill(session.upload_path, accountId=account_id)
        r = await self._http.post(path, content=data, headers={"Content-Type": content_type})
        r.raise_for_status()
        result: dict[str, Any] = r.json()
        return result

    # --- push ----------------------------------------------------------------------

    async def events(
        self, types: Sequence[str] = ("Email", "Mailbox"), ping: int = 60
    ) -> AsyncIterator[dict[str, Any]]:
        """Yield StateChange objects from the EventSource push stream until it closes."""
        session = await self.session()
        path = _fill(
            session.event_source_path, types=",".join(types), closeafter="no", ping=str(ping)
        )
        timeout = httpx.Timeout(10.0, read=ping * 2 + 10)
        async with self._http.stream(
            "GET", path, headers={"Accept": "text/event-stream"}, timeout=timeout
        ) as resp:
            resp.raise_for_status()
            event, data = "", list[str]()
            async for line in resp.aiter_lines():
                if line == "":
                    if event in ("state", "") and data:
                        try:
                            yield json.loads("\n".join(data))
                        except ValueError:
                            log.warning("Ignoring malformed push event")
                    event, data = "", list[str]()
                elif line.startswith("event:"):
                    event = line[6:].strip()
                elif line.startswith("data:"):
                    data.append(line[5:].lstrip())
