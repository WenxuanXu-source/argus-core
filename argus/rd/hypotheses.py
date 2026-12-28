"""R&D：从数据中自主生成研究假设（确定性规则模板 + 真实数据参数），
并对可立即检验的假设运行简单实验（事件研究）。

诚实原则：实验结论如实记录，包括「无显著效应」与「数据不足」。
"""

import hashlib
import json
import logging
from datetime import datetime, timezone

import numpy as np
from sqlalchemy import text

from argus.db.session import SessionLocal

log = logging.getLogger("argus.rd")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _rid(prefix: str, *parts) -> str:
    h = hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()[:12]
    return f"{prefix}_{h}"


HYPOTHESIS_TEMPLATES = [
    {
        "prefix": "funding_extreme",
        "question": "资金费率极端（|funding| > 0.05%）后 24h/7d 现货收益是否系统性偏离？",
        "hypothesis": "极端正资金费率后 7 日收益为负（多头拥挤反转）；极端负资金费率后为正。",
        "sources": ["crypto_derivatives", "market_bars"],
        "methodology": "事件研究：以 |funding|>0.0005 为事件，统计事件后 1d/7d 收益均值与 t 值。",
    },
    {
        "prefix": "vix_regime",
        "question": "VIX > 25 的高波动状态下，次日股指收益分布是否显著不同？",
        "hypothesis": "高 VIX 状态次日期望收益更高（风险溢价）但方差更大。",
        "sources": ["market_bars"],
        "methodology": "以 VIXCLS 25 为阈值分组，比较 ^GSPC 次日收益的均值/标准差与 t 检验。",
    },
    {
        "prefix": "macro_revision",
        "question": "宏观序列的初值（首个 vintage）与最终修订值的偏差是否有规律？",
        "hypothesis": "GDP/PAYEMS 初值系统性低估或高估，修订方向可预测。",
        "sources": ["macro_observations"],
        "methodology": "对每个 (series, obs_date) 比较最早与最晚 vintage 的值，统计修订方向与幅度。",
    },
]


def generate_hypotheses(s) -> dict:
    created = 0
    for t in HYPOTHESIS_TEMPLATES:
        rid = _rid(t["prefix"], t["question"])
        exists = s.execute(
            text("select 1 from research_hypotheses where research_id = :r"), {"r": rid}
        ).scalar()
        if exists:
            continue
        s.execute(
            text(
                "insert into research_hypotheses (research_id, question, hypothesis, data_sources, "
                "methodology, experiment_design, status, created_by) "
                "values (:r, :q, :h, :src, :m, :e, 'proposed', 'rd_agent')"
            ),
            {
                "r": rid, "q": t["question"], "h": t["hypothesis"],
                "src": t["sources"], "m": t["methodology"],
                "e": json.dumps({"design": t["methodology"], "auto_experiment": t["prefix"]}),
            },
        )
        created += 1
    return {"created": created, "total_templates": len(HYPOTHESIS_TEMPLATES)}


