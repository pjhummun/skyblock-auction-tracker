"""Compare the lowest asking price across the last two saved scans."""

import argparse
import json
from pathlib import Path

from ah_tracker.config import HISTORY_FILE, MAX_PRICES_PER_KEY


def compare(history, min_listings=5):
    timestamps = sorted({p["t"] for row in history.values() for p in row["prices"]})
    if len(timestamps) < 2:
        raise ValueError("Run at least two scans before comparing prices.")

    before, after = timestamps[-2:]
    counts = {"lower": 0, "unchanged": 0, "higher": 0}
    for row in history.values():
        prices = row["prices"]
        # A full buffer can contain only part of the earlier scan.
        if len(prices) >= MAX_PRICES_PER_KEY and prices[0]["t"] >= before:
            continue
        first = [p["p"] for p in prices if p["t"] == before]
        second = [p["p"] for p in prices if p["t"] == after]
        if min(len(first), len(second)) < min_listings:
            continue
        change = min(second) - min(first)
        if change < 0:
            counts["lower"] += 1
        elif change > 0:
            counts["higher"] += 1
        else:
            counts["unchanged"] += 1
    return (after - before) / 1000, counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("history", type=Path, nargs="?", default=HISTORY_FILE)
    args = parser.parse_args()
    try:
        seconds, counts = compare(json.loads(args.history.read_text(encoding="utf8")))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))

    total = sum(counts.values())
    print(f"{total:,} matched groups over {seconds:.1f} seconds")
    if total:
        for direction, count in counts.items():
            print(f"{direction:>10} {count:>6,}  {count / total:.1%}")


if __name__ == "__main__":
    main()
