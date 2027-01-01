"""外置数据盘探测与降级模式。

数据盘不硬编码盘符：优先按配置盘符上的标志文件确认，
其次扫描所有盘符寻找标志文件；找不到则进入降级模式，
归档任务入队等待，Core 不崩溃。
"""

import os
import string
from dataclasses import dataclass
from pathlib import Path

from argus.config import settings

MARKER = ".argus-volume-marker"


@dataclass
class StorageStatus:
    connected: bool
    root: Path | None
    degraded_reason: str | None = None


def find_data_volume(preferred: Path | None = None) -> StorageStatus:
    preferred = preferred or Path(settings.argus_data_volume + "/ARGUS")
    if (preferred / MARKER).exists():
        return StorageStatus(True, preferred)
    if os.name == "nt":
        for letter in string.ascii_uppercase:
            candidate = Path(f"{letter}:/ARGUS")
            if candidate != preferred and (candidate / MARKER).exists():
                return StorageStatus(True, candidate)
    return StorageStatus(False, None, "data volume not found; archive tasks queued")


def ensure_data_dirs(root: Path) -> None:
    dirs = [
        "DATABASE/BACKUPS", "DATABASE/EXPORTS", "DATABASE/ARCHIVES",
        "MARKET_DATA/STOCKS", "MARKET_DATA/CRYPTO", "MARKET_DATA/POLYMARKET",
        "MARKET_DATA/FOREX", "MARKET_DATA/COMMODITIES",
        "MACROECONOMICS/FED", "MACROECONOMICS/INFLATION", "MACROECONOMICS/EMPLOYMENT",
        "MACROECONOMICS/INTEREST_RATES", "MACROECONOMICS/ECONOMIC_INDICATORS",
        "NEWS/FINANCIAL", "NEWS/ECONOMIC", "NEWS/POLITICAL", "NEWS/TECHNOLOGY", "NEWS/CRYPTO",
        "RESEARCH/DAILY_REPORTS", "RESEARCH/WEEKLY_REPORTS", "RESEARCH/MONTHLY_REPORTS",
        "RESEARCH/RESEARCH_PAPERS", "RESEARCH/HYPOTHESES", "RESEARCH/EXPERIMENTS",
        "PREDICTIONS/ACTIVE", "PREDICTIONS/COMPLETED", "PREDICTIONS/EVALUATIONS",
        "MODELS/PRODUCTION", "MODELS/EXPERIMENTAL", "MODELS/ARCHIVED",
        "BACKTESTING/RESULTS", "BACKTESTING/STRATEGIES", "BACKTESTING/BENCHMARKS",
        "TRADING/PAPER", "TRADING/LIVE", "TRADING/TRANSACTIONS",
        "AGENTS/LOGS", "AGENTS/REPORTS", "AGENTS/EXPERIMENTS",
        "SYSTEM_LOGS", "SYSTEM_BACKUPS",
    ]
    for d in dirs:
        (root / d).mkdir(parents=True, exist_ok=True)