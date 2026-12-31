"""점수와 동점 규칙에 따라 종목을 선택한다."""

import pandas as pd


def select_top(scores: pd.DataFrame, top_n: int) -> pd.DataFrame:
    """동점은 상장 ID 순으로 선정하며 종목이 부족하면 오류를 낸다."""
    if scores.score.isna().any() or len(scores) < top_n:
        raise ValueError("Insufficient valid cross-section")
    return scores.sort_values(["score", "listing_id"], ascending=[False, True]).head(top_n).copy()
