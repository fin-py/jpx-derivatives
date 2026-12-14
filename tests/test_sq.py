from datetime import date

import duckdb
import pandas as pd
import pytest

from jpx_derivatives import sq

COLUMNS = [
    "",
    "商品",
    "限月取引",
    "9桁コード",
    "限月コード下2桁",
    "取引最終日",
    "権利行使日",
]
FRIDAY = "日経225ミニオプション（金曜）"
WEDNESDAY = "日経225ミニオプション（水曜）"


def ts(text):
    return pd.Timestamp(text)


@pytest.fixture
def workbook(tmp_path, monkeypatch):
    """JPXの取引最終日一覧と同じ形のファイル"""
    rows = [
        ["日経225オプション", ts("2027-01-01"), ts("2027-01-07"), ts("2027-01-08")],
        [FRIDAY, "2027年1月8日限", ts("2027-01-07"), ts("2027-01-08")],
        [FRIDAY, "2027年1月15日限", ts("2027-01-14"), ts("2027-01-15")],
        [FRIDAY, "2027年12月31日限", ts("2027-12-29"), ts("2027-12-30")],
        [WEDNESDAY, "2027年1月6日限", ts("2027-01-05"), ts("2027-01-06")],
    ]
    body = [[None, p, m, "-", "-", last, sq_day] for p, m, last, sq_day in rows]
    footer = [[None] * 7, [None, "・注記"] + [None] * 5]
    title = [["取引最終日一覧"] + [None] * 6]
    path = tmp_path / "2027.xlsx"
    pd.DataFrame(title + [COLUMNS] + body + footer).to_excel(
        path, header=False, index=False
    )
    monkeypatch.setattr(sq, "TRADING_DAY_URL", str(tmp_path / "{year}.xlsx"))
    return path


@pytest.fixture
def table(tmp_path, monkeypatch):
    """2026年末の限月だけを持つSQの表"""
    path = tmp_path / "special_quotation.parquet"
    duckdb.sql(
        "SELECT * FROM (VALUES"
        " ('2026-12', DATE '2026-12-11', DATE '2026-12-10', 57478.5::FLOAT),"
        " ('2026-12-W3', DATE '2026-12-18', DATE '2026-12-17', NULL),"
        " ('2027-01-W1', DATE '2026-12-30', DATE '2026-12-29', NULL)"
        ") t(ContractMonth, SpecialQuotationDay, LastTradingDay, FinalSettlementPrices)"
    ).write_parquet(str(path))
    monkeypatch.setattr(sq, "data_dir", tmp_path)
    return path


def read_rows(path):
    return duckdb.sql(f"SELECT * FROM '{path}'").fetchall()


def read_price(path, contract_month):
    return {row[0]: row[3] for row in read_rows(path)}[contract_month]


def set_sq_data(monkeypatch, n225, mini):
    monkeypatch.setattr(sq, "get_sq_data", lambda: (*n225, *mini))


class TestAddTradingDays:
    def test_adds_friday_contracts(self, workbook, table):
        """既存の行を残し、水曜限月を除く限月をSQ値なしで追加する"""
        before = read_rows(table)

        sq.add_trading_days(2027)

        assert read_rows(table) == [
            before[0],
            before[1],
            ("2027-01", date(2027, 1, 8), date(2027, 1, 7), None),
            before[2],
            ("2027-01-W3", date(2027, 1, 15), date(2027, 1, 14), None),
            ("2027-12-W5", date(2027, 12, 30), date(2027, 12, 29), None),
        ]

    def test_is_idempotent(self, workbook, table):
        """2回実行しても行は重複しない"""
        sq.add_trading_days(2027)
        before = read_rows(table)

        sq.add_trading_days(2027)

        assert read_rows(table) == before

    def test_raises_on_unknown_notation(self, workbook, table):
        """限月の表記が変わったら例外を送出し、表を変更しない"""
        before = read_rows(table)
        df = pd.read_excel(workbook, header=None)
        df.iloc[4, 2] = "2027年1月第3週限"
        df.to_excel(workbook, header=False, index=False)

        with pytest.raises(ValueError, match="2027年1月第3週限"):
            sq.add_trading_days(2027)

        assert read_rows(table) == before


class TestUpdateData:
    def test_updates_both(self, table, monkeypatch):
        """日経225とミニオプションのSQ値を、それぞれのSQ日の行に書き込む"""
        set_sq_data(monkeypatch, ("2026/12/11", 100.5), ("2026/12/18", 200.5))

        sq.update_data()

        assert read_price(table, "2026-12") == 100.5
        assert read_price(table, "2026-12-W3") == 200.5

    def test_updates_friday_contract_moved_to_wednesday(self, table, monkeypatch):
        """SQ日が水曜に繰り上がった金曜限月も更新する"""
        set_sq_data(monkeypatch, ("2026/12/11", 100.5), ("2026/12/30", 300.5))

        sq.update_data()

        assert read_price(table, "2027-01-W1") == 300.5

    def test_ignores_wednesday_contract(self, table, monkeypatch):
        """水曜限月のSQ値は対象外とし、日経225だけを更新する"""
        set_sq_data(monkeypatch, ("2026/12/11", 100.5), ("2026/12/16", 200.5))

        sq.update_data()

        assert read_price(table, "2026-12") == 100.5
        assert read_price(table, "2026-12-W3") is None

    @pytest.mark.parametrize(
        ("n225_day", "mini_day"),
        [
            pytest.param("2026/11/13", "2026/12/18", id="日経225の行がない"),
            pytest.param("2026/12/11", "2026/12/25", id="金曜限月の行がない"),
            pytest.param("2026/12/11", "2027/01/06", id="表の期間を過ぎている"),
        ],
    )
    def test_raises_when_row_is_missing(self, table, monkeypatch, n225_day, mini_day):
        """該当する行がなければ例外を送出し、表を変更しない"""
        before = read_rows(table)
        set_sq_data(monkeypatch, (n225_day, 100.5), (mini_day, 200.5))

        with pytest.raises(ValueError, match="add_trading_days"):
            sq.update_data()

        assert read_rows(table) == before
