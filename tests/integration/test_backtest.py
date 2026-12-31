"""설정 파일 하나로 실행하는 공용 백테스트를 합성 자료로 검증한다."""

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import yaml

from quantdb.alpha.factors.factory import FACTORS
from quantdb.alpha.operators.factory import NORMALIZERS, create_normalizer
from quantdb.alpha.selection.factory import SELECTIONS, create_selection
from quantdb.alpha.signals.factory import REGIMES
from quantdb.cli.main import main
from quantdb.data.api.tables import load_tables, save_tables
from quantdb.pipelines.backtest import (
    DEFAULTS,
    create_backtest,
    load_backtest,
    load_strategy,
    run_backtest,
)
from quantdb.portfolio.weighting.factory import WEIGHTINGS

ROOT = Path(__file__).resolve().parents[2]
CODES = [f"E{i}" for i in range(8)]
MARKET = {"timezone": "Asia/Seoul", "open": "09:00", "close": "15:30", "currency": "KRW"}


def make_tables():
    days = pd.bdate_range("2020-01-01", "2021-06-30", name="date")
    rng = np.random.default_rng(0)
    steps = rng.normal(0, 0.01, (len(days), 9))
    close = pd.DataFrame(100 * np.exp(steps.cumsum(axis=0)), days, [*CODES, "BOND"])
    names = [f"S{i}" for i in range(8)]
    eps = pd.DataFrame(100 + rng.normal(0, 1, (len(days), 8)).cumsum(axis=0), days, names)
    holdings = pd.DataFrame({"date": days[0], "id": CODES, "member": names, "weight": 1.0})
    # 3월 판본만 하락이다.
    values = [(100.0, 101.0), (100.0, 101.0), (100.0, 99.0)] + [(100.0, 101.0)] * 3
    rows = []
    for number, (previous, current) in enumerate(values, 1):
        edition = pd.Period(f"2021-{number:02}", freq="M")
        at = pd.Timestamp(f"{edition}-15", tz="Asia/Seoul").tz_convert("UTC")
        rows += [
            (str(edition), str(edition - 2), previous, at),
            (str(edition), str(edition - 1), current, at),
        ]
    cli = pd.DataFrame(rows, columns=["edition", "month", "value", "available_at"])
    return {
        "open": ("sessions", close * 1.001),
        "close": ("sessions", close),
        "eps": ("sessions", eps),
        "holdings": ("snapshots", holdings),
        "cli": ("vintages", cli),
    }


def write_config(root, **changes):
    config = {
        "id": "synthetic",
        "data": "tables",
        "start": pd.Timestamp("2021-02-01").date(),
        "universe": CODES,
        "factors": [
            {"name": "price_momentum", "weight": 0.5, "params": {"lookback": 60, "skip": 5}},
            {
                "name": "eps_revision",
                "weight": 0.5,
                "params": {"months": 6, "min_coverage": 0.7},
            },
        ],
        "normalize": {"name": "rank"},
        "selection": {"name": "top_n", "params": {"count": 3}},
        "regime": {"name": "rising"},
        "fallback": "BOND",
    }
    config.update(changes)
    config = {key: value for key, value in config.items() if value is not None}
    path = root / "strategy.yaml"
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    return path


@pytest.fixture
def project(tmp_path):
    save_tables(tmp_path / "tables", make_tables(), MARKET, {"synthetic": "0"})
    defaults = tmp_path / DEFAULTS
    defaults.parent.mkdir(parents=True)
    defaults.write_bytes((ROOT / DEFAULTS).read_bytes())
    return tmp_path


def test_defaults_are_agreed_values_and_reported(project):
    _, summary = run_backtest(write_config(project), project)
    config = summary["config"]
    assert config["cost"] == {"bps": 25.0, "basis": "round_trip"}
    assert config["weighting"]["name"] == "equal"
    assert {"cost.bps", "rebalance.day", "weighting.name"} <= set(summary["defaults_used"])

    path = write_config(project, cost={"bps": 50.0}, rebalance={"day": 15})
    _, summary = run_backtest(path, project)
    assert summary["config"]["cost"] == {"bps": 50.0, "basis": "round_trip"}
    assert "cost.bps" not in summary["defaults_used"]
    assert "cost.basis" in summary["defaults_used"]


