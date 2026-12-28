"""Ollama 客户端：仅用于叙述/分类辅助。数值一律来自数据库，LLM 不得产生事实数字。

不可用时优雅降级为模板文本（调用方处理 None）。
"""

import logging

import httpx

from argus.config import settings

log = logging.getLogger("argus.intelligence.ollama")

MODEL = "deepseek-r1:7b"
TIMEOUT = 90


def available() -> bool:
    try:
        r = httpx.get(f"{settings.ollama_url}/api/tags", timeout=5)
        return r.status_code == 200
    except Exception:
        return False


def narrate(system: str, facts_block: str, max_tokens: int = 600) -> str | None:
    """基于给定的事实数据生成叙述。返回 None 表示降级。"""
    prompt = (
        f"{system}\n\n"
        "以下事实数据来自 ARGUS 数据库（真实采集），你只能基于这些数字撰写分析叙述，"
        "禁止编造任何未提供的数字、价格或事件。用繁體中文，200 字以内，学术克制风格。\n\n"
        f"事实数据（JSON）：\n{facts_block}"
    )
    try:
        r = httpx.post(
            f"{settings.ollama_url}/api/generate",
            json={
                "model": MODEL,
                "prompt": prompt,
                "stream": False,
                "options": {"temperature": 0.3, "num_predict": max_tokens},
            },
            timeout=TIMEOUT,
        )
        r.raise_for_status()
        text = r.json().get("response", "").strip()
        return text or None
    except Exception as exc:
        log.warning("ollama unavailable, degrade to template: %s", exc)
        return None
