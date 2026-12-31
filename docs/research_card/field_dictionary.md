# ResearchCard 필드 사전과 확장 후보

현재 필드와 필수 여부는 [2.0.0 발행 스키마](research_card.schema.json)에서 확인한다. 아래 표는 확장 후보까지 포함한다. 발행본에는 run_id만 두고 쪽별 검토와 파싱 내역은 실행별 coverage.json에 보관한다. 전처리 단계의 id 자체가 출력 참조다. 시점·비중·제약은 원문 표현을 보존하는 문자열로 두며 체결 달력을 생성하지 않는다.

시그널 하나의 입력을 찾으려면 signals의 input_ids에서 출발해 전처리 출력이나 data_requirements의 ID를 따라간다. 아래의 필드 목록은 후보이며 모든 값이 해당 논문에 존재해야 한다는 뜻은 아니다.

## 시간 규칙

시점 필드에는 원문 표현과 확인된 기준점, 상대 오프셋, 단위, 세션 내 시각, 달력과 시간대만 기록한다. 원문에서 알 수 없는 값은 null로 둔다. observation_at은 관측 기준, disclosed_at은 공개, available_at은 이용 가능 시점이다. signals의 signal_at은 산출, decision_at은 판단, effective_at은 효력 발생 시점이며 strategies의 execution.order_time과 execution.execution_time은 주문과 체결 시점이다. 문서 발행일 metadata.published_at과 개별 데이터의 공개 시각을 구분한다.

## 표기 규칙

ID는 카드 내에서 유일한 문자열이며 표기와 연결되더라도 이름 변경에 따라 달라지지 않는다. 단일 참조는 _id, 여러 참조는 _ids로 끝낸다. 날짜는 원문의 정밀도를 유지한다. 연도만 있는 경우 1월 1일을 만들어 넣지 않는다. 시각은 현지 시간대와 거래 세션을 별도 기록한다. 기간은 값·단위·시작 및 종료 포함 여부·거래일 달력을 구분한다. 금액은 원통화 기본 단위, 비율은 소수로 저장한다. 수치는 값과 단위를 한 번만 기록하며 raw_value를 별도로 두지 않는다. reported_value도 이 규칙을 따른다. 원문 표기와 배율은 evidence가 가리키는 셀과 머리글에서 확인한다.

