"""수집 원본과 연구용 데이터 릴리스를 등록하고 버전별 데이터 조회를 제공한다."""

import json
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256

import numpy as np
import pandas as pd

from quantdb.core import AsOfQuery, SecurityIdentity, utc
from quantdb.data.security_master.history import resolve_at
from quantdb.data.storage.backend import ObjectStore, PostgresStore
from quantdb.data.universe.history import active_at

FACT_COLUMNS = (
    "security_id",
    "field",
    "period_end",
    "statement_basis",
    "unit",
    "available_at",
    "recorded_at",
    "source_revision",
    "quality",
    "source_document",
    "value",
)
FACT_TIMES = ("period_end", "available_at", "recorded_at")
FACT_KEY = (
    "security_id",
    "field",
    "period_end",
    "statement_basis",
    "available_at",
    "recorded_at",
    "source_revision",
)


def _hash(payload) -> str:
    return sha256(
        json.dumps(payload, sort_keys=True, default=str, allow_nan=False).encode()
    ).hexdigest()


@dataclass(frozen=True)
class RawCapture:
    capture_id: str
    source: str
    collected_at: datetime
    object_hash: str


@dataclass(frozen=True)
class ReleaseManifest:
    release_id: str
    parent_id: str | None
    prices_hash: str
    listing_cutoff: int
    identifier_cutoff: int
    fact_digests: tuple[str, ...]
    raw_captures: tuple[str, ...]


