"""纸面交易引擎：动量排名策略，真实数据撮合，append-only trades。

每日运行：计算目标权重 → 风控逐笔检查 → 以最新收盘 + 滑点撮合 →
更新持仓 → 记录 NAV 快照。Kill Switch armed 时只快照不交易。
"""

import json
import logging
from datetime import datetime, timezone

import numpy as np
from sqlalchemy import text

from argus.db.session import SessionLocal
from argus.risk import engine as risk
from argus.quant.backtest import FEE, SLIPPAGE, load_bars

log = logging.getLogger("argus.portfolio")

PORTFOLIO_ID = "paper_main"
UNIVERSE = ["BTCUSDT", "ETHUSDT", "SPY", "QQQ"]
LOOKBACK = 20
TOP_N = 2
MAX_TOTAL_EXPOSURE = 0.5
INITIAL_CASH = 100_000.0


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def ensure_portfolio() -> None:
    with SessionLocal() as s:
        s.execute(
            text(
                "insert into portfolios (portfolio_id, kind, base_currency, initial_cash) "
                "values (:p, 'paper', 'USD', :cash) on conflict (portfolio_id) do nothing"
            ),
            {"p": PORTFOLIO_ID, "cash": INITIAL_CASH},
        )
        s.commit()


def _momentum_scores() -> dict[str, float]:
    scores = {}
    for symbol in UNIVERSE:
        df = load_bars(symbol)
        if len(df) < LOOKBACK + 2:
            continue
        close = df["close"].values
        scores[symbol] = float(close[-1] / close[-1 - LOOKBACK] - 1.0)
    return scores


def daily_run() -> dict:
    ensure_portfolio()
    result = {"trades": 0, "skipped_reason": None}

    with SessionLocal() as s:
        if risk.is_armed(s):
            result["skipped_reason"] = "kill_switch_armed"
        state = risk.nav_state(s, PORTFOLIO_ID)
        if not state["exists"]:
            result["skipped_reason"] = "portfolio_missing"
            return result

        nav = state["nav"]
        scores = _momentum_scores()
        if not scores:
            result["skipped_reason"] = "no_price_data"
            _snapshot(s, state, nav)
            s.commit()
            return result

        ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
        targets = {sym: score for sym, score in ranked[:TOP_N] if score > 0}

        if not risk.is_armed(s):
            per_weight = min(MAX_TOTAL_EXPOSURE / max(len(targets), 1), 0.10)

            # 卖出：不在目标中的持仓
            for symbol, pos in list(state["positions"].items()):
                if symbol not in targets and pos["qty"] > 0:
                    check = risk.pre_trade_check(s, PORTFOLIO_ID, symbol, "sell", pos["qty"], pos["last_price"])
                    if check["allowed"]:
                        _execute(s, symbol, "sell", pos["qty"], pos["last_price"], "momentum exit")
                        result["trades"] += 1

            # 买入/调仓：目标权重
            for symbol, score in targets.items():
                df = load_bars(symbol)
                if df.empty:
                    continue
                price = float(df["close"].iloc[-1])
                current = state["positions"].get(symbol, {"qty": 0.0})["qty"]
                target_value = nav * per_weight
                target_qty = target_value / price
                delta = target_qty - current
                if abs(delta) * price < nav * 0.01:  # 1% NAV 以下不调仓
                    continue
                side = "buy" if delta > 0 else "sell"
                qty = abs(delta)
                check = risk.pre_trade_check(s, PORTFOLIO_ID, symbol, side, qty, price)
                if check["allowed"]:
                    _execute(s, symbol, side, qty, price, f"momentum rank score={round(score, 4)}")
                    result["trades"] += 1
                else:
                    log.info("paper trade blocked for %s: %s", symbol, check["violations"])

        state = risk.nav_state(s, PORTFOLIO_ID)
        _snapshot(s, state, state["nav"])
        s.commit()

    return result


