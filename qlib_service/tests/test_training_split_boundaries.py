from datetime import date, timedelta

import pytest

from app.qlib.cpu_training import build_training_dataset


@pytest.mark.parametrize("horizon", [1, 5, 20])
def test_training_labels_do_not_cross_split_end(horizon):
    start = date(2020, 1, 1)
    rows = [
        {
            "timestamp": start + timedelta(days=index),
            "close_price": 100 + index,
            "high_price": 101 + index,
            "low_price": 99 + index,
            "volume": 1000,
        }
        for index in range(100)
    ]
    dataset = build_training_dataset(
        {1: rows},
        horizon_days=horizon,
        train_start=start + timedelta(days=10),
        train_end=start + timedelta(days=49),
        valid_start=start + timedelta(days=50),
        valid_end=start + timedelta(days=74),
        test_start=start + timedelta(days=75),
        test_end=start + timedelta(days=99),
        lookback_days=5,
    )

    assert dataset.sample_counts == {
        "train": 40 - horizon,
        "valid": 25 - horizon,
        "test": 25 - horizon,
    }
    assert dataset.train.targets[-1] == pytest.approx(149 / (149 - horizon) - 1)
    assert dataset.valid.targets[-1] == pytest.approx(174 / (174 - horizon) - 1)


def test_split_purge_uses_actual_target_date_across_missing_sessions():
    start = date(2020, 1, 1)
    dates = [0, 1, 2, 3, 4, 10, 11, 12, 13, 14, 20, 21, 22, 23, 24]
    rows = [
        {"timestamp": start + timedelta(days=day), "close_price": 100 + day}
        for day in dates
    ]
    dataset = build_training_dataset(
        {1: rows},
        horizon_days=2,
        lookback_days=2,
        train_start=start,
        train_end=start + timedelta(days=9),
        valid_start=start + timedelta(days=10),
        valid_end=start + timedelta(days=19),
        test_start=start + timedelta(days=20),
        test_end=start + timedelta(days=29),
    )
    assert dataset.sample_counts == {"train": 2, "valid": 3, "test": 3}
