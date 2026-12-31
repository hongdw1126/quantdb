"""PostgreSQL의 종목·재무 이력과 로컬 Parquet 파일을 저장하고 조회한다."""

import io
import os
import re
from datetime import timedelta
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

import duckdb
import pandas as pd
import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from quantdb.core import SecurityIdentity, utc
from quantdb.data.security_master.history import resolve_at
from quantdb.data.universe.history import active_at


def database_url(root: Path) -> str | None:
    key = "QUANTDB_DATABASE_URL"
    if key in os.environ:
        return os.environ[key]
    path = root / ".env"
    if path.is_file():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            name, sep, value = line.partition("=")
            if sep and name.strip() == key:
                return value.strip().strip("\"'")
    return None


class ObjectStore:
    def __init__(self, root: Path):
        self.root = root.resolve()

    def path(self, digest: str) -> Path:
        if not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise ValueError("Invalid SHA-256")
        return self.root / digest[:2] / digest

    def put(self, data: bytes) -> str:
        digest = sha256(data).hexdigest()
        path = self.path(digest)
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=path.parent, delete=False) as handle:
            temp = Path(handle.name)
            handle.write(data)
        try:
            try:
                os.link(temp, path)
            except FileExistsError:
                self.read(digest)
        finally:
            temp.unlink()
        return digest

    def read(self, digest: str) -> bytes:
        data = self.path(digest).read_bytes()
        if sha256(data).hexdigest() != digest:
            raise ValueError("Object checksum mismatch")
        return data

    def put_frame(self, frame: pd.DataFrame) -> str:
        return self.put(frame.to_parquet(index=False, engine="pyarrow"))

    def read_frame(self, digest: str) -> pd.DataFrame:
        return pd.read_parquet(io.BytesIO(self.read(digest)), engine="pyarrow")

    def query_frame(self, digest: str, statement: str, parameters=()) -> pd.DataFrame:
        self.read(digest)
        with duckdb.connect(config={"enable_external_access": True}) as connection:
            connection.read_parquet(str(self.path(digest))).create_view("dataset")
            return connection.execute(statement, parameters).fetchdf()


