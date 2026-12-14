import os
from datetime import date, datetime

import pandas as pd

from jpx_derivatives.config import data_dir


def get_data() -> tuple[pd.Series, pd.Series]:
    """
    休業日と、祝日取引の実施有無がJPXの一覧で確定していない祝日を取得する
    """
    holidays_jp = pd.to_datetime(
        pd.read_csv(
            "https://raw.githubusercontent.com/holiday-jp/holiday_jp/refs/heads/master/holidays.yml",
            skiprows=1,
            delimiter=":",
            header=None,
        ).iloc[:, 0]
    )
    holidays_jp_2020_2022 = holidays_jp[
        (holidays_jp >= pd.Timestamp("2020-01-01"))
        & (holidays_jp < pd.Timestamp("2022-09-23"))
    ]
    add_date = pd.to_datetime(
        pd.Series(
            [
                "2020-01-02",
                "2020-01-03",
                "2020-12-31",
                "2021-01-02",
                "2021-01-03",
                "2021-12-31",
                "2022-01-02",
                "2022-01-03",
            ]
        )
    )
    holidays_jpx_2020_2022 = (
        pd.concat([holidays_jp_2020_2022, add_date])
        .sort_values()
        .reset_index(drop=True)
    )
    holidays_jpx_after_2022 = pd.read_excel(
        "https://www.jpx.co.jp/derivatives/rules/holidaytrading/nlsgeu000006hweb-att/List_of_Finalized_Holiday_Trading_Days_J.xlsx"
    )
    listed_days = pd.to_datetime(holidays_jpx_after_2022["祝日取引の対象日"])
    # 元日は祝日取引の対象外で一覧に載らないため、祝日データにある年の分を加える
    years = range(2023, holidays_jp.max().year + 1)
    new_years_days = pd.Series([pd.Timestamp(year, 1, 1) for year in years])
    year_end_holidays = pd.Series(
        [
            pd.Timestamp(year, month, day)
            for year in years
            for month, day in ((1, 2), (1, 3), (12, 31))
        ]
    )
    candidates = pd.concat([holidays_jp, year_end_holidays])
    unfinalized = (
        candidates[
            (candidates >= listed_days.min())
            & (candidates.dt.day_of_week < 5)
            & ~candidates.isin(listed_days)
            & ~candidates.isin(new_years_days)
        ]
        .drop_duplicates()
        .sort_values()
        .reset_index(drop=True)
    )
    holidays = (
        pd.concat(
            [
                holidays_jpx_2020_2022,
                new_years_days,
                pd.to_datetime(
                    holidays_jpx_after_2022.groupby("実施有無")
                    .get_group("実施しない")
                    .loc[:, "祝日取引の対象日"]
                ),
            ]
        )
        .sort_values()
        .reset_index(drop=True)
    )
    return holidays, unfinalized


def _is_unfinalized(target_date: date) -> bool:
    unfinalized_df = pd.read_parquet(data_dir / "unfinalized_holidays.parquet")
    return target_date in unfinalized_df["Date"].dt.date.values


def is_holiday(target_date: date | datetime | str | None = None) -> bool:
    """
    指定された日付が休日かどうかを判定する

    Args:
        target_date: 判定対象の日付（date型、datetime型、または'YYYY-MM-DD'形式の文字列）
                    Noneの場合は現在の日時を使用

    Returns:
        bool: 休日の場合はTrue、営業日の場合はFalse
        以下の場合にTrueを返します:
        - 土曜日または日曜日
        - JPX休場日（祝日、年末年始等）

    Raises:
        ValueError: 祝日取引の実施有無がJPXの一覧で確定していない祝日の場合
    """
    # 引数がNoneの場合は現在の日時を使用
    if target_date is None:
        target_date = datetime.now()

    # 入力を日付型に変換
    if isinstance(target_date, str):
        target_date = pd.to_datetime(target_date).date()
    elif isinstance(target_date, type(datetime.now())):
        target_date = target_date.date()

    # 土日判定
    if target_date.weekday() >= 5:  # 5=土曜日, 6=日曜日
        return True

    # 祝日データがなければ読み込み
    if not (
        os.path.exists(data_dir / "holidays.parquet")
        and os.path.exists(data_dir / "unfinalized_holidays.parquet")
    ):
        save_holidays_to_parquet()

    # 未確定の祝日なら、その後に確定した可能性があるため祝日データを更新
    if _is_unfinalized(target_date):
        save_holidays_to_parquet()
        if _is_unfinalized(target_date):
            raise ValueError(
                f"{target_date}の祝日取引の実施有無はJPXの一覧で確定していません"
            )

    holidays_df = pd.read_parquet(data_dir / "holidays.parquet")

    # 休日一覧と照合
    return target_date in holidays_df["Date"].dt.date.values


def save_holidays_to_parquet():
    """休日の一覧をparquetファイルに保存する"""
    holidays, unfinalized = get_data()
    pd.DataFrame({"Date": holidays}).to_parquet(data_dir / "holidays.parquet")
    pd.DataFrame({"Date": unfinalized}).to_parquet(
        data_dir / "unfinalized_holidays.parquet"
    )


if __name__ == "__main__":
    save_holidays_to_parquet()
