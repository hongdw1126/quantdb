"""백테스트용 표준 표를 저장하고 읽으며 판단 시점 이후의 관측치를 잘라낸다.

sessions: 날짜 인덱스와 종목 열. snapshots: date 열이 있는 세로형 표.
vintages: available_at 열이 있는 판본별 표.
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from hashlib import file_digest
from pathlib import Path

import pandas as pd

from quantdb.core.interfaces.view import MarketView

KINDS = ("sessions", "snapshots", "vintages")
# 체결가와 비교지수는 신호 부품에 전달하지 않는다.
EXECUTION_ONLY = ("open", "benchmark")


def _digest(path: Path) -> str:
    with path.open("rb") as source:
        return file_digest(source, "sha256").hexdigest()


@dataclass(frozen=True)
class ResearchTables:
    tables: Mapping[str, pd.DataFrame]
    kinds: Mapping[str, str]
    market: Mapping[str, str]
    manifest: Mapping

    def session_time(self, days, event: str) -> pd.Series:
        """거래일의 open 또는 close 시각을 UTC로 바꾼다."""
        text = pd.Series(list(days), dtype=object).astype(str) + " " + self.market[event]
        return pd.to_datetime(text).dt.tz_localize(self.market["timezone"]).dt.tz_convert("UTC")

    def view(self, signal_dates: tuple[date, ...], entry: date) -> MarketView:
        """시장 자료는 신호일까지, 판본 자료는 체결일 개장 시각까지 공개된 것만 남긴다."""
        at = pd.Timestamp(signal_dates[-1])
        opening = self.session_time([entry], "open").iloc[0]
        visible = {}
        for name, frame in self.tables.items():
            if name in EXECUTION_ONLY:
                continue
            if self.kinds[name] == "sessions":
                visible[name] = frame.loc[:at]
            elif self.kinds[name] == "snapshots":
                # 저장할 때 date 순서로 정렬한다.
                visible[name] = frame.iloc[: frame["date"].searchsorted(at, side="right")]
            else:
                visible[name] = frame.loc[frame.available_at <= opening]
        return MarketView(signal_dates, visible, entry)


def _check(name: str, kind: str, frame: pd.DataFrame) -> None:
    if kind not in KINDS:
        raise ValueError(f"Unknown table kind: {kind}")
    if kind == "sessions":
        index = frame.index
        valid = isinstance(index, pd.DatetimeIndex) and index.is_unique
        valid = valid and index.is_monotonic_increasing and frame.columns.is_unique
    elif kind == "snapshots":
        valid = "date" in frame and frame["date"].is_monotonic_increasing
    else:
        valid = "available_at" in frame and isinstance(frame.available_at.dtype, pd.DatetimeTZDtype)
        valid = valid and frame.available_at.notna().all()
    if not valid:
        raise ValueError(f"Invalid {kind} table: {name}")


def save_tables(
    folder: Path,
    tables: Mapping[str, tuple[str, pd.DataFrame]],
    market: Mapping[str, str],
    sources: Mapping[str, str],
    profile: Mapping | None = None,
) -> Path:
    """표와 원본 지문을 새 폴더에 저장한다. 기존 판본은 덮어쓰지 않는다."""
    for name, (kind, frame) in tables.items():
        _check(name, kind, frame)
    if not {"open", "close"} <= set(tables):
        raise ValueError("open and close tables are required")
    folder.mkdir(parents=True, exist_ok=False)
    entries = {}
    for name, (kind, frame) in tables.items():
        path = folder / f"{name}.parquet"
        frame.to_parquet(path)
        entries[name] = {"kind": kind, "sha256": _digest(path)}
    manifest = {"market": dict(market), "tables": entries, "sources": dict(sources)}
    if profile is not None:
        manifest["profile"] = dict(profile)
    (folder / "manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return folder


def load_tables(folder: Path) -> ResearchTables:
    path = folder / "manifest.json"
    if not path.is_file():
        raise ValueError(f"Missing backtest tables: {folder}")
    manifest = json.loads(path.read_text(encoding="utf-8"))
    tables, kinds = {}, {}
    for name, entry in manifest["tables"].items():
        source = folder / f"{name}.parquet"
        if _digest(source) != entry["sha256"]:
            raise ValueError(f"Changed backtest table: {name}")
        tables[name] = pd.read_parquet(source)
        kinds[name] = entry["kind"]
        _check(name, entry["kind"], tables[name])
    return ResearchTables(tables, kinds, manifest["market"], manifest)
