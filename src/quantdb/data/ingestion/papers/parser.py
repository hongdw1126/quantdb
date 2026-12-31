"""PDF 원본과 물리 페이지를 식별한다. 문서의 지시문은 실행하지 않는다."""

from hashlib import sha256
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, PositiveInt

Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Identifier = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}$")]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Source(Record):
    source_id: Identifier
    source_type: Literal["main", "appendix"]
    sha256: Digest
    page_count: PositiveInt


class Block(Record):
    block_id: int
    bbox: list[float]
    text: str


class Page(Record):
    source_id: Identifier
    page: PositiveInt
    rotation: int
    blocks: list[Block]
    text_hash: Digest
    parse_status: Literal["TEXT", "EMPTY", "UNREADABLE", "ERROR"]
    error: str | None


class PdfParser:
    def __init__(self):
        import pymupdf

        self.pdf = pymupdf
        self.version = f"pymupdf-{pymupdf.__version__}/blocks-2"

    def parse(self, path: Path, source_id: str, *, appendix=False) -> tuple[Source, list[Page]]:
        raw = path.read_bytes()
        if b"%PDF-" not in raw[:1024]:
            raise ValueError("PDF header missing")
        try:
            document = self.pdf.open(stream=raw, filetype="pdf")
        except self.pdf.FileDataError as exc:
            raise ValueError("Cannot open damaged PDF") from exc
        with document as doc:
            if doc.needs_pass or doc.is_repaired:
                raise ValueError("Encrypted or damaged PDF")
            source = Source(
                source_id=source_id,
                source_type="appendix" if appendix else "main",
                sha256=sha256(raw).hexdigest(),
                page_count=len(doc),
            )
            pages = []
            for index in range(len(doc)):
                rotation, error, blocks = 0, None, []
                try:
                    page = doc[index]
                    rotation = page.rotation
                    blocks = [
                        Block(block_id=b[5], bbox=list(b[:4]), text=b[4])
                        for b in page.get_text("blocks")
                        if b[6] == 0 and b[4].strip()
                    ]
                    status = "TEXT"
                    if not blocks:
                        # 글자가 없는 스캔과 도표를 빈 페이지로 승인하지 않는다.
                        pixels = page.get_pixmap(colorspace=self.pdf.csGRAY, alpha=False)
                        # 흰 바탕 사각형은 반올림 때문에 255가 아니라 254로 그려질 수 있다.
                        status = "EMPTY" if min(pixels.samples) >= 254 else "UNREADABLE"
                except (RuntimeError, ValueError) as exc:
                    error = str(exc) or type(exc).__name__
                    status = "ERROR"
                content = "\n".join(b.model_dump_json() for b in blocks)
                pages.append(
                    Page(
                        source_id=source_id,
                        page=index + 1,
                        rotation=rotation,
                        blocks=blocks,
                        text_hash=sha256(content.encode()).hexdigest(),
                        parse_status=status,
                        error=error,
                    )
                )
        return source, pages


def create_document_parser(name: str = "pdf") -> PdfParser:
    if name != "pdf":
        raise ValueError(f"Unsupported document parser: {name}")
    return PdfParser()
