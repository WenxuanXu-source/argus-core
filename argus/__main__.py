import logging
import threading

import uvicorn

from argus.config import settings
from argus.db.migrate import migrate
from argus.scheduler.engine import shutdown as sched_shutdown
from argus.scheduler.engine import start as sched_start
from argus.scheduler.executor import reset_stale_running
from argus.scheduler.jobs import catch_up_all

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")


def main() -> None:
    migrate()
    stale = reset_stale_running()
    if stale:
        logging.getLogger("argus").warning("reset %d stale running tasks", stale)
    sched = sched_start()

    def _catch_up() -> None:
        try:
            catch_up_all()
        except Exception:
            logging.getLogger("argus").exception("startup catch-up failed")

    threading.Thread(target=_catch_up, name="argus-catchup", daemon=True).start()
    try:
        uvicorn.run(
            "argus.api.main:app",
            host=settings.argus_api_host,
            port=settings.argus_api_port,
            log_level="info",
        )
    finally:
        sched_shutdown()


if __name__ == "__main__":
    main()