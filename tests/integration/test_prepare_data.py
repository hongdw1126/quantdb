"""합성 엑셀과 CSV를 자료 설명서로 변환해 백테스트용 표가 되는지 검증한다."""

import sys
from datetime import date
from pathlib import Path

import openpyxl
import pandas as pd
import pytest
import yaml

from quantdb.cli.main import main
from quantdb.data.api.tables import load_tables
from quantdb.data.catalog.backtest_tables import Needs, choose
from quantdb.data.ingestion.factory import create_reader
from quantdb.experiments.tracking.hashes import digest
from quantdb.pipelines.prepare_data import prepare

DAYS = [date(2024, 1, 2), date(2024, 1, 3), date(2024, 1, 4)]


def series_sheet(book, title, columns):
    """columns는 (코드, 아이템코드, 날짜별 값) 목록이다."""
    sheet = book.create_sheet(title)
    labels = ["Refresh", "달력기준", "코드 포트폴리오", "아이템 포트폴리오", "출력주기", "비영업일"]
    labels += ["주말포함", "기간", "코드", "코드명", "유형", "아이템코드", "아이템명", "집계주기"]
    for row, label in enumerate(labels, 1):
        sheet.cell(row, 1, label)
    for j, (code, item, values) in enumerate(columns, 2):
        sheet.cell(9, j, code)
        sheet.cell(12, j, item)
        for i, value in enumerate(values):
            sheet.cell(15 + i, j, value)
    for i, day in enumerate(DAYS):
        sheet.cell(15 + i, 1, day)


@pytest.fixture
def project(tmp_path):
    book = openpyxl.Workbook()
    book.remove(book.active)
    series_sheet(
        book,
        "가격",
        [
            ("A000020", "OPEN", [20, 21, 22]),
            ("A000010", "OPEN", [10, 0, 12]),
            ("A000010", "CLOSE", [10.5, None, 12.5]),
            ("A000020", "CLOSE", [20.5, 21.5, 22.5]),
        ],
    )
    series_sheet(book, "채권", [("A999990", "OPEN", [5, 5, 5]), ("A999990", "CLOSE", [5, 5, 5])])
    series_sheet(book, "지수", [("I.001", "RET", [None, 1.5, -2])])
    holdings = book.create_sheet("구성")
    for row in [
        ["Refresh"],
        ["ETF 구성종목"],
        ["ETF", "A000010"],
        ["출력주기"],
        ["조회기간"],
        [
            "날짜",
            "ETF코드",
            "ETF명",
            "구성종목코드",
            "구성종목",
            "주식수",
            "금액",
            "금액기준 구성비중(%)",
        ],
        [DAYS[1], "A000010", "가", "A005930", "삼성전자", 1, "", 60],
        [DAYS[0], "A000010", "가", "A005930", "삼성전자", 1, "", 95],
        [DAYS[0], "A000010", "가", "CASH00000001", "원화현금", 1, "", 5],
    ]:
        holdings.append(row)
    book.save(tmp_path / "raw.xlsx")
    part = lambda sheet, item, **extra: {  # noqa: E731
        "file": "raw",
        "reader": "dataguide_series",
        "params": {"sheet": sheet, "item": item, **extra},
    }
    spec = {
        "id": "sample",
        "market": "KR",
        "asset_class": "equity_etf",
        "universe": ["000010", "000020"],
        "safe_asset": {"code": "999990", "name": "채권"},
        "sessions": {
            "timezone": "Asia/Seoul",
            "open": "09:00",
            "close": "15:30",
            "currency": "KRW",
        },
        "files": {"raw": {"path": "raw.xlsx", "sha256": digest(tmp_path / "raw.xlsx")}},
        "tables": {
            "open": [part("가격", "OPEN"), part("채권", "OPEN")],
            "close": [part("가격", "CLOSE"), part("채권", "CLOSE")],
            "benchmark": [part("지수", "RET", percent=True, rename={"I.001": "INDEX"})],
            "holdings": [{"file": "raw", "reader": "dataguide_holdings"}],
        },
    }
    return tmp_path, spec


