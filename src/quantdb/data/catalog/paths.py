"""이전 실행의 manifest를 수정하지 않고 현재 저장 위치를 찾는다."""

from pathlib import Path


def observation_path(provider: str, run_id: str) -> Path:
    category = "alternative" if provider == "upbit" else "macro"
    return Path("data/processed") / category / provider / run_id / "observations.csv"


def current_path(relative: Path) -> Path:
    """이전 프로젝트 기준 상대경로를 현행 경로로 해석한다."""
    parts = relative.parts
    if parts[:2] == ("data", "market") and len(parts) >= 3:
        if parts[2] == "checks":
            return Path("data/research/market", *parts[2:])
        if len(parts) == 5 and parts[-1] == "observations.csv":
            return observation_path(parts[2], parts[3])
        return Path("data/raw", *parts[2:])
    if parts[:2] == ("data", "dataguide"):
        if parts[2:3] == ("universes",):
            return Path("data/reference/security_master/dataguide", *parts[2:])
        if parts[2:3] == ("datasets",) and relative.suffix == ".csv":
            group = "prices" if "adjusted_close" in relative.name else "fundamentals"
            return Path("data/processed", group, *parts[1:])
        return Path("data/raw", *parts[1:])
    aliases = {
        ("data", "research_cards"): "data/research/research_cards",
        ("data", "phase2-fixture"): "data/fixtures/phase2",
        ("artifacts", "paper_extraction"): "artifacts/runs/paper_extraction",
        ("artifacts", "feasibility"): "artifacts/reports/feasibility",
    }
    if parts[:2] in aliases:
        return Path(aliases[parts[:2]], *parts[2:])
    return relative


def local_path(root: Path, relative: str) -> Path:
    root = root.resolve()
    # 이전 MCP 세션의 디렉터리 연결을 따라가기 전 원래 상대경로를 유지한다.
    source = (root / relative).absolute()
    path = source.resolve()
    if not path.is_relative_to(root) or not source.is_relative_to(root):
        raise ValueError(f"Outside project: {relative}")
    if not path.exists():
        path = (root / current_path(source.relative_to(root))).resolve()
        if not path.is_relative_to(root):
            raise ValueError(f"Outside project: {relative}")
    return path
