"""발행 카드와 특정 시점의 로컬 자료를 대조한다. 수집과 실험은 실행하지 않는다."""

from collections import Counter
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

import yaml

from quantdb.data.catalog.availability import (
    DataField,
    digest,
    load_catalog,
    local_path,
    normalize,
    profile_field,
)

from .legacy import ResearchCardV1
from .models import ResearchCard, Variable
from .storage import encode, fingerprint, read_card, read_json, replace


def load_published(root: Path, selector: str, *, revision: str | None = None):
    """등록된 판본 안에서만 개정을 찾고 발행 순서와 선택한 카드의 지문을 검증한다."""
    root = root.resolve()
    registry = root / "registry/research_cards.yaml"
    index = yaml.safe_load(registry.read_text(encoding="utf8"))
    choices = [key for key, row in index.items() if row["paper_id"] == selector]
    if selector in index:
        choices = [selector]
    if len(choices) != 1:
        raise ValueError(f"Expected one published edition for {selector!r}, found {choices}")
    key = choices[0]
    entry = index[key]
    current_path = local_path(root, entry["path"])
    cards = (root / "data/research/research_cards").resolve()
    if not current_path.is_relative_to(cards) or len(current_path.relative_to(cards).parts) != 5:
        raise ValueError("Invalid card path")
    base = current_path.parents[2]
    if base.name != key:
        raise ValueError("Invalid card path")
    manifest = read_json(base / "manifest.json")
    history = manifest["revisions"]
    if not history or not isinstance(history, list):
        raise ValueError("Missing card revisions")
    records = {}
    for number, row in enumerate(history, 1):
        expected = f"v{number:03}"
        if row["revision"] != expected or row["path"] != f"revisions/{expected}/research_card.json":
            raise ValueError("Invalid card revision history")
        records[expected] = row
    latest = history[-1]
    if not (
        entry["revision"] == manifest["current"] == latest["revision"]
        and entry["fingerprint"] == latest["fingerprint"]
        and current_path == base / latest["path"]
    ):
        raise ValueError("Registry and manifest disagree")
    selected = manifest["current"] if revision is None else revision
    if selected not in records:
        raise ValueError(f"Unknown revision for {key}: {selected!r}")

    def verified_card(version: str) -> tuple[ResearchCard | ResearchCardV1, Path]:
        record = records[version]
        path = base / record["path"]
        if path.resolve() != path:
            raise ValueError("Invalid card path")
        card = read_card(path)
        number = int(version[1:])
        parent = history[number - 2]["revision"] if number > 1 else None
        if not (
            card.metadata.paper_id == entry["paper_id"]
            and card.metadata.document_type == base.parent.name
            and card.revision_id == version
            and card.parent_revision_id == parent
            and fingerprint(card) == record["fingerprint"]
            and entry["sources"] == [s.sha256 for s in card.sources]
        ):
            raise ValueError("Registry, manifest and ResearchCard disagree")
        return card, path

    # 과거 개정을 선택해도 현재 등록본의 불일치를 숨기지 않는다.
    if selected != manifest["current"]:
        verified_card(manifest["current"])
    card, path = verified_card(selected)
    return (
        key,
        card,
        {
            "path": path.relative_to(root).as_posix(),
            "sha256": digest(path),
            "fingerprint": records[selected]["fingerprint"],
            "revision": card.revision_id,
            "paper_id": card.metadata.paper_id,
        },
    )


