"""ECB 일별 EUR 기준환율. 교차환율은 같은 공표일의 값으로만 계산한다."""

from datetime import date
from io import BytesIO

import pandas as pd
from pandas.tseries.holiday import AbstractHolidayCalendar, EasterMonday, GoodFriday, Holiday

BASE = "https://data-api.ecb.europa.eu/service/data/EXR"
CURRENCIES = ("IDR", "CNY", "USD")


class TargetCalendar(AbstractHolidayCalendar):
    rules = [
        Holiday("New Year", month=1, day=1),
        GoodFriday,
        EasterMonday,
        Holiday("Labour Day", month=5, day=1),
        Holiday("Christmas", month=12, day=25),
        Holiday("Boxing Day", month=12, day=26),
    ]


def reference_dates(start: date, end: date) -> pd.DatetimeIndex:
    weekdays = pd.bdate_range(start, end)
    return weekdays.difference(TargetCalendar().holidays(start, end))


def rates_url(start: date, end: date) -> str:
    return f"{BASE}/D.{'+'.join(CURRENCIES)}.EUR.SP00.A?startPeriod={start}&endPeriod={end}&format=csvdata"


def parse_rates(raw: bytes) -> pd.DataFrame:
    df = pd.read_csv(BytesIO(raw), dtype=str, keep_default_na=False)
    if df.empty:
        return pd.DataFrame()
    currency = df["CURRENCY"]
    expected = {
        "FREQ": "D",
        "CURRENCY_DENOM": "EUR",
        "EXR_TYPE": "SP00",
        "EXR_SUFFIX": "A",
        "OBS_STATUS": "A",
        "UNIT": currency,
        "UNIT_MULT": "0",
        "KEY": "EXR.D." + currency + ".EUR.SP00.A",
    }
    if set(currency) != set(CURRENCIES) or any(
        not df[key].eq(value).all() for key, value in expected.items()
    ):
        raise ValueError("Unexpected ECB series, currency, scale or observation status")
    df["date"] = pd.to_datetime(df["TIME_PERIOD"], format="%Y-%m-%d")
    if df["date"].isna().any() or df.duplicated(["date", "CURRENCY"]).any():
        raise ValueError("Invalid or duplicate ECB date/currency")
    if any(not group.date.is_monotonic_increasing for _, group in df.groupby("CURRENCY")):
        raise ValueError("Unsorted ECB observations")
    df["OBS_VALUE"] = pd.to_numeric(df["OBS_VALUE"], errors="coerce")
    rates = df.pivot(index="date", columns="CURRENCY", values="OBS_VALUE")
    for base in ("CNY", "USD"):
        rates[f"idr_per_{base.lower()}"] = rates.IDR / rates[base]
    return rates.rename(columns={c: f"{c.lower()}_per_eur" for c in CURRENCIES}).rename_axis(
        columns=None
    )
