"""작은 합성 PDF와 기록 후보로 발행 및 복구를 검증한다."""

import json
import sys
from pathlib import Path

import jsonschema
import pymupdf
import pytest
import yaml
from pydantic import ValidationError

from quantdb.cli.main import main
from quantdb.pipelines.paper_to_strategy import storage
from quantdb.pipelines.paper_to_strategy.models import Candidate, ResearchCard
from quantdb.pipelines.paper_to_strategy.pipeline import create_research_pipeline
from quantdb.pipelines.paper_to_strategy.storage import encode, read_json

DOCS = Path(__file__).resolve().parents[2] / "docs/research_card"


def example(name="strategy"):
    return read_json(DOCS / f"{name}.example.json")


@pytest.mark.parametrize("name", ["strategy", "empirical"])
def test_examples(name):
    data = example(name)
    schema = read_json(DOCS / "candidate.schema.json")
    assert schema == Candidate.model_json_schema()
    jsonschema.validate(data, schema)
    Candidate.model_validate(data)


def test_invalid_references_and_origins():
    def invalid(change):
        data = example()
        change(data)
        with pytest.raises(ValidationError):
            Candidate.model_validate(data)

    invalid(lambda d: d["signals"][0]["provenance"].pop("formula_text"))
    invalid(lambda d: d["signals"][0].update(raw_value=42))
    invalid(lambda d: d["strategies"][0]["factors"][0].update(signal_id="price"))
    invalid(lambda d: d["strategies"][0]["factors"][0].update(field="s1"))
    invalid(lambda d: d["strategies"][0]["universe"].update(universe_ids=["none"]))
    invalid(lambda d: d["signals"][0]["provenance"]["signal_at"].update(evidence_ids=["none"]))
    invalid(
        lambda d: d["strategies"][0]["provenance"]["portfolio.weighting"].update(status="ASSUMED")
    )
    invalid(lambda d: d["strategies"][0]["portfolio"].update(weighting=None))
    invalid(lambda d: d["strategies"][0]["execution"].update(transaction_cost_bps=25.0))
    invalid(lambda d: d["strategies"][0]["provenance"].pop("execution.execution_price"))
    invalid(lambda d: d["strategies"][0]["signal"].update(long_quantile=0.1))
    invalid(lambda d: d["signals"][0].update(expression={"operator": "eval", "args": ["price"]}))
    invalid(lambda d: d["strategies"][1].update(roles=["original"]))
    invalid(lambda d: d["signals"][0].update(input_ids=["s1", "price"]))
    invalid(lambda d: d["evidence"][0].update(page=3))
    invalid(lambda d: d["signals"][0].update(direction=None))
    invalid(lambda d: d["signals"][0]["provenance"]["name"].update(status="DERIVED"))
    invalid(lambda d: d.update(schema_version="9.0.0"))


@pytest.mark.parametrize("text", ['{"a":1,"a":2}', "NaN", "Infinity", "-Infinity"])
def test_json(tmp_path, text):
    path = tmp_path / "bad.json"
    path.write_text(text)
    with pytest.raises(ValueError):
        read_json(path)


def pdf(path, lines):
    with pymupdf.open() as doc:
        for line in lines:
            page = doc.new_page()
            if line:
                page.insert_text((20, 50), line)
        doc.save(path)
    return path


@pytest.fixture
def trial(tmp_path):
    pipeline = create_research_pipeline(tmp_path, extractor="recorded")
    files = [
        pdf(tmp_path / "body.pdf", ["Title", "Table"]),
        pdf(tmp_path / "appendix.pdf", ["Appendix", ""]),
    ]
    run = pipeline.prepare(files)
    path = run / "partial_card.json"
    draft = read_json(path)
    data = example()
    for key in ("reviews", "run_id", "sources"):
        data[key] = draft[key]
    data["metadata"].update(draft["metadata"])
    data["evidence"][0]["source_hash"] = draft["sources"][0]["sha256"]
    for row in data["reviews"]:
        row.update(review_status="REVIEWED", note="fixture")
    data["reviews"][-1]["review_status"] = "BLANK_CONFIRMED"
    path.write_bytes(encode(data))
    return pipeline, run, path, data


