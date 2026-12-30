"""Resource-bounded broad-US daily bars from Stooq's bulk ASCII archive.

The archive is a supplement to, not a claim of, the complete listed US market.
Only recent rows are parsed into memory and inserted; existing per-symbol high-water
marks make subsequent runs incremental despite the provider's whole-archive format.
"""

import csv
import io
import json
import logging
import os
import time
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert

from argus.collectors.base import CollectError, record_source_health, utcnow
from argus.config import settings
from argus.db.models import Asset, DataSource, MarketBar
from argus.db.session import SessionLocal

log = logging.getLogger("argus.collectors.us_equity")

SOURCE_ID = "stooq_bulk"
DIRECTORY_SOURCE_ID = "nasdaq_trader_yahoo"
ARCHIVE_URL = "https://stooq.com/db/h/us_txt.zip"
DB_BATCH_SIZE = 5000
DEFAULT_MAX_ROWS = 1_500_000
DEFAULT_LOOKBACK_DAYS = 120
STOOQ_COVERAGE_NOTE = (
    "Instruments present in Stooq's US bulk archive; not a complete or authoritative "
    "universe of all exchange-listed US equities. Company names are not supplied by the archive."
)


@dataclass
class ParseStats:
    files: int = 0
    rows_seen: int = 0
    malformed_rows: int = 0
    archive_symbols: set[str] = field(default_factory=set, repr=False)
    recent_symbols: set[str] = field(default_factory=set, repr=False)


def _env_int(name: str, default: int) -> int:
    try:
        value = int(os.environ.get(name, default))
    except ValueError:
        log.warning("invalid %s; using %s", name, default)
        return default
    return value if value > 0 else default


def stooq_symbol(value: str) -> str:
    """Convert an archive filename or <TICKER> value to ARGUS' US symbol form."""
    symbol = Path(value.strip()).name.upper()
    for suffix in (".TXT", ".CSV"):
        symbol = symbol.removesuffix(suffix)
    return symbol.removesuffix(".US")


def _parse_date(value: str) -> datetime:
    value = value.strip()
    fmt = "%Y%m%d" if "-" not in value else "%Y-%m-%d"
    return datetime.strptime(value, fmt).replace(tzinfo=timezone.utc)


def _number(value: str | None) -> float | None:
    if value is None or not value.strip():
        return None
    return float(value)


def iter_stooq_bars(
    archive: Path,
    since: datetime,
    stats: ParseStats,
    *,
    max_files: int = 50_000,
    max_uncompressed_bytes: int = 8 * 1024**3,
) -> Iterator[dict]:
    """Stream recent daily OHLCV rows without extracting the archive to disk."""
    uncompressed = 0
    try:
        zf = zipfile.ZipFile(archive)
    except (OSError, zipfile.BadZipFile) as exc:
        raise CollectError(f"Stooq response is not a readable ZIP archive: {archive}") from exc

    with zf:
        entries = [
            info
            for info in zf.infolist()
            if not info.is_dir() and info.filename.lower().endswith((".txt", ".csv"))
        ]
        if len(entries) > max_files:
            raise CollectError(f"archive has {len(entries)} data files; limit is {max_files}")
        for info in entries:
            uncompressed += info.file_size
            if uncompressed > max_uncompressed_bytes:
                raise CollectError("archive uncompressed-size safety limit exceeded")
            stats.files += 1
            fallback_symbol = stooq_symbol(info.filename)
            if fallback_symbol:
                stats.archive_symbols.add(fallback_symbol)
            with zf.open(info) as raw, io.TextIOWrapper(
                raw, encoding="utf-8-sig", errors="replace", newline=""
            ) as text_file:
                header_line = text_file.readline()
                if not header_line:
                    continue
                delimiter = ";" if header_line.count(";") > header_line.count(",") else ","
                reader = csv.reader(text_file, delimiter=delimiter)
                headers = [h.strip().strip("<>").lower() for h in next(csv.reader([header_line], delimiter=delimiter))]
                columns = {name: i for i, name in enumerate(headers)}
                if "date" not in columns or "close" not in columns:
                    log.warning("skipping archive entry with unrecognised header: %s", info.filename)
                    continue

                def cell(row: list[str], name: str, column_map=columns) -> str | None:
                    index = column_map.get(name)
                    return row[index] if index is not None and index < len(row) else None

                for row in reader:
                    if not row or all(not value.strip() for value in row):
                        continue
                    stats.rows_seen += 1
                    try:
                        ts = _parse_date(cell(row, "date") or "")
                        if ts < since:
                            continue
                        close = _number(cell(row, "close"))
                        if close is None:
                            raise ValueError("missing close")
                        symbol = stooq_symbol(cell(row, "ticker") or fallback_symbol)
                        if not symbol:
                            raise ValueError("missing ticker")
                        item = {
                            "symbol": symbol,
                            "ts": ts,
                            "open": _number(cell(row, "open")),
                            "high": _number(cell(row, "high")),
                            "low": _number(cell(row, "low")),
                            "close": close,
                            "volume": _number(cell(row, "vol") or cell(row, "volume")),
                            "source": SOURCE_ID,
                        }
                    except (TypeError, ValueError):
                        stats.malformed_rows += 1
                        continue
                    stats.recent_symbols.add(symbol)
                    yield item


