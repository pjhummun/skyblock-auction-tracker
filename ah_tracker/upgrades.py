"""Estimate how much of each upgrade cost carries over to resale."""

from __future__ import annotations

from dataclasses import dataclass, field

from . import config
from .nbt_parse import ParsedItem
from .prices import PriceBook, Source


def retention(kind: str) -> float:
    return config.UPGRADE_RETENTION.get(kind, config.DEFAULT_UPGRADE_RETENTION)


@dataclass(slots=True)
class UpgradeLine:
    """One priced line item, for the UI breakdown."""
    label: str
    value: float          # full component cost
    source: Source
    kind: str = ""
    retained: float = 0.0  # value * retention(kind)

    def to_dict(self) -> dict:
        return {
            "label": self.label,
            "value": round(self.value),
            "retained": round(self.retained),
            "kind": self.kind,
            "source": self.source,
        }


@dataclass(slots=True)
class UpgradeValuation:
    total: int = 0      # full component cost: a ceiling
    retained: int = 0   # after per-kind retention: what goes into the reference
    breakdown: list[UpgradeLine] = field(default_factory=list)

    def push(self, label: str, value: float, source: Source, kind: str) -> None:
        kept = value * retention(kind)
        self.total += value
        self.retained += kept
        self.breakdown.append(UpgradeLine(label, value, source, kind, kept))

    def to_dict(self) -> dict:
        return {
            "total": self.total,
            "retained": self.retained,
            "breakdown": [line.to_dict() for line in self.breakdown],
        }


def _title_case(s: str) -> str:
    return s.replace("_", " ").title()


