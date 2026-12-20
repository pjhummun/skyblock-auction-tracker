"""Offline tests for item parsing, pricing and deal selection."""

from __future__ import annotations

import base64
import gzip
import io
import math

import nbtlib
import pytest
from nbtlib.tag import Compound, Int, List, String

from ah_tracker import config
from ah_tracker.deals import Auction, DealEngine, build_lbin_map, _lowest_other
from ah_tracker.history import PriceHistory
from ah_tracker.keys import (
    cofl_item_tags,
    item_category,
    pet_level,
    pet_level_bucket,
    price_key,
)
from ah_tracker.nbt_parse import ParsedItem, clean_name, parse_item_bytes
from ah_tracker.prices import CoflItemPricer, ItemQuote, PriceBook, normalise_cofl_item
from ah_tracker.upgrades import UpgradeValuer, upgrade_summary


def make_item_bytes(extra: dict) -> str:
    """Build a synthetic item_bytes payload matching Hypixel's wire format."""
    root = Compound(
        {"i": List[Compound]([Compound({"tag": Compound({"ExtraAttributes": Compound(extra)})})])}
    )
    buf = io.BytesIO()
    nbtlib.File(root).write(buf)
    return base64.b64encode(gzip.compress(buf.getvalue())).decode()


class FakePriceBook(PriceBook):
    """PriceBook with a fixed component map -- no network."""
    def __init__(self, prices: dict[str, float]) -> None:
        self.bazaar = {
            k: {"quick_status": {"buyPrice": v, "sellPrice": v}} for k, v in prices.items()
        }
        self.neu = {}
        self.neu_fetched_at = 0.0
        self.bazaar_fetched_at = 0.0


@pytest.fixture
def valuer() -> UpgradeValuer:
    return UpgradeValuer(
        FakePriceBook(
            {
                "HOT_POTATO_BOOK": 100_000,
                "FUMING_POTATO_BOOK": 1_000_000,
                "RECOMBOBULATOR_3000": 6_000_000,
                "ENCHANTMENT_SHARPNESS_6": 5_000_000,
                "ENCHANTMENT_SHARPNESS_5": 1_000_000,
                "ENCHANTMENT_CRITICAL_5": 800_000,
                "DUNGEON_MASTER_STAR_1": 20_000_000,
                "DUNGEON_MASTER_STAR_2": 40_000_000,
                "PERFECT_RUBY_GEM": 3_000_000,
                "PET_CANDY": 500_000,
            }
        )
    )


def test_clean_name_strips_colour_codes():
    assert clean_name("§6§lHyperion §8") == "Hyperion"
    assert clean_name(None) == ""


def test_parse_item_bytes_roundtrip():
    payload = make_item_bytes(
        {
            "id": String("HYPERION"),
            "upgrade_level": Int(7),
            "rarity_upgrades": Int(1),
            "hot_potato_count": Int(15),
            "enchantments": Compound({"sharpness": Int(6)}),
            "modifier": String("withered"),
        }
    )
    item = parse_item_bytes(payload)
    assert item is not None
    assert item.id == "HYPERION"
    assert item.stars == 7
    assert item.recombobulated is True
    assert item.hot_potato_books == 15
    assert item.enchants == {"sharpness": 6}
    assert item.reforge == "withered"


def test_parse_item_bytes_survives_garbage():
    assert parse_item_bytes("not-valid-base64!!!") is None
    assert parse_item_bytes("") is None
    assert parse_item_bytes(None) is None


def test_pet_info_json_string_is_decoded():
    payload = make_item_bytes(
        {"id": String("PET_LION"), "petInfo": String('{"type":"LION","level":100}')}
    )
    item = parse_item_bytes(payload)
    assert item.pet_level == 100


def test_real_pet_format_uses_species_from_pet_info():
    # This is what the live API actually sends: id "PET", XP but no level.
    payload = make_item_bytes(
        {
            "id": String("PET"),
            "petInfo": String('{"type":"ENDER_DRAGON","tier":"LEGENDARY","exp":2.5E7}'),
        }
    )
    item = parse_item_bytes(payload)
    assert item.id == "PET_ENDER_DRAGON"
    assert item.pet_level == 0


