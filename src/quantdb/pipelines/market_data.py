"""허용된 공개 시계열을 독립적으로 수집한다. 등록과 PIT 승인은 별도다."""

import json
from datetime import UTC, date, datetime
from hashlib import sha256
from http.client import HTTPException
from importlib.metadata import version
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlopen

import numpy as np
import pandas as pd

from quantdb.data.catalog.availability import digest
from quantdb.data.catalog.paths import local_path, observation_path
from quantdb.data.ingestion import ecb, ojk, upbit

PROVIDERS = {"ojk": ojk, "ecb": ecb, "upbit": upbit}


def specification(provider: str, start: date, end: date) -> tuple[dict, dict, pd.DatetimeIndex]:
    if start > end or end >= datetime.now(UTC).date():
        raise ValueError("Choose a completed historical interval")
    months = pd.period_range(start, end, freq="M").to_timestamp("M")
    if provider == "ecb":
        urls = {"exr": ecb.rates_url(start, end)}
        info = dict(
            source="ECB EXR.D.{CNY,USD,IDR}.EUR.SP00.A",
            frequency="daily",
            units={"idr_per_cny": "IDR/CNY", "idr_per_usd": "IDR/USD"},
            calendar="TARGET working days",
            basis="EUR reference rates, not bid-ask mid",
            transform="Same-date IDR/EUR divided by CNY/EUR or USD/EUR",
            publication="Usually 16:00 CET, historical timestamp unverified",
            terms="https://www.ecb.europa.eu/stats/ecb_statistics/governance_and_quality_framework/html/usage_policy.en.html",
        )
        return urls, info, ecb.reference_dates(start, end)
    if end != months[-1].date():
        raise ValueError("Monthly closes require a complete final month")
    if provider == "ojk":
        urls = ojk.report_urls(start, end)
        info = dict(
            source="OJK Statistik Mingguan Pasar Modal",
            pymupdf=version("PyMuPDF"),
            units={"lq45_close": "index", "indobexg_tr": "index"},
            basis="LQ45 price index / INDOBeX Government total return index, Indonesia",
            transform="Monthly rows. For truncated December reports use next annual row",
            calendar="Month-end label only. Trading date and local holidays need review",
            terms="OJK publication disclaimer in PDF. Redistribution not verified",
        )
    elif provider == "upbit":
        urls = {"IDR-BTC": upbit.candles_url(start, end)}
        info = dict(
            source="Upbit Indonesia IDR-BTC",
            units={"close": "IDR/BTC", "volume_btc": "BTC", "turnover_idr": "IDR"},
            basis="Exchange trade price, not index",
            transform="trade_price, UTC monthly candles in ascending order",
            calendar="UTC, continuous. First candle includes full calendar month",
            terms="https://www.upbit.co.id/service_center/open_api_guide",
        )
    else:
        raise ValueError("Unknown market data provider")
    return urls, dict(info, frequency="monthly close"), months


def quality(frame: pd.DataFrame, expected: pd.DatetimeIndex) -> dict:
    """각 입력은 한 시계열 묶음이다. 양수 가격·환율·거래량만 허용한다."""
    if frame.empty:
        return dict(status="NO_OBSERVATIONS", expected=len(expected), rows=0)
    dates = frame.index
    numbers = frame.select_dtypes(include="number")
    invalid = ~np.isfinite(numbers) | numbers.le(0)
    missing = expected.difference(dates)
    extra = dates.difference(expected)
    issues = {
        "missing_dates": missing.strftime("%Y-%m-%d").tolist(),
        "unexpected_dates": extra.strftime("%Y-%m-%d").tolist(),
        "duplicates": int(dates.duplicated().sum()),
        "unsorted": not dates.is_monotonic_increasing,
        "nulls": int(frame.isna().sum().sum()),
        "invalid_numbers": int(invalid.sum().sum()),
    }
    review = {}
    if "last_trade_utc" in frame:
        last = pd.to_datetime(frame.last_trade_utc, utc=True).dt.tz_localize(None)
        review["last_trade_before_month_end"] = frame.loc[
            last.dt.normalize() < dates, "last_trade_utc"
        ].tolist()
        vwap = frame.turnover_idr / frame.volume_btc
        issues["turnover_outside_price_range"] = int((~vwap.between(frame.low, frame.high)).sum())
    return dict(
        status="QUALITY_FAILED" if any(issues.values()) else "VALIDATED",
        expected=len(expected),
        rows=len(frame),
        first=str(dates.min().date()),
        last=str(dates.max().date()),
        review=review,
        **issues,
    )


