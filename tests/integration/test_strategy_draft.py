"""카드에서 만든 설정 초안이 빈칸을 숨기지 않고, 채우면 실행되는지 합성 자료로 검증한다."""

import sys
from datetime import date
from pathlib import Path
from uuid import uuid4

import pandas as pd
import pytest
import yaml
from test_backtest import CODES, MARKET, ROOT, make_tables

from quantdb.cli.main import main
from quantdb.data.api.tables import save_tables
from quantdb.pipelines.backtest import DEFAULTS, load_strategy, run_backtest
from quantdb.pipelines.paper_to_strategy.draft import describe_card, run_card, write_draft
from quantdb.pipelines.paper_to_strategy.models import Candidate, Extraction
from quantdb.pipelines.paper_to_strategy.storage import publish, read_json

E = {"status": "EXPLICIT", "evidence_ids": ["e"], "actor": "author"}
U = {"status": "UNSPECIFIED", "evidence_ids": [], "actor": "codex"}


def factor(signal, kind, lookback, skip, unit="month", weight=0.5):
    return {
        "signal_id": signal,
        "type": kind,
        "field": "price",
        "lookback": lookback,
        "skip": skip,
        "unit": unit,
        "formula": None,
        "weight": weight,
    }


def origins(strategy):
    """값이 있으면 명시, null이면 미기재로 적는다. 참조 ID에는 출처를 두지 않는다."""
    rows = {}
    for key, value in strategy.items():
        groups = {key: value} if isinstance(value, dict) else {}
        if key == "factors":
            groups = {f"factors.{row['signal_id']}": row for row in value}
        for prefix, group in groups.items():
            rows.update({f"{prefix}.{name}": item for name, item in group.items()})
        if not groups:
            rows[key] = value
    links = ("strategy_id", "universe_ids", "signal_id", "field", "series")
    return {k: U if v is None else E for k, v in rows.items() if k.split(".")[-1] not in links}


def card(root, change=lambda strategy: None):
    """가격·이익 점수 50:50, 경기 판단이 있는 전략 카드를 발행한다."""
    data = read_json(ROOT / "docs/research_card/strategy.example.json")
    data["strategies"] = data["strategies"][:1]
    data.update(evaluation=[], robustness=[], statistical_tests=[], replication_targets=[])
    test = {
        "strategy_id": "strategy1",
        "period": "2021-02/2021-06",
        "sample_role": "합성",
        "benchmark": [],
    }
    data["backtest"] = [{"id": "test", **test, "provenance": dict.fromkeys(test, E)}]
    signal = data["signals"][0]
    data["signals"] = [{**signal, "id": name} for name in ("price_score", "eps_score", "cli_up")]
    strategy = data["strategies"][0]
    strategy.update(
        factors=[
            factor("price_score", "price_momentum", 60, 5, "day"),
            factor("eps_score", "eps_revision", 6, 0),
        ],
        regime={
            "signal_id": "cli_up",
            "type": "rising",
            "series": ["price"],
            "compare": "previous_month",
            "data_timing": None,
            "risk_off_asset": "채권",
        },
        signal={"method": "top_n", "normalize": "rank", "count": 3},
    )
    strategy["portfolio"]["weighting"] = None
    strategy["rebalancing"].update(day=15)
    strategy["execution"].update(transaction_cost_bps=50.0)
    strategy.pop("provenance")
    change(strategy)
    strategy["provenance"] = origins(strategy)
    extraction = Extraction(
        parser_version="fixture",
        model="fixture",
        prompt_version="1",
        processed_at="2026-01-01",
        status="VALIDATED",
    )
    return publish(root, Candidate.model_validate(data), extraction)


@pytest.fixture
def project(tmp_path):
    folder = tmp_path / "data/processed/backtest/synthetic"
    save_tables(folder, make_tables(), MARKET, {"synthetic": "0"})
    defaults = tmp_path / DEFAULTS
    defaults.parent.mkdir(parents=True)
    defaults.write_bytes((ROOT / DEFAULTS).read_bytes())
    return tmp_path