def test_pet_level_read_from_name_when_nbt_has_none():
    item = ParsedItem(id="PET_ENDER_DRAGON")
    assert pet_level("[Lvl 100] Ender Dragon", item) == 100
    assert price_key("[Lvl 100] Ender Dragon", "LEGENDARY", item) == (
        "PET_ENDER_DRAGON||LEGENDARY||0||PET100"
    )
    assert price_key("[Lvl 42] Ender Dragon", "LEGENDARY", item).endswith("||PET1")


def test_different_pet_species_do_not_share_a_bucket():
    dragon = ParsedItem(id="PET_ENDER_DRAGON")
    rock = ParsedItem(id="PET_ROCK")
    assert price_key("[Lvl 1] Ender Dragon", "LEGENDARY", dragon) != price_key(
        "[Lvl 1] Rock", "LEGENDARY", rock
    )


def test_price_key_separates_star_variants():
    clean = ParsedItem(id="HYPERION", stars=0)
    starred = ParsedItem(id="HYPERION", stars=5)
    assert price_key("Hyperion", "LEGENDARY", clean) != price_key(
        "Hyperion", "LEGENDARY", starred
    )


def test_price_key_falls_back_to_name_without_nbt():
    assert price_key("§6Hyperion", "LEGENDARY", None) == "Hyperion||LEGENDARY||0"


def test_pet_level_bucketing_is_bimodal():
    assert pet_level_bucket(0) == 0
    assert pet_level_bucket(1) == 1
    assert pet_level_bucket(99) == 1
    assert pet_level_bucket(100) == 100


def test_cofl_tags_for_pet_use_tier_index_not_level():
    tags = cofl_item_tags("[Lvl 100] Lion", "LEGENDARY", ParsedItem(id="PET_LION", pet_level=100))
    assert tags == ["PET_LION;4", "PET_LION"]


def test_cofl_tags_for_starred_item_fall_back_to_base():
    assert cofl_item_tags("Hyperion", "LEGENDARY", ParsedItem(id="HYPERION", stars=5)) == [
        "HYPERION;5",
        "HYPERION",
    ]


def test_cofl_tags_reshape_rune_ids():
    assert cofl_item_tags("Omen Rune", "RARE", ParsedItem(id="RUNE_OMEN_3")) == [
        "RUNE_OMEN;3",
        "RUNE_OMEN_3",
    ]


def test_item_category_detection():
    assert item_category("[Lvl 80] Golden Dragon", "misc", None) == "pet"
    assert item_category("Necron's Chestplate", "armor", None) == "chest"
    assert item_category("Hyperion", "weapon", None) == "weapon"


def test_hot_potato_books_split_at_ten(valuer):
    result = valuer.value(ParsedItem(id="X", hot_potato_books=15))
    # 10 regular @100k + 5 fuming @1M
    assert result.total == 10 * 100_000 + 5 * 1_000_000


def test_enchants_collapse_to_one_line(valuer):
    result = valuer.value(ParsedItem(id="X", enchants={"sharpness": 6, "critical": 5}))
    assert len(result.breakdown) == 1
    assert result.total == 5_800_000


def test_high_level_enchant_falls_back_to_level_five(valuer):
    # Sharpness 7 has no price; must substitute the L5 book, not vanish.
    result = valuer.value(ParsedItem(id="X", enchants={"sharpness": 7}))
    assert result.total == 1_000_000
    assert "~L5" in result.breakdown[0].label


def test_master_stars_only_count_above_five(valuer):
    assert valuer.value(ParsedItem(id="X", stars=5)).total == 0
    assert valuer.value(ParsedItem(id="X", stars=7)).total == 60_000_000


