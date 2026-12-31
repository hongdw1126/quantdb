"""종목 선정과 비중 배분을 독립적으로 수행한다."""

import pandas as pd

from quantdb.alpha.selection.top import select_top
from quantdb.core import PortfolioTarget, Settings, SignalFrame
from quantdb.portfolio.weighting.equal import equal_weight


class TopEqualStrategy:
    def targets(self, signals: SignalFrame, settings: Settings) -> PortfolioTarget:
        rows = [
            equal_weight(select_top(group, settings.top_n))
            for _, group in signals.frame.groupby("decision_at", sort=True)
        ]
        if not rows:
            raise ValueError("No usable signals")
        frame = pd.concat(rows, ignore_index=True)[["decision_at", "listing_id", "weight"]]
        return PortfolioTarget(frame, "KRW", signals.dataset_release_id)
