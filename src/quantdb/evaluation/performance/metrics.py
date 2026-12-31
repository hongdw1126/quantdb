"""비용 차감 후 순자산 시계열을 평가한다."""

import numpy as np
import pandas as pd


def evaluate(nav: pd.DataFrame, annualization: int) -> dict[str, float | None]:
    """무위험 수익률 0과 표본 변동성을 사용해 연율화한다."""
    returns = nav.net_return
    volatility = returns.std(ddof=1) * np.sqrt(annualization)
    wealth = pd.concat([pd.Series([1.0]), (1 + returns).cumprod()], ignore_index=True)
    return {
        "total_return": float(wealth.iloc[-1] - 1),
        "annualized_return": float(wealth.iloc[-1] ** (annualization / len(returns)) - 1),
        "volatility": float(volatility),
        "sharpe": float(returns.mean() * annualization / volatility) if volatility > 0 else None,
        "max_drawdown": float((wealth / wealth.cummax() - 1).min()),
        "total_cost": float(nav.cost.sum()),
    }


def cagr(total_return: float, start, end) -> float:
    """실제 경과일을 365.2425로 나눈 연수로 복리 연수익률을 구한다."""
    years = (pd.Timestamp(end) - pd.Timestamp(start)).days / 365.2425
    if years <= 0:
        raise ValueError("End must follow start")
    return (1 + total_return) ** (1 / years) - 1
