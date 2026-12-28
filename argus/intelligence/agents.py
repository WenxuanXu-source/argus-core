"""11 个 AI Agent 的每日周期：每个 Agent 从数据库读取真实事实 → 结构化分析
→（可选）Ollama 叙述辅助。所有数字来自 SQL 查询，LLM 只写叙述。

输出写入 agent_runs（log=事实 JSON + 叙述），文件副本存数据盘（可用时）。
"""

import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
from sqlalchemy import text

from argus.db.session import SessionLocal
from argus.intelligence import ollama
from argus.storage import find_data_volume

log = logging.getLogger("argus.intelligence")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _write_output(agent_id: str, task: str, payload: dict) -> str | None:
    vol = find_data_volume()
    if not vol.connected or not vol.root:
        return None
    d = Path(vol.root) / "AGENTS" / "REPORTS"
    d.mkdir(parents=True, exist_ok=True)
    fname = f"{agent_id}_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}.json"
    (d / fname).write_text(json.dumps(payload, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    return str(d / fname)


def _run_agent(s, agent_id: str, task: str, facts_fn, system_prompt: str) -> dict:
    started = utcnow()
    status = "ok"
    facts: dict = {}
    narrative = None
    err = None
    try:
        facts = facts_fn(s)
        if facts.get("_empty"):
            narrative = None
        else:
            narrative = ollama.narrate(system_prompt, json.dumps(facts, ensure_ascii=False, default=str))
    except Exception as exc:
        status = "error"
        err = str(exc)[:2000]
        log.exception("agent %s failed", agent_id)

    payload = {"agent": agent_id, "task": task, "facts": facts, "narrative": narrative, "error": err,
               "generated_at": started.isoformat(), "llm_used": narrative is not None}
    output_ref = _write_output(agent_id, task, payload)

    s.execute(
        text(
            "insert into agent_runs (agent_id, task, started_at, finished_at, status, output_ref, log) "
            "values (:a, :t, :st, now(), :status, :ref, :log)"
        ),
        {
            "a": agent_id, "t": task, "st": started, "status": status, "ref": output_ref,
            "log": json.dumps({"facts": facts, "narrative": narrative, "error": err}, ensure_ascii=False, default=str)[:20000],
        },
    )
    s.execute(text("update agents set status = :st where agent_id = :a"),
              {"st": "idle" if status == "ok" else "error", "a": agent_id})
    return {"agent": agent_id, "status": status, "llm_used": narrative is not None}


# ---------- 事实函数（全部真实 SQL） ----------

def _f_data_intelligence(s) -> dict:
    rows = s.execute(
        text(
            "select distinct on (source_id) source_id, status, last_update, missing, detail "
            "from source_health order by source_id, checked_at desc"
        )
    ).all()
    tasks = s.execute(
        text("select status, count(*) from tasks where started_at > now() - interval '24 hours' group by status")
    ).all()
    return {
        "sources": [{"id": r.source_id, "status": r.status, "last_update": str(r.last_update), "missing": r.missing, "detail": r.detail} for r in rows],
        "tasks_24h": {r.status: r.count for r in tasks},
    }


def _f_equity(s) -> dict:
    rows = s.execute(
        text(
            "with b as (select asset_id, ts, close, row_number() over (partition by asset_id order by ts desc) rn from market_bars) "
            "select a.symbol, max(case when rn=1 then close end) last, max(case when rn=2 then close end) prev "
            "from b join assets a on a.asset_id=b.asset_id where rn<=2 and a.asset_class in ('equity','index') "
            "group by a.symbol"
        )
    ).all()
    out = []
    for r in rows:
        chg = round((r.last / r.prev - 1) * 100, 3) if r.prev else None
        out.append({"symbol": r.symbol, "last": round(float(r.last), 2) if r.last else None, "chg_1d_pct": chg})
    out.sort(key=lambda x: (x["chg_1d_pct"] is None, -(x["chg_1d_pct"] or 0)))
    return {"_empty": not out, "quotes": out}


def _f_crypto(s) -> dict:
    rows = s.execute(
        text(
            "with b as (select asset_id, ts, close, row_number() over (partition by asset_id order by ts desc) rn from market_bars) "
            "select a.symbol, max(case when rn=1 then close end) last, max(case when rn=8 then close end) w "
            "from b join assets a on a.asset_id=b.asset_id where rn in (1,8) and a.asset_class='crypto' group by a.symbol"
        )
    ).all()
    deriv = s.execute(
        text(
            "with d as (select asset_id, funding_rate, open_interest, row_number() over (partition by asset_id order by ts desc) rn from crypto_derivatives) "
            "select a.symbol, d.funding_rate, d.open_interest from d join assets a on a.asset_id=d.asset_id where rn=1"
        )
    ).all()
    glob = s.execute(
        text(
            "select series_id, value from macro_observations o where series_id in ('CRYPTO_TOTAL_MCAP','BTC_DOMINANCE') "
            "and obs_date = (select max(obs_date) from macro_observations where series_id=o.series_id)"
        )
    ).all()
    quotes = [{"symbol": r.symbol, "last": round(float(r.last), 2) if r.last else None,
               "chg_7d_pct": round((float(r.last) / float(r.w) - 1) * 100, 3) if r.last and r.w else None} for r in rows]
    return {
        "_empty": not quotes,
        "quotes": quotes,
        "derivatives": [{"symbol": d.symbol, "funding_rate": d.funding_rate, "open_interest": d.open_interest} for d in deriv],
        "global": {g.series_id: g.value for g in glob},
    }


def _f_prediction_market(s) -> dict:
    rows = s.execute(
        text(
            "select question, volume, liquidity, end_date from polymarket_markets "
            "where resolved = false order by volume desc nulls last limit 10"
        )
    ).all()
    prices = s.execute(
        text(
            "select distinct on (token_id) token_id, probability, ts from polymarket_prices order by token_id, ts desc limit 200"
        )
    ).all()
    extremes = [p for p in prices if p.probability > 0.9 or p.probability < 0.1]
    return {
        "_empty": not rows,
        "top_markets": [{"question": r.question[:120], "volume": r.volume, "liquidity": r.liquidity, "end_date": str(r.end_date)} for r in rows],
        "n_prices_tracked": len(prices),
        "n_extreme_probs": len(extremes),
    }


def _f_macro(s) -> dict:
    rows = s.execute(
        text(
            "select o.series_id, o.value, o.obs_date, m.title from macro_observations o "
            "join macro_series m on m.series_id=o.series_id "
            "where o.series_id in ('DFEDTARU','DGS10','DGS2','T10YIE','CPIAUCSL','UNRATE','GOLD_PRICE_USD','DCOILWTICO','DTWEXBGS','CRYPTO_TOTAL_MCAP') "
            "and o.obs_date = (select max(obs_date) from macro_observations where series_id=o.series_id) "
            "and o.vintage_date = (select max(vintage_date) from macro_observations where series_id=o.series_id and obs_date=o.obs_date)"
        )
    ).all()
    return {"_empty": not rows, "latest": [{"series": r.series_id, "title": r.title[:60], "value": r.value, "as_of": str(r.obs_date)} for r in rows]}


def _f_news(s) -> dict:
    rows = s.execute(
        text(
            "select source, count(*) n from news_items where first_seen_at > now() - interval '24 hours' group by source order by n desc"
        )
    ).all()
    top = s.execute(
        text(
            "select title, source, published_at from news_items "
            "order by coalesce(published_at, first_seen_at) desc nulls last limit 8"
        )
    ).all()
    return {
        "_empty": not rows,
        "by_source_24h": {r.source: r.n for r in rows},
        "headlines": [{"title": t.title[:150], "source": t.source, "published_at": str(t.published_at)} for t in top],
    }


def _f_quant(s) -> dict:
    rows = s.execute(
        text(
            "select strategy_id, mode, metrics, period from backtest_runs order by ran_at desc limit 12"
        )
    ).all()
    return {
        "_empty": not rows,
        "recent_backtests": [{"strategy": r.strategy_id, "mode": r.mode, "period": r.period, "metrics": r.metrics} for r in rows],
    }


def _f_risk(s) -> dict:
    limits = {r.limit_key: r.value for r in s.execute(text("select limit_key, value from risk_limits"))}
    ks = s.execute(text("select armed, triggered_at, trigger_reason from kill_switch_state where id=1")).one()
    events = s.execute(
        text("select ts, severity, rule, action_taken from risk_events order by ts desc limit 5")
    ).all()
    snap = s.execute(
        text("select nav, cash, exposure, drawdown from portfolio_snapshots where portfolio_id='paper_main' order by ts desc limit 1")
    ).one_or_none()
    return {
        "limits": limits,
        "kill_switch": {"armed": ks.armed, "triggered_at": str(ks.triggered_at) if ks.triggered_at else None, "reason": ks.trigger_reason},
        "recent_events": [{"ts": str(e.ts), "severity": e.severity, "rule": e.rule, "action": e.action_taken} for e in events],
        "paper_portfolio": {"nav": snap.nav, "cash": snap.cash, "exposure": snap.exposure, "drawdown": snap.drawdown} if snap else None,
    }


def _f_model_eval(s) -> dict:
    tot = s.execute(
        text(
            "select p.model_id, count(*) n, round(avg(e.brier)::numeric, 4) brier, "
            "sum(case when e.directional_hit then 1 else 0 end) hits "
            "from predictions p join prediction_evaluations e on e.prediction_id=p.prediction_id "
            "where e.brier is not null group by p.model_id"
        )
    ).all()
    pending = s.execute(
        text("select count(*) from predictions p left join prediction_evaluations e on e.prediction_id=p.prediction_id where e.eval_id is null")
    ).scalar_one()
    active = s.execute(text("select count(*) from predictions")).scalar_one()
    return {
        "_empty": not tot and active == 0,
        "by_model": [{"model": r.model_id, "n_evaluated": r.n, "mean_brier": float(r.brier) if r.brier else None, "hits": r.hits} for r in tot],
        "total_predictions": int(active),
        "pending_evaluation": int(pending),
    }


def _f_rd(s) -> dict:
    from argus.rd import hypotheses as rd

    gen = rd.generate_hypotheses(s)
    exp = rd.run_experiments(s)
    rows = s.execute(
        text("select research_id, question, status from research_hypotheses order by created_at desc limit 5")
    ).all()
    return {
        "_empty": False,
        "generated": gen, "experiments_run": exp,
        "recent": [{"id": r.research_id, "question": r.question[:120], "status": r.status} for r in rows],
    }


def _f_chief(s) -> dict:
    latest_runs = s.execute(
        text(
            "select distinct on (agent_id) agent_id, status, finished_at, log from agent_runs "
            "where agent_id <> 'chief_analyst' order by agent_id, finished_at desc"
        )
    ).all()
    digest = {}
    for r in latest_runs:
        try:
            parsed = json.loads(r.log) if r.log else {}
            facts = parsed.get("facts", {})
            digest[r.agent_id] = {k: v for k, v in list(facts.items())[:4] if k != "_empty"}
        except Exception:
            digest[r.agent_id] = {"status": r.status}
    preds = s.execute(text("select count(*) from predictions where expires_at > now()")).scalar_one()
    snap = s.execute(
        text("select nav, drawdown from portfolio_snapshots where portfolio_id='paper_main' order by ts desc limit 1")
    ).one_or_none()
    return {
        "_empty": not digest,
        "team_digest": digest,
        "active_predictions": int(preds),
        "paper_nav": {"nav": snap.nav, "drawdown": snap.drawdown} if snap else None,
    }


AGENT_SPECS = [
    ("data_intelligence", "数据源与采集健康检查", _f_data_intelligence, "你是 ARGUS 数据情报分析师，汇报数据采集系统健康状况。"),
    ("equity_research", "美股每日研究", _f_equity, "你是 ARGUS 股票研究员，基于给定行情数据分析美股大盘。"),
    ("crypto_research", "加密市场每日研究", _f_crypto, "你是 ARGUS 加密市场研究员，基于给定行情与衍生品数据分析。"),
    ("prediction_market", "Polymarket 每日研究", _f_prediction_market, "你是 ARGUS 预测市场研究员，基于给定市场数据分析。"),
    ("macro_research", "宏观经济每日研究", _f_macro, "你是 ARGUS 宏观研究员，基于给定宏观序列最新值分析。"),
    ("news_intelligence", "新闻情报汇总", _f_news, "你是 ARGUS 新闻情报分析师，基于给定新闻统计与标题概述舆情。"),
    ("quant_research", "量化研究进展", _f_quant, "你是 ARGUS 量化研究员，基于给定回测结果评估策略表现。"),
    ("risk_manager", "风险监督报告", _f_risk, "你是 ARGUS 风险管理师，基于给定限额与组合状态评估风险。注意：你只有建议权，风控执行由独立模块负责。"),
    ("model_evaluation", "模型与预测评估", _f_model_eval, "你是 ARGUS 模型评估师，基于给定评估统计客观评价模型质量。"),
    ("rd", "自主研究假设生成", _f_rd, "你是 ARGUS 研发分析师，汇报自主生成的研究假设与实验结果。"),
    ("chief_analyst", "每日综合简报", _f_chief, "你是 ARGUS 首席分析师，综合各团队产出撰写当日简报。"),
]


def run_cycle() -> dict:
    results = []
    with SessionLocal() as s:
        for agent_id, task, fn, prompt in AGENT_SPECS:
            results.append(_run_agent(s, agent_id, task, fn, prompt))
            s.commit()
    ok = sum(1 for r in results if r["status"] == "ok")
    llm = sum(1 for r in results if r["llm_used"])
    return {"agents": len(results), "ok": ok, "llm_narratives": llm,
            "errors": [r["agent"] for r in results if r["status"] != "ok"]}
