"""데모와 저장소 검증에서 같은 전략·체결 경로를 사용한다."""

from pathlib import Path

from quantdb.alpha.signals.composite import calculate_signals
from quantdb.backtest.vectorized.engine import VectorizedEngine
from quantdb.core import (
    BacktestRequest,
    BacktestResult,
    PortfolioTarget,
    ResearchDataset,
    Settings,
    SignalFrame,
)
from quantdb.data.api.synthetic import synthetic_dataset
from quantdb.evaluation.performance.metrics import evaluate
from quantdb.experiments.runner.demo import save_demo
from quantdb.strategies.top_equal import TopEqualStrategy


def run_top_equal(
    data: ResearchDataset,
    settings: Settings,
) -> tuple[SignalFrame, PortfolioTarget, BacktestResult]:
    signals = calculate_signals(data, settings)
    targets = TopEqualStrategy().targets(signals, settings)
    nav, weights, trades = VectorizedEngine().simulate(
        BacktestRequest(data.prices, targets, settings, data.release_id)
    )
    result = BacktestResult(
        nav, weights, trades, evaluate(nav, settings.annualization), data.release_id
    )
    return signals, targets, result


def run_demo(settings: Settings, project_root: Path) -> Path:
    data = synthetic_dataset()
    signals, targets, result = run_top_equal(data, settings)
    return save_demo(settings, project_root, data, signals, targets, result)
