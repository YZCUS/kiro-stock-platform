from statistics import pstdev

import pytest

from app.qlib.features import FEATURE_COLUMNS, build_feature_vector


def test_sixty_day_return_keeps_the_sixty_first_price():
    rows = [{"close_price": 100 + index} for index in range(1000)]
    features = dict(zip(FEATURE_COLUMNS, build_feature_vector(rows, 999)))
    assert features["return_60d"] == pytest.approx(1099 / 1039 - 1)
    assert features["ma_ratio_60d"] == pytest.approx(1099 / 1069.5 - 1)


@pytest.mark.parametrize("invalid_price", [0, -1])
def test_volatility_retains_older_valid_returns_when_recent_bases_are_invalid(
    invalid_price,
):
    prices = [float(100 + index) for index in range(120)]
    prices[80:110] = [invalid_price] * 30
    rows = [{"close_price": price} for price in prices]
    valid_returns = [
        current / previous - 1
        for previous, current in zip(prices, prices[1:])
        if previous > 0
    ]
    features = dict(zip(FEATURE_COLUMNS, build_feature_vector(rows, 119)))
    assert features["volatility_60d"] == pytest.approx(pstdev(valid_returns[-60:]))


def test_feature_at_cutoff_is_unchanged_by_future_prices():
    rows = [{"close_price": 100 + index} for index in range(200)]
    expected = build_feature_vector(rows[:100], 99)
    rows[100:] = [{"close_price": 999999}] * 100
    assert build_feature_vector(rows, 99) == expected
