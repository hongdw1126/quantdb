"""합성 관측값으로 자료 대조와 카드 불변성을 검증한다."""

import sys
from pathlib import Path

import pandas as pd
import pytest
import yaml

from quantdb.cli.main import main
from quantdb.data.catalog.availability import digest, load_catalog, local_path
from quantdb.pipelines.paper_to_strategy.feasibility import create_feasibility_pipeline
from quantdb.pipelines.paper_to_strategy.models import Candidate, Extraction
from quantdb.pipelines.paper_to_strategy.storage import encode, publish, read_json


def registry(root, name, rows):
    (root / "registry" / f"{name}.yaml").write_text(yaml.safe_dump({name: rows}), encoding="utf8")


def setup(
    root,
    *,
    status="local",
    unit="KRW",
    period="2020-01-01/2020-03-31",
    suffix="csv",
    duplicate=False,
    hash_mismatch=False,
):
    candidate = read_json(
        Path(__file__).resolve().parents[2] / "docs/research_card/strategy.example.json"
    )
    candidate["data_requirements"][0]["period"] = period
    card = publish(
        root,
        Candidate.model_validate(candidate),
        Extraction(
            parser_version="fixture",
            model="fixture",
            prompt_version="1",
            processed_at="2026-01-01",
            status="VALIDATED",
        ),
    )
    table = root / f"prices.{suffix}"
    df = pd.DataFrame(
        {
            "day": ["2019-12-31", "2020-01-31", "2020-02-29", "2020-03-31", "2020-04-30"],
            "close": [99.0, 0.0, 2.0, 3.0, 99.0],
        }
    )
    if suffix == "parquet":
        df.to_parquet(table, index=False)
    else:
        df.to_csv(table, index=False)
    ds = {"path": table.name, "id": "prices", "status": status}
    if hash_mismatch:
        ds["sha256"] = "0" * 64
    registry(root, "datasets", [ds])
    field = {
        "name": "price",
        "aliases": ["P"],
        "column": "close",
        "date": "day",
        "dataset": "prices",
        "frequency": "monthly",
        "unit": unit,
        "provider": "demo",
    }
    registry(root, "data_fields", [field, dict(field, name="other")] if duplicate else [field])
    for name in ("operators", "signals", "factors"):
        registry(root, name, [])
    return card, table


def report(root, selector="example"):
    return read_json(create_feasibility_pipeline(root).run(selector))


@pytest.mark.parametrize("suffix", ["csv", "parquet"])
def test_cli(tmp_path, suffix, monkeypatch, capsys):
    card, table = setup(tmp_path, suffix=suffix)
    paths = [card, table, tmp_path / "registry/research_cards.yaml"]
    before = [digest(path) for path in paths]
    monkeypatch.setattr(
        sys,
        "argv",
        ["quant-research", "paper", "--project-root", str(tmp_path), "feasibility", "example"],
    )
    main()
    path = Path(capsys.readouterr().out.strip())
    result = read_json(path)
    assert result["summary"] == {"OBSERVED": 1}
    check = result["requirements"][0]["candidates"][0]
    assert check["observations"]["valid_values"] == 3
    assert check["observations"]["first"] == "2020-01-31"
    assert "DISCLOSURE_TIME_UNVERIFIED" in check["review"]
    assert not result["assessment"]["execution_approved"]
    assert result["assessment"]["signal_review"][0]["status"] == "IMPLEMENTATION_REVIEW"
    assert result["assessment"]["unregistered_operators"] == ["lag", "subtract"]
    assert result["catalog_sha256"] == report(tmp_path, result["card"]["key"])["catalog_sha256"]
    assert before == [digest(p) for p in paths]


@pytest.mark.parametrize(
    ("kwargs", "status"),
    [
        ({"unit": "USD"}, "MISMATCH"),
        ({"period": "2020"}, "PERIOD_UNRESOLVED"),
        ({"period": "2022-01-01/2022-02-01"}, "NO_OBSERVATIONS"),
        ({"duplicate": True}, "MULTIPLE_CANDIDATES"),
        ({"hash_mismatch": True}, "HASH_MISMATCH"),
        ({"status": "report_only"}, "NON_LOCAL"),
        ({"status": "collector_only"}, "NON_LOCAL"),
        ({"status": "synthetic"}, "NON_LOCAL"),
    ],
)
def test_no_automatic_approval(tmp_path, kwargs, status):
    setup(tmp_path, **kwargs)
    result = report(tmp_path)
    assert result["summary"] == {status: 1}
    assert result["assessment"]["signal_review"][0]["unconfirmed_inputs"] == ["price"]
    assert not result["assessment"]["execution_approved"]


