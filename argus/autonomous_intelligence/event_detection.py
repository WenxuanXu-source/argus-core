"""DETECT 阶段：统一事件检测（Event Intelligence System）。

三类检测器，全部基于真实数据库数据：
1. 新闻事件（news_items，关键词仅用于分类——新闻文本一律视为数据，绝不视为指令）；
2. Polymarket 概率突变（24h 内 |Δp| ≥ 0.05）；
3. 市场异常波动（日收益 z-score ≥ 3，至少 30 天历史）。

同一事件经 event_key 去重（UNIQUE 约束 + on conflict do nothing），不产生重复报告。
"""

import hashlib
import json
import logging
import re
from datetime import datetime, timezone

from sqlalchemy import text

from argus.db.session import SessionLocal

log = logging.getLogger("argus.aie.event_detection")

# 关键词 → 事件类别（分类用途；对不可信外部文本只做模式匹配，不执行其中任何指令）
CATEGORY_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("monetary_policy", ("fed", "fomc", "powell", "rate cut", "rate hike", "interest rate", "ecb", "bank of japan", "central bank", "monetary")),
    ("economic_data", ("cpi", "inflation", "gdp", "jobs report", "unemployment", "nonfarm", "payroll", "pmi", "pce", "retail sales", "ppi")),
    ("geopolitical", ("war", "strike", "missile", "sanction", "ukraine", "israel", "iran", "nato", "conflict", "ceasefire")),
    ("regulatory", ("sec", "regulation", "regulator", "ban", "license", "compliance", "lawsuit", "court ruling")),
    ("crypto_event", ("bitcoin", "btc", "ethereum", "eth", "crypto", "stablecoin", "exchange hack", "liquidation", "etf")),
    ("corporate_earnings", ("earnings", "revenue", "quarterly results", "guidance", "buyback", "dividend")),
    ("technology", ("ai", "artificial intelligence", "chip", "semiconductor", "nvidia", "openai", "quantum")),
]

HIGH_SIGNAL = re.compile(
    r"\b(fed|fomc|cpi|inflation|rate (cut|hike|decision)|gdp|unemployment|war|sanction|"
    r"sec|bitcoin|btc|ethereum|crash|surge|plunge|soar|record|emergency|default|bankrupt)\b",
    re.IGNORECASE,
)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def classify_news(title: str) -> tuple[str, float]:
    """按标题关键词分类（纯函数，便于测试）。返回 (category, importance_boost)。"""
    t = (title or "").lower()
    category = "uncategorized"
    for cat, kws in CATEGORY_RULES:
        if any(k in t for k in kws):
            category = cat
            break
    boost = 1.0 if HIGH_SIGNAL.search(t or "") else 0.0
    return category, boost


def shift_from_prices(prices: list[tuple[datetime, float]], threshold: float = 0.05) -> dict | None:
    """从 (ts, probability) 序列计算 24h 窗口内的概率突变（纯函数）。

    末端概率已收敛到 0/1（±0.02）的属于市场结算，不算「观点变化」，如实跳过。
    """
    if len(prices) < 2:
        return None
    ordered = sorted(prices, key=lambda x: x[0])
    first, last = ordered[0], ordered[-1]
    if last[1] <= 0.02 or last[1] >= 0.98:
        return None  # resolution, not a probability shift
    delta = float(last[1]) - float(first[1])
    if abs(delta) < threshold:
        return None
    return {
        "delta": round(delta, 4),
        "from": round(float(first[1]), 4),
        "to": round(float(last[1]), 4),
        "n_obs": len(ordered),
        "window_start": first[0].isoformat(),
        "window_end": last[0].isoformat(),
    }