def test_month_end_signal_trades_first_session_with_vintage_known_then(project):
    output, summary = run_backtest(write_config(project), project)
    calendar = pd.read_csv(output / "calendar.csv", parse_dates=["signal", "entry"])
    assert (calendar.signal.dt.to_period("M") + 1 == calendar.entry.dt.to_period("M")).all()
    days = pd.bdate_range("2020-01-01", "2021-06-30")
    for row in calendar.itertuples():
        assert row.signal == days[days < row.entry][-1]
        assert row.entry == days[(days >= row.entry.replace(day=1))][0]
        # 월초에는 전월 15일에 나온 판본까지만 알 수 있다.
        assert row.edition == str(row.entry.to_period("M") - 1)
    targets = pd.read_csv(output / "targets.csv", parse_dates=["signal"])
    off = calendar.loc[~calendar.risk_on, "signal"]
    assert off.dt.strftime("%Y-%m").tolist() == ["2021-03"]
    assert targets.loc[targets.signal.isin(off), "listing_id"].tolist() == ["BOND"]
    trades = pd.read_csv(output / "trades.csv")
    assert trades.cost.sum() == pytest.approx(trades.notional.abs().sum() * 0.00125)
    assert summary["rebalances"] == 5


def test_future_values_do_not_change_past_decisions(project):
    config, _ = load_strategy(write_config(project), project / DEFAULTS)
    data = load_tables(project / "tables")
    backtest = create_backtest(config, data)
    calendar, targets = backtest.calendar(), backtest.targets()
    cut = pd.Timestamp(calendar.signal.iloc[2])
    known = data.session_time([calendar.entry.iloc[2]], "open").iloc[0]
    rng = np.random.default_rng(1)
    for name in ("open", "close", "eps"):
        frame = data.tables[name]
        late = frame.index > cut
        frame.loc[late] *= rng.uniform(0.1, 10, (late.sum(), frame.shape[1]))
    cli = data.tables["cli"]
    cli.loc[cli.available_at > known, "value"] *= -1
    after = create_backtest(config, data)
    changed_calendar, changed = after.calendar(), after.targets()
    pd.testing.assert_frame_equal(calendar.iloc[:3], changed_calendar.iloc[:3])
    past = targets.signal <= cut.date()
    pd.testing.assert_frame_equal(targets[past], changed[changed.signal <= cut.date()])
    assert not changed.equals(targets)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"factors": None}, "factors"),
        ({"universe": None}, "universe"),
        ({"selection": None}, "selection"),
        ({"fallback": None}, "fallback"),
        ({"cots": {"bps": 1.0}}, "cots"),
        ({"cost": {"bsp": 1.0}}, "bsp"),
        ({"weighting": {"name": "invers_volatility"}}, "Unknown weighting"),
        ({"weighting": {"name": "inverse_volatility", "params": {"days": 5}}}, "days"),
        ({"weighting": {"name": "market_cap"}}, "market_cap"),
        ({"universe": ["E0", "MISSING"]}, "MISSING"),
        ({"start": pd.Timestamp("2020-06-01").date()}, "vintage"),
    ],
)
def test_missing_or_unknown_choices_stop(project, changes, message):
    with pytest.raises(ValueError, match=message):
        run_backtest(write_config(project, **changes), project)
    assert not (project / "artifacts").exists()


