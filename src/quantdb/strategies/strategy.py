"""역할별 부품을 묶어 한 번의 투자 판단을 내리는 전략 객체."""

from collections.abc import Mapping
from dataclasses import dataclass, replace

import pandas as pd

from quantdb.alpha.factors.factory import Factor
from quantdb.alpha.operators.factory import Normalizer
from quantdb.alpha.selection.factory import Selection
from quantdb.alpha.signals.composite import weighted_score
from quantdb.alpha.signals.factory import Regime
from quantdb.core.interfaces.view import MarketView
from quantdb.portfolio.weighting.factory import Weighting
from quantdb.portfolio.weighting.fallback import fill_shortfall


@dataclass(frozen=True)
class Strategy:
    """부품을 갖고 있다가 판단 시점의 자료(view)를 받으면 점수와 목표 비중을 답한다.

    mix는 팩터 점수의 혼합 비율이며 투자금 비중이 아니다. fallback은 위험 회피 구간과
    종목이 부족한 자리에 보유하는 자산이다.
    """

    universe: tuple[str, ...]
    factors: Mapping[str, Factor]
    mix: Mapping[str, float]
    normalizer: Normalizer
    selection: Selection
    regime: Regime
    weighting: Weighting
    fallback: str | None = None

    def __post_init__(self):
        if not self.universe or len(set(self.universe)) != len(self.universe):
            raise ValueError("Universe must be non-empty and unique")
        if not self.factors or set(self.factors) != set(self.mix):
            raise ValueError("Each factor needs one mix weight")
        if self.fallback in self.universe:
            raise ValueError("Fallback asset must be outside the universe")

    @property
    def assets(self) -> list[str]:
        return [*self.universe, *([self.fallback] if self.fallback else [])]

    def check(self, tables: Mapping[str, pd.DataFrame]) -> None:
        """부품이 읽는 표와 투자 대상의 가격이 모두 있는지 확인한다."""
        for part in (*self.factors.values(), self.regime, self.weighting):
            missing = sorted(set(part.requires) - set(tables))
            if missing:
                raise ValueError(f"{type(part).__name__} needs missing data tables: {missing}")
        unknown = sorted(set(self.assets) - set(tables["close"]))
        if unknown:
            raise ValueError(f"No prices for: {unknown}")

    def signals(self, view: MarketView) -> pd.DataFrame:
        """종목별 팩터 값과 합산 점수(score). 순위를 매길 수 없는 종목의 점수는 결측이다."""
        names = list(self.universe)
        raw = pd.DataFrame({key: part.calculate(view, names) for key, part in self.factors.items()})
        # 신호일에 가격이 없는 상장 전·폐지 종목은 순위에서 제외한다.
        priced = view.table("close").loc[pd.Timestamp(view.signal_date), names].gt(0)
        valid = raw.loc[priced].dropna()
        score = pd.Series(dtype=float)
        if len(valid):
            score = weighted_score(self.normalizer.transform(valid), self.mix)
        return raw.assign(score=score).rename_axis("listing_id")

    def allocate(self, view: MarketView, signals: pd.DataFrame) -> tuple[dict, pd.Series]:
        """계산해 둔 점수로 시장 국면의 판단 근거와 합이 1인 목표 비중을 정한다."""
        state = self.regime.evaluate(view)
        score = signals.score.dropna()
        chosen, slots = self.selection.select(score) if state["risk_on"] and len(score) else ([], 1)
        weights = self.weighting.calculate(chosen, view) if chosen else pd.Series(dtype=float)
        if len(chosen) < slots:
            if self.fallback is None:
                at = view.signal_date
                raise ValueError(f"Only {len(chosen)} of {slots} listings at {at}; set fallback")
            weights = fill_shortfall(weights, slots, self.fallback)
        return state, weights

    def weights(self, view: MarketView) -> pd.Series:
        return self.allocate(view, self.signals(view))[1]

    def replace(self, **parts) -> "Strategy":
        """일부 부품만 바꾼 새 전략을 만든다. 원래 전략은 그대로 둔다."""
        return replace(self, **parts)
