import json
from dataclasses import replace

import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError

from quantdb.alpha.signals.composite import calculate_signals
from quantdb.backtest.vectorized.engine import VectorizedEngine
from quantdb.core import AsOfQuery, BacktestRequest, Settings, load_settings
from quantdb.data.api.synthetic import synthetic_dataset
from quantdb.experiments.tracking.hashes import digest
from quantdb.pipelines.demo import run_demo
from quantdb.strategies.top_equal import TopEqualStrategy


def request(settings=None, data=None):
    settings = settings or Settings()
    data = data or synthetic_dataset()
    signals = calculate_signals(data, settings)
    targets = TopEqualStrategy().targets(signals, settings)
    return BacktestRequest(data.prices, targets, settings, data.release_id)


def test_both_time_axes_and_correction_boundary():
    data = synthetic_dataset()

    def value(public, recorded):
        facts = data.facts_as_of(
            AsOfQuery(pd.Timestamp(public), pd.Timestamp(recorded), "synthetic-v2")
        )
        return (
            facts.loc[facts.field.eq("book_value_per_share")]
            .set_index("security_id")
            .loc["S1", "value"]
        )

    assert value("2024-01-09T23:59Z", "2024-02-01T00:00Z") == 30
    assert value("2024-01-10T03:00Z", "2024-01-11T02:59Z") == 30
    assert value("2024-01-10T03:00Z", "2024-01-11T03:00Z") == 150
    with pytest.raises(ValueError, match="Timezone"):
        value("2024-01-09", "2024-02-01T00:00Z")


def test_future_changes_do_not_change_past_signals():
    data = synthetic_dataset()
    before = calculate_signals(data, Settings()).frame
    facts = data.facts.copy()
    facts.loc[facts.source_revision == 2, "value"] = 99999
    prices = data.prices.copy()
    cutoff = pd.Timestamp("2024-01-09T23:00Z")
    prices.loc[prices.close_at > cutoff, "close"] *= 10
    after = calculate_signals(replace(data, prices=prices, facts=facts), Settings()).frame
    pd.testing.assert_frame_equal(
        before.loc[before.decision_at < cutoff], after.loc[after.decision_at < cutoff]
    )


def test_execution_strictly_after_signal_and_no_initial_exposure():
    req = request()
    result = VectorizedEngine().run(req)
    assert (result.trades.execution_at > result.trades.decision_at).all()
    assert result.nav.iloc[:3].nav.eq(100).all()
    assert (result.trades.order_at == result.trades.execution_at).all()
    assert result.weights.groupby("at").weight.sum().iloc[3:].between(0.999999, 1.000001).all()


@pytest.mark.parametrize("basis,rate", [("per_side", 0.0025), ("round_trip", 0.00125)])
def test_cost_exact_and_first_entry_hand_calculation(basis, rate):
    req = request(Settings(cost_basis=basis))
    result = VectorizedEngine().run(req)
    assert np.allclose(result.trades.cost, result.trades.notional.abs() * rate)
    first = result.trades.execution_at.min()
    entry = result.trades.loc[result.trades.execution_at == first]
    assert entry.cost.sum() == pytest.approx(100 * rate / (1 + rate))
    assert entry.notional.sum() + entry.cost.sum() == pytest.approx(100)


def test_flat_prices_cost_only_and_drift_rebalance():
    data = synthetic_dataset()
    prices = data.prices.copy().assign(open=100.0, close=100.0)
    result = VectorizedEngine().run(request(data=replace(data, prices=prices)))
    assert result.nav.iloc[-1].nav == pytest.approx(100 - result.nav.cost.sum())


def test_missing_price_rejected_missing_fact_excluded():
    req = request()
    bad = req.prices.copy()
    bad.loc[0, "close"] = np.nan
    with pytest.raises(ValueError, match="Missing"):
        VectorizedEngine().run(replace(req, prices=bad))
    data = synthetic_dataset()
    data = replace(data, facts=data.facts.loc[data.facts.security_id != "S2"].copy())
    signals = calculate_signals(data, Settings())
    assert "L2" not in set(signals.frame.listing_id)
    with pytest.raises(ValueError, match="Insufficient"):
        TopEqualStrategy().targets(signals, Settings(top_n=3))


@pytest.mark.parametrize(
    "kwargs",
    [
        {"cost_basis": "wrong"},
        {"cost_bps": -1.0},
        {"cost_bps": float("nan")},
        {"top_n": 0},
        {"top_n": True},
        {"unknown": 1},
    ],
)
def test_invalid_settings(kwargs):
    with pytest.raises(ValidationError):
        Settings(**kwargs)


