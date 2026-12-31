"""전략 설정 검증과 비용 단위 변환."""

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    dataset_release_id: str = Field(default="synthetic-v2", min_length=1)
    output_dir: str = "artifacts/runs/synthetic_demo"
    top_n: int = Field(default=2, ge=1, le=3)
    momentum_lookback: int = Field(default=2, ge=1, le=5)
    size_weight: float = Field(default=0.0, ge=0, le=1)
    value_weight: float = Field(default=0.5, ge=0, le=1)
    cost_bps: float = Field(default=25.0, ge=0, le=1000)
    cost_basis: Literal["per_side", "round_trip"] = "per_side"
    initial_nav: float = Field(default=100.0, gt=0)
    annualization: int = Field(default=252, ge=1)

    @property
    def side_rate(self) -> float:
        return self.cost_bps / 10000 / (2 if self.cost_basis == "round_trip" else 1)


def load_settings(path: Path) -> Settings:
    """알 수 없는 설정 키와 잘못된 값은 오류로 처리한다."""
    return Settings.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
