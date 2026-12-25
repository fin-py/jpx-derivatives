import logging
import re
import sys
from datetime import date, datetime, timedelta
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

import duckdb
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import requests
from dateutil.relativedelta import relativedelta
from lxml import html

from jpx_derivatives.config import data_dir, setup_logging

logger_name = setup_logging(__file__)
logger = logging.getLogger(logger_name)

TRADING_DAY_URL = "https://www.jpx.co.jp/derivatives/rules/last-trading-day/tvdivq0000004gz8-att/{year}_indexfutures_options_1_j.xlsx"
TRADING_DAY_INDEX_URL = (
    "https://www.jpx.co.jp/derivatives/rules/last-trading-day/index.html"
)
SQ_FILE = "special_quotation.parquet"
WEDNESDAY_SQ_FILE = "special_quotation_wednesday.parquet"
# update-sq.yml の定期実行の予定時刻(JST)
SCHEDULED_TIME = timedelta(hours=16, minutes=50)
holidays = pd.read_parquet(data_dir / "holidays.parquet").loc[:, "Date"].to_list()


def drift_trading_date(dt: pd.Timestamp) -> pd.Timestamp:
    if dt.date() not in holidays:
        return dt
    else:
        for _ in range(7):
            dt = dt - pd.DateOffset(days=1)
            if dt.date() not in holidays:
                return dt


def get_special_quotation_day(contract_month: str):
    contract_month_split = contract_month.split("-")
    if len(contract_month_split) == 2:
        sq_day = (
            pd.Timestamp(contract_month)
            + relativedelta(weekday=4)
            + pd.DateOffset(days=7)
        )
        return drift_trading_date(sq_day)
    elif len(contract_month_split) == 3:
        y, m, w = contract_month_split
        shift_days = (int(w.replace("W", "")) - 1) * 7
        first_day = pd.Timestamp(f"{y}-{m}") + relativedelta(weekday=4)
        sq_day = first_day + relativedelta(days=shift_days)
        return drift_trading_date(sq_day)
    else:
        raise ValueError


def fill_na_days(df: pd.DataFrame) -> pd.DataFrame:
    sq_days_raw = df.loc[:, "SpecialQuotationDay"]
    sq_na_days = sq_days_raw[sq_days_raw.isna()]
    sq_na_days.loc[:] = sq_na_days.index.map(get_special_quotation_day)
    sq_days = pd.concat([sq_days_raw.dropna(), sq_na_days]).sort_index()
    last_trading_days_raw = df.loc[:, "LastTradingDay"]
    last_trading_na_days = last_trading_days_raw[last_trading_days_raw.isna()]
    last_trading_na_days.loc[:] = (
        pd.concat([sq_days, last_trading_na_days], axis=1, join="inner").loc[
            :, "SpecialQuotationDay"
        ]
        - pd.DateOffset(days=1)
    ).map(drift_trading_date)
    last_trading_days = pd.concat(
        [last_trading_days_raw.dropna(), last_trading_na_days]
    ).sort_index()
    return pd.concat(
        [df.loc[:, "FinalSettlementPrices"], sq_days, last_trading_days], axis=1
    ).sort_index()


def get_historical_sq_month() -> pd.DataFrame:
    import camelot

    tables = camelot.read_pdf(
        "https://www.jpx.co.jp/markets/derivatives/special-quotation/mklp7700000028jz-att/sq_his.pdf",
        pages="all",
    )
    raw_df = pd.concat([table.df.iloc[1:, :2] for table in tables]).iloc[:, :2]
    contract_month = []
    year = int(tables[0].df.iloc[1, 0].split("年")[0])
    for row in raw_df.iloc[:, 0]:
        if "年" in row:
            row_split = row.split("年")
            year = int(row_split[0])
            month = int(row_split[1].replace("月", ""))
        else:
            month = int(row.replace("月", ""))
        contract_month.append(f"{year}-{month:02}")

    final_settlement_prices = (
        raw_df.loc[:, 1].map(lambda x: float(x.replace(",", ""))).tolist()
    )
    return pd.DataFrame(
        {
            "ContractMonth": contract_month,
            "FinalSettlementPrices": final_settlement_prices,
        }
    )


