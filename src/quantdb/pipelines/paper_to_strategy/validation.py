"""카드 내 참조와 원본 PDF의 물리 페이지를 대조한다."""

from __future__ import annotations

from graphlib import TopologicalSorter
from itertools import chain
from typing import TYPE_CHECKING

from quantdb.data.ingestion.papers.parser import Page

if TYPE_CHECKING:
    from .models import Candidate


def has_value(obj, field: str) -> bool:
    if field not in obj.provenance:
        return False
    if hasattr(obj, "values"):
        return obj.values()[field][0] is not None
    return getattr(obj, field) is not None


def validate_references(card: Candidate) -> None:
    sources = {s.source_id: s for s in card.sources}
    if len(sources) != len(card.sources) or len({s.sha256 for s in card.sources}) != len(sources):
        raise ValueError("Duplicate source")
    if card.sources[0].source_type != "main" or any(
        s.source_type != "appendix" for s in card.sources[1:]
    ):
        raise ValueError("Expected one main PDF followed by appendices")
    expected = {(s.source_id, n) for s in card.sources for n in range(1, s.page_count + 1)}
    for item in card.evidence:
        if (item.source_id, item.page) not in expected or sources[
            item.source_id
        ].sha256 != item.source_hash:
            raise ValueError(f"Invalid evidence source: {item.id}")

    # 발행본에는 쪽별 검토 기록이 없다. 1.0.0 카드와 작성 중인 후보만 검사한다.
    if hasattr(card, "reviews"):
        if (
            len(card.reviews) != len(expected)
            or {(p.source_id, p.page) for p in card.reviews} != expected
        ):
            raise ValueError("Incomplete or duplicate page coverage")
        if any(p.review_status not in ("REVIEWED", "BLANK_CONFIRMED") for p in card.reviews):
            raise ValueError("Page review incomplete")

    facts = list(
        chain(
            card.universe,
            card.data_requirements,
            card.preprocessing,
            card.signals,
            card.strategies,
            card.backtest,
            card.evaluation,
            card.statistical_tests,
            card.robustness,
            card.replication_targets,
        )
    )
    nodes = {obj.id: obj for obj in facts}
    all_ids = [
        obj.id for obj in chain(facts, card.evidence, card.limitations, card.unresolved_questions)
    ]
    if len(all_ids) != len(set(all_ids)):
        raise ValueError("Duplicate ID")

    def require(refs, *groups):
        missing = set(refs) - {obj.id for obj in chain(*groups)}
        if missing or len(refs) != len(set(refs)):
            raise ValueError(f"Unknown, incompatible or duplicate references: {refs}")

    for obj in [card.metadata, card.research, *card.limitations, *card.unresolved_questions]:
        require(obj.evidence_ids, card.evidence)
    for question in card.unresolved_questions:
        require(question.affected_ids, facts)
    for obj in facts:
        for origin in obj.provenance.values():
            require(origin.evidence_ids, card.evidence)
            for ref in origin.input_refs:
                key, _, field = ref.partition(".")
                if key not in nodes or not has_value(nodes[key], field):
                    raise ValueError(f"Invalid derivation input {ref}")

    graph = TopologicalSorter()
    for data in card.data_requirements:
        inputs = data.depends_on_ids or []
        require(inputs, card.data_requirements)
        graph.add(data.id, *inputs)
    for step in card.preprocessing:
        require(step.input_ids, card.data_requirements, card.preprocessing)
        graph.add(step.id, *step.input_ids)
    for signal in card.signals:
        require(signal.input_ids, card.data_requirements, card.preprocessing, card.signals)
        graph.add(signal.id, *signal.input_ids)
    graph.prepare()

    if bool(card.strategies) != (card.research.trading == "APPLICABLE"):
        raise ValueError("Inconsistent trading status")
    if card.preprocessing and card.research.preprocessing_status != "EXPLICIT":
        raise ValueError("Inconsistent preprocessing status")
    roles = set()
    for strategy in card.strategies:
        spec = getattr(strategy, "universe", strategy)
        require(spec.universe_ids, card.universe)
        require(strategy.signal_ids, card.signals)
        for factor in getattr(strategy, "factors", []):
            require([factor.field], card.data_requirements)
        if regime := getattr(strategy, "regime", None):
            require(regime.series, card.data_requirements)
        for role in strategy.roles:
            if role in roles:
                raise ValueError(f"Duplicate strategy role {role}")
            roles.add(role)
    for test in card.backtest:
        require([test.strategy_id], card.strategies)
    for evaluation in card.evaluation:
        require(evaluation.backtest_ids, card.backtest)
    for check in card.robustness:
        require([check.base_analysis_id], card.statistical_tests, card.backtest, card.evaluation)
        require(check.target_ids, card.replication_targets)
    for target in card.replication_targets:
        for ref, group in [
            (target.backtest_id, card.backtest),
            (target.strategy_id, card.strategies),
            (target.statistical_test_id, card.statistical_tests),
        ]:
            if ref:
                require([ref], group)
        if (
            target.backtest_id
            and target.strategy_id
            and nodes[target.backtest_id].strategy_id != target.strategy_id
        ):
            raise ValueError("Target strategy does not match backtest")
        if not (target.backtest_id or target.strategy_id or target.statistical_test_id):
            raise ValueError("Target requires analysis reference")


def check_pages(card: Candidate, pages: list[Page]) -> None:
    index = {(p.source_id, p.page): p for p in pages}
    for review in card.reviews:
        page = index.get((review.source_id, review.page))
        if (
            not page
            or page.text_hash != review.text_hash
            or page.parse_status not in ("TEXT", "EMPTY")
        ):
            raise ValueError(f"Unverified page {review.source_id}/{review.page}")
        if (page.parse_status == "EMPTY") != (review.review_status == "BLANK_CONFIRMED"):
            raise ValueError(f"Check blank or scanned page {review.source_id}/{review.page}")
    for ref in card.evidence:
        blocks = index[ref.source_id, ref.page].blocks
        block = next((b for b in blocks if b.block_id == ref.block_id), None)
        if block is None or (ref.span and not 0 <= ref.span[0] < ref.span[1] <= len(block.text)):
            raise ValueError(f"Invalid block or span: {ref.id}")
