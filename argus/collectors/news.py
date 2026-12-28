"""RSS 新闻采集：金融/经济/政治/科技/加密分类，按链接去重。

遵守各源使用条款；仅采集标题/链接/摘要等元数据，不抓全文。
"""

import hashlib
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import feedparser
import httpx
from sqlalchemy.dialects.postgresql import insert as pg_insert

from argus.collectors.base import record_source_health, utcnow
from argus.db.models import NewsItem
from argus.db.session import SessionLocal

log = logging.getLogger("argus.collectors.news")

SOURCE_ID = "rss"

FEEDS: dict[str, tuple[str, str]] = {
    "https://feeds.bbci.co.uk/news/business/rss.xml": ("BBC Business", "economic"),
    "https://www.cnbc.com/id/100003114/device/rss/rss.html": ("CNBC Top News", "financial"),
    "http://feeds.marketwatch.com/marketwatch/topstories/": ("MarketWatch", "financial"),
    "https://www.theguardian.com/uk/business/rss": ("The Guardian Business", "economic"),
    "https://www.coindesk.com/arc/outboundfeeds/rss/": ("CoinDesk", "crypto"),
    "https://cointelegraph.com/rss": ("Cointelegraph", "crypto"),
    "https://www.federalreserve.gov/feeds/press_all.xml": ("Federal Reserve", "economic"),
    "https://www.ecb.europa.eu/rss/press.html": ("ECB", "economic"),
}


def collect() -> dict:
    stats = {"feeds": len(FEEDS), "items": 0, "errors": 0}
    with ThreadPoolExecutor(max_workers=6) as pool:
        for result in pool.map(_fetch_feed, FEEDS.items()):
            if result is None:
                stats["errors"] += 1
            else:
                stats["items"] += result

    record_source_health(
        SOURCE_ID,
        "ok" if stats["errors"] == 0 else "degraded",
        last_update=utcnow(),
        missing=stats["errors"],
        coverage={"feeds": len(FEEDS)},
    )
    return stats


def _fetch_feed(item: tuple[str, tuple[str, str]]) -> int | None:
    url, (source, category) = item
    try:
        r = httpx.get(url, timeout=15, follow_redirects=True)
        r.raise_for_status()
        parsed = feedparser.parse(r.content)
        if parsed.bozo and not parsed.entries:
            raise ValueError(f"parse error: {parsed.bozo_exception}")
        rows = []
        for e in parsed.entries:
            link = e.get("link") or e.get("id")
            if not link:
                continue
            pub = None
            for field in ("published_parsed", "updated_parsed"):
                t = e.get(field)
                if t:
                    pub = datetime(*t[:6], tzinfo=timezone.utc)
                    break
            rows.append(
                {
                    "url_hash": hashlib.sha256(link.encode()).hexdigest(),
                    "url": link,
                    "title": (e.get("title") or "")[:500],
                    "source": source,
                    "author": e.get("author"),
                    "published_at": pub,
                    "category": category,
                    "summary": (e.get("summary") or "")[:2000],
                    "importance": 0,
                }
            )
        if rows:
            with SessionLocal() as s:
                s.execute(pg_insert(NewsItem).values(rows).on_conflict_do_nothing())
                s.commit()
        return len(rows)
    except Exception as exc:
        log.warning("feed %s failed: %s", url, exc)
        return None