"""공개 시점과 기록 시점을 동시에 적용한다."""

import pandas as pd

from quantdb.core import AsOfQuery, utc


def facts_as_of(facts: pd.DataFrame, query: AsOfQuery) -> pd.DataFrame:
    """판단 시각에 공개됐고 기록 기준 시각에 저장된 최신 정정본을 고른 뒤 품질을 검사한다."""
    decision, recorded = utc(query.decision_at), utc(query.recorded_as_of)
    visible = facts.loc[(facts.available_at <= decision) & (facts.recorded_at <= recorded)]
    keys = ["security_id", "field", "period_end", "statement_basis"]
    latest = visible.sort_values(
        ["available_at", "recorded_at", "source_revision"]
    ).drop_duplicates(keys, keep="last")
    return latest.loc[latest.quality.isin(query.allowed_quality)].copy()
