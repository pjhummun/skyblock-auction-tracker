"""Resolve seller UUIDs to player names."""

from __future__ import annotations

import logging

from . import config
from .http import HttpClient, gather_limited

log = logging.getLogger(__name__)


class NameResolver:
    def __init__(self, http: HttpClient) -> None:
        self._http = http
        self._cache: dict[str, str | None] = {}

    @staticmethod
    def _normalise(uuid: str) -> str:
        return uuid.replace("-", "")

    async def resolve(self, uuids: list[str]) -> dict[str, str | None]:
        wanted = list(dict.fromkeys(self._normalise(u) for u in uuids if u))
        missing = [u for u in wanted if u not in self._cache]

        if missing:
            if not await self._resolve_bulk(missing):
                await self._resolve_individually(missing)

        return {u: self._cache.get(u) for u in wanted}

    async def _resolve_bulk(self, uuids: list[str]) -> bool:
        r = await self._http.post_json(
            config.COFL_BASE + config.COFL_NAMES_PATH, uuids
        )
        if not r.ok or not isinstance(r.body, dict):
            log.debug("Bulk name resolve failed (HTTP %s)", r.status)
            return False
        for uuid, name in r.body.items():
            self._cache[self._normalise(uuid)] = name or None
        return True

    async def _resolve_individually(self, uuids: list[str]) -> None:
        async def one(uuid: str) -> None:
            r = await self._http.get_json(f"{config.MOJANG_PROFILE}/{uuid}")
            self._cache[uuid] = r.body.get("name") if r.ok else None

        # Mojang rate-limits hard; keep this deliberately slow.
        await gather_limited([one(u) for u in uuids], 4)
