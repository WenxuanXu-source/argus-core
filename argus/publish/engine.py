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
from argus.publish import stock as stock_publish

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
            "agents": _agents(s),
            "predictions": _predictions(s),
            "portfolio": _portfolio(s),
            "risk": _risk(s),
            "research": _research(s),
            "models": _models(s),
            "aie": _aie(s),
            "daily_brief": _daily_brief(s),
        }
        stock_snapshot = stock_publish.build_snapshot(s, generated_at)
    from argus.stock.outlook import export_payload as export_stock_outlook
    stock_snapshot["outlook"] = export_stock_outlook()

    data_dir = REPO_DIR / "data"
    (data_dir / "markets").mkdir(parents=True, exist_ok=True)
    (data_dir / "polymarket").mkdir(parents=True, exist_ok=True)
    (data_dir / "news").mkdir(parents=True, exist_ok=True)
    (data_dir / "intelligence").mkdir(parents=True, exist_ok=True)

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
    for name in ("agents", "predictions", "portfolio", "risk", "research", "models", "aie", "daily_brief"):
        (data_dir / "intelligence" / f"{name}.json").write_text(
            json.dumps(snapshot[name], ensure_ascii=False, indent=1, default=str), encoding="utf-8"
        )
    stock_files = stock_publish.write_snapshot(data_dir / "stock", stock_snapshot)

    if not (REPO_DIR / "README.md").exists():
        (REPO_DIR / "README.md").write_text(
            "# ARGUS Data\n\nARGUS Core 定期导出的 JSON 市场数据快照。静态网站经 "
            "raw.githubusercontent.com 读取。数据仅由 ARGUS Core 自动发布，勿手动修改。\n",
            encoding="utf-8",
        )

    _git_push(generated_at)

    return {
        "published_at": generated_at,
        "files": 15 + stock_files,
        "equity_symbols": len(snapshot["markets"]["equity"]),
        "stock_focus_symbols": stock_snapshot["manifest"]["focus"]["available"],
        "stock_broad_rows": len(stock_snapshot["broad_us"]["rows"]),
        "crypto_symbols": len(snapshot["markets"]["crypto"]),
        "polymarket_markets": len(snapshot["polymarket"]),
        "news_items": len(snapshot["news"]),
        "agents": len(snapshot["agents"]["reports"]),
        "predictions": len(snapshot["predictions"]["recent"]),
        "aie_events": len(snapshot["aie"]["events"]),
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
    asset_classes: dict[str, str] = {}
    for symbol, cls, ts, close, volume, source in rows:
        asset_classes[symbol] = cls
        by_symbol.setdefault(symbol, []).append(
            {"ts": ts.isoformat(), "close": close, "volume": volume, "source": source}
        )

    out = []
    for symbol, bars in sorted(by_symbol.items()):
        latest = bars[-1]
        entry = {
            "symbol": symbol,
            "asset_class": asset_classes[symbol],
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


def _agents(s) -> dict:
    rows = s.execute(
        text(
            """
            select distinct on (agent_id) agent_id, task, status, started_at, finished_at, log
            from agent_runs order by agent_id, started_at desc
            """
        )
    ).all()
    reports = []
    for r in rows:
        narrative = None
        facts = {}
        try:
            parsed = json.loads(r.log) if r.log else {}
            narrative = parsed.get("narrative")
            facts = parsed.get("facts", {})
        except Exception:
            pass
        reports.append(
            {
                "agent_id": r.agent_id, "task": r.task, "status": r.status,
                "started_at": r.started_at.isoformat() if r.started_at else None,
                "finished_at": r.finished_at.isoformat() if r.finished_at else None,
                "narrative": narrative, "facts": facts,
            }
        )
    return {"generated_at": datetime.now(timezone.utc).isoformat(), "reports": reports}


def _predictions(s) -> dict:
    recent = [
        {
            "prediction_id": r.prediction_id, "symbol": r.symbol, "asset_class": r.asset_class,
            "prediction_time": r.prediction_time.isoformat(), "direction": r.direction,
            "probability": r.probability, "reference_price": r.reference_price,
            "target_price": r.target_price, "horizon": r.horizon, "model_id": r.model_id,
            "model_version": r.model_version, "expires_at": r.expires_at.isoformat(),
            "rationale": r.rationale,
        }
        for r in s.execute(
            text(
                """
                select p.prediction_id, a.symbol, a.asset_class, p.prediction_time, p.direction,
                       p.probability, p.reference_price, p.target_price, p.horizon, p.model_id,
                       p.model_version, p.expires_at, p.rationale
                from predictions p left join assets a on a.asset_id = p.asset_id
                order by p.prediction_time desc limit 100
                """
            )
        )
    ]
    evals = [
        {
            "prediction_id": r.prediction_id, "symbol": r.symbol, "model_id": r.model_id,
            "evaluated_at": r.evaluated_at.isoformat(), "brier": r.brier, "log_loss": r.log_loss,
            "directional_hit": r.directional_hit, "actual_outcome": r.actual_outcome,
        }
        for r in s.execute(
            text(
                """
                select e.prediction_id, a.symbol, p.model_id, e.evaluated_at, e.brier, e.log_loss,
                       e.directional_hit, e.actual_outcome
                from prediction_evaluations e
                join predictions p on p.prediction_id = e.prediction_id
                left join assets a on a.asset_id = p.asset_id
                order by e.evaluated_at desc limit 100
                """
            )
        )
    ]
    by_model = [
        {"model_id": r.model_id, "n": r.n, "mean_brier": r.mean_brier, "hits": r.hits}
        for r in s.execute(
            text(
                """
                select p.model_id, count(*) n, round(avg(e.brier)::numeric, 4) mean_brier,
                       sum(case when e.directional_hit then 1 else 0 end) hits
                from predictions p join prediction_evaluations e on e.prediction_id = p.prediction_id
                where e.brier is not null group by p.model_id
                """
            )
        )
    ]
    return {"recent": recent, "evaluations": evals, "by_model": by_model}


def _portfolio(s) -> dict:
    snaps = [
        {
            "ts": r.ts.isoformat(), "nav": r.nav, "cash": r.cash, "exposure": r.exposure,
            "drawdown": r.drawdown, "volatility": r.volatility, "sharpe": r.sharpe, "weights": r.weights,
        }
        for r in s.execute(
            text(
                "select ts, nav, cash, exposure, drawdown, volatility, sharpe, weights "
                "from portfolio_snapshots where portfolio_id='paper_main' order by ts desc limit 180"
            )
        )
    ]
    positions = [
        {"symbol": r.symbol, "qty": r.qty, "avg_cost": r.avg_cost}
        for r in s.execute(
            text(
                "select a.symbol, p.qty, p.avg_cost from positions p "
                "join assets a on a.asset_id=p.asset_id where p.portfolio_id='paper_main' and p.qty > 0"
            )
        )
    ]
    trades = [
        {
            "ts": r.ts.isoformat(), "symbol": r.symbol, "side": r.side, "qty": r.qty,
            "price": r.price, "fee": r.fee, "realized_pnl": r.realized_pnl, "rationale": r.rationale,
        }
        for r in s.execute(
            text(
                "select t.ts, a.symbol, t.side, t.qty, t.price, t.fee, t.realized_pnl, t.rationale "
                "from trades t left join assets a on a.asset_id=t.asset_id "
                "where t.portfolio_id='paper_main' order by t.ts desc limit 100"
            )
        )
    ]
    return {"portfolio_id": "paper_main", "snapshots": list(reversed(snaps)), "positions": positions, "trades": trades}


def _risk(s) -> dict:
    limits = {r.limit_key: r.value for r in s.execute(text("select limit_key, value from risk_limits"))}
    ks = s.execute(
        text("select armed, triggered_at, trigger_reason from kill_switch_state where id=1")
    ).one_or_none()
    gate = s.execute(text("select enabled from live_trading_gate where id=1")).one_or_none()
    events = [
        {"ts": r.ts.isoformat(), "severity": r.severity, "rule": r.rule, "detail": r.detail, "action_taken": r.action_taken}
        for r in s.execute(text("select ts, severity, rule, detail, action_taken from risk_events order by ts desc limit 30"))
    ]
    return {
        "limits": limits,
        "kill_switch": {"armed": ks.armed, "triggered_at": ks.triggered_at.isoformat() if ks and ks.triggered_at else None,
                        "reason": ks.trigger_reason if ks else None},
        "live_trading_enabled": bool(gate.enabled) if gate else False,
        "events": events,
    }


def _research(s) -> dict:
    hyps = [
        {"research_id": r.research_id, "question": r.question, "hypothesis": r.hypothesis,
         "status": r.status, "created_at": r.created_at.isoformat()}
        for r in s.execute(
            text("select research_id, question, hypothesis, status, created_at from research_hypotheses order by created_at desc limit 30")
        )
    ]
    exps = [
        {"experiment_id": r.experiment_id, "research_id": r.research_id, "status": r.status,
         "conclusion": r.conclusion, "limitations": r.limitations, "results": r.results,
         "ran_at": r.ran_at.isoformat()}
        for r in s.execute(
            text("select experiment_id, research_id, status, conclusion, limitations, results, ran_at from experiments order by ran_at desc limit 30")
        )
    ]
    return {"hypotheses": hyps, "experiments": exps}


def _models(s) -> dict:
    models = [
        {"model_id": r.model_id, "name": r.name, "family": r.family, "task": r.task, "status": r.status}
        for r in s.execute(text("select model_id, name, family, task, status from models order by model_id"))
    ]
    versions = [
        {"model_id": r.model_id, "version": r.version, "trained_at": r.trained_at.isoformat() if r.trained_at else None,
         "train_window": r.train_window, "oos_metrics": r.oos_metrics}
        for r in s.execute(text("select model_id, version, trained_at, train_window, oos_metrics from model_versions order by trained_at desc limit 30"))
    ]
    backtests = [
        {"ran_at": r.ran_at.isoformat(), "strategy_id": r.strategy_id, "mode": r.mode, "period": r.period, "metrics": r.metrics}
        for r in s.execute(text("select ran_at, strategy_id, mode, period, metrics from backtest_runs order by ran_at desc limit 40"))
    ]
    return {"models": models, "versions": versions, "backtests": backtests}


def _aie(s) -> dict:
    """ARGUS 2.0 AIE 快照：事件、研究计划、反思、评分卡、知识图谱边、改进提案。"""
    events = [
        {"event_key": r.event_key, "title": r.title, "category": r.category, "kind": r.kind,
         "importance": r.importance, "confidence": r.confidence, "status": r.status,
         "detected_at": r.detected_at.isoformat() if r.detected_at else None,
         "related_assets": list(r.related_assets or []), "source": r.source}
        for r in s.execute(
            text("select event_key, title, category, kind, importance, confidence, status, detected_at, "
                 "related_assets, source from detected_events order by detected_at desc limit 60")
        )
    ]
    plans = [
        {"plan_id": r.plan_id, "question": r.question, "origin": r.origin, "priority": r.priority,
         "status": r.status, "created_at": r.created_at.isoformat()}
        for r in s.execute(
            text("select plan_id, question, origin, priority, status, created_at from research_plans "
                 "order by priority desc, created_at desc limit 30")
        )
    ]
    reflections = [
        {"period": r.period.isoformat(), "kind": r.kind, "summary": r.summary,
         "narrative": r.narrative, "findings": r.findings,
         "created_at": r.created_at.isoformat()}
        for r in s.execute(
            text("select period, kind, summary, narrative, findings, created_at from reflections "
                 "order by created_at desc limit 14")
        )
    ]
    scorecards = [
        {"agent_id": r.agent_id, "period": r.period.isoformat(), "score": r.score, "metrics": r.metrics}
        for r in s.execute(
            text("select agent_id, period, score, metrics from agent_scorecards "
                 "where period = (select max(period) from agent_scorecards) order by score desc nulls last")
        )
    ]
    edges = [
        {"src": f"{r.src_type}:{r.src_id}", "relation": r.relation, "dst": f"{r.dst_type}:{r.dst_id}",
         "confidence": r.confidence, "status": r.status, "evidence": r.evidence,
         "created_at": r.created_at.isoformat()}
        for r in s.execute(
            text("select src_type, src_id, relation, dst_type, dst_id, confidence, status, evidence, created_at "
                 "from knowledge_graph_edges order by created_at desc limit 40")
        )
    ]
    improvements = [
        {"kind": r.kind, "proposal": r.proposal, "priority": r.priority, "status": r.status,
         "evidence": r.evidence, "created_at": r.created_at.isoformat()}
        for r in s.execute(
            text("select kind, proposal, priority, status, evidence, created_at from improvement_actions "
                 "order by priority desc, created_at desc limit 30")
        )
    ]
    return {"generated_at": datetime.now(timezone.utc).isoformat(),
            "events": events, "research_plans": plans, "reflections": reflections,
            "scorecards": scorecards, "knowledge_edges": edges, "improvements": improvements}


def _daily_brief(s) -> dict:
    row = s.execute(
        text("select brief_date, created_at, brief, narrative from daily_briefs "
             "order by brief_date desc limit 1")
    ).one_or_none()
    if row is None:
        return {"brief_date": None, "note": "尚无每日简报——AIE 循环运行后自动生成"}
    return {"brief_date": row.brief_date.isoformat(), "created_at": row.created_at.isoformat(),
            "narrative": row.narrative, "sections": (row.brief or {}).get("sections", {})}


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
