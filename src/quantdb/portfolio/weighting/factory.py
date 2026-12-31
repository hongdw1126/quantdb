"""선정한 종목에 투자금을 나누는 방식을 이름으로 고른다."""

from typing import ClassVar, Protocol

import pandas as pd
from pydantic import Field
from pydantic.dataclasses import dataclass

from quantdb.core.factory import PART, build
from quantdb.core.interfaces.view import MarketView
from quantdb.portfolio.weighting.equal import equal_weight
from quantdb.portfolio.weighting.inverse_volatility import inverse_volatility
from quantdb.portfolio.weighting.market_cap import market_cap_weight


class Weighting(Protocol):
    requires: ClassVar[tuple[str, ...]]

    def calculate(self, selected: list[str], view: MarketView) -> pd.Series:
        """선정 종목 안에서 합이 1인 비중을 반환한다."""
        ...


@dataclass(frozen=True, config=PART)
class Equal:
    requires: ClassVar = ()

    def calculate(self, selected: list[str], view: MarketView | None = None) -> pd.Series:
        names = pd.Index(selected, name="listing_id")
        return equal_weight(names.to_frame()).weight


@dataclass(frozen=True, config=PART)
class InverseVolatility:
    requires: ClassVar = ("close",)
    sessions: int = Field(ge=2)

    def calculate(self, selected: list[str], view: MarketView) -> pd.Series:
        close = view.table("close")[selected].tail(self.sessions + 1)
        if len(close) <= self.sessions:
            raise ValueError("Complete return history required for inverse volatility")
        returns = close.where(close > 0).pct_change(fill_method=None).iloc[1:]
        return inverse_volatility(returns)


@dataclass(frozen=True, config=PART)
class MarketCap:
    requires: ClassVar = ("market_cap",)

    def calculate(self, selected: list[str], view: MarketView) -> pd.Series:
        caps = view.table("market_cap")
        if caps.empty or caps.index[-1] != pd.Timestamp(view.signal_date):
            raise ValueError("Market caps missing on signal date")
        return market_cap_weight(caps.iloc[-1].reindex(selected))


WEIGHTINGS = {"equal": Equal, "inverse_volatility": InverseVolatility, "market_cap": MarketCap}


def create_weighting(name: str, params: dict | None = None) -> Weighting:
    return build("weighting", WEIGHTINGS, name, params)
