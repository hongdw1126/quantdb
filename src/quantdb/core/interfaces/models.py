"""연구 단계가 공유하는 타입과 설정."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol

import pandas as pd

from quantdb.core.config.settings import Settings


class Quality(StrEnum):
    A = "A"
    B = "B"
    C = "C"


def utc(value: datetime) -> pd.Timestamp:
    ts = pd.Timestamp(value)
    if ts.tzinfo is None:
        raise ValueError("Timezone-aware timestamp required")
    return ts.tz_convert("UTC")


@dataclass(frozen=True)
class SecurityIdentity:
    entity_id: str
    security_id: str
    listing_id: str
    asset_class: str
    currency: str
    exchange: str


@dataclass(frozen=True)
class AsOfQuery:
    decision_at: datetime
    recorded_as_of: datetime
    dataset_release_id: str
    allowed_quality: tuple[Quality, ...] = (Quality.A,)


@dataclass(frozen=True)
class DatasetRelease:
    release_id: str
    source: str
    synthetic: bool
    sha256: dict[str, str]


@dataclass(frozen=True)
class SignalFrame:
    """판단 시각과 상장 ID별 원본 및 변환 점수."""

    frame: pd.DataFrame
    dataset_release_id: str


@dataclass(frozen=True)
class PortfolioTarget:
    """판단 시각과 상장 ID별 롱온리 목표 비중."""

    frame: pd.DataFrame
    currency: str
    dataset_release_id: str


@dataclass(frozen=True)
class BacktestRequest:
    prices: pd.DataFrame
    targets: PortfolioTarget
    settings: Settings
    prices_release_id: str


@dataclass(frozen=True)
class BacktestResult:
    nav: pd.DataFrame
    weights: pd.DataFrame
    trades: pd.DataFrame
    metrics: dict[str, float | None]
    dataset_release_id: str


class DataAccess(Protocol):
    def facts_as_of(self, query: AsOfQuery) -> pd.DataFrame: ...


class ResearchDataset(DataAccess, Protocol):
    @property
    def prices(self) -> pd.DataFrame: ...
    @property
    def identities(self) -> tuple[SecurityIdentity, ...]: ...
    @property
    def release_id(self) -> str: ...


class Strategy(Protocol):
    def targets(self, signals: SignalFrame, settings: Settings) -> PortfolioTarget: ...


class BacktestEngine(Protocol):
    """벡터화 엔진과 후속 이벤트 기반 엔진의 공통 계약."""

    def run(self, request: BacktestRequest) -> BacktestResult: ...
