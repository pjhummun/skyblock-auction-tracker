from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient

from ah_tracker.deals import Auction
from ah_tracker.history import PriceHistory
from ah_tracker.http import Response
from ah_tracker.keys import price_key
from ah_tracker.nbt_parse import ParsedItem
from ah_tracker.scanner import AuctionScanner
from ah_tracker.server import State, app


@pytest.mark.asyncio
@pytest.mark.parametrize("status, body", [(503, None), (200, {"success": True, "auctions": []})])
async def test_incomplete_scan_is_rejected(status, body):
    http = AsyncMock()
    first = {"success": True, "totalPages": 2, "auctions": [{"uuid": "a"}]}
    http.get_json.side_effect = [Response(200, first, ""), Response(status, body, "")]
    with pytest.raises(RuntimeError):
        await AuctionScanner(http).scan()


@pytest.mark.asyncio
async def test_history_uses_only_prior_scans(tmp_path):
    import time

    state = State()
    state.history = PriceHistory(tmp_path / "history.json")
    state.engine._history = state.history
    item = Auction("a", "seller", "Sword", "RARE", "weapon", 30e6, 0, ParsedItem(id="SWORD"))
    state.scanner.scan = AsyncMock(return_value=[item])
    key = price_key(item.item_name, item.tier, item.parsed)
    for i in range(3):
        state.history.record(key, 45e6, {}, int(time.time() * 1000) - 1000 * (i + 1))

    await state.run_scan(enrich_limit=0)

    deal, = state.deals
    assert deal.source == "history"
    assert deal.ref_price == 45e6
    assert deal.taxed_profit == 14_550_000
    assert state.history.stats(key).count == 4


@pytest.mark.asyncio
async def test_dashboard_without_live_market():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        page = await client.get("/")
        assert page.status_code == 200
        assert "COFLNET TAG QUOTE" in page.text
        assert (await client.get("/api/deals")).json()["deals"] == []
