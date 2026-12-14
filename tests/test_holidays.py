from datetime import date, datetime
from unittest.mock import patch

import pandas as pd
import pytest

from jpx_derivatives import holidays
from jpx_derivatives.holidays import is_holiday


@pytest.mark.parametrize(
    "target_date,expected",
    [
        (date(2020, 1, 13), True),    # 祝日
        (date(2024, 1, 1), True),    # 元日
        (date(2024, 1, 2), True),    # 年始休業日
        (date(2024, 1, 3), False),    # 祝日取引
        (date(2024, 1, 4), False),   # 営業日
        (date(2024, 1, 6), True),    # 土曜日
        (date(2024, 1, 7), True),    # 日曜日
        (datetime(2024, 1, 1), True),  # datetime型
        ("2024-01-01", True),        # 文字列
        ("2024-01-06", True),        # 土曜日（文字列）
    ],
)
def test_is_holiday(target_date, expected):
    """休日判定のテスト"""
    assert is_holiday(target_date) == expected 

def test_is_holiday_no_args():
    """引数なしで現在時刻の休日判定ができることを確認"""
    # 2024-01-01（元日）の日時をモック
    mock_datetime = datetime(2024, 1, 1, 10, 0)
    with patch('jpx_derivatives.holidays.datetime') as mock_date:
        mock_date.now.return_value = mock_datetime
        assert is_holiday() is True

    # 2024-01-04（営業日）の日時をモック
    mock_datetime = datetime(2024, 1, 4, 10, 0)
    with patch('jpx_derivatives.holidays.datetime') as mock_date:
        mock_date.now.return_value = mock_datetime
        assert is_holiday() is False

    # 2024-01-06（土曜日）の日時をモック
    mock_datetime = datetime(2024, 1, 6, 10, 0)
    with patch('jpx_derivatives.holidays.datetime') as mock_date:
        mock_date.now.return_value = mock_datetime
        assert is_holiday() is True 

@pytest.fixture
def holiday_sources(monkeypatch):
    """祝日の一覧と、JPXの祝日取引実施日の一覧"""
    holidays_jp = pd.DataFrame(["2022-07-18", "2022-09-23"])
    trading_days = pd.DataFrame(
        [
            [pd.Timestamp("2025-11-03"), "文化の日", "実施する"],
            [pd.Timestamp("2025-12-31"), "年末休業日", "実施しない"],
            [pd.Timestamp("2026-01-02"), "年始休業日", "実施しない"],
            [pd.Timestamp("2026-11-03"), "文化の日", "実施する"],
        ],
        columns=["祝日取引の対象日", "名称", "実施有無"],
    )
    monkeypatch.setattr(holidays.pd, "read_csv", lambda *args, **kwargs: holidays_jp)
    monkeypatch.setattr(holidays.pd, "read_excel", lambda *args, **kwargs: trading_days)


def test_get_data_includes_new_years_day_of_every_listed_year(holiday_sources):
    """一覧に載らない元日を、一覧にあるすべての年について休業日に含める"""
    days = {f"{day:%Y-%m-%d}" for day in holidays.get_data()}

    assert {"2025-01-01", "2026-01-01"} <= days


def test_get_data_excludes_holiday_trading_days(holiday_sources):
    """祝日取引を実施しない日だけを休業日に含める"""
    days = {f"{day:%Y-%m-%d}" for day in holidays.get_data()}

    assert {"2025-12-31", "2026-01-02"} <= days
    assert not {"2025-11-03", "2026-11-03"} & days


@pytest.mark.parametrize(
    ("target_date", "expected"),
    [
        ("2026-01-01", True),  # 元日
        ("2026-01-02", True),  # 年始休業日
        ("2026-11-03", False),  # 祝日取引
        ("2026-11-23", True),  # 祝日取引を実施しない祝日
        ("2026-12-14", False),  # 営業日
        ("2026-12-31", True),  # 年末休業日
        ("2027-01-01", True),  # 元日
    ],
)
def test_is_holiday_2026(target_date, expected):
    """登録済みのデータで2026年以降の休日を判定できる"""
    assert is_holiday(target_date) == expected
