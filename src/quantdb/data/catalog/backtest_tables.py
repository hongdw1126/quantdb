"""전략이 요구하는 조건과 등록된 표준 표 묶음을 맞춰 본다."""

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

from quantdb.data.api.tables import ResearchTables, load_tables
from quantdb.data.catalog.availability import normalize

REGISTRY = Path("registry/backtest_tables/index.yaml")
HEADER = """# 백테스트에 바로 쓸 수 있는 표준 표 묶음. data prepare 명령이 갱신한다.
# 시장, 종목과 원본 항목은 spec의 자료 설명서에 적는다.
"""


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_min_length=1)


class SafeAsset(Record):
    code: str
    name: str


class Profile(Record):
    """자료가 담은 시장, 투자 대상과 대체 자산. 변환할 때 표와 함께 저장한다."""

    id: str = Field(pattern=r"^[a-z0-9_]+$")
    market: str
    asset_class: str
    universe: list[str] = Field(min_length=1)
    safe_asset: SafeAsset | None = None
    params: dict[str, dict] = Field(default_factory=dict)
    notes: str | None = None


@dataclass(frozen=True)
class TableSet:
    path: str
    profile: Profile
    data: ResearchTables


@dataclass(frozen=True)
class Needs:
    """전략 조건에서 읽은 자료 요구. None은 원문에서 확인하지 못한 항목이다."""

    tables: frozenset[str]
    market: str | None = None
    asset_class: str | None = None
    count: int | None = None
    safe_asset: str | None = None


@dataclass(frozen=True)
class Review:
    """blockers가 있으면 쓸 수 없다. differences는 계산은 되지만 원문과 다른 조건이다."""

    source: TableSet
    blockers: list[str] = field(default_factory=list)
    differences: list[str] = field(default_factory=list)


def _entries(root: Path) -> list[dict]:
    path = root / REGISTRY
    return (
        yaml.safe_load(path.read_text(encoding="utf-8"))["backtest_tables"] if path.exists() else []
    )


def register(root: Path, name: str, folder: Path, spec: Path) -> None:
    """자료 이름이 가리키는 폴더를 새 판본으로 바꾼다. 다른 항목은 그대로 둔다."""
    row = {
        "id": name,
        "path": folder.relative_to(root).as_posix(),
        "spec": spec.resolve().relative_to(root).as_posix(),
    }
    rows = _entries(root)
    known = [item["id"] for item in rows]
    if name in known:
        rows[known.index(name)] = row
    else:
        rows.append(row)
    path = root / REGISTRY
    path.parent.mkdir(parents=True, exist_ok=True)
    text = yaml.safe_dump({"backtest_tables": rows}, allow_unicode=True, sort_keys=False)
    path.write_text(HEADER + text, encoding="utf-8", newline="\n")


def load_table_sets(root: Path, only: str | None = None) -> list[TableSet]:
    rows = _entries(root)
    if len({row["id"] for row in rows}) != len(rows):
        raise ValueError("Duplicate backtest table set")
    sets = []
    for row in rows:
        if only is not None and row["id"] != only:
            continue
        data = load_tables(root / row["path"])
        profile = Profile.model_validate(data.manifest.get("profile"))
        if profile.id != row["id"]:
            raise ValueError(f"Registry and table folder disagree: {row['id']}")
        sets.append(TableSet(row["path"], profile, data))
    return sets


def review(source: TableSet, needs: Needs) -> Review:
    profile = source.profile
    differences = []
    name = profile.safe_asset.name if profile.safe_asset else None
    for label, wanted, held in [
        ("자산", needs.asset_class, profile.asset_class),
        ("위험 회피 자산", needs.safe_asset, name),
    ]:
        if wanted and (held is None or normalize(wanted) != normalize(held)):
            differences.append(f"{label}: 원문 {wanted}, 자료 {held or '없음'}")
    if needs.count and needs.count != len(profile.universe):
        differences.append(f"종목 수: 원문 {needs.count}개, 자료 {len(profile.universe)}개")
    blockers = [f"표 없음: {name}" for name in sorted(needs.tables - set(source.data.tables))]
    if needs.market and normalize(needs.market) != normalize(profile.market):
        blockers.append(f"시장: 원문 {needs.market}, 자료 {profile.market}")
    return Review(source, blockers, differences)


def choose(
    root: Path, needs: Needs, chosen: str | None = None
) -> tuple[Review | None, list[Review]]:
    """원문이 명시한 조건과 어긋나지 않는 묶음이 하나일 때만 고른다. 없으면 수집해야 한다.

    chosen은 사용자가 대체 자료를 직접 정하는 경우다. 다른 조건은 differences로 돌려준다.
    """
    sets = load_table_sets(root, chosen)
    if chosen is not None and not sets:
        raise ValueError(f"Unknown backtest table set: {chosen}")
    reviews = [review(row, needs) for row in sets]
    if chosen is not None:
        if reviews[0].blockers:
            raise ValueError(f"Cannot use {chosen}: {'; '.join(reviews[0].blockers)}")
        return reviews[0], reviews
    fitting = [r for r in reviews if not r.blockers and not r.differences]
    return (fitting[0] if len(fitting) == 1 else None), reviews


def coverage(data: ResearchTables, tables: Sequence[str]) -> tuple[date, date]:
    """필요한 표를 모두 볼 수 있는 첫날과 가격의 마지막 날."""
    zone = data.market["timezone"]
    starts = []
    for name in tables:
        frame, kind = data.tables[name], data.kinds[name]
        if kind == "sessions":
            starts.append(frame.index[0].date())
        elif kind == "snapshots":
            starts.append(frame["date"].iloc[0].date())
        else:
            starts.append(frame["available_at"].min().tz_convert(zone).date())
    return max(starts), data.tables["close"].index[-1].date()
