"""数据发布引擎：导出 JSON 快照 → git push 到 argus-data 仓库。

8 个静态网站经 raw.githubusercontent.com / jsDelivr 读取这些快照。
git 历史天然保留每次发布，与 PG append-only 表互为印证。
"""

import json
import logging
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import text

from argus.collectors.base import CollectError
from argus.config import settings
from argus.db.session import SessionLocal

log = logging.getLogger("argus.publish")

REPO_DIR = Path(r"F:\Xu Wenxuan\ARGUS\repos\argus-data")
MACRO_KEYS = [
    "DFEDTARU", "DGS1MO", "DGS3MO", "DGS2", "DGS5", "DGS10", "DGS30", "T10YIE",
    "CPIAUCSL", "CPILFESL", "PCEPI", "PCEPILFE", "PPIACO",
    "UNRATE", "PAYEMS", "IC4WSA",
    "GDP", "GDPC1", "DTWEXBGS", "DCOILWTICO",
    "SP500", "NASDAQCOM", "DJIA", "VIXCLS",
    "GOLD_PRICE_USD", "CRYPTO_TOTAL_MCAP", "BTC_DOMINANCE",
]


def publish() -> dict:
    if not REPO_DIR.exists():
        raise CollectError(f"publish repo missing: {REPO_DIR}")

    generated_at = datetime.now(timezone.utc).isoformat()
    with SessionLocal() as s:
        snapshot = {
            "status": _status(s, generated_at),
            "markets": {
                "equity": _latest_bars(s, ("equity", "index", "commodity")),
                "crypto": _latest_bars(s, ("crypto",)),
                "crypto_derivatives": _latest_derivatives(s),
                "macro": _macro_latest(s),
            },
            "polymarket": _polymarket(s),
            "news": _news(s),
        }

    data_dir = REPO_DIR / "data"
    (data_dir / "markets").mkdir(parents=True, exist_ok=True)
    (data_dir / "polymarket").mkdir(parents=True, exist_ok=True)
    (data_dir / "news").mkdir(parents=True, exist_ok=True)

    (data_dir / "status.json").write_text(json.dumps(snapshot["status"], ensure_ascii=False, indent=1), encoding="utf-8")
    for key in ("equity", "crypto"):
        p = data_dir / "markets" / f"{key}_latest.json"
        p.write_text(json.dumps(snapshot["markets"][key], ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    (data_dir / "markets" / "crypto_derivatives.json").write_text(
        json.dumps(snapshot["markets"]["crypto_derivatives"], ensure_ascii=False, indent=1, default=str), encoding="utf-8"
    )
    (data_dir / "markets" / "macro_latest.json").write_text(
        json.dumps(snapshot["markets"]["macro"], ensure_ascii=False, indent=1, default=str), encoding="utf-8"
    )
    (data_dir / "polymarket" / "markets.json").write_text(
        json.dumps(snapshot["polymarket"], ensure_ascii=False, indent=1, default=str), encoding="utf-8"
    )
    (data_dir / "news" / "latest.json").write_text(
        json.dumps(snapshot["news"], ensure_ascii=False, indent=1, default=str), encoding="utf-8"
    )

    if not (REPO_DIR / "README.md").exists():
        (REPO_DIR / "README.md").write_text(
            "# ARGUS Data\n\nARGUS Core 定期导出的 JSON 市场数据快照。静态网站经 "
            "raw.githubusercontent.com 读取。数据仅由 ARGUS Core 自动发布，勿手动修改。\n",
            encoding="utf-8",
        )

    _git_push(generated_at)

    return {
        "published_at": generated_at,
        "files": 7,
        "equity_symbols": len(snapshot["markets"]["equity"]),
        "crypto_symbols": len(snapshot["markets"]["crypto"]),
        "polymarket_markets": len(snapshot["polymarket"]),
        "news_items": len(snapshot["news"]),
    }


def _status(s, generated_at: str) -> dict:
    health = {}
    for source_id, status, checked_at in s.execute(
        text(
            "select distinct on (source_id) source_id, status, checked_at "
            "from source_health order by source_id, checked_at desc"
        )
    ):
        health[source_id] = {"status": status, "checked_at": checked_at.isoformat()}

    tasks = [
        {"kind": kind, "status": st, "finished_at": fin.isoformat() if fin else None}
        for kind, st, fin in s.execute(
            text("select kind, status, finished_at from tasks order by started_at desc limit 10")
        )
    ]

    counts = {}
    for table in ("assets", "market_bars", "macro_observations", "polymarket_prices", "news_items", "trades", "predictions"):
        counts[table] = s.execute(text(f"select count(*) from {table}")).scalar_one()

    return {
        "generated_at": generated_at,
        "system": "ARGUS Core",
        "live_trading_enabled": settings.live_trading_enabled,
        "data_sources": health,
        "recent_tasks": tasks,
        "row_counts": counts,
    }


def _latest_bars(s, asset_classes: tuple[str, ...]) -> list[dict]:
    placeholders = ",".join(f":c{i}" for i in range(len(asset_classes)))
    params = {f"c{i}": c for i, c in enumerate(asset_classes)}
    rows = s.execute(
        text(
            f"""
            with ranked as (
                select asset_id, ts, close, volume, source,
                       row_number() over (partition by asset_id order by ts desc) rn
                from market_bars
            )
            select a.symbol, a.asset_class, r.ts, r.close, r.volume, r.source
            from ranked r
            join assets a on a.asset_id = r.asset_id
            where r.rn <= 10 and a.asset_class in ({placeholders})
            order by a.symbol, r.ts
            """
        ),
        params,
    ).all()

    by_symbol: dict[str, list] = {}
    for symbol, cls, ts, close, volume, source in rows:
        by_symbol.setdefault(symbol, []).append(
            {"ts": ts.isoformat(), "close": close, "volume": volume, "source": source}
        )

    out = []
    for symbol, bars in sorted(by_symbol.items()):
        latest = bars[-1]
        entry = {
            "symbol": symbol,
            "asset_class": next((r["asset_class"] for r in rows if False), None),
            "last_ts": latest["ts"],
            "last_close": latest["close"],
            "last_volume": latest["volume"],
            "source": latest["source"],
        }
        closes = [b["close"] for b in bars if b["close"] is not None]
        if len(closes) >= 2:
            entry["change_1d_pct"] = round((closes[-1] / closes[-2] - 1) * 100, 4)
        if len(closes) >= 8:
            entry["change_7d_pct"] = round((closes[-1] / closes[-8] - 1) * 100, 4)
        out.append(entry)
    return out


def _latest_derivatives(s) -> list[dict]:
    rows = s.execute(
        text(
            """
            with ranked as (
                select asset_id, ts, funding_rate, open_interest, source,
                       row_number() over (partition by asset_id order by ts desc) rn
                from crypto_derivatives
            )
            select a.symbol, r.ts, r.funding_rate, r.open_interest, r.source
            from ranked r join assets a on a.asset_id = r.asset_id
            where r.rn = 1
            order by a.symbol
            """
        )
    ).all()
    return [
        {
            "symbol": symbol,
            "ts": ts.isoformat(),
            "funding_rate": fr,
            "open_interest": oi,
            "source": source,
        }
        for symbol, ts, fr, oi, source in rows
    ]


def _macro_latest(s) -> list[dict]:
    out = []
    for sid in MACRO_KEYS:
        row = s.execute(
            text(
                """
                select o.obs_date, o.value, o.vintage_date, m.title, m.units
                from macro_observations o
                join macro_series m on m.series_id = o.series_id
                where o.series_id = :sid
                  and o.obs_date = (select max(obs_date) from macro_observations where series_id = :sid)
                  and o.vintage_date = (
                      select max(vintage_date) from macro_observations
                      where series_id = :sid and obs_date = o.obs_date
                  )
                """
            ),
            {"sid": sid},
        ).one_or_none()
        if row is None:
            continue
        obs_date, value, vintage_date, title, units = row
        out.append(
            {
                "series_id": sid,
                "title": title,
                "units": units,
                "obs_date": obs_date.isoformat(),
                "value": value,
                "vintage_date": vintage_date.isoformat(),
            }
        )
    return out


def _polymarket(s) -> list[dict]:
    markets = s.execute(
        text(
            """
            select condition_id, question, slug, end_date, volume, liquidity, tokens
            from polymarket_markets
            where resolved = false
            order by volume desc nulls last
            limit 50
            """
        )
    ).all()

    token_ids = [t for m in markets for t in (m.tokens or [])]
    prices: dict[str, dict] = {}
    if token_ids:
        for token_id in token_ids:
            row = s.execute(
                text(
                    """
                    select ts, probability, volume
                    from polymarket_prices
                    where token_id = :tid
                    order by ts desc
                    limit 1
                    """
                ),
                {"tid": token_id},
            ).one_or_none()
            if row:
                prices[token_id] = {
                    "ts": row.ts.isoformat(),
                    "probability": row.probability,
                    "volume": row.volume,
                }

    out = []
    for m in markets:
        out.append(
            {
                "condition_id": m.condition_id,
                "question": m.question,
                "slug": m.slug,
                "end_date": m.end_date.isoformat() if m.end_date else None,
                "volume": m.volume,
                "liquidity": m.liquidity,
                "outcomes": [{"token_id": t, **prices.get(t, {})} for t in (m.tokens or [])],
            }
        )
    return out


def _news(s, limit: int = 50) -> list[dict]:
    rows = s.execute(
        text(
            """
            select title, url, source, published_at, first_seen_at, category, sentiment
            from news_items
            order by coalesce(published_at, first_seen_at) desc nulls last
            limit :n
            """
        ),
        {"n": limit},
    ).all()
    return [
        {
            "title": title,
            "url": url,
            "source": source,
            "published_at": pub.isoformat() if pub else None,
            "first_seen_at": fs.isoformat() if fs else None,
            "category": category,
            "sentiment": sentiment,
        }
        for title, url, source, pub, fs, category, sentiment in rows
    ]


def _git_push(generated_at: str) -> None:
    def git(*args: str) -> subprocess.CompletedProcess:
        last: CollectError | None = None
        for attempt in range(3):
            proc = subprocess.run(
                ["git", "-C", str(REPO_DIR), *args],
                capture_output=True,
                text=True,
                timeout=300,
            )
            if proc.returncode == 0:
                return proc
            last = CollectError(f"git {' '.join(args)} failed: {proc.stderr[-300:]}")
            if "couldn't find remote ref" in str(last):
                break
            time.sleep(5 * (attempt + 1))
        assert last is not None
        raise last

    git("add", "-A")
    git("commit", "-m", f"snapshot {generated_at}", "--allow-empty")
    try:
        git("pull", "--rebase", "origin", "main")
    except CollectError as exc:
        # 远程尚无 main 分支（首次发布）时跳过
        if "couldn't find remote ref" not in str(exc):
            raise
    git("push", "origin", "main")
