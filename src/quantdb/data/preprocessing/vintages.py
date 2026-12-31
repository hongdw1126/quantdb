"""발표할 때마다 과거 값이 바뀌는 지표를 당시 판본으로 조회한다."""

from datetime import datetime

import pandas as pd

from quantdb.core import utc


def assume_available(editions: pd.Series, day: int, timezone: str) -> pd.Series:
    """발표일이 없는 월별 판본에, 발표월의 지정일 0시부터 이용 가능하다는 가정을 붙인다."""
    if not 1 <= day <= 28:
        raise ValueError("Availability day must be between 1 and 28")
    local = editions.dt.to_timestamp() + pd.Timedelta(days=day - 1)
    return local.dt.tz_localize(timezone).dt.tz_convert("UTC")


def latest_vintage(vintages: pd.DataFrame, decision_at: datetime) -> tuple[pd.Period, pd.Series]:
    """판단 시각까지 이용 가능한 가장 최근 판본 하나를 고른다. 판본끼리 값을 섞지 않는다.

    입력 열은 edition, month, value, available_at이며 관측월을 인덱스로 하는 값을 반환한다.
    """
    known = vintages.loc[vintages.available_at <= utc(decision_at)]
    if known.empty:
        raise ValueError(f"No vintage available by {decision_at}")
    edition = known.edition.max()
    return edition, known.loc[known.edition.eq(edition)].set_index("month").value.sort_index()
