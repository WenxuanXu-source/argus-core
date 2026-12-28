# -*- coding: utf-8 -*-
"""生成 8 个 ARGUS 静态网站（vanilla HTML/CSS/JS，无构建步骤）。

设计系统：暗色 #0a0a0c、紫 #9a6bff、金 #e9c46a、Georgia + Noto Serif TC；
繁體中文默认 + English 切换；无数据显示 Empty State；
数据来自 argus-data 仓库（raw.githubusercontent.com，jsDelivr 兜底）。
"""

import json
import pathlib

BASE = pathlib.Path(r"F:\Xu Wenxuan\All Files Main Files\BnKnSystem")

# URL_MODE:
#   "namespace" —— 用户主站 www.wenxuanxu.uk 的自定义域名延伸到项目路径（www.wenxuanxu.uk/<repo>/），
#                  无需任何 DNS 改动，Pages 已 built，立即 200。当前默认。
#   "githubio"  —— wenxuanxu-source.github.io/<repo>/，会 301 跳到 namespace URL（多一跳）
#   "custom"    —— 每个站点独立子域名（argus.wenxuanxu.uk 等）：需先在 Cloudflare 为各子域加
#                  CNAME 指向 wenxuanxu-source.github.io，再运行 scripts/cloudflare_dns.py
GITHUB_OWNER = "wenxuanxu-source"
NAMESPACE_DOMAIN = "www.wenxuanxu.uk"
URL_MODE = "namespace"


def active_url(folder: str, domain: str) -> str:
    if URL_MODE == "custom":
        return f"https://{domain}"
    if URL_MODE == "githubio":
        return f"https://{GITHUB_OWNER}.github.io/{folder}/"
    return f"https://{NAMESPACE_DOMAIN}/{folder}/"


SITES = [
    ("BnKnArgus", "argus.wenxuanxu.uk", "ARGUS 總覽", "ARGUS Overview"),
    ("BnKnMarkets", "markets.wenxuanxu.uk", "市場數據", "Markets"),
    ("BnKnPredictions", "predictions.wenxuanxu.uk", "預測記錄", "Predictions"),
    ("BnKnResearch", "research.wenxuanxu.uk", "研究簡報", "Research"),
    ("BnKnPortfolio", "portfolio.wenxuanxu.uk", "紙面組合", "Paper Portfolio"),
    ("BnKnRisk", "risk.wenxuanxu.uk", "風險監控", "Risk"),
    ("BnKnModels", "models.wenxuanxu.uk", "模型與回測", "Models & Backtests"),
    ("BnKnArgusArchive", "argusarchive.wenxuanxu.uk", "資料檔案庫", "Data Archive"),
]

