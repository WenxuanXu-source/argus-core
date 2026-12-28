"""BRIEF 阶段：ARGUS Daily Intelligence Brief（规格 §15，12 个章节）。

全部章节由真实 SQL 查询构建；无数据的章节如实标注「无数据/数据不足」。
简报写入 daily_briefs（brief_date 唯一，重跑覆盖当日简报），并由 publish/engine.py 导出。
可选 Ollama 叙述（仅基于事实 JSON；不可用时降级，绝不让 LLM 产生数字）。
"""

import json
import logging
from datetime import datetime, timezone

from sqlalchemy import text

from argus.db.session import SessionLocal

log = logging.getLogger("argus.aie.reports")

MARKET_SYMBOLS = ["^GSPC", "^IXIC", "^DJI", "^VIX", "SPY", "QQQ", "BTCUSDT", "ETHUSDT", "DGS10"]
MACRO_BRIEF_KEYS = ["DFEDTARU", "DGS10", "DGS2", "T10YIE", "CPIAUCSL", "CPILFESL", "UNRATE", "PAYEMS", "DTWEXBGS", "DCOILWTICO"]


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(v):
    return v.isoformat() if v else None


def _market_overview(s) -> list[dict]:
    out = []
    for sym in MARKET_SYMBOLS:
        r = s.execute(
            text(
                "with b as (select close, ts, row_number() over (order by ts desc) rn "
                "from market_bars m join assets a on a.asset_id=m.asset_id where a.symbol=:sym) "
                "select (select close from b where rn=1) last_close, "
                "(select ts from b where rn=1) last_ts, "
                "(select close from b where rn=2) prev_close"
            ),
            {"sym": sym},
        ).one_or_none()
        if not r or r.last_close is None or r.prev_close is None:
            continue
        out.append({
            "symbol": sym, "last_close": r.last_close, "last_ts": _iso(r.last_ts),
            "change_1d_pct": round((float(r.last_close) / float(r.prev_close) - 1) * 100, 3),
        })
    return out


def _macro_intel(s) -> list[dict]:
    out = []
    for sid in MACRO_BRIEF_KEYS:
        r = s.execute(
            text(
                "select o.obs_date, o.value, m.title, m.units from macro_observations o "
                "join macro_series m on m.series_id=o.series_id "
                "where o.series_id=:sid and o.obs_date=(select max(obs_date) from macro_observations where series_id=:sid) "
                "and o.vintage_date=(select max(vintage_date) from macro_observations where series_id=:sid and obs_date=o.obs_date)"
            ),
            {"sid": sid},
        ).one_or_none()
        if r:
            out.append({"series_id": sid, "title": r.title, "value": r.value, "units": r.units,
                        "obs_date": r.obs_date.isoformat()})
    return out


