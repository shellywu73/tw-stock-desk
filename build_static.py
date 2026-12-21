#!/usr/bin/env python3
"""
GitHub Pages 靜態網頁打包腳本
執行後會將前端網頁與最新盤後數據（K線、基本面、大盤籌碼、創 X 年新高）輸出至 docs/ 目錄，
不影響本機 server.py 與 static/ 之運作。
"""

import json
import os
import shutil
import sys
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

EXTRA_STATIC_SYMBOLS = [
    "^TWII", "2382", "2308", "2303", "2603", "6245", "6214",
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


def fetch_all_market_fundamentals(all_tw_quotes: list) -> dict:
    """用 4 個 TWSE/TPEx OpenAPI 一次抓齊全市場 ~1968 檔上市櫃最新季 EPS 與月營收（免逐檔打 FinMind）。"""
    quote_map = {q["symbol"]: q for q in all_tw_quotes}
    fund_all = {}

    def ensure_entry(code, name="", market="上市"):
        if code not in fund_all:
            q = quote_map.get(code)
            fund_all[code] = {
                "symbol": code,
                "name": name or (q["name"] if q else code),
                "market": market,
                "quote": q,
                "quarterly": [],
                "monthly": [],
            }
        return fund_all[code]

    # 1. 上市 & 上櫃 月營收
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
                    ym = str(row.get("資料年月", "")).strip()  # e.g. "11511"
                    period = f"{int(ym[:3]) + 1911}/{ym[3:5]}" if len(ym) == 5 and ym.isdigit() else ym
                    rev_bw = round(_safe_float(row.get("營業收入-當月營收")) / 1000.0)
                    mom = round(_safe_float(row.get("營業收入-上月比較增減(%)")), 1)
                    yoy = round(_safe_float(row.get("營業收入-去年同月增減(%)")), 1)
                    ent = ensure_entry(code, str(row.get("公司名稱", "")).strip(), mkt)
                    ent["monthly"] = [{"period": period, "rev": rev_bw, "mom": mom, "yoy": yoy}]
        except Exception as e:
            print(f"  {mkt}月營收抓取失敗: {e}")

    # 2. 上市 & 上櫃 最新季綜合損益表（累計 EPS、業外收支、稅前淨利）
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
                    if period:
                        ent["quarterly"] = [{
                            "period": period,
                            "eps": cum_eps,
                            "cumEps": cum_eps,
                            "nonOp": non_op,
                            "nonOpPct": non_op_pct,
                        }]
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

    # 2. 輸出預設清單與大盤籌碼
    write_json(os.path.join(API_DIR, "watchlist.json"), {"watchlist": server.DEFAULT_WATCHLIST})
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

    # 4. 輸出所有自選股、台灣前50/前100大活躍股與創高股的個股 K 線與基本面 JSON
    all_tw_quotes = server.fetch_all_tw_daily_quotes()
    all_tw_quotes.sort(key=lambda x: x.get("volume", 0), reverse=True)
    top_100_syms = [q["symbol"] for q in all_tw_quotes[:100]]

    base_syms = (
        [w["symbol"] for w in server.DEFAULT_WATCHLIST]
        + EXTRA_STATIC_SYMBOLS
        + server.SCAN_POOL
        + top_100_syms
    )
    all_syms = list(dict.fromkeys(base_syms + sorted(hit_symbols)))
    print(f"[3/4] 匯出 {len(all_syms)} 檔個股靜態資料...")

    stock_index = {}
    today_str = datetime.now().strftime("%Y-%m-%d")
    expected_date = server.get_expected_tw_date(14, 0)
    local_cache = server.load_cache()

    def build_one(sym: str):
        cached = local_cache.get(sym)
        if cached and cached.get("updatedDate") == today_str:
            bars = (cached.get("daily") or {}).get("bars", [])
            if len(bars) >= 300 and (server.is_us_symbol(sym) or bars[-1]["date"] >= expected_date):
                return sym, cached

        daily = server.fetch_yahoo_daily(sym) or server.generate_synthetic_daily(sym)
        if sym == "^TWII" or server.is_us_symbol(sym):
            fund = {
                "source": "加權指數" if sym == "^TWII" else "美股暫無台股財報",
                "quarterly": [],
                "yearly": [],
                "monthly": [],
            }
        else:
            fund = server.fetch_finmind_fundamentals(sym)
            if fund is None:
                fund = (
                    {"source": "範例財報資料", **server.BUILTIN_FUNDAMENTALS[sym]}
                    if sym in server.BUILTIN_FUNDAMENTALS
                    else server.generate_synthetic_fundamentals(sym)
                )
        bars = (daily or {}).get("bars", [])
        latest_dt = bars[-1]["date"] if bars else ""
        return sym, {
            "symbol": sym,
            "updatedDate": today_str,
            "updatedAt": datetime.now().strftime("%Y/%m/%d %H:%M"),
            "expectedDate": expected_date,
            "latestDate": latest_dt,
            "isStale": (not server.is_us_symbol(sym)) and bool(latest_dt) and (latest_dt < expected_date),
            "daily": daily,
            "fundamentals": fund,
        }

    with ThreadPoolExecutor(max_workers=10) as ex:
        futures = [ex.submit(build_one, sym) for sym in all_syms]
        for fut in as_completed(futures):
            try:
                sym, bundle = fut.result()
                write_json(os.path.join(STOCK_API_DIR, f"{sym}.json"), bundle)
                nm = (bundle.get("daily") or {}).get("name") or server.get_chinese_stock_name(sym, sym)
                stock_index[sym] = nm
            except Exception as e:
                print(f"  跳過: {e}")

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