# 每站 sections：{zh,en,intro_zh,intro_en,panels:[{file,path,kind,cols,title_zh,title_en}]}
SITE_CONFIG = {
    "BnKnArgus": {
        "panels": [
            {"file": "status.json", "path": "row_counts", "kind": "kv", "title_zh": "資料庫規模", "title_en": "Database Row Counts"},
            {"file": "status.json", "path": "data_sources", "kind": "health", "title_zh": "資料源健康", "title_en": "Data Source Health"},
            {"file": "status.json", "path": "recent_tasks", "kind": "table", "title_zh": "最近任務", "title_en": "Recent Tasks",
             "cols": [["kind", "任務", "Task"], ["status", "狀態", "Status", "badge"], ["finished_at", "完成", "Finished", "date"]]},
            {"file": "intelligence/agents.json", "path": "reports", "kind": "narratives", "title_zh": "分析師團隊最新報告", "title_en": "Latest Agent Reports",
             "only": "chief_analyst"},
            {"file": "intelligence/aie.json", "path": "events", "kind": "table", "title_zh": "自主檢測事件（統一事件庫）", "title_en": "Autonomously Detected Events",
             "cols": [["detected_at", "檢測", "Detected", "date"], ["kind", "類型", "Kind", "badge"], ["category", "類別", "Category"], ["title", "事件", "Event"], ["importance", "重要性", "Importance", "num"], ["confidence", "信心", "Confidence", "num"], ["status", "狀態", "Status", "badge"]]},
            {"file": "intelligence/aie.json", "path": "research_plans", "kind": "table", "title_zh": "自主研究計劃", "title_en": "Autonomous Research Plans",
             "cols": [["created_at", "建立", "Created", "date"], ["origin", "來源", "Origin", "badge"], ["priority", "優先級", "Priority", "num"], ["question", "研究問題", "Question"], ["status", "狀態", "Status", "badge"]]},
            {"file": "intelligence/aie.json", "path": "knowledge_edges", "kind": "table", "title_zh": "知識圖譜關係（未驗證＝hypothesis）", "title_en": "Knowledge Graph Edges (unverified = hypothesis)",
             "cols": [["src", "源節點", "Source"], ["relation", "關係", "Relation", "badge"], ["dst", "目標節點", "Target"], ["confidence", "信心", "Confidence", "num"], ["status", "狀態", "Status", "badge"], ["evidence", "證據", "Evidence", "json"]]},
            {"file": "intelligence/aie.json", "path": "reflections", "kind": "table", "title_zh": "自我反思", "title_en": "Self-Reflection",
             "cols": [["created_at", "時間", "Time", "date"], ["kind", "類型", "Kind", "badge"], ["period", "週期", "Period"], ["summary", "反思摘要", "Summary"]]},
            {"file": "intelligence/aie.json", "path": "scorecards", "kind": "table", "title_zh": "Agent 績效評分卡", "title_en": "Agent Performance Scorecards",
             "cols": [["agent_id", "Agent", "Agent"], ["period", "週期", "Period", "date"], ["score", "分數", "Score", "num"], ["metrics", "指標", "Metrics", "json"]]},
            {"file": "intelligence/aie.json", "path": "improvements", "kind": "table", "title_zh": "改進提案（僅建議，不自動改動生產模型/風控）", "title_en": "Improvement Proposals (advisory only)",
             "cols": [["created_at", "建立", "Created", "date"], ["kind", "類型", "Kind", "badge"], ["priority", "優先級", "Priority", "num"], ["proposal", "提案", "Proposal"], ["status", "狀態", "Status", "badge"]]},
        ],
        "intro_zh": "ARGUS 是長期自主運行的金融研究與決策支援系統：自動採集市場與宏观資料、生成可檢驗預測、執行紙面交易、獨立風控監督。ARGUS 2.0 自主智能引擎（AIE）持續運行 OBSERVE→DETECT→DISCOVER→EVALUATE→PLAN→REFLECT→SCORE→IMPROVE→BRIEF 循環：從真實資料檢測事件、自主立項研究、評價預測、反思偏差並提出改進建議。所有記錄 append-only，不可篡改；改進提案僅為建議，不自動改動生產模型或風控限額。本系統不提供投資建議，實盤交易閘門永久關閉直至明確授權。",
        "intro_en": "ARGUS is a long-running autonomous financial research system: it collects market and macro data, generates verifiable predictions, runs a paper portfolio under independent deterministic risk control. The ARGUS 2.0 Autonomous Intelligence Engine (AIE) continuously runs an OBSERVE→DETECT→DISCOVER→EVALUATE→PLAN→REFLECT→SCORE→IMPROVE→BRIEF loop: detecting events from real data, autonomously opening research plans, scoring predictions, reflecting on biases and proposing improvements. All records are append-only; improvement proposals are advisory and never auto-modify production models or risk limits. Not investment advice; the live-trading gate stays closed until explicitly authorized.",
    },
    "BnKnMarkets": {
        "panels": [
            {"file": "markets/equity_latest.json", "kind": "table", "title_zh": "美股與指數", "title_en": "US Equities & Indices",
             "cols": [["symbol", "代碼", "Symbol"], ["last_close", "最新價", "Last", "num"], ["change_1d_pct", "日漲跌%", "1D %", "pct"], ["change_7d_pct", "週漲跌%", "7D %", "pct"], ["last_ts", "時間", "Time", "date"], ["source", "來源", "Source"]]},
            {"file": "markets/crypto_latest.json", "kind": "table", "title_zh": "加密資產", "title_en": "Crypto",
             "cols": [["symbol", "代碼", "Symbol"], ["last_close", "最新價", "Last", "num"], ["change_1d_pct", "日漲跌%", "1D %", "pct"], ["change_7d_pct", "週漲跌%", "7D %", "pct"], ["last_ts", "時間", "Time", "date"]]},
            {"file": "markets/crypto_derivatives.json", "kind": "table", "title_zh": "加密衍生品（資金費率/未平倉）", "title_en": "Crypto Derivatives",
             "cols": [["symbol", "代碼", "Symbol"], ["funding_rate", "資金費率", "Funding", "num6"], ["open_interest", "未平倉量", "Open Interest", "num"], ["ts", "時間", "Time", "date"], ["source", "來源", "Source"]]},
            {"file": "markets/macro_latest.json", "kind": "table", "title_zh": "宏觀序列（最新 vintage）", "title_en": "Macro Series (latest vintage)",
             "cols": [["series_id", "序列", "Series"], ["title", "名稱", "Title"], ["value", "值", "Value", "num"], ["units", "單位", "Units"], ["obs_date", "觀察日", "Obs Date", "date"], ["vintage_date", "Vintage", "Vintage", "date"]]},
            {"file": "polymarket/markets.json", "kind": "table", "title_zh": "Polymarket 熱門市場", "title_en": "Polymarket Top Markets",
             "cols": [["question", "問題", "Question"], ["volume", "成交量", "Volume", "num"], ["liquidity", "流動性", "Liquidity", "num"], ["end_date", "結束", "Ends", "date"]]},
        ],
        "intro_zh": "全部數據由 ARGUS Core 自動採集（yfinance/Stooq、Binance/OKX、CoinGecko、FRED、Polymarket），每 30 分鐘發布快照。",
        "intro_en": "All data collected automatically by ARGUS Core (yfinance/Stooq, Binance/OKX, CoinGecko, FRED, Polymarket), published every 30 minutes.",
    },
    "BnKnPredictions": {
        "panels": [
            {"file": "intelligence/predictions.json", "path": "by_model", "kind": "table", "title_zh": "模型表現（已評估）", "title_en": "Model Performance (evaluated)",
             "cols": [["model_id", "模型", "Model"], ["n", "樣本", "N", "num"], ["mean_brier", "平均 Brier", "Mean Brier", "num"], ["hits", "方向命中", "Hits", "num"]]},
            {"file": "intelligence/predictions.json", "path": "recent", "kind": "table", "title_zh": "最近預測（不可篡改）", "title_en": "Recent Predictions (append-only)",
             "cols": [["prediction_time", "時間", "Time", "date"], ["symbol", "標的", "Asset"], ["direction", "方向", "Direction", "badge"], ["probability", "機率", "Prob.", "num"], ["horizon", "期限", "Horizon"], ["model_id", "模型", "Model"], ["expires_at", "到期", "Expires", "date"], ["rationale", "依據", "Rationale"]]},
            {"file": "intelligence/predictions.json", "path": "evaluations", "kind": "table", "title_zh": "評估結果", "title_en": "Evaluations",
             "cols": [["evaluated_at", "時間", "Time", "date"], ["symbol", "標的", "Asset"], ["model_id", "模型", "Model"], ["brier", "Brier", "Brier", "num"], ["directional_hit", "命中", "Hit", "bool"], ["actual_outcome", "實際", "Actual"]]},
        ],
        "intro_zh": "每条預測在生成時寫入資料庫（append-only，觸發器禁止修改與刪除），到期後自動評估 Brier 分數與方向命中率。模型為誠實標註的基線模型，數據不足時跳過，絕不虛構。",
        "intro_en": "Every prediction is written at generation time (append-only; triggers forbid UPDATE/DELETE) and automatically scored (Brier, directional hit) after expiry. Baseline models, honestly labeled; skipped when data is insufficient — never fabricated.",
    },
    "BnKnResearch": {
        "panels": [
            {"file": "intelligence/agents.json", "path": "reports", "kind": "narratives", "title_zh": "分析師團隊報告", "title_en": "Agent Reports"},
            {"file": "intelligence/research.json", "path": "hypotheses", "kind": "table", "title_zh": "研究假設", "title_en": "Research Hypotheses",
             "cols": [["created_at", "建立", "Created", "date"], ["question", "問題", "Question"], ["status", "狀態", "Status", "badge"]]},
            {"file": "intelligence/research.json", "path": "experiments", "kind": "table", "title_zh": "實驗結果", "title_en": "Experiments",
             "cols": [["ran_at", "執行", "Ran", "date"], ["status", "狀態", "Status", "badge"], ["conclusion", "結論", "Conclusion"], ["limitations", "限制", "Limitations"]]},
            {"file": "news/latest.json", "kind": "table", "title_zh": "最新新聞（僅標題與連結）", "title_en": "Latest News (headlines only)",
             "cols": [["published_at", "發布", "Published", "date"], ["title", "標題", "Title", "link"], ["source", "來源", "Source"], ["category", "分類", "Category"]]},
        ],
        "intro_zh": "11 個 AI Agent 每日從資料庫讀取真實事實生成研究簡報；數字全部來自 SQL 查詢，本地 LLM 僅撰寫敘述（不可用時降級為純事實）。R&D Agent 自主提出假設並運行事件研究實驗，結論如實記錄（包括「無顯著效應」與「數據不足」）。",
        "intro_en": "11 AI agents produce daily briefings from real database facts; every number comes from SQL, the local LLM only writes narrative (degrades to facts-only when unavailable). The R&D agent proposes hypotheses and runs event-study experiments, recording conclusions honestly — including 'no significant effect' and 'insufficient data'.",
    },
    "BnKnPortfolio": {
        "panels": [
            {"file": "intelligence/portfolio.json", "path": "snapshots", "kind": "sparkline", "title_zh": "NAV 走勢", "title_en": "NAV History", "key": "nav"},
            {"file": "intelligence/portfolio.json", "path": "positions", "kind": "table", "title_zh": "當前持倉", "title_en": "Current Positions",
             "cols": [["symbol", "標的", "Symbol"], ["qty", "數量", "Qty", "num"], ["avg_cost", "均價", "Avg Cost", "num"]]},
            {"file": "intelligence/portfolio.json", "path": "trades", "kind": "table", "title_zh": "交易記錄（append-only）", "title_en": "Trades (append-only)",
             "cols": [["ts", "時間", "Time", "date"], ["symbol", "標的", "Symbol"], ["side", "方向", "Side", "badge"], ["qty", "數量", "Qty", "num"], ["price", "價格", "Price", "num"], ["fee", "費用", "Fee", "num"], ["realized_pnl", "已實現盈虧", "Realized P&L", "num"], ["rationale", "依據", "Rationale"]]},
            {"file": "intelligence/portfolio.json", "path": "snapshots", "kind": "table", "title_zh": "NAV 快照", "title_en": "NAV Snapshots",
             "cols": [["ts", "時間", "Time", "date"], ["nav", "NAV", "NAV", "num"], ["cash", "現金", "Cash", "num"], ["exposure", "曝險", "Exposure", "num"], ["drawdown", "回撤", "Drawdown", "num"], ["sharpe", "Sharpe", "Sharpe", "num"]], "reverse": True},
        ],
        "intro_zh": "紙面組合 paper_main：初始 100,000 USD，動量排名前 2 持有、總曝險上限 50%，每筆交易先經獨立風控模組檢查，Kill Switch 觸發時停止開倉。僅為研究紀錄，非真實資金，不構成投資建議。",
        "intro_en": "Paper portfolio paper_main: 100,000 USD initial, top-2 momentum holdings, 50% max exposure; every trade passes the independent risk module, and the kill switch halts new positions. Research record only — not real money, not investment advice.",
    },
    "BnKnRisk": {
        "panels": [
            {"file": "intelligence/risk.json", "path": "kill_switch", "kind": "killswitch", "title_zh": "Kill Switch 狀態", "title_en": "Kill Switch"},
            {"file": "intelligence/risk.json", "path": "limits", "kind": "kv", "title_zh": "風控限額（獨立確定性模組，Agent 不可修改）", "title_en": "Risk Limits (independent deterministic module; agents cannot modify)"},
            {"file": "intelligence/risk.json", "path": "events", "kind": "table", "title_zh": "風險事件", "title_en": "Risk Events",
             "cols": [["ts", "時間", "Time", "date"], ["severity", "等級", "Severity", "badge"], ["rule", "規則", "Rule"], ["action_taken", "處置", "Action"]]},
        ],
        "intro_zh": "風控由獨立於所有 AI Agent 的確定性程式碼執行：限額檢查、回撤監控、自動 Kill Switch。Agent 只有建議權。實盤交易閘門（live_trading_gate）預設永久關閉，開啟需要明確的人工授權。",
        "intro_en": "Risk control is deterministic code independent of all AI agents: limit checks, drawdown monitoring, automatic kill switch. Agents may only advise. The live-trading gate is permanently closed by default and requires explicit human authorization.",
    },
    "BnKnModels": {
        "panels": [
            {"file": "intelligence/models.json", "path": "models", "kind": "table", "title_zh": "模型註冊表", "title_en": "Model Registry",
             "cols": [["model_id", "ID", "ID"], ["name", "名稱", "Name"], ["family", "族", "Family"], ["task", "任務", "Task"], ["status", "狀態", "Status", "badge"]]},
            {"file": "intelligence/models.json", "path": "versions", "kind": "table", "title_zh": "模型版本", "title_en": "Model Versions",
             "cols": [["model_id", "模型", "Model"], ["version", "版本", "Version"], ["trained_at", "訓練", "Trained", "date"], ["oos_metrics", "OOS 指標", "OOS Metrics", "json"]]},
            {"file": "intelligence/models.json", "path": "backtests", "kind": "table", "title_zh": "回測（含交易成本與滑點）", "title_en": "Backtests (with fees & slippage)",
             "cols": [["ran_at", "時間", "Ran", "date"], ["strategy_id", "策略", "Strategy"], ["mode", "模式", "Mode"], ["metrics", "指標", "Metrics", "json"]]},
        ],
        "intro_zh": "全部模型為誠實標註的基線（L2 邏輯回歸、AR(1)、市場機率收縮、SMA 交叉等），狀態机 experimental → challenger → champion 由評估數據驅動，未經樣本外測試不得進入生產。回測含 0.1% 手續費與 0.05% 滑點，訊號次日生效防前視偏差。",
        "intro_en": "All models are honestly-labeled baselines (L2 logistic, AR(1), probability shrinkage, SMA cross). The experimental → challenger → champion state machine is driven by out-of-sample evaluation; nothing enters production untested. Backtests include 0.1% fees and 0.05% slippage, with next-day signal execution to prevent look-ahead.",
    },
    "BnKnArgusArchive": {
        "panels": [
            {"file": "status.json", "path": "row_counts", "kind": "kv", "title_zh": "已歸檔記錄規模", "title_en": "Archived Record Counts"},
            {"file": "status.json", "path": "data_sources", "kind": "health", "title_zh": "採集源狀態", "title_en": "Collection Sources"},
            {"file": "status.json", "path": "", "kind": "meta", "title_zh": "發布資訊", "title_en": "Publication Info"},
        ],
        "intro_zh": "ARGUS 的永久檔案層：PostgreSQL 每日 pg_dump 備份至外置數據盤（保留 14 份）；JSON 快照每 30 分鐘發布至 argus-data 仓库，git 歷史天然保留每一次發布；predictions 與 trades 表由資料庫觸發器強制 append-only。",
        "intro_en": "The permanent archive layer of ARGUS: daily pg_dump backups to the external data volume (14 retained); JSON snapshots published to the argus-data repository every 30 minutes, where git history preserves every release; predictions and trades tables are append-only by database trigger.",
    },
}

