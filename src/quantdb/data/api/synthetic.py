"""결정적 합성 데이터와 시점 조회."""

from dataclasses import dataclass

import pandas as pd

from quantdb.core import AsOfQuery, SecurityIdentity
from quantdb.data.preprocessing.pit import facts_as_of


@dataclass(frozen=True)
class SyntheticDataset:
    identities: tuple[SecurityIdentity, ...]
    prices: pd.DataFrame
    facts: pd.DataFrame
    release_id: str = "synthetic-v2"

    def facts_as_of(self, query: AsOfQuery) -> pd.DataFrame:
        if query.dataset_release_id != self.release_id:
            raise ValueError("Unknown dataset release")
        return facts_as_of(self.facts, query)


def synthetic_dataset() -> SyntheticDataset:
    """기업행사가 없는 가상 종목 세 개의 평일 가격을 생성한다."""
    identities = tuple(
        SecurityIdentity(f"E{i}", f"S{i}", f"L{i}", "equity", "KRW", "SYNTH") for i in range(1, 4)
    )
    rows = []
    for day, date in enumerate(pd.bdate_range("2024-01-02", periods=12, tz="UTC")):
        for i in range(1, 4):
            opening = 100 + 10 * i + day * (i - 2) + (day % 3) * 0.4
            rows.append(
                dict(
                    listing_id=f"L{i}",
                    security_id=f"S{i}",
                    open_at=date,
                    close_at=date.replace(hour=6, minute=30),
                    open=opening,
                    close=opening * (1 + (i - 2) * 0.003 + (day % 2) * 0.001),
                )
            )
    facts = []
    for i in range(1, 4):
        facts.append(
            dict(
                security_id=f"S{i}",
                field="book_value_per_share",
                value=30.0 * i,
                unit="KRW/share",
                period_end=pd.Timestamp("2023-09-30", tz="UTC"),
                available_at=pd.Timestamp("2023-11-15", tz="UTC"),
                recorded_at=pd.Timestamp("2023-11-16", tz="UTC"),
                source_revision=1,
                statement_basis="consolidated",
                quality="A",
                source_document=f"synthetic-original-{i}",
            )
        )
    correction = dict(
        facts[0],
        value=150.0,
        source_revision=2,
        available_at=pd.Timestamp("2024-01-10T03:00Z"),
        recorded_at=pd.Timestamp("2024-01-11T03:00Z"),
        source_document="synthetic-correction-1",
    )
    facts.extend(
        dict(
            facts[i - 1],
            field="shares_outstanding",
            unit="shares",
            statement_basis="security",
            value=1_000_000 * i,
            source_document=f"synthetic-shares-{i}",
        )
        for i in range(1, 4)
    )
    return SyntheticDataset(identities, pd.DataFrame(rows), pd.DataFrame(facts + [correction]))