def _load_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    temporary.replace(path)


def _download_archive(
    url: str,
    destination: Path,
    state: dict,
    *,
    max_bytes: int,
    timeout_s: int,
) -> dict:
    """Download to a bounded temporary file and atomically replace the cached ZIP."""
    headers = {}
    if state.get("etag"):
        headers["If-None-Match"] = state["etag"]
    if state.get("last_modified"):
        headers["If-Modified-Since"] = state["last_modified"]
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(destination.suffix + ".part")
    temporary.unlink(missing_ok=True)
    try:
        with httpx.stream(
            "GET", url, headers=headers, timeout=timeout_s, follow_redirects=True
        ) as response:
            if response.status_code == 304:
                if not destination.exists():
                    raise CollectError("provider returned 304 but no cached archive exists")
                return {"not_modified": True, "downloaded": False}
            response.raise_for_status()
            length = response.headers.get("content-length")
            if length and int(length) > max_bytes:
                raise CollectError(f"archive Content-Length {length} exceeds limit {max_bytes}")
            size = 0
            with temporary.open("wb") as output:
                for chunk in response.iter_bytes(1024 * 1024):
                    size += len(chunk)
                    if size > max_bytes:
                        raise CollectError(f"archive download exceeded limit {max_bytes}")
                    output.write(chunk)
        if not zipfile.is_zipfile(temporary):
            raise CollectError(
                "Stooq did not return a ZIP (an HTML browser-verification page is not market data)"
            )
        temporary.replace(destination)
        return {
            "not_modified": False,
            "downloaded": True,
            "bytes": size,
            "etag": response.headers.get("etag"),
            "last_modified": response.headers.get("last-modified"),
        }
    except (httpx.HTTPError, OSError, ValueError) as exc:
        raise CollectError(f"Stooq bulk download failed: {exc}") from exc
    finally:
        temporary.unlink(missing_ok=True)


def _existing_cutoffs() -> dict[str, datetime]:
    with SessionLocal() as session:
        rows = session.execute(
            select(Asset.symbol, MarketBar.ts)
            .join(MarketBar, MarketBar.asset_id == Asset.asset_id)
            .where(MarketBar.source == SOURCE_ID)
            .order_by(Asset.symbol, MarketBar.ts.desc())
            .distinct(Asset.symbol)
        ).all()
    return {symbol: ts for symbol, ts in rows}


def _store_batch(rows: list[dict]) -> int:
    symbols = sorted({row["symbol"] for row in rows})
    with SessionLocal() as session:
        session.execute(
            pg_insert(Asset)
            .values(
                [
                    {
                        "symbol": symbol,
                        "asset_class": "equity",
                        "name": symbol,
                        "exchange": "US",
                        "meta": {"universe": "stooq_us", "names_available": False},
                    }
                    for symbol in symbols
                ]
            )
            .on_conflict_do_nothing(constraint="assets_symbol_asset_class_exchange_key")
        )
        asset_ids = {
            symbol: asset_id
            for symbol, asset_id in session.execute(
                select(Asset.symbol, Asset.asset_id).where(
                    Asset.symbol.in_(symbols),
                    Asset.asset_class == "equity",
                    Asset.exchange == "US",
                )
            )
        }
        missing = set(symbols) - set(asset_ids)
        if missing:
            raise CollectError(f"could not resolve broad-US assets: {sorted(missing)[:5]}")
        values = [
            {
                "asset_id": asset_ids[row["symbol"]],
                "ts": row["ts"],
                "open": row["open"],
                "high": row["high"],
                "low": row["low"],
                "close": row["close"],
                "volume": row["volume"],
                "source": row["source"],
            }
            for row in rows
        ]
        result = session.execute(pg_insert(MarketBar).values(values).on_conflict_do_nothing())
        session.commit()
        return result.rowcount if result.rowcount is not None and result.rowcount >= 0 else len(values)


