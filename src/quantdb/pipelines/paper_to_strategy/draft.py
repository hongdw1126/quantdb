"""발행 카드의 전략 하나를 백테스트 설정 초안으로 옮긴다.

카드에 있는 값만 옮긴다. 합의한 기본값이 있는 항목은 비워 두고, 그 밖에 정하지 못한 값은
TODO로 남긴다. TODO나 unresolved가 남은 설정은 백테스트가 거부한다.
"""

import json
import re
from pathlib import Path
from uuid import uuid4

import yaml

from quantdb.alpha.factors.factory import FACTORS
from quantdb.alpha.operators.factory import NORMALIZERS
from quantdb.alpha.selection.factory import SELECTIONS
from quantdb.alpha.signals.factory import REGIMES
from quantdb.data.catalog.backtest_tables import Needs, Review, choose, coverage
from quantdb.pipelines.backtest import DEFAULTS, TODO, run_backtest, unfinished
from quantdb.portfolio.weighting.factory import WEIGHTINGS

from .feasibility import load_published
from .models import FactorSpec, ResearchCard, Strategy

SESSIONS = {"day": 1, "month": 21, "year": 252}
LATEST = ("latest_available", "최신 가용")


def dump(value) -> str:
    return json.dumps(value, ensure_ascii=False)


class Draft:
    """설정 줄과 가정, 확인할 조건을 순서대로 모은다."""

    def __init__(self, source: Review | None = None):
        self.source = source
        self.lines: list[str] = []
        self.assumptions: list[str] = []
        self.unresolved: list[str] = []

    def put(self, key: str, value, note: str = ""):
        self.lines.append(f"{key}: {dump(value)}" + (f"  # {note}" if note else ""))

    def note(self, text: str):
        self.lines += [f"# {line}" for line in text.splitlines()]

    def part(self, parts: dict, name: str | None, params: dict | None = None) -> dict:
        """src에 있는 부품이면 필수 매개변수를 확인하고, 없으면 비슷한 부품으로 바꾸지 않는다."""
        if name is None:
            return {"name": TODO}
        if name not in parts:
            self.unresolved.append(f"{name} 기능이 src에 없다. 구현한 뒤 다시 만든다.")
            return {"name": TODO}
        params = dict(params or {})
        for key, field in parts[name].__pydantic_fields__.items():
            if field.is_required() and key not in params:
                known = self.source.source.profile.params.get(name, {}) if self.source else {}
                params[key] = known.get(key, TODO)
                if key in known:
                    self.assumptions.append(
                        f"{name}.{key}: 원문에 없어 자료에 정해 둔 {known[key]}"
                    )
        return {"name": name, **({"params": params} if params else {})}


def factor_params(draft: Draft, spec: FactorSpec) -> dict:
    """원문의 기간을 부품이 쓰는 단위로 바꾼다."""
    if spec.type not in FACTORS:
        return {}
    known = {k: getattr(spec, k) for k in ("lookback", "skip") if getattr(spec, k) is not None}
    if spec.unit is None:
        if known:
            draft.unresolved.append(f"{spec.type}: 기간의 단위가 원문에 없다. {known}")
        return {}
    if spec.type == "price_momentum":
        if spec.unit != "day" and known:
            text = "기간은 1개월을 21거래일, 1년을 252거래일로 바꿨다."
            if text not in draft.assumptions:
                draft.assumptions.append(text)
        return {k: v * SESSIONS[spec.unit] for k, v in known.items()}
    if spec.type == "eps_revision":
        if spec.skip:
            draft.unresolved.append("eps_revision은 최근 기간 제외를 지원하지 않는다.")
        if spec.unit == "day":
            draft.unresolved.append("eps_revision은 개월 단위 기간만 지원한다.")
            return {}
        return (
            {"months": spec.lookback * (12 if spec.unit == "year" else 1)} if spec.lookback else {}
        )
    if known:
        draft.unresolved.append(f"{spec.type}: 기간을 설정으로 옮기는 규칙이 없다. {known}")
    return {}