def test_draft_lists_gaps_and_refuses_to_run_until_filled(project, monkeypatch, capsys):
    card(project)
    monkeypatch.setattr(
        sys,
        "argv",
        ["quant-research", "paper", "--project-root", str(project), "draft", "example"]
        + ["--strategy", "original", "--output", "draft.yaml"],
    )
    main()
    lines = capsys.readouterr().out.splitlines()
    path = Path(lines[-1])
    left = {line.removeprefix("정해야 함: ") for line in lines[:-1]}
    assert left == {"data", "universe", "fallback", "factors[1].params.min_coverage"}
    with pytest.raises(ValueError, match="min_coverage"):
        run_backtest(path, project)
    assert not (project / "artifacts").exists()

    text = path.read_text(encoding="utf-8")
    config = yaml.safe_load(text)
    # 원문에 없는 비중은 초안에 적지 않아 합의한 기본값이 쓰이고 그 사실이 보고된다.
    assert "weighting" not in config and "원문에 없어 기본값 equal" in text
    config.update(data="data/processed/backtest/synthetic", universe=CODES, fallback="BOND")
    config["factors"][1]["params"]["min_coverage"] = 0.7
    config["start"] = date(2021, 2, 1)
    path.write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")
    _, summary = run_backtest(path, project)
    used = summary["config"]
    assert used["factors"][0]["params"] == {"lookback": 60, "skip": 5}
    assert used["factors"][1]["params"] == {"months": 6, "min_coverage": 0.7}
    assert used["rebalance"]["day"] == 15
    assert used["cost"] == {"bps": 50.0, "basis": "round_trip"}
    assert {"weighting.name", "cost.basis", "rebalance.execution"} <= set(summary["defaults_used"])
    assert used["card"]["strategy"] == "strategy1" and used["card"]["revision"] == "v001"
    with pytest.raises(FileExistsError):
        write_draft(project, "example", "original", Path("draft.yaml"))


def test_months_become_sessions_with_a_recorded_assumption(project):
    def monthly(strategy):
        strategy["factors"] = [factor("price_score", "price_momentum", 12, 1, weight=None)]
        strategy["signal"].pop("normalize")

    card(project, monthly)
    path, _ = write_draft(project, "example", "strategy1", Path("draft.yaml"))
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert config["factors"][0]["params"] == {"lookback": 252, "skip": 21}
    assert config["factors"][0]["weight"] == 1.0
    assert any("21거래일" in text for text in config["assumptions"])


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (lambda s: s["regime"].update(data_timing="약 2개월"), "약 2개월"),
        (lambda s: s["regime"].update(compare="previous_year"), "previous_year"),
        (lambda s: s["portfolio"].update(type="long_short"), "long_short"),
        (lambda s: s["portfolio"].update(weighting="risk_parity"), "risk_parity 기능이 src에 없다"),
        (lambda s: s["rebalancing"].update(frequency="weekly"), "weekly"),
        (lambda s: s["rebalancing"].update(day=31), "31일"),
        (lambda s: s["execution"].update(execution_price="종가"), "종가"),
        (lambda s: s["factors"][0].update(unit=None), "단위"),
        (lambda s: s["factors"][1].update(skip=1), "최근 기간 제외"),
        (lambda s: s["factors"][0].update(weight=None), "factors[0].weight"),
        (lambda s: s.update(description="특수한 방법"), "특수한 방법"),
    ],
)
def test_unsupported_conditions_are_not_silently_replaced(project, change, expected):
    card(project, change)
    path, left = write_draft(project, "example", "original", Path("draft.yaml"))
    assert any(expected in item for item in left)
    with pytest.raises(ValueError, match="Decide these"):
        load_strategy(path, project / DEFAULTS)


