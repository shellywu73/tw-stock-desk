#!/usr/bin/env python3
"""
GitHub Pages 靜態網頁打包腳本
執行後會將前端網頁與最新盤後數據（K線、基本面、大盤籌碼、創 X 年新高）輸出至 docs/ 目錄，
不影響本機 server.py 與 static/ 之運作。
"""

import csv
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")
DOCS_DIR = os.path.join(BASE_DIR, "docs")
API_DIR = os.path.join(DOCS_DIR, "api")
STOCK_API_DIR = os.path.join(API_DIR, "stock")

sys.path.insert(0, BASE_DIR)
import server  # noqa: E402

# 台灣50、產業龍頭、近期主流熱門族群與美股指標
EXTRA_STATIC_SYMBOLS = [
    "^TWII",
    # 半導體 / IC設計 / 晶圓代工 / 封測
    "2330", "2454", "2303", "3711", "3034", "2379", "3443", "3661", "5274", "6415", "6531", "3529", "2408", "2344",
    # AI 伺服器 / 代工 / 散熱 / 機殼 / 電源 / 滑軌
    "2317", "2382", "3231", "6669", "2356", "2376", "2308", "2301", "3017", "3324", "3653", "2059", "3533", "8210", "2324",
    # PCB / CCL / 載板 / 光通訊 / 網通
    "2383", "6274", "6213", "3037", "3189", "8046", "2368", "2345", "3363", "3081", "4979", "6442", "3163", "4908",
    # 設備 / 特化 / 面板 / 光電
    "3131", "3583", "6187", "1560", "3680", "2404", "6196", "3008", "3481", "2409",
    # 重電 / 綠能 / 航運 / 傳產 / 金融龍頭
    "1519", "1513", "1503", "1514", "2603", "2609", "2615", "2618", "2610",
    "2881", "2882", "2891", "2886", "2884", "2885", "2892", "5880", "1216", "2002", "1101", "1301", "1303", "2912",
    # 使用者常用與範例股
    "6245", "6214",
    # 美股指標
    "NVDA", "AAPL", "TSLA", "MSFT", "QQQ",
]


def write_json(path: str, data: dict):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)


def _safe_float(val, default=0.0):
    try:
        s = str(val).replace(",", "").strip()
        return float(s) if s not in ("", "---", "N/A", "null", "None") else default
    except Exception:
        return default


SHIOAJI_DIR = os.path.join(BASE_DIR, "data", "shioaji-data")
SHIOAJI_FIN_DIR = os.path.join(SHIOAJI_DIR, "v1", "tw", "financials", "json")
TW_STOCKER_DIR = os.path.join(BASE_DIR, "data", "tw_stocker")
TW_STOCKER_DATA_DIR = os.path.join(TW_STOCKER_DIR, "data")


def sync_tw_stocker() -> bool:
    """從 GitHub 同步 voidful/tw_stocker（台股歷史 OHLCV CSV），存於 data/tw_stocker（已列入 .gitignore）。"""
    os.makedirs(os.path.dirname(TW_STOCKER_DIR), exist_ok=True)
    try:
        if os.path.isdir(os.path.join(TW_STOCKER_DIR, ".git")):
            subprocess.run(
                ["git", "-C", TW_STOCKER_DIR, "pull", "--ff-only"],
                check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=45,
            )
        else:
            subprocess.run(
                ["git", "clone", "--depth", "1", "https://github.com/voidful/tw_stocker.git", TW_STOCKER_DIR],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120,
            )
        return os.path.isdir(TW_STOCKER_DATA_DIR)
    except Exception as e:
        print(f"  tw_stocker 同步失敗（將退回 Yahoo Finance）: {e}")
        return os.path.isdir(TW_STOCKER_DATA_DIR)