def selection(draft: Draft, strategy: Strategy) -> dict:
    spec = strategy.signal
    if spec.method == "all":
        return draft.part(SELECTIONS, "top_fraction", {"fraction": 1.0})
    if spec.method == "top_n":
        return draft.part(SELECTIONS, "top_n", {"count": spec.count} if spec.count else {})
    if spec.long_quantile and not spec.short_quantile:
        return draft.part(SELECTIONS, "top_fraction", {"fraction": spec.long_quantile})
    return draft.part(SELECTIONS, spec.method)


def data_needs(strategy: Strategy) -> Needs:
    """전략의 부품이 읽는 표와 원문의 투자 대상 조건을 모은다."""
    regime = strategy.regime.type if strategy.regime else "none"
    used = [FACTORS.get(f.type) for f in strategy.factors]
    used += [REGIMES.get(regime), WEIGHTINGS.get(strategy.portfolio.weighting or "")]
    tables = {"open", "close"}.union(*(part.requires for part in used if part))
    return Needs(
        tables=frozenset(tables),
        market=strategy.universe.market,
        asset_class=strategy.universe.asset_class,
        count=strategy.universe.count,
        safe_asset=strategy.regime.risk_off_asset if strategy.regime else None,
    )


def required_data(card: ResearchCard, strategy: Strategy) -> list[dict]:
    """전략의 신호가 쓰는 원문 데이터를 의존 관계를 따라 모은다. 수집할 목록의 바탕이다."""
    inputs = {item.id: item.input_ids for item in [*card.signals, *card.preprocessing]}
    inputs |= {item.id: item.depends_on_ids or [] for item in card.data_requirements}
    stack, seen = list(strategy.signal_ids), set()
    while stack:
        item = stack.pop()
        if item not in seen:
            seen.add(item)
            stack += inputs[item]
    periods = [t.period for t in card.backtest if t.strategy_id == strategy.id]
    rows = [
        {
            "name": data.original_name,
            "description": data.description,
            "provider": data.provider,
            "frequency": data.frequency,
            "period": data.period or ", ".join(periods) or None,
        }
        for data in card.data_requirements
        if data.id in seen
    ]
    # 신호에 가격을 쓰지 않는 전략도 체결과 평가에는 투자 대상의 가격이 필요하다.
    target = strategy.universe.asset_class or "투자 대상"
    price = {"name": f"{target}의 시가·종가", "description": "체결과 평가에 쓰는 투자 대상 가격"}
    rows.insert(0, {**price, "period": ", ".join(periods) or None})
    if strategy.regime and (safe := strategy.regime.risk_off_asset):
        rows.append({"name": safe, "description": "위험 회피 때 보유할 자산의 가격"})
    return rows


def select_data(
    draft: Draft, root: Path, card: ResearchCard, strategy: Strategy, needs: Needs, reviews: list
) -> None:
    """고른 자료의 경로, 종목과 겹치는 기간을 적는다. 못 고르면 후보와 이유를 남긴다."""
    draft.note(f"필요한 표: {', '.join(sorted(needs.tables))}")
    names = {u.id: u.eligible for u in card.universe}
    for ident in strategy.universe.universe_ids:
        draft.note(f"원문 대상({ident}): {' '.join(names[ident].split())}")
    if draft.source is None:
        for row in reviews:
            reason = "; ".join([*row.blockers, *row.differences]) or "조건이 맞는 자료가 여럿이다."
            draft.note(f"후보 {row.source.profile.id}: {reason}")
        draft.put("data", TODO, "표준 표 폴더")
        draft.put("universe", TODO, "종목 코드 목록")
    else:
        source = draft.source.source
        profile = source.profile
        draft.put("data", source.path, f"자료 {profile.id}")
        draft.put("universe", profile.universe)
        draft.assumptions += [f"원문과 다른 자료를 썼다. {x}" for x in draft.source.differences]
        if strategy.universe.count is None:
            draft.assumptions.append(
                f"원문에 종목 명단이 없어 {profile.id}의 {len(profile.universe)}개를 썼다."
            )
        first, last = coverage(source.data, sorted(needs.tables))
        original = [t.period for t in card.backtest if t.strategy_id == strategy.id]
        draft.assumptions.append(
            f"보유한 자료의 전체 기간을 쓴다. 원문 기간: {', '.join(original) or '없음'}"
        )
        draft.lines += [f"start: {first}", f"end: {last}"]