def test_parts_are_swappable_from_the_command_line(project, monkeypatch, capsys):
    path = write_config(
        project,
        normalize={"name": "zscore"},
        selection={"name": "top_fraction", "params": {"fraction": 0.25}},
        weighting={"name": "inverse_volatility", "params": {"sessions": 20}},
        regime={"name": "none"},
        fallback=None,
    )
    monkeypatch.setattr(
        sys,
        "argv",
        ["quant-research", "backtest", "--config", str(path), "--project-root", str(project)],
    )
    main()
    text = capsys.readouterr().out
    assert "inverse_volatility  <- 직접 지정" in text and "25.0  <- 기본값" in text
    targets = pd.read_csv(Path(text.splitlines()[-1]) / "targets.csv")
    held = targets.groupby("signal").weight
    assert held.size().eq(2).all()
    assert held.sum().tolist() == pytest.approx([1] * held.ngroups)


def test_objects_answer_questions_and_swap_one_part(project):
    backtest = load_backtest(write_config(project), project)
    output, summary = run_backtest(write_config(project), project)
    # 파일로 실행한 결과와 객체에 물어본 답이 같다.
    assert backtest.sharpe() == summary["results"]["strategy"]["sharpe"]
    assert backtest.nav().nav.tolist() == pytest.approx(pd.read_csv(output / "nav.csv").nav)

    view = backtest.view(pd.Timestamp("2021-04-30").date())
    scores = backtest.strategy.signals(view)
    weights = backtest.strategy.weights(view)
    top = scores.score.nlargest(3).index
    assert view.entry == pd.Timestamp("2021-04-01").date()
    if backtest.strategy.regime.evaluate(view)["risk_on"]:
        assert set(weights.index) == set(top)
    assert weights.sum() == pytest.approx(1)

    fewer = backtest.strategy.replace(selection=create_selection("top_n", {"count": 1}))
    changed = backtest.replace(strategy=fewer)
    assert changed.targets().groupby("signal").size().eq(1).all()
    assert backtest.strategy.selection.count == 3
    assert backtest.targets().groupby("signal").size().max() == 3
    # 돌려받은 표를 고쳐도 기억한 결과는 그대로다.
    copied = backtest.nav()
    copied["nav"] = 0.0
    assert (backtest.nav().nav > 0).all()
    with pytest.raises(ValueError, match="No rebalance"):
        backtest.view(pd.Timestamp("2020-01-01").date())


def test_normalizer_and_selection_by_hand():
    raw = pd.DataFrame({"x": [1.0, 2.0, 3.0]}, index=["a", "b", "c"])
    assert create_normalizer("zscore").transform(raw).x.tolist() == [-1, 0, 1]
    assert create_normalizer("rank").transform(raw).x.tolist() == pytest.approx([1 / 3, 2 / 3, 1])
    tied = pd.Series({"b": 1.0, "a": 1.0, "c": 0.0})
    assert create_selection("top_n", {"count": 5}).select(tied) == (["a", "b", "c"], 5)
    assert create_selection("top_fraction", {"fraction": 0.5}).select(tied) == (["a"], 1)


def test_changed_tables_and_overwrite_are_rejected(project):
    with pytest.raises(FileExistsError):
        save_tables(project / "tables", make_tables(), MARKET, {})
    make_tables()["close"][1].iloc[:-1].to_parquet(project / "tables/close.parquet")
    with pytest.raises(ValueError, match="Changed"):
        load_tables(project / "tables")


def test_registry_matches_factories():
    factories = {
        "factor": FACTORS,
        "normalizer": NORMALIZERS,
        "selection": SELECTIONS,
        "regime": REGIMES,
        "weighting": WEIGHTINGS,
    }
    found = {kind: {} for kind in factories}
    for kind in ("factors", "operators", "signals", "weightings"):
        text = (ROOT / "registry" / kind / "index.yaml").read_text(encoding="utf-8")
        for row in yaml.safe_load(text)[kind]:
            if "factory" in row:
                found[row["factory"]][row["id"]] = row
                assert (ROOT / row["path"]).is_file()
    for kind, parts in factories.items():
        assert set(found[kind]) == set(parts)
        for name, part in parts.items():
            if hasattr(part, "requires"):
                assert list(part.requires) == found[kind][name]["requires"]
