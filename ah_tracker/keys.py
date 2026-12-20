"""Group comparable listings and build Coflnet lookup tags."""

from __future__ import annotations

import re

from . import config
from .nbt_parse import ParsedItem, clean_name

_PET_NAME = re.compile(r"^\[Lvl\s*(\d+)\]")


def is_pet(item_name: str | None, parsed: ParsedItem | None) -> bool:
    if _PET_NAME.match(clean_name(item_name)):
        return True
    return bool(parsed and parsed.pet_level > 0)


def pet_level(item_name: str | None, parsed: ParsedItem | None) -> int:
    """Pet level, taken from NBT if present, otherwise from "[Lvl 87] ..."."""
    if parsed and parsed.pet_level > 0:
        return parsed.pet_level
    m = _PET_NAME.match(clean_name(item_name))
    return int(m.group(1)) if m else 0


def pet_level_bucket(level: int) -> int:
    """Collapse pet levels to {0, 1, 100}."""
    if not level or level < 1:
        return 0
    return 100 if level >= 100 else 1


def price_key(item_name: str | None, tier: str | None, parsed: ParsedItem | None) -> str:
    """Stable bucket identifier used for history and live LBIN grouping."""
    tier = tier or ""
    if parsed and parsed.id:
        suffix = ""
        if is_pet(item_name, parsed):
            suffix = f"||PET{pet_level_bucket(pet_level(item_name, parsed))}"
        return f"{parsed.id}||{tier}||{parsed.stars}{suffix}"
    # No NBT -- fall back to the display name. Coarser and less reliable.
    return f"{clean_name(item_name)}||{tier}||0"


def cofl_item_tags(
    item_name: str | None, tier: str | None, parsed: ParsedItem | None
) -> list[str]:
    """Try specific variants before the generic item tag."""
    if not parsed or not parsed.id:
        return []

    item_id = parsed.id
    tags: list[str] = []

    if is_pet(item_name, parsed) or item_id.startswith("PET_"):
        tier_num = config.TIER_TO_NUM.get(tier or "", config.DEFAULT_PET_TIER_NUM)
        return [f"{item_id};{tier_num}", item_id]

    if parsed.stars > 0:
        return [f"{item_id};{parsed.stars}", item_id]

    if item_id.startswith("RUNE_"):
        m = re.search(r"_(\d+)$", item_id)
        if m:
            tags.append(f"{item_id[: item_id.rfind('_')]};{m.group(1)}")
        tags.append(item_id)
        return tags

    return [item_id]


def item_category(
    item_name: str | None, category: str | None, parsed: ParsedItem | None
) -> str:
    """Coarse category used only for UI filtering."""
    name = clean_name(item_name)
    cat = (category or "").lower()
    item_id = parsed.id if parsed and parsed.id else ""

    if _PET_NAME.match(name):
        return "pet"
    if re.search(r"\bdye\b", name, re.I) or "DYE" in item_id:
        return "dye"
    if cat == "armor" or re.search(r"helmet|chestplate|leggings|boots", name, re.I):
        if re.search(r"helmet", name, re.I) or item_id.endswith("_HELMET"):
            return "helmet"
        if re.search(r"chestplate", name, re.I) or item_id.endswith("_CHESTPLATE"):
            return "chest"
        if re.search(r"leggings", name, re.I) or item_id.endswith("_LEGGINGS"):
            return "legs"
        if re.search(r"boots", name, re.I) or item_id.endswith("_BOOTS"):
            return "boots"
        return "armor"
    if cat == "weapon":
        return "weapon"
    if cat == "accessories":
        return "acc"
    return "other"
