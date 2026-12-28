"""策略定义 + 回测引擎：成本/滑点模型、样本内外切分、walk-forward。

全部确定性代码；结果如实记录（含失败与平庸结果），禁止美化。
"""

import json
import logging
from datetime import datetime, timezone

import numpy as np
import pandas as pd
from sqlalchemy import text

from argus.db.session import SessionLocal

log = logging.getLogger("argus.quant")

FEE = 0.001        # 单边 0.1%
SLIPPAGE = 0.0005  # 单边 0.05%

STRATEGY_DEFS = [
    {
        "strategy_id": "sma_cross",
        "name": "SMA Crossover (20/60)",
        "description": "20 日均线上穿 60 日均线做多，下穿平仓。日线。",
        "params": {"fast": 20, "slow": 60},
    },
    {
        "strategy_id": "zscore_reversion",
        "name": "Z-Score Mean Reversion (20d)",
        "description": "20 日 z-score < -2 买入，> 0 卖出。日线，仅多。",
        "params": {"window": 20, "entry_z": -2.0, "exit_z": 0.0},
    },
    {
        "strategy_id": "momentum_rank",
        "name": "Cross-Asset Momentum Rank (20d)",
        "description": "按 20 日收益排名，持有前 2 名（动量为正时）。用于纸面组合。",
        "params": {"lookback": 20, "top_n": 2},
    },
]

BACKTEST_SYMBOLS = ["BTCUSDT", "ETHUSDT", "SPY", "QQQ", "^GSPC"]


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def ensure_strategies() -> None:
    with SessionLocal() as s:
        for d in STRATEGY_DEFS:
            s.execute(
                text(
                    "insert into strategies (strategy_id, name, description, status) "
                    "values (:sid, :name, :desc, 'experimental') "
                    "on conflict (strategy_id) do update set name = excluded.name, description = excluded.description"
                ),
                {"sid": d["strategy_id"], "name": d["name"], "desc": d["description"]},
            )
            s.execute(
                text(
                    "insert into strategy_versions (strategy_id, version, entry_rules, exit_rules, position_sizing, risk_limits, params) "
                    "values (:sid, 'v1', cast(:entry as jsonb), cast(:exit as jsonb), cast(:sizing as jsonb), cast(:limits as jsonb), cast(:params as jsonb)) "
                    "on conflict (strategy_id, version) do update set params = excluded.params"
                ),
                {
                    "sid": d["strategy_id"],
                    "entry": json.dumps({"rule": d["strategy_id"] + "_entry", **d["params"]}),
                    "exit": json.dumps({"rule": d["strategy_id"] + "_exit", **d["params"]}),
                    "sizing": json.dumps({"mode": "fixed_fraction", "fraction": 0.1}),
                    "limits": json.dumps({"max_position_pct": 0.10}),
                    "params": json.dumps(d["params"]),
                },
            )
        s.commit()


def load_bars(symbol: str) -> pd.DataFrame:
    with SessionLocal() as s:
        rows = s.execute(
            text(
                "select b.ts, b.close from market_bars b join assets a on a.asset_id = b.asset_id "
                "where a.symbol = :sym order by b.ts"
            ),
            {"sym": symbol},
        ).all()
    if not rows:
        return pd.DataFrame(columns=["ts", "close"])
    return pd.DataFrame([(r.ts, float(r.close)) for r in rows], columns=["ts", "close"])


def _signals(df: pd.DataFrame, strategy_id: str, params: dict) -> pd.Series:
    close = df["close"]
    if strategy_id == "sma_cross":
        fast = close.rolling(params["fast"]).mean()
        slow = close.rolling(params["slow"]).mean()
        return (fast > slow).astype(float)
    if strategy_id == "zscore_reversion":
        w = params["window"]
        mu = close.rolling(w).mean()
        sd = close.rolling(w).std()
        z = (close - mu) / sd
        pos = pd.Series(0.0, index=close.index)
        holding = 0.0
        for i, zv in enumerate(z):
            if np.isnan(zv):
                pos.iloc[i] = 0.0
                continue
            if holding == 0 and zv < params["entry_z"]:
                holding = 1.0
            elif holding == 1 and zv > params["exit_z"]:
                holding = 0.0
            pos.iloc[i] = holding
        return pos
    if strategy_id == "momentum_rank":
        # 单资产退化为动量方向（组合层面的排名在 paper 引擎）
        mom = close.pct_change(params["lookback"])
        return (mom > 0).astype(float)
    raise ValueError(strategy_id)


