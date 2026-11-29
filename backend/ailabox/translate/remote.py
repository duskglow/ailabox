"""A LibreTranslate server, e.g. its CUDA build on a machine with a GPU."""

from __future__ import annotations

from typing import Any

import httpx

from ailabox.translate.base import MAX_CHARS, TranslateError

TIMEOUT = 120.0
# Codes LibreTranslate spells differently from the language detector.
CODES = {"zh": "zh-Hans"}


class RemoteTranslator:
    engine = "remote"

    def __init__(
        self,
        url: str,
        api_key: str = "",
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.url = url.rstrip("/")
        self.api_key = api_key
        self.transport = transport

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=TIMEOUT, transport=self.transport)

    async def translate(self, text: str, source: str, target: str) -> str:
        body: dict[str, Any] = {
            "q": text[:MAX_CHARS], "source": CODES.get(source, source),
            "target": CODES.get(target, target), "format": "text",
        }  # fmt: skip
        if self.api_key:
            body["api_key"] = self.api_key
        try:
            async with self._client() as c:
                r = await c.post(f"{self.url}/translate", json=body)
        except httpx.HTTPError as e:
            raise TranslateError(f"Couldn't reach the translation server: {e}", True) from e
        if r.status_code >= 500 or r.status_code == 429:
            raise TranslateError(f"The translation server answered {r.status_code}.", True)
        try:
            data = r.json()
        except ValueError:
            data = {}
        if r.status_code != 200:
            detail = data.get("error") if isinstance(data, dict) else None
            raise TranslateError(f"The translation server said: {detail or r.status_code}")
        translated = data.get("translatedText") if isinstance(data, dict) else None
        if not isinstance(translated, str):
            raise TranslateError("The translation server's answer wasn't understood.")
        return translated

    async def languages(self) -> set[str]:
        try:
            async with self._client() as c:
                r = await c.get(f"{self.url}/languages")
                r.raise_for_status()
                data = r.json()
        except (httpx.HTTPError, ValueError) as e:
            raise TranslateError(f"Couldn't reach the translation server: {e}", True) from e
        return {str(x.get("code")) for x in data if isinstance(x, dict) and x.get("code")}
