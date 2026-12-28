"""独立确定性风控引擎：Agent 无写入路径，参数仅授权控制 API 可改。

风控逻辑全部为确定性代码（无 LLM 参与）。Kill Switch 触发后
纸面交易停止开新仓、实盘闸门保持关闭。
"""

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import text

from argus.db.session import SessionLocal

log = logging.getLogger("argus.risk")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def get_limits(s) -> dict[str, float]:
    return {k: v for k, v in s.execute(text("select limit_key, value from risk_limits"))}


def is_armed(s) -> bool:
    return bool(s.execute(text("select armed from kill_switch_state where id = 1")).scalar())


def engage_kill_switch(reason: str, actor: str = "system") -> dict:
    with SessionLocal() as s:
        limits = get_limits(s)
        s.execute(
            text(
                "update kill_switch_state set armed = true, triggered_at = :ts, "
                "trigger_reason = :reason, policy_snapshot = cast(:snap as jsonb) where id = 1"
            ),
            {"ts": utcnow(), "reason": f"[{actor}] {reason}", "snap": __import__("json").dumps(limits)},
        )
        _event(s, "critical", "kill_switch.engaged", {"reason": reason, "actor": actor}, "all trading halted")
        s.commit()
    return {"armed": True, "reason": reason}


def disengage_kill_switch(operator: str) -> dict:
    if not operator:
        raise ValueError("operator required to disengage kill switch")
    with SessionLocal() as s:
        s.execute(
            text("update kill_switch_state set armed = false where id = 1")
        )
        _event(s, "high", "kill_switch.disengaged", {"operator": operator}, "manual disengage by authorized operator")
        s.commit()
    return {"armed": False, "operator": operator}


def _event(s, severity: str, rule: str, detail: dict, action: str) -> None:
    import json

    s.execute(
        text(
            "insert into risk_events (severity, rule, detail, action_taken) "
            "values (:sev, :rule, cast(:detail as jsonb), :action)"
        ),
        {"sev": severity, "rule": rule, "detail": json.dumps(detail, default=str), "action": action},
    )


def nav_state(s, portfolio_id: str) -> dict:
    """现金由 append-only trades 推导：initial_cash - 买入 + 卖出。"""
    initial = s.execute(
        text("select initial_cash from portfolios where portfolio_id = :p"), {"p": portfolio_id}
    ).scalar()
    if initial is None:
        return {"exists": False}

    flows = s.execute(
        text(
            "select coalesce(sum(case when side='buy' then qty*price+fee+slippage else -(qty*price-fee-slippage) end), 0) "
            "from trades where portfolio_id = :p"
        ),
        {"p": portfolio_id},
    ).scalar_one()
    cash = float(initial) - float(flows)

    positions = {}
    for asset_id, qty, avg_cost, symbol in s.execute(
        text(
            "select p.asset_id, p.qty, p.avg_cost, a.symbol from positions p "
            "join assets a on a.asset_id = p.asset_id where p.portfolio_id = :p and p.qty <> 0"
        ),
        {"p": portfolio_id},
    ):
        last = s.execute(
            text("select close from market_bars where asset_id = :a order by ts desc limit 1"),
            {"a": asset_id},
        ).scalar()
        positions[symbol] = {
            "asset_id": asset_id,
            "qty": float(qty),
            "avg_cost": float(avg_cost),
            "last_price": float(last) if last is not None else float(avg_cost),
        }

    positions_value = sum(p["qty"] * p["last_price"] for p in positions.values())
    nav = cash + positions_value
    return {
        "exists": True,
        "cash": cash,
        "nav": nav,
        "positions": positions,
        "positions_value": positions_value,
        "exposure_pct": (positions_value / nav) if nav > 0 else 0.0,
    }


def pre_trade_check(s, portfolio_id: str, symbol: str, side: str, qty: float, price: float) -> dict:
    """交易前确定性检查。返回 {allowed, violations[]}。Agent 与量化引擎都必须过此关。"""
    violations = []
    limits = get_limits(s)

    if is_armed(s):
        violations.append("kill_switch_armed")
    if side == "buy" and qty <= 0 or price <= 0:
        violations.append("invalid_order")
        return {"allowed": False, "violations": violations}

    state = nav_state(s, portfolio_id)
    if not state["exists"]:
        return {"allowed": False, "violations": ["portfolio_missing"]}

    nav = state["nav"]
    notional = qty * price

    if side == "buy":
        if notional > nav * limits.get("max_position_pct", 0.10):
            violations.append("max_position_pct")
        pos = state["positions"].get(symbol)
        new_value = (pos["qty"] * pos["last_price"] if pos else 0.0) + notional
        if new_value > nav * limits.get("max_asset_exposure_pct", 0.25):
            violations.append("max_asset_exposure_pct")
        if state["cash"] - notional < limits.get("min_liquidity_usd", 10000) * 0.5:
            violations.append("min_liquidity_usd")

    today_start = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    n_today = s.execute(
        text(
            "select count(*) from trades where portfolio_id = :p and ts >= :d"
        ),
        {"p": portfolio_id, "d": today_start},
    ).scalar_one()
    if n_today >= limits.get("max_trades_per_day", 20):
        violations.append("max_trades_per_day")

    return {"allowed": not violations, "violations": violations, "nav": nav, "trades_today": int(n_today)}


def daily_portfolio_check(portfolio_id: str = "paper_main") -> dict:
    """日度风控：回撤与日亏损超限 → 记录事件并触发 Kill Switch。"""
    events = []
    with SessionLocal() as s:
        limits = get_limits(s)
        state = nav_state(s, portfolio_id)
        if not state["exists"]:
            return {"checked": False}
        nav = state["nav"]

        hist = s.execute(
            text(
                "select ts, nav from portfolio_snapshots where portfolio_id = :p order by ts desc limit 90"
            ),
            {"p": portfolio_id},
        ).all()
        navs = [float(r.nav) for r in hist]

        max_dd = 0.0
        if navs:
            peak = max(navs)
            max_dd = (peak - nav) / peak if peak > 0 else 0.0
        if max_dd > limits.get("max_portfolio_drawdown_pct", 0.10):
            _event(
                s, "critical", "max_portfolio_drawdown_pct",
                {"drawdown": round(max_dd, 4), "limit": limits.get("max_portfolio_drawdown_pct")},
                "kill switch engaged",
            )
            events.append("drawdown_breach")

        if len(navs) >= 2:
            prev = navs[0] if navs[0] != nav else (navs[1] if len(navs) > 1 else nav)
            day_loss = (prev - nav) / prev if prev > 0 else 0.0
            if day_loss > limits.get("max_daily_loss_pct", 0.02):
                _event(
                    s, "critical", "max_daily_loss_pct",
                    {"daily_loss": round(day_loss, 4), "limit": limits.get("max_daily_loss_pct")},
                    "kill switch engaged",
                )
                events.append("daily_loss_breach")
        s.commit()

    if events:
        engage_kill_switch("; ".join(events), actor="risk_engine")
    return {"checked": True, "nav": nav, "max_drawdown": round(max_dd, 4), "events": events}
