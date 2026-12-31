"""기존 경로와 새 실행 결과가 동일한 계약을 유지하는지 확인한다."""

import json
from datetime import date
from hashlib import sha256
from unittest.mock import Mock

import pandas as pd
import pytest

from quantdb.backtest.vectorized.engine import VectorizedEngine
from quantdb.core import BacktestRequest, Settings
from quantdb.data.api.synthetic import synthetic_dataset
from quantdb.data.catalog.availability import load_catalog
from quantdb.data.catalog.paths import local_path
from quantdb.data.ingestion.wrds.collect import collect, create_dataset
from quantdb.pipelines.demo import run_demo, run_top_equal


def test_run_demo_previous_import():
    from quantdb.experiments.runner.demo import run_demo as previous

    assert run_demo is previous


def test_pipeline_matches_engine():
    data = synthetic_dataset()
    settings = Settings()
    _, targets, result = run_top_equal(data, settings)
    previous = VectorizedEngine().run(
        BacktestRequest(data.prices, targets, settings, data.release_id)
    )
    assert result.metrics == previous.metrics
    for name in ("nav", "weights", "trades"):
        pd.testing.assert_frame_equal(getattr(result, name), getattr(previous, name))


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("data/market/ojk/run/raw/x.pdf", "data/raw/ojk/run/raw/x.pdf"),
        ("data/market/ecb/run/observations.csv", "data/processed/macro/ecb/run/observations.csv"),
        (
            "data/market/upbit/run/observations.csv",
            "data/processed/alternative/upbit/run/observations.csv",
        ),
        ("data/dataguide/collections/1.xlsx", "data/raw/dataguide/collections/1.xlsx"),
        ("data/research_cards/p/v001", "data/research/research_cards/p/v001"),
        ("artifacts/feasibility/p/v001", "artifacts/reports/feasibility/p/v001"),
    ],
)
def test_historical_path(tmp_path, old, new):
    expected = tmp_path / new
    expected.parent.mkdir(parents=True)
    expected.write_bytes(b"fixed")
    assert local_path(tmp_path, old) == expected
    assert local_path(tmp_path, new) == expected


def test_competing_registries_are_rejected(tmp_path):
    folder = tmp_path / "registry/datasets"
    folder.mkdir(parents=True)
    (folder / "index.yaml").write_text("datasets: []")
    (folder.parent / "datasets.yaml").write_text("datasets: []")
    with pytest.raises(ValueError, match="Ambiguous"):
        load_catalog(tmp_path)


@pytest.mark.parametrize("name", ["prices_daily", "fundamentals_quarterly"])
def test_wrds_snapshot_boundaries(tmp_path, name):
    dataset = create_dataset(name)
    day = date(2020, 1, 2)
    frame = pd.DataFrame(
        [
            {
                **dict.fromkeys(dataset.key_columns, 1),
                dataset.date_column: day.isoformat(),
                "sp500": True,
                "nasdaq_common": True,
            }
        ]
    )
    db = Mock()
    db.raw_sql.return_value = frame
    folder = collect(db, day, day, tmp_path, dataset=dataset)
    data = folder / dataset.filename
    manifest = json.loads((folder / "manifest.json").read_text())
    assert manifest["sha256"] == sha256(data.read_bytes()).hexdigest()
    pd.testing.assert_frame_equal(pd.read_parquet(data), frame)
    for bad in [
        frame.iloc[:0],
        pd.concat([frame, frame]),
        frame.assign(permno=None),
        frame.assign(sp500=False),
        frame.assign(**{dataset.date_column: "2020-01-03"}),
    ]:
        db.raw_sql.return_value = bad
        with pytest.raises(ValueError):
            collect(db, day, day, tmp_path, dataset=dataset)
    assert list(tmp_path.iterdir()) == [folder]


def test_resume_verifies_table_before_skip(tmp_path):
    pytest.importorskip("psycopg2")
    from quantdb.data.ingestion.wrds.table_export import TableCollector

    db = Mock()
    connection = db.connection.connection.driver_connection
    connection.autocommit = True
    folder = tmp_path / "quotes"
    folder.mkdir()
    collector = TableCollector("optionm_all", tmp_path, ("quotes",))
    data = folder / "data.parquet"
    pd.DataFrame({"value": [1]}).to_parquet(data)
    with pytest.raises(ValueError, match="Incomplete"):
        collector.collect(db)
    manifest = dict(
        source_schema="optionm_all",
        source_table="quotes",
        rows=1,
        sha256=sha256(data.read_bytes()).hexdigest(),
    )
    path = folder / "manifest.json"
    path.write_text(json.dumps(manifest))
    collector.collect(db)
    for key in manifest:
        path.write_text(json.dumps({**manifest, key: "changed"}))
        with pytest.raises(ValueError, match="integrity"):
            collector.collect(db)
    path.write_text(json.dumps(manifest))
    data.write_bytes(b"damaged")
    with pytest.raises(ValueError, match="integrity"):
        collector.collect(db)
    connection.cursor.assert_not_called()
    assert connection.autocommit is True