def _ensure_data_source() -> None:
    with SessionLocal() as session:
        session.execute(
            pg_insert(DataSource)
            .values(
                source_id=SOURCE_ID,
                name="Stooq US bulk daily ASCII",
                kind="equity",
                base_url=ARCHIVE_URL,
                terms_note="Provider archive coverage; not an official complete US security master.",
            )
            .on_conflict_do_nothing()
        )
        session.commit()


def _coverage(stats: ParseStats, **extra) -> dict:
    return {
        "scope": STOOQ_COVERAGE_NOTE,
        "all_us_complete": False,
        "archive_symbols": len(stats.archive_symbols),
        "symbols_with_recent_rows": len(stats.recent_symbols),
        "archive_files": stats.files,
        "rows_seen": stats.rows_seen,
        "malformed_rows": stats.malformed_rows,
        **extra,
    }


def _listed_directory() -> dict[str, dict]:
    """Official NASDAQ Trader listed-security directories, including NYSE/AMEX."""
    directory = {}
    base = "https://www.nasdaqtrader.com/dynamic/SymDir/"
    for filename in ("nasdaqlisted.txt", "otherlisted.txt"):
        response = httpx.get(base + filename, timeout=45)
        response.raise_for_status()
        reader = csv.DictReader(io.StringIO(response.text), delimiter="|")
        for row in reader:
            symbol = (row.get("Symbol") or row.get("ACT Symbol") or "").strip().upper()
            name = (row.get("Security Name") or "").strip()
            if not symbol or not name or symbol.startswith("File Creation Time"):
                continue
            if (row.get("Test Issue") or "N").strip().upper() != "N":
                continue
            directory[symbol] = {
                "symbol": symbol,
                "asset_class": "equity",
                "name": name,
                "exchange": "US",
                "meta": {
                    "universe": "nasdaq_trader",
                    "listed_exchange": (row.get("Exchange") or "NASDAQ").strip(),
                    "etf": (row.get("ETF") or "N").strip().upper() == "Y",
                },
            }
    if len(directory) < 1000:
        raise CollectError(f"listed directory unexpectedly small: {len(directory)}")
    return directory


def _store_directory(directory: dict[str, dict]) -> None:
    with SessionLocal() as session:
        session.execute(
            pg_insert(DataSource)
            .values(
                source_id=DIRECTORY_SOURCE_ID,
                name="NASDAQ Trader directory + Yahoo chart bars",
                kind="equity",
                base_url="https://www.nasdaqtrader.com/dynamic/SymDir/",
                terms_note="Official listed-security directory; chart availability is reported separately.",
            )
            .on_conflict_do_nothing()
        )
        values = list(directory.values())
        for start in range(0, len(values), 1000):
            statement = pg_insert(Asset).values(values[start : start + 1000])
            session.execute(statement.on_conflict_do_update(
                constraint="assets_symbol_asset_class_exchange_key",
                set_={"name": statement.excluded.name, "meta": statement.excluded.meta},
            ))
        session.commit()


