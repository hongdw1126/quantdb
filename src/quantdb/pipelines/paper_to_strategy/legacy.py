"""1.0.0 양식으로 발행한 카드를 읽는다. 새 카드는 models의 양식으로만 만든다."""

from typing import Literal, Self

from pydantic import Field, model_validator

from quantdb.data.ingestion.papers.parser import Identifier, Record, Source

from .models import (
    Evaluation,
    Evidence,
    Extraction,
    Fact,
    Limitation,
    Metadata,
    Question,
    Refs,
    Research,
    Review,
    Revision,
    Robustness,
    Signal,
    StatisticalTest,
    Target,
    Text,
    Transform,
    Universe,
    Variable,
)


class Strategy(Fact):
    name: Text
    roles: list[Literal["original", "best_reported", "alternative"]] = Field(min_length=1)
    universe_ids: Refs
    signal_ids: list[Identifier]
    side: Text | None
    selection: Text | None
    weighting: Text | None
    constraints: Text | None
    rebalance: Text | None
    holding_period: Text | None
    parameters: Text | None
    selection_basis: Text


class Cost(Record):
    rate: float = Field(ge=0)
    unit: Literal["decimal", "bp"]
    basis: Text


class Backtest(Fact):
    strategy_id: Identifier
    period: Text
    sample_role: Text
    order_at: Text | None
    execution_at: Text | None
    execution_price: Text | None
    costs: Cost | None
    benchmark: list[Text]
    slippage: Text | None = None
    market_impact: Text | None = None


class CardV1(Record):
    schema_version: Literal["1.0.0"]
    run_id: Identifier
    sources: list[Source] = Field(min_length=1)
    reviews: list[Review] = Field(min_length=1)
    metadata: Metadata
    research: Research
    universe: list[Universe]
    data_requirements: list[Variable]
    preprocessing: list[Transform]
    signals: list[Signal]
    strategies: list[Strategy] = Field(max_length=3)
    backtest: list[Backtest]
    evaluation: list[Evaluation]
    statistical_tests: list[StatisticalTest]
    robustness: list[Robustness]
    replication_targets: list[Target]
    limitations: list[Limitation]
    unresolved_questions: list[Question]
    evidence: list[Evidence] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_links(self) -> Self:
        from .validation import validate_references

        validate_references(self)
        return self


class ResearchCardV1(CardV1):
    revision_id: Revision
    parent_revision_id: Revision | None
    extraction: Extraction