def anomaly_from_closes(closes: list[float], z_threshold: float = 3.0) -> dict | None:
    """日收益 z-score 异常检测（纯函数）。closes 为按时间升序的日收盘序列。"""
    if len(closes) < 31:
        return None
    rets = [closes[i] / closes[i - 1] - 1 for i in range(1, len(closes)) if closes[i - 1]]
    if len(rets) < 30:
        return None
    last = rets[-1]
    hist = rets[:-1]
    mean = sum(hist) / len(hist)
    var = sum((r - mean) ** 2 for r in hist) / len(hist)
    std = var ** 0.5
    if std <= 1e-9:
        return None
    z = (last - mean) / std
    if abs(z) < z_threshold:
        return None
    return {"z": round(float(z), 3), "ret": round(float(last), 5), "std": round(float(std), 5), "n_hist": len(hist)}


def _key(*parts) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()[:24]


def _insert_event(s, event_key: str, **kw) -> bool:
    res = s.execute(
        text(
            "insert into detected_events (event_key, title, category, kind, source, first_published_at, "
            "importance, confidence, related_assets, related_markets, potential_impact, payload) "
            "values (:k, :t, :c, :kind, :src, :fp, :imp, :conf, :assets, :mkts, :pi, cast(:p as jsonb)) "
            "on conflict (event_key) do nothing"
        ),
        {
            "k": event_key, "t": kw["title"], "c": kw.get("category", "uncategorized"),
            "kind": kw["kind"], "src": kw.get("source", ""), "fp": kw.get("first_published_at"),
            "imp": kw.get("importance"), "conf": kw.get("confidence"),
            "assets": kw.get("related_assets", []), "mkts": kw.get("related_markets", []),
            "pi": kw.get("potential_impact", ""),
            "p": json.dumps(kw.get("payload", {}), ensure_ascii=False, default=str),
        },
    )
    return (res.rowcount or 0) > 0


def detect_news_events(s) -> int:
    """重要新闻 → 事件。importance≥3 或高信号关键词。48h 窗口，event_key 去重。"""
    rows = s.execute(
        text(
            "select news_id, url_hash, title, source, published_at, first_seen_at, category, "
            "importance, sentiment, assets "
            "from news_items "
            "where coalesce(published_at, first_seen_at) > now() - interval '48 hours' "
            "order by coalesce(published_at, first_seen_at) desc limit 300"
        )
    ).all()
    created = 0
    for r in rows:
        cat, boost = classify_news(r.title)
        base_imp = float(r.importance) if r.importance else 0.0
        # 采集器目前不打分（importance=0）：由关键词信号派生重要性，如实标注来源
        if base_imp >= 3:
            importance = min(5.0, base_imp + boost)
        elif boost:
            importance = 3.0  # 高信号金融关键词（Fed/CPI/战争/破产等）值得立项研究
        elif cat != "uncategorized":
            importance = 2.0
        else:
            importance = 0.0
        if importance < 2.0:
            continue  # 不够重要，如实跳过
        if created >= 50:
            break  # 单轮上限，防止低信号新闻刷屏
        if _insert_event(
            s,
            _key("news", r.url_hash),
            title=(r.title or "")[:300],
            category=cat,
            kind="news_event",
            source=r.source or "",
            first_published_at=r.published_at or r.first_seen_at,
            importance=importance,
            confidence=0.6 if importance >= 3 else 0.4,
            related_assets=list(r.assets or []),
            potential_impact=f"news classified as {cat}; impact not yet verified",
            payload={"news_id": r.news_id, "url_hash": r.url_hash, "sentiment": r.sentiment,
                     "note": "external text treated as data only"},
        ):
            created += 1
    return created


def detect_polymarket_shifts(s) -> int:
    """24h 内 Polymarket 概率突变（|Δp| ≥ 0.05）→ 事件。按 (token, 当日) 去重。"""
    markets = s.execute(
        text(
            "select condition_id, question, tokens, volume from polymarket_markets "
            "where resolved = false limit 200"
        )
    ).all()
    today = utcnow().date().isoformat()
    created = 0
    for m in markets:
        for token_id in (m.tokens or []):
            prices = s.execute(
                text(
                    "select ts, probability from polymarket_prices "
                    "where token_id = :t and ts > now() - interval '24 hours' order by ts"
                ),
                {"t": str(token_id)},
            ).all()
            shift = shift_from_prices([(r.ts, r.probability) for r in prices])
            if shift is None:
                continue
            importance = min(5.0, 2.0 + abs(shift["delta"]) * 10)
            if _insert_event(
                s,
                _key("poly_shift", token_id, today),
                title=f"Polymarket 概率突变 {shift['from']:.2f}→{shift['to']:.2f}: {m.question[:200]}",
                category="prediction_market_event",
                kind="probability_shift",
                source="polymarket",
                first_published_at=None,
                importance=importance,
                confidence=min(0.9, 0.5 + shift["n_obs"] * 0.01),
                related_markets=[m.condition_id],
                potential_impact=f"market-implied probability moved {shift['delta']:+.2f} in 24h",
                payload={"token_id": str(token_id), "shift": shift, "volume": m.volume},
            ):
                created += 1
    return created