def test_universal_gem_slots_are_skipped(valuer):
    # A gem in a UNIVERSAL slot must not be priced as UNIVERSAL_*_GEM.
    priced = valuer.value(ParsedItem(id="X", gems={"RUBY_0": "PERFECT"}))
    skipped = valuer.value(ParsedItem(id="X", gems={"UNIVERSAL_0": "PERFECT"}))
    # A named slot resolves to PERFECT_RUBY_GEM and prices normally...
    assert priced.total == 3_000_000
    # ...but a universal slot carries no gem identity in its name, so
    # pricing it would invent a PERFECT_UNIVERSAL_GEM that does not exist.
    assert skipped.total == 0


def test_gem_metadata_keys_ignored(valuer):
    result = valuer.value(
        ParsedItem(id="X", gems={"unlocked_slots": ["A"], "RUBY_0_gem": "RUBY"})
    )
    assert result.total == 0


def test_pet_candy_capped_at_ten(valuer):
    result = valuer.value(ParsedItem(id="X", pet_candy=50))
    assert result.total == 10 * 500_000


def test_empty_item_values_to_zero(valuer):
    assert valuer.value(None).total == 0
    assert valuer.value(ParsedItem(id="X")).total == 0


def test_upgrade_summary_is_compact():
    s = upgrade_summary(ParsedItem(id="X", stars=3, recombobulated=True, hot_potato_books=10))
    assert "***" in s and "recomb" in s and "10HPB" in s


def test_shape_a_uses_sell_as_lbin():
    q = normalise_cofl_item({"sell": 500, "buy": 400, "available": 3})
    assert q == ItemQuote(lbin=500, median=400, volume=3)


def test_shape_a_no_listings_returns_none():
    # available < 1 means nothing listed -- caller must try the next variant.
    assert normalise_cofl_item({"sell": 500, "available": -1}) is None


def test_shape_b_historical_aggregate():
    q = normalise_cofl_item({"min": 100, "median": 150, "volume": 12})
    assert q.lbin == 100 and q.median == 150 and q.volume == 12


def test_shape_c_array_of_records():
    q = normalise_cofl_item([{"price": 300}, {"price": 100}, {"price": 200}])
    assert q.lbin == 100 and q.volume == 3


def test_nested_prices_key():
    assert normalise_cofl_item({"prices": [{"price": 50}]}).lbin == 50


def test_empty_input_returns_none():
    assert normalise_cofl_item(None) is None
    assert normalise_cofl_item({}) is None
    assert normalise_cofl_item([]) is None


def test_cofl_variant_paths_prefer_exact_then_base():
    paths = CoflItemPricer._variants("HYPERION;5")
    assert paths[0].endswith("/HYPERION;5/current")
    assert paths[1].endswith("/HYPERION/current")
    assert paths[2].endswith("/HYPERION")


def _auction(uuid: str, bid: float, item_id: str = "HYPERION") -> Auction:
    return Auction(
        uuid=uuid,
        auctioneer="seller",
        item_name="Hyperion",
        tier="LEGENDARY",
        category="weapon",
        starting_bid=bid,
        end_ms=0,
        parsed=ParsedItem(id=item_id),
    )


def test_lbin_map_sorts_cheapest_first():
    group = build_lbin_map([_auction("a", 300), _auction("b", 100), _auction("c", 200)])
    prices = [a.starting_bid for a in next(iter(group.values()))]
    assert prices == [100, 200, 300]


def test_lbin_excludes_self():
    # Without self-exclusion the cheapest listing prices against itself
    # and reports a 0% spread on every unique item.
    group = [_auction("a", 100), _auction("b", 200)]
    assert _lowest_other(group, "a") == (200, 2)
    assert _lowest_other(group, "b") == (100, 2)


def test_lbin_returns_none_when_only_listing():
    assert _lowest_other([_auction("a", 100)], "a") is None


def test_history_requires_minimum_points(tmp_path):
    h = PriceHistory(tmp_path / "h.json")
    now = 1_700_000_000_000
    h.record("K", 100, {}, now)
    h.record("K", 200, {}, now)
    assert h.stats("K") is None  # 2 points < MIN_POINTS_FOR_STATS
    h.record("K", 300, {}, now)
    assert h.stats("K") is not None


