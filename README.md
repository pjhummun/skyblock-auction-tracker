# SkyBlock Auction Tracker

I built this to find items worth taking a second look at while trading on Hypixel SkyBlock. It scans buy-it-now auctions every five minutes and ranks listings by how much I could make if I resold them at the estimated price.

The tricky part was working out which listings belong together. For example, every pet has the same internal ID, so my first version put Rocks and Ammonites in the same price history. The species was buried in a JSON string inside the item's NBT data. The tests had missed it because my sample pets already had separate IDs.

## Live trading results

I used the tracker to shortlist auctions, then checked the items in-game and bought them manually using `/ah <seller>`. Over three days, I completed seven trades and made roughly **100M coins in net profit** on about **120M coins in total purchases**. That works out to about **83% of the amount spent** across those trades.

I chose which listings to act on and didn't keep a record of every signal. These figures come from my own trading. The saved auction snapshots only contain asking prices, so they can't verify the returns. Seven trades are too few to tell how consistently the strategy would perform.

## How stable is the cheapest listing?

I compared two scans taken 317 seconds apart. They contained 44,072 and 44,042 recorded asks. I kept groups with at least five listings in each scan and excluded groups where the history limit could have cut off part of the first scan.

| Change in lowest ask | Groups | Share |
| --- | ---: | ---: |
| Lower | 150 | 6.9% |
| Unchanged | 1,899 | 86.9% |
| Higher | 136 | 6.2% |

This is one five-minute window. The same listing can appear in both scans, and a different seller can offer the same price. I can't infer how many items sold from this comparison.

Run `python compare_scans.py` after two scans to repeat the calculation on your own data. The tracker keeps its history locally.

## How I price a listing

I group items by ID, rarity and star count, with separate buckets for pet levels. The scanner fetches pages concurrently and decodes the item data in worker processes.

* When I have a base price, I cap it at the cheapest comparable listing from another auction and add a fraction of the upgrade costs. I chose those fractions by hand. A competing listing can have upgrades of its own, so this can overstate the price.
* Without a base price, I use the cheapest other listing directly. For an item with no live comparison, I use the 10th percentile of earlier asking prices if there are at least three observations.
* I check up to 40 candidates against Coflnet. An available quote replaces the estimate. The lookup uses an item tag and can fall back to a broader variant.

For example, buying at 30M and reselling at 45M would leave 14.55M after the assumed 1% sale tax. The dashboard starts at a 10M minimum estimated profit. You can lower it to 1M.

## Run locally

Use Python 3.10 or later. In Windows PowerShell run

~~~powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m ah_tracker.server
~~~

Open [the dashboard](http://127.0.0.1:3000) and wait for the first scan. On macOS or Linux use .venv/bin/python in place of the Windows interpreter path. Tests run offline. The dashboard needs internet access to fetch market data.

## What I would test next

I'd save the estimate and auction ID at the time of each signal, then match confirmed sales separately from expired or withdrawn listings. I'd compare the upgrade model with the cheapest comparable ask on a later period, measuring price error and the share sold within 24 hours. Even a confirmed sale of the original listing leaves the resale price unknown. I'd also log my fills and fees so I could compare each estimate with what I actually earned.

## Implementation

I used AI to help write and refactor the Python tracker. I specified what the dashboard should display and how it should work. AI generated all of the HTML, CSS and JavaScript under my direction.
