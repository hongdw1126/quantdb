"""종목별 특성값을 계산하고 횡단면 점수로 변환한다."""

import numpy as np
import pandas as pd

from quantdb.alpha.factors.characteristics import characteristics
from quantdb.alpha.operators.ranks import preprocess
from quantdb.core import ResearchDataset, Settings, SignalFrame


def active_weights(value_weight: float, size_weight: float) -> dict[str, float]:
    weights = {
        "value": (1 - size_weight) * value_weight,
        "momentum": (1 - size_weight) * (1 - value_weight),
        "size": size_weight,
    }
    return {factor: weight for factor, weight in weights.items() if weight > 0}


def weighted_score(ranked: pd.DataFrame, weights: dict[str, float]) -> pd.Series:
    """팩터별 점수를 정해진 비율로 합산한다. 사용하는 팩터 중 하나라도 결측이면 결측이다."""
    used = pd.Series(weights, dtype=float)
    used = used[used != 0]
    if used.empty or (used < 0).any() or not np.isclose(used.sum(), 1):
        raise ValueError("Factor weights must be nonnegative and sum to one")
    return ranked[used.index].mul(used).sum(axis=1, min_count=len(used))


def combine(ranked: pd.DataFrame, value_weight: float, size_weight: float = 0) -> pd.Series:
    """비중이 양수인 팩터의 순위만 가중합한다."""
    return weighted_score(ranked, active_weights(value_weight, size_weight))


def calculate_signals(data: ResearchDataset, settings: Settings) -> SignalFrame:
    """가치는 주당 장부가를 종가로 나눈 값이며 모멘텀은 해당 종가의 L세션 전 대비 수익률이다. 판단은 매일 종가에 수행하며 결측 종목은 제외한다."""
    required = list(active_weights(settings.value_weight, settings.size_weight))
    records = []
    for at, raw in characteristics(data, settings):
        raw = raw.dropna(subset=required)
        ranks = preprocess(raw)
        for listing, score in combine(ranks, settings.value_weight, settings.size_weight).items():
            records.append(
                dict(
                    decision_at=at,
                    listing_id=listing,
                    score=score,
                    raw_value=raw.loc[listing, "value"],
                    raw_momentum=raw.loc[listing, "momentum"],
                    raw_size=raw.loc[listing, "size"],
                    size_rank=ranks.loc[listing, "size"],
                    value_rank=ranks.loc[listing, "value"],
                    momentum_rank=ranks.loc[listing, "momentum"],
                )
            )
    columns = [
        "decision_at",
        "listing_id",
        "score",
        "raw_value",
        "raw_momentum",
        "raw_size",
        "size_rank",
        "value_rank",
        "momentum_rank",
    ]
    return SignalFrame(pd.DataFrame(records, columns=columns), data.release_id)
