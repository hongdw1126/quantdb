"""PDF 준비와 Codex 후보 검증·발행의 진입점."""

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from pydantic import TypeAdapter, ValidationError

from quantdb.data.ingestion.papers.parser import (
    Identifier,
    Page,
    PdfParser,
    Source,
    create_document_parser,
)

from .models import Candidate, Extraction, ResearchCard
from .storage import encode, publish, read_json, replace
from .validation import check_pages

VERSION = "2.0.0"
PROMPT = "paper-analysis-3"


def export_schema(directory: Path) -> Path:
    for name, model in (("candidate", Candidate), ("research_card", ResearchCard)):
        replace(directory / f"{name}.schema.json", encode(model.model_json_schema()))
    return directory


def create_extractor(name="codex"):
    if name == "codex":
        return Candidate.model_validate
    if name == "recorded":
        # 고정한 발행본을 테스트용 후보로 재생할 때 실행 메타데이터를 제외한다.
        def replay(raw):
            if isinstance(raw, dict) and "revision_id" in raw:
                raw = {k: v for k, v in raw.items() if k in Candidate.model_fields}
            return Candidate.model_validate(raw)

        return replay
    raise ValueError(f"Unknown extractor: {name}")


class PaperPipeline:
    def __init__(self, root: Path, parser: PdfParser, extractor: str):
        self.root = root.resolve()
        self.parser = parser
        self.model = extractor
        self.extract = create_extractor(extractor)
        self.runs = self.root / "artifacts/runs/paper_extraction"

    def parse(self, paths):
        sources, pages = [], []
        for n, path in enumerate(paths):
            source, items = self.parser.parse(
                path, "main" if not n else f"appendix-{n}", appendix=n > 0
            )
            sources.append(source)
            pages.extend(items)
        if len({s.sha256 for s in sources}) != len(paths):
            raise ValueError("Duplicate PDF")
        return sources, pages

    def identify(self, source: Source):
        manifest = self.root / "data/references/manifest.jsonl"
        if manifest.exists():
            import json

            for line in manifest.read_text(encoding="utf-8-sig").splitlines():
                if not line.strip():
                    continue
                entry = json.loads(line)
                if entry.get("sha256") == source.sha256:
                    return {
                        "paper_id": entry["id"],
                        "document_type": "broker_reports"
                        if entry.get("category") == "broker_reports"
                        else "papers",
                        "title": entry.get("title"),
                        "url": entry.get("source_url"),
                        "publisher": entry.get("publisher"),
                        "published_at": entry.get("published_at"),
                    }
        return {"paper_id": "pdf-" + source.sha256[:20]}

    def prepare(self, paths: list[Path]) -> Path:
        if not paths:
            raise ValueError("Supply main PDF")
        paths = [(self.root / p).resolve() for p in paths]
        sources, pages = self.parse(paths)
        run_id = uuid4().hex
        run = self.runs / run_id
        meta = self.identify(sources[0])
        run.mkdir(parents=True)
        inputs = {
            "paths": [
                p.relative_to(self.root).as_posix() if p.is_relative_to(self.root) else str(p)
                for p in paths
            ],
            "parser": self.parser.version,
            "model": self.model,
            "prompt": PROMPT,
            "paper_id": meta["paper_id"],
            "sources": [s.model_dump() for s in sources],
        }
        replace(run / "inputs.json", encode(inputs))
        replace(run / "pages.json", encode([p.model_dump() for p in pages]))
        reviews = [
            {
                "source_id": p.source_id,
                "page": p.page,
                "text_hash": p.text_hash,
                "review_status": "PENDING",
                "note": "",
            }
            for p in pages
        ]
        draft = {k: [] for k in Candidate.model_fields}
        draft.update(
            schema_version=VERSION,
            run_id=run_id,
            metadata=meta,
            research={},
            reviews=reviews,
            sources=inputs["sources"],
        )
        replace(run / "partial_card.json", encode(draft))
        self.report(run, pages, reviews, "DRAFT", [p.error for p in pages if p.error])
        return run

    @staticmethod
    def report(run, pages, reviews, status, errors, output=None):
        review_map = {(r["source_id"], r["page"]): r for r in reviews}
        rows = [
            {
                "source_id": p.source_id,
                "page": p.page,
                "parse_status": p.parse_status,
                "review_status": review_map.get((p.source_id, p.page), {}).get(
                    "review_status", "MISSING"
                ),
                "note": review_map.get((p.source_id, p.page), {}).get("note"),
                "text_hash": p.text_hash,
                "error": p.error,
            }
            for p in pages
        ]
        replace(run / "coverage.json", encode({"status": status, "pages": rows, "output": output}))
        replace(run / "errors.json", encode(errors))

    def finish(self, run_id: str, *, issue: bool) -> Path:
        run = self.runs / TypeAdapter(Identifier).validate_python(run_id)
        if not run.is_dir():
            raise ValueError("Unknown run")
        reviews = []
        pages = []
        try:
            settings = read_json(run / "inputs.json")
            if (settings["parser"], settings["model"], settings["prompt"]) != (
                self.parser.version,
                self.model,
                PROMPT,
            ):
                raise ValueError("Parser, extractor or prompt changed. Prepare a new run.")
            sources, pages = self.parse([self.root / p for p in settings["paths"]])
            if not sources or [s.model_dump() for s in sources] != settings["sources"]:
                raise ValueError("Original PDF changed")
            if TypeAdapter(list[Page]).validate_python(read_json(run / "pages.json")) != pages:
                raise ValueError("Page snapshot changed")
            raw = read_json(run / "partial_card.json")
            if isinstance(raw, dict) and isinstance(raw.get("reviews"), list):
                from .models import Review

                for row in raw["reviews"]:
                    try:
                        reviews.append(Review.model_validate(row).model_dump())
                    except ValidationError:
                        continue
            candidate = self.extract(raw)
            if (
                candidate.run_id != run_id
                or candidate.sources != sources
                or candidate.metadata.paper_id != settings["paper_id"]
            ):
                raise ValueError("Run, source or paper ID mismatch")
            check_pages(candidate, pages)
            output = None
            if issue:
                extraction = Extraction(
                    parser_version=self.parser.version,
                    model=self.model,
                    prompt_version=PROMPT,
                    processed_at=datetime.now(UTC).isoformat(),
                    status="VALIDATED",
                )
                output = publish(self.root, candidate, extraction)
        except (ValueError, OSError, KeyError, TypeError) as exc:
            errors = (
                exc.errors(include_input=False, include_context=False, include_url=False)
                if isinstance(exc, ValidationError)
                else [str(exc)]
            )
            self.report(run, pages, reviews, "PARTIAL" if pages else "FAILED", errors)
            raise
        self.report(
            run,
            pages,
            reviews,
            "VALIDATED",
            [],
            output.relative_to(self.root).as_posix() if output else None,
        )
        return output or run / "coverage.json"


def create_research_pipeline(root: Path, *, parser="pdf", extractor="codex") -> PaperPipeline:
    return PaperPipeline(root, create_document_parser(parser), extractor)
