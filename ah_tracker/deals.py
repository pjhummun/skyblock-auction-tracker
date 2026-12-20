"""Rank buy-it-now listings by estimated resale margin."""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from typing import Any, Iterable

from . import config
from .history import PriceHistory
from .keys import cofl_item_tags, item_category, price_key
from .nbt_parse import ParsedItem, clean_name, parse_item_bytes
from .prices import CoflItemPricer, ItemQuote, PriceBook
from .upgrades import UpgradeValuer, UpgradeValuation, upgrade_summary

log = logging.getLogger(__name__)


@dataclass(slots=True)
class Auction:
    """One BIN listing, with NBT already decoded."""
    uuid: str
    auctioneer: str
    item_name: str
    tier: str
    category: str
    starting_bid: float
    end_ms: int
    parsed: ParsedItem | None
    start_ms: int = 0

    @classmethod
    def from_api(cls, raw: dict, parsed: ParsedItem | None) -> "Auction":
        return cls(
            uuid=raw.get("uuid", ""),
            auctioneer=raw.get("auctioneer", ""),
            item_name=raw.get("item_name", ""),
            tier=raw.get("tier", ""),
            category=raw.get("category", ""),
            starting_bid=float(raw.get("starting_bid", 0)),
            end_ms=int(raw.get("end", 0)),
            parsed=parsed,
            start_ms=int(raw.get("start", 0) or 0),
        )


@dataclass
class Deal:
    uuid: str
    auctioneer: str
    item_name: str
    clean_name: str
    tier: str
    item_cat: str
    upgrade_str: str

    starting_bid: float
    end_ms: int
    listed_at_ms: int

    ref_price: float
    base_ref: float
    upgrade_added: float      # retained upgrade value folded into ref (0 if raw-vs-raw)
    upgrade_actual: float     # full component cost of the upgrades (a ceiling)
    upgrade_breakdown: list[dict]

    savings: float
    taxed_profit: float
    roi: float
    pct_below: float

    source: str
    data_points: int
    days_covered: int

    is_suspicious: bool
    suspicion_reason: str
    double_count_warning: bool

    cofl_tags: list[str] = field(default_factory=list)
    cofl_quote: dict | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "uuid": self.uuid,
            "auctioneer": self.auctioneer,
            "itemName": self.item_name,
            "cleanName": self.clean_name,
            "tier": self.tier,
            "itemCat": self.item_cat,
            "upgradeStr": self.upgrade_str,
            "startingBid": round(self.starting_bid),
            "end": self.end_ms,
            "listedAt": self.listed_at_ms,
            "refPrice": round(self.ref_price),
            "baseRef": round(self.base_ref),
            "upgradeVal": round(self.upgrade_added),
            "upgradeActual": round(self.upgrade_actual),
            "upgradeBreakdown": self.upgrade_breakdown,
            "savings": round(self.savings),
            "taxedProfit": round(self.taxed_profit),
            "roi": round(self.roi),
            "pctBelow": round(self.pct_below, 1),
            "source": self.source,
            "dataPoints": self.data_points,
            "daysCovered": self.days_covered,
            "isSuspicious": self.is_suspicious,
            "suspicionReason": self.suspicion_reason,
            "doubleCountWarning": self.double_count_warning,
            "coflTags": self.cofl_tags,
            "coflNBT": self.cofl_quote,
        }


@dataclass(frozen=True, slots=True)
class ReferencePrice:
    base: float
    source: str
    upgrades: float = 0
    observations: int = 0
    days: int = 0

    @property
    def total(self) -> float:
        return self.base + self.upgrades


def _listed_at(auction: Auction) -> int:
    """Estimate the start time only if the API omits it."""
    if auction.start_ms:
        return auction.start_ms
    if auction.end_ms:
        return auction.end_ms - config.BIN_DURATION * 1000
    return 0


