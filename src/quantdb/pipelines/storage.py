"""PostgreSQL 마이그레이션을 적용하거나 합성 데이터로 릴리스와 백테스트를 검증한다."""

import json
from dataclasses import asdict
from pathlib import Path

import pandas as pd

from quantdb.core import Settings
from quantdb.data.api.synthetic import SyntheticDataset
from quantdb.data.storage.backend import ObjectStore, PostgresStore, database_url, open_data_backend
from quantdb.data.storage.releases import ReleaseCatalog
from quantdb.pipelines.demo import run_top_equal


def run_storage(action: str, root: Path) -> str:
    if action == "migrate":
        db = open_data_backend("postgres", root)
        return json.dumps({"database": db.health(), "applied": db.migrate()})
    if action != "fixture":
        raise ValueError("Unknown storage action")
    url = database_url(root)
    if not url:
        raise ValueError("QUANTDB_DATABASE_URL is required")
    db = PostgresStore(url, "quantdb_fixture")
    db.migrate()
    data: SyntheticDataset = open_data_backend("synthetic", root)
    catalog = ReleaseCatalog(db, ObjectStore(root / "data/fixtures/phase2"))
    start = pd.Timestamp("2024-01-01T00:00Z")
    for identity in data.identities:
        db.register_listing(
            identity.entity_id,
            identity.asset_class,
            identity.currency,
            identity.exchange,
            start,
            start,
            identity=identity,
        )
    raw = json.dumps(
        {
            "prices": data.prices.to_json(orient="records", date_format="iso"),
            "facts": data.facts.to_json(orient="records", date_format="iso"),
            "identities": [asdict(identity) for identity in data.identities],
        },
        sort_keys=True,
    ).encode()
    capture = catalog.ingest_raw("synthetic-v2 fixture", raw, start)
    manifest = catalog.publish(data.prices, data.facts, (capture,))
    release = catalog.open(manifest.release_id)
    settings = Settings(dataset_release_id=release.release_id, size_weight=1 / 3)
    _, _, result = run_top_equal(release, settings)
    return json.dumps({"release_id": release.release_id, "nav_rows": len(result.nav)})
