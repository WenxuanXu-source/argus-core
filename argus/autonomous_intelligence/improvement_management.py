"""IMPROVE 阶段：Improvement Management（规格 §10.2/§11）。

从当日反思 findings 与真实指标派生改进提案（规则驱动、附数据依据），写入 improvement_actions。
提案只是建议：不自动改动生产模型、风控限额或 Agent 权限（规格 §19 边界）。
action_key 内容寻址 + 每周窗口去重，避免重复刷屏。
"""

import hashlib
import json
import logging

from sqlalchemy import text

from argus.db.session import SessionLocal

log = logging.getLogger("argus.aie.improvement")


def _akey(*parts) -> str:
    return "act_" + hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()[:20]


def _insert(s, key: str, kind: str, proposal: str, evidence: dict, priority: float) -> bool:
    res = s.execute(
        text(
            "insert into improvement_actions (action_key, kind, proposal, evidence, priority) "
            "values (:k, :kind, :p, cast(:e as jsonb), :pr) on conflict (action_key) do nothing"
        ),
        {"k": key, "kind": kind, "p": proposal,
         "e": json.dumps(evidence, ensure_ascii=False, default=str), "pr": round(float(priority), 2)},
    )
    return (res.rowcount or 0) > 0


def propose_improvements() -> dict:
    week = _iso_week()
    created = 0
    with SessionLocal() as s:
        # 取当日最新反思
        refl = s.execute(
            text(
                "select findings from reflections where kind='daily' and period=current_date "
                "order by created_at desc limit 1"
            )
        ).one_or_none()
        findings = refl.findings if refl else []
        if isinstance(findings, str):
            findings = json.loads(findings)

        for f in findings:
            if f.get("severity") != "warning":
                continue
            area = f.get("area")
            if area == "task_errors":
                for kind in (f.get("evidence") or {}).get("kinds", [])[:5]:
                    if _insert(s, _akey("task_err", kind, week), "task_reliability",
                               f"调查任务 {kind} 近 24h 失败原因并修复（采集/网络/超时）。",
                               f, 3.0):
                        created += 1
            elif area == "data_quality":
                for src in (f.get("evidence") or {}).get("unhealthy", [])[:8]:
                    if _insert(s, _akey("src", src, week), "data_source",
                               f"数据源 {src} 状态异常：检查连接、限速与替代源，必要时提交接入建议。",
                               f, 3.5):
                        created += 1
            elif area == "agent_runs":
                if _insert(s, _akey("agents", week), "agent_reliability",
                           "Agent 周期出现错误/缺失：检查 Ollama 可用性与事实函数异常，考虑调整任务分配。",
                           f, 2.5):
                    created += 1
            elif area == "prediction_accuracy":
                if _insert(s, _akey("pred_acc", week), "model_improvement",
                           "预测命中率偏低：按规格 §10.2 训练 Challenger 并做 walk-forward 对比，达标前不替换 Champion。",
                           f, 4.0):
                    created += 1

        # 预测到期未评估（结算数据缺失）
        gap = s.execute(
            text(
                "select count(*) from predictions p where p.expires_at < now() "
                "and not exists (select 1 from prediction_evaluations e where e.prediction_id = p.prediction_id)"
            )
        ).scalar_one()
        if gap:
            if _insert(s, _akey("unresolved", week), "prediction_accountability",
                       f"{gap} 条已到期预测无法评估（实际结果数据缺失）：检查结算数据源覆盖。",
                       {"expired_not_evaluated": gap}, 3.0):
                created += 1

        # 低分 Agent（7 日完成率 < 70% 且样本 ≥ 5）
        low = s.execute(
            text(
                "select agent_id, metrics, score from agent_scorecards "
                "where period >= current_date - 1 and score is not null and score < 70 "
                "and (metrics->>'runs_7d')::int >= 5 limit 10"
            )
        ).all()
        for r in low:
            if _insert(s, _akey("low_agent", r.agent_id, week), "agent_evaluation",
                       f"Agent {r.agent_id} 7 日完成率 {r.score}%：复查其提示词、事实函数与模型配置。",
                       {"agent_id": r.agent_id, "metrics": r.metrics}, 2.5):
                created += 1

        s.commit()
    log.info("improvement actions proposed: %d", created)
    return {"proposed": created}


def _iso_week() -> str:
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    return f"{now.isocalendar()[0]}-W{now.isocalendar()[1]}"