def timing(draft: Draft, strategy: Strategy, defaults: dict) -> None:
    """월간 리밸런싱, 직전 종가 신호와 시가 체결만 지원한다. 다르면 확인할 조건으로 남긴다."""
    plan, fill = strategy.rebalancing, strategy.execution
    if plan.frequency != "monthly":
        draft.unresolved.append(f"월간 이외의 리밸런싱은 지원하지 않는다. 원문: {plan.frequency}")
    for label, value in [
        ("신호일", plan.signal_date),
        ("주문 시점", fill.order_time),
        ("체결 시점", fill.execution_time),
        ("체결 가격", fill.execution_price),
    ]:
        if value:
            draft.unresolved.append(
                f"{label}: 원문은 '{value}'. 직전 거래일 종가 신호, 시가 체결과 같은지 확인한다."
            )
    for label, value in [("리밸런싱 조건", plan.trigger), ("보유 기간", plan.holding_period)]:
        if value:
            draft.unresolved.append(f"{label}: 원문은 '{value}'. 설정에 옮기지 못했다.")
    base = defaults["rebalance"]
    draft.note(f"신호와 체결은 기본값: {base['signal']} 신호, {base['execution']} 체결")
    if plan.day and plan.day <= 28:
        draft.put("rebalance", {"day": plan.day}, "원문")
    else:
        if plan.day:
            draft.unresolved.append(f"매월 {plan.day}일은 지원하지 않는다. 28일까지만 쓸 수 있다.")
        draft.note(f"rebalance.day: 원문에 없어 기본값 {base['day']}")

    base = defaults["cost"]
    if fill.transaction_cost_bps is None:
        draft.note(f"cost: 원문에 없어 기본값 {base['bps']}bp, {base['basis']}")
        return
    if fill.cost_basis in ("per_side", "round_trip"):
        draft.put("cost", {"bps": fill.transaction_cost_bps, "basis": fill.cost_basis}, "원문")
        return
    draft.put(
        "cost", {"bps": fill.transaction_cost_bps}, f"원문. 부과 기준은 기본값 {base['basis']}"
    )
    if fill.cost_basis:
        draft.unresolved.append(
            f"비용 기준: 원문은 '{fill.cost_basis}'. {base['basis']}과 같은지 확인한다."
        )


def regime(draft: Draft, strategy: Strategy) -> None:
    spec = strategy.regime
    safe = draft.source.source.profile.safe_asset if draft.source else None
    params = {}
    if spec and spec.type == "rising":
        rule = "체결 전까지 공개된 최신 판본"
        timing = spec.data_timing or ""
        if match := re.fullmatch(r"(?:CLI )?lag (\d+)", timing):
            params["lag_months"] = int(match[1])
            draft.assumptions.append(f"'{timing}'을 체결월보다 {match[1]}개월 앞선 달로 읽었다.")
        elif not timing or timing.removeprefix("CLI ") in LATEST:
            draft.assumptions.append(f"경기지표는 {rule}의 최신월을 쓴다. 원문: {timing or '없음'}")
        else:
            draft.unresolved.append(f"경기지표 시점: 원문은 '{timing}'. {rule}과 같은지 확인한다.")
        if spec.compare is None:
            draft.assumptions.append("경기지표를 전월과 비교한다. 원문에는 비교 시점이 없다.")
        elif spec.compare != "previous_month":
            draft.unresolved.append(f"rising은 전월과만 비교한다. 원문: {spec.compare}")
    draft.put("regime", draft.part(REGIMES, spec.type if spec else "none", params))
    if safe:
        draft.put("fallback", safe.code, f"{safe.name}. 위험 회피 구간과 빈자리에 보유")
        if spec is None:
            draft.assumptions.append(f"종목이 부족하면 남은 자리에 {safe.name}을 보유한다.")
    elif spec:
        draft.put(
            "fallback", TODO, f"위험 회피 때 보유할 종목. 원문: {spec.risk_off_asset or '없음'}"
        )


