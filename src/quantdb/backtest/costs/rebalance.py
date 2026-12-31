"""거래 전 순자산과 종목별 보유액, 목표 비중, 편도 비용률로 비용 차감액과 거래대금을 구한다."""


def rebalance_cost(before, holdings, weights, side_rate):
    # 비용 차감 후 순자산과 거래대금에 부과한 비용을 일치시킨다.
    low, high = 0.0, before
    for _ in range(80):
        after = (low + high) / 2
        residual = after + side_rate * (after * weights - holdings).abs().sum() - before
        if residual > 0:
            high = after
        else:
            low = after
    after = (low + high) / 2
    delta = after * weights - holdings
    cost = float(delta.abs().sum() * side_rate)
    return after, delta, cost
