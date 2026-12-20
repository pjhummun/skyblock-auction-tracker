"""Fetch pages concurrently and decode each page in a worker process."""

from __future__ import annotations

import asyncio
import logging
import os
import time
from concurrent.futures import ProcessPoolExecutor

from . import config
from .deals import Auction, parse_auction_page
from .http import HttpClient, gather_limited

log = logging.getLogger(__name__)

# Module-level so ProcessPoolExecutor can pickle a reference to it.
def _decode_chunk(raw_auctions: list[dict]) -> list[Auction]:
    return parse_auction_page(raw_auctions, bin_only=True)


class AuctionScanner:
    def __init__(self, http: HttpClient, workers: int | None = None) -> None:
        self._http = http
        self._workers = workers or max(1, (os.cpu_count() or 2) - 1)
        self._pool: ProcessPoolExecutor | None = None

    def start(self) -> None:
        self._pool = ProcessPoolExecutor(max_workers=self._workers)

    def stop(self) -> None:
        if self._pool:
            self._pool.shutdown(wait=False)
            self._pool = None

    async def fetch_page(self, page: int) -> list[dict]:
        r = await self._http.get_json(f"{config.HYPIXEL_AUCTIONS}?page={page}")
        if not r.ok or not r.body.get("success"):
            raise RuntimeError(f"Failed to fetch auction page {page} (HTTP {r.status})")
        return r.body.get("auctions") or []

    async def scan(self, progress=None) -> list[Auction]:
        """Fetch every page, then decode NBT across worker processes."""
        t0 = time.perf_counter()

        first = await self._http.get_json(f"{config.HYPIXEL_AUCTIONS}?page=0")
        if not first.ok or not first.body.get("success"):
            raise RuntimeError(f"Hypixel auctions API failed (HTTP {first.status})")

        total_pages = first.body.get("totalPages", 1)
        pages: list[list[dict]] = [first.body.get("auctions") or []]

        remaining = await gather_limited(
            [self.fetch_page(p) for p in range(1, total_pages)],
            config.AUCTION_PAGE_CONCURRENCY,
        )
        if any(not page for page in remaining):
            raise RuntimeError("Incomplete auction snapshot")
        pages.extend(remaining)
        fetch_secs = time.perf_counter() - t0
        raw_count = sum(len(p) for p in pages)

        if progress:
            progress(total_pages, total_pages, raw_count)

        # Decode off the event loop so the server stays responsive.
        t1 = time.perf_counter()
        loop = asyncio.get_running_loop()
        if self._pool is None:
            decoded = [_decode_chunk(p) for p in pages]
        else:
            decoded = await asyncio.gather(
                *(loop.run_in_executor(self._pool, _decode_chunk, p) for p in pages)
            )

        auctions = [a for chunk in decoded for a in chunk]
        log.debug(
            "Scan: %d pages, %d raw, %d BINs | fetch %.1fs decode %.1fs",
            total_pages,
            raw_count,
            len(auctions),
            fetch_secs,
            time.perf_counter() - t1,
        )
        return auctions
