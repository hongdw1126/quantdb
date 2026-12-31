"""OptionMetrics IvyDB US 테이블을 스트리밍으로 내려받아 Parquet으로 저장한다."""

from pathlib import Path

from quantdb.data.ingestion.wrds.table_export import TableCollector, create_table_collector


def create_optionmetrics_collector(db, root: Path) -> TableCollector:
    return create_table_collector(db, "optionm_all", root)