class ReleaseCatalog:
    def __init__(self, db: PostgresStore, objects: ObjectStore):
        self.db = db
        self.objects = objects

    def ingest_raw(self, source: str, data: bytes, collected_at: datetime) -> str:
        if not source.strip():
            raise ValueError("Raw source is required")
        collected = utc(collected_at).to_pydatetime()
        digest = self.objects.put(data)
        capture_id = _hash((source, collected, digest))
        with self.db.connect() as conn:
            conn.execute(
                "INSERT INTO raw_capture VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                (capture_id, source, collected, digest),
            )
        return capture_id

    def raw_capture(self, capture_id: str) -> RawCapture:
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM raw_capture WHERE capture_id = %s", (capture_id,)
            ).fetchone()
        if row is None:
            raise ValueError("Unknown raw capture")
        return RawCapture(**row)

    @staticmethod
    def _validate(prices: pd.DataFrame, facts: pd.DataFrame):
        keys = ["listing_id", "security_id", "open_at", "close_at", "open", "close"]
        if not set(keys).issubset(prices.columns) or prices.empty:
            raise ValueError("Missing price columns or rows")
        if prices[keys].isna().any().any() or prices.duplicated(["listing_id", "open_at"]).any():
            raise ValueError("Missing or duplicate price values")
        if (
            not np.isfinite(prices[["open", "close"]]).all().all()
            or (prices[["open", "close"]] <= 0).any().any()
        ):
            raise ValueError("Nonpositive or nonfinite price")
        for col in ("open_at", "close_at"):
            if not isinstance(prices[col].dtype, pd.DatetimeTZDtype):
                raise ValueError("Price timestamps must be timezone-aware")
        if (prices.close_at <= prices.open_at).any():
            raise ValueError("Invalid price session")
        counts = prices.groupby("open_at").listing_id.nunique()
        if not counts.eq(prices.listing_id.nunique()).all():
            raise ValueError("Incomplete price session panel")
        sessions = prices.groupby("open_at").close_at
        if not sessions.nunique().eq(1).all():
            raise ValueError("Listings must share a close time")
        close_times = sessions.first().sort_index()
        if (close_times.iloc[:-1].array >= close_times.index[1:]).any():
            raise ValueError("Price sessions overlap")
        if (
            not set(FACT_COLUMNS).issubset(facts.columns)
            or facts[list(FACT_COLUMNS)].isna().any().any()
        ):
            raise ValueError("Missing fact columns or values")
        if not np.isfinite(facts.value).all() or not facts.quality.isin(["A", "B", "C"]).all():
            raise ValueError("Invalid fact value or quality")
        for column in FACT_TIMES:
            if (
                not isinstance(facts[column].dtype, pd.DatetimeTZDtype)
                or facts[column].dt.nanosecond.ne(0).any()
            ):
                raise ValueError("Fact timestamps must be aware with microsecond precision")
        if facts.duplicated(list(FACT_KEY)).any():
            raise ValueError("Duplicate fact version")

    def publish(
        self,
        prices: pd.DataFrame,
        facts: pd.DataFrame,
        raw_captures: tuple[str, ...],
        *,
        expected_parent: str | None = None,
    ) -> ReleaseManifest:
        self._validate(prices, facts)
        if not raw_captures:
            raise ValueError("At least one raw capture is required")
        rows = []
        for fact in facts[list(FACT_COLUMNS)].itertuples(index=False, name=None):
            normalized = tuple(
                utc(value).to_pydatetime() if col in FACT_TIMES else value
                for col, value in zip(FACT_COLUMNS, fact, strict=True)
            )
            rows.append((_hash(normalized), *normalized))
        prices_hash = self.objects.put_frame(prices)
        captures = tuple(sorted(set(raw_captures)))
        digests = tuple(sorted(row[0] for row in rows))
        with self.db.connect() as conn:
            conn.execute(
                "SELECT pg_advisory_xact_lock(hashtext(%s))", (self.db.schema + ":release",)
            )
            conn.execute("LOCK TABLE listing_event, identifier_event IN SHARE MODE")
            listed = conn.execute("SELECT listing_id, security_id FROM listing").fetchall()
            pairs = {(r["listing_id"], r["security_id"]) for r in listed}
            if any(
                pair not in pairs
                for pair in prices[["listing_id", "security_id"]].itertuples(index=False, name=None)
            ):
                raise ValueError("Price listing/security does not exist in Security Master")
            cutoff = conn.execute("""
                SELECT (SELECT coalesce(max(event_id),0) FROM listing_event) AS listings,
                       (SELECT coalesce(max(event_id),0) FROM identifier_event) AS identifiers
            """).fetchone()
            raw = conn.execute(
                "SELECT capture_id, object_hash FROM raw_capture WHERE capture_id = ANY(%s)",
                (list(captures),),
            ).fetchall()
            if len(raw) != len(captures):
                raise ValueError("Unknown raw capture")
            for record in raw:
                self.objects.read(record["object_hash"])
            previous = conn.execute("SELECT release_id FROM active_dataset").fetchone()
            release_id = _hash((prices_hash, digests, captures, cutoff))
            parent_id = previous["release_id"] if previous else None
            if expected_parent is not None and expected_parent != parent_id:
                raise ValueError("Active release changed; stage against the current release")
            new = conn.execute(
                """
                INSERT INTO dataset_release(release_id,parent_id,prices_hash,listing_cutoff,identifier_cutoff)
                VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING release_id
            """,
                (release_id, parent_id, prices_hash, cutoff["listings"], cutoff["identifiers"]),
            ).fetchone()
            if new:
                with conn.cursor() as cursor:
                    cursor.executemany(
                        "INSERT INTO fact_version VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                        rows,
                    )
                    cursor.executemany(
                        "INSERT INTO release_fact VALUES (%s,%s)",
                        [(release_id, digest) for digest in digests],
                    )
                    cursor.executemany(
                        "INSERT INTO release_raw VALUES (%s,%s)",
                        [(release_id, capture) for capture in captures],
                    )
            self._activate(conn, release_id)
        return self.manifest(release_id)

    @staticmethod
    def _activate(conn, release_id):
        conn.execute(
            """
            INSERT INTO active_dataset VALUES (true,%s)
            ON CONFLICT (singleton) DO UPDATE SET release_id = EXCLUDED.release_id
        """,
            (release_id,),
        )

    def activate(self, release_id: str):
        manifest = self.manifest(release_id)
        self.objects.read(manifest.prices_hash)
        with self.db.connect() as conn:
            conn.execute(
                "SELECT pg_advisory_xact_lock(hashtext(%s))", (self.db.schema + ":release",)
            )
            raw = conn.execute(
                """
                SELECT object_hash FROM raw_capture JOIN release_raw USING (capture_id)
                WHERE release_id = %s
            """,
                (release_id,),
            ).fetchall()
            for record in raw:
                self.objects.read(record["object_hash"])
            self._activate(conn, release_id)

    def active_id(self) -> str | None:
        with self.db.connect() as conn:
            row = conn.execute("SELECT release_id FROM active_dataset").fetchone()
        return row["release_id"] if row else None

    def manifest(self, release_id: str) -> ReleaseManifest:
        with self.db.connect() as conn:
            row = conn.execute(
                """
                SELECT release_id,parent_id,prices_hash,listing_cutoff,identifier_cutoff
                FROM dataset_release WHERE release_id=%s
            """,
                (release_id,),
            ).fetchone()
            if row is None:
                raise ValueError("Unknown dataset release")
            facts = conn.execute(
                "SELECT digest FROM release_fact WHERE release_id=%s ORDER BY digest", (release_id,)
            ).fetchall()
            raw = conn.execute(
                "SELECT capture_id FROM release_raw WHERE release_id=%s ORDER BY capture_id",
                (release_id,),
            ).fetchall()
        return ReleaseManifest(
            **row,
            fact_digests=tuple(f["digest"] for f in facts),
            raw_captures=tuple(r["capture_id"] for r in raw),
        )

    def open(self, release_id: str):
        return ReleasedDataset(self.db, self.objects, self.manifest(release_id))


