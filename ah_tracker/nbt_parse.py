"""Decode the ExtraAttributes field from compressed item NBT."""

from __future__ import annotations

import base64
import gzip
import io
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any

import nbtlib

log = logging.getLogger(__name__)

_COLOR_CODE = re.compile(r"§.")


def clean_name(s: str | None) -> str:
    """Strip Minecraft colour codes (§a, §6, ...) and surrounding space."""
    if not isinstance(s, str):
        return ""
    return _COLOR_CODE.sub("", s).strip()


@dataclass(slots=True)
class ParsedItem:
    """Everything about an item that affects its price, pulled out of the NBT."""
    id: str | None = None
    stars: int = 0
    recombobulated: bool = False
    hot_potato_books: int = 0
    art_of_war: int = 0
    art_of_peace: int = 0
    enchants: dict[str, int] = field(default_factory=dict)
    gems: dict[str, Any] = field(default_factory=dict)
    skin: str | None = None
    dye: str | None = None
    scrolls: list[str] = field(default_factory=list)
    enrichment: str | None = None
    pet_level: int = 0
    pet_candy: int = 0
    reforge: str | None = None
    dungeon_item_level: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "stars": self.stars,
            "recombed": self.recombobulated,
            "hotPotatoBooks": self.hot_potato_books,
            "artOfWarCount": self.art_of_war,
            "artOfPeaceCount": self.art_of_peace,
            "enchants": self.enchants,
            "gems": self.gems,
            "skin": self.skin,
            "dye": self.dye,
            "scrolls": self.scrolls,
            "enrichment": self.enrichment,
            "petLevel": self.pet_level,
            "petCandy": self.pet_candy,
            "reforge": self.reforge,
            "dungeonItemLevel": self.dungeon_item_level,
        }


def _plain(value: Any) -> Any:
    """Convert nbtlib tag objects into plain Python."""
    if isinstance(value, nbtlib.Compound) or isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, nbtlib.List)):
        return [_plain(v) for v in value]
    if isinstance(value, nbtlib.String) or isinstance(value, str):
        return str(value)
    if isinstance(value, float):
        return float(value)
    if isinstance(value, int):
        return int(value)
    return value


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def parse_item_bytes(item_bytes: str | None) -> ParsedItem | None:
    """Decode one auction's item_bytes. Returns None on any failure."""
    if not item_bytes:
        return None
    try:
        raw = gzip.decompress(base64.b64decode(item_bytes))
        root = nbtlib.File.parse(io.BytesIO(raw))
        items = root.get("i")
        if not items:
            return None
        tag = _plain(items[0].get("tag") or {})
    except Exception as exc:  # noqa: BLE001 -- see docstring
        log.debug("NBT decode failed: %s", exc)
        return None

    extra = tag.get("ExtraAttributes") or {}
    if not isinstance(extra, dict):
        return None

    item_id = extra.get("id") or None

    pet_level = 0
    pet_info = extra.get("petInfo")
    if pet_info:
        try:
            info = json.loads(pet_info) if isinstance(pet_info, str) else pet_info
            pet_level = _as_int(info.get("level"))
            species = info.get("type")
            if item_id == "PET" and species:
                item_id = f"PET_{str(species).upper()}"
        except (ValueError, AttributeError):
            pet_level = 0

    scrolls = extra.get("ability_scroll")
    if not isinstance(scrolls, list):
        scrolls = []

    return ParsedItem(
        id=item_id,
        stars=_as_int(extra.get("upgrade_level")),
        recombobulated=_as_int(extra.get("rarity_upgrades")) >= 1,
        hot_potato_books=_as_int(extra.get("hot_potato_count")),
        art_of_war=_as_int(extra.get("art_of_war_count")),
        art_of_peace=_as_int(extra.get("art_of_peace_count")),
        enchants={k: _as_int(v) for k, v in (extra.get("enchantments") or {}).items()},
        gems=extra.get("gems") or {},
        skin=extra.get("skin") or None,
        dye=extra.get("dye_item") or None,
        scrolls=[str(s) for s in scrolls],
        enrichment=extra.get("talisman_enrichment") or None,
        pet_level=pet_level,
        pet_candy=_as_int(extra.get("candyUsed")),
        reforge=extra.get("modifier") or None,
        dungeon_item_level=_as_int(extra.get("dungeon_item_level")),
    )
