"""실행 결과와 입력 및 코드의 해시를 저장한다."""

import json
import platform
from dataclasses import asdict
from datetime import datetime, timezone
from hashlib import sha256
from importlib.metadata import version
from pathlib import Path
from uuid import uuid4

import pandas as pd

from quantdb.core import BacktestResult, DatasetRelease, PortfolioTarget, Settings, SignalFrame
from quantdb.data.api.synthetic import SyntheticDataset
from quantdb.experiments.tracking.hashes import digest, source_digests


def save_demo(
    settings: Settings,
    project_root: Path,
    data: SyntheticDataset,
    signals: SignalFrame,
    targets: PortfolioTarget,
    result: BacktestResult,
) -> Path:
    """입력·결과·설정을 같은 실행 ID로 기록한다."""
    run_id = uuid4().hex
    base = Path(settings.output_dir)
    output = (base if base.is_absolute() else project_root / base) / run_id
    output.mkdir(parents=True, exist_ok=False)
    frames = {
        "input_prices": data.prices,
        "input_facts": data.facts,
        "identities": pd.DataFrame([asdict(x) for x in data.identities]),
        "signals": signals.frame,
        "targets": targets.frame,
        "nav": result.nav,
        "weights": result.weights,
        "trades": result.trades,
    }
    for name, frame in frames.items():
        frame.to_parquet(output / f"{name}.parquet", index=False)
    config = settings.model_dump()
    canonical = json.dumps(config, sort_keys=True, separators=(",", ":"))
    (output / "config.json").write_text(canonical, encoding="utf-8")
    source_hashes = source_digests()
    release = DatasetRelease(
        settings.dataset_release_id,
        "synthetic_dataset() deterministic fixture; fictional, no vendor data",
        True,
        {
            f"{n}.parquet": digest(output / f"{n}.parquet")
            for n in ["input_prices", "input_facts", "identities"]
        },
    )
    summary = dict(
        run_id=run_id,
        created_at=datetime.now(timezone.utc).isoformat(),
        dataset_release=asdict(release),
        config=config,
        config_sha256=sha256(canonical.encode()).hexdigest(),
        code_sha256=source_hashes,
        git_commit=None,
        environment={
            "python": platform.python_version(),
            **{
                n: version(n)
                for n in ["quant-research", "pandas", "numpy", "pyarrow", "pydantic", "PyYAML"]
            },
        },
        metrics=result.metrics,
        artifact_sha256={p.name: digest(p) for p in output.iterdir()},
        assumptions=[
            "SYNTHETIC ONLY; fixture quality A is not vendor PIT certification",
            "25bp per_side is provisional; round_trip divides by two per side",
            "daily close decision -> next session open execution; close valuation",
            "KRW long-only, no corporate actions, cash earns zero; no terminal liquidation",
            "price return, no benchmark, no tax/borrow/spread added separately",
            "PostgreSQL and DuckDB not connected; filesystem only",
        ],
    )
    (output / "summary.json").write_text(
        json.dumps(summary, indent=2, allow_nan=False), encoding="utf-8"
    )
    return output


def __getattr__(name: str):
    # 이전 공개 import만 지연 해석한다. 신규 실행은 pipelines.demo가 조율한다.
    if name == "run_demo":
        from quantdb.pipelines.demo import run_demo

        return run_demo
    raise AttributeError(name)
