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

    write_json(
        os.path.join(API_DIR, "index.json"),
        {
            "generatedAt": datetime.now().strftime("%Y/%m/%d %H:%M"),
            "symbols": stock_index,
        },
    )
    print(f"[4/4] 靜態網頁產出完成：{DOCS_DIR}")


if __name__ == "__main__":
    main()
