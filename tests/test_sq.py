from datetime import UTC, date, datetime

import duckdb
import pandas as pd
import pytest
import requests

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
def workbook(tmp_path):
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


@pytest.fixture
def wednesday_table(table):
    """2026年12月の限月だけを持つ水曜限月のSQの表"""
    path = table.parent / "special_quotation_wednesday.parquet"
    duckdb.sql(
        "SELECT '2026-12-16' ContractMonth, DATE '2026-12-16' SpecialQuotationDay,"
        " DATE '2026-12-15' LastTradingDay, NULL::FLOAT FinalSettlementPrices"
    ).write_parquet(str(path))
    return path


def read_rows(path):
    return duckdb.sql(f"SELECT * FROM '{path}'").fetchall()


def read_price(path, contract_month):
    return {row[0]: row[3] for row in read_rows(path)}[contract_month]


def set_sq_data(monkeypatch, n225, mini):
    monkeypatch.setattr(sq, "get_sq_data", lambda: (*n225, *mini))


class TestAddTradingDays:
    def test_adds_friday_contracts(self, workbook, table, wednesday_table):
        """既存の行を残し、水曜以外の限月をSQ値なしで追加する"""
        before = read_rows(table)

        sq.add_trading_days(str(workbook))

        assert read_rows(table) == [
            before[0],
            before[1],
            ("2027-01", date(2027, 1, 8), date(2027, 1, 7), None),
            before[2],
            ("2027-01-W3", date(2027, 1, 15), date(2027, 1, 14), None),
            ("2027-12-W5", date(2027, 12, 30), date(2027, 12, 29), None),
        ]

    def test_adds_wednesday_contracts(self, workbook, table, wednesday_table):
        """水曜限月は日付の限月名で別の表に追加する"""
        before = read_rows(wednesday_table)

        sq.add_trading_days(str(workbook))

        assert read_rows(wednesday_table) == [
            *before,
            ("2027-01-06", date(2027, 1, 6), date(2027, 1, 5), None),
        ]

    def test_is_idempotent(self, workbook, table, wednesday_table):
        """2回実行しても行は重複しない"""
        sq.add_trading_days(str(workbook))
        before = read_rows(table), read_rows(wednesday_table)

        sq.add_trading_days(str(workbook))

        assert (read_rows(table), read_rows(wednesday_table)) == before

    @pytest.mark.parametrize("row", [4, 6], ids=["金曜", "水曜"])
    def test_raises_on_unknown_notation(self, workbook, table, wednesday_table, row):
        """限月の表記が変わったら例外を送出し、どちらの表も変更しない"""
        before = read_rows(table), read_rows(wednesday_table)
        df = pd.read_excel(workbook, header=None)
        df.iloc[row, 2] = "2027年1月第3週限"
        df.to_excel(workbook, header=False, index=False)

        with pytest.raises(ValueError, match="2027年1月第3週限"):
            sq.add_trading_days(str(workbook))

        assert (read_rows(table), read_rows(wednesday_table)) == before


class TestGetTradingDayUrls:
    def set_page(self, monkeypatch, body, status=200):
        response = requests.Response()
        response.status_code = status
        response._content = body.encode()
        monkeypatch.setattr(sq.requests, "get", lambda *args, **kwargs: response)

    def test_returns_linked_urls_of_index_futures_and_options(self, monkeypatch):
        """フォルダーが変わっても、指数先物・オプションの取引最終日一覧のリンク先を返す"""
        self.set_page(
            monkeypatch,
            '<a href="/new/2027_indexfutures_options_1_j.xlsx"></a>'
            '<a href="/old/2026_indexfutures_options_1_j.xlsx"></a>'
            '<a href="/old/2026_indexfutures_options_2_j.xlsx"></a>'
            '<a href="/old/2028_jgbfutures_options_1_j.xlsx"></a>',
        )

        assert sq.get_trading_day_urls() == [
            "https://www.jpx.co.jp/new/2027_indexfutures_options_1_j.xlsx",
            "https://www.jpx.co.jp/old/2026_indexfutures_options_1_j.xlsx",
        ]

    def test_raises_when_no_list_is_found(self, monkeypatch):
        """一覧へのリンクがなければ、サイトの変更とみなして例外を送出する"""
        self.set_page(monkeypatch, "<html></html>")

        with pytest.raises(ValueError, match="取引最終日一覧"):
            sq.get_trading_day_urls()

    def test_raises_on_http_error(self, monkeypatch):
        """ページを取得できなければ例外を送出する"""
        self.set_page(monkeypatch, "", status=503)

        with pytest.raises(requests.HTTPError):
            sq.get_trading_day_urls()