def transform(provider: str, files: dict[str, bytes], start: date, end: date) -> pd.DataFrame:
    if provider == "ecb":
        return ecb.parse_rates(files["exr"])
    if provider == "upbit":
        return upbit.parse_candles(files["IDR-BTC"])
    if provider == "ojk":
        return ojk.monthly_indices(files, start, end)
    raise ValueError("Unknown market data provider")


def collect(root: Path, provider: str, start: date, end: date, replay: Path | None = None) -> Path:
    root = root.resolve()
    urls, info, expected = specification(provider, start, end)
    if not urls:
        raise ValueError("No archived report configured for this interval")
    previous = {}
    if replay:
        # 외부 사본은 절대경로로 받고 과거 프로젝트 경로는 이관 규칙을 적용한다.
        if not replay.is_absolute() or replay.is_relative_to(root):
            replay = local_path(root, str(replay))
        replay_bytes = replay.read_bytes()
        previous = json.loads(replay_bytes)["raw"]
    now = datetime.now(UTC)
    folder = root / "data/raw" / provider / now.strftime("%Y%m%dT%H%M%S%fZ")
    folder.mkdir(parents=True, exist_ok=False)
    path = folder / "manifest.json"
    raw = {}
    result = dict(
        provider=provider,
        start=str(start),
        end=str(end),
        started_at=now.isoformat(),
        raw=raw,
        pit="UNVERIFIED",
        available_at=None,
        substitution=False,
        usage="Local research only. No redistribution authorized by this run",
        code_sha256={
            p.name: digest(p) for p in (Path(__file__), Path(PROVIDERS[provider].__file__))
        },
        pandas=pd.__version__,
        **info,
    )
    if replay:
        result["replay_sha256"] = sha256(replay_bytes).hexdigest()
    try:
        files = {}
        for key, url in urls.items():
            if replay:
                entry = previous[key]
                source = local_path(root, entry["path"])
                payload = source.read_bytes()
                if entry["url"] != url or sha256(payload).hexdigest() != entry["sha256"]:
                    raise ValueError("Raw source or checksum mismatch")
                raw[key] = dict(entry, path=source.relative_to(root).as_posix())
            else:
                raw[key] = {"url": url}
                suffix = {"ojk": ".pdf", "ecb": ".csv", "upbit": ".json"}[provider]
                source = folder / "raw" / (key + suffix)
                source.parent.mkdir(exist_ok=True)
                with urlopen(url, timeout=60) as response:
                    payload = response.read(32 * 1024 * 1024 + 1)
                    if len(payload) > 32 * 1024 * 1024:
                        raise ValueError("Market response exceeds 32 MiB")
                    with source.open("xb") as target:
                        target.write(payload)
                    raw[key].update(
                        http_status=response.status, modified=response.headers.get("Last-Modified")
                    )
                raw[key].update(
                    path=source.relative_to(root).as_posix(),
                    sha256=digest(source),
                    collected_at=datetime.now(UTC).isoformat(),
                )
            files[key] = payload

        frame = transform(provider, files, start, end)
        result["quality"] = quality(frame, expected)
        result["status"] = result["quality"]["status"]
        if result["status"] == "VALIDATED":
            csv = root / observation_path(provider, folder.name)
            csv.parent.mkdir(parents=True, exist_ok=True)
            frame.to_csv(csv, mode="x", date_format="%Y-%m-%d", lineterminator="\n")
            result["output"] = dict(path=csv.relative_to(root).as_posix(), sha256=digest(csv))
    except HTTPError as exc:
        result.update(
            status="ACCESS_DENIED" if exc.code in (401, 403) else "HTTP_ERROR", http_status=exc.code
        )
    except (OSError, HTTPException) as exc:
        result.update(status="IO_ERROR", error=type(exc).__name__)
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        result.update(status="INVALID_INPUT", error=type(exc).__name__, detail=str(exc)[:160])
    finally:
        result["finished_at"] = datetime.now(UTC).isoformat()
        with path.open("x", encoding="utf8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2, allow_nan=False)
    if result["status"] != "VALIDATED":
        raise ValueError(f"{result['status']}: {path}")
    return path
