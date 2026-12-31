"""Archive a named WRDS snapshot, committing each verified table separately."""

import argparse
import base64
import hashlib
import json
import os
from dataclasses import replace
from datetime import date
from pathlib import Path

import boto3
import pyarrow.parquet as pq
from awscrt.checksums import crc64nvme
from boto3.s3.transfer import TransferConfig
from botocore.exceptions import ClientError

from .connection import create_connection, load_credentials
from .table_export import create_table_collector

BUCKET = os.getenv("QUANTDB_ARCHIVE_BUCKET", "quantdb-sydney-ulqt1i79a7")
REGION = os.getenv("QUANTDB_ARCHIVE_REGION", "ap-southeast-2")
ROOT = Path(__file__).resolve().parents[5]


def create_storage():
    session = boto3.Session(profile_name=os.getenv("QUANTDB_ARCHIVE_PROFILE", "quantdb"), region_name=REGION)
    s3 = session.client("s3")
    if s3.head_bucket(Bucket=BUCKET)["BucketRegion"] != REGION:
        raise ValueError("Unexpected S3 region")
    return s3


def checksums(path):
    digest = hashlib.sha256()
    crc = 0
    with path.open("rb") as src:
        while chunk := src.read(8 * 1024**2):
            digest.update(chunk)
            crc = crc64nvme(chunk, crc)
    return digest.hexdigest(), base64.b64encode(crc.to_bytes(8, "big")).decode()


def head(s3, key):
    try:
        return s3.head_object(Bucket=BUCKET, Key=key, ChecksumMode="ENABLED")
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "404":
            return None
        raise


def verify(info, manifest):
    if not info or (
        info["ContentLength"] != manifest["bytes"]
        or info.get("ChecksumCRC64NVME") != manifest["crc64nvme"]
        or info["Metadata"].get("sha256") != manifest["sha256"]
    ):
        raise ValueError("S3 integrity mismatch; inspect snapshot before retrying")


def completed(s3, prefix, table):
    try:
        obj = s3.get_object(Bucket=BUCKET, Key=prefix + "/manifest.json")
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "NoSuchKey":
            return False
        raise
    manifest = json.loads(obj["Body"].read())
    if manifest["source_table"] != table or manifest["source_schema"] != "optionm_all":
        raise ValueError("Snapshot source mismatch")
    verify(head(s3, prefix + "/data.parquet"), manifest)
    return True


def publish(s3, folder, prefix):
    path = folder / "data.parquet"
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    sha, crc = checksums(path)
    if sha != manifest["sha256"] or pq.read_metadata(path).num_rows != manifest["rows"]:
        raise ValueError("Local integrity mismatch")
    manifest.update(bytes=path.stat().st_size, crc64nvme=crc)
    key = prefix + "/data.parquet"
    info = head(s3, key)
    if info is None:
        s3.upload_file(
            str(path),
            BUCKET,
            key,
            ExtraArgs={"ChecksumCRC64NVME": crc, "Metadata": {"sha256": sha}},
            Config=TransferConfig(preferred_transfer_client="classic"),
        )
        info = head(s3, key)
    verify(info, manifest)
    s3.put_object(
        Bucket=BUCKET,
        Key=prefix + "/manifest.json",
        Body=json.dumps(manifest, indent=2).encode(),
        ContentType="application/json",
        IfNoneMatch="*",
    )


def create_priority_plan(plan):
    """Keep the full catalog, starting with contract quotes, newest year first."""
    families = (
        "opprcd",
        "vsurfd",
        "secprd",
        "stdopd",
        "opvold",
        "hvold",
        "opprcbr",
        "borrate",
        "fwdprd",
        "vsurfbr",
        "stdopbr",
        "zerocd",
    )
    ranks = {name: i for i, name in enumerate(families)}

    def priority(table):
        annual = table[-4:].isdigit()
        family = table[:-4] if annual else table
        year = int(table[-4:]) if annual else 0
        return ranks.get(family, len(ranks)), family, -year

    return replace(plan, tables=tuple(sorted(plan.tables, key=priority)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", required=True)
    parser.add_argument("--stage", type=Path, required=True)
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--table", action="append")
    selection.add_argument("--all", action="store_true")
    parser.add_argument("--priority", action="store_true")
    parser.add_argument(
        "--stop-before",
        type=date.fromisoformat,
        help="Do not start tables on or after this local date",
    )
    parser.add_argument("--upload", action="store_true", help="Otherwise list tables only")
    args = parser.parse_args()
    if not args.snapshot.replace("-", "").isalnum() or not args.stage.is_absolute():
        parser.error("Use a dated snapshot label and an absolute staging directory")
    credentials = load_credentials(ROOT / ".env")
    if not all(credentials):
        parser.error("WRDS credentials missing in .env")
    s3 = create_storage()
    with create_connection(*credentials) as db:
        plan = create_table_collector(db, "optionm_all", args.stage, tuple(args.table or ()))
        if args.priority:
            plan = create_priority_plan(plan)
            print("Priority:", len(plan.tables), plan.tables[:4], flush=True)
        for table in plan.tables:
            if args.stop_before and date.today() >= args.stop_before:
                print("Reached stop date", flush=True)
                break
            prefix = f"raw/wrds/optionm_all/{args.snapshot}/{table}"
            if not args.upload:
                print(prefix)
                continue
            if completed(s3, prefix, table):
                print("Verified, skipping", table, flush=True)
                continue
            folder = args.stage / args.snapshot / table
            created_here = not folder.exists()
            if args.stop_before and date.today() >= args.stop_before:
                break
            replace(plan, root=folder.parent, tables=(table,)).collect(db)
            publish(s3, folder, prefix)
            if not completed(s3, prefix, table):
                raise ValueError("Missing remote manifest")
            if created_here:
                (folder / "data.parquet").unlink()
                (folder / "manifest.json").unlink()
                folder.rmdir()
            print("Verified", prefix, flush=True)


if __name__ == "__main__":
    main()
