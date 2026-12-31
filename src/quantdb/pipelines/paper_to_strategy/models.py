"""ResearchCard의 원문 사실과 실행 메타데이터를 분리한다."""

from typing import Annotated, Literal, Self

from pydantic import Field, PositiveInt, model_validator

from quantdb.data.ingestion.papers.parser import Digest, Identifier, Record, Source

Text = Annotated[str, Field(min_length=1, pattern=r"\S")]
Refs = Annotated[list[Identifier], Field(min_length=1)]
Version = Literal["2.0.0"]
Revision = Annotated[str, Field(pattern=r"^v[0-9]{3,}$")]


class Evidence(Record):
    id: Identifier
    source_id: Identifier
    source_hash: Digest
    page: PositiveInt
    location: Text
    block_id: int = Field(ge=0)
    span: list[int] | None = Field(default=None, min_length=2, max_length=2)


class Origin(Record):
    status: Literal["EXPLICIT", "DERIVED", "AMBIGUOUS", "UNSPECIFIED", "NOT_APPLICABLE"]
    evidence_ids: list[Identifier]
    actor: Literal["author", "codex", "reviewer"]
    derivation: Text | None = None
    input_refs: list[Text] = []
    alternatives: list[Text] = []
    reason: Text | None = None

    @model_validator(mode="after")
    def conditions(self) -> Self:
        if self.status in ("EXPLICIT", "DERIVED", "AMBIGUOUS") and not self.evidence_ids:
            raise ValueError("Missing evidence")
        if self.status == "DERIVED" and not (self.input_refs and self.derivation):
            raise ValueError("Derived fields require inputs and derivation")
        if self.status == "AMBIGUOUS" and len(set(self.alternatives)) < 2:
            raise ValueError("Supply alternatives")
        if self.status == "NOT_APPLICABLE" and not self.reason:
            raise ValueError("Explain inapplicability")
        return self


class Fact(Record):
    id: Identifier
    provenance: dict[str, Origin]

    @model_validator(mode="after")
    def field_origins(self) -> Self:
        fields = type(self).model_fields
        required = {k for k, f in fields.items() if f.is_required() or getattr(self, k) is not None}
        required -= {"id", "provenance"}
        if not required <= self.provenance.keys() <= fields.keys() - {"id", "provenance"}:
            raise ValueError(
                f"{self.id}: missing/invalid provenance for {required ^ self.provenance.keys()}"
            )
        for key, origin in self.provenance.items():
            known = origin.status in ("EXPLICIT", "DERIVED")
            if known != (getattr(self, key) is not None):
                raise ValueError(f"{self.id}.{key}: value conflicts with {origin.status}")
        return self


class Metadata(Record):
    paper_id: Identifier
    document_type: Literal["papers", "broker_reports", "research_reports"] = "papers"
    document_version: Text
    title: Text
    authors: list[Text]
    language: Text
    categories: list[Text]
    published_at: Text | None
    publisher: Text | None
    url: Text | None
    doi: Text | None = None
    evidence_ids: Refs


class Research(Record):
    purpose: Text
    hypotheses: list[Text]
    findings: list[Text]
    mechanism: Text | None = None
    contribution: Text | None = None
    evidence_ids: Refs
    trading: Literal["APPLICABLE", "NOT_APPLICABLE", "UNSPECIFIED"]
    preprocessing_status: Literal["EXPLICIT", "UNSPECIFIED", "NOT_APPLICABLE"]


class Universe(Fact):
    asset_classes: list[Text] = Field(min_length=1)
    eligible: Text
    membership_as_of: Text | None = None
    exclusion: Text | None = None


class Variable(Fact):
    original_name: Text
    description: Text
    canonical_name: Text | None
    provider: Text | None
    frequency: Text | None
    unit: Text | None
    period: Text | None
    available_at: Text | None
    disclosed_at: Text | None = None
    depends_on_ids: list[Identifier] | None = None


class Transform(Fact):
    operation: Text
    input_ids: Refs
    order: PositiveInt | None
    missing_policy: Text | None = None
    parameters: Text | None = None


