"""WRDS에서 분기 재무제표와 일별 가격을 조회하고 수집본별로 Parquet에 저장한다."""

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import pandas as pd

from quantdb.data.ingestion.wrds import compustat, crsp
from quantdb.data.ingestion.wrds.compustat import QUARTERLY_FUNDAMENTALS_SQL
from quantdb.data.ingestion.wrds.crsp import DAILY_PRICES_SQL
from quantdb.data.ingestion.wrds.links import OPTIONMETRICS_CRSP_SCHEMA


def create_reference_collector(db, dataset: str, root: Path):
    """데이터셋 이름으로 WRDS 원본 테이블 수집기를 만든다."""
    from quantdb.data.ingestion.wrds.table_export import create_table_collector

    sources = {
        "optionmetrics_crsp": (OPTIONMETRICS_CRSP_SCHEMA, ()),
        "crsp": (crsp.RAW_SCHEMA, crsp.RAW_TABLES),
        "compustat": (compustat.RAW_SCHEMA, compustat.RAW_TABLES),
    }
    if dataset not in sources:
        raise ValueError(f"Unknown WRDS reference: {dataset}")
    schema, tables = sources[dataset]
    return create_table_collector(db, schema, root, tables)


@dataclass(frozen=True)
class Dataset:
    name: str
    sql: str
    key_columns: tuple[str, ...]
    date_column: str
    universe_columns: tuple[str, ...]
    filename: str = "fundamentals.parquet"


def create_dataset(name: str = "fundamentals_quarterly") -> Dataset:
    """데이터셋 이름에 해당하는 조회 SQL과 검증 규칙을 구성한다."""
    if name == "fundamentals_quarterly":
        return Dataset(
            name=name,
            sql=QUARTERLY_FUNDAMENTALS_SQL,
            key_columns=("gvkey", "permno", "datadate"),
            date_column="datadate",
            universe_columns=("sp500", "nasdaq_common"),
        )
    if name == "prices_daily":
        return Dataset(
            name=name,
            sql=DAILY_PRICES_SQL,
            key_columns=("permno", "trade_date"),
            date_column="trade_date",
            universe_columns=("sp500", "nasdaq_common"),
            filename="prices.parquet",
        )

    raise ValueError(f"Unknown WRDS dataset: {name}")


def collect(
    db,
    start: date,
    end: date,
    root: Path,
    *,
    dataset: Dataset | None = None,
) -> Path:
    """데이터를 조회하고 검증한 뒤 Parquet 수집본을 저장한다."""
    if start > end:
        raise ValueError("start exceeds end")

    dataset = dataset or create_dataset()
    query_parameters = {"start": start.isoformat(), "end": end.isoformat()}
    observations = db.raw_sql(dataset.sql, params=query_parameters)

    _validate_observations(observations, dataset, start, end)
    return _publish_snapshot(observations, dataset, query_parameters, root)


def _validate_observations(
    frame: pd.DataFrame,
    dataset: Dataset,
    start: date,
    end: date,
) -> None:
    if frame.empty:
        raise ValueError(f"No observations for {dataset.name}")

    required = {*dataset.key_columns, dataset.date_column, *dataset.universe_columns}
    missing = required.difference(frame.columns)
    if missing or not frame.columns.is_unique:
        raise ValueError(f"Invalid WRDS columns, missing: {sorted(missing)}")

    # SQL의 EXISTS 결과는 각 행에서 참·거짓 중 하나여야 한다.
    for column in dataset.universe_columns:
        flags = frame[column]
        if flags.isna().any() or pd.api.types.infer_dtype(flags) != "boolean":
            raise ValueError(f"Invalid membership flag: {column}")
        if not flags.any():
            raise ValueError(f"Missing observations for universe {column}")
    if dataset.universe_columns and not frame[list(dataset.universe_columns)].any(axis=1).all():
        raise ValueError("Observation outside requested universes")

    keys = frame[list(dataset.key_columns)].copy()
    if keys.isna().any().any():
        raise ValueError(f"Missing value in observation key {dataset.key_columns}")
    for column in keys.select_dtypes(include=["object", "string"]):
        if column != dataset.date_column and keys[column].astype("string").str.strip().eq("").any():
            raise ValueError(f"Blank observation key: {column}")

    # 날짜형과 ISO 문자열로 표현된 동일 관측일도 중복으로 처리한다.
    dates = pd.to_datetime(frame[dataset.date_column], format="ISO8601", errors="coerce")
    if not pd.api.types.is_datetime64_dtype(dates.dtype) or dates.isna().any():
        raise ValueError("Expected timezone-free WRDS observation dates")
    if not dates.between(pd.Timestamp(start), pd.Timestamp(end)).all():
        raise ValueError("Observation outside requested date range")
    if dataset.date_column in keys:
        keys[dataset.date_column] = dates.dt.normalize()
    if keys.duplicated().any():
        raise ValueError(f"Duplicate observation key {dataset.key_columns}")


def _publish_snapshot(
    frame: pd.DataFrame,
    dataset: Dataset,
    query_parameters: dict[str, str],
    root: Path,
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    destination = root / uuid4().hex

    with TemporaryDirectory(dir=root) as temp:
        staging_directory = Path(temp) / "snapshot"
        staging_directory.mkdir()

        parquet_path = staging_directory / dataset.filename
        frame.to_parquet(parquet_path, index=False)
        saved_frame = pd.read_parquet(parquet_path)
        pd.testing.assert_frame_equal(frame.reset_index(drop=True), saved_frame)

        manifest = {
            **query_parameters,
            "dataset": dataset.name,
            "sql": dataset.sql,
            "rows": len(frame),
            "collected_at": datetime.now(UTC).isoformat(),
            "sha256": hashlib.sha256(parquet_path.read_bytes()).hexdigest(),
        }
        manifest_path = staging_directory / "manifest.json"
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

        # 파일과 수집 기록을 모두 검증한 뒤 한 번에 공개한다.
        staging_directory.rename(destination)

    return destination