def _yahoo_chart(symbol: str, now: datetime) -> list[dict]:
    yahoo_symbol = symbol.replace(".", "-").replace("/", "-")
    try:
        response = httpx.get(
            f"https://query1.finance.yahoo.com/v8/finance/chart/{yahoo_symbol}",
            params={
                "period1": int((now - timedelta(days=200)).timestamp()),
                "period2": int((now + timedelta(days=1)).timestamp()),
                "interval": "1d",
                "events": "history",
            },
            timeout=20,
        )
        if response.status_code != 200:
            return []
        result = (response.json().get("chart", {}).get("result") or [None])[0]
        if not result:
            return []
        timestamps = result.get("timestamp") or []
        quote = (result.get("indicators", {}).get("quote") or [{}])[0]
        rows = []
        for index, timestamp in enumerate(timestamps):
            closes = quote.get("close") or []
            close = closes[index] if index < len(closes) else None
            if close is None:
                continue

            def value(key):
                items = quote.get(key) or []
                return items[index] if index < len(items) else None

            rows.append({
                "symbol": symbol,
                "ts": datetime.fromtimestamp(timestamp, tz=timezone.utc),
                "open": value("open"), "high": value("high"), "low": value("low"),
                "close": close, "volume": value("volume"), "source": "yahoo_chart",
            })
        return rows
    except (httpx.HTTPError, ValueError, TypeError, KeyError, IndexError):
        return []


def _collect_directory_yahoo(now: datetime) -> dict:
    from concurrent.futures import ThreadPoolExecutor

    directory = _listed_directory()
    _store_directory(directory)
    limit = _env_int("ARGUS_US_YAHOO_MAX_SYMBOLS", 500)
    with SessionLocal() as session:
        symbols = list(session.scalars(text(
            "select a.symbol from assets a "
            "left join lateral (select max(b.ts) last_ts from market_bars b where b.asset_id=a.asset_id) latest on true "
            "where a.asset_class='equity' and a.exchange='US' and a.meta->>'universe'='nasdaq_trader' "
            "order by latest.last_ts asc nulls first, a.symbol limit :limit"
        ), {"limit": limit}))
    successes = 0
    inserted = 0
    batch = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        for symbol, rows in zip(symbols, pool.map(lambda symbol: _yahoo_chart(symbol, now), symbols)):
            if not rows:
                continue
            successes += 1
            batch.extend(rows)
            if len(batch) >= DB_BATCH_SIZE:
                inserted += _store_batch(batch)
                batch.clear()
    if batch:
        inserted += _store_batch(batch)
    with SessionLocal() as session:
        priced = session.scalar(text(
            "select count(*) from assets a where a.asset_class='equity' and a.exchange='US' "
            "and a.meta->>'universe'='nasdaq_trader' and exists "
            "(select 1 from market_bars b where b.asset_id=a.asset_id)"
        ))
    coverage = {
        "scope": "NASDAQ Trader listed securities with Yahoo daily bars; incomplete until with_prices equals listed_symbols.",
        "all_us_complete": priced == len(directory),
        "listed_symbols": len(directory),
        "with_prices": priced,
        "attempted": len(symbols),
        "succeeded": successes,
        "failed": len(symbols) - successes,
        "inserted_bars": inserted,
        "latest_run_at": now.isoformat(),
    }
    record_source_health(
        DIRECTORY_SOURCE_ID, "ok" if coverage["all_us_complete"] else "degraded",
        last_update=now, coverage=coverage,
        detail="partial listed-universe chart coverage" if not coverage["all_us_complete"] else None,
    )
    return {"status": "ok" if coverage["all_us_complete"] else "degraded", "bars": inserted, "coverage": coverage}


