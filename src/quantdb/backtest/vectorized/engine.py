"""일별 가격 행렬로 수익률과 비중 변화를 계산한다."""

import numpy as np
import pandas as pd

from quantdb.backtest.costs.rebalance import rebalance_cost
from quantdb.backtest.execution.rebalance import schedule_orders
from quantdb.core import BacktestRequest, BacktestResult
from quantdb.evaluation.performance.metrics import evaluate


class VectorizedEngine:
    def run(self, request: BacktestRequest) -> BacktestResult:
        """기존 엔진 계약을 유지하며 시뮬레이션 후 기본 성과를 평가한다."""
        nav, weights, trades = self.simulate(request)
        return BacktestResult(
            nav,
            weights,
            trades,
            evaluate(nav, request.settings.annualization),
            request.settings.dataset_release_id,
        )

    def simulate(
        self,
        request: BacktestRequest,
    ) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
        """평가 방법과 독립적으로 순자산, 실제 비중, 거래 원장을 산출한다."""
        prices, targets, cfg = request.prices, request.targets, request.settings
        if {targets.dataset_release_id, request.prices_release_id} != {cfg.dataset_release_id}:
            raise ValueError("Release mismatch")
        required = ["open_at", "close_at", "listing_id", "open", "close"]
        if prices[required].isna().any().any():
            raise ValueError("Missing price or timestamp; no implicit filling")
        for column in ["open_at", "close_at"]:
            if not isinstance(prices[column].dtype, pd.DatetimeTZDtype):
                raise ValueError("Aware UTC timestamps required")
        if (prices.close_at <= prices.open_at).any():
            raise ValueError("Close must follow open")
        if (
            not np.isfinite(prices[["open", "close"]]).all().all()
            or (prices[["open", "close"]] <= 0).any().any()
        ):
            raise ValueError("Prices must be finite and positive")
        opens = prices.pivot(index="open_at", columns="listing_id", values="open").sort_index()
        closes = prices.pivot(index="open_at", columns="listing_id", values="close").reindex_like(
            opens
        )
        session_closes = prices.groupby("open_at").close_at
        if not session_closes.nunique().eq(1).all():
            raise ValueError("Listings in a session must share a close time")
        close_times = session_closes.first().reindex(opens.index)
        if (close_times.iloc[:-1].array >= opens.index[1:]).any():
            raise ValueError("Sessions must not overlap")
        frame = targets.frame.copy()
        if frame.decision_at.isna().any() or not frame.decision_at.isin(close_times).all():
            raise ValueError("Each decision must match a session close")
        if frame.duplicated(["decision_at", "listing_id"]).any():
            raise ValueError("Duplicate targets")
        if not isinstance(frame.decision_at.dtype, pd.DatetimeTZDtype):
            raise ValueError("Aware target timestamps required")
        if not set(frame.listing_id).issubset(opens.columns):
            raise ValueError("Unknown listing")
        if not np.isfinite(frame.weight).all() or (frame.weight < 0).any():
            raise ValueError("Only finite long-only weights supported")
        if not np.allclose(frame.groupby("decision_at").weight.sum(), 1):
            raise ValueError("Targets must sum to one")
        schedule = schedule_orders(frame, opens)
        holdings = pd.Series(0.0, index=opens.columns)
        cash, previous_nav = cfg.initial_nav, cfg.initial_nav
        previous_close = None
        nav_rows, weight_rows, trade_rows = [], [], []
        for at, opening in opens.iterrows():
            # 상장 전·폐지 후 종목은 보유하거나 주문할 때만 오류다. 가격을 임의로 채우지 않는다.
            needed = holdings.ne(0)
            if at in schedule:
                needed |= schedule[at][1].ne(0)
            if opening[needed].isna().any():
                missing = list(opening.index[needed & opening.isna()])
                raise ValueError(f"Missing price for held or ordered listing at {at}: {missing}")
            if previous_close is not None:
                holdings = (holdings * opening / previous_close).where(holdings.ne(0), 0.0)
            before = float(cash + holdings.sum())
            cost, turnover = 0.0, 0.0
            if at in schedule:
                decision, weights = schedule[at]
                after, delta, cost = rebalance_cost(before, holdings, weights, cfg.side_rate)
                turnover = float(delta.abs().sum() / before)
                for listing, notional in delta.items():
                    trade_rows.append(
                        dict(
                            decision_at=decision,
                            order_at=at,
                            execution_at=at,
                            listing_id=listing,
                            notional=float(notional),
                            cost=float(abs(notional) * cfg.side_rate),
                        )
                    )
                holdings = after * weights
                cash = 0.0
            holdings = (holdings * closes.loc[at] / opening).where(holdings.ne(0), 0.0)
            ending = float(cash + holdings.sum())
            close_at = close_times.loc[at]
            nav_rows.append(
                dict(
                    at=close_at,
                    nav=ending,
                    net_return=ending / previous_nav - 1,
                    cost=cost,
                    turnover=turnover,
                )
            )
            for listing, value in holdings.items():
                weight_rows.append(
                    dict(at=close_at, listing_id=listing, weight=float(value / ending))
                )
            previous_nav, previous_close = ending, closes.loc[at]
        nav = pd.DataFrame(nav_rows)
        trades = pd.DataFrame(
            trade_rows,
            columns=["decision_at", "order_at", "execution_at", "listing_id", "notional", "cost"],
        )
        return nav, pd.DataFrame(weight_rows), trades