def get_historical_sq_week() -> pd.DataFrame:
    import camelot

    tables = camelot.read_pdf(
        "https://www.jpx.co.jp/markets/derivatives/special-quotation/mklp7700000028jz-att/sq_his(mini,weekly).pdf",
        pages="all",
        flavor="stream",
    )
    raw_df = (
        pd.concat([table.df.iloc[2:, :] for table in tables])
        .reset_index(drop=True)
        .set_axis(["ym", "w", "sq"], axis=1)
    )
    ym = (
        raw_df.loc[:, "ym"]
        .replace("", pd.NA)
        .ffill()
        .str.split("年", expand=True)
        .set_axis(["y", "m"], axis=1)
    )
    year = ym.loc[:, "y"].astype(int)
    month = ym.loc[:, "m"].str.replace("月", "").astype(int)
    week = raw_df.loc[:, "w"].str.replace("第", "").str.replace("週", "").astype(int)
    ymw = pd.concat([year, month, week], axis=1)
    contract_month = ymw.apply(lambda x: f"{x.y}-{x.m:02}-W{x.w}", axis=1)
    final_settlement_prices = raw_df.loc[:, "sq"].str.replace(",", "").astype(float)
    return pd.DataFrame(
        {
            "ContractMonth": contract_month,
            "FinalSettlementPrices": final_settlement_prices,
        }
    )


def _read_trading_day(url: str) -> pd.DataFrame:
    return pd.read_excel(
        url,
        skiprows=1,
    ).iloc[:-2, 1:]


def _parse_contract_day(contract: pd.Series) -> pd.DataFrame:
    """「YYYY年M月D日限」を年・月・日の列に分ける"""
    ymd = contract.str.extract(r"^(\d+)年(\d+)月(\d+)日限$")
    unknown = contract[ymd.isna().any(axis=1)].to_list()
    if unknown:
        raise ValueError(f"限月取引の表記を解釈できません: {unknown}")
    return ymd.astype(int)


def _get_trading_day(raw_df: pd.DataFrame) -> pd.DataFrame:
    option = raw_df.groupby("商品").get_group("日経225オプション")
    contract_month_option_ = pd.to_datetime(option.loc[:, "限月取引"])
    contract_month_option = pd.DataFrame(
        {"y": contract_month_option_.dt.year, "m": contract_month_option_.dt.month}
    ).apply(lambda x: f"{x.y}-{x.m:02}", axis=1)
    trading_day_option = pd.DataFrame(
        {
            "ContractMonth": contract_month_option,
            "SpecialQuotationDay": pd.to_datetime(option.loc[:, "権利行使日"]),
            "LastTradingDay": pd.to_datetime(option.loc[:, "取引最終日"]),
        }
    )
    mini_option = raw_df.groupby("商品").get_group("日経225ミニオプション（金曜）")
    contract_month_mini_option = _parse_contract_day(
        mini_option.loc[:, "限月取引"]
    ).apply(lambda x: f"{x[0]}-{x[1]:02}-W{(x[2] - 1) // 7 + 1}", axis=1)
    trading_day_mini_option = pd.DataFrame(
        {
            "ContractMonth": contract_month_mini_option,
            "SpecialQuotationDay": pd.to_datetime(mini_option.loc[:, "権利行使日"]),
            "LastTradingDay": pd.to_datetime(mini_option.loc[:, "取引最終日"]),
        }
    )
    return pd.concat([trading_day_option, trading_day_mini_option]).reset_index(
        drop=True
    )


def _get_wednesday_trading_day(raw_df: pd.DataFrame) -> pd.DataFrame:
    option = raw_df.groupby("商品").get_group("日経225ミニオプション（水曜）")
    return pd.DataFrame(
        {
            "ContractMonth": _parse_contract_day(option.loc[:, "限月取引"]).apply(
                lambda x: f"{x[0]}-{x[1]:02}-{x[2]:02}", axis=1
            ),
            "SpecialQuotationDay": pd.to_datetime(option.loc[:, "権利行使日"]),
            "LastTradingDay": pd.to_datetime(option.loc[:, "取引最終日"]),
        }
    )


def get_trading_day() -> pd.DataFrame:
    return pd.concat(
        [
            _get_trading_day(_read_trading_day(TRADING_DAY_URL.format(year=2025))),
            _get_trading_day(_read_trading_day(TRADING_DAY_URL.format(year=2026))),
        ]
    ).reset_index(drop=True)


