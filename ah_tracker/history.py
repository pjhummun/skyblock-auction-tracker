"""Store asking prices by item variant. Timestamps are in milliseconds."""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from . import config

log = logging.getLogger(__name__)


@dataclass(slots=True)
class Stats:
    median: int
    p10: int
    p25: int
    count: int
    days_covered: int
    meta: dict[str, Any]

    def to_dict(self) -> dict:
        return {
            "median": self.median,
            "p10": self.p10,
            "p25": self.p25,
            "count": self.count,
            "daysCovered": self.days_covered,
            "meta": self.meta,
        }


class PriceHistory:
    def __init__(self, path: Path = config.HISTORY_FILE) -> None:
        self._path = path
        # key -> {"prices": [{"p": int, "t": ms}], "meta": {...}}
        self._data: dict[str, dict[str, Any]] = {}
        self._dirty = False

    def load(self) -> None:
        if not self._path.exists():
            log.debug("No history file at %s -- starting empty", self._path)
            return
        try:
            self._data = json.loads(self._path.read_text())
            points = sum(len(v.get("prices", [])) for v in self._data.values())
            log.debug("History: %d keys, %d points", len(self._data), points)
        except (OSError, ValueError) as exc:
            log.error("History load failed: %s", exc)
            self._data = {}

    def save(self) -> None:
        if not self._dirty:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            # Write to a temp file then rename, so a crash mid-write cannot
            # leave a truncated JSON file that fails to load on restart.
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._data, separators=(",", ":")))
            tmp.replace(self._path)
            self._dirty = False
        except OSError as exc:
            log.error("History save failed: %s", exc)

    def record(self, key: str, price: float, meta: dict[str, str], now_ms: int) -> None:
        entry = self._data.setdefault(key, {"prices": [], "meta": {}})
        entry["prices"].append({"p": price, "t": now_ms})
        entry["meta"].update(meta)
        self._dirty = True

    def prune(self) -> None:
        """Drop observations older than the retention window, and cap per key."""
        cutoff = (time.time() - config.MAX_HISTORY_AGE) * 1000
        for key in list(self._data):
            entry = self._data[key]
            prices = [p for p in entry.get("prices", []) if p["t"] > cutoff]
            if len(prices) > config.MAX_PRICES_PER_KEY:
                prices = prices[-config.MAX_PRICES_PER_KEY :]
            if not prices:
                del self._data[key]
            else:
                entry["prices"] = prices
        self._dirty = True

    def stats(self, key: str) -> Stats | None:
        entry = self._data.get(key)
        if not entry:
            return None
        prices = entry.get("prices") or []
        if len(prices) < config.MIN_POINTS_FOR_STATS:
            return None

        values = np.fromiter((p["p"] for p in prices), dtype=np.float64)
        times = np.fromiter((p["t"] for p in prices), dtype=np.float64)
        # `lower` returns an actual observed price instead of interpolating
        # between two listings, which would give a price nobody listed at.
        p10, p25, median = np.percentile(values, [10, 25, 50], method="lower")
        days = max(0, round((time.time() * 1000 - times.min()) / 86_400_000))

        return Stats(
            median=int(round(median)),
            p10=int(round(p10)),
            p25=int(round(p25)),
            count=len(values),
            days_covered=days,
            meta=entry.get("meta", {}),
        )

    def all_stats(self) -> dict[str, dict]:
        out = {}
        for key in self._data:
            s = self.stats(key)
            if s:
                out[key] = s.to_dict()
        return out

    def summary(self) -> dict[str, Any]:
        total = sum(len(v.get("prices", [])) for v in self._data.values())
        oldest = min(
            (p["t"] for v in self._data.values() for p in v.get("prices", [])),
            default=time.time() * 1000,
        )
        days = round((time.time() * 1000 - oldest) / 86_400_000) if self._data else 0
        return {"items": len(self._data), "totalPrices": total, "daysCovered": days}