CSS = """
:root{--bg:#0a0a0c;--panel:#131318;--panel2:#17171d;--border:#26262e;--text:#e8e6e3;--muted:#8b8a93;
--purple:#9a6bff;--gold:#e9c46a;--red:#e5484d;--green:#46a758}
*{box-sizing:border-box;margin:0}
body{background:var(--bg);color:var(--text);font:15px/1.7 Georgia,'Palatino Linotype','Noto Serif TC',serif;min-height:100vh}
a{color:var(--purple);text-decoration:none}a:hover{text-decoration:underline}
header{border-bottom:1px solid var(--border);padding:28px 24px 20px;max-width:1200px;margin:0 auto}
h1{font-size:26px;letter-spacing:.05em;color:var(--gold);font-weight:600}
h1 .mark{color:var(--purple)}
.sub{color:var(--muted);font-size:13px;margin-top:4px}
nav.sites{display:flex;flex-wrap:wrap;gap:6px;padding:10px 24px;max-width:1200px;margin:0 auto;border-bottom:1px solid var(--border)}
nav.sites a{color:var(--muted);font-size:13px;padding:4px 10px;border:1px solid transparent;border-radius:6px}
nav.sites a:hover{color:var(--text);text-decoration:none}
nav.sites a.cur{color:var(--purple);border-color:var(--purple)}
.toolbar{display:flex;justify-content:flex-end;gap:10px;padding:8px 24px;max-width:1200px;margin:0 auto}
.toolbar button{background:none;border:1px solid var(--border);color:var(--muted);padding:3px 12px;border-radius:6px;cursor:pointer;font:inherit;font-size:12px}
.toolbar button.on{color:var(--gold);border-color:var(--gold)}
main{max-width:1200px;margin:0 auto;padding:10px 24px 60px}
.intro{color:var(--muted);font-size:14px;margin:10px 0 26px;border-left:2px solid var(--purple);padding-left:14px}
section{margin-bottom:34px}
h2{font-size:17px;color:var(--purple);letter-spacing:.04em;margin-bottom:10px;font-weight:600}
.panel{background:var(--panel);border:1px solid var(--border);border-radius:10px;padding:16px;overflow-x:auto}
table{width:100%;border-collapse:collapse;font-size:13.5px}
th{color:var(--muted);text-align:left;font-weight:400;border-bottom:1px solid var(--border);padding:7px 9px;white-space:nowrap}
td{border-bottom:1px solid #1c1c22;padding:7px 9px;vertical-align:top}
tr:hover td{background:var(--panel2)}
.kv{display:grid;grid-template-columns:repeat(auto-fill,minmax(170px,1fr));gap:10px}
.kv .cell{background:var(--panel2);border:1px solid var(--border);border-radius:8px;padding:10px}
.kv .k{color:var(--muted);font-size:12px}.kv .v{font-size:19px;margin-top:2px;color:var(--gold)}
.empty{color:var(--muted);font-style:italic;padding:18px 4px}
.badge{display:inline-block;padding:0 9px;border-radius:10px;border:1px solid var(--border);font-size:12px;color:var(--muted)}
.badge.ok,.badge.up,.badge.buy{border-color:var(--green);color:var(--green)}
.badge.degraded,.badge.down,.badge.flat,.badge.error,.badge.critical,.badge.sell{border-color:var(--red);color:var(--red)}
.badge.warn,.badge.high{border-color:var(--gold);color:var(--gold)}
.pos{color:var(--green)}.neg{color:var(--red)}
.report{background:var(--panel2);border:1px solid var(--border);border-radius:8px;padding:14px;margin-bottom:10px}
.report .who{color:var(--gold);font-size:14px;margin-bottom:6px}
.report .narr{font-size:14px;white-space:pre-wrap}
.report .facts{color:var(--muted);font-size:12px;margin-top:8px;white-space:pre-wrap;max-height:150px;overflow:auto}
.json{color:var(--muted);font-size:12px;white-space:pre-wrap;word-break:break-all;max-width:420px}
footer{border-top:1px solid var(--border);padding:18px 24px;max-width:1200px;margin:0 auto;color:var(--muted);font-size:12px}
svg.spark{width:100%;height:120px}
svg.spark polyline{fill:none;stroke:var(--purple);stroke-width:2}
"""