class Expression(Record):
    operator: Literal["add", "subtract", "multiply", "divide", "lag", "log", "rank"]
    args: list["Expression | Identifier | float"]

    @model_validator(mode="after")
    def arity(self) -> Self:
        if len(self.args) != (1 if self.operator in ("log", "rank") else 2):
            raise ValueError("Invalid operator arity")
        return self


class Signal(Fact):
    name: Text
    factor: Text | None
    input_ids: Refs
    formula_text: Text
    latex: Text | None = None
    expression: Expression | None
    expression_note: Text | None
    operators: list[Text]
    frequency: Text | None
    signal_at: Text | None
    decision_at: Text | None
    effective_at: Text | None
    direction: Text | None
    lookback: Text | None
    skip: Text | None = None
    parameters: Text | None = None

    @model_validator(mode="after")
    def formula(self) -> Self:
        if self.expression is None and not self.expression_note:
            raise ValueError("Missing expression_note")

        def check(node):
            if isinstance(node, Expression):
                for arg in node.args:
                    check(arg)
            elif isinstance(node, str) and node not in self.input_ids:
                raise ValueError("Unknown expression input")

        check(self.expression)
        return self


Name = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$")]


class UniverseSpec(Record):
    universe_ids: Refs
    market: Text | None
    asset_class: Text | None
    count: PositiveInt | None


class FactorSpec(Record):
    signal_id: Identifier
    type: Name
    field: Identifier
    lookback: PositiveInt | None
    skip: int | None = Field(ge=0)
    unit: Literal["day", "month", "year"] | None
    formula: Text | None
    weight: float | None = None


class RegimeSpec(Record):
    signal_id: Identifier
    type: Name
    series: list[Identifier] = Field(min_length=1)
    compare: Text | None
    data_timing: Text | None
    risk_off_asset: Text | None


class SignalSpec(Record):
    method: Name
    normalize: Name | None = None
    count: PositiveInt | None = None
    long_quantile: float | None = Field(default=None, gt=0, le=1)
    short_quantile: float | None = Field(default=None, gt=0, le=1)


class PortfolioSpec(Record):
    type: Literal["long_only", "long_short", "short_only"] | None
    weighting: Name | None
    gross_exposure: float | None = None
    constraints: Text | None = None


class RebalancingSpec(Record):
    frequency: Name | None
    day: int | None = Field(default=None, ge=1, le=31)
    trigger: Text | None = None
    signal_date: Text | None
    holding_period: Text | None = None


class ExecutionSpec(Record):
    order_time: Text | None
    execution_time: Text | None
    execution_price: Text | None
    transaction_cost_bps: float | None = Field(ge=0)
    cost_basis: Text | None


class Strategy(Record):
    """코드가 바로 읽는 값은 앞에, 값마다의 출처는 provenance에 경로로 둔다."""

    strategy_id: Identifier
    name: Text
    roles: list[Literal["original", "best_reported", "alternative"]] = Field(min_length=1)
    universe: UniverseSpec
    factors: list[FactorSpec]
    regime: RegimeSpec | None
    signal: SignalSpec
    portfolio: PortfolioSpec
    rebalancing: RebalancingSpec
    execution: ExecutionSpec
    description: Text | None = None
    selection_basis: Text
    provenance: dict[str, Origin]

    @property
    def id(self) -> str:
        return self.strategy_id

    @property
    def signal_ids(self) -> list[str]:
        return [f.signal_id for f in self.factors] + (
            [self.regime.signal_id] if self.regime else []
        )

    def values(self) -> dict[str, tuple[object, bool]]:
        """출처를 적을 경로별로 값과 필수 여부를 돌려준다. 카드 안의 참조 ID는 제외한다."""
        rows = {
            "name": (self.name, True),
            "roles": (self.roles, True),
            "selection_basis": (self.selection_basis, True),
            "description": (self.description, False),
        }
        groups = {k: getattr(self, k) for k in ("universe", "signal", "portfolio")}
        groups.update(rebalancing=self.rebalancing, execution=self.execution)
        groups.update({f"factors.{f.signal_id}": f for f in self.factors})
        if self.regime:
            groups["regime"] = self.regime
        else:
            rows["regime"] = (None, True)
        if not self.factors:
            rows["factors"] = (None, True)
        for prefix, group in groups.items():
            for key, field in type(group).model_fields.items():
                if key not in ("universe_ids", "signal_id", "field", "series"):
                    rows[f"{prefix}.{key}"] = (getattr(group, key), field.is_required())
        return rows

    @model_validator(mode="after")
    def field_origins(self) -> Self:
        if len(set(self.signal_ids)) != len(self.signal_ids):
            raise ValueError("Duplicate strategy signal")
        rows = self.values()
        required = {k for k, (value, needed) in rows.items() if needed or value is not None}
        if not required <= self.provenance.keys() <= rows.keys():
            raise ValueError(
                f"{self.id}: missing/invalid provenance for {required ^ self.provenance.keys()}"
            )
        for key, origin in self.provenance.items():
            if (origin.status in ("EXPLICIT", "DERIVED")) != (rows[key][0] is not None):
                raise ValueError(f"{self.id}.{key}: value conflicts with {origin.status}")
        if self.signal.method == "top_n" and "signal.count" not in self.provenance:
            raise ValueError(f"{self.id}: top_n requires signal.count")
        return self


