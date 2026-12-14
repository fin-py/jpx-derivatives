from datetime import date, datetime

import duckdb
import pytest

from jpx_derivatives import get_interest_rate_torf
from jpx_derivatives.get_interest_rate_torf import output_interest_rate_parquet

RATES = {30: 1.0, 90: 1.25, 180: 1.5}
NEW_RATES = {30: 2.0, 90: 2.25, 180: 2.5}


@pytest.fixture
def parquet_path(tmp_path, monkeypatch):
    monkeypatch.setattr(get_interest_rate_torf, "data_dir", tmp_path)
    return tmp_path / "interest_rate_torf.parquet"


def read_rows(path):
    return duckdb.sql(f"SELECT * FROM '{path}' ORDER BY date").fetchall()


def test_creates_file_when_missing(parquet_path):
    """ファイルがなければ新規に作成する"""
    output_interest_rate_parquet(RATES, datetime(2026, 10, 22))

    assert read_rows(parquet_path) == [(date(2026, 10, 22), 1.0, 1.25, 1.5)]


def test_appends_new_date(parquet_path):
    """未登録の日付は既存のデータを残して追加する"""
    output_interest_rate_parquet(RATES, datetime(2026, 10, 22))
    output_interest_rate_parquet(NEW_RATES, datetime(2026, 10, 23))

    assert read_rows(parquet_path) == [
        (date(2026, 10, 22), 1.0, 1.25, 1.5),
        (date(2026, 10, 23), 2.0, 2.25, 2.5),
    ]


def test_keeps_registered_date(parquet_path):
    """登録済みの日付は上書きも重複もしない"""
    output_interest_rate_parquet(RATES, datetime(2026, 10, 22))
    output_interest_rate_parquet(NEW_RATES, datetime(2026, 10, 22))

    assert read_rows(parquet_path) == [(date(2026, 10, 22), 1.0, 1.25, 1.5)]
