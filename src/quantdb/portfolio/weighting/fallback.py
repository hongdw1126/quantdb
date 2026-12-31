"""선정 종목이 부족하거나 위험 회피 구간일 때 대체 자산을 채운다."""

import pandas as pd


def fill_shortfall(weights: pd.Series, slots: int, fallback: str) -> pd.Series:
    """목표 종목 수보다 적게 선정되면 빈자리 비율만큼 대체 자산에 배분한다.

    5자리 중 3종목이면 기존 비중의 합을 3/5로 줄이고 2/5를 대체 자산에 둔다.
    빈 비중을 전달하면 대체 자산 100%가 된다.
    """
    if slots <= 0 or len(weights) > slots or fallback in weights.index:
        raise ValueError("Invalid slots or fallback asset")
    filled = weights * (len(weights) / slots)
    empty = slots - len(weights)
    if empty:
        filled = pd.concat([filled, pd.Series({fallback: empty / slots})])
    return filled