def write(root, spec):
    path = root / "spec.yaml"
    path.write_text(yaml.safe_dump(spec, allow_unicode=True), encoding="utf-8")
    return path


def test_command_builds_registered_tables(project, monkeypatch, capsys):
    root, spec = project
    argv = [
        "quant-research",
        "data",
        "--project-root",
        str(root),
        "prepare",
        str(write(root, spec)),
    ]
    monkeypatch.setattr(sys, "argv", argv)
    main()
    text = capsys.readouterr().out
    assert "중간 결측 1개 (1개 열)" in text
    folder = Path(text.splitlines()[-1])
    assert folder == root / "data/processed/backtest/sample/20240104"
    data = load_tables(folder)
    # 종목 순서는 설명서를 따르고 0원 시가는 결측이다.
    assert list(data.tables["open"]) == ["000010", "000020", "999990"]
    assert data.tables["open"]["000010"].isna().tolist() == [False, True, False]
    assert data.tables["benchmark"].INDEX.iloc[1:].tolist() == [0.015, -0.02]
    holdings = data.tables["holdings"]
    assert holdings["date"].is_monotonic_increasing
    assert holdings.member.tolist() == ["005930", "CASH", "005930"]
    assert holdings.weight.tolist() == [0.95, 0.0, 0.6]
    chosen, _ = choose(root, Needs(frozenset({"open", "close"}), "KR", "equity_etf", 2, "채권"))
    assert chosen.source.profile.id == "sample"
    # 같은 판본은 덮어쓰지 않고, 새 판본을 만들면 목록만 옮긴다.
    with pytest.raises(FileExistsError):
        prepare(root / "spec.yaml", root)
    newer, _ = prepare(root / "spec.yaml", root, "second")
    assert folder.is_dir()
    index = yaml.safe_load((root / "registry/backtest_tables/index.yaml").read_text("utf-8"))
    assert [root / row["path"] for row in index["backtest_tables"]] == [newer]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda s: s["files"]["raw"].update(sha256="0" * 64), "Changed source"),
        (lambda s: s["files"]["raw"].update(path="none.xlsx"), "Missing source"),
        (lambda s: s["files"].update(other={"path": "raw.xlsx"}), "unused files"),
        (lambda s: s["universe"].append("000030"), "no price for"),
        (lambda s: s["tables"].pop("close"), "open and close"),
        (lambda s: s["tables"]["close"][0]["params"].update(item="NONE"), "No item"),
        (lambda s: s["tables"]["close"][0]["params"].update(sheet="없음"), "No sheet"),
        (lambda s: s["tables"]["close"][0].update(reader="csv"), "Unknown reader"),
        (lambda s: s["tables"]["close"].append(s["tables"]["close"][1]), "more than one source"),
        (lambda s: s["tables"]["close"][0]["params"].update(sheet="구성"), "Not a DataGuide"),
    ],
)
def test_problems_stop_before_saving(project, change, message):
    root, spec = project
    change(spec)
    with pytest.raises(ValueError, match=message):
        prepare(write(root, spec), root)
    assert not (root / "data").exists() and not (root / "registry").exists()


@pytest.mark.parametrize("suffix", ["csv", "parquet"])
def test_long_table_pivots_and_rejects_duplicates(tmp_path, suffix):
    frame = pd.DataFrame(
        {
            "day": ["2024-01-03", "2024-01-02", "2024-01-02"],
            "code": ["000010", "000010", "000020"],
            "px": [2.0, 1.0, 5.0],
        }
    )
    path = tmp_path / f"long.{suffix}"

    def save(data):
        data.to_csv(path, index=False) if suffix == "csv" else data.to_parquet(path)

    save(frame)
    reader = create_reader("long_table", {"date": "day", "id": "code", "value": "px"})
    wide = reader.read(path, "Asia/Seoul")
    assert wide["000010"].tolist() == [1.0, 2.0]
    assert wide["000020"].isna().tolist() == [False, True]
    save(pd.concat([frame, frame.head(1)]))
    with pytest.raises(ValueError, match="duplicate"):
        reader.read(path, "Asia/Seoul")
