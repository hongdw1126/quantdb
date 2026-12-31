"""DataGuide 파일의 적재 준비, 검증 결과 조회, 릴리스 발행 명령을 실행한다."""

import json
from dataclasses import asdict

import yaml

from quantdb.data.ingestion.dataguide.adapter import ImportProfile
from quantdb.data.ingestion.dataguide.ingest import Batch, DataGuideIngest
from quantdb.data.storage.backend import ObjectStore, open_data_backend
from quantdb.data.storage.releases import ReleaseCatalog


def run_dataguide(args) -> int:
    root = args.project_root.resolve()
    db = open_data_backend("postgres", root)
    importer = DataGuideIngest(ReleaseCatalog(db, ObjectStore(root / args.object_root)))
    if args.action == "stage":
        profile = ImportProfile.model_validate(
            yaml.safe_load(args.profile.read_text(encoding="utf-8"))
        )
        batch = Batch.model_validate(yaml.safe_load(args.batch.read_text(encoding="utf-8")))
        report = importer.stage(args.file.read_bytes(), args.file.suffix, profile, batch)
        print(json.dumps(asdict(report), ensure_ascii=False))
        return 2 if report.status == "quarantined" else 0
    if args.action == "inspect":
        print(json.dumps(importer.inspect(args.import_id), ensure_ascii=False, default=str))
    else:
        print(json.dumps({"release_id": importer.publish(args.import_id)}))
    return 0
