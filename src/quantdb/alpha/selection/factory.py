"""점수로 종목을 고르는 방식을 이름으로 고른다."""

from typing import Protocol

import pandas as pd
from pydantic import Field
from pydantic.dataclasses import dataclass

from quantdb.alpha.selection.top import select_top
from quantdb.core.factory import PART, build


class Selection(Protocol):
    def select(self, scores: pd.Series) -> tuple[list[str], int]:
        """선정 종목과 원래 채워야 할 자리 수를 반환한다."""
        ...


def _top(scores: pd.Series, count: int) -> list[str]:
    frame = pd.DataFrame({"listing_id": scores.index, "score": scores.to_numpy()})
    return select_top(frame, count).listing_id.tolist()


@dataclass(frozen=True, config=PART)
class TopN:
    count: int = Field(gt=0)

    def select(self, scores: pd.Series) -> tuple[list[str], int]:
        return _top(scores, min(self.count, len(scores))), self.count


@dataclass(frozen=True, config=PART)
class TopFraction:
    """유효 종목의 상위 비율. 소수점은 버리되 최소 한 종목을 고른다."""

    fraction: float = Field(gt=0, le=1)

    def select(self, scores: pd.Series) -> tuple[list[str], int]:
        # 0.29 * 100처럼 이진 소수 오차로 한 종목이 빠지는 일을 막는다.
        count = min(len(scores), max(1, int(len(scores) * self.fraction + 1e-9)))
        return _top(scores, count), max(count, 1)


SELECTIONS = {"top_n": TopN, "top_fraction": TopFraction}


def create_selection(name: str, params: dict | None = None) -> Selection:
    return build("selection", SELECTIONS, name, params)
