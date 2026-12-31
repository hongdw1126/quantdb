"""합성 응답과 로컬 재실행만 검사한다. 외부 API와 DB를 호출하지 않는다."""

import json
from datetime import date
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError

import numpy as np
import pandas as pd
import pytest

from quantdb.data.ingestion import ecb, ojk, upbit
from quantdb.pipelines import market_data as market

JAN = date(2025, 1, 31)
FX = b"""KEY,FREQ,CURRENCY,CURRENCY_DENOM,EXR_TYPE,EXR_SUFFIX,TIME_PERIOD,OBS_VALUE,OBS_STATUS,UNIT,UNIT_MULT
EXR.D.IDR.EUR.SP00.A,D,IDR,EUR,SP00,A,2025-01-31,16000,A,IDR,0
EXR.D.USD.EUR.SP00.A,D,USD,EUR,SP00,A,2025-01-31,1.25,A,USD,0
EXR.D.CNY.EUR.SP00.A,D,CNY,EUR,SP00,A,2025-01-31,8,A,CNY,0
"""
CANDLE = dict(
    market="IDR-BTC",
    candle_date_time_utc="2025-01-01T00:00:00",
    first_day_of_period="2025-01-01",
    timestamp=1738367999000,
    opening_price=10,
    high_price=12,
    low_price=8,
    trade_price=11,
    candle_acc_trade_volume=2,
    candle_acc_trade_price=21,
)


def test_rates_direction_and_target_holidays():
    rates = ecb.parse_rates(FX)
    assert rates.idr_per_cny.iloc[0] == 2000
    assert rates.idr_per_usd.iloc[0] == 12800
    sessions = ecb.reference_dates(date(2025, 4, 17), date(2025, 4, 22))
    assert list(sessions.day) == [17, 22]


@pytest.mark.parametrize(
    "payload",
    [
        FX.replace(b",8,A,CNY", b",8,A,USD"),
        FX + FX.splitlines(keepends=True)[1],
        FX.replace(b",A,USD,0", b",A,USD,2"),
    ],
)
def test_rate_contract(payload):
    with pytest.raises(ValueError):
        ecb.parse_rates(payload)


def test_no_forward_or_backfill():
    next_day = FX.splitlines()[1].replace(b"2025-01-31", b"2025-02-03")
    frame = ecb.parse_rates(FX + next_day)
    assert pd.isna(frame.idr_per_cny.iloc[-1])
    assert frame.idr_per_cny.iloc[0] == 2000
    assert market.quality(frame, frame.index)["status"] == "QUALITY_FAILED"


def test_exchange_candle_is_month_close():
    assert "to=2025-02-01T00" in upbit.candles_url(JAN, JAN)
    frame = upbit.parse_candles(json.dumps([CANDLE]).encode())
    assert frame.index[0].date() == JAN
    assert frame.close.iloc[0] == 11
    assert frame.volume_btc.iloc[0] == 2


@pytest.mark.parametrize(
    "change",
    [
        dict(market="BTC-IDR"),
        dict(trade_price=13),
        dict(timestamp=1738368000000),
        dict(first_day_of_period="2025-01-02"),
    ],
)
def test_reject_wrong_exchange_data(change):
    with pytest.raises(ValueError):
        upbit.parse_candles(json.dumps([dict(CANDLE, **change)]).encode())


def test_ojk_table_identity_and_decimal_styles():
    equity = """PERKEMBANGAN INDEKS
Periode IHSG LQ45 JII
2025 7.000,00 1.234,56 100,00
Januari 7.000,00 1.234,56 100,00
30 Des - 3 Jan 7.000,00 888,10 100,00
31 Jan 7.000,00 1.234,56 100,00"""
    bond = """INDOBex Total Return
Composite Government Corporate
2025 456.1234 345.0010 500.1111
Januari 456.1234 345.0010 500.1111
31 Jan 456.1234 345.0010 500.1111"""
    assert ojk.table_rows(equity, JAN, False)["Januari"] == 1234.56
    assert ojk.table_rows(bond, JAN, True)["Januari"] == 345.001
    assert ojk.index_level("1,234.56") == 1234.56
    with pytest.raises(ValueError):
        ojk.table_rows(bond.replace("Total Return", "Clean Price"), JAN, True)
    with pytest.raises(ValueError):
        ojk.table_rows(equity.replace("LQ45", "ETF"), JAN, False)
    with pytest.raises(ValueError):
        ojk.table_rows(bond.replace("345.0010", "321.0000", 1), JAN, True)


def test_ojk_overlapping_reports_must_agree(monkeypatch):
    def report(raw, key):
        return pd.DataFrame(
            {"lq45_close": [float(raw)], "indobexg_tr": [3.0]}, index=pd.to_datetime([JAN])
        )

    monkeypatch.setattr(ojk, "parse_report", report)
    assert len(ojk.monthly_indices({"a": b"4", "b": b"4"}, JAN, JAN)) == 1
    with pytest.raises(ValueError, match="Conflicting"):
        ojk.monthly_indices({"a": b"4", "b": b"5"}, JAN, JAN)


