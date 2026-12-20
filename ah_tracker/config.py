"""Polling intervals, price assumptions and API endpoints."""

from pathlib import Path

HOST = "127.0.0.1"
PORT = 3000

HYPIXEL_AUCTIONS = "https://api.hypixel.net/v2/skyblock/auctions"
HYPIXEL_BAZAAR = "https://api.hypixel.net/v2/skyblock/bazaar"

COFL_BASE = "https://sky.coflnet.com"
COFL_NEU_PATH = "/api/prices/neu"
COFL_ITEM_PATH = "/api/item/price"
COFL_NAMES_PATH = "/api/player/names"

MOJANG_PROFILE = "https://sessionserver.mojang.com/session/minecraft/profile"

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
HISTORY_FILE = DATA_DIR / "price_history.json"

POLL_INTERVAL = 5 * 60
COFL_REFRESH_INTERVAL = 5 * 60
SAVE_INTERVAL = 10 * 60
CACHE_SWEEP_INTERVAL = 10 * 60

MAX_HISTORY_AGE = 7 * 24 * 60 * 60
MAX_PRICES_PER_KEY = 500
MIN_POINTS_FOR_STATS = 3

COFL_ITEM_CACHE_TTL = 5 * 60

# Hypixel auction pages fetched in parallel.
AUCTION_PAGE_CONCURRENCY = 10
# Coflnet per-item lookups in parallel. Coflnet is rate-limited; keep modest.
COFL_ITEM_CONCURRENCY = 8

HTTP_TIMEOUT = 20.0
USER_AGENT = "SkyblockAHTracker/2.0 (python)"

AH_TAX = 0.01                     # 1% sale tax on the flip
# Only used when the API gives no `start` time; sellers can pick other lengths.
BIN_DURATION = 48 * 60 * 60
MIN_RAW_SAVINGS = 1_000_000       # discard noise before tax
MIN_TAXED_PROFIT = 1_000_000      # discard noise after tax

UPGRADE_RETENTION = {
    "potato": 0.6,
    "recomb": 0.7,
    "scroll": 0.7,
    "enchant": 0.4,
    "gem": 0.7,
    "master_star": 0.6,
    "skin": 0.35,
    "dye": 0.2,
    "enrichment": 0.5,
    "reforge": 0.3,
    "pet_candy": 0.0,
}
DEFAULT_UPGRADE_RETENTION = 0.3

BAZAAR_MAX_SPREAD = 2.0

SUSPICION_RATIO = 1.5
# Below this, a raw-vs-raw comparison with unpriced upgrades is tolerable.
DOUBLE_COUNT_WARN_THRESHOLD = 5_000_000

MEGA_PROFIT = 50_000_000
GREAT_PROFIT = 20_000_000

# How many top-profit deals get the expensive per-item Coflnet lookup.
DEFAULT_ENRICH_LIMIT = 40

TIER_TO_NUM = {
    "COMMON": 0, "UNCOMMON": 1, "RARE": 2,
    "EPIC": 3, "LEGENDARY": 4, "MYTHIC": 5,
}
DEFAULT_PET_TIER_NUM = 4  # LEGENDARY

# Gem slot types that are "universal" -- the slot itself carries no gem
# identity, so pricing them as `{QUALITY}_{TYPE}_GEM` would be wrong.
UNIVERSAL_GEM_SLOTS = frozenset({
    "COMBAT", "OFFENSIVE", "DEFENSIVE", "MINING",
    "UNIVERSAL", "SPECIAL", "SPEED", "FISHING",
})

# Hot Potato Books cap at 10; anything beyond is Fuming.
MAX_HOT_POTATO = 10
MAX_PET_CANDY = 10
MAX_MASTER_STARS = 5
