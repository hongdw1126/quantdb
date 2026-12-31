"""실행 결과를 완성된 폴더로 한 번에 기록한다."""

import json
import tempfile
from collections.abc import Mapping
from pathlib import Path

import pandas as pd

from quantdb.experiments.tracking.hashes import digest


def save_run(output: Path, frames: Mapping[str, pd.DataFrame], summary: Mapping) -> Path:
    """임시 폴더에서 작성한 뒤 이름을 바꾸므로 중단된 실행이 완료본처럼 남지 않는다."""
    if output.exists():
        raise FileExistsError(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        stage = Path(temp) / "result"
        stage.mkdir()
        for name, frame in frames.items():
            frame.to_csv(stage / f"{name}.csv", index=False)
        hashes = {path.name: digest(path) for path in sorted(stage.iterdir())}
        (stage / "summary.json").write_text(
            json.dumps(
                {**summary, "artifact_sha256": hashes},
                indent=2,
                ensure_ascii=False,
                allow_nan=False,
                default=str,
            ),
            encoding="utf-8",
        )
        stage.rename(output)
    return output
