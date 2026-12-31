from pathlib import Path
from uuid import uuid4

import pandas as pd
import pytest

from quantdb.data.storage.backend import ObjectStore, PostgresStore, database_url


def test_parquet_and_duckdb(tmp_path):
    store = ObjectStore(tmp_path)
    frame = pd.DataFrame({"id": [2, 1], "price": [1.25, 3.5]})
    digest = store.put_frame(frame)
    assert store.put_frame(frame) == digest
    pd.testing.assert_frame_equal(store.read_frame(digest), frame)
    pd.testing.assert_frame_equal(
        store.query_frame(digest, "SELECT * FROM dataset ORDER BY id"),
        frame.sort_values("id").reset_index(drop=True),
    )


@pytest.fixture
def db():
    url = database_url(Path.cwd())
    if not url:
        pytest.skip("QUANTDB_DATABASE_URL is not configured")
    schema = "test_" + uuid4().hex
    store = PostgresStore(url, schema)
    try:
        store.migrate()
        yield store
    finally:
        store.drop_test_schema()


def test_migration_is_repeatable(db):
    assert db.migrate() == ()
    assert db.health()["database"]


def test_security_master_history(db):
    first = pd.Timestamp("2024-01-02T00:00Z")
    changed = pd.Timestamp("2024-02-01T00:00Z")
    delisted = pd.Timestamp("2024-03-01T00:00Z")
    identity = db.register_listing("Fixture issuer", "equity", "KRW", "XKRX", first, first)
    assert (
        db.register_listing(
            "Fixture issuer", "equity", "KRW", "XKRX", first, first, identity=identity
        )
        == identity
    )
    db.set_identifier("KRX", "000001", "listing", identity.listing_id, first, first)
    db.change_listing_code("KRX", "000001", "000002", identity.listing_id, changed, changed)
    db.change_listing_code("KRX", "000001", "000002", identity.listing_id, changed, changed)
    for provider, kind, target in [
        ("DataGuide", "listing", identity.listing_id),
        ("OpenDART", "entity", identity.entity_id),
        ("ISIN", "security", identity.security_id),
    ]:
        db.set_identifier(provider, "FIXTURE", kind, target, first, first)
        assert db.resolve_identifier(provider, "FIXTURE", kind, first, changed) == target
    db.set_listing_status(identity.listing_id, False, delisted, delisted)
    assert db.resolve_identifier("KRX", "000001", "listing", first, delisted) == identity.listing_id
    assert db.resolve_identifier("KRX", "000001", "listing", changed, delisted) is None
    assert (
        db.resolve_identifier("KRX", "000002", "listing", changed, delisted) == identity.listing_id
    )
    assert db.universe(changed, delisted) == [identity]
    assert db.universe(delisted, delisted) == []


def test_release_reproduces_inputs_and_rejects_bad_publication(db, tmp_path):
    from quantdb.alpha.signals.composite import calculate_signals
    from quantdb.core import AsOfQuery, Settings
    from quantdb.data.api.synthetic import synthetic_dataset
    from quantdb.data.storage.releases import ReleaseCatalog

    source = synthetic_dataset()
    start = pd.Timestamp("2024-01-01T00:00Z")
    for identity in source.identities:
        db.register_listing(
            identity.entity_id,
            identity.asset_class,
            identity.currency,
            identity.exchange,
            start,
            start,
            identity=identity,
        )
    catalog = ReleaseCatalog(db, ObjectStore(tmp_path))
    raw = catalog.ingest_raw("fixture", b"fixture bytes", start)
    assert catalog.ingest_raw("fixture", b"fixture bytes", start) == raw
    capture = catalog.raw_capture(raw)
    assert (capture.source, capture.collected_at) == ("fixture", start)
    assert catalog.objects.read(capture.object_hash) == b"fixture bytes"
    v1 = catalog.publish(source.prices, source.facts, (raw,))
    assert catalog.publish(source.prices, source.facts, (raw,)).release_id == v1.release_id
    loaded = catalog.open(v1.release_id)
    pd.testing.assert_frame_equal(loaded.prices, source.prices)
    for decision, recorded in [
        ("2024-01-09T00:00Z", "2024-02-01T00:00Z"),
        ("2024-01-10T03:00Z", "2024-01-10T05:00Z"),
        ("2024-01-10T03:00Z", "2024-01-11T03:00Z"),
    ]:
        original = AsOfQuery(pd.Timestamp(decision), pd.Timestamp(recorded), source.release_id)
        pinned = AsOfQuery(original.decision_at, original.recorded_as_of, v1.release_id)
        columns = ["security_id", "field", "value"]

        def sorted_facts(frame):
            return frame[columns].sort_values(columns[:2]).reset_index(drop=True)

        pd.testing.assert_frame_equal(
            sorted_facts(loaded.facts_as_of(pinned)), sorted_facts(source.facts_as_of(original))
        )
    assert not calculate_signals(loaded, Settings(dataset_release_id=v1.release_id)).frame.empty
    bad = source.prices.assign(close=-1)
    with pytest.raises(ValueError, match="price"):
        catalog.publish(bad, source.facts, (raw,))
    assert catalog.active_id() == v1.release_id
    v2 = catalog.publish(source.prices, source.facts.assign(value=source.facts.value * 2), (raw,))
    assert v1.release_id != v2.release_id
    assert v1.prices_hash == v2.prices_hash
    assert catalog.active_id() == v2.release_id
    pd.testing.assert_frame_equal(catalog.open(v1.release_id).prices, source.prices)
    catalog.activate(v1.release_id)
    assert catalog.active_id() == v1.release_id

    import psycopg

    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        broken_facts = source.facts.copy()
        broken_facts.loc[0, "security_id"] = "missing"
        catalog.publish(source.prices, broken_facts, (raw,))
    assert catalog.active_id() == v1.release_id

    later = pd.Timestamp("2024-02-01T00:00Z")
    db.set_listing_status(source.identities[0].listing_id, False, later, later)
    assert len(db.universe(later, later)) == 2
    assert len(catalog.open(v1.release_id).universe(later, later)) == 3

    with pytest.raises(ValueError, match="checksum"):
        catalog.objects.path(v1.prices_hash).write_bytes(b"corrupt")
        catalog.activate(v2.release_id)
    assert catalog.active_id() == v1.release_id


