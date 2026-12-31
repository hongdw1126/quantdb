"""CRSP 수정주가 조회 SQL과 일별 주식·종목·지수 이력 수집 대상을 정의한다."""

# CRSP 일별 가격(USD/주). 음수 PRC는 매수·매도 호가 평균을 뜻한다.
# CFACPR로 주식분할 등 가격 조정 사건을 반영한다. 현금배당 재투자는 제외한다.
DAILY_PRICES_SQL = """
with prices as (
    select
        d.date as trade_date,
        d.permno,
        d.permco,
        d.openprc,
        d.prc,
        d.cfacpr,
        d.prc < 0 as close_is_quote,
        case when d.openprc > 0 and d.cfacpr > 0
             then d.openprc / d.cfacpr end as adjusted_open,
        case when d.prc <> 0 and d.cfacpr > 0
             then abs(d.prc) / d.cfacpr end as adjusted_close,

        exists (
            select 1
            from crsp.msp500list s
            where s.permno = d.permno
              and s.start <= d.date
              and (s.ending is null or s.ending >= d.date)
        ) as sp500,
        exists (
            select 1
            from crsp.stocknames n
            where n.permno = d.permno
              and n.namedt <= d.date
              and (n.nameenddt is null or n.nameenddt >= d.date)
              and n.exchcd = 3
              and n.shrcd in (10, 11)
        ) as nasdaq_common
    from crsp.dsf d
    where d.date between %(start)s and %(end)s
)
select *
from prices
where sp500 or nasdaq_common
order by trade_date, permno
"""


RAW_SCHEMA = 'crsp'
# 일별 주식 CIZ, 종목 정보 이력, S&P 500 구성 이력, 기업·종목 연결 이력.
RAW_TABLES = ("dsf_v2", "stksecurityinfohist", "msp500list", "ccmxpf_lnkhist")