|영역|필드 후보|의미|
|---|---|---|
|최상위|schema_version, revision_id, parent_revision_id|형식 버전과 내용 개정을 구분한다.|
|metadata|paper_id, title, authors[], journal, publisher, published_at, doi, url, language, document_version, categories[]|논문과 판본의 서지정보를 관리한다. 인덱스에서 가져온 값의 출처를 기록한다.|
|sources[]|source_id, source_type, sha256, url, page_count|본문과 같은 판본의 부록을 파일별로 식별한다.|
|extraction|run_id, parser_version, model, prompt_version, processed_at, pages[], status|추출 과정의 상태다. 페이지에는 source_id, page, parse_status, review_status, chunk_ids, error, text_hash를 둔다.|
|research|purpose, background, mechanism, hypotheses[], difference, findings[], contribution|저자의 가설과 발견을 분리한다.|
|universe[]|id, role, countries, exchanges, asset_classes, security_types, eligible, inclusion, exclusion, liquidity, size, price, listing_age, membership_as_of, delisting, breakpoint_universe_id|학습·분석·투자·분위수 기준 모집단을 구분한다.|
|data_requirements[]|id, canonical_name, original_name, description, kind, provider, dataset, table, field, dtype, frequency, period, lookback, unit, currency, disclosed_at, available_at, required, purpose, depends_on_ids|original_name과 description은 원문 변수와 정의다. canonical_name은 공급사 독립적인 표준명 후보이며 정의가 모호하면 null이다. provider·dataset·table·field에는 원문에서 확인한 출처만 기록한다.|
|preprocessing[]|id, order, operation, scope, input_ids, output_ids, parameters, lag, as_of, missing_policy|분할·배당, 단순·로그 수익률, 거래일 정렬, 주기 변환, 시계열·횡단면 결측, 이상치·윈저화, 표준화·순위, 산업·규모 중립화, 통화 변환을 단계별로 기록한다.|
|signals[]|id, factor_id, name, rationale, category, axis, input_ids, formula_text, latex, symbols, expression, expression_note, operators, lookback, skip, window, frequency, signal_at, decision_at, effective_at, direction, ranking, normalization, component_weights, parameters, depends_on_ids|factor_id는 논문 내부 개념을 뜻한다. 공용 레지스트리 대응은 별도다. 횡단면·시계열과 복합 신호를 구분한다.|
|strategies[]|strategy_id, name, roles, universe, factors[], regime, signal, portfolio, rebalancing, execution, description, selection_basis|카드 맨 앞에 두는 실행 조건이다. [예시와 읽는 법](README.md#카드는-이렇게-생겼다)을 따른다. 정해진 항목에 담지 못한 방법은 description에 적는다.|
|strategies[].execution|order_time, execution_time, execution_price, transaction_cost_bps, cost_basis|비용은 bp로 적고 편도·왕복과 부과 대상을 cost_basis에 적는다.|
|backtest[]|id, strategy_id, period, sample_role, data_frequency, signal_frequency, overrides, slippage, market_impact, shortable, borrow_cost, dividend, delisting, cash_interest, fx, leverage, benchmark, tradability|표본 안팎과 실제 체결을 분리한다. 비용은 bp·비율, 편도·왕복과 부과 대상을 명시한다. 주기와 보유 기간의 변경분은 overrides에 기록한다.|
|evaluation[]|id, backtest_ids, period, return_basis, metrics, annualization, benchmark, tables, figures|단순·로그·누적, 월 PnL, CAGR, 변동성, Sharpe, Sortino, MDD, Calmar, 정보비율, 추적오차와 회전율의 정의를 기록한다.|
|statistical_tests[]|id, method, sample, dependent, independent, controls, hypothesis, estimator, standard_errors, lag, significance, parameters|OLS, 패널, 팩터 회귀, Fama–MacBeth, IPCA, bootstrap과 Newey–West 표준오차를 분리한다.|
|robustness[]|id, base_analysis_id, method, varied_parameters, sample, comparison, target_ids|민감도, 부분표본, 시장 간 비교, 비용, OOS, 순차 검증, 다중검정, 위약 검정을 구분한다.|
|replication_targets[]|id, table, figure, panel, row, column, strategy_id, backtest_id, statistical_test_id, metric, reported_value, unit, sample, return_basis, t_stat, p_value|원문 표 셀이나 그래프의 비교 대상이다. 후속 실험값·오차 허용폭을 섞지 않는다.|
|limitations[]|id, origin, category, description, evidence_ids|저자 진술과 검토자 의견을 분리하고 데이터·방법·구현 한계를 구분한다.|
|unresolved_questions[]|id, path, reason, alternatives, affected_ids, evidence_ids|미기재·상충·해석 차이·구현 선택을 구분한다. 영향받는 대상 ID를 연결하고 실행 차단 여부는 feasibility.json에서 목표별로 판단한다.|
|evidence[]|id, paper_id, source_id, page, printed_page, section, equation, table, figure, appendix, footnote, block_id, span, bbox, source_hash|원본 쪽과 영역, 정규화 전 텍스트의 범위를 추적한다.|
|각 개체의 provenance|필드명 → status, evidence_ids, actor, derivation, input_refs|개체 내부의 실제 필드명으로 값을 연결한다. 도출 전제는 개체 ID와 필드명으로 참조한다. 일반 설명은 개체 단위로 근거를 묶는다.|

값이 없는 경우의 의미는 추출 규칙을 따른다. 경제적 가설이나 원문 조건을 한 문장으로만 저장하면 단위와 실행 시점을 자동 검증할 수 없으므로 핵심 조건은 개별 필드로 둔다.
