"""패키지 이전 후 기존 호출 경로와 실행 기록을 검증한다."""

from importlib.metadata import distribution
from pathlib import Path

from quantdb.cli.main import main
from quantdb.core import Settings
from quantdb.experiments.tracking.hashes import source_digests


def test_only_canonical_package_is_shipped():
    scripts = distribution("quant-research").entry_points.select(
        group="console_scripts", name="quant-research"
    )
    assert len(scripts) == 1
    assert next(iter(scripts)).load() is main
    source = Path(__file__).resolve().parents[2] / "src"
    assert not (source / "quant_research.py").exists()
    assert not (source / "quantdb/_compat").exists()


def test_demo_hashes_cover_the_library():
    hashes = source_digests()
    assert "alpha/factors/characteristics.py" in hashes
    assert "portfolio/weighting/equal.py" in hashes
    assert "experiments/runner/demo.py" in hashes
    assert "evaluation/performance/metrics.py" in hashes
    assert Path(Settings().output_dir).parts[0] == "artifacts"
