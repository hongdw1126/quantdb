from io import BytesIO

import pandas as pd
import pytest
from openpyxl import Workbook

from quantdb.data.ingestion.dataguide.adapter import DataGuideAdapter, ImportProfile


def profile():
    return ImportProfile.model_validate(
        {
            "columns": {
                "code": "Ticker",
                "item": "Item",
                "period": "Period",
                "value": "Amount",
                "available": "Published",
                "evidence": "Source",
            },
            "items": {
                "TEST_BPS": {
                    "field": "book_value_per_share",
                    "unit": "KRW/share",
                    "statement_basis": "consolidated",
                }
            },
            "code_width": 6,
        }
    )


@pytest.mark.parametrize("extension", [".csv", ".xlsx"])
def test_parse_zero_and_preserve_code(extension):
    rows = [
        ["Ticker", "Item", "Period", "Amount", "Published", "Source"],
        ["000007", "TEST_BPS", "2023-12-31", "0", "2024-02-01T00:00:00Z", "fixture"],
    ]
    if extension == ".csv":
        data = ("\n".join(",".join(row) for row in rows)).encode()
    else:
        book = Workbook()
        book.active.append(rows[0])
        book.active.append([7, *rows[1][1:]])
        stream = BytesIO()
        book.save(stream)
        data = stream.getvalue()
    result = DataGuideAdapter(profile()).parse(data, extension)
    assert result[0].code == "000007"
    assert result[0].value == 0
    assert result[0].available_at == pd.Timestamp("2024-02-01T00:00Z")