JS_TEMPLATE = r"""
const SITE="__FOLDER__";
const SITES=__SITES_JSON__;
const REPO="WenxuanXu-source/argus-data";
const CONFIG=__CONFIG_JSON__;
let LANG=localStorage.getItem("argus_lang")||"zh";
const $=s=>document.querySelector(s);
function esc(s){return String(s==null?"":s).replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]))}
function num(v,d){return v==null?"—":Number(v).toLocaleString("en-US",{maximumFractionDigits:d==null?4:d})}
function pct(v){if(v==null)return"—";const c=v>=0?"pos":"neg";return `<span class="${c}">${v>=0?"+":""}${Number(v).toFixed(2)}%</span>`}
function dt(v){return v?String(v).replace("T"," ").slice(0,16):"—"}
async function fetchData(file){
  const urls=[`https://raw.githubusercontent.com/${REPO}/main/data/${file}`,
              `https://cdn.jsdelivr.net/gh/${REPO}@main/data/${file}`];
  for(const u of urls){try{const r=await fetch(u,{cache:"no-store"});if(r.ok)return await r.json()}catch(e){}}
  return null;
}
function resolve(data,path){if(!path)return data;return path.split(".").reduce((a,k)=>a==null?a:a[k],data)}
function emptyState(){return `<div class="empty">${LANG==="zh"?"尚無資料 —— 系統運行後自動填充。":"No data yet — populated automatically as the system runs."}</div>`}
function renderTable(panel,rows){
  if(!Array.isArray(rows)||!rows.length)return emptyState();
  if(panel.reverse)rows=[...rows].reverse();
  const cols=panel.cols;
  let h="<table><tr>"+cols.map(c=>`<th>${esc(LANG==="zh"?c[1]:c[2])}</th>`).join("")+"</tr>";
  for(const r of rows.slice(0,120)){
    h+="<tr>"+cols.map(c=>{
      const v=r[c[0]],f=c[3];
      if(f==="num")return `<td>${num(v)}</td>`;
      if(f==="num6")return `<td>${num(v,6)}</td>`;
      if(f==="pct")return `<td>${pct(v)}</td>`;
      if(f==="date")return `<td>${dt(v)}</td>`;
      if(f==="badge")return `<td><span class="badge ${esc(String(v||""))}">${esc(v==null?"—":v)}</span></td>`;
      if(f==="bool")return `<td>${v==null?"—":(v?'<span class="pos">✓</span>':'<span class="neg">✗</span>')}</td>`;
      if(f==="link")return `<td><a href="${esc(r.url||"#")}" target="_blank" rel="noopener">${esc(v)}</a></td>`;
      if(f==="json")return `<td><div class="json">${esc(JSON.stringify(v))}</div></td>`;
      return `<td>${esc(v)}</td>`;
    }).join("")+"</tr>";
  }
  return h+"</table>";
}
function renderKV(obj){
  if(!obj||typeof obj!=="object"||!Object.keys(obj).length)return emptyState();
  return `<div class="kv">`+Object.entries(obj).map(([k,v])=>{
    const val=(v&&typeof v==="object")?(v.status||JSON.stringify(v)):v;
    return `<div class="cell"><div class="k">${esc(k)}</div><div class="v">${typeof val==="number"?num(val,0):esc(val)}</div></div>`;
  }).join("")+`</div>`;
}
function renderHealth(obj){
  if(!obj||!Object.keys(obj).length)return emptyState();
  return `<div class="kv">`+Object.entries(obj).map(([k,v])=>
    `<div class="cell"><div class="k">${esc(k)}</div><div class="v"><span class="badge ${esc(v.status)}">${esc(v.status)}</span></div><div class="k">${dt(v.checked_at)}</div></div>`).join("")+`</div>`;
}
function renderNarratives(reports,only){
  if(!Array.isArray(reports)||!reports.length)return emptyState();
  let rs=reports;if(only)rs=rs.filter(r=>r.agent_id===only);
  if(!rs.length)return emptyState();
  return rs.map(r=>{
    const body=r.narrative?`<div class="narr">${esc(r.narrative)}</div>`:
      `<div class="narr" style="color:var(--muted)">${LANG==="zh"?"（本次未生成敘述——僅事實記錄）":"(no narrative this run — facts only)"}</div>`;
    const facts=r.facts&&Object.keys(r.facts).length?`<div class="facts">${esc(JSON.stringify(r.facts,null,1))}</div>`:"";
    return `<div class="report"><div class="who">${esc(r.agent_id)} · ${esc(r.task)} <span class="badge ${esc(r.status)}">${esc(r.status)}</span> <span style="color:var(--muted);font-size:12px">${dt(r.finished_at)}</span></div>${body}${facts}</div>`;
  }).join("");
}
function renderSparkline(rows,key){
  if(!Array.isArray(rows)||rows.length<2)return emptyState();
  const vals=rows.map(r=>Number(r[key])).filter(v=>isFinite(v));
  if(vals.length<2)return emptyState();
  const mn=Math.min(...vals),mx=Math.max(...vals),W=1100,H=110;
  const pts=vals.map((v,i)=>`${(i/(vals.length-1)*W).toFixed(1)},${(H-((v-mn)/((mx-mn)||1))*H).toFixed(1)}`).join(" ");
  return `<svg class="spark" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none"><polyline points="${pts}"/></svg>
  <div class="k" style="color:var(--muted);font-size:12px">${num(mn)} → ${num(mx)}（${vals.length} ${LANG==="zh"?"個快照":"snapshots"}）</div>`;
}
function renderKill(ks){
  if(!ks)return emptyState();
  const armed=ks.armed;
  return `<div class="kv"><div class="cell"><div class="k">Kill Switch</div><div class="v" style="color:${armed?"var(--red)":"var(--green)"}">${armed?(LANG==="zh"?"已觸發":"ARMED"):(LANG==="zh"?"正常":"SAFE")}</div></div>
  <div class="cell"><div class="k">${LANG==="zh"?"原因":"Reason"}</div><div class="v" style="font-size:13px">${esc(ks.reason||"—")}</div></div>
  <div class="cell"><div class="k">${LANG==="zh"?"觸發時間":"Triggered"}</div><div class="v" style="font-size:13px">${dt(ks.triggered_at)}</div></div></div>`;
}
function renderMeta(st){
  if(!st)return emptyState();
  return `<div class="kv">
  <div class="cell"><div class="k">${LANG==="zh"?"發布時間":"Published"}</div><div class="v" style="font-size:14px">${dt(st.generated_at)}</div></div>
  <div class="cell"><div class="k">${LANG==="zh"?"實盤交易":"Live Trading"}</div><div class="v" style="font-size:14px;color:var(--red)">${st.live_trading_enabled?(LANG==="zh"?"已開啟":"ENABLED"):(LANG==="zh"?"關閉（規格要求）":"DISABLED (by spec)")}</div></div>
  <div class="cell"><div class="k">${LANG==="zh"?"資料仓库":"Data Repo"}</div><div class="v" style="font-size:14px"><a href="https://github.com/${REPO}" target="_blank" rel="noopener">argus-data</a></div></div></div>`;
}
async function renderPanel(sec,panel){
  const data=await fetchData(panel.file);
  const rows=data==null?null:resolve(data,panel.path||"");
  let inner;
  switch(panel.kind){
    case "table":inner=renderTable(panel,rows);break;
    case "kv":inner=renderKV(rows);break;
    case "health":inner=renderHealth(rows);break;
    case "narratives":inner=renderNarratives(rows,panel.only);break;
    case "sparkline":inner=renderSparkline(rows,panel.key);break;
    case "killswitch":inner=renderKill(rows);break;
    case "meta":inner=renderMeta(data);break;
    default:inner=emptyState();
  }
  if(data==null)inner=`<div class="empty">${LANG==="zh"?"資料快照載入失敗（網路或發布尚未完成）。":"Failed to load snapshot (network or publication pending)."}</div>`+inner;
  sec.querySelector(".panel").innerHTML=inner;
}
function build(){
  const me=SITES.find(s=>s[0]===SITE);
  document.title=(LANG==="zh"?me[2]:me[3])+" · ARGUS";
  $("h1").innerHTML=`<span class="mark">ARGUS</span> · ${esc(LANG==="zh"?me[2]:me[3])}`;
  $("#intro").textContent=LANG==="zh"?CONFIG.intro_zh:CONFIG.intro_en;
  $("#nav").innerHTML=SITES.map(s=>`<a href="${s[1]}" class="${s[0]===SITE?"cur":""}">${esc(LANG==="zh"?s[2]:s[3])}</a>`).join("");
  $("#main").innerHTML=CONFIG.panels.map((p,i)=>`<section><h2>${esc(LANG==="zh"?p.title_zh:p.title_en)}</h2><div class="panel" id="p${i}"><div class="empty">…</div></div></section>`).join("");
  CONFIG.panels.forEach((p,i)=>renderPanel(document.querySelectorAll("section")[i],p));
  $("#zh").className=LANG==="zh"?"on":"";$("#en").className=LANG==="en"?"on":"";
  $("#pub").textContent="";
  fetchData("status.json").then(st=>{if(st)$("#pub").textContent=(LANG==="zh"?"資料發布於 ":"Data published ")+dt(st.generated_at)+" UTC"});
}
function setLang(l){LANG=l;localStorage.setItem("argus_lang",l);build()}
build();
"""

