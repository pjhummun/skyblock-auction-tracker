"""Serve the local dashboard and refresh auction data in the background."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Query
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from . import config
from .deals import Auction, Deal, DealEngine
from .history import PriceHistory
from .http import HttpClient
from .keys import price_key
from .names import NameResolver
from .nbt_parse import clean_name
from .prices import CoflItemPricer, PriceBook
from .scanner import AuctionScanner
from .upgrades import UpgradeValuer

logging.basicConfig(
    level=logging.WARNING,
    format="%(asctime)s %(levelname)-5s [%(name)s] %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("ah_tracker")

STATIC_DIR = Path(__file__).resolve().parent / "static"


class State:
    """Everything the app owns. One instance, created on startup."""
    def __init__(self) -> None:
        self.http = HttpClient()
        self.prices = PriceBook(self.http)
        self.history = PriceHistory()
        self.valuer = UpgradeValuer(self.prices)
        self.pricer = CoflItemPricer(self.http)
        self.engine = DealEngine(self.prices, self.history, self.valuer, self.pricer)
        self.scanner = AuctionScanner(self.http)
        self.names = NameResolver(self.http)

        self.deals: list[Deal] = []
        self.last_scan: float = 0.0
        self.last_bin_count: int = 0
        self.enriched_count: int = 0
        self.scanning: bool = False
        self._scan_lock = asyncio.Lock()

    def _save_asks(self, auctions: list[Auction], timestamp_ms: int) -> None:
        for auction in auctions:
            key = price_key(auction.item_name, auction.tier, auction.parsed)
            metadata = {
                "name": clean_name(auction.item_name),
                "tier": auction.tier,
                "cat": auction.category,
            }
            self.history.record(key, auction.starting_bid, metadata, timestamp_ms)
        self.history.prune()
        self.history.save()

    async def run_scan(self, enrich_limit: int = config.DEFAULT_ENRICH_LIMIT) -> None:
        """Skip overlapping scan requests."""
        if self._scan_lock.locked():
            log.debug("Scan already running -- skipping")
            return

        async with self._scan_lock:
            self.scanning = True
            t0 = time.perf_counter()
            try:
                auctions = await self.scanner.scan()
                self.last_bin_count = len(auctions)

                now_ms = int(time.time() * 1000)
                # Keep the current asks out of their own historical benchmark.
                self.history.prune()
                deals = self.engine.build(auctions)
                self._save_asks(auctions, now_ms)

                deals, enriched = await self.engine.enrich(deals, enrich_limit)
                self.deals = deals
                self.enriched_count = enriched
                self.last_scan = time.time()
                log.debug(
                    "Scan complete in %.1fs | %d deals, %d Coflnet quotes",
                    time.perf_counter() - t0,
                    len(deals),
                    enriched,
                )
            except Exception as exc:  # noqa: BLE001
                log.exception("Scan failed: %s", exc)
            finally:
                self.scanning = False


state = State()


async def _loop(interval: int, coro_factory, name: str) -> None:
    while True:
        try:
            await coro_factory()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.error("%s loop error: %s", name, exc)
        await asyncio.sleep(interval)


async def _sweep_cache() -> None:
    evicted = state.pricer.sweep()
    if evicted:
        log.debug("Evicted %d stale item-price entries", evicted)


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI):
    await state.http.start()
    state.scanner.start()
    state.history.load()
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)

    await asyncio.gather(state.prices.refresh_bazaar(), state.prices.refresh_neu())

    tasks = [
        asyncio.create_task(_loop(config.POLL_INTERVAL, state.run_scan, "scan")),
        asyncio.create_task(
            _loop(config.COFL_REFRESH_INTERVAL, state.prices.refresh_neu, "neu")
        ),
        asyncio.create_task(
            _loop(config.COFL_REFRESH_INTERVAL, state.prices.refresh_bazaar, "bazaar")
        ),
        asyncio.create_task(
            _loop(config.CACHE_SWEEP_INTERVAL, _sweep_cache, "cache-sweep")
        ),
    ]
    log.debug("Ready on http://%s:%d", config.HOST, config.PORT)
    try:
        yield
    finally:
        for t in tasks:
            t.cancel()
        state.history.save()
        state.scanner.stop()
        await state.http.close()


app = FastAPI(title="Skyblock AH Tracker", lifespan=lifespan)


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/deals")
async def get_deals(
    min_profit: float = Query(10e6, description="Minimum taxed profit"),
    max_spend: float | None = Query(None),
    min_roi: float = Query(0),
    category: str = Query("all"),
    search: str = Query(""),
    sort: str = Query("profit"),
    include_suspicious: bool = Query(False, description="Show deals flagged for manual checks"),
) -> dict[str, Any]:
    """Filter and sort the latest scan."""
    q = search.lower()
    rows = [
        d
        for d in state.deals
        if d.taxed_profit >= min_profit
        and (max_spend is None or d.starting_bid <= max_spend)
        and (min_roi <= 0 or d.roi >= min_roi)
        and (category == "all" or d.item_cat == category)
        and (not q or q in d.clean_name.lower())
        and (include_suspicious or not d.is_suspicious)
    ]

    sorters = {
        "profit": lambda d: -d.taxed_profit,
        "roi": lambda d: -d.roi,
        "price": lambda d: d.starting_bid,
        "pct": lambda d: -d.pct_below,
        "expiry": lambda d: d.end_ms or float("inf"),
        "latest": lambda d: -d.listed_at_ms,
        "name": lambda d: d.clean_name.lower(),
    }
    rows.sort(key=sorters.get(sort, sorters["profit"]))

    return {
        "success": True,
        "deals": [d.to_dict() for d in rows],
        "totalDeals": len(state.deals),
        "flagged": sum(1 for d in state.deals if d.is_suspicious),
        "shown": len(rows),
        "binCount": state.last_bin_count,
        "enriched": state.enriched_count,
        "lastScan": state.last_scan,
        "scanning": state.scanning,
    }


@app.post("/api/scan")
async def trigger_scan(enrich_limit: int = Query(config.DEFAULT_ENRICH_LIMIT)):
    if state.scanning:
        return {"success": False, "error": "Scan already in progress"}
    asyncio.create_task(state.run_scan(enrich_limit))
    return {"success": True, "started": True}


@app.get("/api/status")
async def status() -> dict[str, Any]:
    summary = state.history.summary()
    return {
        "success": True,
        **summary,
        "scanning": state.scanning,
        "deals": len(state.deals),
        "binCount": state.last_bin_count,
        "enriched": state.enriched_count,
        "bazaarItems": len(state.prices.bazaar),
        "neuItems": len(state.prices.neu),
        "neuAgeSeconds": (
            round(time.time() - state.prices.neu_fetched_at)
            if state.prices.neu_fetched_at
            else None
        ),
        "lastScan": state.last_scan,
        "itemCacheSize": state.pricer.cache_size,
    }


@app.get("/api/prices")
async def prices() -> dict[str, Any]:
    return {"success": True, "prices": state.history.all_stats()}


class NamesRequest(BaseModel):
    uuids: list[str]


@app.post("/api/names")
async def resolve_names(req: NamesRequest) -> dict[str, Any]:
    return {"success": True, "names": await state.names.resolve(req.uuids)}


@app.get("/api/cofl/item")
async def cofl_item(tag: str) -> JSONResponse:
    quote = await state.pricer.quote(tag)
    if quote is None:
        return JSONResponse(
            {"success": False, "tag": tag, "error": "No data"}, status_code=404
        )
    return JSONResponse(
        {
            "success": True,
            "tag": tag,
            "data": {"lbin": quote.lbin, "median": quote.median, "volume": quote.volume},
        }
    )


def main() -> None:
    import uvicorn

    uvicorn.run(
        "ah_tracker.server:app", host=config.HOST, port=config.PORT, reload=False, access_log=False
    )


if __name__ == "__main__":
    main()