def build_brief_payload(s) -> dict:
    today = utcnow().date()

    # 1. Executive Summary：当日 top 事件 + 关键数字
    top_events = [
        {"title": r.title, "category": r.category, "kind": r.kind,
         "importance": r.importance, "detected_at": _iso(r.detected_at)}
        for r in s.execute(
            text(
                "select title, category, kind, importance, detected_at from detected_events "
                "where detected_at::date = current_date order by importance desc nulls last, detected_at desc limit 5"
            )
        )
    ]
    exec_stats = {
        "events_today": s.execute(text("select count(*) from detected_events where detected_at::date = current_date")).scalar_one(),
        "news_24h": s.execute(text("select count(*) from news_items where first_seen_at > now() - interval '24 hours'")).scalar_one(),
        "predictions_open": s.execute(text("select count(*) from predictions where expires_at >= now()")).scalar_one(),
    }

    # 4. News Intelligence
    news = [
        {"title": r.title, "source": r.source, "published_at": _iso(r.published_at),
         "importance": r.importance, "sentiment": r.sentiment, "url": r.url}
        for r in s.execute(
            text(
                "select title, source, published_at, importance, sentiment, url from news_items "
                "where first_seen_at > now() - interval '24 hours' "
                "order by coalesce(importance,0) desc, published_at desc nulls last limit 10"
            )
        )
    ]

    # 5. Prediction Markets：当日概率突变事件
    poly_shifts = [
        {"title": r.title, "importance": r.importance, "payload": r.payload}
        for r in s.execute(
            text(
                "select title, importance, payload from detected_events "
                "where kind='probability_shift' and detected_at::date = current_date "
                "order by importance desc limit 5"
            )
        )
    ]

    # 6. Cross-Market Analysis：最新知识图谱假设边
    cross = [
        {"src": f"{r.src_type}:{r.src_id}", "relation": r.relation, "dst": f"{r.dst_type}:{r.dst_id}",
         "confidence": r.confidence, "status": r.status, "evidence": r.evidence}
        for r in s.execute(
            text(
                "select src_type, src_id, relation, dst_type, dst_id, confidence, status, evidence "
                "from knowledge_graph_edges order by created_at desc limit 8"
            )
        )
    ]

    # 7. ARGUS Predictions：当日新预测 + 即将到期
    preds_new = [
        {"symbol": r.symbol, "direction": r.direction, "probability": r.probability,
         "horizon": r.horizon, "model_id": r.model_id, "expires_at": _iso(r.expires_at)}
        for r in s.execute(
            text(
                "select a.symbol, p.direction, p.probability, p.horizon, p.model_id, p.expires_at "
                "from predictions p join assets a on a.asset_id=p.asset_id "
                "where p.prediction_time::date = current_date order by p.prediction_time desc limit 10"
            )
        )
    ]
    preds_soon = s.execute(
        text("select count(*) from predictions where expires_at between now() and now() + interval '3 days'")
    ).scalar_one()

    # 8. Portfolio Review
    snap = s.execute(
        text(
            "select ts, nav, cash, exposure, drawdown, sharpe from portfolio_snapshots "
            "where portfolio_id='paper_main' order by ts desc limit 1"
        )
    ).one_or_none()
    n_trades = s.execute(text("select count(*) from trades where portfolio_id='paper_main'")).scalar_one()
    portfolio = ({"ts": _iso(snap.ts), "nav": snap.nav, "cash": snap.cash, "exposure": snap.exposure,
                  "drawdown": snap.drawdown, "sharpe": snap.sharpe, "total_trades": n_trades}
                 if snap else {"note": "尚无组合快照", "total_trades": n_trades})

    # 9. Risk Assessment
    risk_events = [
        {"ts": _iso(r.ts), "severity": r.severity, "rule": r.rule}
        for r in s.execute(text("select ts, severity, rule from risk_events order by ts desc limit 5"))
    ]
    kill = s.execute(text("select armed, trigger_reason from kill_switch_state where id=1")).one_or_none()

    # 10. Research Discoveries：当日研究计划 + 最近实验
    plans_today = [
        {"question": r.question, "priority": r.priority, "origin": r.origin}
        for r in s.execute(
            text("select question, priority, origin from research_plans where created_at::date = current_date "
                 "order by priority desc limit 8")
        )
    ]
    experiments = [
        {"research_id": r.research_id, "status": r.status, "conclusion": r.conclusion[:200],
         "ran_at": _iso(r.ran_at)}
        for r in s.execute(text("select research_id, status, conclusion, ran_at from experiments "
                                "order by ran_at desc limit 5"))
    ]

    # 11. Self-Reflection：当日反思
    refl = s.execute(
        text("select summary, findings, narrative from reflections where kind='daily' and period=current_date "
             "order by created_at desc limit 1")
    ).one_or_none()
    reflection = None
    if refl:
        findings = refl.findings if isinstance(refl.findings, list) else json.loads(refl.findings or "[]")
        reflection = {"summary": refl.summary, "narrative": refl.narrative,
                      "warnings": [f["observation"] for f in findings if f.get("severity") == "warning"]}

    # 12. Next Priorities：高优先级待办计划 + 即将到期预测 + 待评估
    next_priorities = [
        {"item": r.question, "priority": r.priority, "type": "research_plan"}
        for r in s.execute(
            text("select question, priority from research_plans where status='proposed' "
                 "order by priority desc limit 5")
        )
    ]
    if preds_soon:
        next_priorities.append({"item": f"{preds_soon} 条预测将在 3 日内到期，届时自动评估", "priority": 3.0,
                                "type": "prediction_expiry"})

    # 2/3 章节
    market_overview = _market_overview(s)
    macro = _macro_intel(s)

    brief = {
        "brief_date": today.isoformat(),
        "generated_at": utcnow().isoformat(),
        "sections": {
            "1_executive_summary": {"top_events": top_events, "stats": exec_stats},
            "2_market_overview": market_overview or {"note": "无最新行情数据"},
            "3_macro_intelligence": macro or {"note": "无宏观数据"},
            "4_news_intelligence": news or {"note": "24h 内无新采集新闻"},
            "5_prediction_markets": poly_shifts or {"note": "当日无显著概率突变（阈值 |Δp|≥0.05）"},
            "6_cross_market_analysis": cross or {"note": "尚无跨市场关联记录"},
            "7_argus_predictions": {"new_today": preds_new or [], "expiring_within_3d": preds_soon},
            "8_portfolio_review": portfolio,
            "9_risk_assessment": {"recent_risk_events": risk_events or [],
                                  "kill_switch_armed": bool(kill.armed) if kill else False,
                                  "kill_switch_reason": (kill.trigger_reason if kill else None)},
            "10_research_discoveries": {"plans_today": plans_today or [], "recent_experiments": experiments or []},
            "11_self_reflection": reflection or {"note": "当日反思尚未生成"},
            "12_next_priorities": next_priorities or [{"item": "无待办优先级（数据不足）", "priority": 0, "type": "none"}],
        },
    }
    return brief


def build_daily_brief() -> dict:
    with SessionLocal() as s:
        brief = build_brief_payload(s)
        narrative = None
        try:
            from argus.intelligence import ollama

            if ollama.available():
                facts = {
                    "exec": brief["sections"]["1_executive_summary"],
                    "markets": brief["sections"]["2_market_overview"],
                    "risks": brief["sections"]["9_risk_assessment"],
                }
                narrative = ollama.narrate(
                    "你是 ARGUS 每日情报简报的摘要撰写模块。只依据给定事实撰写执行摘要，禁止编造任何数字。",
                    json.dumps(facts, ensure_ascii=False, default=str),
                )
        except Exception:
            narrative = None
        s.execute(
            text(
                "insert into daily_briefs (brief_date, brief, narrative) "
                "values (current_date, cast(:b as jsonb), :n) "
                "on conflict (brief_date) do update set brief = excluded.brief, "
                "narrative = excluded.narrative, created_at = now()"
            ),
            {"b": json.dumps(brief, ensure_ascii=False, default=str), "n": narrative},
        )
        s.commit()
    n_events = len(brief["sections"]["1_executive_summary"]["top_events"])
    log.info("daily brief built for %s (top_events=%d, llm=%s)",
             brief["brief_date"], n_events, narrative is not None)
    return {"brief_date": brief["brief_date"], "top_events": n_events, "llm_used": narrative is not None}
