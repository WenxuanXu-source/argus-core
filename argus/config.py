import os
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

CORE_DIR = Path(__file__).resolve().parent.parent
WORKSPACE_DIR = CORE_DIR.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=CORE_DIR / ".env", env_file_encoding="utf-8", extra="ignore"
    )

    argus_db_url: str = "postgresql+psycopg://argus:argus@127.0.0.1:5432/argus"
    argus_data_volume: str = "H:"
    argus_data_repo: Path = WORKSPACE_DIR / "repos" / "argus-data"
    argus_pg_dump: str = r"E:\Postgre SQL\bin\pg_dump.exe" if os.name == "nt" else "pg_dump"
    argus_api_host: str = "127.0.0.1"
    argus_api_port: int = 8700
    ollama_url: str = "http://localhost:11434"
    github_owner: str = "WenxuanXu-source"
    github_pat: str = ""
    fred_api_key: str = ""
    live_trading_enabled: bool = False
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""

    @property
    def workspace_dir(self) -> Path:
        return WORKSPACE_DIR

    @property
    def var_dir(self) -> Path:
        return WORKSPACE_DIR / "var"


settings = Settings()

# 必须在任何 httpx 请求前完成：清洗 NO_PROXY 并显式提供系统代理
from argus.net import configure_network  # noqa: E402

configure_network()