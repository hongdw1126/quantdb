"""ETF 전략을 구현하며 추가한 공용 계산을 손으로 검산할 수 있는 사례로 확인한다."""

from dataclasses import replace
from datetime import date

import numpy as np
import pandas as pd
import pytest

from quantdb.alpha.factors.earnings import revision, weighted_level
from quantdb.alpha.factors.momentum import price_momentum
from quantdb.alpha.signals.composite import weighted_score
from quantdb.alpha.signals.factory import create_regime
from quantdb.alpha.signals.regime import rising
from quantdb.backtest.vectorized.engine import VectorizedEngine
from quantdb.core import BacktestRequest, PortfolioTarget, Settings
from quantdb.core.interfaces.view import MarketView
from quantdb.data.ingestion.oecd import read_revisions
from quantdb.data.preprocessing.vintages import assume_available, latest_vintage
from quantdb.evaluation.performance.metrics import cagr
from quantdb.portfolio.rebalancing.schedule import monthly_sessions
from quantdb.portfolio.weighting.factory import create_weighting
from quantdb.portfolio.weighting.fallback import fill_shortfall
from quantdb.portfolio.weighting.inverse_volatility import inverse_volatility
from quantdb.portfolio.weighting.market_cap import market_cap_weight


def test_momentum_skips_recent_sessions_and_ignores_future():
    close = pd.DataFrame({"A": [100.0, 110, 120, 60, 500], "B": [np.nan, 10, 20, 30, 40]})
    result = price_momentum(close, lookback=3, skip=1)
    assert result.A.isna().tolist() == [True] * 3 + [False] * 2
    assert result.at[3, "A"] == pytest.approx(0.2)
    assert np.isnan(result.at[3, "B"]) and result.at[4, "B"] == pytest.approx(2)
    changed = close.copy()
    changed.loc[4] = 1
    pd.testing.assert_series_equal(price_momentum(changed, 3, 1).loc[3], result.loc[3])
    with pytest.raises(ValueError):
        price_momentum(close, 3, 3)


def test_weighted_earnings_and_revision():
    level, coverage = weighted_level(
        pd.Series({"a": 0.5, "b": 0.3, "c": 0.2, "d": 0.0}), pd.Series({"a": 10.0, "b": 20.0})
    )
    assert level == pytest.approx((5 + 6) / 0.8) and coverage == pytest.approx(0.8)
    rows = pd.DataFrame(
        {
            "at": [date(2020, 1, 14), date(2020, 7, 13), date(2020, 7, 14)],
            "id": "X",
            "level": [10.0, 11.0, 12.0],
            "coverage": [0.7, 1.0, 1.0],
        }
    )
    result = revision(rows, 6, 0.7)
    assert result["at"].tolist() == [date(2020, 7, 14)]
    assert result.revision.item() == pytest.approx(0.2)
    assert revision(rows, 6, 0.71).revision.isna().all()
    assert revision(rows.assign(level=-1.0), 6, 0.7).revision.isna().all()


def test_factor_mix_is_separate_from_capital_weights():
    ranks = pd.DataFrame({"m": [1.0, 0.4, 1.0], "e": [0.6, 0.8, np.nan]})
    score = weighted_score(ranks, {"m": 0.5, "e": 0.5})
    assert score.iloc[:2].tolist() == pytest.approx([0.8, 0.6]) and np.isnan(score.iloc[2])
    assert weighted_score(ranks, {"m": 1, "e": 0}).iloc[2] == 1
    with pytest.raises(ValueError):
        weighted_score(ranks, {"m": 0.5, "e": 0.6})


def test_weighting_formulas_and_shortfall():
    returns = pd.DataFrame({"a": [0.01, -0.01, 0.01], "b": [0.02, -0.02, 0.02]})
    assert inverse_volatility(returns).tolist() == pytest.approx([2 / 3, 1 / 3])
    assert market_cap_weight(pd.Series({"b": 3.0, "a": 1.0})).to_dict() == {"b": 0.75, "a": 0.25}
    equal = create_weighting("equal").calculate(["a", "b", "c"])
    filled = fill_shortfall(equal, 5, "bond")
    assert filled.to_dict() == pytest.approx({"a": 0.2, "b": 0.2, "c": 0.2, "bond": 0.4})
    assert fill_shortfall(pd.Series(dtype=float), 5, "bond").to_dict() == {"bond": 1.0}
    with pytest.raises(ValueError, match="history"):
        inverse_volatility(returns.assign(a=np.nan))
    with pytest.raises(ValueError, match="caps"):
        market_cap_weight(pd.Series({"a": 1.0, "b": np.nan}))


def test_monthly_sessions():
    days = [date(2020, 2, 17), date(2020, 2, 14), date(2020, 3, 13), date(2020, 4, 15)]
    assert monthly_sessions(days, 15) == [date(2020, 2, 17), date(2020, 4, 15)]


