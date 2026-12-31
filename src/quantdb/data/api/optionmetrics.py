"""검증된 OptionMetrics 판본에서 한 표를 연다."""

import os

import boto3
import pyarrow.fs as fs
import pyarrow.parquet as pq

from quantdb.data.ingestion.wrds.archive import BUCKET, REGION, completed, create_storage


def open_table(table: str, snapshot: str = "2026-12-24") -> pq.ParquetFile:
    prefix = f"raw/wrds/optionm_all/{snapshot}/{table}"
    if not completed(create_storage(), prefix, table):
        raise FileNotFoundError(f"Incomplete snapshot: {prefix}")
    creds = (
        boto3.Session(profile_name=os.getenv("QUANTDB_ARCHIVE_PROFILE", "quantdb"))
        .get_credentials()
        .get_frozen_credentials()
    )
    storage = fs.S3FileSystem(
        region=REGION,
        access_key=creds.access_key,
        secret_key=creds.secret_key,
        session_token=creds.token,
    )
    return pq.ParquetFile(f"{BUCKET}/{prefix}/data.parquet", filesystem=storage)