def inspect_match(root: Path, variable: Variable, field: DataField, dataset: dict):
    result = {"field": field.model_dump(), "checks": {}, "observations": None}
    for name in ("frequency", "unit", "provider"):
        required = getattr(variable, name)
        result["checks"][name] = (
            normalize(required) == normalize(getattr(field, name)) if required else None
        )
    if dataset["status"] != "local":
        return dict(result, status="NON_LOCAL", catalog_status=dataset["status"])
    if not dataset["exists"] or dataset["hash_matches"] is False:
        return dict(result, status="FILE_MISSING" if not dataset["exists"] else "HASH_MISMATCH")
    try:
        stats = profile_field(root, dataset, field, variable.period)
    except (ValueError, KeyError, OSError) as exc:
        return dict(result, status="READ_ERROR", error=str(exc))
    result["observations"] = stats
    flags = []
    if not stats["period_parsed"]:
        flags.append("PERIOD_UNRESOLVED")
    if stats["invalid_dates"] or stats["invalid_keys"] or stats["duplicate_keys"]:
        flags.append("KEY_QUALITY")
    if stats["missing_or_invalid"] or stats["missing_months"]:
        flags.append("GAPS")
    if stats["invalid_availability"] != 0:
        flags.append("DISCLOSURE_TIME_UNVERIFIED")
    if not field.entity:
        flags.append("SERIES_DEFINITION_REVIEW")
    else:
        flags.append("UNIVERSE_MEMBERSHIP_REVIEW")
    if stats["missing_months"] is None or normalize(field.frequency) == "daily":
        flags.append("CALENDAR_REVIEW")
    if not stats["valid_values"]:
        state = "NO_OBSERVATIONS"
    elif False in result["checks"].values():
        state = "MISMATCH"
    elif not stats["period_parsed"]:
        state = "PERIOD_UNRESOLVED"
    elif (
        stats["missing_months"]
        or stats["missing_or_invalid"]
        or stats["duplicate_keys"]
        or stats["invalid_keys"]
        or stats["invalid_dates"]
    ):
        state = "PARTIAL"
    else:
        state = "OBSERVED"
    return dict(result, status=state, review=flags)


def inspect_variable(root: Path, variable: Variable, catalog: dict):
    names = {normalize(n) for n in (variable.canonical_name, variable.original_name) if n}
    matches = []
    for field in catalog["fields"]:
        if names.intersection(normalize(n) for n in (field.name, field.column, *field.aliases)):
            matches.append(inspect_match(root, variable, field, catalog["datasets"][field.dataset]))
    state = "NOT_CATALOGUED"
    if matches:
        state = matches[0]["status"] if len(matches) == 1 else "MULTIPLE_CANDIDATES"
    if not matches and variable.depends_on_ids:
        state = "DERIVATION_REVIEW"
    return {
        "id": variable.id,
        "original_name": variable.original_name,
        "canonical_name": variable.canonical_name,
        "definition": variable.description,
        "period": variable.period,
        "frequency": variable.frequency,
        "unit": variable.unit,
        "paper_provider": variable.provider,
        "available_at": variable.available_at,
        "depends_on_ids": variable.depends_on_ids or [],
        "source_evidence": variable.provenance["description"].evidence_ids,
        "status": state,
        "candidates": matches,
        "collection": "UNVERIFIED",
        "substitution": None,
    }


def library_checks(card: ResearchCard, catalog: dict):
    rows = []
    for signal in card.signals:
        requests = [("signals", signal.name)]
        requests.extend(("operators", name) for name in signal.operators)
        if signal.factor:
            requests.append(("factors", signal.factor))
        for kind, name in requests:
            matches = [
                entry
                # 원문의 연산이 팩터나 신호로 구현돼 있을 수 있다.
                for group in ((kind, "factors", "signals") if kind == "operators" else (kind,))
                for ident, entry in catalog[group].items()
                if normalize(name) in map(normalize, (ident, *entry["aliases"]))
            ]
            rows.append(
                {
                    "signal_id": signal.id,
                    "kind": kind,
                    "name": name,
                    "status": "DEFINITION_REVIEW" if matches else "NOT_REGISTERED",
                    "matches": matches,
                }
            )
    return rows


