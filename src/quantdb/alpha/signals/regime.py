"""거시지표의 방향으로 위험자산 보유 여부를 판단한다."""

import numpy as np
import pandas as pd


def rising(values: pd.Series, month: pd.Period | None = None) -> dict:
    """기준월(기본값은 최신월)이 전월보다 높을 때만 risk_on이다. 보합과 하락은 False다.

    values는 월 PeriodIndex를 갖는다. 두 달 중 하나라도 없으면 보합으로 처리하지 않고 중단한다.
    """
    month = values.index.max() if month is None else month
    current, previous = values.get(month), values.get(month - 1)
    if not all(pd.notna(x) and np.isfinite(x) for x in (current, previous)):
        raise ValueError(f"Missing consecutive values at {month}")
    return {
        "month": str(month),
        "value": float(current),
        "previous": float(previous),
        "risk_on": bool(current > previous),
    }
