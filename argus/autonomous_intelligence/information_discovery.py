"""DISCOVER 阶段：Information Discovery Engine（新颖性检测 + 跨市场关联发现）。

1. 新闻数量激增（24h 计数 vs 前 7 日均值，≥2× 且 ≥10 条）；
2. BTC–NASDAQ 相关性变化（近 30 日 vs 前 30 日日收益相关，|Δρ| ≥ 0.4）→ 写知识图谱假设边。

所有统计量来自真实数据；样本不足时如实跳过。相关性 ≠ 因果，边一律标记 hypothesis。
"""

import hashlib
import json
import logging
import math
from datetime import datetime, timezone

from sqlalchemy import text

from argus.autonomous_intelligence.event_detection import _insert_event
from argus.db.session import SessionLocal

log = logging.getLogger("argus.aie.discovery")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _key(*parts) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()[:24]


def _pearson(xs: list[float], ys: list[float]) -> float | None:
    n = len(xs)
    if n < 2 or n != len(ys):
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    cov = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    vx = sum((x - mx) ** 2 for x in xs)
    vy = sum((y - my) ** 2 for y in ys)
    if vx <= 0 or vy <= 0:
        return None
    return cov / math.sqrt(vx * vy)


def daily_returns(s, symbol: str, days: int) -> list[tuple]:
    """按日取收盘并计算日收益，返回 [(date, ret)] 升序。"""
    rows = s.execute(
        text(
            "select date_trunc('day', b.ts) d, (array_agg(b.close order by b.ts desc))[1] c "
            "from market_bars b join assets a on a.asset_id = b.asset_id "
            "where a.symbol = :sym and b.ts > now() - make_interval(days => :days) "
            "group by 1 order by 1"
        ),
        {"sym": symbol, "days": days},
    ).all()
    closes = [(r.d.date(), float(r.c)) for r in rows if r.c is not None]
    return [
        (closes[i][0], closes[i][1] / closes[i - 1][1] - 1)
        for i in range(1, len(closes))
    ]


def detect_news_surge(s) -> int:
    today_n = s.execute(
        text("select count(*) from news_items where first_seen_at > now() - interval '24 hours'")
    ).scalar_one()
    prev_avg = s.execute(
        text(
            "select coalesce(avg(c), 0) from (select count(*) c from news_items "
            "where first_seen_at between now() - interval '8 days' and now() - interval '1 day' "
            "group by date_trunc('day', first_seen_at)) t"
        )
    ).scalar_one()
    prev_avg = float(prev_avg or 0)
    if today_n < 10 or prev_avg <= 0 or today_n < 2 * prev_avg:
        return 0
    today = utcnow().date().isoformat()
    ok = _insert_event(
        s,
        _key("news_surge", today),
        title=f"新闻量激增：24h 采集 {today_n} 条（前 7 日均值 {prev_avg:.1f}）",
        category="information_surge",
        kind="novelty",
        source="news_items",
        importance=min(5.0, 2.0 + (today_n / max(prev_avg, 1)) * 0.5),
        confidence=0.8,
        potential_impact="information flow surge; may indicate a major developing story",
        payload={"today_count": today_n, "prev_7d_avg": round(prev_avg, 2)},
    )
    return 1 if ok else 0


def detect_correlation_change(s, pair: tuple[str, str] = ("BTCUSDT", "^IXIC")) -> int:
    """近 30 个交易日 vs 前 30 个交易日收益相关性变化 → novelty 事件 + correlates_with 假设边。"""
    a_sym, b_sym = pair
    # 150 日历日 ≈ 100 个交易日（股指仅工作日有数据），保证前窗 ≥ 30
    rets_a = daily_returns(s, a_sym, 150)
    rets_b = daily_returns(s, b_sym, 150)
    if len(rets_a) < 65 or len(rets_b) < 65:
        log.info("correlation check skipped: insufficient history (%s=%d, %s=%d)", a_sym, len(rets_a), b_sym, len(rets_b))
        return 0
    # 按共同日期对齐
    b_map = dict(rets_b)
    aligned = [(d, r, b_map[d]) for d, r in rets_a if d in b_map]
    if len(aligned) < 65:
        log.info("correlation check skipped: only %d aligned days", len(aligned))
        return 0
    recent = aligned[-30:]
    prior = aligned[-60:-30]
    if len(prior) < 20:
        return 0
    rho_recent = _pearson([r[1] for r in recent], [r[2] for r in recent])
    rho_prior = _pearson([r[1] for r in prior], [r[2] for r in prior])
    if rho_recent is None or rho_prior is None:
        return 0
    delta = rho_recent - rho_prior
    evidence = {
        "pair": [a_sym, b_sym], "rho_recent_30d": round(rho_recent, 3),
        "rho_prior_30d": round(rho_prior, 3), "delta": round(delta, 3),
        "n_recent": len(recent), "n_prior": len(prior),
        "note": "statistical association only; not causal",
    }
    today = utcnow().date().isoformat()
    created = 0
    if abs(delta) >= 0.4:
        if _insert_event(
            s,
            _key("corr_change", a_sym, b_sym, today),
            title=f"相关性突变：{a_sym}–{b_sym} 30 日相关 {rho_prior:+.2f} → {rho_recent:+.2f}",
            category="cross_market",
            kind="novelty",
            source="market_bars",
            importance=min(5.0, 2.5 + abs(delta) * 2),
            confidence=0.7,
            related_assets=[a_sym, b_sym],
            potential_impact="correlation regime change; diversification assumptions may be stale",
            payload=evidence,
        ):
            created += 1
    # 无论是否突变，记录当前相关性为知识图谱假设边（每日去重）
    ek = _key("kg", "corr", a_sym, b_sym, today)
    s.execute(
        text(
            "insert into knowledge_graph_edges (edge_key, src_type, src_id, relation, dst_type, dst_id, "
            "confidence, evidence, status) "
            "values (:k, 'asset', :a, 'correlates_with', 'asset', :b, :conf, cast(:e as jsonb), 'hypothesis') "
            "on conflict (edge_key) do nothing"
        ),
        {"k": ek, "a": a_sym, "b": b_sym,
         "conf": round(min(0.9, abs(rho_recent)), 3),
         "e": json.dumps(evidence, ensure_ascii=False)},
    )
    return created


def discover() -> dict:
    with SessionLocal() as s:
        surge = detect_news_surge(s)
        corr = detect_correlation_change(s)
        s.commit()
    log.info("discovery: news_surge=%d correlation_events=%d", surge, corr)
    return {"news_surge": surge, "correlation_changes": corr}
