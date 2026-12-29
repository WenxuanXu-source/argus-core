"""Polymarket 采集：Gamma API（市场列表）+ data-api v2（价格历史）。"""

import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import httpx
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from argus.collectors.base import CollectError, record_source_health, utcnow
from argus.db.models import PolymarketMarket, PolymarketPrice
from argus.db.session import SessionLocal

log = logging.getLogger("argus.collectors.polymarket")

GAMMA = "https://gamma-api.polymarket.com"
DATA_API = "https://data-api.polymarket.com/v2"
TOP_N = 50
PRICE_TRACK_N = 20


def _get_json(url: str, params: dict | None = None, timeout: int = 15) -> dict | list:
    last: Exception | None = None
    for attempt in range(3):
        try:
            r = httpx.get(url, params=params, timeout=timeout)
            r.raise_for_status()
            return r.json()
        except (httpx.HTTPError, json.JSONDecodeError) as exc:
            last = exc
            if attempt < 2:
                time.sleep(2 * (attempt + 1))
    raise CollectError(f"request failed {url}: {last}") from last


def _token_ids(m: dict) -> list[str]:
    raw = m.get("clobTokenIds") or []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            return []
    return raw if isinstance(raw, list) else []


def collect() -> dict:
    markets = _get_json(
        f"{GAMMA}/markets",
        {"closed": "false", "order": "volume24hr", "ascending": "false", "limit": str(TOP_N)},
    )
    if not isinstance(markets, list):
        raise CollectError("gamma returned unexpected payload")

    stats = {"markets": len(markets), "prices": 0, "errors": 0}
    now = datetime.now(timezone.utc)

    for m in markets:
        try:
            end_ts = m.get("endDate")
            end_dt = datetime.fromisoformat(end_ts.replace("Z", "+00:00")) if end_ts else None
            tokens = _token_ids(m)
            with SessionLocal() as s:
                stmt = pg_insert(PolymarketMarket).values(
                    condition_id=m["conditionId"],
                    question=m.get("question") or m.get("title") or m["conditionId"],
                    slug=m.get("slug", ""),
                    tokens=tokens,
                    liquidity=_f(m.get("liquidityNum")),
                    volume=_f(m.get("volumeNum")),
                    end_date=end_dt,
                    resolved=bool(m.get("closed")),
                    outcome=m.get("umaResolutionStatus"),
                )
                stmt = stmt.on_conflict_do_update(
                    constraint="polymarket_markets_pkey",
                    set_={
                        "liquidity": stmt.excluded.liquidity,
                        "volume": stmt.excluded.volume,
                        "end_date": stmt.excluded.end_date,
                        "resolved": stmt.excluded.resolved,
                        "outcome": stmt.excluded.outcome,
                        "updated_at": now,
                    },
                )
                s.execute(stmt)
                s.commit()
        except CollectError:
            stats["errors"] += 1
            log.exception("polymarket market %s failed", m.get("conditionId"))

    top = [m for m in markets if _token_ids(m)][:PRICE_TRACK_N]
    tokens = [token_id for m in top for token_id in _token_ids(m)[:2]]
    with ThreadPoolExecutor(max_workers=6) as pool:
        for result in pool.map(_safe_store, tokens):
            if result is None:
                stats["errors"] += 1
            else:
                stats["prices"] += result

    record_source_health(
        "polymarket_gamma",
        "ok" if stats["errors"] == 0 else "degraded",
        last_update=utcnow(),
        missing=stats["errors"],
        coverage={"markets": stats["markets"], "price_tracked": len(top)},
    )
    return stats


def _safe_store(token_id: str) -> int | None:
    try:
        return _store_price_history(token_id)
    except CollectError:
        log.exception("polymarket price %s failed", token_id)
        return None


def _store_price_history(token_id: str) -> int:
    """增量存储价格历史（data-api v2）：只取比库里最新点更新的数据。"""
    with SessionLocal() as s:
        latest = s.execute(
            select(PolymarketPrice.ts).where(PolymarketPrice.token_id == token_id).order_by(PolymarketPrice.ts.desc()).limit(1)
        ).scalar_one_or_none()
    params: dict = {"token_id": token_id, "fidelity": "60"}
    if latest:
        params["start"] = str(int(latest.timestamp()))
    else:
        params["interval"] = "1d"

    data = _get_json(f"{DATA_API}/prices-history", params)
    history = data.get("data") if isinstance(data, dict) else None
    if not history:
        return 0

    rows = []
    for point in history:
        ts = datetime.fromtimestamp(point["timestamp"], tz=timezone.utc)
        if latest and ts <= latest:
            continue
        rows.append(
            {
                "token_id": token_id,
                "ts": ts,
                "probability": float(point["price"]),
            }
        )
    if rows:
        with SessionLocal() as s:
            s.execute(pg_insert(PolymarketPrice).values(rows).on_conflict_do_nothing())
            s.commit()
    return len(rows)


def _f(v) -> float | None:
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None