def test_repeatability_and_artifact_integrity(tmp_path):
    settings = Settings(output_dir=str(tmp_path))
    first, second = run_demo(settings, tmp_path), run_demo(settings, tmp_path)
    assert first != second
    for name in ["signals", "targets", "nav", "trades", "weights"]:
        pd.testing.assert_frame_equal(
            pd.read_parquet(first / f"{name}.parquet"), pd.read_parquet(second / f"{name}.parquet")
        )
    summary = json.loads((first / "summary.json").read_text())
    assert summary["dataset_release"]["synthetic"]
    for name, checksum in summary["artifact_sha256"].items():
        assert digest(first / name) == checksum
    assert summary["git_commit"] is None


def test_yaml_config():
    from pathlib import Path

    cfg = load_settings(Path(__file__).parents[2] / "configs/backtest/demo.yaml")
    assert cfg.cost_bps == 25


def test_unrelated_facts_do_not_change_value_signal():
    data = synthetic_dataset()
    baseline = calculate_signals(data, Settings()).frame
    extra = data.facts.iloc[[0]].assign(
        field="revenue",
        unit="KRW",
        value=10**9,
        period_end=pd.Timestamp("2023-12-31", tz="UTC"),
    )
    facts = pd.concat([data.facts, extra], ignore_index=True)
    actual = calculate_signals(replace(data, facts=facts), Settings()).frame
    pd.testing.assert_frame_equal(actual, baseline)


def test_empty_facts_report_no_signals():
    data = synthetic_dataset()
    with pytest.raises(ValueError, match="No usable signals"):
        request(data=replace(data, facts=data.facts.iloc[:0]))


def test_prices_must_share_release_with_targets():
    with pytest.raises(ValueError, match="Release mismatch"):
        VectorizedEngine().run(replace(request(), prices_release_id="different-release"))


def test_mixed_close_times_rejected():
    req = request()
    prices = req.prices.copy()
    prices.loc[0, "close_at"] = prices.loc[0, "close_at"].replace(minute=35)
    with pytest.raises(ValueError, match="share a close"):
        VectorizedEngine().run(replace(req, prices=prices))


def test_near_unit_target_weights_remain_self_financing():
    req = request()
    frame = req.targets.frame.assign(weight=req.targets.frame.weight * 1.000009)
    result = VectorizedEngine().run(replace(req, targets=replace(req.targets, frame=frame)))
    first = result.trades.execution_at.min()
    entry = result.trades.loc[result.trades.execution_at.eq(first)]
    assert entry.notional.sum() + entry.cost.sum() == pytest.approx(100)


def test_size_uses_visible_shares_and_prefers_smaller_market_cap():
    data = synthetic_dataset()
    settings = Settings(size_weight=1.0)
    baseline = calculate_signals(data, settings).frame
    first = baseline.loc[baseline.decision_at.eq(baseline.decision_at.min())]
    smallest = first.loc[first.raw_size.idxmin()]
    close = data.prices.loc[
        data.prices.close_at.eq(smallest.decision_at) & data.prices.listing_id.eq("L1"), "close"
    ].item()
    assert smallest.listing_id == "L1"
    assert smallest.raw_size == pytest.approx(close * 1_000_000)
    assert smallest.score == 1.0
    late = data.facts.loc[data.facts.field.eq("shares_outstanding")].assign(
        value=10**12,
        source_revision=2,
        available_at=pd.Timestamp("2025-01-01", tz="UTC"),
        recorded_at=pd.Timestamp("2025-01-02", tz="UTC"),
    )
    actual = calculate_signals(
        replace(data, facts=pd.concat([data.facts, late], ignore_index=True)), settings
    ).frame
    pd.testing.assert_frame_equal(actual, baseline)


def test_size_only_needs_no_book_value_or_momentum_history():
    data = synthetic_dataset()
    shares = data.facts.loc[data.facts.field.eq("shares_outstanding")]
    signals = calculate_signals(replace(data, facts=shares), Settings(size_weight=1.0)).frame
    first_close = data.prices.close_at.min()
    first = signals.loc[signals.decision_at.eq(first_close)]
    assert set(first.listing_id) == {"L1", "L2", "L3"}
    assert first.raw_value.isna().all()
    assert first.raw_momentum.isna().all()
    assert first.set_index("listing_id").score["L1"] == 1.0


def test_momentum_only_needs_no_fundamentals():
    data = synthetic_dataset()
    signals = calculate_signals(
        replace(data, facts=data.facts.iloc[:0]), Settings(value_weight=0.0)
    ).frame
    assert not signals.empty
    assert signals.raw_value.isna().all()
    assert signals.raw_size.isna().all()
    pd.testing.assert_series_equal(signals.score, signals.momentum_rank, check_names=False)