def get_historical_data() -> pd.DataFrame:
    historical_sq_month = get_historical_sq_month().set_index("ContractMonth")
    historical_sq_week = get_historical_sq_week().set_index("ContractMonth")
    trading_day = get_trading_day().set_index("ContractMonth")
    df = pd.concat(
        [pd.concat([historical_sq_month, historical_sq_week]), trading_day], axis=1
    )
    return df.drop(df.index[df.index.str.endswith("-W2")]).sort_index()


def store_historical_data() -> None:
    df = fill_na_days(get_historical_data()).reset_index(drop=False)
    table = pa.table(
        {
            "ContractMonth": pa.array(df.loc[:, "ContractMonth"], type=pa.string()),
            "SpecialQuotationDay": pa.array(
                df.loc[:, "SpecialQuotationDay"], type=pa.date32()
            ),
            "LastTradingDay": pa.array(df.loc[:, "LastTradingDay"], type=pa.date32()),
            "FinalSettlementPrices": pa.array(
                df.loc[:, "FinalSettlementPrices"], type=pa.float32()
            ),
        }
    )
    pq.write_table(table, data_dir / SQ_FILE)


def get_trading_day_urls() -> list[str]:
    """JPXのサイトに掲載されている、指数先物・オプションの取引最終日一覧のURLを返す"""
    res = requests.get(TRADING_DAY_INDEX_URL)
    res.raise_for_status()
    paths = re.findall(r'href="([^"]+/\d{4}_indexfutures_options_1_j\.xlsx)"', res.text)
    if not paths:
        raise ValueError(f"取引最終日一覧が見つかりません, {TRADING_DAY_INDEX_URL}")
    return [urljoin(TRADING_DAY_INDEX_URL, path) for path in paths]


def _add_contracts(file_path: str, trading_day: pd.DataFrame) -> None:
    """未登録の限月をSQ値なしで追加する"""
    rows = [
        (row.ContractMonth, row.SpecialQuotationDay.date(), row.LastTradingDay.date())
        for row in trading_day.itertuples()
    ]
    con = duckdb.connect(database=":memory:")
    con.execute(f"CREATE TABLE special_quotation AS SELECT * FROM '{file_path}'")
    con.executemany(
        "INSERT INTO special_quotation SELECT $1, $2, $3, NULL"
        " WHERE $1 NOT IN (SELECT ContractMonth FROM special_quotation)",
        rows,
    )
    con.execute(
        f"COPY (SELECT * FROM special_quotation ORDER BY ContractMonth) TO '{file_path}'"
    )


def add_trading_days(url: str) -> None:
    """
    JPXの取引最終日一覧にある限月をSQ値なしで追加する
    登録済みの限月は変更しない
    """
    raw_df = _read_trading_day(url)
    trading_day = _get_trading_day(raw_df)
    wednesday_trading_day = _get_wednesday_trading_day(raw_df)
    # 第2週の金曜限月は日経225オプションの限月と同じSQ日なので登録しない
    trading_day = trading_day[~trading_day["ContractMonth"].str.endswith("-W2")]

    logger.info(f"未登録の限月を追加します, {url}")
    _add_contracts(str(data_dir / SQ_FILE), trading_day)
    _add_contracts(str(data_dir / WEDNESDAY_SQ_FILE), wednesday_trading_day)


def add_published_contracts() -> None:
    """JPXのサイトに掲載されているすべての年の限月を追加する"""
    for url in get_trading_day_urls():
        add_trading_days(url)


def check_missing_prices(today: date) -> None:
    """SQ日を迎えたのにSQ値がない限月があれば例外を送出する"""
    missing = []
    for file_name in (SQ_FILE, WEDNESDAY_SQ_FILE):
        missing += duckdb.execute(
            f"SELECT ContractMonth FROM '{data_dir / file_name}'"
            " WHERE FinalSettlementPrices IS NULL AND SpecialQuotationDay <= $1"
            " ORDER BY SpecialQuotationDay",
            [today],
        ).fetchall()
    if missing:
        raise ValueError(f"SQ値がない限月があります: {[row[0] for row in missing]}")


