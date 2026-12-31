"""거래 달력에서 리밸런싱 체결일을 정한다."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date


def monthly_sessions(sessions: Sequence[date], day: int) -> list[date]:
    """매월 지정일 이상인 첫 거래일을 반환한다. 해당하는 거래일이 없는 달은 건너뛴다."""
    if not 1 <= day <= 31:
        raise ValueError("Day must be between 1 and 31")
    first = {}
    for session in sorted(sessions):
        if session.day >= day:
            first.setdefault((session.year, session.month), session)
    return list(first.values())


@dataclass(frozen=True)
class Monthly:
    """매월 day일 이상인 첫 거래일에 체결한다."""

    day: int

    def sessions(self, sessions: Sequence[date]) -> list[date]:
        return monthly_sessions(sessions, self.day)
