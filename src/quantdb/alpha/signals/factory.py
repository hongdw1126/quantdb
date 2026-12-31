"""위험자산 보유 여부를 판단하는 방식을 이름으로 고른다."""

from typing import ClassVar, Protocol

import pandas as pd
from pydantic import Field
from pydantic.dataclasses import dataclass

from quantdb.alpha.signals.regime import rising
from quantdb.core.factory import PART, build
from quantdb.core.interfaces.view import MarketView


class Regime(Protocol):
    requires: ClassVar[tuple[str, ...]]

    def evaluate(self, view: MarketView) -> dict:
        """risk_on과 판단 근거를 반환한다."""
        ...


@dataclass(frozen=True, config=PART)
class Rising:
    """체결 전까지 공개된 최신 CLI 판본에서 기준월이 전월보다 높은지 본다.

    lag_months가 없으면 최신월, 있으면 체결월보다 그만큼 앞선 달이 기준월이다.
    그 달이 아직 공개되지 않았으면 공개된 최신월을 쓴다. 실제로 쓴 달은 month에 남는다.
    """

    requires: ClassVar = ("cli",)
    lag_months: int | None = Field(default=None, ge=1)

    def evaluate(self, view: MarketView) -> dict:
        known = view.table("cli")
        if known.empty:
            raise ValueError(f"No CLI vintage at {view.signal_date}; set a later start date")
        # 월은 YYYY-MM 문자열이므로 사전순과 시간순이 같다.
        edition = known.edition.max()
        values = known.loc[known.edition.eq(edition)].set_index("month").value
        values.index = values.index.astype("period[M]")
        month = None
        if self.lag_months is not None:
            month = min(pd.Period(view.entry, freq="M") - self.lag_months, values.index.max())
        return {"edition": edition, **rising(values, month)}


@dataclass(frozen=True, config=PART)
class AlwaysOn:
    requires: ClassVar = ()

    def evaluate(self, view: MarketView) -> dict:
        return {"risk_on": True}


REGIMES = {"rising": Rising, "none": AlwaysOn}


def create_regime(name: str, params: dict | None = None) -> Regime:
    return build("regime", REGIMES, name, params)