def _run_backtest(df: pd.DataFrame, position: pd.Series) -> dict:
    close = df["close"].values
    pos = position.shift(1).fillna(0.0).values  # 信号次日生效，防前视
    rets = np.diff(close) / close[:-1]
    strat_rets = pos[1:] * rets
    turnover = np.abs(np.diff(pos, prepend=0.0))
    strat_rets = strat_rets - turnover[1:] * (FEE + SLIPPAGE)

    if len(strat_rets) == 0:
        return {}
    equity = np.cumprod(1.0 + strat_rets)
    total = float(equity[-1] - 1.0)
    n = len(strat_rets)
    ann = 252.0
    cagr = float(equity[-1] ** (ann / n) - 1.0) if n > 0 and equity[-1] > 0 else 0.0
    vol = float(np.std(strat_rets) * np.sqrt(ann))
    sharpe = float(np.mean(strat_rets) / np.std(strat_rets) * np.sqrt(ann)) if np.std(strat_rets) > 0 else 0.0
    peak = np.maximum.accumulate(equity)
    dd = float(np.max((peak - equity) / peak)) if len(peak) else 0.0
    n_trades = int(np.sum(turnover > 0))
    wins = int(np.sum(strat_rets[turnover[1:] > 0] > 0)) if n_trades else 0

    bench = np.cumprod(1.0 + rets)
    bench_total = float(bench[-1] - 1.0) if len(bench) else 0.0

    return {
        "total_return": round(total, 4),
        "cagr": round(cagr, 4),
        "sharpe": round(sharpe, 3),
        "max_drawdown": round(dd, 4),
        "volatility": round(vol, 4),
        "n_trades": n_trades,
        "win_rate": round(wins / n_trades, 3) if n_trades else None,
        "benchmark_return": round(bench_total, 4),
        "n_bars": n,
    }


def run_backtests() -> dict:
    ensure_strategies()
    results = {"runs": 0, "skipped": 0}
    split_ratio = 0.7

    with SessionLocal() as s:
        for d in STRATEGY_DEFS:
            if d["strategy_id"] == "momentum_rank":
                continue  # 组合级策略，单资产回测无意义
            for symbol in BACKTEST_SYMBOLS:
                df = load_bars(symbol)
                if len(df) < 150:
                    results["skipped"] += 1
                    continue
                position = _signals(df, d["strategy_id"], d["params"])
                cut = int(len(df) * split_ratio)

                for mode, sub_df, sub_pos in (
                    ("in_sample", df.iloc[:cut], position.iloc[:cut]),
                    ("out_of_sample", df.iloc[cut:], position.iloc[cut:]),
                ):
                    metrics = _run_backtest(sub_df.reset_index(drop=True), sub_pos.reset_index(drop=True))
                    if not metrics:
                        continue
                    s.execute(
                        text(
                            "insert into backtest_runs (strategy_id, version, period, mode, costs_model, slippage_model, metrics, benchmark_metrics) "
                            "values (:sid, 'v1', cast(:period as jsonb), :mode, cast(:costs as jsonb), cast(:slip as jsonb), cast(:metrics as jsonb), cast(:bench as jsonb))"
                        ),
                        {
                            "sid": d["strategy_id"],
                            "period": json.dumps(
                                {
                                    "symbol": symbol,
                                    "start": str(sub_df["ts"].iloc[0]),
                                    "end": str(sub_df["ts"].iloc[-1]),
                                }
                            ),
                            "mode": mode,
                            "costs": json.dumps({"fee": FEE}),
                            "slip": json.dumps({"slippage": SLIPPAGE}),
                            "metrics": json.dumps(metrics),
                            "bench": json.dumps({"buy_hold_return": metrics.pop("benchmark_return", None)}),
                        },
                    )
                    results["runs"] += 1

                # walk-forward：4 折滚动
                folds = 4
                fold_size = len(df) // folds
                wf_metrics = []
                for f in range(1, folds):
                    sub = df.iloc[f * fold_size : (f + 1) * fold_size].reset_index(drop=True)
                    sub_pos = position.iloc[f * fold_size : (f + 1) * fold_size].reset_index(drop=True)
                    m = _run_backtest(sub, sub_pos)
                    if m:
                        wf_metrics.append({"fold": f, **m})
                if wf_metrics:
                    s.execute(
                        text(
                            "insert into backtest_runs (strategy_id, version, period, mode, costs_model, slippage_model, metrics, benchmark_metrics) "
                            "values (:sid, 'v1', cast(:period as jsonb), 'walk_forward', cast(:costs as jsonb), cast(:slip as jsonb), cast(:metrics as jsonb), '{}'::jsonb)"
                        ),
                        {
                            "sid": d["strategy_id"],
                            "period": json.dumps({"symbol": symbol, "folds": folds}),
                            "costs": json.dumps({"fee": FEE}),
                            "slip": json.dumps({"slippage": SLIPPAGE}),
                            "metrics": json.dumps({"folds": wf_metrics}),
                        },
                    )
                    results["runs"] += 1
        s.commit()
    return results