def load_tw_stocker_daily(sym: str, quote: dict = None):
    """從本機 data/tw_stocker/data/<sym>[.TW|.TWO].csv 讀取近 3 年日 K 線，並補上最新盤後報價。"""
    if not os.path.isdir(TW_STOCKER_DATA_DIR):
        return None
    candidates = [
        os.path.join(TW_STOCKER_DATA_DIR, f"{sym}.csv"),
        os.path.join(TW_STOCKER_DATA_DIR, f"{sym}.TW.csv"),
        os.path.join(TW_STOCKER_DATA_DIR, f"{sym}.TWO.csv"),
    ]
    fpath = next((p for p in candidates if os.path.exists(p)), None)
    if not fpath:
        return None
    bars = []
    try:
        with open(fpath, "r", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                dt = str(row.get("Date") or row.get("date") or "").strip()[:10].replace("-", "/")
                o = _safe_float(row.get("Open") or row.get("open"), None)
                h = _safe_float(row.get("High") or row.get("high"), None)
                l = _safe_float(row.get("Low") or row.get("low"), None)
                c = _safe_float(row.get("Close") or row.get("close"), None)
                v = _safe_float(row.get("Volume") or row.get("volume"), 0.0)
                ac = _safe_float(row.get("Adj Close") or row.get("adj_close") or row.get("Adj_Close"), c)
                if not dt or o is None or h is None or l is None or c is None or c <= 0:
                    continue
                ratio = (ac / c) if (ac is not None and c) else 1.0
                vol_lots = int(round(v / 1000.0)) if v > 50000 else int(round(v))
                bars.append({
                    "date": dt,
                    "open": round(o, 2),
                    "high": round(h, 2),
                    "low": round(l, 2),
                    "close": round(c, 2),
                    "ao": round(o * ratio, 2),
                    "ah": round(h * ratio, 2),
                    "al": round(l * ratio, 2),
                    "ac": round(ac if ac is not None else c, 2),
                    "volume": vol_lots,
                })
    except Exception:
        return None

    bars.sort(key=lambda b: b["date"])
    bars = bars[-750:]
    if len(bars) < 60:
        return None

    # 若證交所/櫃買最新報價日期比 CSV 新，直接補上最新一根 K 棒
    if quote and quote.get("date") and quote.get("close"):
        q_dt = str(quote["date"]).strip()
        if q_dt > bars[-1]["date"]:
            qo = float(quote.get("open") or quote["close"])
            qh = float(quote.get("high") or quote["close"])
            ql = float(quote.get("low") or quote["close"])
            qc = float(quote["close"])
            qv = int(quote.get("volume") or 0)
            bars.append({
                "date": q_dt,
                "open": round(qo, 2),
                "high": round(qh, 2),
                "low": round(ql, 2),
                "close": round(qc, 2),
                "ao": round(qo, 2),
                "ah": round(qh, 2),
                "al": round(ql, 2),
                "ac": round(qc, 2),
                "volume": qv,
            })
        elif q_dt == bars[-1]["date"]:
            # 確保最後一天成交量(張)與證交所/櫃買一致
            if quote.get("volume"):
                bars[-1]["volume"] = int(quote["volume"])

    nm = server.get_chinese_stock_name(sym, sym)
    return {
        "symbol": sym,
        "name": nm,
        "period": "day",
        "source": "tw_stocker + 證交所盤後",
        "bars": bars,
    }


def sync_shioaji_data() -> bool:
    """從 GitHub 同步 Sinotrade/shioaji-data（公開歷史財報與月營收），存於 data/shioaji-data（已列入 .gitignore）。"""
    os.makedirs(os.path.dirname(SHIOAJI_DIR), exist_ok=True)
    try:
        if os.path.isdir(os.path.join(SHIOAJI_DIR, ".git")):
            subprocess.run(
                ["git", "-C", SHIOAJI_DIR, "pull", "--ff-only"],
                check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=45,
            )
        else:
            subprocess.run(
                ["git", "clone", "--depth", "1", "https://github.com/Sinotrade/shioaji-data.git", SHIOAJI_DIR],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=90,
            )
        return os.path.isdir(SHIOAJI_FIN_DIR)
    except Exception as e:
        print(f"  Shioaji 公開財報庫同步失敗（將退回 OpenAPI / FinMind）: {e}")
        return os.path.isdir(SHIOAJI_FIN_DIR)


def _find_col(cols_dict: dict, keywords: list):
    for k, v in cols_dict.items():
        if isinstance(v, list) and any(kw in str(k) for kw in keywords):
            return v
    return None


def load_shioaji_fundamentals(sym: str):
    """從本機 data/shioaji-data/v1/tw/financials/json/<sym>.json 讀取完整歷史月營收與季/年財報。"""
    fpath = os.path.join(SHIOAJI_FIN_DIR, f"{sym}.json")
    if not os.path.exists(fpath):
        return None
    try:
        with open(fpath, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except Exception:
        return None

    # 1. 解析月營收 (list of dicts: period='2026-11', revenue_thousand_twd, mom_pct, yoy_pct)
    monthly = []
    rev_raw = raw.get("monthly_revenue")
    if isinstance(rev_raw, list):
        items = []
        for item in rev_raw:
            if not isinstance(item, dict):
                continue
            p = str(item.get("period") or "").strip().replace("/", "-")[:7]
            val = _safe_float(item.get("revenue_thousand_twd"), None)
            if len(p) == 7 and p[4] == "-" and val is not None:
                items.append({
                    "period": f"{p[:4]}/{p[5:7]}",
                    "rev": round(val / 1000.0),  # 千元 -> 百萬元
                    "mom": round(_safe_float(item.get("mom_pct"), 0.0), 1),
                    "yoy": round(_safe_float(item.get("yoy_pct"), 0.0), 1),
                })
        items.sort(key=lambda x: x["period"], reverse=True)
        monthly = items[:8]

    # 2. 解析季度與年度財報（statements.income_quarter / statements.income_ytd）
    quarterly = []
    yearly = []
    stmts = raw.get("statements")
    if isinstance(stmts, dict) and isinstance(stmts.get("periods"), list):
        periods = stmts["periods"]
        iq = stmts.get("income_quarter") or {}
        iy = stmts.get("income_ytd") or {}

        q_eps_col = _find_col(iq, ["基本每股盈餘", "每股盈餘", "EPS"])
        q_non_op_col = _find_col(iq, ["營業外收入及支出", "營業外損益"])
        q_pre_tax_col = _find_col(iq, ["稅前淨利", "繼續營業單位稅前"])

        y_eps_col = _find_col(iy, ["基本每股盈餘", "每股盈餘", "EPS"])
        y_non_op_col = _find_col(iy, ["營業外收入及支出", "營業外損益"])
        y_pre_tax_col = _find_col(iy, ["稅前淨利", "繼續營業單位稅前"])

        q_map = {}
        y_map = {}
        for idx, p in enumerate(periods):
            p_str = str(p).strip()
            if len(p_str) != 6 or "Q" not in p_str:
                continue
            yr_str, q_idx = p_str[:4], int(p_str[-1])

            q_eps = _safe_float(q_eps_col[idx], None) if q_eps_col and idx < len(q_eps_col) else None
            c_eps = _safe_float(y_eps_col[idx], None) if y_eps_col and idx < len(y_eps_col) else None
            if q_eps is None and c_eps is None:
                continue
            if q_eps is None:
                q_eps = c_eps
            if c_eps is None:
                c_eps = q_eps

            q_non_op = round(_safe_float(q_non_op_col[idx], 0.0) / 1000.0, 1) if q_non_op_col and idx < len(q_non_op_col) else 0.0
            q_pre_tax = round(_safe_float(q_pre_tax_col[idx], 0.0) / 1000.0, 1) if q_pre_tax_col and idx < len(q_pre_tax_col) else 0.0
            non_op_pct = round((q_non_op / abs(q_pre_tax)) * 100.0, 1) if q_pre_tax else 0.0

            q_map[p_str] = {
                "period": p_str,
                "eps": round(q_eps, 2),
                "cumEps": round(c_eps, 2),
                "nonOp": q_non_op,
                "nonOpPct": non_op_pct,
            }

            c_non_op = round(_safe_float(y_non_op_col[idx], 0.0) / 1000.0, 1) if y_non_op_col and idx < len(y_non_op_col) else q_non_op
            c_pre_tax = round(_safe_float(y_pre_tax_col[idx], 0.0) / 1000.0, 1) if y_pre_tax_col and idx < len(y_pre_tax_col) else q_pre_tax
            yr_pct = round((c_non_op / abs(c_pre_tax)) * 100.0, 1) if c_pre_tax else 0.0
            if yr_str not in y_map or q_idx >= y_map[yr_str]["_maxQ"]:
                y_map[yr_str] = {
                    "_maxQ": q_idx,
                    "period": yr_str,
                    "eps": round(c_eps, 2),
                    "nonOp": c_non_op,
                    "nonOpPct": yr_pct,
                }

        if q_map:
            latest_yr = int(max(k[:4] for k in q_map.keys()))
            target_yrs = {str(latest_yr), str(latest_yr - 1)}
            quarterly = [q_map[k] for k in sorted(q_map.keys(), reverse=True) if k[:4] in target_yrs]
        for yk in sorted(y_map.keys(), reverse=True)[:5]:
            yearly.append({k: v for k, v in y_map[yk].items() if k != "_maxQ"})

    if not monthly and not quarterly:
        return None
    return {
        "source": "Shioaji 公開財報",
        "quarterly": quarterly,
        "yearly": yearly,
        "monthly": monthly,
    }


def fetch_all_market_fundamentals(all_tw_quotes: list) -> dict:
    """整合 Shioaji 公開歷史財報庫與 TWSE/TPEx 最新一期 OpenAPI，產出全市場 ~1996 檔完整基本面。"""
    quote_map = {q["symbol"]: q for q in all_tw_quotes}
    fund_all = {}

    def ensure_entry(code, name="", market="上市"):
        if code not in fund_all:
            q = quote_map.get(code)
            sh = load_shioaji_fundamentals(code)
            fund_all[code] = {
                "symbol": code,
                "name": name or (q["name"] if q else code),
                "market": market,
                "quote": q,
                "quarterly": sh["quarterly"] if sh else [],
                "yearly": sh["yearly"] if sh else [],
                "monthly": sh["monthly"] if sh else [],
            }
        return fund_all[code]

    # 1. 上市 & 上櫃 最新月營收（若比 Shioaji 更新則補在最前面）
    rev_sources = [
        ("上市", "https://openapi.twse.com.tw/v1/opendata/t187ap05_L"),
        ("上櫃", "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap05_O"),
    ]
    for mkt, url in rev_sources:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=8) as r:
                rows = json.loads(r.read().decode("utf-8"))
                for row in rows:
                    code = str(row.get("公司代號", "")).strip()
                    if len(code) != 4 or not code.isdigit():
                        continue
                    ym = str(row.get("資料年月", "")).strip()
                    period = f"{int(ym[:3]) + 1911}/{ym[3:5]}" if len(ym) == 5 and ym.isdigit() else ym
                    rev_bw = round(_safe_float(row.get("營業收入-當月營收")) / 1000.0)
                    mom = round(_safe_float(row.get("營業收入-上月比較增減(%)")), 1)
                    yoy = round(_safe_float(row.get("營業收入-去年同月增減(%)")), 1)
                    ent = ensure_entry(code, str(row.get("公司名稱", "")).strip(), mkt)
                    new_m = {"period": period, "rev": rev_bw, "mom": mom, "yoy": yoy}
                    existing_periods = {m["period"] for m in ent["monthly"]}
                    if period and period not in existing_periods:
                        ent["monthly"] = ([new_m] + ent["monthly"])[:8]
                    elif not ent["monthly"]:
                        ent["monthly"] = [new_m]
        except Exception as e:
            print(f"  {mkt}月營收抓取失敗: {e}")

    # 2. 上市 & 上櫃 最新季綜合損益表（若比 Shioaji 更新則補在最前面）
    is_sources = [
        ("上市", "https://openapi.twse.com.tw/v1/opendata/t187ap06_L_ci", "公司代號", "公司名稱", "年度", "季別"),
        ("上櫃", "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap06_O_ci", "SecuritiesCompanyCode", "CompanyName", "Year", "Season"),
    ]
    for mkt, url, k_code, k_name, k_yr, k_q in is_sources:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=8) as r:
                rows = json.loads(r.read().decode("utf-8"))
                for row in rows:
                    code = str(row.get(k_code, "")).strip()
                    if len(code) != 4 or not code.isdigit():
                        continue
                    roc_y = int(_safe_float(row.get(k_yr), 0))
                    ad_y = roc_y + 1911 if roc_y < 1900 and roc_y > 0 else roc_y
                    q_num = str(row.get(k_q, "")).strip()
                    period = f"{ad_y}Q{q_num}" if ad_y and q_num else ""
                    cum_eps = round(_safe_float(row.get("基本每股盈餘（元）")), 2)
                    non_op = round(_safe_float(row.get("營業外收入及支出")) / 1000.0, 1)
                    pre_tax = round(_safe_float(row.get("稅前淨利（淨損）")) / 1000.0, 1)
                    non_op_pct = round((non_op / abs(pre_tax)) * 100.0, 1) if pre_tax else 0.0
                    ent = ensure_entry(code, str(row.get(k_name, "")).strip(), mkt)
                    if period and period not in {q["period"] for q in ent["quarterly"]}:
                        new_q = {
                            "period": period,
                            "eps": cum_eps,
                            "cumEps": cum_eps,
                            "nonOp": non_op,
                            "nonOpPct": non_op_pct,
                        }
                        ent["quarterly"] = ([new_q] + ent["quarterly"])[:8]
        except Exception as e:
            print(f"  {mkt}損益表抓取失敗: {e}")

    return fund_all


