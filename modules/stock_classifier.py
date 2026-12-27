from bisect import bisect_right

import pandas as pd

from config import BUCKETS

THRESHOLDS = (5, 10, 15, 20, 25)


def empty_buckets() -> dict[str, list]:
    return {bucket: [] for bucket in BUCKETS}


def classify(returns: pd.DataFrame) -> tuple[dict[str, list], dict[str, list]]:
    gainers, losers = empty_buckets(), empty_buckets()
    for row in returns.to_dict("records"):
        change = row["change"]
        index = bisect_right(THRESHOLDS, abs(change)) - 1
        if index >= 0:
            side = gainers if change > 0 else losers
            side[BUCKETS[index]].append(row)
    return gainers, losers
