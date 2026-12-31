"""OJK 주간 통계의 월별 지수 표를 읽는다. 날짜는 결산 월 라벨이다."""

import re
from datetime import date
from urllib.parse import quote

import pandas as pd

BASE = "https://ojk.go.id/id/kanal/pasar-modal/data-dan-statistik/statistik-pasar-modal/Documents/"
MONTHS = (
    "Januari Februari Maret April Mei Juni Juli Agustus September Oktober November Desember".split()
)

# 표지 종료일. 2019·2024년 12월 마지막 주 자료는 거래 종료 전에 끝난다.
REPORTS = {
    "2019-12-27": "4. Statistik Desember Mgg ke-4 2019.pdf",
    "2020-12-30": "5. STATISTIK DESEMBER MGG KE-5 2020.pdf",
    "2021-12-31": "5. STATISTIK DESEMBER MGG KE-5 2021.pdf",
    "2022-12-30": "4. STATISTIK DESEMBER MGG KE-4 2022.pdf",
    "2023-12-29": "4. STATISTIK DESEMBER MGG KE-4 2023.pdf",
    "2024-12-27": "4. STATISTIK MINGGU KE-4 DESEMBER 2024.pdf",
    "2025-01-31": "5. STATISTIK MINGGU KE-5 JANUARI 2025.pdf",
    "2025-08-29": "4. STATISTIK MINGGU KE-4 AGUSTUS 2025.pdf",
}


def report_urls(start: date, end: date) -> dict[str, str]:
    # 해당 연도와 연말 확정값을 제공하는 후속 판본을 함께 가져온다.
    if start < date(2019, 1, 1) or end > date(2025, 8, 31):
        raise ValueError("OJK archive covers January 2019 through August 2025")
    last_year = end.year + (end.month == 12 and end.year in (2019, 2024))
    return {
        key: BASE + quote(name)
        for key, name in REPORTS.items()
        if start.year <= int(key[:4]) <= last_year
        and (key != "2025-08-29" or end >= date(2025, 2, 1))
    }


def index_level(token: str) -> float:
    # 같은 판본에서도 채권 표와 주식 표의 소수 구분자가 다를 수 있다.
    if re.fullmatch(r"\d{1,3}(?:,\d{3})*\.\d{2}(?:\d{2})?|\d+\.\d{2}(?:\d{2})?", token):
        return float(token.replace(",", ""))
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})*,\d{2}(?:\d{2})?|\d+,\d{2}(?:\d{2})?", token):
        return float(token.replace(".", "").replace(",", "."))
    raise ValueError(f"Invalid index level: {token}")


def table_rows(text: str, cutoff: date, bond: bool) -> dict[str, float]:
    header = (
        r"INDOBex\s+Total\s+Return\s+(?:Periode\s+)?Composite\s+Government\s+Corporate"
        if bond
        else r"Periode\s+IHSG\s+LQ45\s+JII"
    )
    match = re.search(header, text, re.I)
    if not match or (not bond and "PERKEMBANGAN INDEKS" not in text):
        raise ValueError("Unexpected OJK index table")
    body = text[match.end() :]
    year = cutoff.year
    rows = {}
    days = {}
    for line in body.splitlines():
        parts = line.split()
        if not parts:
            continue
        if parts[0] in (str(year - 1), str(year), *MONTHS[: cutoff.month]):
            key = parts[0]
            if key in rows or len(parts) < 4:
                raise ValueError(f"Duplicate or truncated OJK row: {key}")
            # IHSG / LQ45 / JII 또는 Composite / Government / Corporate
            levels = [index_level(token) for token in parts[1:4]]
            rows[key] = levels[1]
        elif (
            len(parts) >= 5
            and parts[0].isdigit()
            and parts[1] == {1: "Jan", 8: "Agst", 12: "Des"}[cutoff.month]
            and parts[2] != "-"
        ):
            day = int(parts[0])
            value = index_level(parts[3])
            if days.setdefault(day, value) != value:
                raise ValueError("Conflicting daily closes")
    if [k for k in rows if k in MONTHS] != MONTHS[: cutoff.month]:
        raise ValueError("Missing or unordered OJK months")
    # 주간 표에 있는 마지막 일별 값으로 당월 행을 검산한다. 연중 연간 행은 YTD다.
    last = rows[MONTHS[cutoff.month - 1]]
    last_day = 30 if cutoff == date(2021, 12, 31) else cutoff.day
    if not days or max(days) != last_day or days[last_day] != last or rows[str(year)] != last:
        raise ValueError("OJK monthly and last daily rows disagree")
    return rows


def parse_report(raw: bytes, key: str) -> pd.DataFrame:
    import pymupdf

    cutoff = date.fromisoformat(key)
    pages = (8, 11) if cutoff.year <= 2022 else (16, 22)
    # PyMuPDF는 filetype을 지정해도 HTML 응답을 문서로 열 수 있다.
    if not raw.startswith(b"%PDF-"):
        raise ValueError("Invalid OJK PDF signature")
    try:
        document = pymupdf.open(stream=raw, filetype="pdf")
    except pymupdf.FileDataError as exc:
        raise ValueError("Invalid OJK PDF") from exc
    with document as doc:
        title = " ".join(doc[0].get_text().split())
        if f"{cutoff.day} {MONTHS[cutoff.month - 1]} {cutoff.year}" not in title:
            raise ValueError("OJK cover does not match requested vintage")
        tables = [
            table_rows(doc[p - 1].get_text(sort=True), cutoff, i == 1) for i, p in enumerate(pages)
        ]
    year = cutoff.year
    labels = [
        (pd.Timestamp(year, m, 1) + pd.offsets.MonthEnd(), MONTHS[m - 1])
        for m in range(1, cutoff.month + 1)
    ]
    if key in {"2019-12-27", "2024-12-27"}:
        labels.pop()
    if year in (2020, 2025):
        labels.insert(0, (pd.Timestamp(year - 1, 12, 31), str(year - 1)))
    return pd.DataFrame(
        [
            {
                "date": day,
                "lq45_close": tables[0][label],
                "indobexg_tr": tables[1][label],
                "report": key,
                "source_row": label,
                "lq45_page": pages[0],
                "bond_page": pages[1],
            }
            for day, label in labels
        ]
    ).set_index("date")


def monthly_indices(files: dict[str, bytes], start: date, end: date) -> pd.DataFrame:
    frames = [parse_report(raw, key) for key, raw in files.items()]
    combined = pd.concat(frames)
    multiple = combined.index.duplicated(keep=False)
    if multiple.any():
        # 1월호와 이후 판본에서 같은 월이 다시 등장한다. 불일치 시 채택을 보류한다.
        overlap = combined.loc[multiple, ["lq45_close", "indobexg_tr"]]
        if overlap.groupby(level=0).nunique().gt(1).any().any():
            raise ValueError("Conflicting OJK vintages")
    data = combined.loc[~combined.index.duplicated()].sort_index()
    return data.loc[str(start) : str(end)]
