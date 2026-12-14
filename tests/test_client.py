from datetime import datetime

import duckdb
import pytest

from jpx_derivatives.client import HttpsStaticDataProvider


@pytest.fixture
def data_url(tmp_path):
    """金曜限月と水曜限月の表、金利の表を持つ配布元"""
    tables = {
        "special_quotation": "('2026-12', DATE '2026-12-11', DATE '2026-12-10', 1.0),"
        " ('2026-12-W3', DATE '2026-12-18', DATE '2026-12-17', NULL),"
        " ('2027-01', DATE '2027-01-08', DATE '2027-01-07', NULL)",
        "special_quotation_wednesday": "('2026-12-09', DATE '2026-12-09', DATE '2026-12-08', 1.0),"
        " ('2026-12-16', DATE '2026-12-16', DATE '2026-12-15', NULL),"
        " ('2026-12-23', DATE '2026-12-23', DATE '2026-12-22', NULL)",
    }
    for name, values in tables.items():
        duckdb.sql(
            f"SELECT * FROM (VALUES {values})"
            " t(ContractMonth, SpecialQuotationDay, LastTradingDay, FinalSettlementPrices)"
        ).write_parquet(str(tmp_path / f"{name}.parquet"))
    duckdb.sql(
        "SELECT DATE '2026-12-08' date, 1.0 InterestRate1M,"
        " 1.1 InterestRate3M, 1.2 InterestRate6M"
    ).write_parquet(str(tmp_path / "interest_rate_torf.parquet"))
    return str(tmp_path)


def get_provider(data_url, contract_frequency):
    provider = HttpsStaticDataProvider(2, datetime(2026, 12, 9), contract_frequency)
    provider.set_data(data_url)
    return provider


def test_weekly_wednesday_returns_only_wednesday_contracts(data_url):
    """weekly_wednesdayは水曜限月だけを返す"""
    provider = get_provider(data_url, "weekly_wednesday")

    assert provider.get_contract_months() == ["2026-12-16", "2026-12-23"]
    assert [f"{d:%Y-%m-%d %H:%M}" for d in provider.get_last_trading_days()] == [
        "2026-12-15 15:45",
        "2026-12-22 15:45",
    ]
    assert [f"{d:%Y-%m-%d %H:%M}" for d in provider.get_special_quotation_days()] == [
        "2026-12-16 09:00",
        "2026-12-23 09:00",
    ]


@pytest.mark.parametrize(
    ("contract_frequency", "expected"),
    [
        ("monthly", ["2026-12", "2027-01"]),
        ("weekly", ["2026-12-W2", "2026-12-W3"]),
    ],
)
def test_existing_frequencies_exclude_wednesday_contracts(
    data_url, contract_frequency, expected
):
    """monthlyとweeklyは水曜限月を含まない"""
    provider = get_provider(data_url, contract_frequency)

    assert provider.get_contract_months() == expected


def test_raises_on_unknown_frequency(data_url):
    """未対応の取得頻度は例外を送出する"""
    with pytest.raises(ValueError, match="contract frequency"):
        get_provider(data_url, "daily")