def compose(
    root: Path, card: ResearchCard, strategy: Strategy, source: dict, data: str | None = None
) -> str:
    defaults = yaml.safe_load((root / DEFAULTS).read_text(encoding="utf-8"))
    needs = data_needs(strategy)
    chosen, reviews = choose(root, needs, data)
    body = Draft(chosen)

    mix = len(strategy.factors) > 1
    rows = []
    for spec in strategy.factors:
        weight = spec.weight if mix else 1.0
        part = body.part(FACTORS, spec.type, factor_params(body, spec))
        rows.append({**part, "weight": TODO if weight is None else weight})
    if rows:
        body.lines.append("factors:  # weight는 점수 혼합 비율이며 투자금 비중이 아니다.")
        body.lines += [f"  - {dump(row)}" for row in rows]
    else:
        body.put("factors", TODO, "원문에 팩터가 없다. 지금 백테스트는 팩터가 하나 이상 필요하다.")
    if strategy.signal.normalize or mix:
        body.put("normalize", body.part(NORMALIZERS, strategy.signal.normalize))
    else:
        body.put("normalize", {"name": "rank"}, "팩터가 하나라 순위로 바꿔도 선정이 같다.")
    body.put("selection", selection(body, strategy))
    regime(body, strategy)

    book = strategy.portfolio
    if book.type != "long_only":
        body.unresolved.append(f"매수 전용만 지원한다. 원문: {book.type or '미기재'}")
    for label, value in [("총 노출", book.gross_exposure), ("비중 제약", book.constraints)]:
        if value:
            body.unresolved.append(f"{label}: 원문은 '{value}'. 설정에 옮기지 못했다.")
    if book.weighting:
        body.put("weighting", body.part(WEIGHTINGS, book.weighting), "원문")
    else:
        body.note(f"weighting: 원문에 없어 기본값 {defaults['weighting']['name']}")
    if strategy.description:
        body.unresolved.append(f"설정에 옮기지 못한 방법: {strategy.description}")
    timing(body, strategy, defaults)

    head = Draft(chosen)
    head.note(f"{card.metadata.title}\n전략: {strategy.name} ({', '.join(strategy.roles)})")
    head.note(f"'{TODO}'을 모두 채우고 unresolved를 비워야 실행된다.")
    head.put("id", f"{card.metadata.paper_id}_{strategy.id}")
    link = {k: source[k] for k in ("key", "revision", "fingerprint")}
    head.put("card", {**link, "strategy": strategy.id})
    select_data(head, root, card, strategy, needs, reviews)
    lines = [*head.lines, *body.lines]
    for key in ("assumptions", "unresolved"):
        if rows := [*getattr(head, key), *getattr(body, key)]:
            if key == "unresolved":
                lines.append("# 하나씩 확인해 정한 내용은 assumptions로 옮기고 여기서는 지운다.")
            lines += [f"{key}:", *(f"  - {dump(text)}" for text in rows)]
    related = {strategy.id, *strategy.signal_ids, *strategy.universe.universe_ids}
    related |= {test.id for test in card.backtest if test.strategy_id == strategy.id}
    questions = [q.reason for q in card.unresolved_questions if related & set(q.affected_ids)]
    if questions:
        lines += ["# 카드에 남은 질문", *(f"# - {text}" for text in questions)]
    return "\n".join(lines) + "\n"


def pick(card: ResearchCard, name: str) -> Strategy:
    matches = [s for s in card.strategies if name == s.id or name in s.roles]
    if len(matches) != 1:
        available = {s.id: s.roles for s in card.strategies}
        raise ValueError(f"Unknown strategy {name!r}. Available: {available}")
    return matches[0]


def open_card(root: Path, selector: str, revision: str | None) -> tuple[ResearchCard, dict]:
    key, card, source = load_published(root, selector, revision=revision)
    if not isinstance(card, ResearchCard):
        raise ValueError(f"{key} {card.revision_id} uses format 1.0.0. Publish it in 2.0.0 first.")
    return card, dict(source, key=key)