def test_oecd_vintage_uses_only_editions_known_at_rebalance(tmp_path):
    rows = [
        ("202001", "2019-11", 100.0),
        ("202001", "2019-12", 101.0),
        ("202002", "2019-12", 99.0),
        ("202002", "2020-01", 98.0),
    ]
    raw = pd.DataFrame(rows, columns=["EDITION", "TIME_PERIOD", "OBS_VALUE"])
    path = tmp_path / "cli.csv"
    raw.assign(REF_AREA="G20", FREQ="M", MEASURE="LI_AA").to_csv(path, index=False)
    vintages = read_revisions(path, "G20")
    vintages["available_at"] = assume_available(vintages.edition, 15, "Asia/Seoul")

    edition, values = latest_vintage(vintages, pd.Timestamp("2020-02-14 23:59", tz="Asia/Seoul"))
    # 1월 판본에서는 상승, 개정된 2월 판본에서는 하락이다.
    assert str(edition) == "2020-01" and rising(values)["risk_on"]
    edition, values = latest_vintage(vintages, pd.Timestamp("2020-02-15", tz="Asia/Seoul"))
    assert str(edition) == "2020-02" and not rising(values)["risk_on"]
    # 다음 달 판본이 없으면 직전 판본을 계속 쓴다.
    assert latest_vintage(vintages, pd.Timestamp("2020-03-20", tz="UTC"))[0] == edition
    with pytest.raises(ValueError, match="No vintage"):
        latest_vintage(vintages, pd.Timestamp("2020-01-10", tz="UTC"))


def test_regime_distinguishes_flat_from_missing():
    months = pd.period_range("2020-01", periods=2, freq="M")
    assert not rising(pd.Series([100.0, 100.0], months))["risk_on"]
    with pytest.raises(ValueError, match="Missing"):
        rising(pd.Series([100.0], months[1:]))


def test_lagged_regime_uses_past_month_and_never_an_unpublished_one():
    months = ["2024-04", "2024-05", "2024-06"]
    cli = pd.DataFrame({"edition": "2024-07", "month": months, "value": [1.0, 3.0, 2.0]})
    regime = create_regime("rising", {"lag_months": 2})

    def month_used(entry):
        return regime.evaluate(MarketView((entry,), {"cli": cli}, entry))

    assert month_used(date(2024, 7, 10)) | {"edition": ""} == {
        "edition": "",
        "month": "2024-05",
        "value": 3.0,
        "previous": 1.0,
        "risk_on": True,
    }
    # 8월 판본이 없어 7월 값을 모르면 공개된 6월을 쓴다.
    late = month_used(date(2024, 9, 10))
    assert late["month"] == "2024-06" and not late["risk_on"]


def engine_request(listing_b_days):
    days = pd.date_range("2024-01-01", periods=4, tz="UTC")
    rows = [("A", d, 100.0) for d in days] + [("B", days[i], 50.0) for i in listing_b_days]
    prices = pd.DataFrame(rows, columns=["listing_id", "open_at", "open"])
    prices = prices.assign(close=prices.open, close_at=prices.open_at + pd.Timedelta(hours=6))
    at = [days[0] + pd.Timedelta(hours=6), days[1] + pd.Timedelta(hours=6)]
    frame = pd.DataFrame({"decision_at": at, "listing_id": ["A", "B"], "weight": 1.0})
    settings = Settings(cost_bps=50.0, cost_basis="round_trip")
    return BacktestRequest(
        prices, PortfolioTarget(frame, "KRW", "synthetic-v2"), settings, "synthetic-v2"
    )


def test_engine_allows_unlisted_but_not_held_or_ordered_gaps():
    request = engine_request([2, 3])
    nav, _, trades = VectorizedEngine().simulate(request)
    assert np.isfinite(nav.nav).all()
    # 25bp 매수 후 전량 교체에는 매도와 매수 비용을 각각 낸다.
    first = 100 / 1.0025
    assert nav.nav.tolist() == pytest.approx([100, first] + [first * 0.9975 / 1.0025] * 2)
    assert np.isfinite(trades[["notional", "cost"]]).all().all()
    for available in ([3], [2]):
        with pytest.raises(ValueError, match="held or ordered"):
            VectorizedEngine().simulate(engine_request(available))
    late = replace(request, targets=replace(request.targets, frame=request.targets.frame.iloc[:1]))
    assert VectorizedEngine().simulate(late)[0].nav.iloc[-1] == pytest.approx(first)


def test_cagr_uses_elapsed_days():
    assert cagr(0.21, date(2020, 1, 1), date(2022, 1, 1)) == pytest.approx(
        1.21 ** (365.2425 / 731) - 1
    )
