"""网络配置：读取 Windows 系统代理并清洗 NO_PROXY。

httpx 无法解析 NO_PROXY 中的裸 IPv6 地址（如 ::1）会抛 InvalidURL；
统一在此清洗，并显式提供系统代理地址给 httpx（trust_env 默认开启）。
"""

import logging
import os

if os.name == "nt":
    import winreg

log = logging.getLogger("argus.net")

_configured = False


def _read_windows_proxy() -> str | None:
    if os.name != "nt":
        return None
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
        ) as key:
            enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
            server, _ = winreg.QueryValueEx(key, "ProxyServer")
        if not enabled or not server:
            return None
        # 常见形式 "http=host:port;https=host:port" 或 "host:port"
        parts = {}
        for chunk in server.split(";"):
            if "=" in chunk:
                k, v = chunk.split("=", 1)
                parts[k] = v
            else:
                parts["default"] = chunk
        return parts.get("https") or parts.get("http") or parts.get("default")
    except OSError:
        return None


def _probe_local_proxy() -> str | None:
    """系统代理未启用时，探测本机常见代理端口（Clash 等），取第一个在监听的。"""
    import socket

    for port in (7897, 7890, 6789, 10809, 10808, 1080, 8888):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.3):
                return f"http://127.0.0.1:{port}"
        except OSError:
            continue
    return None


def configure_network() -> None:
    global _configured
    if _configured:
        return
    _configured = True
    proxy = os.environ.get("ARGUS_PROXY") or _read_windows_proxy() or _probe_local_proxy()
    if proxy:
        url = proxy if "://" in proxy else f"http://{proxy}"
        os.environ.setdefault("HTTP_PROXY", url)
        os.environ.setdefault("HTTPS_PROXY", url)
        log.info("using proxy %s", url)
    # 清洗：移除裸 IPv6 与方括号形式，httpx 只支持域名/IPv4/带括号 IPv6（其解析仍有 bug，直接排除）
    os.environ["NO_PROXY"] = "localhost,127.0.0.1,127.0.0.0/8"


def refresh_proxy() -> str | None:
    """重新探测本机代理，若与当前生效代理不同则更新 env（应对 Clash 端口漂移）。

    由心跳任务周期性调用：httpx 临时客户端与 git 子进程在每次请求/启动时读取 env，
    因此更新 env 后无需重启 Core 即可恢复采集/发布。无任何代理在监听时保持原值。
    """
    current = os.environ.get("HTTPS_PROXY") or os.environ.get("HTTP_PROXY")
    live = os.environ.get("ARGUS_PROXY") or _read_windows_proxy() or _probe_local_proxy()
    if not live:
        return current
    url = live if "://" in live else f"http://{live}"
    if url != current:
        os.environ["HTTP_PROXY"] = url
        os.environ["HTTPS_PROXY"] = url
        log.info("proxy refreshed %s -> %s", current, url)
    return url