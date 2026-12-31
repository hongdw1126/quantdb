"""전략을 과거 자료에 적용해 거래와 성과를 답하는 백테스트 객체."""

from dataclasses import dataclass, field, replace
from datetime import date
from functools import cached_property

import pandas as pd

from quantdb.backtest.vectorized.engine import VectorizedEngine
from quantdb.core import BacktestRequest, PortfolioTarget, Settings
from quantdb.core.interfaces.view import MarketView
from quantdb.data.api.tables import ResearchTables
from quantdb.evaluation.performance.metrics import cagr, evaluate
from quantdb.portfolio.rebalancing.schedule import Monthly
from quantdb.strategies.strategy import Strategy


@dataclass(frozen=True, eq=False)
class Backtest:
    """전략, 자료, 매매일과 엔진을 갖는다. 처음 물을 때 한 번 계산하고 결과를 기억한다.

    조건을 바꾸려면 replace로 새 객체를 만든다. 전달한 자료는 계산 뒤에 고치지 않는다.
    """

    strategy: Strategy
    data: ResearchTables
    schedule: Monthly
    settings: Settings
    start: date | None = None
    end: date | None = None
    engine: VectorizedEngine = field(default_factory=VectorizedEngine)

    def replace(self, **parts) -> "Backtest":
        return replace(self, **parts)

    @cached_property
    def _dates(self) -> list[tuple[date, date]]:
        """(직전 거래일인 신호일, 체결일) 목록. 기간 이전의 신호일도 과거 비교에 쓴다."""
        sessions = [day.date() for day in self.data.tables["close"].index]
        position = {day: i for i, day in enumerate(sessions)}
        entries = [d for d in self.schedule.sessions(sessions) if position[d]]
        return [(sessions[position[d] - 1], d) for d in entries]

    def _in_period(self, entry: date) -> bool:
        return not ((self.start and entry < self.start) or (self.end and entry > self.end))

    def _view(self, number: int) -> MarketView:
        signal_dates = tuple(at for at, _ in self._dates[: number + 1])
        return self.data.view(signal_dates, self._dates[number][1])

    def view(self, on: date | None = None) -> MarketView:
        """on 이전의 가장 최근 리밸런싱(기본값은 마지막)에서 볼 수 있던 자료."""
        numbers = [
            i
            for i, (_, entry) in enumerate(self._dates)
            if self._in_period(entry) and (on is None or entry <= on)
        ]
        if not numbers:
            raise ValueError(f"No rebalance on or before {on}")
        return self._view(numbers[-1])

    @cached_property
    def _decisions(self) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
        """리밸런싱마다 당시 볼 수 있던 표만 전략에 주고 답을 모은다."""
        self.strategy.check(self.data.tables)
        calendar, signals, targets = [], [], []
        for number, (at, entry) in enumerate(self._dates):
            if not self._in_period(entry):
                continue
            view = self._view(number)
            scores = self.strategy.signals(view)
            eligible = int(scores.score.notna().sum())
            if not eligible and not calendar:
                continue  # 팩터 계산에 필요한 과거 자료가 쌓이기 전이다.
            state, weights = self.strategy.allocate(view, scores)
            calendar.append({"signal": at, "entry": entry, **state, "eligible": eligible})
            signals.append(scores.assign(signal=at).reset_index())
            targets.append(
                pd.DataFrame(
                    {"signal": at, "listing_id": weights.index, "weight": weights.to_numpy()}
                )
            )
        if not calendar:
            raise ValueError("No rebalance date has usable signals")
        return (
            pd.DataFrame(calendar),
            pd.concat(signals, ignore_index=True),
            pd.concat(targets, ignore_index=True),
        )

    @cached_property
    def _ledger(self) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
        """첫 신호일 종가부터 종료일까지 엔진으로 체결해 일별 원장을 만든다."""
        data, targets = self.data, self._decisions[2]
        held = sorted(set(targets.listing_id))
        start = pd.Timestamp(targets.signal.min())
        end = pd.Timestamp(self.end) if self.end else None
        columns = {}
        for name in ("open", "close"):
            wide = data.tables[name].loc[start:end].reindex(columns=held)
            wide = wide.rename_axis(index="date", columns="listing_id")
            columns[name] = wide.stack(future_stack=True)
        # 시가·종가가 모두 없는 미상장 구간만 제외한다. 한쪽만 없으면 엔진이 거부한다.
        prices = pd.DataFrame(columns).dropna(how="all").reset_index()
        days = prices["date"].dt.date
        prices = prices.assign(
            open_at=data.session_time(days, "open"), close_at=data.session_time(days, "close")
        )
        release = self.settings.dataset_release_id
        frame = targets.assign(decision_at=data.session_time(targets.signal, "close"))
        target = PortfolioTarget(
            frame[["decision_at", "listing_id", "weight"]], data.market["currency"], release
        )
        nav, weights, trades = self.engine.simulate(
            BacktestRequest(prices, target, self.settings, release)
        )
        nav = nav.assign(date=nav["at"].dt.tz_convert(data.market["timezone"]).dt.date)
        return nav, weights, trades

    def calendar(self) -> pd.DataFrame:
        """리밸런싱별 신호일, 체결일과 시장 국면의 판단 근거."""
        return self._decisions[0].copy()

    def signals(self) -> pd.DataFrame:
        """리밸런싱별 팩터 값과 점수."""
        return self._decisions[1].copy()

    def targets(self) -> pd.DataFrame:
        """리밸런싱별 목표 비중."""
        return self._decisions[2].copy()

    def nav(self) -> pd.DataFrame:
        """일별 순자산과 비용 차감 후 수익률. 첫 행은 투자 전 시작값이다."""
        return self._ledger[0].copy()

    def weights(self) -> pd.DataFrame:
        """가격 변동을 반영한 일별 실제 비중."""
        return self._ledger[1].copy()

    def trades(self) -> pd.DataFrame:
        return self._ledger[2].copy()

    @cached_property
    def _results(self) -> dict[str, dict]:
        nav = self._ledger[0]
        held = nav.iloc[1:]
        series = {"strategy": held[["net_return", "cost"]]}
        benchmark = self.data.tables.get("benchmark")
        if benchmark is not None:
            index = benchmark.reindex(pd.DatetimeIndex(held.date))
            if index.isna().any().any():
                raise ValueError("Missing benchmark return")
            for name in index:
                series[name] = pd.DataFrame({"net_return": index[name].to_numpy(), "cost": 0.0})
        results = {}
        for name, frame in series.items():
            metrics = evaluate(frame, self.settings.annualization)
            # 252세션 연율 수익률은 실제 거래일 수와 달라 CAGR과 혼동되므로 남기지 않는다.
            del metrics["annualized_return"]
            span = nav.date.iloc[0], nav.date.iloc[-1]
            results[name] = {"cagr": cagr(metrics["total_return"], *span), **metrics}
        return results

    def results(self) -> dict[str, dict]:
        """같은 거래일로 비교한 전략과 지수의 성과."""
        return {name: dict(row) for name, row in self._results.items()}

    def cagr(self) -> float:
        return self._results["strategy"]["cagr"]

    def sharpe(self) -> float | None:
        return self._results["strategy"]["sharpe"]

    def max_drawdown(self) -> float:
        return self._results["strategy"]["max_drawdown"]
