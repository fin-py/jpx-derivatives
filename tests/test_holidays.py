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
    holidays_jp = pd.DataFrame(
        ["2022-07-18", "2022-09-23", "2026-11-03", "2026-11-23", "2027-01-01"]
    )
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
    days = {f"{day:%Y-%m-%d}" for day in holidays.get_data()[0]}

    assert {"2025-01-01", "2026-01-01"} <= days


def test_get_data_excludes_holiday_trading_days(holiday_sources):
    """祝日取引を実施しない日だけを休業日に含める"""
    days = {f"{day:%Y-%m-%d}" for day in holidays.get_data()[0]}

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


class TestUnfinalizedHolidays:
    """祝日取引の実施有無が一覧で確定していない祝日の扱い"""

    @pytest.fixture
    def saved_until_october(self, holiday_sources, tmp_path, monkeypatch):
        """2026-10-12まで確定していた時点のデータ。取得元は2026-11-03まで確定している"""
        monkeypatch.setattr(holidays, "data_dir", tmp_path)
        pd.DataFrame({"Date": [pd.Timestamp("2026-01-01")]}).to_parquet(
            tmp_path / "holidays.parquet"
        )
        pd.DataFrame(
            {"Date": [pd.Timestamp("2026-11-03"), pd.Timestamp("2026-11-23")]}
        ).to_parquet(tmp_path / "unfinalized_holidays.parquet")
        return tmp_path

    def test_refreshes_unfinalized_holiday(self, saved_until_october):
        """未確定だった祝日は再取得し、確定した内容で判定する"""
        assert is_holiday("2026-11-03") is False

        saved = pd.read_parquet(saved_until_october / "unfinalized_holidays.parquet")
        assert pd.Timestamp("2026-11-03") not in saved["Date"].to_list()

    @pytest.mark.parametrize("target_date", ["2026-11-23", "2026-12-31"])
    def test_raises_when_still_unfinalized(self, saved_until_october, target_date):
        """再取得しても未確定の祝日と年末休業日は、営業日とみなさず例外を送出する"""
        holidays.save_holidays_to_parquet()

        with pytest.raises(ValueError, match=target_date):
            is_holiday(target_date)

    def test_weekday_does_not_refresh(self, saved_until_october, monkeypatch):
        """祝日でない平日は、確定済みの期間より後でも再取得せずに営業日と判定する"""

        def fail():
            raise AssertionError("再取得してはならない")

        monkeypatch.setattr(holidays, "save_holidays_to_parquet", fail)

        assert is_holiday("2026-11-24") is False

    def test_refreshes_when_unfinalized_data_is_missing(self, saved_until_october):
        """未確定の祝日のデータがない以前の形式なら再取得する"""
        (saved_until_october / "unfinalized_holidays.parquet").unlink()

        assert is_holiday("2026-01-02") is True

    def test_holiday_missing_from_list_is_unfinalized(self, holiday_sources):
        """確定済みの期間の途中でも、一覧に載っていない平日の祝日は未確定とする"""
        holidays.pd.read_csv().loc[len(holidays.pd.read_csv())] = "2026-04-20"

        _, unfinalized = holidays.get_data()

        assert pd.Timestamp("2026-04-20") in unfinalized.to_list()