def test_release_gate_rejects_mixed_close_times(db, tmp_path):
    from quantdb.data.api.synthetic import synthetic_dataset
    from quantdb.data.storage.releases import ReleaseCatalog

    source = synthetic_dataset()
    prices = source.prices.copy()
    prices.loc[0, "close_at"] = prices.loc[0, "close_at"].replace(minute=40)
    with pytest.raises(ValueError, match="close"):
        ReleaseCatalog(db, ObjectStore(tmp_path)).publish(prices, source.facts, ("unused",))


def test_dataguide_stages_changes_and_quarantines_partial_batches(db, tmp_path):
    from quantdb.data.api.synthetic import synthetic_dataset
    from quantdb.data.ingestion.dataguide.adapter import ImportProfile
    from quantdb.data.ingestion.dataguide.ingest import Batch, DataGuideIngest
    from quantdb.data.storage.releases import ReleaseCatalog

    source = synthetic_dataset()
    start = pd.Timestamp("2023-01-01T00:00Z")
    for identity in source.identities:
        db.register_listing(
            identity.entity_id,
            identity.asset_class,
            identity.currency,
            identity.exchange,
            start,
            start,
            identity=identity,
        )
    db.set_identifier("DataGuide", "000007", "security", "S1", start, start)
    catalog = ReleaseCatalog(db, ObjectStore(tmp_path))
    raw = catalog.ingest_raw("fixture", b"baseline", start)
    base = catalog.publish(source.prices, source.facts, (raw,))
    profile = ImportProfile.model_validate(
        {
            "columns": {
                "code": "Ticker",
                "item": "Item",
                "period": "Period",
                "value": "Value",
                "available": "Published",
                "evidence": "Evidence",
            },
            "items": {
                "FIX": {
                    "field": "book_value_per_share",
                    "unit": "KRW/share",
                    "statement_basis": "consolidated",
                }
            },
        }
    )
    manager = DataGuideIngest(catalog)
    params = dict(
        batch_id="first",
        base_release_id=base.release_id,
        mode="backfill",
        data_type="financial",
        collected_at="2024-03-01T00:00:00Z",
        codes=["000007"],
        items=["FIX"],
        periods=["2023-12-31"],
    )
    batch = Batch.model_validate(params)
    header = b"Ticker,Item,Period,Value,Published,Evidence\n"
    row = b"000007,FIX,2023-12-31,0,2024-02-01T00:00:00Z,fixture\n"
    good = manager.stage(header + row, ".csv", profile, batch)
    assert good.status == "ready" and good.changed == 1
    assert manager.stage(header + row, ".csv", profile, batch) == good
    assert catalog.active_id() == base.release_id
    first = manager.publish(good.import_id)
    assert first != base.release_id
    assert manager.publish(good.import_id) == first

    params.update(
        base_release_id=first,
        mode="incremental",
        batch_id="update",
        collected_at="2024-04-01T00:00:00Z",
    )
    update = Batch.model_validate(params)
    unchanged = manager.stage(header + row, ".csv", profile, update)
    assert unchanged.status == "unchanged"
    newrow = row.replace(b",0,", b",25,").replace(b"2024-02-01T", b"2024-03-20T")
    revised = manager.stage(header + newrow, ".csv", profile, update)
    assert revised.changed == 1
    partial = Batch.model_validate(dict(params, codes=["000007", "000008"]))
    rejected = manager.stage(header + newrow, ".csv", profile, partial)
    assert rejected.status == "quarantined"
    with pytest.raises(ValueError, match="quarantined"):
        manager.publish(rejected.import_id)
    assert catalog.active_id() == first
    second = manager.publish(revised.import_id)
    assert second != first
    assert 0 in catalog.open(first).fact_history().value.tolist()
    assert 25 in catalog.open(second).fact_history().value.tolist()
    invalid = manager.stage(b"broken", ".xlsx", profile, update)
    assert invalid.status == "quarantined"
    unknown = Batch.model_validate(dict(params, codes=["000008"]))
    missing_mapping = manager.stage(
        header + row.replace(b"000007", b"000008"), ".csv", profile, unknown
    )
    assert missing_mapping.status == "quarantined"
    assert "Security ID" in missing_mapping.error
    null_value = manager.stage(header + row.replace(b",0,", b",,"), ".csv", profile, update)
    assert null_value.status == "quarantined"
    assert "Missing value" in null_value.error
    no_pit = manager.stage(header + row.replace(b",fixture", b","), ".csv", profile, update)
    assert no_pit.status == "quarantined"
    assert "evidence" in no_pit.error
    stale = manager.stage(
        header + row.replace(b",0,", b",90,").replace(b"2024-02-01T", b"2024-03-21T"),
        ".csv",
        profile,
        update,
    )
    assert stale.status == "ready"
    with pytest.raises(ValueError, match="Active release changed"):
        manager.publish(stale.import_id)
    assert catalog.active_id() == second
    assert catalog.objects.read(catalog.raw_capture(invalid.capture_id).object_hash) == b"broken"
