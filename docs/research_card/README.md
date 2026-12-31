# 리서치 카드

리서치 페이퍼를 읽고 **원문과 동일한 방법론**을 정해진 양식(JSON)으로 옮긴 기록이다. 카드만 보고도 어떤 데이터로 무엇을 계산해 언제 사고파는지 파악하고, 그대로 백테스트할 수 있게 하는 것이 목적이다.

```text
논문 PDF → 리서치 카드 → 전략 설정(YAML) → 백테스트 → 원문 수치와 비교
           원문 내용만      빠진 조건을 보완
```

카드에서 전략 설정 초안을 만드는 데까지 자동이다. 원문에 없는 값은 연구자가 채운다. 백테스트 결과와 원문 수치의 자동 비교는 아직 구현하지 않았다.

## 전략은 최대 세 개를 담는다

논문에 전략이 여러 개면 아래 역할로 고른다. 역할 이름은 카드의 `strategies[].roles`에 적는다.

| 역할 | 고르는 기준 | papers-004의 예 |
|---|---|---|
| `original` | 저자가 제안한 가장 기본 전략 | Regime-NCO (Proposed) |
| `best_reported` | 원문에서 같은 조건으로 비교한 전략 중 Sharpe가 가장 높은 전략 | Regime-NCO Adaptive δ = 0.10 |
| `alternative` | 그 외 비교할 가치가 있는 전략 하나 | Equal Weight (1/N) |

- 논문에 있는 만큼만 담는다. 세 개를 채우려고 전략을 만들지 않는다.
- 기본 전략의 Sharpe가 가장 높으면 한 전략에 두 역할을 함께 적는다.
- 표본 기간, 비용이나 수익률 기준이 다른 Sharpe끼리는 비교하지 않는다. Sharpe가 없으면 논문의 주평가 지표를 쓰고 그 사실을 `selection_basis`에 남긴다.
- 전략마다 전체 조건을 따로 적는다. 다른 전략의 조건을 물려받았다고 가정하지 않는다.

`best_reported`는 논문이 이미 결과를 본 표본에서 가장 좋았던 전략이다. 앞으로도 좋다는 근거로 쓰지 않는다.

## 원문에 없는 내용은 채우지 않는다

논문에 매매 시점이나 비용이 없으면 카드에는 미기재로 남긴다. 실행에 필요한 값은 전략 설정에서 정하고 [기본값](../../configs/backtest/defaults.yaml)을 썼는지 직접 정했는지 결과에 표시한다. 이렇게 나눠야 결과가 원문과 다를 때 논문의 방법과 우리가 정한 조건 중 어디서 차이가 났는지 찾을 수 있다.

## 카드는 이렇게 생겼다

전략이 맨 앞에 온다. 아래는 대신증권 ETF Tour Guide ③ 카드의 최고 성과 전략에서 출처를 뺀 부분이다.

```json
{
  "strategy_id": "dual_eps",
  "roles": ["best_reported"],
  "universe": {"universe_ids": ["sectors", "tbill"], "market": "KR", "asset_class": "equity_sector_index", "count": 20},
  "factors": [{"signal_id": "eps_change", "type": "eps_revision", "field": "eps", "lookback": 6, "skip": 0, "unit": "month", "formula": "EPS[t] / EPS[t-6] - 1"}],
  "regime": {"signal_id": "regime", "type": "rising", "series": ["cli"], "compare": "previous_month", "data_timing": null, "risk_off_asset": "US_TBILL_1_3M"},
  "signal": {"method": "top_n", "count": 5},
  "portfolio": {"type": "long_only", "weighting": null},
  "rebalancing": {"frequency": "monthly", "day": 10, "signal_date": null},
  "execution": {"order_time": null, "execution_time": null, "execution_price": null, "transaction_cost_bps": 50.0, "cost_basis": null}
}
```

