"""시가총액에 비례해 비중을 부여한다."""

import numpy as np
import pandas as pd


def market_cap_weight(market_caps: pd.Series) -> pd.Series:
    """판단 시점의 같은 통화 시가총액을 사용한다. 결측이나 0은 제외하지 않고 오류로 처리한다."""
    if market_caps.empty or not np.isfinite(market_caps).all() or (market_caps <= 0).any():
        raise ValueError("Positive market caps required")
    return market_caps / market_caps.sum()