def signal_checks(card: ResearchCard, gaps: list[str], library: list[dict]):
    """신호에 연결된 입력만 추적한다. 체결 가정은 이 검사에 포함하지 않는다."""
    dependencies = {v.id: v.depends_on_ids or [] for v in card.data_requirements}
    dependencies.update({v.id: v.input_ids for v in [*card.preprocessing, *card.signals]})
    for signal in card.signals:
        stack = [signal.id]
        seen = set()
        while stack:
            item = stack.pop()
            if item not in seen:
                seen.add(item)
                stack.extend(dependencies[item])
        missing = sorted(seen.intersection(gaps))
        operators = sorted(
            {
                row["name"]
                for row in library
                if row["signal_id"] in seen
                and row["kind"] == "operators"
                and row["status"] == "NOT_REGISTERED"
            }
        )
        yield {
            "signal": signal.id,
            "unconfirmed_inputs": missing,
            "unregistered_operators": operators,
            "status": "DATA_GAPS"
            if missing
            else "IMPLEMENTATION_REVIEW"
            if operators
            else "PIT_REVIEW",
        }


def timing_review(card: ResearchCard | ResearchCardV1) -> list[dict]:
    if isinstance(card, ResearchCardV1):
        fields = ("order_at", "execution_at", "execution_price", "costs")
        rows = [("backtest", b.id, b.provenance, fields) for b in card.backtest]
    else:
        fields = [
            "rebalancing.signal_date",
            *(f"execution.{k}" for k in ("order_time", "execution_time", "execution_price")),
            *(f"execution.{k}" for k in ("transaction_cost_bps", "cost_basis")),
        ]
        rows = [("strategy", s.id, s.provenance, fields) for s in card.strategies]
    return [
        {
            kind: ident,
            "unresolved": [k for k in fields if origins[k].status in ("AMBIGUOUS", "UNSPECIFIED")],
        }
        for kind, ident, origins, fields in rows
    ]


def assessment(card: ResearchCard, variables, library):
    # 단위와 값이 맞더라도 PIT와 유니버스 검증, 실험 승인을 대신하지 않는다.
    gaps = [row["id"] for row in variables if row["status"] != "OBSERVED"]
    return {
        "data_review": "GAPS" if gaps else "REVIEW" if variables else "NO_REQUIREMENTS",
        "unconfirmed_inputs": gaps,
        "signal_review": list(signal_checks(card, gaps, library)),
        "unregistered_operators": sorted(
            {
                row["name"]
                for row in library
                if row["status"] == "NOT_REGISTERED" and row["kind"] == "operators"
            }
        ),
        "universe_review": [u.model_dump(exclude={"provenance"}) for u in card.universe],
        "preprocessing_review": [p.model_dump(exclude={"provenance"}) for p in card.preprocessing],
        "open_questions": [q.model_dump() for q in card.unresolved_questions],
        "timing_review": timing_review(card),
        "execution_approved": False,
    }


class LocalFeasibility:
    def __init__(self, root: Path):
        self.root = root.resolve()

    def run(self, selector: str, *, revision: str | None = None) -> Path:
        key, card, source = load_published(self.root, selector, revision=revision)
        catalog = load_catalog(self.root)
        variables = [inspect_variable(self.root, v, catalog) for v in card.data_requirements]
        library = library_checks(card, catalog)
        snapshot = {k: rows for k, rows in catalog.items() if k != "fields"}
        snapshot["fields"] = [field.model_dump() for field in catalog["fields"]]
        stamp = datetime.now(UTC)
        report = {
            "schema_version": "1.0.0",
            "checked_at": stamp.isoformat(),
            "scope": "local_registry",
            "card": dict(source, key=key),
            "catalog_sha256": sha256(encode(snapshot)).hexdigest(),
            "catalog": snapshot,
            "summary": dict(Counter(v["status"] for v in variables)),
            "requirements": variables,
            "library": library,
            "assessment": assessment(card, variables, library),
        }
        run = (
            self.root
            / "artifacts/reports/feasibility"
            / card.metadata.paper_id
            / card.revision_id
            / stamp.strftime("%Y%m%dT%H%M%S%fZ")
        )
        run.mkdir(parents=True, exist_ok=False)
        path = run / "feasibility.json"
        replace(path, encode(report))
        return path


def create_feasibility_pipeline(root: Path, name="local") -> LocalFeasibility:
    if name != "local":
        raise ValueError(f"Unknown feasibility source: {name}")
    return LocalFeasibility(root)
