"""데모용 가치·모멘텀·규모 원특성을 시점별로 계산한다."""

from collections.abc import Iterator

import pandas as pd

from quantdb.alpha.factors.momentum import price_momentum
from quantdb.core import AsOfQuery, ResearchDataset, Settings


def characteristics(
    data: ResearchDataset, settings: Settings
) -> Iterator[tuple[pd.Timestamp, pd.DataFrame]]:
    """종가 시각과 상장 ID별 B/P, L세션 가격수익률, 원화 시가총액을 반환한다.

    공개된 주당 장부가와 양의 주식 수를 사용하며 결측을 유지한다.
    """
    close = data.prices.pivot(index="close_at", columns="listing_id", values="close")
    momentum = price_momentum(close, settings.momentum_lookback)
    identity = {item.listing_id: item.security_id for item in data.identities}
    for at, row in close.iterrows():
        facts = data.facts_as_of(AsOfQuery(at, at, settings.dataset_release_id))
        shares = facts.loc[
            facts.field.eq("shares_outstanding")
            & facts.statement_basis.eq("security")
            & facts.unit.eq("shares")
        ]
        shares = shares.sort_values("period_end").drop_duplicates("security_id", keep="last")
        shares_by_listing = pd.Series(identity).map(shares.set_index("security_id").value)
        market_cap = row * shares_by_listing.where(shares_by_listing.gt(0))
        facts = facts.loc[
            facts.field.eq("book_value_per_share")
            & facts.statement_basis.eq("consolidated")
            & facts.unit.eq("KRW/share")
        ]
        facts = facts.sort_values("period_end").drop_duplicates("security_id", keep="last")
        bps = facts.set_index("security_id").value
        raw = pd.DataFrame(
            {
                "value": pd.Series(
                    {
                        key: bps.get(identity[key], float("nan")) / price
                        for key, price in row.items()
                    }
                ),
                "momentum": momentum.loc[at],
                "size": market_cap,
            }
        )
        yield at, raw
