import json
from unittest.mock import Mock

import pytest

pytest.importorskip("awscrt")
pytest.importorskip("wrds")
pytest.importorskip("boto3")
import pyarrow as pa

from quantdb.data.ingestion.wrds import archive


def test_resume_before_manifest(tmp_path):
    path = tmp_path / "data.parquet"
    archive.pq.write_table(pa.table({"value": [1, None]}), path, compression="zstd")
    sha, crc = archive.checksums(path)
    manifest = dict(rows=2, sha256=sha, source_schema="optionm_all", source_table="sample")
    (tmp_path / "manifest.json").write_text(json.dumps(manifest))
    s3 = Mock()
    info = dict(ContentLength=path.stat().st_size, Metadata={"sha256": sha}, ChecksumCRC64NVME=crc)
    s3.head_object.return_value = info
    archive.publish(s3, tmp_path, "test")
    s3.upload_file.assert_not_called()
    body = s3.put_object.call_args.kwargs["Body"]
    s3.get_object.return_value = {"Body": Mock(read=Mock(return_value=body))}
    assert archive.completed(s3, "test", "sample")
    info["ChecksumCRC64NVME"] = "invalid"
    with pytest.raises(ValueError, match="S3 integrity"):
        archive.completed(s3, "test", "sample")
    path.write_bytes(b"broken")
    with pytest.raises(ValueError, match="Local integrity"):
        archive.publish(s3, tmp_path, "test")


def test_priority_keeps_catalog_and_newest_quotes_first(tmp_path):
    from quantdb.data.ingestion.wrds.table_export import TableCollector

    tables = ("secprd", "secprd2024", "opprcd1996", "vsurfd2025", "opprcd2025", "securd1")
    original = TableCollector("optionm_all", tmp_path, tables)
    plan = archive.create_priority_plan(original)
    assert original.tables == tables
    assert plan.tables == (
        "opprcd2025",
        "opprcd1996",
        "vsurfd2025",
        "secprd2024",
        "secprd",
        "securd1",
    )
