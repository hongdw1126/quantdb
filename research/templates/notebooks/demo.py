# %%
# VS Code 대화형 창에서 CLI와 같은 연구 함수를 실행한다.
from pathlib import Path

from quantdb.core import load_settings
from quantdb.pipelines.demo import run_demo

# 작업 디렉터리가 다르면 프로젝트 루트를 지정한다.
project_root = Path.cwd()
settings = load_settings(project_root / "configs" / "backtest" / "demo.yaml")
# %%
output = run_demo(settings, project_root)
print(output)