def collect(*, archive_file: Path | None = None, now: datetime | None = None) -> dict:
    """Collect a bounded recent slice, then only bars newer than each DB high-water mark."""
    started = time.monotonic()
    now = now or utcnow()
    max_rows = _env_int("ARGUS_STOOQ_BULK_MAX_ROWS", DEFAULT_MAX_ROWS)
    max_seconds = _env_int("ARGUS_STOOQ_BULK_MAX_SECONDS", 1800)
    lookback_days = _env_int("ARGUS_STOOQ_BULK_LOOKBACK_DAYS", DEFAULT_LOOKBACK_DAYS)
    max_bytes = _env_int("ARGUS_STOOQ_BULK_MAX_BYTES", 768 * 1024**2)
    timeout_s = _env_int("ARGUS_STOOQ_BULK_TIMEOUT_S", 120)
    url = os.environ.get("ARGUS_STOOQ_BULK_URL", ARCHIVE_URL)
    archive = archive_file or settings.var_dir / "cache" / "us_equity" / "us_txt.zip"
    state_path = settings.var_dir / "collector_state" / "us_equity_stooq.json"
    state = _load_json(state_path)
    _ensure_data_source()
    cache_stale = False

    try:
        if archive_file is None:
            try:
                download = _download_archive(
                    url, archive, state, max_bytes=max_bytes, timeout_s=timeout_s
                )
            except CollectError as exc:
                if not archive.exists():
                    record_source_health(
                        SOURCE_ID, "down", last_update=now,
                        coverage={"scope": STOOQ_COVERAGE_NOTE, "all_us_complete": False},
                        detail=str(exc)[:1000],
                    )
                    log.warning("Stooq bulk unavailable; using listed-directory chart fallback")
                    return _collect_directory_yahoo(now)
                cache_stale = True
                download = {"not_modified": False, "downloaded": False}
                log.exception("bulk download failed; using explicitly marked stale cache")
            if download.get("not_modified"):
                coverage = dict(state.get("coverage") or {})
                coverage.update({"all_us_complete": False, "archive_not_modified": True})
                record_source_health(SOURCE_ID, "ok", last_update=now, coverage=coverage)
                return {"status": "unchanged", "bars": 0, "coverage": coverage}
        else:
            download = {"not_modified": False, "downloaded": False}

        since = (now - timedelta(days=lookback_days)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        cutoffs = _existing_cutoffs()
        parse_stats = ParseStats()
        inserted = 0
        skipped_existing = 0
        truncated = False
        truncation_reason = None
        latest_ts = None
        batch = []
        for row in iter_stooq_bars(archive, since, parse_stats):
            previous = cutoffs.get(row["symbol"])
            if previous is not None and row["ts"] <= previous:
                skipped_existing += 1
                continue
            batch.append(row)
            latest_ts = max(latest_ts, row["ts"]) if latest_ts else row["ts"]
            cutoffs[row["symbol"]] = max(previous, row["ts"]) if previous else row["ts"]
            if len(batch) >= DB_BATCH_SIZE:
                inserted += _store_batch(batch)
                batch.clear()
            if len(parse_stats.recent_symbols) and (inserted + len(batch)) >= max_rows:
                truncated = True
                truncation_reason = "max_rows"
                break
            if time.monotonic() - started >= max_seconds:
                truncated = True
                truncation_reason = "max_seconds"
                break
        if batch:
            inserted += _store_batch(batch)

        if parse_stats.rows_seen == 0:
            raise CollectError("bulk archive contained no parseable daily rows")
        if not parse_stats.recent_symbols:
            raise CollectError("bulk archive contained no rows inside the recent coverage window")
        coverage = _coverage(
            parse_stats,
            incremental=True,
            bootstrap_lookback_days=lookback_days,
            skipped_existing=skipped_existing,
            inserted_bars=inserted,
            latest_bar_date=latest_ts.date().isoformat() if latest_ts else None,
            truncated=truncated,
            truncation_reason=truncation_reason,
            max_rows=max_rows,
            max_seconds=max_seconds,
            cache_stale=cache_stale,
            archive_not_modified=False,
        )
        status = "degraded" if truncated or cache_stale else "ok"
        record_source_health(
            SOURCE_ID,
            status,
            last_update=latest_ts or now,
            missing=0,
            error_rate=parse_stats.malformed_rows / max(parse_stats.rows_seen, 1),
            api_usage={"downloaded_bytes": download.get("bytes", 0)},
            coverage=coverage,
            detail="stale cached archive used" if cache_stale else None,
        )
        if not truncated:
            state.update(
                {
                    "etag": download.get("etag") or state.get("etag"),
                    "last_modified": download.get("last_modified") or state.get("last_modified"),
                    "last_complete_at": now.isoformat(),
                    "coverage": coverage,
                }
            )
            _write_json(state_path, state)
        return {"status": status, "bars": inserted, "coverage": coverage}
    except Exception as exc:
        record_source_health(
            SOURCE_ID,
            "down",
            last_update=now,
            coverage={"scope": STOOQ_COVERAGE_NOTE, "all_us_complete": False},
            detail=str(exc)[:1000],
        )
        if isinstance(exc, CollectError):
            raise
        raise CollectError(f"broad-US collection failed: {exc}") from exc