def check_missing_prices_until_today() -> None:
    """定期実行の予定時刻を過ぎた日までの限月を検査する"""
    # 定期実行は遅れて日付をまたぐことがあり、当日の日付で検査すると公表前の値を欠損とみなすため
    now = datetime.now(ZoneInfo("Asia/Tokyo"))
    check_missing_prices((now - SCHEDULED_TIME).date())


def get_sq_data() -> tuple[int] | int:
    """
    SQ値を取得する
    https://www.jpx.co.jp/markets/derivatives/special-quotation/index.html
    """
    res = requests.get(
        "https://www.jpx.co.jp/markets/derivatives/special-quotation/index.html"
    )
    tree = html.fromstring(res.content)
    product_category_1 = tree.xpath(
        '//*[@id="readArea"]//div[@class="component-normal-table"]//table/tbody/tr[2]/td[1]'
    )[0].text_content()
    product_category_2 = tree.xpath(
        '//*[@id="readArea"]//div[@class="component-normal-table"]//table/tbody/tr[3]/td[1]'
    )[0].text_content()

    try:
        assert product_category_1.startswith("日経225")
        assert product_category_2.startswith("日経225ミニオプション")
    except AssertionError:
        logger.error(
            "Webサイトの構成が変更されている可能性があります, https://www.jpx.co.jp/markets/derivatives/special-quotation/index.html"
        )
        return 1

    sq_date_n225 = tree.xpath(
        '//*[@id="readArea"]//div[@class="component-normal-table"]//table/tbody/tr[2]/td[2]'
    )[0].text_content()
    sq_date_n225_mini = tree.xpath(
        '//*[@id="readArea"]//div[@class="component-normal-table"]//table/tbody/tr[3]/td[2]'
    )[0].text_content()
    sq_n225_raw = tree.xpath(
        '//*[@id="readArea"]//div[@class="component-normal-table"]//table/tbody/tr[2]/td[3]'
    )[0].text_content()
    sq_n225_mini_raw = tree.xpath(
        '//*[@id="readArea"]//div[@class="component-normal-table"]//table/tbody/tr[3]/td[3]'
    )[0].text_content()
    sq_n225 = float(sq_n225_raw.replace(",", ""))
    sq_n225_mini = float(sq_n225_mini_raw.replace(",", ""))
    return sq_date_n225, sq_n225, sq_date_n225_mini, sq_n225_mini


def _update_price(
    con: duckdb.DuckDBPyConnection, table: str, sq_date: str, price: float
) -> bool:
    """SQ日が一致する行のSQ値を更新し、該当する行があったかを返す"""
    updated = con.execute(
        f"UPDATE {table} SET FinalSettlementPrices = $1"
        " WHERE SpecialQuotationDay = $2 RETURNING ContractMonth",
        [price, sq_date],
    ).fetchall()
    return len(updated) > 0


def update_data() -> int:
    """
    直近のSQ値を更新する
    https://www.jpx.co.jp/markets/derivatives/special-quotation/index.html
    """
    sq_date_n225, sq_n225, sq_date_n225_mini, sq_n225_mini = get_sq_data()
    logger.info(f"日経225 SQ日: {sq_date_n225}, SQ値 {sq_n225}")
    logger.info(f"日経225ミニオプション SQ日: {sq_date_n225_mini}, SQ値 {sq_n225_mini}")

    files = {
        "friday": str(data_dir / SQ_FILE),
        "wednesday": str(data_dir / WEDNESDAY_SQ_FILE),
    }
    con = duckdb.connect(database=":memory:")
    for table, file_path in files.items():
        con.execute(f"CREATE TABLE {table} AS SELECT * FROM '{file_path}'")

    if not _update_price(con, "friday", sq_date_n225, sq_n225):
        raise ValueError(f"日経225に該当する限月がありません, SQ日: {sq_date_n225}")
    # JPXのページは金曜限月と水曜限月を区別しないため、SQ日がある方の表を更新する
    if not any(
        _update_price(con, table, sq_date_n225_mini, sq_n225_mini) for table in files
    ):
        raise ValueError(
            f"日経225ミニオプションに該当する限月がありません, SQ日: {sq_date_n225_mini}"
        )

    for table, file_path in files.items():
        logger.info(f"{file_path} に書き込みます")
        con.execute(f"COPY (SELECT * FROM {table}) TO '{file_path}'")
    return 0


if __name__ == "__main__":
    # store_historical_data()
    code = update_data()
    sys.exit(code)
