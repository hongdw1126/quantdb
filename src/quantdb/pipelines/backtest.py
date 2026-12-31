"""전략 설정 파일을 전략과 백테스트 객체로 만들고 실행 결과를 저장한다."""

import json
from datetime import UTC, date, datetime
from hashlib import sha256
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from quantdb.alpha.factors.factory import create_factor
from quantdb.alpha.operators.factory import create_normalizer
from quantdb.alpha.selection.factory import create_selection
from quantdb.alpha.signals.factory import create_regime
from quantdb.backtest.backtest import Backtest
from quantdb.core import Settings
from quantdb.data.api.tables import ResearchTables, load_tables
from quantdb.experiments.runner.store import save_run
from quantdb.experiments.tracking.hashes import digest, source_digests
from quantdb.portfolio.rebalancing.schedule import Monthly
from quantdb.portfolio.weighting.factory import create_weighting
from quantdb.strategies.strategy import Strategy

DEFAULTS = Path("configs/backtest/defaults.yaml")
# 카드로 만든 초안에서 사람이 채워야 하는 값의 표시
TODO = "직접 정해야 함"


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Part(Model):
    name: str
    params: dict[str, Any] = Field(default_factory=dict)


class WeightedFactor(Part):
    weight: float = Field(gt=0, le=1)


class Cost(Model):
    bps: float = Field(ge=0, le=1000)
    basis: Literal["per_side", "round_trip"]


class Rebalance(Model):
    day: int = Field(ge=1, le=28)
    signal: Literal["previous_close"]
    execution: Literal["open"]


class Evaluation(Model):
    initial_nav: float = Field(gt=0)
    annualization: int = Field(ge=1)


class CardLink(Model):
    """이 설정의 바탕이 된 카드 개정과 전략."""

    key: str
    revision: str
    fingerprint: str
    strategy: str


class StrategyConfig(Model):
    """전략 설정 파일의 양식. 계산은 create_strategy가 만든 객체가 맡는다."""

    id: str = Field(pattern=r"^[A-Za-z0-9_-]+$")
    card: CardLink | None = None
    data: str
    universe: list[str] = Field(min_length=1)
    factors: list[WeightedFactor] = Field(min_length=1)
    normalize: Part
    selection: Part
    regime: Part
    fallback: str | None = None
    start: date | None = None
    end: date | None = None
    # 원문에 없어 연구자가 정한 조건을 사람이 읽을 문장으로 남긴다.
    assumptions: list[str] = Field(default_factory=list)
    weighting: Part
    rebalance: Rebalance
    cost: Cost
    evaluation: Evaluation

    @model_validator(mode="after")
    def check(self):
        names = [factor.name for factor in self.factors]
        if len(set(names)) != len(names) or len(set(self.universe)) != len(self.universe):
            raise ValueError("Duplicate factor or universe entry")
        if self.fallback in self.universe:
            raise ValueError("Fallback asset must be outside the universe")
        if self.regime.name != "none" and self.fallback is None:
            raise ValueError("A regime needs a fallback asset for risk-off periods")
        return self


def unfinished(value, path: str = "") -> list[str]:
    """직접 정하기로 표시한 값의 위치와 확인하지 않은 조건을 모은다."""
    if value == TODO:
        return [path]
    if isinstance(value, dict):
        rows = [r for k, v in value.items() for r in unfinished(v, f"{path}.{k}".lstrip("."))]
        return rows + ([] if path else [str(text) for text in value.get("unresolved") or []])
    if isinstance(value, list) and path != "unresolved":
        return [r for i, v in enumerate(value) for r in unfinished(v, f"{path}[{i}]")]
    return []


def load_strategy(path: Path, defaults: Path) -> tuple[StrategyConfig, list[str]]:
    """전략 설정을 기본값 위에 덮고, 기본값을 그대로 사용한 항목 이름을 함께 반환한다."""
    given = yaml.safe_load(path.read_text(encoding="utf-8"))
    base = yaml.safe_load(defaults.read_text(encoding="utf-8"))
    if not isinstance(given, dict):
        raise ValueError("Strategy config must be a mapping")
    if left := unfinished(given):
        raise ValueError("Decide these before running:\n- " + "\n- ".join(left))
    given.pop("unresolved", None)
    merged, used = dict(given), []
    for section, values in base.items():
        own = given.get(section, {})
        if not isinstance(own, dict):
            raise ValueError(f"{section} must be a mapping")
        merged[section] = {**values, **own}
        used += [f"{section}.{key}" for key in values if key not in own]
    return StrategyConfig.model_validate(merged), used