class PostgresStore:
    def __init__(self, url: str, schema: str = "quantdb"):
        self.url = url
        self.schema = schema

    def connect(self):
        connection = psycopg.connect(self.url, connect_timeout=5, row_factory=dict_row)
        try:
            connection.execute(
                sql.SQL("SET search_path TO {}, pg_catalog").format(sql.Identifier(self.schema))
            )
        except psycopg.Error:
            connection.close()
            raise
        return connection

    def health(self):
        with self.connect() as conn:
            return conn.execute("SELECT current_database() AS database").fetchone()

    def migrate(self) -> tuple[str, ...]:
        applied = []
        with self.connect() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (self.schema,))
            conn.execute(
                sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(self.schema))
            )
            conn.execute("""
                CREATE TABLE IF NOT EXISTS schema_migration (
                    version text PRIMARY KEY, checksum text NOT NULL,
                    applied_at timestamptz NOT NULL DEFAULT clock_timestamp()
                )
            """)
            for path in sorted(Path(__file__).with_name("migrations").glob("*.sql")):
                data = path.read_bytes()
                digest = sha256(data).hexdigest()
                row = conn.execute(
                    "SELECT checksum FROM schema_migration WHERE version = %s", (path.name,)
                ).fetchone()
                if row is not None:
                    if row["checksum"] != digest:
                        raise ValueError(f"Migration changed: {path.name}")
                    continue
                conn.execute(data.decode("utf-8"))
                conn.execute("INSERT INTO schema_migration VALUES (%s, %s)", (path.name, digest))
                applied.append(path.name)
        return tuple(applied)

    def register_listing(
        self,
        name,
        asset_class,
        currency,
        exchange,
        effective_at,
        recorded_at,
        *,
        identity: SecurityIdentity | None = None,
    ) -> SecurityIdentity:
        identity = identity or SecurityIdentity(
            *(uuid4().hex for _ in range(3)), asset_class, currency, exchange
        )
        if (identity.asset_class, identity.currency, identity.exchange) != (
            asset_class,
            currency,
            exchange,
        ):
            raise ValueError("Identity attributes do not match")
        with self.connect() as conn:
            self._insert_once(conn, "entity", ("entity_id",), (identity.entity_id, name))
            self._insert_once(
                conn,
                "security",
                ("security_id",),
                (identity.security_id, identity.entity_id, asset_class, currency),
            )
            self._insert_once(
                conn,
                "listing",
                ("listing_id",),
                (identity.listing_id, identity.security_id, exchange),
            )
            self._listing_event(conn, identity.listing_id, True, effective_at, recorded_at)
        return identity

    @staticmethod
    def _insert_once(conn, table, keys, values):
        columns_by_table = {
            "entity": ("entity_id", "name"),
            "security": ("security_id", "entity_id", "asset_class", "currency"),
            "listing": ("listing_id", "security_id", "exchange"),
            "listing_event": ("listing_id", "effective_at", "recorded_at", "active"),
            "identifier_event": (
                "provider",
                "code",
                "kind",
                "effective_at",
                "recorded_at",
                "entity_id",
                "security_id",
                "listing_id",
            ),
        }
        columns = columns_by_table[table]
        names = sql.SQL(", ").join(map(sql.Identifier, columns))
        placeholders = sql.SQL(", ").join([sql.Placeholder()] * len(columns))
        conn.execute(
            sql.SQL("INSERT INTO {} ({}) VALUES ({}) ON CONFLICT DO NOTHING").format(
                sql.Identifier(table), names, placeholders
            ),
            values,
        )
        where = sql.SQL(" AND ").join(
            sql.SQL("{} = %s").format(sql.Identifier(key)) for key in keys
        )
        row = conn.execute(
            sql.SQL("SELECT {} FROM {} WHERE {}").format(names, sql.Identifier(table), where),
            tuple(values[columns.index(k)] for k in keys),
        ).fetchone()
        if row is None or tuple(row.values()) != tuple(values):
            raise ValueError(f"Conflicting immutable {table} record")

    def _listing_event(self, conn, listing_id, active, effective_at, recorded_at):
        self._insert_once(
            conn,
            "listing_event",
            ("listing_id", "effective_at", "recorded_at"),
            (listing_id, utc(effective_at), utc(recorded_at), active),
        )

    def set_listing_status(self, listing_id, active, effective_at, recorded_at):
        with self.connect() as conn:
            self._listing_event(conn, listing_id, active, effective_at, recorded_at)

    def _identifier_event(self, conn, provider, code, kind, target_id, effective_at, recorded_at):
        if kind not in ("entity", "security", "listing") or not code.strip():
            raise ValueError("Invalid identifier")
        self._insert_once(
            conn,
            "identifier_event",
            ("provider", "code", "kind", "effective_at", "recorded_at"),
            (
                provider.upper(),
                code,
                kind,
                utc(effective_at),
                utc(recorded_at),
                *(
                    target_id if kind == candidate else None
                    for candidate in ("entity", "security", "listing")
                ),
            ),
        )

    def set_identifier(self, provider, code, kind, target_id, effective_at, recorded_at):
        with self.connect() as conn:
            self._identifier_event(conn, provider, code, kind, target_id, effective_at, recorded_at)

    def change_listing_code(
        self, provider, old_code, new_code, listing_id, effective_at, recorded_at
    ):
        with self.connect() as conn:
            conn.execute("LOCK TABLE identifier_event IN SHARE ROW EXCLUSIVE MODE")
            current = resolve_at(conn, provider, old_code, "listing", effective_at, recorded_at)
            desired = resolve_at(conn, provider, new_code, "listing", effective_at, recorded_at)
            if old_code == new_code:
                raise ValueError("New listing code must differ")
            if current is None and desired == listing_id:
                previous = resolve_at(
                    conn,
                    provider,
                    old_code,
                    "listing",
                    utc(effective_at).to_pydatetime() - timedelta(microseconds=1),
                    recorded_at,
                )
                if previous == listing_id:
                    return
            if current != listing_id or desired not in (None, listing_id):
                raise ValueError("Listing code change conflicts with visible mapping")
            self._identifier_event(
                conn, provider, old_code, "listing", None, effective_at, recorded_at
            )
            self._identifier_event(
                conn, provider, new_code, "listing", listing_id, effective_at, recorded_at
            )

    def resolve_identifier(self, provider, code, kind, effective_at, recorded_as_of):
        with self.connect() as conn:
            return resolve_at(conn, provider, code, kind, effective_at, recorded_as_of)

    def universe(self, effective_at, recorded_as_of):
        with self.connect() as conn:
            return active_at(conn, effective_at, recorded_as_of)

    def drop_test_schema(self):
        if not re.fullmatch(r"test_[a-f0-9]{32}", self.schema):
            raise ValueError("Only generated test schemas can be dropped")
        with self.connect() as conn:
            conn.execute(
                sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(self.schema))
            )


def open_data_backend(kind: str, root: Path):
    if kind == "synthetic":
        from quantdb.data.api.synthetic import synthetic_dataset

        return synthetic_dataset()
    if kind == "postgres":
        url = database_url(root)
        if not url:
            raise ValueError("QUANTDB_DATABASE_URL is required")
        return PostgresStore(url)
    raise ValueError(f"Unknown data backend: {kind}")
