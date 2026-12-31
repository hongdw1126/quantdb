"""종가 판단 이후 첫 시가에 목표를 배정하며 다음 세션이 없으면 체결하지 않는다."""


def schedule_orders(frame, opens):
    schedule = {}
    for decision, group in frame.groupby("decision_at", sort=True):
        position = opens.index.searchsorted(decision, side="right")
        if position == len(opens):
            continue  # 마지막 신호 이후에는 체결 가능한 세션이 없다.
        execution = opens.index[position]
        if execution in schedule:
            raise ValueError("Multiple decisions scheduled for same execution")
        weights = group.set_index("listing_id").weight.reindex(opens.columns, fill_value=0)
        schedule[execution] = (decision, weights / weights.sum())
    return schedule