def create_strategy(config: StrategyConfig) -> Strategy:
    """설정에 적힌 이름으로 부품을 만들어 하나의 전략으로 묶는다."""
    return Strategy(
        universe=tuple(config.universe),
        factors={part.name: create_factor(part.name, part.params) for part in config.factors},
        mix={part.name: part.weight for part in config.factors},
        normalizer=create_normalizer(config.normalize.name, config.normalize.params),
        selection=create_selection(config.selection.name, config.selection.params),
        regime=create_regime(config.regime.name, config.regime.params),
        weighting=create_weighting(config.weighting.name, config.weighting.params),
        fallback=config.fallback,
    )


def create_backtest(config: StrategyConfig, data: ResearchTables) -> Backtest:
    return Backtest(
        strategy=create_strategy(config),
        data=data,
        schedule=Monthly(config.rebalance.day),
        settings=Settings(
            dataset_release_id=config.id,
            cost_bps=config.cost.bps,
            cost_basis=config.cost.basis,
            **config.evaluation.model_dump(),
        ),
        start=config.start,
        end=config.end,
    )


def load_backtest(config_path: Path, root: Path) -> Backtest:
    """설정 파일을 바로 물어볼 수 있는 백테스트 객체로 연다. 결과는 저장하지 않는다."""
    root = root.resolve()
    config, _ = load_strategy(root / config_path, root / DEFAULTS)
    return create_backtest(config, load_tables(root / config.data))


def run_backtest(config_path: Path, root: Path) -> tuple[Path, dict]:
    root = root.resolve()
    defaults = root / DEFAULTS
    config, used_defaults = load_strategy(config_path, defaults)
    backtest = create_backtest(config, load_tables(root / config.data))
    calendar, nav = backtest.calendar(), backtest.nav()
    resolved = config.model_dump(mode="json")
    summary = {
        "created_at": datetime.now(UTC).isoformat(),
        "config": resolved,
        "config_sha256": sha256(json.dumps(resolved, sort_keys=True).encode()).hexdigest(),
        "defaults_used": used_defaults,
        "defaults_sha256": digest(defaults),
        "data": backtest.data.manifest,
        "code_sha256": source_digests(),
        "start": nav.date.iloc[0],
        "end": nav.date.iloc[-1],
        "rebalances": len(calendar),
        "risk_on": int(calendar.risk_on.sum()),
        "results": backtest.results(),
    }
    frames = dict(
        calendar=calendar,
        signals=backtest.signals(),
        targets=backtest.targets(),
        nav=nav,
        weights=backtest.weights(),
        trades=backtest.trades(),
    )
    output = root / "artifacts/runs" / config.id / uuid4().hex
    return save_run(output, frames, summary), summary


def describe(summary: dict) -> str:
    """주요 조건이 직접 지정인지 기본값인지와 성과를 짧게 보여 준다."""
    used = set(summary["defaults_used"])
    config = summary["config"]
    lines = []
    if link := config["card"]:
        lines.append(f"카드: {link['key']} {link['revision']}, 전략 {link['strategy']}")
    for section in ("cost", "rebalance", "weighting"):
        for key, value in config[section].items():
            if key == "params" and not value:
                continue
            origin = "기본값" if f"{section}.{key}" in used else "직접 지정"
            lines.append(f"{section}.{key:<10} {value}  <- {origin}")
    lines += [f"가정: {text}" for text in config["assumptions"]]
    lines.append(
        f"{summary['start']} ~ {summary['end']}, 리밸런싱 {summary['rebalances']}회"
        f" (위험자산 보유 {summary['risk_on']}회)"
    )
    for name, row in summary["results"].items():
        sharpe = "없음" if row["sharpe"] is None else f"{row['sharpe']:.2f}"
        lines.append(
            f"{name}: CAGR {row['cagr']:.2%}, Sharpe {sharpe}, MDD {row['max_drawdown']:.2%}"
        )
    return "\n".join(lines)
