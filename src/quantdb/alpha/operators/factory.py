"""단위가 다른 팩터를 비교할 수 있게 바꾸는 방식을 이름으로 고른다."""

from typing import Protocol

import pandas as pd
from pydantic.dataclasses import dataclass

from quantdb.core.factory import PART, build


class Normalizer(Protocol):
    def transform(self, raw: pd.DataFrame) -> pd.DataFrame:
        """같은 날짜의 유효 종목(행)과 팩터(열)를 받아 열마다 변환한다."""
        ...


@dataclass(frozen=True, config=PART)
class Rank:
    def transform(self, raw: pd.DataFrame) -> pd.DataFrame:
        """오름차순 백분위 순위. 동점은 평균 순위다."""
        return raw.rank(pct=True, method="average")


@dataclass(frozen=True, config=PART)
class ZScore:
    def transform(self, raw: pd.DataFrame) -> pd.DataFrame:
        """횡단면 평균을 빼고 표본 표준편차로 나눈다. 이상치는 조정하지 않는다."""
        spread = raw.std(ddof=1)
        if not (spread > 0).all():
            raise ValueError("Z-score requires variation in every factor")
        return (raw - raw.mean()) / spread


NORMALIZERS = {"rank": Rank, "zscore": ZScore}


def create_normalizer(name: str, params: dict | None = None) -> Normalizer:
    return build("normalizer", NORMALIZERS, name, params)
