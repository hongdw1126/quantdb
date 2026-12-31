"""Upbit Indonesia의 IDR-BTC 거래 월봉. 지수나 다른 거래소 체결가와 합치지 않는다."""

import json
from datetime import date, timedelta
from urllib.parse import urlencode

import pandas as pd


def candles_url(start: date, end: date) -> str:
    months = pd.period_range(start, end, freq="M")
    if not 1 <= len(months) <= 200 or end != months[-1].end_time.date():
        raise ValueError("Request up to 200 months ending on a UTC month-end")
    params = urlencode(
        {"market": "IDR-BTC", "to": f"{end + timedelta(days=1)}T00:00:00Z", "count": len(months)}
    )
    return "https://id-api.upbit.com/v1/candles/months?" + params


def parse_candles(raw: bytes) -> pd.DataFrame:
    rows = json.loads(raw)
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise ValueError("Invalid Upbit candle array")
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(rows)
    months = pd.to_datetime(df["candle_date_time_utc"], format="%Y-%m-%dT%H:%M:%S")
    if not (
        df["market"].eq("IDR-BTC").all()
        and months.is_monotonic_decreasing
        and months.is_unique
        and months.dt.is_month_start.all()
        and months.eq(months.dt.normalize()).all()
        and df["first_day_of_period"].eq(months.dt.strftime("%Y-%m-%d")).all()
    ):
        raise ValueError("Invalid market, month boundary, order or duplicate candle")
    # 마지막 체결 timestamp는 공표 시각이 아니다. 월 경계는 UTC로만 해석한다.
    last = pd.to_datetime(df["timestamp"], unit="ms", utc=True).dt.tz_localize(None)
    if not last.dt.to_period("M").eq(months.dt.to_period("M")).all():
        raise ValueError("Last trade outside candle month")
    prices = df[
        [
            "opening_price",
            "high_price",
            "low_price",
            "trade_price",
            "candle_acc_trade_volume",
            "candle_acc_trade_price",
        ]
    ].apply(pd.to_numeric)
    for field in ("opening_price", "trade_price"):
        if not prices[field].between(prices.low_price, prices.high_price).all():
            raise ValueError("Inconsistent OHLC")
    prices.columns = ["open", "high", "low", "close", "volume_btc", "turnover_idr"]
    prices.index = pd.DatetimeIndex(months + pd.offsets.MonthEnd(0), name="date")
    prices["last_trade_utc"] = last.dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ").to_numpy()
    return prices.sort_index()