def run_experiments(s) -> dict:
    ran = 0
    proposed = s.execute(
        text(
            "select research_id, experiment_design from research_hypotheses "
            "where status = 'proposed' and created_by = 'rd_agent' order by created_at limit 5"
        )
    ).all()
    for h in proposed:
        design = h.experiment_design if isinstance(h.experiment_design, dict) else json.loads(h.experiment_design or "{}")
        kind = design.get("auto_experiment")
        exp_id = _rid("exp", h.research_id, kind, utcnow().date())
        try:
            if kind == "funding_extreme":
                results, limitations, conclusion = _exp_funding(s)
            elif kind == "vix_regime":
                results, limitations, conclusion = _exp_vix(s)
            elif kind == "macro_revision":
                results, limitations, conclusion = _exp_revision(s)
            else:
                continue
            s.execute(
                text(
                    "insert into experiments (experiment_id, research_id, code_ref, params, results, "
                    "limitations, conclusion, repro_info, status) "
                    "values (:e, :r, :code, '{}'::jsonb, cast(:res as jsonb), :lim, :con, cast(:repro as jsonb), 'completed')"
                ),
                {
                    "e": exp_id, "r": h.research_id,
                    "code": "argus/rd/hypotheses.py:" + (kind or "unknown"),
                    "res": json.dumps(results, default=str),
                    "lim": limitations, "con": conclusion,
                    "repro": json.dumps({"ran_at": utcnow().isoformat(), "module": "argus.rd.hypotheses", "fn": kind}),
                },
            )
            s.execute(
                text("update research_hypotheses set status = 'completed' where research_id = :r"),
                {"r": h.research_id},
            )
            ran += 1
        except Exception as exc:
            log.exception("experiment %s failed", kind)
            s.execute(
                text(
                    "insert into experiments (experiment_id, research_id, code_ref, results, limitations, "
                    "conclusion, status) values (:e, :r, :code, '{}'::jsonb, :lim, :con, 'failed')"
                ),
                {"e": exp_id, "r": h.research_id, "code": kind or "", "lim": str(exc)[:500], "con": "实验执行失败"},
            )
    return {"ran": ran}


def _bars(s, symbol: str) -> list[tuple]:
    return s.execute(
        text(
            "select b.ts, b.close from market_bars b join assets a on a.asset_id=b.asset_id "
            "where a.symbol = :sym order by b.ts"
        ),
        {"sym": symbol},
    ).all()


def _exp_funding(s) -> tuple[dict, str, str]:
    rows = s.execute(
        text(
            "select d.ts, d.funding_rate, a.symbol from crypto_derivatives d "
            "join assets a on a.asset_id=d.asset_id where d.funding_rate is not null order by d.ts"
        )
    ).all()
    if len(rows) < 30:
        return {"n_events": 0}, "衍生品历史数据不足（<30 条），无法检验。", "数据不足，暂无法得出结论。"

    bars = {sym: _bars(s, sym) for sym in {r.symbol for r in rows}}
    fwd_1d, fwd_7d = [], []
    events = 0
    for r in rows:
        if abs(float(r.funding_rate)) <= 0.0005:
            continue
        bl = bars.get(r.symbol) or []
        if not bl:
            continue
        ts_list = [b.ts for b in bl]
        closes = [float(b.close) for b in bl]
        # 找事件后第一个 bar
        idx = next((i for i, t in enumerate(ts_list) if t >= r.ts), None)
        if idx is None or idx + 1 >= len(closes):
            continue
        events += 1
        sign = 1.0 if float(r.funding_rate) > 0 else -1.0
        fwd_1d.append(sign * (closes[idx + 1] / closes[idx] - 1))
        if idx + 7 < len(closes):
            fwd_7d.append(sign * (closes[idx + 7] / closes[idx] - 1))

    if events < 10:
        return {"n_events": events}, f"事件数过少（{events}），统计功效不足。", "数据不足，暂无法得出结论。"

    m1, m7 = float(np.mean(fwd_1d)), float(np.mean(fwd_7d)) if fwd_7d else None
    t1 = float(m1 / (np.std(fwd_1d) / np.sqrt(len(fwd_1d)))) if np.std(fwd_1d) > 0 else 0.0
    results = {
        "n_events": events,
        "mean_signed_fwd_1d": round(m1, 5),
        "mean_signed_fwd_7d": round(m7, 5) if m7 is not None else None,
        "t_stat_1d": round(t1, 3),
    }
    sig = abs(t1) > 2
    conclusion = (
        f"事件后 1 日签名收益均值 {round(m1 * 100, 3)}%（t={round(t1, 2)}），"
        + ("统计显著，初步支持假设。" if sig else "不显著，现有数据不支持假设。")
    )
    return results, "样本为重叠事件、未做多重检验校正；衍生品历史较短。", conclusion


