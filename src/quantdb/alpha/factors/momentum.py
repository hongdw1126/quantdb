"""과거 가격으로 종목별 모멘텀을 계산한다."""

import pandas as pd


def price_momentum(close: pd.DataFrame, lookback: int, skip: int = 0) -> pd.DataFrame:
    """P[t-skip] / P[t-lookback] - 1. 행은 거래 세션, 열은 종목이다.

    기간 단위는 행(세션)이다. 두 가격 중 하나가 없거나 양수가 아니면 결측으로 둔다.
    """
    if not 0 <= skip < lookback:
        raise ValueError("Expected 0 <= skip < lookback")
    if not close.index.is_monotonic_increasing or not close.index.is_unique:
        raise ValueError("Sessions must be unique and ascending")
    prices = close.where(close > 0)
    return prices.shift(skip) / prices.shift(lookback) - 1
