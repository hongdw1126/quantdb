"""유효 횡단면에서 팩터별 순위를 계산한다."""

import pandas as pd


def preprocess(raw: pd.DataFrame) -> pd.DataFrame:
    """유효 종목을 백분위 순위로 변환하며 동점은 평균 순위를 사용한다."""
    ranks = raw.drop(columns="size", errors="ignore").rank(pct=True, method="average")
    if "size" in raw:
        ranks["size"] = raw["size"].rank(pct=True, method="average", ascending=False)
    return ranks
