"""Fetch component prices and cache Coflnet quotes by item tag."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any, Literal

from . import config
from .http import HttpClient, gather_limited

log = logging.getLogger(__name__)

Source = Literal["baz", "cofl", None]


@dataclass(slots=True)
class PriceHit:
    price: float
    source: Source


@dataclass(slots=True)
class ItemQuote:
    """Normalised per-item quote from Coflnet, whatever shape it arrived in."""
    lbin: int
    median: int
    volume: int


class PriceBook:
    """Bulk component prices from Bazaar + the Coflnet NEU dump."""
    def __init__(self, http: HttpClient) -> None:
        self._http = http
        self.bazaar: dict[str, Any] = {}
        self.neu: dict[str, float] = {}
        self.neu_fetched_at: float = 0.0
        self.bazaar_fetched_at: float = 0.0

    async def refresh_bazaar(self) -> None:
        r = await self._http.get_json(config.HYPIXEL_BAZAAR)
        if not r.ok or not r.body.get("success"):
            log.warning("Bazaar refresh failed (HTTP %s)", r.status)
            return
        self.bazaar = r.body.get("products", {})
        self.bazaar_fetched_at = time.time()
        log.debug("Bazaar: %d products", len(self.bazaar))

    async def refresh_neu(self) -> None:
        t0 = time.perf_counter()
        r = await self._http.get_json(config.COFL_BASE + config.COFL_NEU_PATH)
        if not r.ok or not isinstance(r.body, dict):
            log.warning("NEU refresh failed (HTTP %s): %s", r.status, r.text[:200])
            return
        self.neu = r.body
        self.neu_fetched_at = time.time()
        log.debug(
            "NEU: %d items in %.1fs", len(self.neu), time.perf_counter() - t0
        )

    def get(self, item_id: str | None) -> PriceHit:
        """Use the bid on wide spreads and fall back to NEU for one-sided books."""
        if not item_id:
            return PriceHit(0.0, None)

        product = self.bazaar.get(item_id)
        if product:
            quick = product.get("quick_status") or {}
            buy = quick.get("buyPrice") or 0
            sell = quick.get("sellPrice") or 0
            if buy > 0 and sell > 0:
                if buy <= sell * config.BAZAAR_MAX_SPREAD:
                    return PriceHit(float(buy), "baz")
                return PriceHit(float(sell), "baz")

        neu = self.neu.get(item_id)
        if neu and neu > 0:
            return PriceHit(float(neu), "cofl")

        return PriceHit(0.0, None)

    def base_price(self, item_id: str | None, stars: int = 0) -> float:
        """Prefer the starred NEU variant before the general price lookup."""
        if not item_id:
            return 0.0
        if stars > 0:
            starred = self.neu.get(f"{item_id};{stars}")
            if starred and starred > 0:
                return float(starred)
        return self.get(item_id).price


def normalise_cofl_item(data: Any) -> ItemQuote | None:
    """Read current quotes, historical aggregates or arrays of price records."""
    if not data:
        return None

    if isinstance(data, list):
        prices = []
        for entry in data:
            if isinstance(entry, dict):
                entry = entry.get("price") or entry.get("sell") or entry.get("min")
            if isinstance(entry, (int, float)) and entry > 0:
                prices.append(entry)
        prices.sort()
        if not prices:
            return None
        return ItemQuote(
            lbin=int(prices[0]),
            median=int(prices[len(prices) // 2]),
            volume=len(prices),
        )

    if not isinstance(data, dict):
        return None

    if "prices" in data and isinstance(data["prices"], list):
        return normalise_cofl_item(data["prices"])

    if "sell" in data or "available" in data:
        available = data.get("available")
        if available is not None and available < 1:
            return None
        sell = data.get("sell") or 0
        buy = data.get("buy") or 0
        price = sell if sell > 0 else buy
        if price <= 0:
            return None
        return ItemQuote(
            lbin=round(price),
            median=round(buy or price),
            volume=max(0, available or 1),
        )

    if "min" in data or "median" in data:
        low = data.get("min") or data.get("mode") or data.get("mean") or 0
        median = data.get("median") or data.get("mean") or data.get("mode") or 0
        if not low and median:
            low = median
        if low <= 0:
            return None
        return ItemQuote(
            lbin=round(low),
            median=round(median),
            volume=data.get("volume") or data.get("count") or 0,
        )

    return None


class CoflItemPricer:
    """Per-item live quotes, with a TTL cache keyed on the requested tag."""
    def __init__(self, http: HttpClient) -> None:
        self._http = http
        self._cache: dict[str, tuple[float, ItemQuote | None]] = {}

    @property
    def cache_size(self) -> int:
        return len(self._cache)

    def sweep(self) -> int:
        """Evict entries well past their TTL. Returns count evicted."""
        cutoff = time.time() - config.COFL_ITEM_CACHE_TTL * 2
        stale = [k for k, (ts, _) in self._cache.items() if ts < cutoff]
        for k in stale:
            del self._cache[k]
        return len(stale)

    @staticmethod
    def _variants(tag: str) -> list[str]:
        """Paths to try for one tag, most specific first."""
        base_id = tag.split(";", 1)[0] if ";" in tag else None
        paths = [f"{config.COFL_ITEM_PATH}/{tag}/current"]
        if base_id:
            paths.append(f"{config.COFL_ITEM_PATH}/{base_id}/current")
            paths.append(f"{config.COFL_ITEM_PATH}/{base_id}")
        else:
            paths.append(f"{config.COFL_ITEM_PATH}/{tag}")
        return paths

    async def quote(self, tag: str) -> ItemQuote | None:
        cached = self._cache.get(tag)
        if cached and (time.time() - cached[0]) < config.COFL_ITEM_CACHE_TTL:
            return cached[1]

        for path in self._variants(tag):
            r = await self._http.get_json(config.COFL_BASE + path)
            if r.error and r.status != 0:
                log.debug("Cofl non-JSON at %s (HTTP %s)", path, r.status)
                continue
            if r.ok:
                quote = normalise_cofl_item(r.body)
                if quote and quote.lbin > 0:
                    self._cache[tag] = (time.time(), quote)
                    return quote
            # None here means "no listings" -- fall through to next variant.

        self._cache[tag] = (time.time(), None)
        return None

    async def quote_many(self, tags: list[str]) -> dict[str, ItemQuote | None]:
        """Resolve many tags with bounded concurrency."""
        unique = list(dict.fromkeys(t for t in tags if t))
        results = await gather_limited(
            [self.quote(t) for t in unique], config.COFL_ITEM_CONCURRENCY
        )
        return dict(zip(unique, results))
