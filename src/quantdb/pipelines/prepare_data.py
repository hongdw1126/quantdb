"""수집한 원본을 자료 설명서에 따라 백테스트용 표준 표로 바꾸고 목록에 등록한다."""

from pathlib import Path
from typing import Any

import pandas as pd
import yaml
from pydantic import BaseModel, ConfigDict, Field

from quantdb.data.api.tables import save_tables
from quantdb.data.catalog.backtest_tables import Profile, register
from quantdb.data.ingestion.factory import create_reader
from quantdb.experiments.tracking.hashes import digest

OUTPUT = Path("data/processed/backtest")
PRICES = ("open", "close")


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_min_length=1)


class SourceFile(Model):
    path: str
    # 적어 두면 원본이 바뀌었을 때 변환을 중단한다.
    sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


class Market(Model):
    timezone: str
    open: str
    close: str
    currency: str


class Part(Model):
    file: str
    reader: str
    params: dict[str, Any] = Field(default_factory=dict)


class DataSpec(Profile):
    """어느 파일의 무엇이 어떤 표가 되는지 적은 자료 설명서."""

    sessions: Market
    files: dict[str, SourceFile] = Field(min_length=1)
    tables: dict[str, list[Part]]


def load_spec(path: Path) -> DataSpec:
    return DataSpec.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def check_files(spec: DataSpec, root: Path) -> dict[str, tuple[Path, str]]:
    used = {part.file for parts in spec.tables.values() for part in parts}
    if used != set(spec.files):
        raise ValueError(f"Unknown or unused files: {sorted(used ^ set(spec.files))}")
    found = {}
    for name, source in spec.files.items():
        path = root / source.path
        if not path.is_file():
            raise ValueError(f"Missing source file {name}: {source.path}")
        actual = digest(path)
        if source.sha256 and actual != source.sha256:
            raise ValueError(f"Changed source file {name}: {source.path}")
        found[name] = path, actual
    return found


def build_table(
    name: str, parts: list[Part], files: dict, spec: DataSpec
) -> tuple[str, pd.DataFrame]:
    """여러 원본을 합칠 때는 첫 원본의 날짜에 나머지 열을 맞춘다."""
    readers = [create_reader(part.reader, part.params) for part in parts]
    kinds = {reader.kind for reader in readers}
    if len(kinds) != 1 or (len(readers) > 1 and kinds != {"sessions"}):
        raise ValueError(f"{name}: only session tables can be combined")
    timezone = spec.sessions.timezone
    frames = [
        reader.read(files[part.file][0], timezone)
        for reader, part in zip(readers, parts, strict=True)
    ]
    frame = frames[0]
    for other in frames[1:]:
        if shared := sorted(set(frame) & set(other)):
            raise ValueError(f"{name}: columns in more than one source: {shared}")
        frame = frame.join(other)
    if name in PRICES:
        assets = [*spec.universe, *([spec.safe_asset.code] if spec.safe_asset else [])]
        if missing := sorted(set(assets) - set(frame)):
            raise ValueError(f"{name}: no price for {missing}")
        # 0 이하 가격은 거래가 없던 날의 표시이므로 결측으로 둔다.
        frame = frame[assets].where(frame[assets] > 0)
    return kinds.pop(), frame


def check_prices(tables: dict[str, tuple[str, pd.DataFrame]]) -> None:
    opens, closes = tables["open"][1], tables["close"][1]
    if not opens.index.equals(closes.index):
        raise ValueError("Open and close must share the same dates")
    if empty := sorted(closes.columns[closes.isna().all()]):
        raise ValueError(f"No close prices at all: {empty}")


def inspect(name: str, kind: str, frame: pd.DataFrame, timezone: str) -> dict:
    """첫날과 마지막 날, 상장 이후 중간에 빠진 값을 센다. 채우지는 않는다."""
    if kind == "sessions":
        started = frame.notna().cummax()
        ended = frame.notna()[::-1].cummax()[::-1]
        gaps = (frame.isna() & started & ended).sum()
        first, last = frame.index[0].date(), frame.index[-1].date()
        detail = {str(k): int(v) for k, v in gaps[gaps > 0].items()}
        return {"table": name, "rows": len(frame), "columns": frame.shape[1]} | {
            "first": first,
            "last": last,
            "gaps": detail,
        }
    days = frame["date"] if kind == "snapshots" else frame["available_at"].dt.tz_convert(timezone)
    first, last = days.min().date(), days.max().date()
    return {"table": name, "rows": len(frame), "columns": frame.shape[1]} | {
        "first": first,
        "last": last,
        "gaps": {},
    }


def prepare(spec_path: Path, root: Path, version: str | None = None) -> tuple[Path, list[dict]]:
    """새 폴더에 저장하고 목록이 그 폴더를 가리키게 한다. 기존 판본은 남긴다."""
    root = root.resolve()
    spec = load_spec(root / spec_path)
    if not set(PRICES) <= set(spec.tables):
        raise ValueError("open and close tables are required")
    files = check_files(spec, root)
    tables = {name: build_table(name, parts, files, spec) for name, parts in spec.tables.items()}
    check_prices(tables)
    version = version or f"{tables['close'][1].index[-1]:%Y%m%d}"
    profile = Profile(**spec.model_dump(include=set(Profile.model_fields)))
    folder = save_tables(
        root / OUTPUT / spec.id / version,
        tables,
        spec.sessions.model_dump(),
        {spec.files[name].path: sha for name, (_, sha) in files.items()},
        profile.model_dump(),
    )
    register(root, spec.id, folder, root / spec_path)
    return folder, [
        inspect(name, kind, frame, spec.sessions.timezone) for name, (kind, frame) in tables.items()
    ]


def describe(rows: list[dict]) -> str:
    lines = []
    for row in rows:
        gaps = (
            f", 중간 결측 {sum(row['gaps'].values())}개 ({len(row['gaps'])}개 열)"
            if row["gaps"]
            else ""
        )
        size = f"{row['rows']:,}행 {row['columns']}열"
        lines.append(f"{row['table']:<10} {row['first']} ~ {row['last']}  {size}{gaps}")
    return "\n".join(lines)