def main():
    quick_mode = "--quick" in sys.argv
    os.makedirs(STOCK_API_DIR, exist_ok=True)

    # 1. 複製靜態前端檔案並修正相對路徑（相容 GitHub Pages 子路徑）
    shutil.copy2(os.path.join(STATIC_DIR, "styles.css"), os.path.join(DOCS_DIR, "styles.css"))

    with open(os.path.join(STATIC_DIR, "app.js"), "r", encoding="utf-8") as f:
        js_code = f.read()
    js_code = js_code.replace("const IS_STATIC = false;", "const IS_STATIC = true;", 1)
    with open(os.path.join(DOCS_DIR, "app.js"), "w", encoding="utf-8") as f:
        f.write(js_code)

    with open(os.path.join(STATIC_DIR, "index.html"), "r", encoding="utf-8") as f:
        html = f.read()
    html = html.replace('href="/styles.css"', 'href="./styles.css"').replace('src="/app.js"', 'src="./app.js"')
    with open(os.path.join(DOCS_DIR, "index.html"), "w", encoding="utf-8") as f:
        f.write(html)

    # 2. 輸出預設清單、大盤籌碼與同步 Shioaji 公開歷史財報庫 / tw_stocker 歷史 K 線庫
    write_json(os.path.join(API_DIR, "watchlist.json"), {"watchlist": server.DEFAULT_WATCHLIST})
    print("[0/4] 同步 Sinotrade/shioaji-data 與 voidful/tw_stocker...")
    sync_shioaji_data()
    sync_tw_stocker()
    print("[1/4] 抓取大盤籌碼與維持率...")
    chips = server.fetch_tw_market_chips()
    write_json(os.path.join(API_DIR, "market-chips.json"), chips)

    # 3. 掃描各年份創高清單
    years_list = ["1"] if quick_mode else ["0.5", "1", "2", "3", "5"]
    hit_symbols = set()
    for yr in years_list:
        print(f"[2/4] 掃描創 {yr} 年新高...")
        res = server.scan_new_highs(years=float(yr))
        write_json(os.path.join(API_DIR, f"new-highs-{yr}.json"), res)
        for s in res.get("stocks", []):
            hit_symbols.add(s["symbol"])

    # 4. 輸出所有自選股、產業龍頭、總成交量 >= 500 張個股與創高股的個股 K 線與基本面 JSON
    all_tw_quotes = server.fetch_all_tw_daily_quotes()
    quote_map = {q["symbol"]: q for q in all_tw_quotes}
    by_vol = sorted(all_tw_quotes, key=lambda x: x.get("volume", 0), reverse=True)
    top_100_vol = [q["symbol"] for q in by_vol[:100]]
    by_val = sorted(
        all_tw_quotes, key=lambda x: x.get("volume", 0) * x.get("close", 0), reverse=True
    )
    top_100_val = [q["symbol"] for q in by_val[:100]]
    active_500_syms = [q["symbol"] for q in all_tw_quotes if (q.get("volume") or 0) >= 500]

    base_syms = (
        [w["symbol"] for w in server.DEFAULT_WATCHLIST]
        + EXTRA_STATIC_SYMBOLS
        + server.SCAN_POOL
        + top_100_vol
        + top_100_val
        + active_500_syms
    )
    all_syms = list(dict.fromkeys(base_syms + sorted(hit_symbols)))
    print(f"[3/4] 匯出 {len(all_syms)} 檔個股靜態資料（含成交量 >= 500 張 {len(active_500_syms)} 檔）...")

    stock_index = {}
    today_str = datetime.now().strftime("%Y-%m-%d")
    expected_date = server.get_expected_tw_date(14, 0)
    local_cache = server.load_cache()

    def get_existing_real_fund(sym: str):
        cached = local_cache.get(sym)
        if cached:
            f = cached.get("fundamentals") or {}
            if f.get("source") == "FinMind 真實財報" and (f.get("quarterly") or f.get("monthly")):
                return f
        existing_path = os.path.join(STOCK_API_DIR, f"{sym}.json")
        if os.path.exists(existing_path):
            try:
                with open(existing_path, "r", encoding="utf-8") as ef:
                    ed = json.load(ef)
                f = ed.get("fundamentals") or {}
                if f.get("source") == "FinMind 真實財報" and (f.get("quarterly") or f.get("monthly")):
                    return f
            except Exception:
                pass
        return None

    # 階段 A：先從快取或 tw_stocker 本地 CSV 讀取 K 線，缺失者再併發抓 Yahoo
    daily_map = {}

    def fetch_daily_one(sym: str):
        cached = local_cache.get(sym)
        if cached:
            bars = (cached.get("daily") or {}).get("bars", [])
            if len(bars) >= 300 and (server.is_us_symbol(sym) or bars[-1]["date"] >= expected_date):
                return sym, cached.get("daily")
        if sym != "^TWII" and not server.is_us_symbol(sym):
            stocker_daily = load_tw_stocker_daily(sym, quote_map.get(sym))
            if stocker_daily and stocker_daily["bars"][-1]["date"] >= expected_date:
                return sym, stocker_daily
        daily = server.fetch_yahoo_daily(sym) or load_tw_stocker_daily(sym, quote_map.get(sym)) or server.generate_synthetic_daily(sym)
        return sym, daily

    with ThreadPoolExecutor(max_workers=8) as ex:
        futures = [ex.submit(fetch_daily_one, sym) for sym in all_syms]
        for fut in as_completed(futures):
            try:
                sym, daily = fut.result()
                daily_map[sym] = daily
            except Exception as e:
                print(f"  K線跳過: {e}")

    # 階段 B：低併發抓取尚未快取的 FinMind 歷史基本面，避免撞到每小時限流
    need_finmind = []
    fund_map = {}
    for sym in all_syms:
        if sym == "^TWII" or server.is_us_symbol(sym):
            fund_map[sym] = {
                "source": "加權指數" if sym == "^TWII" else "美股暫無台股財報",
                "quarterly": [],
                "yearly": [],
                "monthly": [],
            }
            continue
        existing_real = get_existing_real_fund(sym)
        if existing_real:
            fund_map[sym] = existing_real
        else:
            sh_fund = load_shioaji_fundamentals(sym)
            if sh_fund and (sh_fund.get("quarterly") or sh_fund.get("monthly")):
                fund_map[sym] = sh_fund
            else:
                need_finmind.append(sym)

    print(f"  已有真實財報快取 {len(fund_map)} 檔，待向 FinMind 抓取 {len(need_finmind)} 檔...")

    def fetch_fund_one(sym: str):
        time.sleep(0.15)
        return sym, server.fetch_finmind_fundamentals(sym)

    real_count = sum(1 for f in fund_map.values() if f.get("source") == "FinMind 真實財報")
    if need_finmind:
        with ThreadPoolExecutor(max_workers=2) as ex:
            futures = [ex.submit(fetch_fund_one, sym) for sym in need_finmind]
            for idx, fut in enumerate(as_completed(futures), 1):
                try:
                    sym, fund = fut.result()
                    if fund is not None and (fund.get("quarterly") or fund.get("monthly")):
                        fund_map[sym] = fund
                        real_count += 1
                    else:
                        fund_map[sym] = (
                            {"source": "範例財報資料", **server.BUILTIN_FUNDAMENTALS[sym]}
                            if sym in server.BUILTIN_FUNDAMENTALS
                            else server.generate_synthetic_fundamentals(sym)
                        )
                    if idx % 50 == 0:
                        print(f"  FinMind 進度 {idx}/{len(need_finmind)}（累計真實財報 {real_count} 檔）")
                except Exception as e:
                    print(f"  財報跳過: {e}")

    for sym in all_syms:
        daily = daily_map.get(sym)
        if not daily:
            continue
        fund = fund_map.get(sym) or server.generate_synthetic_fundamentals(sym)
        bars = (daily or {}).get("bars", [])
        latest_dt = bars[-1]["date"] if bars else ""
        bundle = {
            "symbol": sym,
            "updatedDate": today_str,
            "updatedAt": datetime.now().strftime("%Y/%m/%d %H:%M"),
            "expectedDate": expected_date,
            "latestDate": latest_dt,
            "isStale": (not server.is_us_symbol(sym)) and bool(latest_dt) and (latest_dt < expected_date),
            "daily": daily,
            "fundamentals": fund,
        }
        write_json(os.path.join(STOCK_API_DIR, f"{sym}.json"), bundle)
        local_cache[sym] = bundle
        nm = (daily or {}).get("name") or server.get_chinese_stock_name(sym, sym)
        stock_index[sym] = nm

    server.save_cache(local_cache)
    print(f"  個股打包完成：共 {len(stock_index)} 檔（其中 FinMind 真實財報 {real_count} 檔）")

    # 5. 匯出全市場 ~1968 檔上市櫃基本面總表 (docs/api/fund_all.json)
    print("[4/5] 匯出全市場上市櫃基本面總表 (fund_all.json)...")
    fund_all = fetch_all_market_fundamentals(all_tw_quotes)
    write_json(os.path.join(API_DIR, "fund_all.json"), fund_all)

    # 將全市場股票代碼皆加入 index.json，讓靜態版可搜尋任一檔上市櫃股票基本面
    for sym, ent in fund_all.items():
        if sym not in stock_index:
            stock_index[sym] = ent.get("name") or sym

    write_json(
        os.path.join(API_DIR, "index.json"),
        {
            "generatedAt": datetime.now().strftime("%Y/%m/%d %H:%M"),
            "symbols": stock_index,
        },
    )
    print(f"[5/5] 靜態網頁產出完成：{DOCS_DIR}（含 K線 {len(all_syms)} 檔 + 全市場基本面 {len(fund_all)} 檔）")


if __name__ == "__main__":
    main()
