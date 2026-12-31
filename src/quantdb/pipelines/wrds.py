"""기간별 관측치와 원천 테이블 수집의 실행 순서를 관리한다."""

from datetime import date
from pathlib import Path

from quantdb.data.ingestion.wrds.collect import collect, create_dataset, create_reference_collector
from quantdb.data.ingestion.wrds.connection import create_connection, load_credentials


def run_wrds(
    command: str,
    output: Path | None,
    root: Path,
    *,
    dataset: str | None = None,
    start: date | None = None,
    end: date | None = None,
    username: str | None = None,
) -> Path | None:
    if command == "wrds":
        if not start or not end or start > end:
            raise ValueError("Invalid WRDS date range")
        definition = create_dataset(dataset or "fundamentals_quarterly")
        dataset = definition.name
    elif command == "optionmetrics":
        dataset = "optionmetrics/optionm_all"
    elif command != "wrds-reference" or dataset not in ("crsp", "compustat", "optionmetrics_crsp"):
        raise ValueError("Invalid WRDS collection request")

    root = root.resolve()
    try:
        configured, password = load_credentials(root / ".env")
    except ValueError:
        raise ValueError("Invalid WRDS credentials format in .env") from None
    username = username or configured
    if not username or not password:
        raise ValueError("Set WRDS_USERNAME and WRDS_PASSWORD in the project .env")
    destination = root / (output or Path("data/raw/wrds") / dataset)
    with create_connection(username, password) as db:
        if command == "wrds":
            return collect(db, start, end, destination, dataset=definition)
        if command == "optionmetrics":
            from quantdb.data.ingestion.wrds.optionmetrics import create_optionmetrics_collector

            collector = create_optionmetrics_collector(db, destination)
        else:
            collector = create_reference_collector(db, dataset, destination)
        collector.collect(db)
    return None