def register(root, *changes):
    """변환 명령이 남기는 것과 같은 자료 정보와 목록을 만든다."""
    rows = []
    for change in changes or ({},):
        profile = {
            "id": "held",
            "market": "KR",
            "asset_class": "equity",
            "universe": CODES,
            "safe_asset": {"code": "BOND", "name": "채권"},
            "params": {"eps_revision": {"min_coverage": 0.7}},
            **change,
        }
        folder = root / "data/processed/backtest" / profile["id"] / uuid4().hex
        save_tables(folder, make_tables(), MARKET, {"synthetic": "0"}, profile)
        rows.append({"id": profile["id"], "path": folder.relative_to(root).as_posix()})
    path = root / "registry/backtest_tables/index.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump({"backtest_tables": rows}), encoding="utf-8")


def test_missing_paper_data_is_listed_and_substitute_needs_explicit_choice(project):
    def paper(strategy):
        strategy["universe"].update(market="KR", asset_class="sector_index", count=20)
        strategy["regime"].update(risk_off_asset="미국 단기국채")

    card(project, paper)
    register(project)
    _, (row,) = run_card(project, "example")
    # 원문과 다른 자료로 조용히 바꾸지 않고 수집할 데이터를 알린다.
    assert row["run"] is None and "data" in row["todo"]
    assert [item["name"] for item in row["collect"]] == [
        "sector_index의 시가·종가",
        "P",
        "미국 단기국채",
    ]
    assert any("sector_index" in text for text in row["candidates"]["held"])
    assert "수집할 데이터" in describe_card([row])

    folder, (row,) = run_card(project, "example", data="held")
    assert row["todo"] == [] and row["collect"] == [] and row["error"] is None
    text = " ".join(row["assumptions"])
    for part in (
        "sector_index",
        "미국 단기국채",
        "원문 20개, 자료 8개",
        "min_coverage",
        "2021-02/",
    ):
        assert part in text
    config = yaml.safe_load((project / row["config"]).read_text(encoding="utf-8"))
    assert config["universe"] == CODES and config["fallback"] == "BOND"
    # CLI 판본을 볼 수 있는 첫날부터 자료 끝까지다.
    assert (config["start"], config["end"]) == (date(2021, 1, 15), date(2021, 6, 30))
    assert (project / row["run"] / "nav.csv").is_file()
    saved = read_json(folder / "report.json")
    assert saved["card"]["revision"] == "v001" and saved["strategies"][0]["run"] == row["run"]


def test_other_market_or_ambiguous_data_is_not_chosen(project):
    card(project, lambda s: s["universe"].update(market="US"))
    register(project)
    _, (row,) = run_card(project, "example")
    assert {"data", "universe", "fallback"} <= set(row["todo"]) and row["run"] is None
    with pytest.raises(ValueError, match="시장"):
        run_card(project, "example", data="held")
    register(project, {"market": "US"}, {"id": "other", "market": "US"})
    assert "data" in run_card(project, "example")[1][0]["todo"]
    assert run_card(project, "example", data="other")[1][0]["run"]


def test_matching_data_is_chosen(project):
    card(project, lambda s: s["universe"].update(asset_class="etf"))
    register(project, {}, {"id": "closer", "asset_class": "etf"})
    path, _ = write_draft(project, "example", "original", Path("draft.yaml"))
    assert "자료 closer" in path.read_text(encoding="utf-8")


def test_lag_counts_back_from_entry_month(project):
    card(project, lambda s: s["regime"].update(data_timing="CLI lag 1"))
    register(project)
    _, (row,) = run_card(project, "example")
    calendar = pd.read_csv(project / row["run"] / "calendar.csv", parse_dates=["entry"])
    assert calendar.month.tolist() == (calendar.entry.dt.to_period("M") - 1).astype(str).tolist()


def test_unknown_strategy(project):
    card(project)
    with pytest.raises(ValueError, match="strategy1"):
        write_draft(project, "example", "alternative", Path("draft.yaml"))
