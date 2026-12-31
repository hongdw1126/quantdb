"""DataGuide가 Excel에 내려받은 조회 결과를 읽는다. Excel을 실행하지 않는다."""

from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

HOLDINGS_TITLE = "ETF 구성종목"
HOLDINGS_COLUMNS = ["날짜", "ETF코드", "ETF명", "구성종목코드", "구성종목"]


@lru_cache(maxsize=2)
def _rows(path: Path, modified: int, sheet: str) -> list[list]:
    # 같은 시트에서 시가와 종가를 따로 읽을 때 파일을 다시 열지 않는다.
    return _open(path).get_sheet_by_name(sheet).to_python()


def _open(path: Path):
    try:
        from python_calamine import CalamineWorkbook
    except ModuleNotFoundError as exc:
        raise ValueError("Install the excel extra to read DataGuide workbooks") from exc
    return CalamineWorkbook.from_path(str(path))


def _sheet(path: Path, sheet: str) -> list[list]:
    if sheet not in _open(path).sheet_names:
        raise ValueError(f"No sheet {sheet!r} in {path.name}")
    return _rows(path, path.stat().st_mtime_ns, sheet)


def _dates(values) -> pd.DatetimeIndex:
    """날짜 문자열과 Excel 일련번호를 함께 처리한다. 날짜가 아닌 값은 결측이다."""
    values = pd.Series(list(values), dtype=object)
    numeric = values.map(lambda v: isinstance(v, int | float | np.number))
    dates = pd.to_datetime(values.where(~numeric), errors="coerce")
    if numeric.any():
        serial = pd.to_numeric(values[numeric])
        dates.loc[numeric] = pd.to_datetime(serial, unit="D", origin="1899-12-30")
    return pd.DatetimeIndex(dates).normalize()


def _code(value) -> str:
    """국내 종목코드의 A 접두사만 뗀다. 지수 코드는 그대로 둔다."""
    text = str(value).strip()
    if len(text) == 7 and text[0] == "A" and text[1:].isalnum():
        return text[1:]
    return text


def read_series(path: Path, sheet: str, item: str) -> pd.DataFrame:
    """날짜별 값 시트에서 아이템코드 하나를 날짜 × 종목 표로 읽는다."""
    rows = _sheet(path, sheet)
    if len(rows) < 15 or str(rows[8][0]).strip() != "코드" or rows[11][0] != "아이템코드":
        raise ValueError(f"Not a DataGuide time series sheet: {path.name} {sheet}")
    columns = [j for j in range(1, len(rows[8])) if str(rows[11][j]).strip() == item]
    if not columns:
        raise ValueError(f"No item {item} in {path.name} {sheet}")
    codes = [_code(rows[8][j]) for j in columns]
    if len(set(codes)) != len(codes):
        raise ValueError(f"Duplicate code for {item} in {path.name} {sheet}")
    body = rows[14:]
    data = {
        code: pd.to_numeric(pd.Series([row[j] for row in body]), errors="coerce").to_numpy()
        for code, j in zip(codes, columns, strict=True)
    }
    frame = pd.DataFrame(data, index=_dates(row[0] for row in body))
    frame = frame.loc[frame.index.notna()].sort_index()
    if not frame.index.is_unique:
        raise ValueError(f"Duplicate dates in {path.name} {sheet}")
    return frame.rename_axis("date")


def read_holdings(path: Path) -> pd.DataFrame:
    """ETF별 구성종목 시트를 모두 읽는다. 열은 date, id, member, name, weight(비율)다."""
    book, frames = _open(path), []
    for sheet in book.sheet_names:
        head = book.get_sheet_by_name(sheet).to_python(nrows=6)
        if len(head) < 6 or not head[1] or head[1][0] != HOLDINGS_TITLE:
            continue
        rows = book.get_sheet_by_name(sheet).to_python()
        if rows[5][:5] != HOLDINGS_COLUMNS or "구성비중(%)" not in str(rows[5][7]):
            raise ValueError(f"Unexpected holdings columns in {path.name} {sheet}: {rows[5]}")
        body = rows[6:]
        frame = pd.DataFrame(
            {
                "date": _dates(row[0] for row in body),
                "id": [_code(row[1]) for row in body],
                "member": [str(row[3]).strip() for row in body],
                "name": [str(row[4]).strip() for row in body],
                "weight": pd.to_numeric(pd.Series([row[7] for row in body]), errors="coerce") / 100,
            }
        )
        frames.append(frame.loc[frame.date.notna()])
    if not frames:
        raise ValueError(f"No ETF holdings sheet in {path.name}")
    return pd.concat(frames, ignore_index=True)
