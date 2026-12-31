"""변동성이 낮은 종목에 더 큰 비중을 부여한다."""

import numpy as np
import pandas as pd


def inverse_volatility(returns: pd.DataFrame) -> pd.Series:
    """표본 표준편차의 역수에 비례한다. 판단 시점까지의 수익률만 전달해야 한다."""
    if len(returns) < 2 or returns.empty or not np.isfinite(returns).all().all():
        raise ValueError("Complete return history required for inverse volatility")
    volatility = returns.std(ddof=1)
    if (volatility <= 0).any():
        raise ValueError("Zero volatility cannot be inverted")
    inverse = 1 / volatility
    return inverse / inverse.sum()
