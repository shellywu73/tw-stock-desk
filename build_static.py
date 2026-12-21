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

    # 4. 輸出所有自選股、熱門股與創高股的個股 K 線與基本面 JSON
    base_syms = [w["symbol"] for w in server.DEFAULT_WATCHLIST] + EXTRA_STATIC_SYMBOLS
    all_syms = list(dict.fromkeys(base_syms + sorted(hit_symbols)))
    print(f"[3/4] 匯出 {len(all_syms)} 檔個股靜態資料...")

    stock_index = {}
    for sym in all_syms:
        try:
            bundle = server.get_stock_bundle(sym, force_refresh=False)
            write_json(os.path.join(STOCK_API_DIR, f"{sym}.json"), bundle)
            nm = (bundle.get("daily") or {}).get("name") or server.get_chinese_stock_name(sym, sym)
            stock_index[sym] = nm
        except Exception as e:
            print(f"  跳過 {sym}: {e}")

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