def _execute(s, symbol: str, side: str, qty: float, ref_price: float, rationale: str) -> None:
    price = ref_price * (1 + SLIPPAGE) if side == "buy" else ref_price * (1 - SLIPPAGE)
    fee = qty * price * FEE
    slippage_cost = abs(price - ref_price) * qty
    asset_id = s.execute(
        text("select asset_id from assets where symbol = :sym limit 1"), {"sym": symbol}
    ).scalar_one()

    realized = None
    if side == "sell":
        pos = s.execute(
            text("select qty, avg_cost from positions where portfolio_id = :p and asset_id = :a"),
            {"p": PORTFOLIO_ID, "a": asset_id},
        ).one_or_none()
        if pos:
            realized = (price - float(pos.avg_cost)) * min(qty, float(pos.qty)) - fee

    s.execute(
        text(
            "insert into trades (portfolio_id, asset_id, side, qty, price, fee, slippage, strategy_id, "
            "strategy_version, rationale, risk_check_result, realized_pnl) "
            "values (:p, :a, :side, :qty, :price, :fee, :slip, 'momentum_rank', 'v1', :why, cast(:check as jsonb), :pnl)"
        ),
        {
            "p": PORTFOLIO_ID, "a": asset_id, "side": side, "qty": qty, "price": price,
            "fee": fee, "slip": slippage_cost, "why": rationale,
            "check": json.dumps({"passed": True}), "pnl": realized,
        },
    )

    # 更新持仓
    pos = s.execute(
        text("select qty, avg_cost from positions where portfolio_id = :p and asset_id = :a"),
        {"p": PORTFOLIO_ID, "a": asset_id},
    ).one_or_none()
    if pos is None:
        if side == "buy":
            s.execute(
                text(
                    "insert into positions (portfolio_id, asset_id, qty, avg_cost, updated_at) "
                    "values (:p, :a, :q, :c, now())"
                ),
                {"p": PORTFOLIO_ID, "a": asset_id, "q": qty, "c": price},
            )
    else:
        old_qty, old_cost = float(pos.qty), float(pos.avg_cost)
        if side == "buy":
            new_qty = old_qty + qty
            new_cost = (old_qty * old_cost + qty * price) / new_qty if new_qty > 0 else price
        else:
            new_qty = max(old_qty - qty, 0.0)
            new_cost = old_cost
        if new_qty <= 1e-9:
            s.execute(
                text("delete from positions where portfolio_id = :p and asset_id = :a"),
                {"p": PORTFOLIO_ID, "a": asset_id},
            )
        else:
            s.execute(
                text(
                    "update positions set qty = :q, avg_cost = :c, updated_at = now() "
                    "where portfolio_id = :p and asset_id = :a"
                ),
                {"q": new_qty, "c": new_cost, "p": PORTFOLIO_ID, "a": asset_id},
            )


def _snapshot(s, state: dict, nav: float) -> None:
    hist = s.execute(
        text(
            "select nav from portfolio_snapshots where portfolio_id = :p order by ts desc limit 90"
        ),
        {"p": PORTFOLIO_ID},
    ).scalars().all()
    navs = [float(nav)] + [float(x) for x in hist]

    drawdown = None
    if navs:
        peak = max(navs)
        drawdown = round((peak - nav) / peak, 4) if peak > 0 else None

    volatility = sharpe = None
    if len(navs) >= 3:
        rets = np.diff(np.array(navs[::-1])) / np.array(navs[::-1][:-1])
        sd = float(np.std(rets))
        if sd > 0:
            volatility = round(sd * np.sqrt(252), 4)
            sharpe = round(float(np.mean(rets)) / sd * np.sqrt(252), 3)

    weights = {
        sym: round(p["qty"] * p["last_price"] / nav, 4) if nav > 0 else 0.0
        for sym, p in state.get("positions", {}).items()
    }

    s.execute(
        text(
            "insert into portfolio_snapshots (portfolio_id, ts, nav, cash, exposure, weights, drawdown, volatility, sharpe) "
            "values (:p, :ts, :nav, :cash, :exp, cast(:w as jsonb), :dd, :vol, :sharpe) "
            "on conflict (portfolio_id, ts) do update set nav = excluded.nav, cash = excluded.cash, "
            "exposure = excluded.exposure, weights = excluded.weights, drawdown = excluded.drawdown, "
            "volatility = excluded.volatility, sharpe = excluded.sharpe"
        ),
        {
            "p": PORTFOLIO_ID,
            "ts": utcnow().replace(microsecond=0),
            "nav": round(nav, 2),
            "cash": round(state.get("cash", nav), 2),
            "exp": round(state.get("exposure_pct", 0.0), 4),
            "w": json.dumps(weights),
            "dd": drawdown,
            "vol": volatility,
            "sharpe": sharpe,
        },
    )
