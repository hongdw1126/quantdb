"""Compustat 분기 재무 조회 SQL과 분기·연간 재무 원본 테이블을 정의한다."""

# Compustat North America 연결 분기 재무제표. 결산일 기준으로 종목 소속을 확인한다.
QUARTERLY_FUNDAMENTALS_SQL = """
with financials as (
    select
        f.gvkey,             -- Compustat 기업 ID
        f.datadate,          -- 분기 결산일
        f.rdq,               -- 분기 실적 발표일
        f.fyearq,            -- 회계연도
        f.fqtr,              -- 회계 분기
        f.curcdq,            -- 보고 통화

        f.saleq,             -- 분기 매출
        f.oiadpq,            -- 감가상각 후 분기 영업이익
        f.niq,               -- 분기 순이익

        f.atq,               -- 총자산
        f.ltq,               -- 총부채
        f.seqq,              -- 주주자본

        f.oancfy,            -- 회계연도 누계 영업현금흐름
        f.capxy,             -- 회계연도 누계 설비투자

        l.lpermno as permno  -- CRSP 종목 ID
    from comp.fundq f
    join crsp.ccmxpf_lnkhist l on l.gvkey = f.gvkey
      and (l.linkdt is null or l.linkdt <= f.datadate)
      and (l.linkenddt is null or l.linkenddt >= f.datadate)
      and l.linktype in ('LC', 'LU')
      and l.linkprim in ('P', 'C')
    where f.datadate between %(start)s and %(end)s
      and f.indfmt = 'INDL'
      and f.datafmt = 'STD'
      and f.popsrc = 'D'
      and f.consol = 'C'
),

tagged as (
    select
        f.*,
        exists (
            select 1
            from crsp.msp500list s
            where s.permno = f.permno
              and s.start <= f.datadate
              and (s.ending is null or s.ending >= f.datadate)
        ) as sp500,
        exists (
            select 1
            from crsp.stocknames n
            where n.permno = f.permno
              and n.namedt <= f.datadate
              and (n.nameenddt is null or n.nameenddt >= f.datadate)
              and n.exchcd = 3
              and n.shrcd in (10, 11)
        ) as nasdaq_common
    from financials f
)

select *
from tagged
where sp500 or nasdaq_common
order by datadate, gvkey, permno
"""


RAW_SCHEMA = 'comp'
RAW_TABLES = ('fundq', 'funda')