def test_legacy_mount_preserves_processed_paths(tmp_path, monkeypatch):
    from pathlib import Path

    original = tmp_path / "data/dataguide"
    raw = tmp_path / "data/raw/dataguide"
    raw.mkdir(parents=True)
    resolve = Path.resolve

    def resolve_mount(path, *args, **kwargs):
        if path.is_relative_to(original):
            path = raw / path.relative_to(original)
        return resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve_mount)
    expected = tmp_path / "data/processed/prices/dataguide/datasets/test_adjusted_close.csv"
    expected.parent.mkdir(parents=True)
    expected.write_text("day,close")
    assert local_path(tmp_path, "data/dataguide/datasets/test_adjusted_close.csv") == expected


@pytest.mark.parametrize(
    ("command", "args", "destination"),
    [
        ("wrds", ["--start", "2020-01-01", "--end", "2020-01-02"], "fundamentals_quarterly"),
        ("optionmetrics", [], "optionmetrics/optionm_all"),
        ("wrds-reference", ["crsp"], "crsp"),
    ],
)
@pytest.mark.parametrize("custom", [True, False])
def test_wrds_project_root(tmp_path, monkeypatch, command, args, destination, custom):
    import sys
    from unittest.mock import MagicMock

    from quantdb.cli.main import main
    from quantdb.pipelines import wrds

    monkeypatch.chdir(tmp_path)
    root = tmp_path / "workspace"
    credentials = Mock(return_value=("fixture", "fixture"))
    monkeypatch.setattr(wrds, "load_credentials", credentials)
    monkeypatch.setattr(wrds, "create_connection", MagicMock())
    collector = Mock()
    if command == "wrds":
        monkeypatch.setattr(wrds, "collect", collector)
    elif command == "optionmetrics":
        pytest.importorskip("psycopg2")
        monkeypatch.setattr(
            "quantdb.data.ingestion.wrds.optionmetrics.create_optionmetrics_collector", collector
        )
    else:
        monkeypatch.setattr(wrds, "create_reference_collector", collector)
    argv = ["quant-research", command, "--project-root", str(root), *args]
    if custom:
        argv += ["--output", "sample"]
    monkeypatch.setattr(sys, "argv", argv)
    main()
    credentials.assert_called_once_with(root / ".env")
    assert collector.call_args.args[-1] == (
        root / "sample" if custom else root / "data/raw/wrds" / destination
    )


@pytest.mark.parametrize("bad", ["string", "null", "outside", "column", "blank", "mixed_dates"])
def test_wrds_invalid_observations_never_published(tmp_path, bad):
    dataset = create_dataset("prices_daily")
    day = date(2020, 1, 2)
    frame = pd.DataFrame(
        {
            "permno": [1, 2],
            "trade_date": [day.isoformat(), day.isoformat()],
            "sp500": [True, False],
            "nasdaq_common": [False, True],
        }
    )
    if bad == "string":
        frame["sp500"] = ["False", "False"]
    elif bad == "null":
        frame["sp500"] = [True, None]
    elif bad == "outside":
        frame["nasdaq_common"] = [True, False]
    elif bad == "column":
        frame = frame.drop(columns="sp500")
    elif bad == "blank":
        frame["permno"] = ["1", " "]
    else:
        frame["trade_date"] = [day, day.isoformat()]
        frame["permno"] = [1, 1]
    db = Mock()
    db.raw_sql.return_value = frame
    with pytest.raises(ValueError):
        collect(db, day, day, tmp_path, dataset=dataset)
    assert not list(tmp_path.iterdir())


def test_wrds_preserves_valid_memberships_and_native_dates(tmp_path):
    dataset = create_dataset("prices_daily")
    day = date(2020, 1, 2)
    frame = pd.DataFrame(
        {
            "permno": [1, 2],
            "trade_date": [day, day],
            "sp500": pd.array([True, False], dtype="boolean"),
            "nasdaq_common": [False, True],
        }
    )
    original = frame.copy(deep=True)
    db = Mock()
    db.raw_sql.return_value = frame
    path = collect(db, day, day, tmp_path, dataset=dataset)
    pd.testing.assert_frame_equal(frame, original)
    pd.testing.assert_frame_equal(pd.read_parquet(path / dataset.filename), original)
