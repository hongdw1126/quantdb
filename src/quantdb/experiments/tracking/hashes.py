"""실험에 사용한 파일과 코드의 SHA-256을 계산한다."""

from hashlib import sha256
from pathlib import Path


def digest(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def source_digests() -> dict[str, str]:
    source_root = Path(__file__).resolve().parents[2]
    return {
        p.relative_to(source_root).as_posix(): digest(p) for p in sorted(source_root.rglob("*.py"))
    }
