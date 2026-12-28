# -*- coding: utf-8 -*-
"""为 8 个 ARGUS 网站在 Cloudflare 添加 DNS 记录（自定义域名启用用）。

用法（需要 Cloudflare API Token，权限 Zone.DNS=Edit，zone=wenxuanxu.uk）：
  set CF_API_TOKEN=<token>
  python scripts/cloudflare_dns.py

或在 Cloudflare 面板手动添加以下 8 条记录（类型 CNAME，内容相同，代理状态=仅 DNS/灰云）：
  argus          CNAME  wenxuanxu-source.github.io
  markets        CNAME  wenxuanxu-source.github.io
  predictions    CNAME  wenxuanxu-source.github.io
  research       CNAME  wenxuanxu-source.github.io
  portfolio      CNAME  wenxuanxu-source.github.io
  risk           CNAME  wenxuanxu-source.github.io
  models         CNAME  wenxuanxu-source.github.io
  argusarchive   CNAME  wenxuanxu-source.github.io

记录生效后（通常几分钟）：把 scripts/gen_sites.py 的 URL_MODE 改为 "custom"，
重新运行生成器并推送 8 个站点仓库，自定义域名 + HTTPS 证书由 GitHub 自动签发。
"""

import os
import sys

import httpx

ZONE = "wenxuanxu.uk"
TARGET = "wenxuanxu-source.github.io"
SUBDOMAINS = ["argus", "markets", "predictions", "research", "portfolio", "risk", "models", "argusarchive"]


def main() -> int:
    token = os.environ.get("CF_API_TOKEN", "")
    if not token:
        print("缺少 CF_API_TOKEN 环境变量。")
        return 1
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    with httpx.Client(timeout=30) as c:
        r = c.get(f"https://api.cloudflare.com/client/v4/zones?name={ZONE}", headers=headers)
        zones = r.json().get("result") or []
        if not zones:
            print(f"找不到 zone {ZONE}（或 token 无权限）：", r.json().get("errors"))
            return 1
        zone_id = zones[0]["id"]
        existing = {
            rec["name"]
            for rec in c.get(
                f"https://api.cloudflare.com/client/v4/zones/{zone_id}/dns_records",
                headers=headers, params={"per_page": "200"},
            ).json().get("result", [])
        }
        for sub in SUBDOMAINS:
            name = f"{sub}.{ZONE}"
            if name in existing:
                print("skip existing:", name)
                continue
            resp = c.post(
                f"https://api.cloudflare.com/client/v4/zones/{zone_id}/dns_records",
                headers=headers,
                json={"type": "CNAME", "name": sub, "content": TARGET, "proxied": False, "ttl": 1, "comment": "ARGUS GitHub Pages"},
            ).json()
            print(("OK   " if resp.get("success") else "FAIL ") + name, "" if resp.get("success") else resp.get("errors"))
    print("DNS 记录完成。等解析生效后：gen_sites.py 改 URL_MODE='custom' 并重新生成推送。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