PAGE = """<!DOCTYPE html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} · ARGUS</title>
<meta name="description" content="ARGUS — Autonomous Financial Intelligence。數據來自 ARGUS Core 自動發布的真實快照；本站為研究紀錄，不構成投資建議。">
<style>{css}</style>
</head>
<body>
<header><h1></h1><div class="sub">Autonomous Financial Intelligence · 自主金融研究系統 · 非投資建議 / Not investment advice</div></header>
<div class="toolbar"><button id="zh" onclick="setLang('zh')">繁體中文</button><button id="en" onclick="setLang('en')">English</button></div>
<nav class="sites" id="nav"></nav>
<main><p class="intro" id="intro"></p><div id="main"></div></main>
<footer><span id="pub"></span> · Powered by ARGUS Core · predictions &amp; trades are append-only (immutable by database trigger)</footer>
<script>{js}</script>
</body>
</html>
"""


def main() -> None:
    sites_js = [[folder, active_url(folder, domain), tz, te] for folder, domain, tz, te in SITES]
    sites_json = json.dumps(sites_js, ensure_ascii=False)
    for folder, domain, title_zh, title_en in SITES:
        cfg = SITE_CONFIG[folder]
        out = BASE / folder
        out.mkdir(parents=True, exist_ok=True)
        js = (JS_TEMPLATE
              .replace("__FOLDER__", folder)
              .replace("__SITES_JSON__", sites_json)
              .replace("__CONFIG_JSON__", json.dumps(cfg, ensure_ascii=False)))
        html = PAGE.format(title=title_zh, css=CSS, js=js)
        (out / "index.html").write_text(html, encoding="utf-8")
        if URL_MODE == "custom":
            (out / "CNAME").write_text(domain + "\n", encoding="utf-8")
        else:
            if (out / "CNAME").exists():
                (out / "CNAME").unlink()
        (out / ".nojekyll").write_text("", encoding="utf-8")
        print("generated", out, "->", active_url(folder, domain))


if __name__ == "__main__":
    main()
