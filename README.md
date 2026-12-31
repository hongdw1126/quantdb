# QuantDB

논문에 나온 투자 전략을 정해진 형식의 Research Card로 옮기고, 미리 만들어 둔 팩터와 매매 규칙을 조합해 백테스트하는 퀀트 리서치 파이프라인이다.

## 목적

투자 전략은 논문마다 다르지만 검증 절차는 데이터 준비, 시그널 계산, 종목 선정, 비중 결정, 체결, NAV 산출로 대체로 같다. 전략마다 코드를 새로 작성하면 같은 절차를 반복해서 구현해야 하고, 관리할 코드도 그만큼 늘어난다.

QuantDB는 공통 절차를 하나의 파이프라인으로 표준화하고, 전략별로 달라지는 요소를 교체 가능한 모듈로 분리한다. 목표는 다음과 같다.

- **개발 비용 절감**: 새 전략을 검증할 때 기존에 없는 데이터와 모듈만 추가한다.
- **모듈 재사용**: 한 논문에서 구현한 팩터와 비중 규칙을 다른 전략에도 사용한다.
- **유지보수 용이성**: 공통 로직을 한곳에서 관리해 수정 범위를 줄인다.

설계 배경과 주요 결정은 [프로젝트 소개](docs/project_overview.md)에 정리했다.

## 전체 구조

```mermaid
flowchart LR
    P["논문·리포트"] --> C["Research Card"]
    R["가격·재무·경기지표"] --> D["표준 데이터"]
    C --> S["전략 구성"]
    D --> S
    M["모듈<br/>Factor · Normalizer · Regime<br/>Selection · Weighting"] --> S
    S --> T["백테스트"]
    T --> O["NAV · 거래 내역 · 실행 기록"]
```

| 단계 | 역할 | 새 논문 추가 시 |
| --- | --- | --- |
| Research Card | 논문의 방법론을 JSON으로 정리한다 | 카드를 새로 쓴다 |
| 표준 데이터 | 출처가 다른 자료를 같은 모양의 표로 맞춘다 | 없는 자료만 추가한다 |
| 모듈 | 팩터, 종목 선정, 비중 계산을 각각 독립된 코드로 둔다 | 없는 모듈만 만든다 |
| 백테스트 | 정한 규칙대로 과거 데이터에서 매매해 본다 | 그대로 쓴다 |
| 실행 기록 | 사용한 카드, 데이터, 설정을 결과와 함께 남긴다 | 그대로 쓴다 |

## 핵심 특징

### Look-ahead bias 방지

전략에는 판단 시점까지 공개된 자료만 넘긴다(Point-in-Time). 나중에 수정된 경기지표도 당시 발표된 vintage로 계산한다. 미래 데이터를 바꿨을 때 과거의 시그널이 달라지지 않는지도 테스트한다.

### 원문에 없는 값의 구분

논문이 거래비용이나 체결 시점을 밝히지 않았으면 카드에 `null`로 적는다. 실행할 때 기본값을 썼다면 결과에 표시한다.

### 데이터 임의 대체 방지

논문과 맞는 데이터가 없으면 실행하지 않고 수집할 목록을 보여준다. 다른 데이터로 돌리려면 사용자가 직접 지정해야 한다.

### 모듈형 전략 구성

QuantLib의 객체 조합 방식을 참고해 전략의 각 요소를 따로 바꿀 수 있게 했다. 예를 들어 Equal Weight를 Inverse Volatility로 바꿀 때는 Weighting만 교체한다.

```python
inverse_vol = strategy.replace(weighting=InverseVolatility(sessions=60))
backtest.replace(strategy=inverse_vol).nav()
```

## 폴더 구조

### 전체 구성

```text
quantdb/
├── src/quantdb/      파이프라인 코드
├── data/             데이터 저장소
│   ├── raw/          출처별 수집 원본
│   ├── processed/    변환한 데이터(backtest/에 백테스트용 표준 표 저장)
│   └── fixtures/     테스트용 예제 데이터
├── configs/          실행 설정
│   ├── backtest/     백테스트 설정과 기본값
│   └── data/         원본을 표준 표로 바꾸는 자료 설명서
├── registry/         등록된 데이터와 모듈 목록
├── research/         연구 기록 양식
├── skills/           AI가 논문을 분석할 때 따르는 절차
├── artifacts/        실행 결과와 검토 보고서
├── tests/            단위·통합·회귀 테스트
└── docs/             프로젝트 소개와 Research Card 문서
```

실제 데이터와 실행 결과는 로컬에만 저장한다. 저장소에는 `data/fixtures/`의 예제 데이터만 포함한다.

### 파이프라인 코드

```text
src/quantdb/
├── data/                     데이터 수집과 조회
│   ├── ingestion/            출처별 원본 수집과 읽기(DataGuide, WRDS, OECD 등)
│   ├── preprocessing/        공개 시점과 vintage 처리
│   ├── storage/              PostgreSQL·Parquet 저장과 버전 관리
│   ├── catalog/              보유 데이터 목록과 전략 요구 조건 대조
│   ├── universe/             시점별 상장 종목 조회
│   ├── security_master/      종목 코드 변경 이력 관리
│   └── api/                  백테스트에 쓸 데이터 조회
├── alpha/                    투자 판단
│   ├── factors/              모멘텀, 이익 전망 변화율 등 팩터 계산
│   ├── operators/            팩터를 비교 가능한 점수로 변환
│   ├── signals/              팩터 점수 결합과 Regime 판단
│   └── selection/            점수에 따른 종목 선정
├── portfolio/                포트폴리오 구성
│   ├── weighting/            Equal Weight, Inverse Volatility, 시가총액 비중
│   └── rebalancing/          리밸런싱 일정
├── strategies/               팩터·종목 선정·비중 규칙을 합쳐 하나의 전략으로 구성
├── backtest/                 과거 데이터 매매 시뮬레이션
│   ├── execution/            체결 시점과 가격
│   ├── costs/                거래비용
│   └── vectorized/           일별 수익률과 비중 변화 계산
├── evaluation/performance/   성과지표
├── experiments/              실행 결과 저장과 입력·코드 버전 기록
├── pipelines/                단계별 실행 순서
│   └── paper_to_strategy/    논문 → Research Card → 전략 설정
├── core/                     공통 타입과 설정 검증
└── cli/                      명령줄 실행
```

개별 연구는 공용 코드를 가져다 쓴다. 공용 코드는 특정 연구에 의존하지 않는다.

## 구현 현황

| 단계 | 상태 |
| --- | --- |
| 논문 → Research Card | AI가 초안을 쓰고 프로그램이 형식을 검사한다 |
| Research Card → 전략 설정 → 백테스트 | 필요한 데이터와 모듈이 있으면 명령 하나로 실행된다 |
| 수집한 파일 → 표준 데이터 | 자료 설명서(YAML)를 쓰면 변환된다 |
| 부족한 데이터 자동 수집 | 수집 목록까지만 나온다 |
| 통계 검증 | 아직 연결하지 않았다 |

## 실행 방법

Python 3.12 이상이 필요하다. 아래 데모는 합성 데이터를 써서 외부 계정이나 DB 없이 돌아간다.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev,storage]"
.\.venv\Scripts\quant-research.exe demo --config configs/backtest/demo.yaml
```

실행이 끝나면 결과 폴더의 경로가 나온다. Research Card로 백테스트하는 명령은 `quant-research paper run <카드>`다. 카드와 실제 데이터는 저장소에 포함하지 않는다.

## 관련 문서

[프로젝트 소개](docs/project_overview.md) · [Research Card](docs/research_card/README.md)