def test_ojk_prior_year_uses_annual_row_and_preserves_price_basis():
    import pymupdf

    with pymupdf.open() as doc:
        pages = {
            1: "31 Januari 2025",
            16: "PERKEMBANGAN INDEKS\nPeriode IHSG LQ45 JII",
            22: "INDOBex Total Return\nComposite Government Corporate",
        }
        for n in range(1, 23):
            page = doc.new_page()
            if n in pages:
                text = pages[n]
                if n != 1:
                    text += f"\n2024 3,00 {n},25 8,00\n2025 2,00 {n},75 9,00"
                    text += f"\nJanuari 2,00 {n},75 9,00\n31 Jan 2,00 {n},75 9,00"
                page.insert_text((50, 50), text)
        raw = doc.tobytes()
    frame = ojk.parse_report(raw, "2025-01-31")
    assert frame.index.strftime("%Y-%m-%d").tolist() == ["2024-12-31", "2025-01-31"]
    assert frame["indobexg_tr"].tolist() == [22.25, 22.75]
    assert frame["lq45_close"].tolist() == [16.25, 16.75]
    with pytest.raises(ValueError, match="cover"):
        ojk.parse_report(raw, "2024-12-27")
    with pytest.raises(ValueError, match="PDF"):
        ojk.parse_report(b"<html>access denied</html>", "2025-01-31")


def test_month_label_does_not_create_trade_on_missing_day():
    raw = json.dumps([dict(CANDLE, timestamp=1738281599000)]).encode()
    df = upbit.parse_candles(raw)
    q = market.quality(df, pd.to_datetime([JAN]))
    assert q["review"]["last_trade_before_month_end"] == ["2025-01-30T23:59:59.000000Z"]
    df["turnover_idr"] = 50
    assert market.quality(df, df.index)["status"] == "QUALITY_FAILED"


def test_partial_month_or_unverified_archive_is_rejected():
    with pytest.raises(ValueError, match="complete final month"):
        market.specification("ojk", date(2024, 1, 1), date(2024, 12, 27))
    with pytest.raises(ValueError, match="archive"):
        market.specification("ojk", date(2018, 1, 1), JAN)


def test_quality_reports_gaps_duplicates_invalid_and_order():
    frame = pd.DataFrame(
        {"x": [1, 0, np.inf, np.nan]},
        index=pd.to_datetime(["2025-02-01", "2025-01-31", "2025-01-31", "2025-02-28"]),
    )
    q = market.quality(frame, pd.date_range("2025-01-31", periods=3, freq="ME"))
    assert q["duplicates"] == 1 and q["unsorted"] and q["invalid_numbers"] == 3
    assert q["missing_dates"] == ["2025-03-31"] and q["unexpected_dates"] == ["2025-02-01"]


class Response(BytesIO):
    status = 200
    headers = {}


def test_raw_replay_checks_hash_and_preserves_old_output(tmp_path, monkeypatch):
    monkeypatch.setattr(market, "urlopen", lambda *a, **kw: Response(FX))
    manifest = market.collect(tmp_path, "ecb", JAN, JAN)
    meta = json.loads(manifest.read_text())
    assert meta["pit"] == "UNVERIFIED" and meta["available_at"] is None
    monkeypatch.setattr(market, "urlopen", lambda *a, **kw: pytest.fail("offline replay"))
    replay = market.collect(tmp_path, "ecb", JAN, JAN, manifest)
    assert replay != manifest
    assert json.loads(replay.read_text())["output"]["sha256"] == meta["output"]["sha256"]
    (tmp_path / meta["raw"]["exr"]["path"]).write_bytes(b"changed")
    with pytest.raises(ValueError, match="INVALID_INPUT"):
        market.collect(tmp_path, "ecb", JAN, JAN, manifest)
    assert json.loads(manifest.read_text()) == meta


@pytest.mark.parametrize(
    "payload,status",
    [
        (b"[]", "NO_OBSERVATIONS"),
        (None, "ACCESS_DENIED"),
        (b"{}", "INVALID_INPUT"),
        (json.dumps([dict(CANDLE, candle_acc_trade_volume=-1)]).encode(), "QUALITY_FAILED"),
    ],
)
def test_failed_runs_quarantined(tmp_path, monkeypatch, payload, status):
    def request(url, timeout):
        if payload is None:
            raise HTTPError(url, 403, "Forbidden", {}, None)
        return Response(payload)

    monkeypatch.setattr(market, "urlopen", request)
    with pytest.raises(ValueError, match=status):
        market.collect(tmp_path, "upbit", JAN, JAN)
    manifest = next(tmp_path.rglob("manifest.json"))
    meta = json.loads(manifest.read_text())
    assert meta["status"] == status and "output" not in meta
    if payload is not None:
        assert (tmp_path / meta["raw"]["IDR-BTC"]["path"]).read_bytes() == payload


def test_replay_resolves_historical_manifest_from_project(tmp_path, monkeypatch):
    root = tmp_path / "project"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(market, "urlopen", lambda *a, **kw: Response(FX))
    manifest = market.collect(root, "ecb", JAN, JAN)
    old = manifest.relative_to(root / "data/raw")
    monkeypatch.setattr(market, "urlopen", lambda *a, **kw: pytest.fail("offline replay"))
    result = market.collect(root, "ecb", JAN, JAN, Path("data/market") / old)
    assert json.loads(result.read_text())["output"]["sha256"] == json.loads(
        manifest.read_text()
    )["output"]["sha256"]
