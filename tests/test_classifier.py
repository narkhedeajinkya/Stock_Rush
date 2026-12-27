from fractions import Fraction

import pandas as pd
import pytest

from config import BUCKETS
from modules.stock_classifier import classify


@pytest.mark.parametrize("direction", [1, -1])
@pytest.mark.parametrize("boundary,index", [(5, 0), (10, 1), (15, 2), (20, 3), (25, 4)])
@pytest.mark.parametrize("offset", [Fraction(-1, 100_000), Fraction(0), Fraction(1, 100_000)])
def test_thresholds(direction, boundary, index, offset):
    change = direction * (boundary + offset)
    rows = pd.DataFrame([{"company": "Alpha", "symbol": "ALPHA", "change": change}])
    gainers, losers = classify(rows)
    active, opposite = (gainers, losers) if direction == 1 else (losers, gainers)
    expected_index = index - 1 if offset < 0 else index
    populated = [name for name, members in active.items() if members]
    assert populated == ([BUCKETS[expected_index]] if expected_index >= 0 else [])
    assert not any(opposite.values())
