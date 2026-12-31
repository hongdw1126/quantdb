"""한 번의 투자 판단에서 볼 수 있는 데이터 꾸러미."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date

import pandas as pd


@dataclass(frozen=True)
class MarketView:
    """판단 시점 이후의 관측치를 이미 제거한 표 모음이다. 부품은 이 표만 사용한다.

    signal_dates는 현재를 포함한 과거 신호일이고 entry는 이번 체결일이다.
    """

    signal_dates: tuple[date, ...]
    tables: Mapping[str, pd.DataFrame]
    entry: date

    @property
    def signal_date(self) -> date:
        return self.signal_dates[-1]

    def table(self, name: str) -> pd.DataFrame:
        if name not in self.tables:
            raise ValueError(f"Missing data table: {name}")
        return self.tables[name]