def _net_profit(ask: float, resale: float) -> float:
    # Tax applies to the full resale price.
    return resale - ask - math.ceil(resale * config.AH_TAX)


def _first_quote(tags: list[str], quotes: dict[str, ItemQuote | None]) -> ItemQuote | None:
    for tag in tags:
        quote = quotes.get(tag)
        if quote and quote.lbin > 0:
            return quote
    return None


def build_lbin_map(auctions: Iterable[Auction]) -> dict[str, list[Auction]]:
    """Group the current scan by price key, cheapest first."""
    groups: dict[str, list[Auction]] = {}
    for auction in auctions:
        if not auction.item_name:
            continue
        key = price_key(auction.item_name, auction.tier, auction.parsed)
        groups.setdefault(key, []).append(auction)
    for group in groups.values():
        group.sort(key=lambda auction: auction.starting_bid)
    return groups


def _lowest_other(group: list[Auction], exclude_uuid: str) -> tuple[float, int] | None:
    """Cheapest listing in the group that is not this one."""
    for auction in group:
        if auction.uuid != exclude_uuid:
            return auction.starting_bid, len(group)
    return None


class DealEngine:
    def __init__(
        self,
        prices: PriceBook,
        history: PriceHistory,
        valuer: UpgradeValuer,
        pricer: CoflItemPricer,
    ) -> None:
        self._prices = prices
        self._history = history
        self._valuer = valuer
        self._pricer = pricer

    def build(self, auctions: list[Auction]) -> list[Deal]:
        lbin_map = build_lbin_map(auctions)
        deals: list[Deal] = []
        for auction in auctions:
            deal = self._evaluate(auction, lbin_map)
            if deal is not None:
                deals.append(deal)
        deals.sort(key=lambda d: d.taxed_profit, reverse=True)
        return deals

    def _evaluate(self, auction: Auction, lbin_map: dict[str, list[Auction]]) -> Deal | None:
        if not auction.item_name or auction.starting_bid <= 0:
            return None

        upgrades = self._valuer.value(auction.parsed)
        reference = self._reference_price(auction, lbin_map, upgrades)
        if reference is None:
            return None

        savings = reference.total - auction.starting_bid
        if savings < config.MIN_RAW_SAVINGS:
            return None
        taxed_profit = _net_profit(auction.starting_bid, reference.total)
        if taxed_profit < config.MIN_TAXED_PROFIT:
            return None

        reason = self._upgrade_warning(reference, upgrades)
        double_count = reference.source in ("lbin", "history") and (
            upgrades.total > config.DOUBLE_COUNT_WARN_THRESHOLD
        )

        return Deal(
            uuid=auction.uuid,
            auctioneer=auction.auctioneer,
            item_name=auction.item_name,
            clean_name=clean_name(auction.item_name),
            tier=auction.tier,
            item_cat=item_category(auction.item_name, auction.category, auction.parsed),
            upgrade_str=upgrade_summary(auction.parsed),
            starting_bid=auction.starting_bid,
            end_ms=auction.end_ms,
            listed_at_ms=_listed_at(auction),
            ref_price=reference.total,
            base_ref=reference.base,
            upgrade_added=reference.upgrades,
            upgrade_actual=upgrades.total,
            upgrade_breakdown=[line.to_dict() for line in upgrades.breakdown],
            savings=savings,
            taxed_profit=taxed_profit,
            roi=(taxed_profit / auction.starting_bid) * 100,
            pct_below=(savings / reference.total) * 100,
            source=reference.source,
            data_points=reference.observations,
            days_covered=reference.days,
            is_suspicious=bool(reason),
            suspicion_reason=reason,
            double_count_warning=double_count,
            cofl_tags=cofl_item_tags(auction.item_name, auction.tier, auction.parsed),
        )

    @staticmethod
    def _upgrade_warning(reference: ReferencePrice, upgrades: UpgradeValuation) -> str:
        if reference.base <= 0:
            return ""
        ratio = reference.upgrades / reference.base
        if ratio <= config.SUSPICION_RATIO:
            return ""

        largest = max(upgrades.breakdown, key=lambda line: line.retained, default=None)
        detail = f" Largest: {largest.label}." if largest else ""
        return f"Upgrades add {ratio:.0%} of the base price.{detail} Verify manually."

    def _reference_price(
        self,
        auction: Auction,
        lbin_map: dict[str, list[Auction]],
        upgrades: UpgradeValuation,
    ) -> ReferencePrice | None:
        item = auction.parsed
        key = price_key(auction.item_name, auction.tier, item)
        competing = _lowest_other(lbin_map.get(key, []), auction.uuid)
        base = self._prices.base_price(item.id if item else None, item.stars if item else 0)

        if base > 0:
            if competing and competing[0] < base:
                price, count = competing
                return ReferencePrice(price, "lbin-base", upgrades.retained, observations=count)
            return ReferencePrice(base, "cofl-base", upgrades.retained)

        # A competing ask may already include upgrades.
        if competing:
            price, count = competing
            return ReferencePrice(price, "lbin", observations=count)

        stats = self._history.stats(key)
        if stats is None:
            return None
        return ReferencePrice(
            stats.p10, "history", observations=stats.count, days=stats.days_covered
        )

    async def enrich(self, deals: list[Deal], limit: int) -> tuple[list[Deal], int]:
        """Replace local estimates with available tag quotes and reapply the profit filter."""
        if limit <= 0:
            return deals, 0

        # Suspicious deals are included: they are the ones that most need a
        # second opinion.
        candidates = [d for d in deals if d.cofl_tags][:limit]
        if not candidates:
            return deals, 0

        all_tags = [t for d in candidates for t in d.cofl_tags]
        quotes = await self._pricer.quote_many(all_tags)

        enriched = 0
        unquoted = 0
        invalidated: set[str] = set()

        for deal in candidates:
            quote = _first_quote(deal.cofl_tags, quotes)
            if quote is None:
                unquoted += 1
                continue

            deal.cofl_quote = {
                "lbin": quote.lbin,
                "median": quote.median or quote.lbin,
                "volume": quote.volume,
            }
            deal.ref_price = float(quote.lbin)
            deal.base_ref = float(quote.lbin)
            deal.upgrade_added = 0.0
            deal.source = "cofl-nbt"
            deal.is_suspicious = False
            deal.suspicion_reason = ""
            deal.double_count_warning = False

            deal.savings = deal.ref_price - deal.starting_bid
            deal.taxed_profit = _net_profit(deal.starting_bid, deal.ref_price)
            deal.roi = 100 * deal.taxed_profit / deal.starting_bid
            deal.pct_below = 100 * deal.savings / deal.ref_price

            if deal.taxed_profit < config.MIN_TAXED_PROFIT:
                invalidated.add(deal.uuid)
            else:
                enriched += 1

        survivors = [d for d in deals if d.uuid not in invalidated]
        survivors.sort(key=lambda d: d.taxed_profit, reverse=True)
        log.debug(
            "Enrich: %d valued, %d invalidated, %d with no quote, of %d candidates",
            enriched,
            len(invalidated),
            unquoted,
            len(candidates),
        )
        if unquoted == len(candidates):
            log.warning("No Coflnet quotes available. Keeping local estimates.")
        return survivors, enriched


def parse_auction_page(raw_auctions: list[dict], bin_only: bool = True) -> list[Auction]:
    """Decode a page of Hypixel auctions into Auction objects."""
    out: list[Auction] = []
    for raw in raw_auctions:
        if not raw:
            continue
        if bin_only and not raw.get("bin"):
            continue
        if not raw.get("item_name") or not isinstance(raw.get("starting_bid"), (int, float)):
            continue
        if raw["starting_bid"] <= 0:
            continue
        out.append(Auction.from_api(raw, parse_item_bytes(raw.get("item_bytes"))))
    return out