class Backtest(Fact):
    strategy_id: Identifier
    period: Text
    sample_role: Text
    benchmark: list[Text]
    slippage: Text | None = None
    market_impact: Text | None = None


class Evaluation(Fact):
    backtest_ids: Refs
    metrics: list[Text] = Field(min_length=1)
    return_basis: Text | None
    annualization: Text | None


class StatisticalTest(Fact):
    method: Text
    sample: Text
    hypothesis: Text | None
    estimator: Text | None
    standard_errors: Text | None
    lag: Text | None
    dependent: Text | None = None
    independent: list[Text] | None = None
    controls: list[Text] | None = None


class Robustness(Fact):
    base_analysis_id: Identifier
    method: Text
    comparison: Text
    target_ids: list[Identifier]


class Target(Fact):
    table: Text | None = None
    figure: Text | None = None
    row: Text | None = None
    column: Text | None = None
    strategy_id: Identifier | None = None
    backtest_id: Identifier | None = None
    statistical_test_id: Identifier | None = None
    metric: Text
    reported_value: float
    unit: Text
    sample: Text
    return_basis: Text | None
    t_stat: float | None = None
    p_value: float | None = Field(default=None, ge=0, le=1)


class Limitation(Record):
    id: Identifier
    origin: Literal["author", "reviewer"]
    description: Text
    evidence_ids: Refs


class Question(Record):
    id: Identifier
    path: Text
    reason: Text
    affected_ids: Refs
    evidence_ids: list[Identifier]


class Review(Record):
    source_id: Identifier
    page: PositiveInt
    text_hash: Digest
    review_status: Literal["REVIEWED", "BLANK_CONFIRMED", "PENDING", "FAILED"]
    note: Text


class CardBody(Record):
    schema_version: Version
    strategies: list[Strategy] = Field(max_length=3)
    metadata: Metadata
    research: Research
    signals: list[Signal]
    data_requirements: list[Variable]
    universe: list[Universe]
    preprocessing: list[Transform]
    backtest: list[Backtest]
    evaluation: list[Evaluation]
    statistical_tests: list[StatisticalTest]
    robustness: list[Robustness]
    replication_targets: list[Target]
    limitations: list[Limitation]
    unresolved_questions: list[Question]
    evidence: list[Evidence] = Field(min_length=1)
    sources: list[Source] = Field(min_length=1)
    run_id: Identifier

    @model_validator(mode="after")
    def validate_links(self) -> Self:
        from .validation import validate_references

        validate_references(self)
        return self


class Candidate(CardBody):
    """작성 중인 후보. 쪽별 검토 기록은 실행 폴더에만 남고 발행본에는 넣지 않는다."""

    reviews: list[Review] = Field(min_length=1)


class Extraction(Record):
    parser_version: Text
    prompt_version: Text
    model: Text
    processed_at: Text
    status: Literal["VALIDATED"]


class ResearchCard(CardBody):
    revision_id: Revision
    parent_revision_id: Revision | None
    extraction: Extraction