def test_history_percentiles_match_lower_method(tmp_path):
    h = PriceHistory(tmp_path / "h.json")
    now = 1_700_000_000_000
    for v in [10, 20, 30, 40, 50, 60, 70, 80, 90, 100]:
        h.record("K", v, {}, now)
    s = h.stats("K")
    # `lower` returns an observed price rather than interpolating.
    assert s.p10 == 10 and s.p25 == 30 and s.median == 50
    assert s.count == 10


def test_history_prune_drops_stale_keys(tmp_path):
    h = PriceHistory(tmp_path / "h.json")
    ancient = int((1_700_000_000 - config.MAX_HISTORY_AGE * 2) * 1000)
    h.record("OLD", 100, {}, ancient)
    h.prune()
    assert h.stats("OLD") is None


def test_history_survives_roundtrip(tmp_path):
    path = tmp_path / "h.json"
    h = PriceHistory(path)
    now = 1_700_000_000_000
    for v in (10, 20, 30):
        h.record("K", v, {"name": "Thing"}, now)
    h.save()
    reloaded = PriceHistory(path)
    reloaded.load()
    assert reloaded.stats("K").count == 3


def _engine(component_prices: dict, neu: dict) -> tuple[DealEngine, PriceHistory]:
    book = FakePriceBook(component_prices)
    book.neu = neu
    history = PriceHistory()
    return (
        DealEngine(book, history, UpgradeValuer(book), CoflItemPricer(None)),
        history,
    )


def test_tier1_adds_retained_upgrades_to_neu_base():
    engine, _ = _engine({"RECOMBOBULATOR_3000": 6_000_000}, {"HYPERION": 100_000_000})
    a = Auction("u1", "s", "Hyperion", "LEGENDARY", "weapon", 80_000_000, 0,
                ParsedItem(id="HYPERION", recombobulated=True))
    deal = engine._evaluate(a, {})
    kept = round(6_000_000 * config.UPGRADE_RETENTION["recomb"])
    assert deal.source == "cofl-base"
    assert deal.ref_price == 100_000_000 + kept   # base + retained, not full cost
    assert deal.upgrade_added == kept
    assert deal.upgrade_actual == 6_000_000       # full cost still reported


def test_tier1_base_capped_by_cheaper_live_listing():
    # NEU says 59M, but a dozen identical listings sit at 46M: the item is
    # worth 46M, so none of them is a deal.
    engine, _ = _engine({}, {"HELIANTHUS_BOOTS": 58_960_000})
    group = [
        Auction(f"u{i}", "s", "Helianthus Boots", "LEGENDARY", "armor", 46_000_000, 0,
                ParsedItem(id="HELIANTHUS_BOOTS"))
        for i in range(13)
    ]
    lbin_map = build_lbin_map(group)
    assert engine._evaluate(group[0], lbin_map) is None


def test_live_base_still_adds_retained_upgrades():
    engine, _ = _engine({"RECOMBOBULATOR_3000": 10_000_000}, {"ITEM": 50_000_000})
    mine = Auction("u1", "s", "Item", "RARE", "misc", 30_000_000, 0,
                   ParsedItem(id="ITEM", recombobulated=True))
    other = Auction("u2", "s2", "Item", "RARE", "misc", 40_000_000, 0, ParsedItem(id="ITEM"))
    deal = engine._evaluate(mine, build_lbin_map([mine, other]))
    assert deal.source == "lbin-base"
    assert deal.base_ref == 40_000_000
    assert deal.ref_price == 40_000_000 + 10_000_000 * config.UPGRADE_RETENTION["recomb"]


def test_neu_base_kept_when_live_listings_are_dearer():
    engine, _ = _engine({}, {"ITEM": 50_000_000})
    mine = Auction("u1", "s", "Item", "RARE", "misc", 30_000_000, 0, ParsedItem(id="ITEM"))
    other = Auction("u2", "s2", "Item", "RARE", "misc", 70_000_000, 0, ParsedItem(id="ITEM"))
    deal = engine._evaluate(mine, build_lbin_map([mine, other]))
    assert deal.source == "cofl-base"
    assert deal.ref_price == 50_000_000