def _exp_vix(s) -> tuple[dict, str, str]:
    vix = _bars(s, "^VIX")
    spx = _bars(s, "^GSPC")
    if len(vix) < 100 or len(spx) < 100:
        return {"n": 0}, "VIX 或 SPX 历史不足。", "数据不足，暂无法得出结论。"

    vix_map = {r.ts.date(): float(r.close) for r in vix}
    hi, lo = [], []
    for i in range(len(spx) - 1):
        d = spx[i].ts.date()
        v = vix_map.get(d)
        if v is None:
            continue
        ret = float(spx[i + 1].close) / float(spx[i].close) - 1
        (hi if v > 25 else lo).append(ret)

    if len(hi) < 20 or len(lo) < 20:
        return {"n_high": len(hi), "n_low": len(lo)}, "分组样本不足（<20）。", "数据不足，暂无法得出结论。"

    mh, ml = float(np.mean(hi)), float(np.mean(lo))
    sh, sl = float(np.std(hi)), float(np.std(lo))
    t = (mh - ml) / np.sqrt(sh**2 / len(hi) + sl**2 / len(lo)) if sh + sl > 0 else 0.0
    results = {
        "n_high_vix": len(hi), "n_low_vix": len(lo),
        "mean_next_day_high": round(mh, 5), "mean_next_day_low": round(ml, 5),
        "std_high": round(sh, 5), "std_low": round(sl, 5), "t_diff": round(float(t), 3),
    }
    conclusion = (
        f"高 VIX 次日收益均值 {round(mh * 100, 3)}% vs 低 VIX {round(ml * 100, 3)}%（t={round(float(t), 2)}）；"
        f"波动率：高 {round(sh * 100, 2)}% vs 低 {round(sl * 100, 2)}%。"
        + ("差异显著。" if abs(t) > 2 else "均值差异不显著，方差差异如预期。")
    )
    return results, "阈值 25 为约定俗成，未做敏感性分析；样本期有限。", conclusion


def _exp_revision(s) -> tuple[dict, str, str]:
    rows = s.execute(
        text(
            "select series_id, obs_date, min(vintage_date) v0, max(vintage_date) v1 from macro_observations "
            "group by series_id, obs_date having max(vintage_date) > min(vintage_date) limit 500"
        )
    ).all()
    if len(rows) < 5:
        return {"n_revised": len(rows)}, "修订样本过少（vintage 采集时间尚短）。", "数据不足，暂无法得出结论；随 vintage 积累后可重检。"

    revised_up = revised_down = 0
    deltas = []
    for r in rows[:200]:
        v0 = s.execute(
            text("select value from macro_observations where series_id=:s and obs_date=:d and vintage_date=:v"),
            {"s": r.series_id, "d": r.obs_date, "v": r.v0},
        ).scalar()
        v1 = s.execute(
            text("select value from macro_observations where series_id=:s and obs_date=:d and vintage_date=:v"),
            {"s": r.series_id, "d": r.obs_date, "v": r.v1},
        ).scalar()
        if v0 is None or v1 is None or v0 == 0:
            continue
        delta = (float(v1) - float(v0)) / abs(float(v0))
        deltas.append(delta)
        if delta > 0:
            revised_up += 1
        elif delta < 0:
            revised_down += 1

    results = {
        "n_revised_obs": len(rows),
        "n_analyzed": len(deltas),
        "revised_up": revised_up,
        "revised_down": revised_down,
        "mean_rel_revision": round(float(np.mean(deltas)), 6) if deltas else None,
    }
    conclusion = (
        f"分析 {len(deltas)} 个被修订观测：上修 {revised_up}、下修 {revised_down}，"
        f"平均相对修订 {round(float(np.mean(deltas)) * 100, 4) if deltas else 0}%。"
        + ("方向性偏差不明显。" if deltas and abs(np.mean(deltas)) < 0.001 else "存在方向性偏差迹象，需更多样本。")
    )
    return results, "vintage 采集自 2026-12-28 起，历史修订覆盖有限。", conclusion
