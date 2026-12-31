"""구성종목 이익 전망을 묶음(ETF·섹터) 단위로 집계하고 변화율을 계산한다."""

import numpy as np
import pandas as pd


def weighted_level(weights: pd.Series, values: pd.Series) -> tuple[float, float]:
    """유효값이 있는 구성종목의 비중가중평균과, 양의 비중 중 유효값이 차지하는 비율을 반환한다."""
    weights = weights[weights > 0]
    total = weights.sum()
    if not total:
        return float("nan"), 0.0
    known = values.reindex(weights.index).to_numpy(dtype=float)
    valid = np.isfinite(known)
    used = weights.to_numpy(dtype=float)[valid]
    covered = used.sum()
    level = float((used * known[valid]).sum() / covered) if covered else float("nan")
    return level, float(covered / total)


def revision(levels: pd.DataFrame, months: int, min_coverage: float) -> pd.DataFrame:
    """months개월 전 이하의 가장 최근 관측치 대비 변화율을 계산한다.

    입력 열은 at, id, level, coverage다. 두 시점의 coverage가 모두 기준 이상이고
    과거 값이 양수일 때만 유효하다. 비교할 과거 관측치가 없는 행은 제외한다.
    """
    if months <= 0 or not 0 < min_coverage <= 1:
        raise ValueError("Invalid revision parameters")
    if levels.duplicated(["at", "id"]).any():
        raise ValueError("Duplicate level observations")
    records = []
    for name, group in levels.sort_values("at").groupby("id", sort=False):
        times = pd.DatetimeIndex(pd.to_datetime(group["at"]))
        for position, now in enumerate(group.itertuples(index=False)):
            prior = times.searchsorted(times[position] - pd.DateOffset(months=months), side="right")
            if not prior:
                continue
            old = group.iloc[prior - 1]
            valid = min(now.coverage, old.coverage) >= min_coverage and old.level > 0
            records.append(
                {
                    "at": now.at,
                    "id": name,
                    "revision": now.level / old.level - 1 if valid else float("nan"),
                    "level": now.level,
                    "coverage": now.coverage,
                    "prior_level": old.level,
                    "prior_coverage": old.coverage,
                }
            )
    columns = ["at", "id", "revision", "level", "coverage", "prior_level", "prior_coverage"]
    return pd.DataFrame(records, columns=columns)
