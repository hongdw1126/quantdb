"""검증된 개정을 보존하고 로컬 검색 목록을 갱신한다."""

import json
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile

import yaml

from .legacy import ResearchCardV1
from .models import Candidate, Extraction, ResearchCard


def unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def reject_number(value):
    raise ValueError(f"Non-finite number: {value}")


def read_json(path: Path):
    return json.loads(
        path.read_text(encoding="utf-8-sig"),
        object_pairs_hook=unique_pairs,
        parse_constant=reject_number,
    )


def encode(data) -> bytes:
    return (json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode()


def read_card(path: Path) -> ResearchCard | ResearchCardV1:
    raw = read_json(path)
    old = isinstance(raw, dict) and raw.get("schema_version") == "1.0.0"
    return (ResearchCardV1 if old else ResearchCard).model_validate(raw)


def layout(data, depth=0, width=100) -> str:
    """한 줄에 들어가는 묶음은 펼치지 않아 전략 조건을 한눈에 읽게 한다."""
    line = json.dumps(data, ensure_ascii=False, allow_nan=False)
    if not isinstance(data, dict | list) or not data or len(line) + 2 * depth <= width:
        return line
    pad = "  " * (depth + 1)
    if isinstance(data, dict):
        rows = [
            f"{json.dumps(k, ensure_ascii=False)}: {layout(v, depth + 1, width)}"
            for k, v in data.items()
        ]
    else:
        rows = [layout(v, depth + 1, width) for v in data]
    opening, closing = "{}" if isinstance(data, dict) else "[]"
    return opening + "\n" + ",\n".join(pad + r for r in rows) + "\n" + "  " * depth + closing


def encode_card(card: ResearchCard) -> bytes:
    """값이 없는 선택 항목은 생략한다. 원문 미기재는 provenance가 있는 null로 남는다."""

    def trim(origins):
        return {
            key: {k: v for k, v in o.items() if k in ("status", "evidence_ids") or v}
            for key, o in origins.items()
        }

    data = card.model_dump()
    for strategy, row in zip(card.strategies, data["strategies"], strict=True):
        for key, (value, required) in strategy.values().items():
            if value is None and not required and key not in strategy.provenance:
                *groups, name = key.split(".")
                node = row
                for group in groups:
                    if isinstance(node, list):
                        node = next(f for f in node if f["signal_id"] == group)
                    else:
                        node = node[group]
                node.pop(name)
    for rows in data.values():
        for row in rows if isinstance(rows, list) else []:
            if isinstance(row, dict) and "provenance" in row:
                origins = row.pop("provenance")
                if "id" in row:
                    row = drop_unset(row, origins)
                row["provenance"] = trim(origins)
    return (layout(data) + "\n").encode()


def drop_unset(row: dict, origins: dict) -> dict:
    for key in [k for k, v in row.items() if v is None and k not in origins]:
        row.pop(key)
    return row


def replace(path: Path, data: bytes, verify=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        temp = Path(tmp.name)
        tmp.write(data)
    try:
        if verify:
            verify(read_json(temp))
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def fingerprint(candidate: Candidate | ResearchCard | ResearchCardV1) -> str:
    data = candidate.model_dump(
        exclude={"run_id", "reviews", "revision_id", "parent_revision_id", "extraction"}
    )
    return sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def search_entry(card: ResearchCard, path: Path, digest: str):
    def keys(values):
        return sorted(set(filter(None, values)))

    return {
        **card.metadata.model_dump(exclude={"evidence_ids"}),
        "revision": card.revision_id,
        "path": path.as_posix(),
        "fingerprint": digest,
        "asset_classes": keys(a for u in card.universe for a in u.asset_classes),
        "data": keys(d.canonical_name or d.original_name for d in card.data_requirements),
        "observation_frequency": keys(d.frequency for d in card.data_requirements),
        "signals": [
            {
                "id": s.id,
                "name": s.name,
                "factor": s.factor,
                "operators": s.operators,
                "signal_frequency": s.frequency,
            }
            for s in card.signals
        ],
        "strategies": [
            {
                "id": s.id,
                "name": s.name,
                "signal_ids": s.signal_ids,
                "roles": s.roles,
                "universe_ids": s.universe.universe_ids,
                "rebalance": s.rebalancing.model_dump(include={"frequency", "day"}),
            }
            for s in card.strategies
        ],
        "sources": [s.sha256 for s in card.sources],
    }


def publish(root: Path, candidate: Candidate, extraction: Extraction) -> Path:
    registry = root / "registry/research_cards.yaml"
    registry.parent.mkdir(parents=True, exist_ok=True)
    lock = registry.with_suffix(".lock")
    with lock.open("x"):
        pass
    try:
        return publish_locked(root, registry, candidate, extraction)
    finally:
        lock.unlink()


def publish_locked(
    root: Path, registry: Path, candidate: Candidate, extraction: Extraction
) -> Path:
    # 동일 논문이어도 부록 또는 원문이 바뀌면 독립 판본으로 보존한다.
    edition = sha256(encode([s.sha256 for s in candidate.sources])).hexdigest()[:20]
    key = f"{candidate.metadata.paper_id}-{edition}"
    base = root / "data/research/research_cards" / candidate.metadata.document_type / key
    manifest = base / "manifest.json"
    previous = manifest.read_bytes() if manifest.exists() else None
    history = read_json(manifest) if previous else {"current": None, "revisions": []}
    index = yaml.safe_load(registry.read_text(encoding="utf-8")) if registry.exists() else {}
    if not isinstance(index, dict):
        raise ValueError("Invalid research registry")
    if key in index and not previous:
        raise ValueError("Missing existing manifest")
    digest = fingerprint(candidate)
    revisions = history["revisions"]
    same = bool(revisions and revisions[-1]["fingerprint"] == digest)
    revision = history["current"] if same else f"v{len(revisions) + 1:03}"
    if revision != f"v{len(revisions) + int(not same):03}":
        raise ValueError("Invalid manifest revision")
    path = base / "revisions" / revision / "research_card.json"
    if same:
        card = read_card(path)
        if fingerprint(card) != digest or card.revision_id != revision:
            raise ValueError("Stored revision has changed")
    else:
        if path.exists():
            raise FileExistsError(path)
        card = ResearchCard(
            **candidate.model_dump(exclude={"reviews"}),
            revision_id=revision,
            parent_revision_id=history["current"],
            extraction=extraction,
        )
        history["current"] = revision
        revisions.append(
            {"revision": revision, "fingerprint": digest, "path": path.relative_to(base).as_posix()}
        )

    entry = search_entry(card, path.relative_to(root), digest)
    if same and index.get(key) == entry:
        return path
    index[key] = entry
    updated = yaml.safe_dump(index, allow_unicode=True, sort_keys=False).encode()
    if not same:
        replace(path, encode_card(card), ResearchCard.model_validate)
    try:
        if not same:
            replace(manifest, encode(history))
        replace(registry, updated)
    except OSError:
        if not same:
            if previous is None:
                manifest.unlink(missing_ok=True)
            else:
                replace(manifest, previous)
            path.unlink(missing_ok=True)
        raise
    return path
