"""저장한 원본 파일을 표준 표로 읽는 방식을 이름으로 고른다."""

from pathlib import Path
from typing import ClassVar, Protocol

import pandas as pd
from pydantic import Field
from pydantic.dataclasses import dataclass

from quantdb.core.factory import PART, build
from quantdb.data.ingestion.dataguide.workbook import read_holdings, read_series
from quantdb.data.ingestion.oecd import read_revisions
from quantdb.data.preprocessing.vintages import assume_available


class Reader(Protocol):
    kind: ClassVar[str]

    def read(self, path: Path, timezone: str) -> pd.DataFrame:
        """kind(sessions, snapshots, vintages)에 맞는 모양의 표를 반환한다."""
        ...


@dataclass(frozen=True, config=PART)
class DataGuideSeries:
    """DataGuide 시계열 시트의 아이템 하나. percent면 100으로 나눈다."""

    kind: ClassVar = "sessions"
    sheet: str
    item: str
    percent: bool = False
    rename: dict[str, str] = Field(default_factory=dict)

    def read(self, path: Path, timezone: str) -> pd.DataFrame:
        frame = read_series(path, self.sheet, self.item)
        if missing := sorted(set(self.rename) - set(frame)):
            raise ValueError(f"No code to rename: {missing}")
        return (frame / 100 if self.percent else frame).rename(columns=self.rename)


@dataclass(frozen=True, config=PART)
class DataGuideHoldings:
    """ETF 구성종목. 현금·예금과 비주식은 비중 0의 CASH로 바꿔 명단의 날짜만 남긴다."""

    kind: ClassVar = "snapshots"

    def read(self, path: Path, timezone: str) -> pd.DataFrame:
        raw = read_holdings(path)
        cash = raw.name.str.contains("현금|예금")
        stock = raw.member.str.fullmatch(r"A[0-9A-Z]{6}") & ~cash
        frame = pd.DataFrame(
            {
                "date": raw.date,
                "id": raw.id.astype("category"),
                "member": raw.member.str[1:].where(stock, "CASH").astype("category"),
                "weight": raw.weight.fillna(0).where(stock, 0.0),
            }
        )
        return frame.sort_values("date", kind="stable", ignore_index=True)


@dataclass(frozen=True, config=PART)
class OecdRevisions:
    """OECD 개정 이력. 원본에 발표일이 없어 발표월의 available_day 0시부터 이용 가능하다고 둔다."""

    kind: ClassVar = "vintages"
    area: str
    available_day: int = Field(ge=1, le=28)

    def read(self, path: Path, timezone: str) -> pd.DataFrame:
        frame = read_revisions(path, self.area)
        frame["available_at"] = assume_available(frame.edition, self.available_day, timezone)
        return frame.astype({"edition": str, "month": str})


@dataclass(frozen=True, config=PART)
class LongTable:
    """날짜, 종목, 값이 한 줄에 하나씩 있는 CSV·Parquet. WRDS 등 표 형식 자료에 쓴다."""

    kind: ClassVar = "sessions"
    date: str
    id: str
    value: str

    def read(self, path: Path, timezone: str) -> pd.DataFrame:
        columns = [self.date, self.id, self.value]
        if path.suffix == ".parquet":
            raw = pd.read_parquet(path, columns=columns)
        else:
            raw = pd.read_csv(path, usecols=columns, dtype={self.id: "string"})
        raw = raw.assign(
            **{
                self.date: pd.to_datetime(raw[self.date]).dt.normalize(),
                self.id: raw[self.id].astype(str),
            }
        )
        if raw[[self.date, self.id]].isna().any().any() or raw.duplicated(columns[:2]).any():
            raise ValueError(f"Missing or duplicate date and id in {path.name}")
        wide = raw.pivot(index=self.date, columns=self.id, values=self.value).astype(float)
        return wide.sort_index().rename_axis(index="date", columns=None)


READERS = {
    "dataguide_series": DataGuideSeries,
    "dataguide_holdings": DataGuideHoldings,
    "oecd_revisions": OecdRevisions,
    "long_table": LongTable,
}


def create_reader(name: str, params: dict | None = None) -> Reader:
    return build("reader", READERS, name, params)