def test_retention_by_upgrade_kind(valuer):
    item = ParsedItem(id="X", recombobulated=True, enchants={"sharpness": 6})
    result = valuer.value(item)
    assert result.total == 6_000_000 + 5_000_000
    expected = (
        6_000_000 * config.UPGRADE_RETENTION["recomb"]
        + 5_000_000 * config.UPGRADE_RETENTION["enchant"]
    )
    assert result.retained == round(expected)


def test_pet_candy_adds_no_value_to_reference(valuer):
    result = valuer.value(ParsedItem(id="X", pet_candy=3))
    assert result.total == 3 * 500_000      # still shown in the breakdown
    assert result.retained == 0             # candy lowers a pet's value


def test_thin_bazaar_book_uses_bid_not_ask():
    # One silly sell offer at 170M on a book where buyers pay 2M.
    book = FakePriceBook({})
    book.bazaar = {"ENCHANTMENT_X_7": {"quick_status": {"buyPrice": 170e6, "sellPrice": 2e6}}}
    assert book.get("ENCHANTMENT_X_7").price == 2e6


def test_normal_bazaar_spread_uses_ask():
    book = FakePriceBook({})
    book.bazaar = {"RECOMBOBULATOR_3000": {"quick_status": {"buyPrice": 9.2e6, "sellPrice": 8.5e6}}}
    assert book.get("RECOMBOBULATOR_3000").price == 9.2e6


def test_bazaar_with_no_bids_falls_back_to_neu():
    book = FakePriceBook({})
    book.bazaar = {"ODD_ITEM": {"quick_status": {"buyPrice": 50e6, "sellPrice": 0}}}
    book.neu = {"ODD_ITEM": 3e6}
    assert book.get("ODD_ITEM").price == 3e6
    book.neu = {}
    assert book.get("ODD_ITEM").price == 0


def test_listed_at_uses_api_start_time():
    engine, _ = _engine({}, {"ITEM": 100_000_000})
    start = 1_700_000_000_000
    end = start + 14 * 24 * 3600 * 1000   # a 14-day listing
    a = Auction.from_api(
        {"uuid": "u1", "item_name": "Item", "tier": "RARE", "starting_bid": 50_000_000,
         "start": start, "end": end},
        ParsedItem(id="ITEM"),
    )
    assert engine._evaluate(a, {}).listed_at_ms == start


def test_listed_at_falls_back_to_48h_guess():
    engine, _ = _engine({}, {"ITEM": 100_000_000})
    end = 1_700_000_000_000
    a = Auction("u1", "s", "Item", "RARE", "misc", 50_000_000, end, ParsedItem(id="ITEM"))
    assert engine._evaluate(a, {}).listed_at_ms == end - config.BIN_DURATION * 1000


def test_tier2_lbin_does_not_add_upgrades():
    # Raw vs raw: we cannot add our upgrades when the competitor's are unknown.
    engine, _ = _engine({"RECOMBOBULATOR_3000": 6_000_000}, {})
    mine = Auction("u1", "s", "Hyperion", "LEGENDARY", "weapon", 80_000_000, 0,
                   ParsedItem(id="HYPERION", recombobulated=True))
    theirs = Auction("u2", "s2", "Hyperion", "LEGENDARY", "weapon", 100_000_000, 0,
                     ParsedItem(id="HYPERION"))
    deal = engine._evaluate(mine, build_lbin_map([mine, theirs]))
    assert deal.source == "lbin"
    assert deal.ref_price == 100_000_000
    assert deal.upgrade_added == 0
    assert deal.double_count_warning is True


def test_tax_is_charged_on_reference_not_spread():
    engine, _ = _engine({}, {"ITEM": 100_000_000})
    a = Auction("u1", "s", "Item", "RARE", "misc", 50_000_000, 0, ParsedItem(id="ITEM"))
    deal = engine._evaluate(a, {})
    expected_tax = math.ceil(100_000_000 * config.AH_TAX)
    assert deal.taxed_profit == 50_000_000 - expected_tax


