"""DataGuide 재무 배치의 수집 범위를 검증하고 통과한 배치를 연구 릴리스로 발행한다."""

import json
from dataclasses import dataclass
from datetime import date
from hashlib import sha256
from itertools import product
from typing import Literal

import pandas as pd
from psycopg.types.json import Jsonb
from pydantic import AwareDatetime, Field, model_validator

from quantdb.core import utc
from quantdb.data.ingestion.dataguide.adapter import (
    DataGuideAdapter,
    ImportProfile,
    InputError,
    Model,
)
from quantdb.data.storage.releases import FACT_COLUMNS, ReleaseCatalog, ReleasedDataset

LOGICAL_KEY = ["security_id", "field", "period_end", "statement_basis"]


class Batch(Model):
    batch_id: str = Field(min_length=1)
    base_release_id: str = Field(min_length=1)
    data_type: Literal["financial"]
    mode: Literal["backfill", "incremental"]
    collected_at: AwareDatetime
    codes: list[str] = Field(min_length=1)
    items: list[str] = Field(min_length=1)
    periods: list[date] = Field(min_length=1)
    query_conditions: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def unique_scope(self):
        if any(len(items) != len(set(items)) for items in (self.codes, self.items, self.periods)):
            raise ValueError("Batch scope contains duplicates")
        return self


@dataclass(frozen=True)
class ImportReport:
    import_id: str
    capture_id: str
    status: str
    changed: int
    error: str | None


class DataGuideIngest:
    def __init__(self, catalog: ReleaseCatalog):
        self.catalog = catalog

    def _get(self, import_id):
        with self.catalog.db.connect() as conn:
            return conn.execute(
                "SELECT * FROM file_import WHERE import_id = %s", (import_id,)
            ).fetchone()

    @staticmethod
    def _report(row):
        return ImportReport(row["import_id"], row["capture_id"], row["status"], **row["report"])

    def stage(
        self, content: bytes, extension: str, profile: ImportProfile, batch: Batch
    ) -> ImportReport:
        base = self.catalog.open(batch.base_release_id)
        adapter = DataGuideAdapter(profile)
        metadata = batch.model_dump(mode="json")
        metadata["profile"] = profile.model_dump(mode="json")
        metadata["format"] = extension.lower()
        fingerprint = {k: v for k, v in metadata.items() if k not in ("batch_id", "collected_at")}
        import_id = sha256(
            content + json.dumps(fingerprint, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        existing = self._get(import_id)
        if existing:
            return self._report(existing)
        capture = self.catalog.ingest_raw(
            f"{adapter.provider}:{import_id}", content, batch.collected_at
        )
        error = None
        facts_hash = None
        changed = 0
        try:
            incoming = self._normalize(
                adapter.parse(content, extension), profile, batch, base, capture
            )
            changed = len(incoming)
            if changed:
                facts_hash = self.catalog.objects.put_frame(incoming)
            status = "ready" if changed else "unchanged"
        except InputError as exc:
            status, error = "quarantined", str(exc)
        with self.catalog.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO file_import VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT DO NOTHING
            """,
                (
                    import_id,
                    adapter.provider,
                    batch.batch_id,
                    base.release_id,
                    capture,
                    Jsonb(metadata),
                    status,
                    Jsonb({"changed": changed, "error": error}),
                    facts_hash,
                ),
            )
        return self._report(self._get(import_id))

    @staticmethod
    def _normalize(rows, profile, batch, base: ReleasedDataset, capture):
        expected = set(product(batch.codes, batch.items, batch.periods))
        keys = [(row.code, row.item_code, row.period) for row in rows]
        if len(keys) != len(set(keys)) or set(keys) != expected:
            raise InputError("Duplicate, missing or unexpected rows for this batch")
        recorded = utc(batch.collected_at)
        history = base.fact_history()
        latest = (
            history.sort_values(["recorded_at", "source_revision", "available_at"])
            .drop_duplicates(LOGICAL_KEY, keep="last")
            .set_index(LOGICAL_KEY)
        )
        records = []
        seen = set()
        for row in rows:
            if row.value is None:
                raise InputError("Missing value in expected row; zero is accepted")
            if row.available_at is None or not row.evidence:
                raise InputError("Availability timestamp and evidence are required for release")
            period = pd.Timestamp(row.period, tz="UTC")
            available = utc(row.available_at)
            if not period <= available <= recorded:
                raise InputError("Expected period <= availability <= collection")
            security = base.resolve_identifier("DATAGUIDE", row.code, "security", period, recorded)
            if security is None:
                raise InputError(f"No DataGuide Security ID mapping: {row.code} at {row.period}")
            item = profile.items[row.item_code]
            key = security, item.field, period, item.statement_basis
            if key in seen:
                raise InputError("Multiple rows map to the same standard fact")
            seen.add(key)
            prior = latest.loc[key] if key in latest.index else None
            revision = 1
            if prior is not None:
                if prior.unit != item.unit:
                    raise InputError("Unit conflicts with previous version")
                if prior.value == row.value and prior.available_at == available:
                    continue
                if recorded <= prior.recorded_at or available <= prior.available_at:
                    raise InputError("Changed value conflicts with prior version timestamps")
                revision = int(prior.source_revision) + 1
            records.append(
                dict(
                    security_id=security,
                    field=item.field,
                    period_end=period,
                    statement_basis=item.statement_basis,
                    unit=item.unit,
                    available_at=available,
                    recorded_at=recorded,
                    source_revision=revision,
                    quality="B",
                    source_document=f"{capture}#{row.evidence}",
                    value=row.value,
                )
            )
        return pd.DataFrame(records, columns=FACT_COLUMNS)

    def inspect(self, import_id: str) -> dict:
        row = self._get(import_id)
        if row is None:
            raise ValueError("Unknown import")
        return row

    def publish(self, import_id: str) -> str:
        row = self.inspect(import_id)
        if row["status"] == "quarantined":
            raise ValueError("Import is quarantined")
        base = self.catalog.open(row["base_release_id"])
        active_id = self.catalog.active_id()
        if row["status"] == "unchanged":
            return base.release_id
        if active_id and row["capture_id"] in self.catalog.manifest(active_id).raw_captures:
            return active_id
        incoming = self.catalog.objects.read_frame(row["facts_hash"])
        history = base.fact_history()
        facts = pd.concat([history, incoming], ignore_index=True) if not history.empty else incoming
        return self.catalog.publish(
            base.prices,
            facts,
            (*base.manifest.raw_captures, row["capture_id"]),
            expected_parent=base.release_id,
        ).release_id
