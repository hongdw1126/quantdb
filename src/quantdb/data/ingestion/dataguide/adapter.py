"""DataGuide 내보내기 파일을 읽고 설정에 따라 재무 항목을 표준 형식으로 변환한다."""

from __future__ import annotations

import csv
import math
import re
from dataclasses import dataclass
from datetime import date, datetime
from io import BytesIO, StringIO
from typing import Literal, Protocol
from zipfile import BadZipFile

import pandas as pd
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from pydantic import BaseModel, ConfigDict, Field, model_validator

from quantdb.core import utc


class InputError(ValueError):
    pass


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Columns(Model):
    code: str
    item: str
    period: str
    value: str
    available: str | None = None
    evidence: str | None = None

    @model_validator(mode="after")
    def unique_headers(self):
        names = [name for name in self.model_dump().values() if name is not None]
        if any(not name.strip() for name in names) or len(names) != len(set(names)):
            raise ValueError("Column names must be nonempty and distinct")
        return self


class Item(Model):
    field: str = Field(min_length=1)
    unit: str = Field(min_length=1)
    statement_basis: str = Field(min_length=1)


class ImportProfile(Model):
    columns: Columns
    items: dict[str, Item] = Field(min_length=1)
    sheet: str | None = None
    header_row: int = Field(default=1, ge=1)
    encoding: Literal["utf-8-sig", "cp949"] = "utf-8-sig"
    code_width: int | None = Field(default=None, ge=1, le=24)


@dataclass(frozen=True)
class InputFact:
    code: str
    item_code: str
    period: date
    value: float | None
    available_at: datetime | None
    evidence: str | None


class FileAdapter(Protocol):
    provider: str

    def parse(self, content: bytes, extension: str) -> list[InputFact]: ...


class DataGuideAdapter:
    provider = "DATAGUIDE"

    def __init__(self, profile: ImportProfile):
        self.profile = profile

    def _rows(self, content: bytes, extension: str):
        if extension.lower() == ".csv":
            yield from csv.reader(StringIO(content.decode(self.profile.encoding)), strict=True)
        elif extension.lower() in {".xlsx", ".xlsm"}:
            workbook = load_workbook(BytesIO(content), read_only=True, data_only=True)
            try:
                if self.profile.sheet is None and len(workbook.sheetnames) != 1:
                    raise InputError("Select an XLSX sheet explicitly")
                sheet = self.profile.sheet or workbook.sheetnames[0]
                if sheet not in workbook.sheetnames:
                    raise InputError("Configured sheet does not exist")
                yield from workbook[sheet].values
            finally:
                workbook.close()
        else:
            raise InputError("Expected .csv, .xlsx, or .xlsm")

    def parse(self, content: bytes, extension: str) -> list[InputFact]:
        output = []
        rows = self._rows(content, extension)
        try:
            for _ in range(self.profile.header_row - 1):
                next(rows)
            header = next(rows)
            names = self.profile.columns.model_dump(exclude_none=True)
            if any(header.count(name) != 1 for name in names.values()):
                raise InputError("Each configured header must appear exactly once")
            positions = {key: header.index(name) for key, name in names.items()}
            for number, row in enumerate(rows, self.profile.header_row + 1):
                if all(_blank(value) for value in row):
                    continue
                try:
                    cells = {
                        key: row[index] if index < len(row) else None
                        for key, index in positions.items()
                    }
                    output.append(self._parse_row(cells))
                except (ValueError, TypeError, OverflowError) as exc:
                    raise InputError(f"Row {number}: {exc}") from exc
        except StopIteration as exc:
            raise InputError("Missing header") from exc
        except (
            csv.Error,
            UnicodeError,
            BadZipFile,
            InvalidFileException,
            SyntaxError,
            KeyError,
            OSError,
        ) as exc:
            raise InputError("Cannot read input file") from exc
        finally:
            rows.close()
        if not output:
            raise InputError("No input rows")
        return output

    def _parse_row(self, cells) -> InputFact:
        code = cells["code"]
        if isinstance(code, bool) or _blank(code):
            raise InputError("Missing or invalid security code")
        if isinstance(code, (int, float)):
            if (
                not self.profile.code_width
                or not math.isfinite(code)
                or int(code) != code
                or code < 0
            ):
                raise InputError(
                    "Numeric security code requires an explicit width and integer value"
                )
            code = str(int(code))
        code = str(code).strip()
        if self.profile.code_width and re.fullmatch(r"[0-9]+", code):
            if len(code) > self.profile.code_width:
                raise InputError("Security code exceeds configured width")
            code = code.zfill(self.profile.code_width)
        item = str(cells["item"]).strip()
        if item not in self.profile.items:
            raise InputError(f"Unmapped item: {item}")
        period = cells["period"]
        if isinstance(period, datetime):
            period = period.date()
        if not isinstance(period, date):
            period = date.fromisoformat(str(period).strip())
        raw = cells["value"]
        value = None
        if not _blank(raw):
            if isinstance(raw, bool):
                raise InputError("Boolean is not a numeric value")
            text = str(raw).strip()
            if "," in text and not re.fullmatch(r"[+-]?[0-9]{1,3}(,[0-9]{3})+(\.[0-9]+)?", text):
                raise InputError("Invalid thousands separators")
            value = float(text.replace(",", ""))
            if not math.isfinite(value):
                raise InputError("Value must be finite")
        available = cells.get("available")
        evidence = cells.get("evidence")
        at = None if _blank(available) else utc(pd.Timestamp(available)).to_pydatetime()
        return InputFact(
            code, item, period, value, at, None if _blank(evidence) else str(evidence).strip()
        )


def _blank(value) -> bool:
    return value is None or isinstance(value, str) and not value.strip()