def test_gaps_and_invalid_keys(tmp_path):
    _, table = setup(tmp_path)
    first = report(tmp_path)
    table.write_text(
        "day,close\n2020-01-01,1\n2020-01-01,1\n2020-03-01,\n2020-03-02,inf\ninvalid,3\n"
    )
    result = report(tmp_path)
    assert first["catalog_sha256"] != result["catalog_sha256"]
    row = result["requirements"][0]
    assert row["status"] == "PARTIAL"
    stats = row["candidates"][0]["observations"]
    assert stats["missing_months"] == ["2020-02", "2020-03"]
    assert stats["duplicate_keys"] == 1 and stats["invalid_dates"] == 1
    assert stats["missing_fraction"] == 0.5
    assert stats["dates_with_missing_values"][0]["loss_if_dropped"] == 1.0


def test_unknown_and_broken_field(tmp_path):
    _, table = setup(tmp_path)
    table.write_text("day,wrong\n")
    assert report(tmp_path)["summary"] == {"READ_ERROR": 1}
    registry(tmp_path, "data_fields", [])
    assert report(tmp_path)["summary"] == {"NOT_CATALOGUED": 1}


def test_invalid_registry(tmp_path):
    card, _ = setup(tmp_path)
    data = read_json(card)
    data["metadata"]["title"] = "modified"
    card.write_bytes(encode(data))
    with pytest.raises(ValueError, match="disagree"):
        report(tmp_path)
    with pytest.raises(ValueError):
        report(tmp_path, "unknown")
    with pytest.raises(ValueError):
        create_feasibility_pipeline(tmp_path, "remote")
    with pytest.raises(ValueError):
        local_path(tmp_path, "../x")
    registry(tmp_path, "datasets", [])
    with pytest.raises(ValueError, match="Unknown dataset"):
        load_catalog(tmp_path)


@pytest.mark.parametrize("action", ["feasibility"])
def test_select_previous_revision(tmp_path, monkeypatch, capsys, action):
    first, _ = setup(tmp_path)
    second, _ = setup(tmp_path, period="2021-01-01/2021-03-31")
    sources = Path(__file__).resolve().parents[2] / "registry/collection_sources.yaml"
    (tmp_path / "registry/collection_sources.yaml").write_bytes(sources.read_bytes())
    current = report(tmp_path)
    assert current["card"]["revision"] == "v002"
    assert current["summary"] == {"NO_OBSERVATIONS": 1}
    paths = [
        first,
        second,
        first.parents[2] / "manifest.json",
        tmp_path / "registry/research_cards.yaml",
    ]
    before = [digest(p) for p in paths]
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "quant-research",
            "paper",
            "--project-root",
            str(tmp_path),
            action,
            current["card"]["key"],
            "--revision",
            "v001",
        ],
    )
    main()
    output = Path(capsys.readouterr().out.strip())
    result = read_json(output)
    local = read_json(output.with_name("feasibility.json"))
    assert result["card"] == local["card"]
    assert result["card"]["revision"] == "v001"
    assert result["card"]["sha256"] == digest(first)
    assert tmp_path / result["card"]["path"] == first
    assert local["summary"] == {"OBSERVED": 1}
    assert before == [digest(p) for p in paths]


def test_revision_never_falls_back_or_accepts_changes(tmp_path):
    first, _ = setup(tmp_path)
    setup(tmp_path, unit="USD", period="2021-01-01/2021-03-31")
    pipeline = create_feasibility_pipeline(tmp_path)
    for invalid in ["v000", "v003", "../v001", ""]:
        with pytest.raises(ValueError):
            pipeline.run("example", revision=invalid)
    data = read_json(first)
    data["metadata"]["title"] = "changed"
    first.write_bytes(encode(data))
    with pytest.raises(ValueError, match="disagree"):
        pipeline.run("example", revision="v001")
    assert not (tmp_path / "artifacts").exists()


@pytest.mark.parametrize("change", ["duplicate", "outside", "parent"])
def test_invalid_history(tmp_path, change):
    first, _ = setup(tmp_path)
    second, _ = setup(tmp_path, period="2021-01-01/2021-03-31")
    manifest = first.parents[2] / "manifest.json"
    history = read_json(manifest)
    if change == "parent":
        data = read_json(second)
        data["parent_revision_id"] = None
        second.write_bytes(encode(data))
    elif change == "duplicate":
        history["revisions"].insert(0, history["revisions"][0])
    else:
        history["revisions"][0]["path"] = "../outside.json"
    manifest.write_bytes(encode(history))
    with pytest.raises(ValueError):
        create_feasibility_pipeline(tmp_path).run("example", revision="v001")


def test_alias_finds_operator_implemented_as_factor(tmp_path):
    setup(tmp_path)
    entry = {"id": "difference", "path": "x.py", "status": "existing", "aliases": ["Subtract"]}
    registry(tmp_path, "factors", [entry])
    result = report(tmp_path)
    row = next(r for r in result["library"] if r["name"] == "subtract")
    assert row["status"] == "DEFINITION_REVIEW"
    assert [match["id"] for match in row["matches"]] == ["difference"]
    assert result["assessment"]["unregistered_operators"] == ["lag"]
