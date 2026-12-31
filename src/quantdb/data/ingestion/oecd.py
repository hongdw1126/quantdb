"""OECD 단기통계 개정 이력(DF_STES_REVISIONS) CSV를 판본별 관측치로 읽는다."""

from pathlib import Path

import numpy as np
import pandas as pd


def read_revisions(path: Path, area: str, measure: str = "LI_AA") -> pd.DataFrame:
    """edition(발표월), month(관측월), value 열을 반환한다. 원본에는 발표일이 없다."""
    columns = ["REF_AREA", "FREQ", "MEASURE", "EDITION", "TIME_PERIOD", "OBS_VALUE"]
    raw = pd.read_csv(path, usecols=columns, dtype={"EDITION": "string"}, low_memory=False)
    raw = raw.loc[raw.REF_AREA.eq(area) & raw.FREQ.eq("M") & raw.MEASURE.eq(measure)]
    if raw.empty:
        raise ValueError(f"No OECD revisions for {area} {measure}")
    if not raw.EDITION.str.fullmatch(r"\d{6}").all():
        raise ValueError("Expected OECD editions YYYYMM")
    frame = pd.DataFrame(
        {
            "edition": pd.PeriodIndex(raw.EDITION.str[:4] + "-" + raw.EDITION.str[4:], freq="M"),
            "month": pd.PeriodIndex(raw.TIME_PERIOD, freq="M"),
            "value": pd.to_numeric(raw.OBS_VALUE, errors="raise").to_numpy(dtype=float),
        }
    )
    if frame.duplicated(["edition", "month"]).any() or not np.isfinite(frame.value).all():
        raise ValueError("Duplicate or missing OECD revision values")
    if (frame.month >= frame.edition).any():
        raise ValueError("OECD observation month must precede its edition")
    return frame.sort_values(["edition", "month"], ignore_index=True)
