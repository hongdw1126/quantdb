"""이름으로 팩터를 고른다. 계산식은 momentum.py와 earnings.py에 있다."""

from typing import ClassVar, Protocol

import pandas as pd
from pydantic import Field
from pydantic.dataclasses import dataclass

from quantdb.alpha.factors.earnings import revision, weighted_level
from quantdb.alpha.factors.momentum import price_momentum
from quantdb.core.factory import PART, build
from quantdb.core.interfaces.view import MarketView


class Factor(Protocol):
    requires: ClassVar[tuple[str, ...]]

    def calculate(self, view: MarketView, universe: list[str]) -> pd.Series:
        """신호일의 종목별 값. 클수록 우선하며 계산할 수 없는 종목은 결측이다."""
        ...


@dataclass(frozen=True, config=PART)
class PriceMomentum:
    requires: ClassVar = ("close",)
    lookback: int = Field(gt=0)
    skip: int = Field(ge=0)

    def calculate(self, view: MarketView, universe: list[str]) -> pd.Series:
        close = view.table("close")[universe].tail(self.lookback + 1)
        return price_momentum(close, self.lookback, self.skip).iloc[-1]


@dataclass(frozen=True, config=PART)
class EpsRevision:
    """구성종목 비중으로 집계한 EPS를 months개월 전 이하의 최근 신호일과 비교한다."""

    requires: ClassVar = ("holdings", "eps")
    months: int = Field(gt=0)
    min_coverage: float = Field(gt=0, le=1)

    def calculate(self, view: MarketView, universe: list[str]) -> pd.Series:
        at = pd.Timestamp(view.signal_date)
        limit = at - pd.DateOffset(months=self.months)
        past = [d for d in view.signal_dates if pd.Timestamp(d) <= limit]
        if not past:
            return pd.Series(float("nan"), index=universe)
        dates = [pd.Timestamp(past[-1]), at]
        levels = pd.concat([self._levels(view, day, universe) for day in dates])
        result = revision(levels, self.months, self.min_coverage)
        return result.loc[result["at"].eq(at)].set_index("id").revision.reindex(universe)

    @staticmethod
    def _levels(view: MarketView, at: pd.Timestamp, universe: list[str]) -> pd.DataFrame:
        holdings, eps = view.table("holdings"), view.table("eps").loc[:at]
        holdings = holdings.iloc[: holdings["date"].searchsorted(at, side="right")]
        rows = []
        if len(eps):
            # 종목마다 해당 시점의 가장 최근 구성 명단 하나를 쓴다.
            latest = holdings.drop_duplicates("id", keep="last").set_index("id")["date"]
            recent = holdings.loc[holdings["date"].isin(latest.unique())]
            for name, group in recent.groupby("id", observed=True):
                if name in universe:
                    members = group.loc[group["date"].eq(latest[name])]
                    weights = members.set_index("member").weight
                    level, coverage = weighted_level(weights, eps.iloc[-1])
                    rows.append((at, name, level, coverage))
        return pd.DataFrame(rows, columns=["at", "id", "level", "coverage"])


FACTORS = {"price_momentum": PriceMomentum, "eps_revision": EpsRevision}


def create_factor(name: str, params: dict | None = None) -> Factor:
    return build("factor", FACTORS, name, params)
