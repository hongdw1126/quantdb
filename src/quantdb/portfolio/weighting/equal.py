"""선정된 종목에 동일한 자본 비중을 부여한다."""

import pandas as pd


def equal_weight(selected: pd.DataFrame) -> pd.DataFrame:
    if selected.empty:
        raise ValueError("Empty selection")
    return selected.assign(weight=1.0 / len(selected))