@dataclass(frozen=True)
class ReleasedDataset:
    db: PostgresStore
    objects: ObjectStore
    manifest: ReleaseManifest

    @property
    def release_id(self) -> str:
        return self.manifest.release_id

    @property
    def prices(self) -> pd.DataFrame:
        return self.objects.read_frame(self.manifest.prices_hash)

    @property
    def identities(self) -> tuple[SecurityIdentity, ...]:
        prices = self.prices
        with self.db.connect() as conn:
            rows = conn.execute(
                """
                SELECT s.entity_id, s.security_id, l.listing_id, s.asset_class, s.currency, l.exchange
                FROM listing l JOIN security s USING (security_id)
                WHERE l.listing_id = ANY(%s) ORDER BY l.listing_id
            """,
                (prices.listing_id.unique().tolist(),),
            ).fetchall()
        return tuple(SecurityIdentity(**row) for row in rows)

    def universe(self, effective_at: datetime, recorded_as_of: datetime):
        with self.db.connect() as conn:
            return active_at(conn, effective_at, recorded_as_of, self.manifest.listing_cutoff)

    def resolve_identifier(self, provider, code, kind, effective_at, recorded_as_of):
        with self.db.connect() as conn:
            return resolve_at(
                conn,
                provider,
                code,
                kind,
                effective_at,
                recorded_as_of,
                self.manifest.identifier_cutoff,
            )

    def fact_history(self) -> pd.DataFrame:
        with self.db.connect() as conn:
            rows = conn.execute(
                """
                SELECT f.* FROM release_fact r JOIN fact_version f USING (digest)
                WHERE r.release_id = %s ORDER BY f.digest
            """,
                (self.release_id,),
            ).fetchall()
        frame = pd.DataFrame(rows, columns=FACT_COLUMNS)
        for column in FACT_TIMES:
            frame[column] = pd.to_datetime(frame[column], utc=True)
        return frame

    def facts_as_of(self, query: AsOfQuery) -> pd.DataFrame:
        if query.dataset_release_id != self.release_id:
            raise ValueError("Unknown dataset release")
        with self.db.connect() as conn:
            rows = conn.execute(
                """
                WITH visible AS (
                    SELECT DISTINCT ON (security_id,field,period_end,statement_basis) f.*
                    FROM release_fact r JOIN fact_version f USING (digest)
                    WHERE r.release_id=%s AND available_at<=%s AND recorded_at<=%s
                    ORDER BY security_id,field,period_end,statement_basis,
                             available_at DESC,recorded_at DESC,source_revision DESC
                )
                SELECT security_id, field, period_end, statement_basis, unit, available_at,
                       recorded_at, source_revision, quality, source_document, value
                FROM visible WHERE quality=ANY(%s)
                ORDER BY security_id,field,period_end,statement_basis
            """,
                (
                    self.release_id,
                    utc(query.decision_at),
                    utc(query.recorded_as_of),
                    [str(q) for q in query.allowed_quality],
                ),
            ).fetchall()
        return pd.DataFrame(rows, columns=FACT_COLUMNS)
