"""REFLECT 阶段：Self-Reflection Engine（每日反思，规格 §9.1）。

反思基于真实记录：任务完成情况、Agent 运行、数据新鲜度、预测问责、事件流量。
每条 finding 附数据依据（evidence），绝不写「LLM 周记」式空话；数据不足时如实说明。
"""

import json
import logging
from datetime import datetime, timezone

from sqlalchemy import text

from argus.db.session import SessionLocal

log = logging.getLogger("argus.aie.self_reflection")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _collect_findings(s) -> tuple[list[dict], dict]:
    findings: list[dict] = []

    # 1. 今天收集了什么新信息？
    news_24h = s.execute(
        text("select count(*) from news_items where first_seen_at > now() - interval '24 hours'")
    ).scalar_one()
    events_24h = s.execute(
        text("select count(*), coalesce(max(importance), 0) from detected_events where detected_at > now() - interval '24 hours'")
    ).one()
    findings.append({
        "area": "information_intake", "severity": "info",
        "observation": f"24h 内采集新闻 {news_24h} 条，检测到事件 {events_24h[0]} 个（最高重要性 {events_24h[1]}）。",
        "evidence": {"news_24h": news_24h, "events_24h": events_24h[0], "max_importance": float(events_24h[1] or 0)},
    })

    # 2. 任务完成情况（系统是否健康运行）
    task_rows = s.execute(
        text(
            "select status, count(*) from tasks where scheduled_at > now() - interval '24 hours' group by status"
        )
    ).all()
    task_stats = {st: n for st, n in task_rows}
    n_err = task_stats.get("error", 0)
    n_all = sum(task_stats.values())
    sev = "warning" if n_all and n_err / n_all > 0.1 else "info"
    findings.append({
        "area": "task_completion", "severity": sev,
        "observation": f"24h 任务 {n_all} 个：{json.dumps(task_stats)}；错误率 {(n_err / n_all * 100) if n_all else 0:.1f}%。",
        "evidence": task_stats,
    })
    if n_err:
        err_kinds = [r.kind for r in s.execute(
            text("select distinct kind from tasks where status='error' and scheduled_at > now() - interval '24 hours' limit 5")
        )]
        findings.append({
            "area": "task_errors", "severity": "warning",
            "observation": f"出错任务类型：{', '.join(err_kinds)}。",
            "evidence": {"kinds": err_kinds},
        })

    # 3. Agent 工作质量
    agent_rows = s.execute(
        text(
            "select status, count(*) from agent_runs where started_at > now() - interval '24 hours' group by status"
        )
    ).all()
    agent_stats = {st: n for st, n in agent_rows}
    if agent_stats:
        findings.append({
            "area": "agent_runs", "severity": "warning" if agent_stats.get("error") else "info",
            "observation": f"24h Agent 运行：{json.dumps(agent_stats)}。",
            "evidence": agent_stats,
        })
    else:
        findings.append({
            "area": "agent_runs", "severity": "warning",
            "observation": "24h 内没有任何 Agent 运行记录。",
            "evidence": {},
        })

    # 4/5. 预测问责（哪些可以评价、哪些出现偏差）
    pred = s.execute(
        text(
            "select count(*) total, "
            "sum(case when expires_at < now() then 1 else 0 end) expired, "
            "sum(case when expires_at between now() and now() + interval '3 days' then 1 else 0 end) soon "
            "from predictions"
        )
    ).one()
    ev = s.execute(
        text(
            "select count(*) n, sum(case when directional_hit then 1 else 0 end) hits, "
            "round(avg(brier)::numeric, 4) mb from prediction_evaluations where brier is not null"
        )
    ).one()
    if ev.n and int(ev.n) >= 5:
        hit_rate = int(ev.hits or 0) / int(ev.n)
        findings.append({
            "area": "prediction_accuracy",
            "severity": "warning" if hit_rate < 0.4 else "info",
            "observation": f"已评估预测 {ev.n} 条：方向命中率 {hit_rate * 100:.1f}%，平均 Brier {ev.mb}。",
            "evidence": {"n": int(ev.n), "hits": int(ev.hits or 0), "mean_brier": float(ev.mb or 0)},
        })
    else:
        findings.append({
            "area": "prediction_accuracy", "severity": "info",
            "observation": (f"预测共 {pred.total} 条（已到期 {int(pred.expired or 0)}，3 日内到期 {int(pred.soon or 0)}），"
                            f"已评估 {int(ev.n or 0)} 条——样本不足 5 条，暂不做准确性结论（不虚构）。"),
            "evidence": {"total": pred.total, "expired": int(pred.expired or 0), "evaluated": int(ev.n or 0)},
        })

    # 6/7. 数据质量
    dq = {}
    for r in s.execute(
        text(
            "select distinct on (source_id) source_id, status, checked_at from source_health "
            "order by source_id, checked_at desc"
        )
    ):
        dq[r.source_id] = r.status
    bad = [k for k, v in dq.items() if v != "ok"]
    if bad:
        findings.append({
            "area": "data_quality", "severity": "warning",
            "observation": f"数据源异常：{', '.join(bad)}。",
            "evidence": {"unhealthy": bad, "health": dq},
        })
    else:
        findings.append({
            "area": "data_quality", "severity": "info",
            "observation": f"全部 {len(dq)} 个数据源健康状态正常。",
            "evidence": {"health": dq},
        })

    # 8. 值得进一步研究的问题（引用研究计划队列）
    open_plans = s.execute(
        text("select count(*) from research_plans where status = 'proposed'")
    ).scalar_one()
    findings.append({
        "area": "research_queue", "severity": "info",
        "observation": f"待处理研究计划 {open_plans} 项。",
        "evidence": {"proposed_plans": open_plans},
    })

    return findings, {"source_health": dq, "tasks_24h": task_stats}


def _summary_text(findings: list[dict]) -> str:
    warns = [f for f in findings if f["severity"] == "warning"]
    head = f"每日反思：{len(findings)} 项检查，其中 {len(warns)} 项需要关注。"
    if warns:
        head += " 关注项：" + "；".join(w["observation"][:80] for w in warns[:3])
    return head


def reflect(kind: str = "daily") -> dict:
    with SessionLocal() as s:
        findings, dq = _collect_findings(s)
        summary = _summary_text(findings)
        narrative = None
        try:
            from argus.intelligence import ollama

            if ollama.available():
                narrative = ollama.narrate(
                    "你是 ARGUS 的自我反思模块。只依据给定事实撰写反思，禁止编造数字。",
                    json.dumps({"findings": findings}, ensure_ascii=False, default=str),
                )
        except Exception:
            narrative = None  # LLM 不可用则降级为纯事实（诚实原则）
        s.execute(
            text(
                "insert into reflections (period, kind, findings, data_quality, summary, narrative) "
                "values (current_date, :kind, cast(:f as jsonb), cast(:d as jsonb), :sum, :narr)"
            ),
            {"kind": kind, "f": json.dumps(findings, ensure_ascii=False, default=str),
             "d": json.dumps(dq, ensure_ascii=False, default=str), "sum": summary, "narr": narrative},
        )
        s.commit()
    log.info("reflection(%s): %d findings, %d warnings", kind, len(findings),
             sum(1 for f in findings if f["severity"] == "warning"))
    return {"findings": len(findings), "warnings": sum(1 for f in findings if f["severity"] == "warning"),
            "llm_used": narrative is not None}
