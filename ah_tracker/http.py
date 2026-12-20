"""Shared HTTP client and bounded request concurrency."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any

import httpx

from . import config

log = logging.getLogger(__name__)


@dataclass(slots=True)
class Response:
    """Uniform result shape. Never raises -- inspect `ok` / `error`."""
    status: int
    body: Any | None
    text: str
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.status == 200 and self.body is not None


class HttpClient:
    """Owns a single connection pool for the process lifetime."""
    def __init__(self, concurrency: int = 16) -> None:
        self._client: httpx.AsyncClient | None = None
        self._sem = asyncio.Semaphore(concurrency)

    async def start(self) -> None:
        self._client = httpx.AsyncClient(
            timeout=config.HTTP_TIMEOUT,
            headers={
                "User-Agent": config.USER_AGENT,
                "Accept": "application/json",
            },
            follow_redirects=True,
            limits=httpx.Limits(max_connections=32, max_keepalive_connections=16),
        )

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def get_json(self, url: str) -> Response:
        return await self._request("GET", url)

    async def post_json(self, url: str, payload: Any) -> Response:
        return await self._request("POST", url, json=payload)

    async def _request(self, method: str, url: str, **kw: Any) -> Response:
        if self._client is None:
            raise RuntimeError("HttpClient.start() was never awaited")
        async with self._sem:
            try:
                r = await self._client.request(method, url, **kw)
            except httpx.HTTPError as exc:
                return Response(status=0, body=None, text="", error=str(exc))

        text = r.text[:2000]
        try:
            return Response(status=r.status_code, body=r.json(), text=text)
        except ValueError as exc:
            # Coflnet sometimes serves HTML error pages with a 200.
            return Response(status=r.status_code, body=None, text=text, error=str(exc))


async def gather_limited(coros, limit: int):
    """Limit concurrent requests while preserving result order."""
    sem = asyncio.Semaphore(limit)

    async def _run(c):
        async with sem:
            return await c

    return await asyncio.gather(*(_run(c) for c in coros))
