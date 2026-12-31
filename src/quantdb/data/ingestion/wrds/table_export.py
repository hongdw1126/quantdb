"""WRDS 원본 테이블을 배치로 읽어 재실행 가능한 Parquet 수집본으로 저장한다."""

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import file_digest
from pathlib import Path
from tempfile import TemporaryDirectory

import pyarrow as pa
import pyarrow.parquet as pq
from psycopg2 import sql

BATCH_SIZE = 100_000

# PostgreSQL 타입 OID로 스키마를 고정해 빈 배치나 결측값도 같은 타입으로 기록한다.
COLUMN_TYPES = {
    16: pa.bool_(),
    17: pa.binary(),
    19: pa.string(),
    20: pa.int64(),
    21: pa.int16(),
    23: pa.int32(),
    25: pa.string(),
    26: pa.uint32(),
    700: pa.float32(),
    701: pa.float64(),
    1042: pa.string(),
    1043: pa.string(),
    1082: pa.date32(),
    1083: pa.time64("us"),
    1114: pa.timestamp("us"),
    1184: pa.timestamp("us", tz="UTC"),
}


def _column_type(column):
    if column.type_code == 1700:
        if column.precision and 0 <= column.scale <= column.precision <= 76:
            return pa.decimal256(column.precision, column.scale)
        # 정밀도가 지정되지 않은 NUMERIC은 문자열로 원래 정밀도를 보존한다.
        return pa.string()

    if column.type_code not in COLUMN_TYPES:
        raise ValueError(f"지원하지 않는 PostgreSQL 타입 {column.type_code} ({column.name})")
    return COLUMN_TYPES[column.type_code]


def _export_table(connection, schema_name: str, table: str, destination: Path) -> int:
    query = sql.SQL("SELECT * FROM {}.{}").format(sql.Identifier(schema_name), sql.Identifier(table))

    with TemporaryDirectory(dir=destination.parent) as temporary_directory:
        staging = Path(temporary_directory) / "table"
        staging.mkdir()
        parquet_path = staging / "data.parquet"

        # 서버 커서는 결과 전체를 클라이언트 메모리에 올리지 않고 필요한 행만 가져온다.
        with connection.cursor(name="wrds_table_export") as cursor:
            cursor.execute(query)
            rows = cursor.fetchmany(BATCH_SIZE)
            columns = cursor.description
            schema = pa.schema([(column.name, _column_type(column)) for column in columns])
            text_numeric = {
                index for index, column in enumerate(columns)
                if column.type_code == 1700 and pa.types.is_string(schema[index].type)
            }

            row_count = 0
            with pq.ParquetWriter(parquet_path, schema, compression="zstd") as writer:
                while rows:
                    arrays = []
                    for index, values in enumerate(zip(*rows, strict=True)):
                        if index in text_numeric:
                            values = [str(value) if value is not None else None for value in values]
                        arrays.append(pa.array(values, type=schema[index].type))
                    writer.write_batch(pa.RecordBatch.from_arrays(arrays, schema=schema))
                    row_count += len(rows)
                    if row_count == BATCH_SIZE or row_count % 1_000_000 == 0:
                        print(f"{table} {row_count:,} rows staged", flush=True)
                    rows = cursor.fetchmany(BATCH_SIZE)

        if pq.read_metadata(parquet_path).num_rows != row_count:
            raise ValueError(f"{table}의 Parquet 행 수가 수집 행 수와 다릅니다.")

        with parquet_path.open("rb") as parquet_file:
            checksum = file_digest(parquet_file, "sha256").hexdigest()

        manifest = {
            "source_schema": schema_name,
            "source_table": table,
            "sql": query.as_string(connection),
            "rows": row_count,
            "sha256": checksum,
            "collected_at": datetime.now(UTC).isoformat(),
        }
        (staging / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        staging.rename(destination)

    return row_count


def _verified_table(folder: Path, schema: str, table: str) -> bool:
    """중단된 수집이나 다른 스키마의 동명 표를 완료본으로 재사용하지 않는다."""
    if not folder.exists():
        return False
    record, data = folder / "manifest.json", folder / "data.parquet"
    if not record.is_file() or not data.is_file():
        raise ValueError(f"Incomplete WRDS snapshot: {table}")
    manifest = json.loads(record.read_text(encoding="utf-8"))
    with data.open("rb") as stream:
        checksum = file_digest(stream, "sha256").hexdigest()
    if (
        manifest.get("source_schema") != schema
        or manifest.get("source_table") != table
        or manifest.get("sha256") != checksum
        or manifest.get("rows") != pq.read_metadata(data).num_rows
    ):
        raise ValueError(f"WRDS snapshot integrity mismatch: {table}")
    return True


@dataclass(frozen=True)
class TableCollector:
    schema: str
    root: Path
    tables: tuple[str, ...]

    def collect(self, db) -> None:
        """수집 계획을 실행하고 완료된 테이블은 건너뛴다."""
        self.root.mkdir(parents=True, exist_ok=True)
        connection = db.connection.connection.driver_connection
        original_autocommit = connection.autocommit
        connection.autocommit = False

        try:
            for table in self.tables:
                destination = self.root / table
                if _verified_table(destination, self.schema, table):
                    print(f"{table} 완료본 사용", flush=True)
                    continue

                print(f"{table} 수집 중", flush=True)
                row_count = _export_table(connection, self.schema, table, destination)
                connection.rollback()
                print(f"{table} {row_count:,}행 저장", flush=True)
        finally:
            connection.rollback()
            connection.autocommit = original_autocommit


def create_table_collector(
    db,
    schema: str,
    root: Path,
    required_tables: tuple[str, ...] = (),
) -> TableCollector:
    """카탈로그를 확인하고 필요한 원본 테이블의 수집기를 만든다."""
    available = set(db.list_tables(schema))
    missing = set(required_tables) - available
    if missing:
        raise ValueError(f"{schema}: missing tables {', '.join(sorted(missing))}")
    tables = required_tables or tuple(sorted(available))
    if not tables:
        raise ValueError(f"No tables found in {schema}")

    return TableCollector(schema, root, tables)
