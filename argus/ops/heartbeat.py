"""心跳告警：巡检数据源健康与任务连续失败，落库 notifications（管理端可查）。

- 内部告警始终写入 notifications 表，按 alert_key 在 6 小时内去重，避免刷屏。
- 若配置了 TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID，则把新告警推送到 Telegram 并标记 delivered_at；
  未配置时优雅跳过（channel 保持 internal），绝不因缺凭据而报错。
- 不臆造指标：所有告警都来自 source_health / tasks 的真实记录。
"""

import json
import logging
from datetime import datetime, timezone

import httpx
from sqlalchemy import text

from argus.config import settings
from argus.db.session import SessionLocal

log = logging.getLogger("argus.ops.heartbeat")

DEDUP_HOURS = 6


def _emit(s, severity: str, alert_key: str, message: str, payload: dict) -> bool:
    dup = s.execute(
        text(
            "select 1 from notifications where payload->>'alert_key' = :k "
            "and ts > now() - make_interval(hours => :h) limit 1"
        ),
        {"k": alert_key, "h": DEDUP_HOURS},
    ).first()
    if dup:
        return False
    full = {"alert_key": alert_key, "message": message, **payload}
    s.execute(
        text(
            "insert into notifications (ts, severity, channel, payload) "
            "values (now(), :sev, 'internal', cast(:p as jsonb))"
        ),
        {"sev": severity, "p": json.dumps(full, ensure_ascii=False, default=str)},
    )
    return True


def _push_telegram(message: str) -> bool | None:
    tok, chat = settings.telegram_bot_token, settings.telegram_chat_id
    if not tok or not chat:
        return None
    try:
        r = httpx.post(
            f"https://api.telegram.org/bot{tok}/sendMessage",
            json={"chat_id": chat, "text": message},
            timeout=15,
        )
        return r.status_code == 200
    except Exception as exc:
        log.warning("telegram push failed: %s", str(exc)[:120])
        return False


def check() -> dict:
    from argus.net import refresh_proxy

    refresh_proxy()  # 适应本机代理端口漂移，无需重启 Core
    created: list[tuple[str, str, str]] = []
    with SessionLocal() as s:
        sources = s.execute(
            text(
                "select distinct on (source_id) source_id, status, last_update, missing "
                "from source_health order by source_id, checked_at desc"
            )
        ).all()
        for r in sources:
            if r.status in ("down", "degraded"):
                key = f"source:{r.source_id}:{r.status}"
                sev = "high" if r.status == "down" else "medium"
                msg = f"数据源 {r.source_id} 状态 {r.status}"
                if _emit(s, sev, key, msg, {"source_id": r.source_id, "status": r.status, "missing": r.missing}):
                    created.append((sev, key, msg))

        errs = s.execute(
            text(
                "select kind, count(*) n from tasks "
                "where status='error' and started_at > now() - interval '2 hours' "
                "group by kind having count(*) >= 3 order by n desc"
            )
        ).all()
        for r in errs:
            key = f"task_errors:{r.kind}"
            msg = f"任务 {r.kind} 近 2 小时失败 {r.n} 次"
            if _emit(s, "medium", key, msg, {"kind": r.kind, "n": int(r.n)}):
                created.append(("medium", key, msg))
        s.commit()

    pushed = 0
    if created:
        body = "ARGUS 告警\n" + "\n".join(f"[{sev}] {msg}" for sev, _, msg in created)
        ok = _push_telegram(body)
        if ok:
            with SessionLocal() as s:
                for _, key, _ in created:
                    s.execute(
                        text(
                            "update notifications set delivered_at = now(), channel='telegram' "
                            "where payload->>'alert_key' = :k and delivered_at is null"
                        ),
                        {"k": key},
                    )
                s.commit()
            pushed = len(created)
        log.info("heartbeat: %d new alerts, telegram=%s", len(created), ok)

    return {
        "alerts_created": len(created),
        "telegram_pushed": pushed,
        "telegram_configured": bool(settings.telegram_bot_token and settings.telegram_chat_id),
        "keys": [k for _, k, _ in created],
    }