class UpgradeValuer:
    def __init__(self, prices: PriceBook) -> None:
        self._prices = prices

    def value(self, parsed: ParsedItem | None) -> UpgradeValuation:
        if parsed is None:
            return UpgradeValuation()

        result = UpgradeValuation()
        self._add_consumables(parsed, result)
        self._add_enchants(parsed, result)
        self._add_gems(parsed, result)
        self._add_master_stars(parsed, result)
        self._add_cosmetics(parsed, result)
        result.total = round(result.total)
        result.retained = round(result.retained)
        return result

    def _add(
        self, result: UpgradeValuation, label: str, item_id: str, kind: str, count: int = 1
    ) -> None:
        hit = self._prices.get(item_id)
        total = hit.price * count
        if total > 0:
            result.push(label, total, hit.source, kind)

    def _add_consumables(self, n: ParsedItem, result: UpgradeValuation) -> None:
        # The first 10 potato books are regular; beyond that they are Fuming,
        # which are an order of magnitude more expensive.
        if n.hot_potato_books > 0:
            regular = min(n.hot_potato_books, config.MAX_HOT_POTATO)
            fuming = max(0, n.hot_potato_books - config.MAX_HOT_POTATO)
            if regular:
                self._add(result, f"{regular}x Hot Potato Book", "HOT_POTATO_BOOK", "potato", regular)
            if fuming:
                self._add(result, f"{fuming}x Fuming Potato Book", "FUMING_POTATO_BOOK", "potato", fuming)

        if n.recombobulated:
            self._add(result, "Recombobulator 3000", "RECOMBOBULATOR_3000", "recomb")
        if n.art_of_war > 0:
            self._add(result, f"{n.art_of_war}x Art of War", "ART_OF_WAR_SCROLL", "scroll", n.art_of_war)
        if n.art_of_peace > 0:
            self._add(
                result, f"{n.art_of_peace}x Art of Peace", "THE_ART_OF_PEACE", "scroll", n.art_of_peace
            )
        for scroll_id in n.scrolls:
            self._add(result, _title_case(scroll_id), scroll_id, "scroll")

        if n.pet_candy > 0:
            candy = min(n.pet_candy, config.MAX_PET_CANDY)
            self._add(result, f"{candy}x Pet Candy", "PET_CANDY", "pet_candy", candy)

    def _add_enchants(self, n: ParsedItem, result: UpgradeValuation) -> None:
        """Sum enchantment book prices, collapsed into one breakdown line."""
        rows: list[tuple[str, float, Source]] = []
        for ench, level in n.enchants.items():
            hit = self._prices.get(f"ENCHANTMENT_{ench.upper()}_{level}")
            if hit.price > 0:
                rows.append((f"{_title_case(ench)} {level}", hit.price, hit.source))
            elif level > 5:
                fallback = self._prices.get(f"ENCHANTMENT_{ench.upper()}_5")
                if fallback.price > 0:
                    rows.append(
                        (f"{_title_case(ench)} {level} (~L5)", fallback.price, fallback.source)
                    )
        if not rows:
            return

        rows.sort(key=lambda r: r[1], reverse=True)
        subtotal = sum(r[1] for r in rows)
        names = [r[0] for r in rows[:3]]
        if len(rows) > 3:
            names.append(f"+{len(rows) - 3} more")
        result.push(f"{len(rows)} enchant(s): {', '.join(names)}", subtotal, rows[0][2], "enchant")

    def _add_gems(self, n: ParsedItem, result: UpgradeValuation) -> None:
        """Price fitted gemstones as {QUALITY}_{TYPE}_GEM."""
        subtotal = 0.0
        names: list[str] = []

        for slot, gem in n.gems.items():
            slot_lower = slot.lower()
            if slot_lower.endswith("_gem") or slot_lower.startswith("unlocked_"):
                continue

            quality = gem_type = None
            if isinstance(gem, str) and len(gem) > 1:
                slot_type = slot.rsplit("_", 1)[0] if slot[-1].isdigit() else slot
                if slot_type in config.UNIVERSAL_GEM_SLOTS:
                    continue
                quality, gem_type = gem, slot_type
            elif isinstance(gem, dict) and gem.get("quality") and gem.get("type"):
                quality, gem_type = gem["quality"], gem["type"]

            if not (quality and gem_type) or gem_type in config.UNIVERSAL_GEM_SLOTS:
                continue

            hit = self._prices.get(f"{quality}_{gem_type}_GEM")
            if hit.price > 0:
                subtotal += hit.price
                names.append(f"{quality.lower()} {gem_type.lower()}")

        if subtotal > 0:
            shown = ", ".join(names[:3])
            if len(names) > 3:
                shown += f" +{len(names) - 3}"
            result.push(f"{len(names)} gem(s): {shown}", subtotal, "baz", "gem")

    def _add_master_stars(self, n: ParsedItem, result: UpgradeValuation) -> None:
        """Stars 6-10 each consume a distinct Dungeon Master Star (1..5)."""
        if n.stars <= 5:
            return
        extra = min(n.stars - 5, config.MAX_MASTER_STARS)
        subtotal = sum(
            self._prices.get(f"DUNGEON_MASTER_STAR_{i}").price for i in range(1, extra + 1)
        )
        if subtotal > 0:
            result.push(f"{extra} master star(s)", subtotal, "baz", "master_star")

    def _add_cosmetics(self, n: ParsedItem, result: UpgradeValuation) -> None:
        if n.skin:
            skin_id = n.skin.upper()
            for candidate in (skin_id, f"{skin_id}_SKIN", f"PET_SKIN_{skin_id}"):
                hit = self._prices.get(candidate)
                if hit.price > 0:
                    result.push(f"Skin: {_title_case(skin_id)}", hit.price, hit.source, "skin")
                    break

        if n.dye:
            self._add(result, f"Dye: {_title_case(n.dye)}", n.dye, "dye")

        if n.enrichment:
            self._add(
                result,
                f"Enrichment: {_title_case(n.enrichment)}",
                f"TALISMAN_ENRICHMENT_{n.enrichment.upper()}",
                "enrichment",
            )

        if n.reforge:
            reforge = n.reforge.upper()
            for candidate in (f"{reforge}_REFORGE_STONE", f"REFORGE_STONE_{reforge}"):
                hit = self._prices.get(candidate)
                if hit.price > 0:
                    result.push(f"Reforge: {_title_case(n.reforge)}", hit.price, hit.source, "reforge")
                    break


def upgrade_summary(n: ParsedItem | None) -> str:
    """Compact one-line description of an item's modifications, for the UI."""
    if n is None:
        return ""
    parts: list[str] = []
    if n.stars > 0:
        parts.append("*" * n.stars if n.stars <= 5 else f"*x{n.stars}")
    if n.recombobulated:
        parts.append("recomb")
    if n.hot_potato_books > 0:
        parts.append(f"{n.hot_potato_books}HPB")
    if n.art_of_war > 0:
        parts.append(f"{n.art_of_war}xAoW")
    if n.scrolls:
        parts.append(f"{len(n.scrolls)} scroll(s)")
    if n.enchants:
        parts.append(f"{len(n.enchants)} enchants")

    gem_count = sum(
        1
        for v in n.gems.values()
        if (isinstance(v, str) and len(v) > 2) or (isinstance(v, dict) and v.get("quality"))
    )
    if gem_count:
        parts.append(f"{gem_count} gems")
    if n.skin:
        parts.append("skin")
    if n.dye:
        parts.append("dye")
    if n.reforge:
        parts.append(_title_case(n.reforge))
    if n.pet_level > 0:
        parts.append(f"L{n.pet_level}")
    if n.pet_candy > 0:
        parts.append(f"{n.pet_candy} candy")
    return " / ".join(parts)
