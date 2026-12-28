import uvicorn

from argus.config import settings
from argus.db.migrate import migrate

if __name__ == "__main__":
    migrate()
    uvicorn.run(
        "argus.api.main:app",
        host=settings.argus_api_host,
        port=settings.argus_api_port,
        log_level="info",
    )