def test_revisions_and_registry(trial, tmp_path):
    pipeline, run, path, data = trial
    assert pipeline.finish(run.name, issue=False) == run / "coverage.json"
    registry = tmp_path / "registry/research_cards.yaml"
    assert not registry.exists()
    first = pipeline.finish(run.name, issue=True)
    assert first.parent.name == "v001"
    raw = first.read_bytes()
    schema = read_json(DOCS / "research_card.schema.json")
    assert schema == ResearchCard.model_json_schema()
    jsonschema.validate(read_json(first), schema)
    data["reviews"][0]["note"] = "checked again"
    path.write_bytes(encode(data))
    assert pipeline.finish(run.name, issue=True) == first
    data["research"]["findings"] = ["changed"]
    path.write_bytes(encode(data))
    second = pipeline.finish(run.name, issue=True)
    assert read_json(second)["parent_revision_id"] == "v001"
    assert first.read_bytes() == raw
    (entry,) = yaml.safe_load(registry.read_text(encoding="utf8")).values()
    assert tmp_path / entry["path"] == second
    assert entry["fingerprint"] == storage.fingerprint(
        ResearchCard.model_validate(read_json(second))
    )
    assert entry["revision"] == "v002"


@pytest.mark.parametrize(
    "problem",
    [
        "source",
        "hash",
        "page",
        "review",
        "blank",
        "run",
        "block",
        "span",
        "duplicate",
        "schema",
        "pdf",
    ],
)
def test_fail_closed_and_resume(trial, tmp_path, problem):
    pipeline, run, path, data = trial
    original = path.read_bytes()
    first = pipeline.finish(run.name, issue=True)
    registry = tmp_path / "registry/research_cards.yaml"
    saved = (first.read_bytes(), registry.read_bytes())
    source = tmp_path / "body.pdf"
    pdf_bytes = source.read_bytes()
    match problem:
        case "source":
            data["sources"][1]["sha256"] = "a" * 64
        case "hash":
            data["reviews"][1]["text_hash"] = "a" * 64
        case "page":
            data["reviews"].pop(2)
        case "review":
            data["reviews"][1]["review_status"] = "FAILED"
        case "blank":
            data["reviews"][3]["review_status"] = "REVIEWED"
        case "run":
            data["run_id"] = "different"
        case "block":
            data["evidence"][0]["block_id"] = 100
        case "span":
            data["evidence"][0]["span"] = [0, 999]
        case "duplicate":
            data["reviews"].append(data["reviews"][0])
        case "schema":
            data["schema_version"] = "bad"
        case "pdf":
            source.write_bytes(pdf_bytes + b"\n")
    path.write_bytes(encode(data))
    with pytest.raises(ValueError):
        pipeline.finish(run.name, issue=True)
    assert read_json(run / "errors.json")
    assert read_json(run / "coverage.json")["status"] == "PARTIAL"
    assert (first.read_bytes(), registry.read_bytes()) == saved
    path.write_bytes(original)
    source.write_bytes(pdf_bytes)
    assert pipeline.finish(run.name, issue=True) == first
    assert read_json(run / "errors.json") == []


def test_failed_write_preserves_previous(trial, tmp_path, monkeypatch):
    pipeline, run, path, data = trial
    first = pipeline.finish(run.name, issue=True)
    manifest = first.parents[2] / "manifest.json"
    before = manifest.read_bytes()
    data["metadata"]["title"] = "new"
    path.write_bytes(encode(data))
    real = storage.replace

    def fail(dest, *args):
        if dest.suffix == ".yaml":
            raise OSError("simulated")
        return real(dest, *args)

    monkeypatch.setattr(storage, "replace", fail)
    with pytest.raises(OSError):
        pipeline.finish(run.name, issue=True)
    assert first.exists() and manifest.read_bytes() == before
    assert not list(first.parents[1].glob("v002/*.json"))


def test_cli_and_factories(tmp_path, monkeypatch, capsys):
    for options in ({"parser": "bad"}, {"extractor": "bad"}):
        with pytest.raises(ValueError):
            create_research_pipeline(tmp_path, **options)
    with pytest.raises(ValueError):
        create_research_pipeline(tmp_path).finish("../x", issue=True)
    pdf(tmp_path / "test.pdf", ["Sample"])
    monkeypatch.setattr(
        sys,
        "argv",
        ["quant-research", "paper", "--project-root", str(tmp_path), "prepare", "test.pdf"],
    )
    main()
    run = Path(capsys.readouterr().out.strip())
    assert read_json(run / "pages.json")[0]["blocks"][0]["text"].strip() == "Sample"
    assert read_json(run / "coverage.json")["status"] == "DRAFT"


