"""로컬 카탈로그를 읽고 명시적으로 연결된 수치 열의 관측 범위를 검사한다."""

import re
from datetime import date
from hashlib import file_digest
from pathlib import Path

import numpy as np
import pandas as pd
import yaml
from pydantic import BaseModel, ConfigDict, Field

from quantdb.data.catalog.paths import local_path as local_path


class DataField(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_min_length=1)
    dataset: str
    name: str
    column: str
    date: str
    unit: str
    frequency: str
    provider: str
    aliases: list[str] = Field(default_factory=list)
    entity: str | None = None
    available_at: str | None = None


def digest(path: Path) -> str:
    with path.open("rb") as f:
        return file_digest(f, "sha256").hexdigest()


def normalize(name: str) -> str:
    return re.sub(r"[\s_-]+", " ", name.strip().casefold())


def load_catalog(root: Path):
    catalog = {}
    hashes = {}
    for name in ("datasets", "data_fields", "operators", "factors", "signals"):
        path = root / "registry" / name / "index.yaml"
        legacy = root / "registry" / f"{name}.yaml"
        if path.exists() and legacy.exists():
            raise ValueError(f"Ambiguous registry: {name}")
        if not path.exists():
            path = legacy
        raw = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
        hashes[name] = digest(path)
        if name == "data_fields":
            catalog["fields"] = [DataField.model_validate(row) for row in raw[name]]
            continue
        rows = {}
        for entry in raw[name]:
            key = entry["id"]
            if key in rows:
                raise ValueError(f"Duplicate {name} id: {key}")
            location = local_path(root, entry["path"])
            actual = digest(location) if location.is_file() else None
            rows[key] = {
                "id": key,
                "path": entry["path"],
                "status": entry["status"],
                "exists": location.exists(),
                "sha256": actual,
                "hash_matches": actual == entry["sha256"] if entry.get("sha256") else None,
                "notes": entry.get("notes"),
                "symbol": entry.get("symbol"),
                "aliases": entry.get("aliases", []),
            }
        catalog[name] = rows
    for field in catalog["fields"]:
        if field.dataset not in catalog["datasets"]:
            raise ValueError(f"Unknown dataset: {field.dataset}")
    catalog["registry_sha256"] = hashes
    return catalog


def create_reader(suffix: str):
    if suffix == ".csv":
        return lambda path, columns: pd.read_csv(
            path, usecols=columns, dtype="string", encoding="utf-8-sig"
        )
    if suffix == ".parquet":
        return lambda path, columns: pd.read_parquet(path, columns=columns)
    raise ValueError(f"Unsupported table format: {suffix}")


def parse_range(period: str | None):
    if not period or not re.fullmatch(r"\d{4}-\d\d-\d\d/\d{4}-\d\d-\d\d", period):
        return None
    try:
        start, end = map(date.fromisoformat, period.split("/"))
    except ValueError:
        return None
    return (start, end) if start <= end else None


def profile_field(root: Path, dataset: dict, field: DataField, period: str | None):
    """기간 내 수치 관측과 결측을 센다. 기간 경계는 양끝 포함이며 보간하지 않는다."""
    path = local_path(root, dataset["path"])
    cols = list(
        dict.fromkeys(c for c in (field.date, field.column, field.entity, field.available_at) if c)
    )
    frame = create_reader(path.suffix.lower())(path, cols)
    if digest(path) != dataset["sha256"]:
        raise ValueError("Input changed during inspection")
    dates = pd.to_datetime(frame[field.date], format="ISO8601", errors="coerce", utc=True)
    invalid_dates = int(dates.isna().sum())
    days = dates.dt.tz_localize(None).dt.normalize()
    bounds = parse_range(period)
    mask = days.notna()
    if bounds:
        mask &= days.between(*map(pd.Timestamp, bounds))
    df = frame.loc[mask]
    days = days.loc[mask]
    values = pd.to_numeric(df[field.column], errors="coerce").astype(float)
    valid = np.isfinite(values)
    keys = pd.DataFrame({"date": days})
    if field.entity:
        keys["entity"] = df[field.entity]
    observed = days[valid]
    by_date = valid.groupby(days).agg(["size", "sum"])
    stats = {
        "period_parsed": bool(bounds),
        "invalid_dates": invalid_dates,
        "rows": len(df),
        "valid_values": int(valid.sum()),
        "missing_or_invalid": int((~valid).sum()),
        "missing_fraction": float((~valid).mean()) if len(df) else None,
        "invalid_keys": int(keys.isna().any(axis=1).sum()),
        "duplicate_keys": int(keys.duplicated().sum()),
        "first": observed.min().date().isoformat() if len(observed) else None,
        "last": observed.max().date().isoformat() if len(observed) else None,
        "entities": int(df[field.entity].nunique()) if field.entity else None,
        "invalid_availability": None,
        "missing_months": None,
        "dates_with_missing_values": [
            {
                "date": day.date().isoformat(),
                "rows": int(row["size"]),
                "missing": int(row["size"] - row["sum"]),
                "loss_if_dropped": float(1 - row["sum"] / row["size"]),
            }
            for day, row in by_date[by_date["size"] != by_date["sum"]].iterrows()
        ],
    }
    if field.available_at:
        known = pd.to_datetime(df[field.available_at], format="ISO8601", errors="coerce", utc=True)
        stats["invalid_availability"] = int(known.isna().sum())
    if bounds and normalize(field.frequency) in ("daily", "monthly", "monthly close"):
        months = pd.period_range(*bounds, freq="M")
        stats["missing_months"] = [str(m) for m in months.difference(observed.dt.to_period("M"))]
    return stats
