"""설정에 적힌 이름과 매개변수로 부품을 만든다."""

from collections.abc import Mapping
from typing import Any

from pydantic import ConfigDict

# 매개변수의 오타와 자료형 오류를 부품 생성 시점에 거부한다.
PART = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


def build(kind: str, parts: Mapping[str, type], name: str, params: Mapping[str, Any] | None = None):
    if name not in parts:
        raise ValueError(f"Unknown {kind}: {name!r}. Available: {', '.join(sorted(parts))}")
    return parts[name](**(params or {}))
