"""ARGUS 看门狗：由 Windows 计划任务「ARGUS Watchdog」每 2 分钟调用一次。

独立于 Core 进程，因此 Core 崩溃/卡死时仍能自愈：
  1. 探活 http://127.0.0.1:8700/api/v1/health（绕过代理，直连本机）。
  2. 健康则直接退出（无操作）。
  3. 不健康：节流（5 分钟内不重复重启，防崩溃循环）→ 确保 PostgreSQL 运行 →
     清理 hung 的 `-m argus` 进程（不动 bridge / 看门狗自身）→ detached 重启 Core。
  4. 动作写 var/watchdog.log，并向 notifications 表落一条 watchdog 告警。

用法：
  python watchdog.py            # 计划任务调用（探活+自愈）
  python watchdog.py --check    # 只报告健康状态，不做任何重启
"""

import json
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

CORE = Path(r"F:/Xu Wenxuan/ARGUS/core")
WS = CORE.parent
VAR = WS / "var"
PY = CORE / ".venv" / "Scripts" / "python.exe"
PG_CTL = r"E:/Postgre SQL/bin/pg_ctl.exe"
PG_DATA = r"E:/Postgre SQL/data"
HEALTH = "http://127.0.0.1:8700/api/v1/health"
STATE = VAR / "watchdog_state.json"
LOG = VAR / "watchdog.log"
RESTART_COOLDOWN_S = 300


def log(msg: str) -> None:
    VAR.mkdir(exist_ok=True)
    line = f"{datetime.now(timezone.utc).isoformat()} {msg}"
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def healthy() -> bool:
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(HEALTH, timeout=6) as r:
            if r.status != 200:
                return False
            payload = json.load(r)
            return bool(
                payload.get("database", {}).get("connected")
                and payload.get("scheduler", {}).get("running")
            )
    except Exception:
        return False


def pg_running() -> bool:
    p = subprocess.run([PG_CTL, "-D", PG_DATA, "status"], capture_output=True, text=True)
    return p.returncode == 0


def start_pg() -> None:
    subprocess.run(
        [PG_CTL, "-D", PG_DATA, "-l", str(VAR / "postgres.log"), "-w", "start"],
        capture_output=True, text=True, timeout=90,
    )


def core_pids() -> list[int]:
    ps = (
        "Get-CimInstance Win32_Process -Filter \"Name like '%python%'\" | "
        "Where-Object { $_.CommandLine -match '-m\\s+argus\\s*$' } | "
        "Select-Object -ExpandProperty ProcessId"
    )
    p = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True)
    return [int(x) for x in p.stdout.split() if x.strip().isdigit()]


def kill(pids: list[int]) -> None:
    for pid in pids:
        subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             f"Stop-Process -Id {pid} -Force -ErrorAction SilentlyContinue"],
            capture_output=True,
        )


def start_core() -> None:
    DETACHED = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    VAR.mkdir(exist_ok=True)
    with open(VAR / "core.log", "ab") as out:
        subprocess.Popen(
            [str(PY), "-m", "argus"], cwd=str(CORE),
            stdout=out, stderr=out, creationflags=DETACHED, close_fds=True,
        )


def notify(severity: str, message: str) -> None:
    try:
        sys.path.insert(0, str(CORE))
        from sqlalchemy import text

        from argus.config import settings  # noqa: F401  (loads .env / network)
        from argus.db.session import SessionLocal

        with SessionLocal() as s:
            s.execute(
                text(
                    "insert into notifications (ts, severity, channel, payload) "
                    "values (now(), :sev, 'watchdog', cast(:p as jsonb))"
                ),
                {"sev": severity,
                 "p": json.dumps({"alert_key": "watchdog:restart", "message": message}, ensure_ascii=False)},
            )
            s.commit()
        from argus.ops.heartbeat import _push_telegram

        _push_telegram(f"ARGUS 看門狗\n{message}")
    except Exception as exc:
        log(f"notify failed: {str(exc)[:160]}")


def main() -> None:
    check_only = "--check" in sys.argv
    VAR.mkdir(exist_ok=True)
    if healthy():
        if check_only:
            print("healthy")
        return
    if check_only:
        print("UNHEALTHY")
        return

    state = {}
    if STATE.exists():
        try:
            state = json.loads(STATE.read_text(encoding="utf-8"))
        except Exception:
            state = {}
    if time.time() - state.get("last_restart", 0) < RESTART_COOLDOWN_S:
        log("unhealthy but within cooldown; skip restart")
        return

    log("Core unhealthy -> recovering")
    if not pg_running():
        log("PG down -> starting")
        start_pg()
    pids = core_pids()
    if pids:
        log(f"kill hung core pids {pids}")
        kill(pids)
        time.sleep(2)
    start_core()
    STATE.write_text(json.dumps({"last_restart": time.time()}), encoding="utf-8")
    log("Core restart issued")
    notify("critical", "看门狗检测到 Core 宕机并已自动重启")

    for _ in range(10):
        time.sleep(3)
        if healthy():
            log("Core healthy after restart")
            return
    log("Core still unhealthy after restart attempt")


if __name__ == "__main__":
    main()