def save_draft(path: Path, text: str) -> tuple[Path, list[str]]:
    path.parent.mkdir(parents=True, exist_ok=True)
    # 이미 손으로 채운 설정을 덮어쓰지 않는다.
    with path.open("x", encoding="utf-8", newline="\n") as target:
        target.write(text)
    return path, unfinished(yaml.safe_load(text))


def write_draft(
    root: Path,
    selector: str,
    strategy: str,
    output: Path,
    *,
    revision: str | None = None,
    data: str | None = None,
) -> tuple[Path, list[str]]:
    root = root.resolve()
    card, source = open_card(root, selector, revision)
    text = compose(root, card, pick(card, strategy), source, data)
    return save_draft(root / output, text)


def run_card(
    root: Path, selector: str, *, revision: str | None = None, data: str | None = None
) -> tuple[Path, list[dict]]:
    """카드의 전략마다 자료 선택, 설정 작성과 백테스트를 이어서 실행한다.

    정하지 못한 항목이 있는 전략은 실행하지 않고 그 목록을 남긴 뒤 다음 전략으로 넘어간다.
    """
    root = root.resolve()
    card, source = open_card(root, selector, revision)
    folder = root / "artifacts/runs/cards" / card.metadata.paper_id / uuid4().hex
    rows = []
    for strategy in card.strategies:
        text = compose(root, card, strategy, source, data)
        _, reviews = choose(root, data_needs(strategy), data)
        candidates = {r.source.profile.id: [*r.blockers, *r.differences] for r in reviews}
        path, left = save_draft(folder / f"{strategy.id}.yaml", text)
        row = {
            "strategy": strategy.id,
            "roles": strategy.roles,
            "config": path.relative_to(root).as_posix(),
            "data": yaml.safe_load(text)["data"],
            "assumptions": yaml.safe_load(text).get("assumptions", []),
            "todo": left,
            "collect": required_data(card, strategy) if "data" in left else [],
            "candidates": candidates,
            "run": None,
            "error": None,
        }
        if not left:
            try:
                output, summary = run_backtest(path, root)
                row["run"] = output.relative_to(root).as_posix()
                row["period"] = [str(summary["start"]), str(summary["end"])]
                row["results"] = summary["results"]
            except ValueError as exc:
                row["error"] = str(exc)
        rows.append(row)
    report = {"card": source, "strategies": rows}
    (folder / "report.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return folder, rows


def describe_card(rows: list[dict]) -> str:
    lines = []
    for row in rows:
        lines.append(f"[{row['strategy']}] {', '.join(row['roles'])}")
        lines.append(f"  자료: {row['data']}")
        lines += [f"  가정: {text}" for text in row["assumptions"]]
        if row["run"]:
            lines.append(f"  실행됨 {row['period'][0]} ~ {row['period'][1]}")
            for name, result in row["results"].items():
                sharpe = "없음" if result["sharpe"] is None else f"{result['sharpe']:.2f}"
                lines.append(
                    f"    {name}: CAGR {result['cagr']:.2%}, Sharpe {sharpe},"
                    f" MDD {result['max_drawdown']:.2%}"
                )
        else:
            lines.append("  실행하지 않음")
            if row["collect"]:
                lines.append("  원문과 맞는 자료가 없다. 수집할 데이터:")
                for item in row["collect"]:
                    detail = [item.get(k) for k in ("provider", "frequency", "period")]
                    lines.append(f"  - {' / '.join([item['name'], *filter(None, detail)])}")
                lines.append(
                    "  수집한 뒤 configs/data에 자료 설명서를 쓰고 data prepare를 실행한다."
                )
                for name, reasons in row["candidates"].items():
                    lines.append(f"  보유 자료 {name}: {'; '.join(reasons) or '조건이 맞는다'}")
            skip = ("data", "universe", "fallback") if row["collect"] else ()
            left = [text for text in row["todo"] or [row["error"]] if text not in skip]
            lines += [f"  정할 것: {text}" for text in left]
    return "\n".join(lines)