- `null`은 원문에서 값을 정할 수 없거나 해당하지 않는다는 뜻이다. 이유는 같은 전략의 `provenance`에 `portfolio.weighting`처럼 경로로 적는다.
- 팩터가 여러 개면 `factors`에 나열하고 혼합 비율을 `weight`에 적는다. 투자금 비중이 아니다.
- `signal_id`, `field`, `series`, `universe_ids`는 카드 뒤쪽의 상세 설명을 가리킨다.
- 순서는 전략, 서지정보, 신호, 데이터, 유니버스, 백테스트, 원문 성과, 미해결 질문, 근거 쪽수다.
- 쪽별 검토 기록은 카드에 없다. 카드의 `run_id`로 `artifacts/runs/paper_extraction/<run_id>/coverage.json`을 연다.

## 카드가 전략 설정으로 이어지는 방식

카드의 모든 전략을 원문이 명시한 데이터로 실행한다. 맞는 자료가 없으면 수집할 목록을 알린다.

```powershell
.\.venv\Scripts\quant-research.exe paper run pdf-6b638045f5f93dd3a2fd
```

1. 전략의 부품이 읽는 표를 모으고 [보유한 자료 목록](../../registry/backtest_tables/index.yaml)에서 찾는다. 시장, 자산, 종목 수와 위험 회피 자산이 원문과 어긋나지 않는 자료만 고른다. 없으면 수집할 데이터와 공급처를 출력하고 그 전략은 실행하지 않는다.
2. 전략 조건을 설정 파일로 옮긴다. 원문에 없어 정한 내용은 `assumptions`에 남긴다. 현재 기간은 보유한 자료 전체를 쓴다.
3. 정할 값이 남지 않은 전략만 백테스트한다. 나머지는 없는 자료와 `src`에 구현할 기능을 출력한다.

전략별 설정, 가정과 결과는 `artifacts/runs/cards/<논문 ID>/<실행 ID>/report.json`에서 확인한다. 파이프라인을 시험하려고 다른 자료로 대신할 때만 `--data kr_sector_etf`를 붙인다. 원문과 다른 점은 가정으로 남는다. 새 자료는 변환 명령으로 등록한다.

한 전략만 설정 초안으로 받아 고칠 수도 있다. 전략은 ID나 역할 이름으로 고른다.

```powershell
.\.venv\Scripts\quant-research.exe paper draft <카드 ID> --strategy best_reported --output configs/backtest/my_strategy.yaml
.\.venv\Scripts\quant-research.exe backtest --config configs/backtest/my_strategy.yaml
```

첫 명령은 정해야 할 항목과 파일 경로를 출력한다. 모두 정하기 전에는 둘째 명령이 남은 항목을 알리고 중단한다. 이미 있는 파일은 덮어쓰지 않는다.

| 초안의 표시 | 뜻 | 할 일 |
|---|---|---|
| `직접 정해야 함` | 원문에 없고 기본값도 없다. `src`에 기능이 없을 때도 쓴다. | 값을 채우거나 기능을 구현한다. |
| `unresolved` | 원문의 조건을 그대로 옮기지 못했다. | 같은 뜻인지 확인해 `assumptions`로 옮기거나 기능을 구현한다. |
| `assumptions` | 단위 환산처럼 옮기면서 정한 내용이다. | 받아들일 수 있는지 읽는다. |
| `기본값` 주석 | 합의한 [기본값](../../configs/backtest/defaults.yaml)을 쓴다. | 원하면 직접 적어 바꾼다. |


`type`, `method`와 `weighting`은 registry에 있는 이름을 우선 쓴다.

| 카드의 전략 항목 | 전략 설정 | 예 |
|---|---|---|
| `universe` | `universe` | 국내 섹터 ETF 20개 |
| `factors` | `factors` | `price_momentum`, 12개월, 최근 1개월 제외 |
| `regime` | `regime`, `fallback` | `rising`, KODEX 단기채권 |
| `signal` | `normalize`, `selection` | `rank`, `top_n` 5개 |
| `portfolio.weighting` | `weighting` | `equal` |
| `rebalancing` | `rebalance` | 매월 10일 → `day: 10` |
| `execution` | `cost`, 체결 규칙 | 50bp |
| `replication_targets` | 결과 비교 | 원문 표의 Sharpe와 CAGR |

`src`에 해당 기능이 없으면 비슷한 것으로 바꾸지 않는다. 필요한 기능을 보고하고 구현한 뒤 이어 간다.

발행한 카드는 `data/research/research_cards`에 있고 목록은 research_cards.yaml에서 찾는다.