def test_add_published_contracts(workbook, table, wednesday_table, monkeypatch):
    """掲載中のすべての一覧の限月を追加する"""
    monkeypatch.setattr(sq, "get_trading_day_urls", lambda: [str(workbook)])

    sq.add_published_contracts()

    assert read_price(table, "2027-01") is None
    assert read_price(wednesday_table, "2027-01-06") is None


class TestCheckMissingPrices:
    def test_passes_when_all_past_prices_exist(self, table, wednesday_table):
        """SQ日を迎えた限月にすべてSQ値があれば何もしない"""
        sq.check_missing_prices(date(2026, 12, 15))

    @pytest.mark.parametrize(
        ("today", "missing"),
        [(date(2026, 12, 16), "2026-12-16"), (date(2026, 12, 18), "2026-12-W3")],
    )
    def test_raises_from_sq_day(self, table, wednesday_table, today, missing):
        """SQ日当日以降にSQ値がなければ、限月を示して例外を送出する"""
        with pytest.raises(ValueError, match=missing):
            sq.check_missing_prices(today)


class TestCheckMissingPricesUntilToday:
    @pytest.fixture
    def set_now(self, monkeypatch):
        def _set_now(now):
            class FixedDatetime(datetime):
                @classmethod
                def now(cls, tz=None):
                    return now.astimezone(tz)

            monkeypatch.setattr(sq, "datetime", FixedDatetime)

        return _set_now

    @pytest.mark.parametrize(
        "now",
        [
            datetime(2026, 12, 15, 15, 9, tzinfo=UTC),  # SQ日の0時9分(JST)
            datetime(2026, 12, 16, 7, 49, tzinfo=UTC),  # SQ日の16時49分(JST)
        ],
    )
    def test_ignores_sq_day_before_scheduled_time(
        self, table, wednesday_table, set_now, now
    ):
        """前日の実行が遅れて日付をまたいでも、予定時刻より前なら当日の限月を検査しない"""
        set_now(now)

        sq.check_missing_prices_until_today()

    @pytest.mark.parametrize(
        "now",
        [
            datetime(2026, 12, 16, 7, 50, tzinfo=UTC),  # SQ日の16時50分(JST)
            datetime(2026, 12, 16, 15, 9, tzinfo=UTC),  # SQ日の翌日の0時9分(JST)
        ],
    )
    def test_raises_from_scheduled_time(self, table, wednesday_table, set_now, now):
        """SQ日の予定時刻以降にSQ値がなければ、限月を示して例外を送出する"""
        set_now(now)

        with pytest.raises(ValueError, match="2026-12-16"):
            sq.check_missing_prices_until_today()


class TestUpdateData:
    def test_updates_both(self, table, wednesday_table, monkeypatch):
        """日経225とミニオプションのSQ値を、それぞれのSQ日の行に書き込む"""
        set_sq_data(monkeypatch, ("2026/12/11", 100.5), ("2026/12/18", 200.5))

        sq.update_data()

        assert read_price(table, "2026-12") == 100.5
        assert read_price(table, "2026-12-W3") == 200.5
        assert read_price(wednesday_table, "2026-12-16") is None

    def test_updates_friday_contract_moved_to_wednesday(
        self, table, wednesday_table, monkeypatch
    ):
        """SQ日が水曜に繰り上がった金曜限月も更新する"""
        set_sq_data(monkeypatch, ("2026/12/11", 100.5), ("2026/12/30", 300.5))

        sq.update_data()

        assert read_price(table, "2027-01-W1") == 300.5

    def test_updates_wednesday_contract(self, table, wednesday_table, monkeypatch):
        """水曜限月のSQ値は水曜限月の表だけに書き込む"""
        set_sq_data(monkeypatch, ("2026/12/11", 100.5), ("2026/12/16", 200.5))

        sq.update_data()

        assert read_price(wednesday_table, "2026-12-16") == 200.5
        assert read_price(table, "2026-12-W3") is None

    @pytest.mark.parametrize(
        ("n225_day", "mini_day"),
        [
            pytest.param("2026/11/13", "2026/12/18", id="日経225の行がない"),
            pytest.param("2026/12/11", "2026/12/25", id="金曜限月の行がない"),
            pytest.param("2026/12/11", "2026/12/23", id="水曜限月の行がない"),
        ],
    )
    def test_raises_when_row_is_missing(
        self, table, wednesday_table, monkeypatch, n225_day, mini_day
    ):
        """該当する行がなければ例外を送出し、どちらの表も変更しない"""
        before = read_rows(table), read_rows(wednesday_table)
        set_sq_data(monkeypatch, (n225_day, 100.5), (mini_day, 200.5))

        with pytest.raises(ValueError, match="該当する限月がありません"):
            sq.update_data()

        assert (read_rows(table), read_rows(wednesday_table)) == before