def test_nontext_page_cannot_be_declared_blank(tmp_path):
    path = tmp_path / "scan.pdf"
    with pymupdf.open() as doc:
        doc.new_page().draw_rect((40, 40, 120, 120))
        doc.save(path)
    pipeline = create_research_pipeline(tmp_path)
    run = pipeline.prepare([path])
    assert read_json(run / "pages.json")[0]["parse_status"] == "UNREADABLE"
    data = example()
    draft = read_json(run / "partial_card.json")
    data.update({key: draft[key] for key in ("run_id", "sources", "reviews")})
    data["reviews"][0].update(review_status="BLANK_CONFIRMED", note="incorrect")
    data["metadata"].update(draft["metadata"])
    data["evidence"][0]["source_hash"] = data["sources"][0]["sha256"]
    (run / "partial_card.json").write_bytes(encode(data))
    with pytest.raises(ValueError, match="Unverified page"):
        pipeline.finish(run.name, issue=True)


def test_white_background_is_blank_but_faint_mark_is_not(tmp_path):
    path = tmp_path / "blank.pdf"
    with pymupdf.open() as doc:
        for mark in (None, (0.98, 0.98, 0.98)):
            page = doc.new_page(width=540, height=780)
            page.draw_rect(page.rect, color=None, fill=(1, 1, 1))
            if mark:
                page.draw_rect((40, 40, 120, 120), color=None, fill=mark)
        doc.save(path)
    run = create_research_pipeline(tmp_path).prepare([path])
    statuses = [page["parse_status"] for page in read_json(run / "pages.json")]
    assert statuses == ["EMPTY", "UNREADABLE"]


def test_bad_pdf(tmp_path):
    path = tmp_path / "broken.pdf"
    path.write_bytes(b"%PDF-1.7\ninvalid")
    with pytest.raises(ValueError):
        create_research_pipeline(tmp_path).prepare([path])


def test_replay_published_card(trial):
    pipeline, run, path, data = trial
    first = pipeline.finish(run.name, issue=True)
    path.write_bytes(encode({**read_json(first), "reviews": data["reviews"]}))
    assert pipeline.finish(run.name, issue=True) == first


def test_published_card_starts_with_strategies_and_omits_page_log(trial):
    pipeline, run, path, data = trial
    card = read_json(pipeline.finish(run.name, issue=True))
    assert list(card)[:2] == ["schema_version", "strategies"]
    assert "reviews" not in card
    strategy = card["strategies"][0]
    assert strategy["signal"] == {"method": "top_n", "count": 2}
    # 원문 미기재는 null과 근거 상태로 남고, 해당 없는 선택 항목은 생략한다.
    assert strategy["portfolio"] == {"type": "long_only", "weighting": "equal"}
    assert strategy["execution"]["execution_price"] is None
    assert strategy["provenance"]["execution.execution_price"]["status"] == "UNSPECIFIED"
    pages = read_json(run / "coverage.json")["pages"]
    assert [row["review_status"] for row in pages][-1] == "BLANK_CONFIRMED"
    assert pages[0]["note"] == "fixture"


def test_reads_card_published_before_format_change():
    path = Path(__file__).resolve().parents[1] / "fixtures/research_card_v1.json"
    card = storage.read_card(path)
    assert card.schema_version == "1.0.0"
    assert card.strategies[0].weighting == "동일가중"
    # 이 값이 바뀌면 이미 발행한 카드의 지문 검사가 실패한다.
    assert storage.fingerprint(card) == (
        "e780f5dc4bbc5760722d654c70f06936f2a952c44528eef936a76dbcdc74c58d"
    )


def test_empirical_report_manifest(tmp_path):
    import hashlib

    pipeline = create_research_pipeline(tmp_path)
    path = pdf(tmp_path / "report.pdf", ["Regression"])
    manifest = tmp_path / "data/references/manifest.jsonl"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(
        json.dumps(
            {
                "id": "report-1",
                "category": "broker_reports",
                "title": "Test",
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            }
        )
    )
    run = pipeline.prepare([path])
    data = example("empirical")
    draft = read_json(run / "partial_card.json")
    data["metadata"].update(draft["metadata"])
    data.update({key: draft[key] for key in ("run_id", "sources", "reviews")})
    data["reviews"][0].update(review_status="REVIEWED", note="OLS")
    data["evidence"][0]["source_hash"] = data["sources"][0]["sha256"]
    (run / "partial_card.json").write_bytes(encode(data))
    result = pipeline.finish(run.name, issue=True)
    assert "broker_reports" in result.parts
    assert read_json(result)["metadata"]["paper_id"] == "report-1"