def test_unprofitable_listing_is_discarded():
    engine, _ = _engine({}, {"ITEM": 100_000_000})
    a = Auction("u1", "s", "Item", "RARE", "misc", 99_900_000, 0, ParsedItem(id="ITEM"))
    assert engine._evaluate(a, {}) is None


def test_suspicion_flag_on_oversized_upgrade_value():
    # Retained upgrades worth 2x+ the base almost always means a pricing error.
    engine, _ = _engine({"RECOMBOBULATOR_3000": 30_000_000}, {"ITEM": 10_000_000})
    a = Auction("u1", "s", "Item", "RARE", "misc", 1_000_000, 0,
                ParsedItem(id="ITEM", recombobulated=True))
    deal = engine._evaluate(a, {})
    assert deal.is_suspicious is True
    assert "%" in deal.suspicion_reason


def test_no_reference_anywhere_yields_no_deal():
    engine, _ = _engine({}, {})
    a = Auction("u1", "s", "Unknown", "RARE", "misc", 1_000_000, 0, ParsedItem(id="UNKNOWN"))
    assert engine._evaluate(a, {}) is None


def test_history_tier_uses_p10_floor():
    engine, history = _engine({}, {})
    now = 1_700_000_000_000
    a = Auction("u1", "s", "Item", "RARE", "misc", 10_000_000, 0, ParsedItem(id="ITEM"))
    key = price_key(a.item_name, a.tier, a.parsed)
    for v in range(50_000_000, 150_000_000, 10_000_000):
        history.record(key, v, {}, now)
    deal = engine._evaluate(a, {})
    assert deal.source == "history"
    assert deal.ref_price == 50_000_000  # p10, not median


@pytest.mark.asyncio
async def test_enrich_drops_deals_that_lose_profit():
    """The enrichment pass must be able to *remove* deals, not only improve them."""
    class StubPricer(CoflItemPricer):
        def __init__(self):
            pass

        async def quote_many(self, tags):
            return {t: ItemQuote(lbin=51_000_000, median=51_000_000, volume=2) for t in tags}

    book = FakePriceBook({})
    book.neu = {"ITEM": 100_000_000}
    engine = DealEngine(book, PriceHistory(), UpgradeValuer(book), StubPricer())

    a = Auction("u1", "s", "Item", "RARE", "misc", 50_000_000, 0, ParsedItem(id="ITEM"))
    deals = engine.build([a])
    assert len(deals) == 1 and deals[0].taxed_profit > 40_000_000

    survivors, enriched = await engine.enrich(deals, limit=10)
    # True reference is 51M, so a 50M buy nets well under the 1M floor.
    assert enriched == 0
    assert survivors == []


@pytest.mark.asyncio
async def test_enrich_checks_suspicious_deals_too():
    """Flagged deals are the ones that most need the second opinion."""
    class StubPricer(CoflItemPricer):
        def __init__(self):
            pass

        async def quote_many(self, tags):
            return {t: ItemQuote(lbin=12_000_000, median=12_000_000, volume=4) for t in tags}

    book = FakePriceBook({"RECOMBOBULATOR_3000": 30_000_000})
    book.neu = {"ITEM": 10_000_000}
    engine = DealEngine(book, PriceHistory(), UpgradeValuer(book), StubPricer())

    a = Auction("u1", "s", "Item", "RARE", "misc", 15_000_000, 0,
                ParsedItem(id="ITEM", recombobulated=True))
    deals = engine.build([a])
    assert len(deals) == 1 and deals[0].is_suspicious

    survivors, _ = await engine.enrich(deals, limit=10)
    # The live quote (12M) is below the 15M ask, so the phantom deal is gone.
    assert survivors == []


def test_quote_skips_missing_or_invalid_prices():
    quote = normalise_cofl_item([None, {}, "unknown", {"sell": 120}, 80])
    assert quote.lbin == 80
    assert quote.volume == 2