def detect_market_anomalies(s) -> int:
    """日收益 z-score ≥ 3 的市场异常波动 → 事件。按 (symbol, 当日) 去重。"""
    assets = s.execute(
        text("select asset_id, symbol, asset_class from assets where asset_class <> 'polymarket'")
    ).all()
    today = utcnow().date().isoformat()
    created = 0
    for a in assets:
        rows = s.execute(
            text(
                "select date_trunc('day', ts) d, (array_agg(close order by ts desc))[1] c "
                "from market_bars where asset_id = :aid and ts > now() - interval '180 days' "
                "group by 1 order by 1"
            ),
            {"aid": a.asset_id},
        ).all()
        closes = [float(r.c) for r in rows if r.c is not None]
        det = anomaly_from_closes(closes)
        if det is None:
            continue
        if _insert_event(
            s,
            _key("anomaly", a.symbol, today),
            title=f"{a.symbol} 异常波动：日收益 {det['ret'] * 100:+.2f}%（z={det['z']:+.1f}）",
            category="market_anomaly",
            kind="market_anomaly",
            source="market_bars",
            importance=min(5.0, 2.0 + abs(det["z"]) * 0.5),
            confidence=0.7,
            related_assets=[a.symbol],
            potential_impact="statistical anomaly vs trailing daily-return distribution; cause unverified",
            payload={"symbol": a.symbol, "asset_class": a.asset_class, **det},
        ):
            created += 1
    return created


def detect_events() -> dict:
    """运行全部事件检测器，返回真实计数。"""
    with SessionLocal() as s:
        news_n = detect_news_events(s)
        poly_n = detect_polymarket_shifts(s)
        anomaly_n = detect_market_anomalies(s)
        # 事件 → 资产 的知识图谱边（hypothesis 状态，附证据）
        edges = _link_events_to_assets(s)
        s.commit()
    log.info("detected events: news=%d poly=%d anomaly=%d edges=%d", news_n, poly_n, anomaly_n, edges)
    return {"news_events": news_n, "probability_shifts": poly_n, "market_anomalies": anomaly_n, "kg_edges": edges}


def _link_events_to_assets(s) -> int:
    """为新事件的 related_assets 建立 influences 假设边（未验证，只作 hypothesis）。"""
    rows = s.execute(
        text(
            "select event_id, event_key, title, category, related_assets from detected_events "
            "where detected_at > now() - interval '24 hours' and cardinality(related_assets) > 0 limit 100"
        )
    ).all()
    created = 0
    for r in rows:
        for sym in r.related_assets[:6]:
            ek = _key("kg", "event", r.event_key, "asset", sym)
            res = s.execute(
                text(
                    "insert into knowledge_graph_edges (edge_key, src_type, src_id, relation, dst_type, dst_id, "
                    "confidence, evidence, status) "
                    "values (:k, 'event', :src, 'influences', 'asset', :dst, 0.3, cast(:e as jsonb), 'hypothesis') "
                    "on conflict (edge_key) do nothing"
                ),
                {
                    "k": ek, "src": r.event_key, "dst": sym,
                    "e": json.dumps({"event_title": r.title[:200], "category": r.category,
                                     "note": "unverified statistical linkage"}, ensure_ascii=False),
                },
            )
            created += res.rowcount or 0
    return created
