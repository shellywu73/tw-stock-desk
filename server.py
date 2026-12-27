#!/usr/bin/env python3
"""
台股日K線與基本面盤後分析系統後端伺服器
支援：
1. 盤後更新（Yahoo Finance / TWSE 日K線 + FinMind 月營收與季/年 EPS）
2. 本地快取（data/cache.json）與離線範例備援（含 2850 新產、2330 台積電等）
"""

import http.server
import json
import math
import os
import random
import socketserver
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta

PORT = int(os.environ.get("PORT", 8766))
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")
DATA_DIR = os.path.join(BASE_DIR, "data")
CACHE_FILE = os.path.join(DATA_DIR, "cache.json")
NAMES_FILE = os.path.join(DATA_DIR, "stock_names.json")
CHIPS_HISTORY_FILE = os.path.join(DATA_DIR, "market_chips_history.json")
HIGHS_CACHE_FILE = os.path.join(DATA_DIR, "highs_cache.json")
EPS_CACHE_FILE = os.path.join(DATA_DIR, "eps_cache.json")
STOCK_NAMES_CACHE = {}
ALL_QUOTES_MEM = {"ts": 0, "map": {}}


TW_HOLIDAYS_CACHE = {"date": "", "dates": set()}


def get_tw_holidays() -> set:
    """取得台灣證交所休市日清單（每日快取一次，含常見固定國定假日保底）。"""
    today_str = datetime.now().strftime("%Y-%m-%d")
    if TW_HOLIDAYS_CACHE["date"] == today_str and TW_HOLIDAYS_CACHE["dates"]:
        return TW_HOLIDAYS_CACHE["dates"]

    yr = datetime.now().year
    holidays = {
        f"{yr}/01/01", f"{yr}/02/28", f"{yr}/04/04", f"{yr}/05/01", f"{yr}/10/10", f"{yr}/12/25",
    }
    hol_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "tw_holidays.json")
    if os.path.exists(hol_file):
        try:
            with open(hol_file, "r", encoding="utf-8") as f:
                saved = json.load(f)
            if saved.get("date") == today_str and saved.get("dates"):
                holidays.update(saved["dates"])
                TW_HOLIDAYS_CACHE["date"] = today_str
                TW_HOLIDAYS_CACHE["dates"] = holidays
                return holidays
        except Exception:
            pass

    try:
        req = urllib.request.Request(
            "https://openapi.twse.com.tw/v1/holidaySchedule/holidaySchedule",
            headers={"User-Agent": "Mozilla/5.0"},
        )
        with urllib.request.urlopen(req, timeout=6) as resp:
            rows = json.loads(resp.read().decode("utf-8"))
            for r in rows:
                raw_dt = str(r.get("Date", "")).strip()  # e.g. "1150101" or "20260101"
                if len(raw_dt) == 7 and raw_dt.isdigit():
                    holidays.add(f"{int(raw_dt[:3]) + 1911}/{raw_dt[3:5]}/{raw_dt[5:7]}")
                elif len(raw_dt) == 8 and raw_dt.isdigit():
                    holidays.add(f"{raw_dt[:4]}/{raw_dt[4:6]}/{raw_dt[6:8]}")
        os.makedirs(os.path.dirname(hol_file), exist_ok=True)
        with open(hol_file, "w", encoding="utf-8") as f:
            json.dump({"date": today_str, "dates": sorted(holidays)}, f, ensure_ascii=False)
    except Exception:
        pass

    TW_HOLIDAYS_CACHE["date"] = today_str
    TW_HOLIDAYS_CACHE["dates"] = holidays
    return holidays


def get_expected_tw_date(cutoff_hour: int = 14, cutoff_minute: int = 0) -> str:
    """計算台灣股市應已更新的最新交易日（自動排除週末與證交所國定假日）。"""
    now = datetime.now()
    holidays = get_tw_holidays()
    past_cutoff = (now.hour > cutoff_hour) or (now.hour == cutoff_hour and now.minute >= cutoff_minute)
    target = now if (now.weekday() < 5 and past_cutoff and now.strftime("%Y/%m/%d") not in holidays) else (now - timedelta(days=1))
    for _ in range(15):
        if target.weekday() < 5 and target.strftime("%Y/%m/%d") not in holidays:
            break
        target -= timedelta(days=1)
    return target.strftime("%Y/%m/%d")

DEFAULT_WATCHLIST = [
    {"symbol": "2850", "name": "新產", "market": "上市"},
    {"symbol": "2330", "name": "台積電", "market": "上市"},
    {"symbol": "2317", "name": "鴻海", "market": "上市"},
    {"symbol": "2454", "name": "聯發科", "market": "上市"},
    {"symbol": "2881", "name": "富邦金", "market": "上市"},
    {"symbol": "0050", "name": "元大台灣50", "market": "ETF"},
]

# 內建基本面範例資料（作為離線或 API 限流時的備援，格式對齊公開資訊觀測站）
BUILTIN_FUNDAMENTALS = {
    "2850": {
        "quarterly": [
            {"period": "2026Q3", "eps": 9.50, "cumEps": 18.01, "nonOp": 2230.0, "nonOpPct": 78.2},
            {"period": "2026Q2", "eps": 4.52, "cumEps": 8.51, "nonOp": -0.6, "nonOpPct": -0.1},
            {"period": "2026Q1", "eps": 3.99, "cumEps": 3.99, "nonOp": 0.9, "nonOpPct": 0.1},
            {"period": "2025Q4", "eps": 5.14, "cumEps": 12.28, "nonOp": 19.2, "nonOpPct": 1.2},
            {"period": "2025Q3", "eps": 2.49, "cumEps": 7.14, "nonOp": 2.6, "nonOpPct": 0.3},
            {"period": "2025Q2", "eps": 2.35, "cumEps": 4.65, "nonOp": 1.8, "nonOpPct": 0.2},
            {"period": "2025Q1", "eps": 2.30, "cumEps": 2.30, "nonOp": 1.4, "nonOpPct": 0.2},
        ],
        "yearly": [
            {"period": "2025", "eps": 12.28, "nonOp": 25.0, "nonOpPct": 0.7},
            {"period": "2024", "eps": 10.47, "nonOp": 5.9, "nonOpPct": 0.2},
            {"period": "2023", "eps": 9.22, "nonOp": 8.0, "nonOpPct": 0.3},
            {"period": "2022", "eps": 6.34, "nonOp": 13.2, "nonOpPct": 0.7},
            {"period": "2021", "eps": 7.13, "nonOp": -9.8, "nonOpPct": -0.5},
        ],
        "monthly": [
            {"period": "2026/11", "rev": 2336, "mom": -3.7, "yoy": -0.1},
            {"period": "2026/10", "rev": 2425, "mom": 10.5, "yoy": 5.1},
            {"period": "2026/09", "rev": 2195, "mom": -18.5, "yoy": -5.3},
            {"period": "2026/08", "rev": 2693, "mom": 11.0, "yoy": 4.7},
            {"period": "2026/07", "rev": 2425, "mom": -2.7, "yoy": -9.4},
            {"period": "2026/06", "rev": 2492, "mom": -2.6, "yoy": 3.3},
        ],
    },
    "2330": {
        "quarterly": [
            {"period": "2026Q3", "eps": 13.85, "cumEps": 37.19, "nonOp": 18420.0, "nonOpPct": 5.1},
            {"period": "2026Q2", "eps": 12.10, "cumEps": 23.34, "nonOp": 15200.0, "nonOpPct": 4.8},
            {"period": "2026Q1", "eps": 11.24, "cumEps": 11.24, "nonOp": 13800.0, "nonOpPct": 4.7},
            {"period": "2025Q4", "eps": 14.45, "cumEps": 55.34, "nonOp": 16900.0, "nonOpPct": 4.5},
            {"period": "2025Q3", "eps": 12.54, "cumEps": 40.89, "nonOp": 14120.0, "nonOpPct": 4.3},
            {"period": "2025Q2", "eps": 14.20, "cumEps": 28.35, "nonOp": 11200.0, "nonOpPct": 3.9},
            {"period": "2025Q1", "eps": 14.15, "cumEps": 14.15, "nonOp": 9880.0, "nonOpPct": 3.5},
        ],
        "yearly": [
            {"period": "2025", "eps": 45.25, "nonOp": 58400.0, "nonOpPct": 4.9},
            {"period": "2024", "eps": 45.10, "nonOp": 52100.0, "nonOpPct": 4.4},
            {"period": "2023", "eps": 32.34, "nonOp": 41200.0, "nonOpPct": 4.9},
            {"period": "2022", "eps": 39.20, "nonOp": 22800.0, "nonOpPct": 2.2},
            {"period": "2021", "eps": 23.01, "nonOp": 13400.0, "nonOpPct": 2.2},
        ],
        "monthly": [
            {"period": "2026/11", "rev": 286400, "mom": -8.2, "yoy": 34.1},
            {"period": "2026/10", "rev": 312000, "mom": 14.8, "yoy": 29.2},
            {"period": "2026/09", "rev": 271800, "mom": 3.9, "yoy": 39.6},
            {"period": "2026/08", "rev": 261500, "mom": -2.4, "yoy": 33.0},
            {"period": "2026/07", "rev": 267900, "mom": 18.5, "yoy": 44.7},
            {"period": "2026/06", "rev": 226100, "mom": -9.5, "yoy": 32.9},
        ],
    },
}


def load_cache() -> dict:
    if not os.path.exists(CACHE_FILE):
        return {}
    try:
        with open(CACHE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_cache(cache: dict):
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False, indent=2)


US_STOCK_NAMES = {
    "NVDA": "輝達 NVDA",
    "AAPL": "蘋果 AAPL",
    "TSLA": "特斯拉 TSLA",
    "MSFT": "微軟 MSFT",
    "GOOGL": "Google GOOGL",
    "GOOG": "Google GOOG",
    "AMZN": "亞馬遜 AMZN",
    "META": "Meta META",
    "AMD": "超微 AMD",
    "INTC": "英特爾 INTC",
    "AVGO": "博通 AVGO",
    "TSM": "台積電ADR TSM",
    "QQQ": "納指100 QQQ",
    "SPY": "標普500 SPY",
    "SOXX": "費半ETF SOXX",
    "SMH": "半導體ETF SMH",
}


def is_us_symbol(symbol: str) -> bool:
    sym = symbol.strip().upper()
    return bool(sym) and sym[0].isalpha()


def get_chinese_stock_name(symbol: str, fallback_name: str = "") -> str:
    """查詢台股中文名稱或美股常用名稱。"""
    if symbol == "^TWII":
        return "加權指數"
    if is_us_symbol(symbol):
        return US_STOCK_NAMES.get(symbol.upper(), fallback_name or symbol.upper())
    global STOCK_NAMES_CACHE
    if not STOCK_NAMES_CACHE:
        if os.path.exists(NAMES_FILE):
            try:
                with open(NAMES_FILE, "r", encoding="utf-8") as f:
                    STOCK_NAMES_CACHE = json.load(f)
            except Exception:
                STOCK_NAMES_CACHE = {}

    if symbol in STOCK_NAMES_CACHE:
        return STOCK_NAMES_CACHE[symbol]

    # 向 FinMind TaiwanStockInfo 抓取完整台股中文名稱對照表
    try:
        url = "https://api.finmindtrade.com/api/v4/data?dataset=TaiwanStockInfo"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            res = json.loads(resp.read().decode("utf-8"))
            rows = res.get("data", [])
            if rows:
                names = {}
                for r in rows:
                    sid = str(r.get("stock_id", "")).strip()
                    sname = str(r.get("stock_name", "")).strip()
                    if sid and sname:
                        names[sid] = sname
                if names:
                    STOCK_NAMES_CACHE = names
                    os.makedirs(DATA_DIR, exist_ok=True)
                    with open(NAMES_FILE, "w", encoding="utf-8") as f:
                        json.dump(names, f, ensure_ascii=False)
                    if symbol in STOCK_NAMES_CACHE:
                        return STOCK_NAMES_CACHE[symbol]
    except Exception:
        pass

    return fallback_name or symbol


def resolve_tw_name_to_symbol(query: str) -> str:
    """依中文名稱（精確或關鍵字）反查台股代號，查不到回傳空字串。"""
    q = query.strip()
    if not q:
        return ""
    if not STOCK_NAMES_CACHE:
        get_chinese_stock_name("2330", "台積電")
    # 1. 優先精確比對（4碼普通股優先）
    exact_matches = [sid for sid, nm in STOCK_NAMES_CACHE.items() if nm == q]
    if exact_matches:
        exact_matches.sort(key=lambda s: (0 if (len(s) == 4 and s.isdigit()) else 1, len(s), s))
        return exact_matches[0]
    # 2. 次之部分包含比對（開頭符合 > 一般包含，4碼普通股優先）
    partial_matches = [sid for sid, nm in STOCK_NAMES_CACHE.items() if q in nm]
    if partial_matches:
        partial_matches.sort(
            key=lambda s: (
                0 if STOCK_NAMES_CACHE[s].startswith(q) else 1,
                0 if (len(s) == 4 and s.isdigit()) else 1,
                len(STOCK_NAMES_CACHE[s]),
                s,
            )
        )
        return partial_matches[0]
    return ""


def validate_tw_stock(symbol: str) -> dict:
    """驗證台股或美股代碼是否存在（支援輸入中文股名反查；台股 4~6 碼查詢 .TW/.TWO；美股英文代碼直接查詢 Yahoo）。"""
    raw_q = symbol.strip()
    sym = raw_q.upper()
    if any("\u4e00" <= ch <= "\u9fff" for ch in raw_q):
        resolved = resolve_tw_name_to_symbol(raw_q)
        if not resolved:
            return {"valid": False, "symbol": raw_q, "error": f"查無「{raw_q}」對應的台股代號"}
        sym = resolved

    if is_us_symbol(sym):
        if len(sym) > 8 or not all(ch.isalnum() or ch in ".-" for ch in sym):
            return {"valid": False, "symbol": sym, "error": f"美股代碼格式不正確（如 NVDA、AAPL、TSLA）"}
        suffixes = ("",)
    else:
        if not sym or len(sym) < 4 or len(sym) > 6 or not sym[0].isdigit() or not sym.isalnum():
            return {"valid": False, "symbol": sym, "error": f"代碼格式不正確（請輸入台股 4~6 碼或美股如 NVDA）"}
        suffixes = (".TW", ".TWO")

    for suffix in suffixes:
        yf_sym = f"{sym}{suffix}"
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(yf_sym)}?interval=1d&range=5d"
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"},
        )
        try:
            with urllib.request.urlopen(req, timeout=4) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                result = data.get("chart", {}).get("result", [])
                if result:
                    meta = result[0].get("meta", {})
                    ts = result[0].get("timestamp", [])
                    if ts:
                        raw_name = meta.get("shortName") or meta.get("longName") or sym
                        yahoo_clean = raw_name.replace(".TW", "").replace(".TWO", "").strip()
                        zh_name = get_chinese_stock_name(sym, yahoo_clean)
                        return {"valid": True, "symbol": sym, "name": zh_name}
        except urllib.error.HTTPError:
            continue
        except Exception:
            continue

    return {"valid": False, "symbol": sym, "error": f"查無此股票代碼「{sym}」，請確認後再試"}


def fetch_twse_taiex_current_month():
    """向台灣證交所抓取本月加權指數開高低收，補齊 Yahoo ^TWII 可能延遲的當日 K 棒。"""
    url = "https://www.twse.com.tw/rwd/zh/TAIEX/MI_5MINS_HIST?response=json"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            if data.get("stat") != "OK":
                return []
            bars = []
            for row in data.get("data", []):
                parts = str(row[0]).strip().split("/")
                if len(parts) != 3:
                    continue
                ad_y = int(parts[0]) + 1911
                dt_str = f"{ad_y}/{int(parts[1]):02d}/{int(parts[2]):02d}"
                try:
                    o = round(float(str(row[1]).replace(",", "")), 2)
                    h = round(float(str(row[2]).replace(",", "")), 2)
                    l = round(float(str(row[3]).replace(",", "")), 2)
                    c = round(float(str(row[4]).replace(",", "")), 2)
                    bars.append({
                        "date": dt_str,
                        "open": o,
                        "high": h,
                        "low": l,
                        "close": c,
                        "ao": o,
                        "ah": h,
                        "al": l,
                        "ac": c,
                        "volume": 0,
                    })
                except Exception:
                    continue
            return bars
    except Exception:
        return []


def fetch_twse_current_month(symbol: str):
    """向台灣證交所抓取本月日成交資訊，補齊 Yahoo 可能尚未更新的當日盤後 K 棒。"""
    today_ym = datetime.now().strftime("%Y%m01")
    url = f"https://www.twse.com.tw/exchangeReport/STOCK_DAY?response=json&date={today_ym}&stockNo={urllib.parse.quote(symbol)}"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=4) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            if data.get("stat") != "OK":
                return []
            bars = []
            for row in data.get("data", []):
                # row[0] 格式為民國年 "115/12/21"
                parts = row[0].strip().split("/")
                if len(parts) != 3:
                    continue
                roc_y, m, d = int(parts[0]), int(parts[1]), int(parts[2])
                ad_y = roc_y + 1911
                dt_str = f"{ad_y}/{m:02d}/{d:02d}"
                try:
                    o = float(row[3].replace(",", ""))
                    h = float(row[4].replace(",", ""))
                    l = float(row[5].replace(",", ""))
                    c = float(row[6].replace(",", ""))
                    vol_shares = int(row[1].replace(",", ""))
                    bars.append(
                        {
                            "date": dt_str,
                            "open": o,
                            "high": h,
                            "low": l,
                            "close": c,
                            "volume": max(1, vol_shares // 1000),
                        }
                    )
                except Exception:
                    continue
            return bars
    except Exception:
        return []


def fetch_yahoo_daily(symbol: str, months: int = 36, preferred_suffix: str = None):
    """向 Yahoo Finance 抓取台股、美股或加權指數盤後日K。"""
    range_str = "5y" if months > 12 else "1y"
    if symbol == "^TWII" or is_us_symbol(symbol):
        suffixes = ("",)
    elif preferred_suffix:
        suffixes = (preferred_suffix,)
    else:
        suffixes = (".TW", ".TWO")
    for suffix in suffixes:
        yf_sym = f"{symbol}{suffix}"
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(yf_sym)}?interval=1d&range={range_str}"
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"},
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                result = data.get("chart", {}).get("result", [])
                if not result:
                    continue
                item = result[0]
                meta = item.get("meta", {})
                timestamps = item.get("timestamp", [])
                quote = item.get("indicators", {}).get("quote", [{}])[0]
                opens = quote.get("open", [])
                highs = quote.get("high", [])
                lows = quote.get("low", [])
                closes = quote.get("close", [])
                volumes = quote.get("volume", [])
                adj_list = item.get("indicators", {}).get("adjclose", [{}])
                adj_closes = adj_list[0].get("adjclose", []) if adj_list else []

                bar_map = {}
                for i, ts in enumerate(timestamps):
                    o, h, l, c = opens[i], highs[i], lows[i], closes[i]
                    v = volumes[i] if i < len(volumes) else 0
                    ac_raw = adj_closes[i] if i < len(adj_closes) else None
                    if None in (o, h, l, c):
                        continue
                    c_f = float(c)
                    ratio = (float(ac_raw) / c_f) if (ac_raw is not None and c_f > 0) else 1.0
                    dt_str = datetime.fromtimestamp(int(ts)).strftime("%Y/%m/%d")
                    bar_map[dt_str] = {
                        "date": dt_str,
                        "open": round(float(o), 2),
                        "high": round(float(h), 2),
                        "low": round(float(l), 2),
                        "close": round(c_f, 2),
                        "ao": round(float(o) * ratio, 2),
                        "ah": round(float(h) * ratio, 2),
                        "al": round(float(l) * ratio, 2),
                        "ac": round(c_f * ratio, 2),
                        "volume": int((v or 0) // 1000),
                    }
                # 若為加權指數，合併證交所本月加權指數開高低收
                if symbol == "^TWII":
                    for tb in fetch_twse_taiex_current_month():
                        if tb["date"] in bar_map and bar_map[tb["date"]].get("volume"):
                            tb["volume"] = bar_map[tb["date"]]["volume"]
                        bar_map[tb["date"]] = tb
                # 若為上市股，合併證交所本月資料以確保有今天最新盤後 K 棒
                if suffix == ".TW":
                    for tb in fetch_twse_current_month(symbol):
                        tb.setdefault("ao", tb["open"])
                        tb.setdefault("ah", tb["high"])
                        tb.setdefault("al", tb["low"])
                        tb.setdefault("ac", tb["close"])
                        bar_map[tb["date"]] = tb
                # 再檢查 TWSE / TPEx 全市場當日最新報價（補齊 Yahoo 延遲的 .TWO 上櫃股如 6245）
                if symbol != "^TWII" and not is_us_symbol(symbol):
                    q_today = get_cached_tw_quote(symbol)
                    if q_today and q_today.get("date") and q_today["date"] not in bar_map:
                        o_v = q_today.get("open") or q_today["close"]
                        l_v = q_today.get("low") or q_today["close"]
                        bar_map[q_today["date"]] = {
                            "date": q_today["date"],
                            "open": o_v,
                            "high": q_today["high"],
                            "low": l_v,
                            "close": q_today["close"],
                            "ao": o_v,
                            "ah": q_today["high"],
                            "al": l_v,
                            "ac": q_today["close"],
                            "volume": q_today["volume"],
                        }
                bars = [bar_map[k] for k in sorted(bar_map.keys())]
                if bars:
                    yahoo_clean = (meta.get("shortName") or symbol).replace(".TW", "").replace(".TWO", "").strip()
                    return {
                        "source": "Yahoo/證交所 盤後",
                        "name": get_chinese_stock_name(symbol, yahoo_clean),
                        "bars": bars,
                    }
        except Exception:
            continue
    return None


def fetch_finmind_fundamentals(symbol: str):
    """從 FinMind 開放 API 抓取真實月營收與季/年 EPS 及業外收支（若失敗則回傳 None）。"""
    start_date = (datetime.now() - timedelta(days=1800)).strftime("%Y-%m-%d")
    monthly = []
    try:
        rev_url = (
            f"https://api.finmindtrade.com/api/v4/data"
            f"?dataset=TaiwanStockMonthRevenue&data_id={urllib.parse.quote(symbol)}&start_date={start_date}"
        )
        req = urllib.request.Request(rev_url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=6) as resp:
            res = json.loads(resp.read().decode("utf-8"))
            rows = res.get("data", [])
            if rows:
                rev_map = {(r["revenue_year"], r["revenue_month"]): r["revenue"] for r in rows}
                sorted_rows = sorted(rows, key=lambda r: (r["revenue_year"], r["revenue_month"]), reverse=True)
                for r in sorted_rows[:8]:
                    y, m = r["revenue_year"], r["revenue_month"]
                    cur_rev = r["revenue"]
                    prev_m = (y - 1, 12) if m == 1 else (y, m - 1)
                    prev_y = (y - 1, m)
                    mom = ((cur_rev - rev_map[prev_m]) / rev_map[prev_m] * 100) if prev_m in rev_map and rev_map[prev_m] else 0.0
                    yoy = ((cur_rev - rev_map[prev_y]) / rev_map[prev_y] * 100) if prev_y in rev_map and rev_map[prev_y] else 0.0
                    monthly.append(
                        {
                            "period": f"{y}/{str(m).zfill(2)}",
                            "rev": round(cur_rev / 1_000_000),
                            "mom": round(mom, 1),
                            "yoy": round(yoy, 1),
                        }
                    )
    except Exception:
        pass

    # 抓取綜合損益表（EPS 與 業外收支）
    quarterly = []
    yearly = []
    try:
        fs_url = (
            f"https://api.finmindtrade.com/api/v4/data"
            f"?dataset=TaiwanStockFinancialStatements&data_id={urllib.parse.quote(symbol)}&start_date={start_date}"
        )
        req = urllib.request.Request(fs_url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=6) as resp:
            res = json.loads(resp.read().decode("utf-8"))
            rows = res.get("data", [])
            if rows:
                by_date = {}
                for r in rows:
                    dt = r.get("date", "")
                    t = r.get("type", "")
                    val = r.get("value", 0)
                    if dt not in by_date:
                        by_date[dt] = {}
                    if t == "EPS":
                        by_date[dt]["eps"] = float(val)
                    elif t in ("TotalNonoperatingIncomeAndExpense", "NonoperatingIncomeAndExpenses"):
                        by_date[dt]["nonOp"] = round(float(val) / 1_000_000, 1)
                    elif t == "PreTaxIncome":
                        by_date[dt]["preTax"] = round(float(val) / 1_000_000, 1)
                    elif t in ("IncomeAfterTaxes", "NetIncome", "IncomeFromContinuingOperations"):
                        if "netIncome" not in by_date[dt]:
                            by_date[dt]["netIncome"] = round(float(val) / 1_000_000, 1)

                sorted_dates = sorted(by_date.keys(), reverse=True)
                q_map = {}
                y_map = {}
                for dt in sorted_dates:
                    # FinMind 季報日期通常為 03-31(Q1), 06-30(Q2), 09-30(Q3), 12-31(Q4)
                    y = dt[:4]
                    m = dt[5:7]
                    q_num = {"03": "Q1", "06": "Q2", "09": "Q3", "12": "Q4"}.get(m)
                    if not q_num:
                        continue
                    item = by_date[dt]
                    if "eps" not in item:
                        continue
                    q_key = f"{y}{q_num}"
                    non_op = item.get("nonOp", 0.0)
                    denom = item.get("preTax") if item.get("preTax") is not None else item.get("netIncome", 0.0)
                    non_op_pct = round((non_op / abs(denom)) * 100, 1) if denom else 0.0
                    q_map[q_key] = {
                        "period": q_key,
                        "eps": round(item["eps"], 2),
                        "nonOp": non_op,
                        "nonOpPct": non_op_pct,
                    }
                    if y not in y_map:
                        y_map[y] = {"period": y, "eps": 0.0, "nonOp": 0.0, "denom": 0.0}
                    y_map[y]["eps"] = round(y_map[y]["eps"] + item["eps"], 2)
                    y_map[y]["nonOp"] = round(y_map[y]["nonOp"] + non_op, 1)
                    y_map[y]["denom"] = round(y_map[y]["denom"] + denom, 1)

                # 計算當年度各季累積 EPS (例如 Q3 = Q1+Q2+Q3)
                for q_key, q_item in q_map.items():
                    yr_str = q_key[:4]
                    q_idx = int(q_key[-1])
                    cum_val = 0.0
                    for qi in range(1, q_idx + 1):
                        sub = q_map.get(f"{yr_str}Q{qi}")
                        if sub:
                            cum_val += sub["eps"]
                    q_item["cumEps"] = round(cum_val, 2)

                # 顯示今年度與上年度所有季度（最多 8 季）
                if q_map:
                    latest_yr = int(max(k[:4] for k in q_map.keys()))
                    target_yrs = {str(latest_yr), str(latest_yr - 1)}
                    quarterly = [q_map[k] for k in sorted(q_map.keys(), reverse=True) if k[:4] in target_yrs]
                else:
                    quarterly = []
                yearly = []
                for k in sorted(y_map.keys(), reverse=True)[:5]:
                    yr = y_map[k]
                    yr_pct = round((yr["nonOp"] / abs(yr["denom"])) * 100, 1) if yr["denom"] else 0.0
                    yearly.append({"period": yr["period"], "eps": yr["eps"], "nonOp": yr["nonOp"], "nonOpPct": yr_pct})
    except Exception:
        pass

    if not monthly and not quarterly:
        return None

    fallback = BUILTIN_FUNDAMENTALS.get(symbol) or generate_synthetic_fundamentals(symbol)
    return {
        "source": "FinMind 真實財報",
        "quarterly": quarterly or fallback["quarterly"],
        "yearly": yearly or fallback["yearly"],
        "monthly": monthly or fallback["monthly"],
    }


def generate_synthetic_daily(symbol: str, total_days: int = 600):
    """離線備援：從今天（最新交易日）往回產生擬真台股日K線，確保包含今天日期。"""
    seed_val = sum(ord(c) for c in symbol) * 37
    rng = random.Random(seed_val)
    base_price = 160.0 if symbol == "2850" else 1050.0 if symbol == "2330" else round(rng.uniform(45, 320), 1)

    # 先從今天往回收集 total_days 個交易日（週一至週五）
    trading_dates = []
    cur_dt = datetime.now()
    while len(trading_dates) < total_days:
        if cur_dt.weekday() < 5:
            trading_dates.append(cur_dt.strftime("%Y/%m/%d"))
        cur_dt -= timedelta(days=1)
    trading_dates.reverse()

    bars = []
    price = base_price
    for idx, dt_str in enumerate(trading_dates):
        wave = math.sin(idx / 16.0) * (base_price * 0.008)
        drift = rng.gauss(0, base_price * 0.015) + wave * 0.25
        o = round(max(10.0, price), 1)
        c = round(max(10.0, o + drift), 1)
        h = round(max(o, c) + abs(rng.gauss(0, base_price * 0.01)), 1)
        l = round(max(10.0, min(o, c) - abs(rng.gauss(0, base_price * 0.01))), 1)
        vol = int(rng.uniform(180, 1400) * (1.8 if abs(c - o) > base_price * 0.02 else 1.0))
        bars.append(
            {
                "date": dt_str,
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "volume": vol,
            }
        )
        price = c

    return {"source": "離線範例資料", "bars": bars}


def generate_synthetic_fundamentals(symbol: str):
    rng = random.Random(sum(ord(c) for c in symbol) + 99)
    q_eps_26 = [round(rng.uniform(1.2, 6.5), 2) for _ in range(3)]
    q_eps_25 = [round(rng.uniform(1.0, 5.5), 2) for _ in range(4)]
    q_list = [
        {"period": f"2026Q{3-i}", "eps": q_eps_26[i], "cumEps": round(sum(q_eps_26[j] for j in range(i, 3)), 2), "nonOp": round(rng.uniform(-15, 85), 1), "nonOpPct": round(rng.uniform(-5, 25), 1)}
        for i in range(3)
    ] + [
        {"period": f"2025Q{4-i}", "eps": q_eps_25[i], "cumEps": round(sum(q_eps_25[j] for j in range(i, 4)), 2), "nonOp": round(rng.uniform(-15, 85), 1), "nonOpPct": round(rng.uniform(-5, 25), 1)}
        for i in range(4)
    ]
    return {
        "source": "範例財報資料",
        "quarterly": q_list,
        "yearly": [
            {"period": str(y), "eps": round(rng.uniform(4.5, 16.0), 2), "nonOp": round(rng.uniform(-20, 120), 1), "nonOpPct": round(rng.uniform(-4, 22), 1)}
            for y in range(2025, 2020, -1)
        ],
        "monthly": [
            {
                "period": p,
                "rev": rng.randint(800, 5500),
                "mom": round(rng.uniform(-15, 18), 1),
                "yoy": round(rng.uniform(-12, 24), 1),
            }
            for p in ["2026/11", "2026/10", "2026/09", "2026/08", "2026/07", "2026/06"]
        ],
    }


def get_stock_bundle(symbol: str, force_refresh: bool = False) -> dict:
    cache = load_cache()
    today_str = datetime.now().strftime("%Y-%m-%d")
    expected_date = get_expected_tw_date(14, 0)
    cached = cache.get(symbol)

    if not force_refresh and cached and cached.get("updatedDate") == today_str:
        bars = (cached.get("daily") or {}).get("bars", [])
        is_real = (cached.get("daily") or {}).get("source", "").startswith("Yahoo")
        if is_real and len(bars) >= 300 and (is_us_symbol(symbol) or bars[-1]["date"] >= expected_date):
            latest_dt = bars[-1]["date"]
            cached["expectedDate"] = expected_date
            cached["latestDate"] = latest_dt
            cached["isStale"] = (not is_us_symbol(symbol)) and (latest_dt < expected_date)
            return cached

    # 嘗試抓取真實盤後資料
    daily = fetch_yahoo_daily(symbol)
    if daily is None:
        daily = cached.get("daily") if cached else generate_synthetic_daily(symbol)

    if symbol == "^TWII" or is_us_symbol(symbol):
        fundamentals = {
            "source": "加權指數" if symbol == "^TWII" else "美股暫無台股財報",
            "quarterly": [],
            "yearly": [],
            "monthly": [],
        }
    else:
        fundamentals = fetch_finmind_fundamentals(symbol)
        if fundamentals is None:
            if symbol in BUILTIN_FUNDAMENTALS:
                fundamentals = {"source": "範例財報資料", **BUILTIN_FUNDAMENTALS[symbol]}
            elif cached and cached.get("fundamentals"):
                fundamentals = cached["fundamentals"]
            else:
                fundamentals = generate_synthetic_fundamentals(symbol)

    bars = (daily or {}).get("bars", [])
    latest_dt = bars[-1]["date"] if bars else ""
    is_stale = (not is_us_symbol(symbol)) and bool(latest_dt) and (latest_dt < expected_date)

    bundle = {
        "symbol": symbol,
        "updatedDate": today_str,
        "updatedAt": datetime.now().strftime("%Y/%m/%d %H:%M"),
        "expectedDate": expected_date,
        "latestDate": latest_dt,
        "isStale": is_stale,
        "daily": daily,
        "fundamentals": fundamentals,
    }
    cache[symbol] = bundle
    save_cache(cache)
    return bundle


def fetch_tw_market_chips() -> dict:
    """抓取台灣大盤三大法人買賣超、融資融券增減與融資維持率（扣除 ETF）。"""
    result = {
        "date": datetime.now().strftime("%Y/%m/%d"),
        "source": "台灣證交所盤後統計",
        "institutional": {"foreign": None, "trust": None, "dealer": None, "total": None},
        "margin": {"finBalanceYi": None, "finChangeYi": None, "shortBalanceLots": None, "shortChangeLots": None},
        "maintenanceRatioExEtf": None,
        "error": "",
    }

    # 1. 三大法人買賣超 (BFI82U)
    try:
        req = urllib.request.Request(
            "https://www.twse.com.tw/rwd/zh/fund/BFI82U?response=json",
            headers={"User-Agent": "Mozilla/5.0"},
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            if data.get("stat") == "OK":
                if data.get("date"):
                    d = str(data["date"])
                    if len(d) == 8:
                        result["date"] = f"{d[:4]}/{d[4:6]}/{d[6:]}"
                dealer = 0.0
                trust = 0.0
                foreign = 0.0
                total = 0.0
                for row in data.get("data", []):
                    name = row[0]
                    diff_yi = round(float(row[3].replace(",", "")) / 100_000_000, 2)
                    if "外資" in name:
                        foreign = round(foreign + diff_yi, 2)
                    elif "投信" in name:
                        trust = round(trust + diff_yi, 2)
                    elif "自營商" in name:
                        dealer = round(dealer + diff_yi, 2)
                    elif "合計" in name:
                        total = diff_yi
                result["institutional"] = {
                    "foreign": foreign,
                    "trust": trust,
                    "dealer": dealer,
                    "total": total or round(foreign + trust + dealer, 2),
                }
    except Exception as e:
        result["error"] = f"法人資料暫無法連線 ({e})"

    # 2. 信用交易統計 (MI_MARGN?selectType=MS)
    total_fin_ntd = 0.0
    try:
        req = urllib.request.Request(
            "https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN?response=json&selectType=MS",
            headers={"User-Agent": "Mozilla/5.0"},
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            tables = data.get("tables", [])
            ms_rows = tables[0].get("data", []) if tables else data.get("creditList", [])
            for row in ms_rows:
                label = str(row[0])
                if "融資金額" in label:
                    # 單位：仟元 -> 轉億元 (/ 100,000)
                    prev_k = float(str(row[4]).replace(",", ""))
                    curr_k = float(str(row[5]).replace(",", ""))
                    total_fin_ntd = curr_k * 1000.0
                    result["margin"]["finBalanceYi"] = round(curr_k / 100_000, 2)
                    result["margin"]["finChangeYi"] = round((curr_k - prev_k) / 100_000, 2)
                elif "融券(交易單位)" in label:
                    prev_l = int(float(str(row[4]).replace(",", "")))
                    curr_l = int(float(str(row[5]).replace(",", "")))
                    result["margin"]["shortBalanceLots"] = curr_l
                    result["margin"]["shortChangeLots"] = curr_l - prev_l
    except Exception:
        pass

    # 3. 融資維持率（扣掉 00 開頭 ETF）
    try:
        if total_fin_ntd > 0:
            price_map = {}
            req_px = urllib.request.Request(
                "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL",
                headers={"User-Agent": "Mozilla/5.0"},
            )
            with urllib.request.urlopen(req_px, timeout=6) as resp:
                px_list = json.loads(resp.read().decode("utf-8"))
                for item in px_list:
                    code = str(item.get("Code", "")).strip()
                    cp = item.get("ClosingPrice", "")
                    if code and cp:
                        try:
                            price_map[code] = float(str(cp).replace(",", ""))
                        except Exception:
                            pass

            req_all = urllib.request.Request(
                "https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN?response=json&selectType=ALL",
                headers={"User-Agent": "Mozilla/5.0"},
            )
            with urllib.request.urlopen(req_all, timeout=6) as resp:
                all_data = json.loads(resp.read().decode("utf-8"))
                tables = all_data.get("tables", [])
                rows = tables[1].get("data", []) if len(tables) > 1 else all_data.get("data", [])
                non_etf_mv = 0.0
                etf_mv = 0.0
                for r in rows:
                    code = str(r[0]).strip()
                    try:
                        lots = float(str(r[6]).replace(",", ""))  # 融資今日餘額(張)
                    except Exception:
                        continue
                    px = price_map.get(code, 0.0)
                    mv = lots * 1000.0 * px
                    if code.startswith("00"):
                        etf_mv += mv
                    else:
                        non_etf_mv += mv
                total_mv = non_etf_mv + etf_mv
                if total_mv > 0:
                    # 依非 ETF 市值佔比推算非 ETF 融資金額（一般股票融資成數為 6 成，ETF 多為 6 成）
                    est_non_etf_fin = total_fin_ntd * (non_etf_mv / total_mv)
                    if est_non_etf_fin > 0:
                        result["maintenanceRatioExEtf"] = round((non_etf_mv / est_non_etf_fin) * 100, 2)
    except Exception:
        pass

    # 4. 合併 FinMind 歷史三大法人與融資融券（近 20 天）並儲存至本地歷史檔
    history_map = {}
    if os.path.exists(CHIPS_HISTORY_FILE):
        try:
            with open(CHIPS_HISTORY_FILE, "r", encoding="utf-8") as f:
                history_map = json.load(f)
        except Exception:
            history_map = {}

    start_hist = (datetime.now() - timedelta(days=180)).strftime("%Y-%m-%d")
    try:
        inst_url = f"https://api.finmindtrade.com/api/v4/data?dataset=TaiwanStockTotalInstitutionalInvestors&start_date={start_hist}"
        req = urllib.request.Request(inst_url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=6) as resp:
            rows = json.loads(resp.read().decode("utf-8")).get("data", [])
            by_dt = {}
            for r in rows:
                dt = r.get("date", "").replace("-", "/")
                if not dt:
                    continue
                if dt not in by_dt:
                    by_dt[dt] = {"foreign": 0.0, "trust": 0.0, "dealer": 0.0}
                diff_yi = (float(r.get("buy", 0)) - float(r.get("sell", 0))) / 100_000_000
                nm = r.get("name", "")
                if "Foreign" in nm:
                    by_dt[dt]["foreign"] = round(by_dt[dt]["foreign"] + diff_yi, 2)
                elif "Investment_Trust" in nm:
                    by_dt[dt]["trust"] = round(by_dt[dt]["trust"] + diff_yi, 2)
                elif "Dealer" in nm:
                    by_dt[dt]["dealer"] = round(by_dt[dt]["dealer"] + diff_yi, 2)
            for dt, vals in by_dt.items():
                if dt not in history_map:
                    history_map[dt] = {"date": dt}
                vals["total"] = round(vals["foreign"] + vals["trust"] + vals["dealer"], 2)
                history_map[dt]["institutional"] = vals
    except Exception:
        pass

    try:
        mg_url = f"https://api.finmindtrade.com/api/v4/data?dataset=TaiwanStockTotalMarginPurchaseShortSale&start_date={start_hist}"
        req = urllib.request.Request(mg_url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=6) as resp:
            rows = json.loads(resp.read().decode("utf-8")).get("data", [])
            by_dt = {}
            for r in rows:
                dt = r.get("date", "").replace("-", "/")
                if not dt:
                    continue
                if dt not in by_dt:
                    by_dt[dt] = {}
                nm = r.get("name", "")
                if nm == "MarginPurchaseMoney":
                    today_yi = float(r.get("TodayBalance", 0)) / 100_000_000
                    prev_yi = float(r.get("YesBalance", 0)) / 100_000_000
                    by_dt[dt]["finBalanceYi"] = round(today_yi, 2)
                    by_dt[dt]["finChangeYi"] = round(today_yi - prev_yi, 2)
                elif nm == "ShortSale":
                    today_l = int(float(r.get("TodayBalance", 0)))
                    prev_l = int(float(r.get("YesBalance", 0)))
                    by_dt[dt]["shortBalanceLots"] = today_l
                    by_dt[dt]["shortChangeLots"] = today_l - prev_l
            for dt, vals in by_dt.items():
                if dt not in history_map:
                    history_map[dt] = {"date": dt}
                history_map[dt]["margin"] = vals
    except Exception:
        pass

    # 寫入今日即時抓取結果（含維持率）
    today_dt = result["date"]
    if today_dt not in history_map:
        history_map[today_dt] = {"date": today_dt}
    if result["institutional"]["total"] is not None:
        history_map[today_dt]["institutional"] = result["institutional"]
    if result["margin"]["finChangeYi"] is not None:
        history_map[today_dt]["margin"] = result["margin"]
    if result["maintenanceRatioExEtf"] is not None:
        history_map[today_dt]["maintenanceRatioExEtf"] = result["maintenanceRatioExEtf"]

    # 若歷史日期尚未有維持率，依 ^TWII 收盤價相對於今日收盤價比例推估，確保 3 個月皆有維持率參考
    today_ratio = result.get("maintenanceRatioExEtf")
    if today_ratio:
        twii = fetch_yahoo_daily("^TWII", months=12)
        if twii and twii.get("bars"):
            twii_map = {b["date"]: b["close"] for b in twii["bars"]}
            today_twii = twii_map.get(today_dt) or twii["bars"][-1]["close"]
            if today_twii:
                for dt_key, row in history_map.items():
                    if row.get("maintenanceRatioExEtf") is None and dt_key in twii_map:
                        est = round(today_ratio * (twii_map[dt_key] / today_twii), 1)
                        row["maintenanceRatioExEtf"] = est
                        row["ratioEstimated"] = True

    os.makedirs(DATA_DIR, exist_ok=True)
    with open(CHIPS_HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(history_map, f, ensure_ascii=False, indent=2)

    sorted_dates = sorted(history_map.keys(), reverse=True)[:130]
    result["history"] = [history_map[d] for d in sorted_dates]
    return result


SCAN_POOL = [
    "2330", "2317", "2454", "2382", "2308", "2303", "3711", "3231", "2357", "2376",
    "6669", "3017", "3008", "3034", "2345", "2379", "2408", "2344", "3443", "3661",
    "2881", "2882", "2891", "2886", "2884", "2885", "2892", "5880", "2880", "2850",
    "2603", "2609", "2615", "2618", "2610", "2002", "1301", "1303", "1101", "1216",
    "2412", "3045", "4904", "0050", "0056", "00878", "00919", "9910", "2912", "2207",
]


def get_cached_tw_quote(symbol: str):
    """取得快取的全市場個股今日最新報價（5 分鐘更新一次，避免重複呼叫全市場 API）。"""
    now_ts = time.time()
    if now_ts - ALL_QUOTES_MEM["ts"] > 300 or not ALL_QUOTES_MEM["map"]:
        quotes = fetch_all_tw_daily_quotes()
        if quotes:
            ALL_QUOTES_MEM["map"] = {q["symbol"]: q for q in quotes}
            ALL_QUOTES_MEM["ts"] = now_ts
    return ALL_QUOTES_MEM["map"].get(symbol)


def _fetch_json_with_retry(url: str, timeout: int = 15, retries: int = 2):
    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8",
    }
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception:
            if attempt < retries:
                time.sleep(1.5)
    return None


def _get_fallback_tpex_symbols() -> list:
    """當 TPEx 官網連線失敗時，從本地 shioaji-data 讀取上櫃 4 碼股票清單作備援。"""
    sj_fin_dir = os.path.join(DATA_DIR, "shioaji-data", "v1", "tw", "financials", "json")
    syms = []
    if os.path.isdir(sj_fin_dir):
        for fn in os.listdir(sj_fin_dir):
            if not fn.endswith(".json"):
                continue
            code = fn[:-5]
            if len(code) != 4 or not code.isdigit() or code.startswith("00"):
                continue
            try:
                with open(os.path.join(sj_fin_dir, fn), "r", encoding="utf-8") as f:
                    d = json.load(f)
                if str(d.get("market", "")).strip().lower() in ("otc", "tpex", "上櫃"):
                    syms.append(code)
            except Exception:
                continue
    return syms


ALL_QUOTES_META = {
    "twseCount": 0,
    "twseDate": "",
    "tpexCount": 0,
    "tpexDate": "",
    "tpexSource": "",
}


def fetch_all_tw_daily_quotes() -> list:
    """從台灣證交所 (TWSE) 與櫃買中心 (TPEx) 一次抓取全市場上市櫃當日收盤報價（含逾時重試與備援）。"""
    quotes = []
    twse_count = 0
    twse_date = ""
    # 1. 上市 (TWSE)
    try:
        rows = _fetch_json_with_retry(
            "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL",
            timeout=15, retries=2,
        ) or []
        for r in rows:
            code = str(r.get("Code", "")).strip()
            if len(code) != 4 or not code.isdigit() or code.startswith("00"):
                continue
            try:
                raw_dt = str(r.get("Date", "")).strip()  # e.g. "1151218"
                ad_dt = ""
                if len(raw_dt) == 7 and raw_dt.isdigit():
                    ad_dt = f"{int(raw_dt[:3]) + 1911}/{raw_dt[3:5]}/{raw_dt[5:7]}"
                vol = int(str(r.get("TradeVolume", "0")).replace(",", "")) // 1000
                op = float(str(r.get("OpeningPrice", "0")).replace(",", "") or 0)
                high = float(str(r.get("HighestPrice", "0")).replace(",", ""))
                lo = float(str(r.get("LowestPrice", "0")).replace(",", "") or 0)
                close = float(str(r.get("ClosingPrice", "0")).replace(",", ""))
                chg = float(str(r.get("Change", "0")).replace(",", ""))
                if close > 0 and high > 0:
                    prev_c = close - chg
                    chg_pct = round((chg / prev_c) * 100, 2) if prev_c > 0 else 0.0
                    quotes.append({
                        "symbol": code,
                        "name": str(r.get("Name", code)).strip(),
                        "market": "上市",
                        "date": ad_dt,
                        "open": op or close,
                        "high": high,
                        "low": lo or close,
                        "close": close,
                        "changePct": chg_pct,
                        "volume": vol,
                    })
                    twse_count += 1
                    if ad_dt > twse_date:
                        twse_date = ad_dt
            except Exception:
                continue
    except Exception:
        pass

    # 2. 上櫃 (TPEx OpenAPI，逾時拉長至 15 秒並重試)
    tpex_count = 0
    tpex_date = ""
    tpex_source = ""
    try:
        rows = _fetch_json_with_retry(
            "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes",
            timeout=15, retries=2,
        ) or []
        for r in rows:
            code = str(r.get("SecuritiesCompanyCode", "")).strip()
            if len(code) != 4 or not code.isdigit() or code.startswith("00"):
                continue
            try:
                raw_dt = str(r.get("Date", "")).strip()  # e.g. "1151221"
                ad_dt = ""
                if len(raw_dt) == 7 and raw_dt.isdigit():
                    ad_dt = f"{int(raw_dt[:3]) + 1911}/{raw_dt[3:5]}/{raw_dt[5:7]}"
                vol = int(str(r.get("TradingShares", "0")).replace(",", "")) // 1000
                op = float(str(r.get("Open", "0")).replace(",", "") or 0)
                high = float(str(r.get("High", "0")).replace(",", ""))
                lo = float(str(r.get("Low", "0")).replace(",", "") or 0)
                close = float(str(r.get("Close", "0")).replace(",", ""))
                chg_str = str(r.get("Change", "0")).replace(",", "").replace("+", "")
                chg = float(chg_str) if chg_str not in ("---", "") else 0.0
                if close > 0 and high > 0:
                    prev_c = close - chg
                    chg_pct = round((chg / prev_c) * 100, 2) if prev_c > 0 else 0.0
                    quotes.append({
                        "symbol": code,
                        "name": str(r.get("CompanyName", code)).strip(),
                        "market": "上櫃",
                        "date": ad_dt,
                        "open": op or close,
                        "high": high,
                        "low": lo or close,
                        "close": close,
                        "changePct": chg_pct,
                        "volume": vol,
                    })
                    tpex_count += 1
                    if ad_dt > tpex_date:
                        tpex_date = ad_dt
            except Exception:
                continue
        if tpex_count > 0:
            tpex_source = "TPEx OpenAPI"
    except Exception:
        pass

    # 3. 櫃買第二備援（傳統盤後 JSON 接口）
    if tpex_count == 0:
        try:
            d_obj = _fetch_json_with_retry(
                "https://www.tpex.org.tw/web/stock/aftertrading/daily_close_quotes/stk_quote_result.php?l=zh-tw&o=json",
                timeout=15, retries=1,
            ) or {}
            raw_dt = str(d_obj.get("date", "")).strip()  # e.g. "115/12/23" or "2026/12/23"
            ad_dt = raw_dt
            if "/" in raw_dt:
                parts = raw_dt.split("/")
                if len(parts) == 3 and parts[0].isdigit() and int(parts[0]) < 1900:
                    ad_dt = f"{int(parts[0]) + 1911}/{parts[1].zfill(2)}/{parts[2].zfill(2)}"
            tables = d_obj.get("tables") or []
            aa_data = (tables[0].get("data") if tables else None) or d_obj.get("aaData") or []
            for row in aa_data:
                if not isinstance(row, list) or len(row) < 8:
                    continue
                code = str(row[0]).strip()
                if len(code) != 4 or not code.isdigit() or code.startswith("00"):
                    continue
                try:
                    close = float(str(row[2]).replace(",", ""))
                    chg_s = str(row[3]).replace(",", "").replace("+", "")
                    chg = float(chg_s) if chg_s not in ("---", "", "除息", "除權") else 0.0
                    op = float(str(row[4]).replace(",", "") or close)
                    high = float(str(row[5]).replace(",", "") or close)
                    lo = float(str(row[6]).replace(",", "") or close)
                    vol = int(str(row[7]).replace(",", "")) // 1000
                    if close > 0 and high > 0:
                        prev_c = close - chg
                        chg_pct = round((chg / prev_c) * 100, 2) if prev_c > 0 else 0.0
                        quotes.append({
                            "symbol": code,
                            "name": str(row[1]).strip(),
                            "market": "上櫃",
                            "date": ad_dt,
                            "open": op,
                            "high": high,
                            "low": lo,
                            "close": close,
                            "changePct": chg_pct,
                            "volume": vol,
                        })
                        tpex_count += 1
                        if ad_dt > tpex_date:
                            tpex_date = ad_dt
                except Exception:
                    continue
            if tpex_count > 0:
                tpex_source = "TPEx 備援接口"
        except Exception:
            pass

    ALL_QUOTES_META.update({
        "twseCount": twse_count,
        "twseDate": twse_date,
        "tpexCount": tpex_count,
        "tpexDate": tpex_date,
        "tpexSource": tpex_source or ("Yahoo .TWO 備援" if _get_fallback_tpex_symbols() else "未連線"),
    })
    return quotes


def scan_new_highs(years: float = 1.0, extra_symbols=None) -> dict:
    """掃描全台股所有上市櫃個股（不分成交量多寡或熱門度），找出盤中最高價創 X 年新高的個股。"""
    all_quotes = fetch_all_tw_daily_quotes()
    quote_map = {q["symbol"]: q for q in all_quotes}

    # 讀取歷史高點快取
    highs_cache = {}
    if os.path.exists(HIGHS_CACHE_FILE):
        try:
            with open(HIGHS_CACHE_FILE, "r", encoding="utf-8") as f:
                highs_cache = json.load(f)
        except Exception:
            highs_cache = {}

    # 掃描全市場所有上市櫃個股；若櫃買連線完全失敗，則從本地 shioaji-data 補入上櫃清單走 Yahoo .TWO
    tpex_present = any(q.get("market") == "上櫃" for q in all_quotes)
    fallback_tpex = _get_fallback_tpex_symbols() if not tpex_present else []
    fallback_tpex_set = set(fallback_tpex)
    pool = list(dict.fromkeys([q["symbol"] for q in all_quotes] + fallback_tpex + (extra_symbols or [])))

    lookback_bars = max(20, int(years * 245))
    hits = []
    latest_date = ""
    stale_count = 0
    today_str = datetime.now().strftime("%Y-%m-%d")
    expected_scan_date = get_expected_tw_date(18, 0)
    today_slash = expected_scan_date

    def check_one(sym: str):
        q = quote_map.get(sym)
        c_entry = highs_cache.get(sym, {})
        yr_key = str(years)
        q_is_today = bool(q and q.get("date") == today_slash)

        # 若今日已快取過該檔的今日最高價與 X 年前高，可直接比對
        if (
            c_entry.get("date") == today_str
            and yr_key in c_entry
            and "todayHigh" in c_entry
            and c_entry.get("barDate", "") >= expected_scan_date
        ):
            prev_max = c_entry[yr_key]
            cur_high = max(c_entry["todayHigh"], q["high"]) if q_is_today else c_entry["todayHigh"]
            if cur_high >= prev_max:
                return {
                    "symbol": sym,
                    "name": c_entry.get("name") or (q["name"] if q else sym),
                    "market": c_entry.get("market") or (q["market"] if q else "上市"),
                    "date": c_entry.get("barDate", today_slash),
                    "close": q["close"] if q_is_today else c_entry.get("todayClose"),
                    "high": cur_high,
                    "prevHigh": prev_max,
                    "changePct": q["changePct"] if q_is_today else c_entry.get("todayChgPct", 0.0),
                    "volume": q["volume"] if q_is_today else c_entry.get("todayVol", 0),
                }
            return None

        pref_suffix = ".TWO" if ((q and q.get("market") == "上櫃") or sym in fallback_tpex_set) else ".TW"
        daily = fetch_yahoo_daily(sym, months=60 if years > 1 else 24, preferred_suffix=pref_suffix)
        if not daily or not daily.get("bars"):
            return None
        bars = daily["bars"]
        if len(bars) < 20:
            return None
        window = bars[-lookback_bars:] if len(bars) > lookback_bars else bars
        if len(window) < 2:
            return None
        today_bar = window[-1]
        if q_is_today and today_bar["date"] < today_slash:
            # Yahoo 尚未更新至今日，但證交所/櫃買總表已有今日收盤：歷史區間保留至昨日，今日數據全數採用官方總表
            prev_bars = window
            prev_max_high = max(b["high"] for b in prev_bars)
            prev_close = prev_bars[-1]["close"]
            bar_date = q["date"]
            cur_high = q["high"]
            cur_close = q["close"]
            cur_vol = q["volume"]
            chg_pct = q["changePct"]
        else:
            prev_bars = window[:-1]
            prev_max_high = max(b["high"] for b in prev_bars)
            prev_close = prev_bars[-1]["close"]
            bar_date = q["date"] if q_is_today else today_bar["date"]
            cur_high = max(today_bar["high"], q["high"]) if q_is_today else today_bar["high"]
            cur_close = q["close"] if q_is_today else today_bar["close"]
            cur_vol = q["volume"] if q_is_today else today_bar["volume"]
            chg_pct = q["changePct"] if q_is_today else (round((cur_close - prev_close) / prev_close * 100, 2) if prev_close else 0.0)

        mkt = q["market"] if q else ("上市" if pref_suffix == ".TW" else "上櫃")
        nm = (q["name"] if q else None) or daily.get("name") or get_chinese_stock_name(sym, sym)

        if sym not in highs_cache:
            highs_cache[sym] = {}
        highs_cache[sym].update({
            "date": today_str,
            "barDate": bar_date,
            "name": nm,
            "market": mkt,
            "todayHigh": cur_high,
            "todayClose": cur_close,
            "todayChgPct": chg_pct,
            "todayVol": cur_vol,
        })
        highs_cache[sym][yr_key] = prev_max_high

        if cur_high >= prev_max_high:
            return {
                "symbol": sym,
                "name": nm,
                "market": mkt,
                "date": bar_date,
                "close": cur_close,
                "high": cur_high,
                "prevHigh": prev_max_high,
                "changePct": chg_pct,
                "volume": cur_vol,
            }
        return None

    with ThreadPoolExecutor(max_workers=24) as ex:
        futures = [ex.submit(check_one, s) for s in pool]
        for fut in as_completed(futures):
            try:
                res = fut.result()
                if res:
                    hits.append(res)
                    if res["date"] > latest_date:
                        latest_date = res["date"]
            except Exception:
                pass

    os.makedirs(DATA_DIR, exist_ok=True)
    with open(HIGHS_CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump(highs_cache, f, ensure_ascii=False)

    # 僅針對創高篩選出的個股補抓最新一季 EPS（並快取於 eps_cache.json）
    eps_cache = {}
    if os.path.exists(EPS_CACHE_FILE):
        try:
            with open(EPS_CACHE_FILE, "r", encoding="utf-8") as f:
                eps_cache = json.load(f)
        except Exception:
            eps_cache = {}

    def attach_latest_eps(item: dict):
        sym = item["symbol"]
        ce = eps_cache.get(sym)
        if ce and ce.get("date") == today_str:
            item["latestEps"] = ce.get("eps")
            item["epsPeriod"] = ce.get("period", "")
            return
        start_eps = (datetime.now() - timedelta(days=260)).strftime("%Y-%m-%d")
        url = (
            f"https://api.finmindtrade.com/api/v4/data"
            f"?dataset=TaiwanStockFinancialStatements&data_id={urllib.parse.quote(sym)}&start_date={start_eps}"
        )
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=5) as resp:
                rows = json.loads(resp.read().decode("utf-8")).get("data", [])
                eps_rows = [r for r in rows if r.get("type") == "EPS"]
                if eps_rows:
                    eps_rows.sort(key=lambda r: r.get("date", ""), reverse=True)
                    top = eps_rows[0]
                    dt = top.get("date", "")
                    q_num = {"03": "Q1", "06": "Q2", "09": "Q3", "12": "Q4"}.get(dt[5:7], "")
                    period = f"{dt[2:4]}{q_num}" if q_num else dt[:7]
                    val = round(float(top.get("value", 0)), 2)
                    item["latestEps"] = val
                    item["epsPeriod"] = period
                    eps_cache[sym] = {"date": today_str, "eps": val, "period": period}
                    return
        except Exception:
            pass
        item["latestEps"] = None
        item["epsPeriod"] = ""

    if hits:
        with ThreadPoolExecutor(max_workers=10) as ex:
            list(ex.map(attach_latest_eps, hits))
        with open(EPS_CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(eps_cache, f, ensure_ascii=False)

        # 背景預先快取創高個股的 K 線與基本面，讓使用者點擊清單時能秒開圖表
        def prewarm_hits(hit_items):
            cache = load_cache()
            changed = False
            for h in hit_items:
                s = h["symbol"]
                c_entry = cache.get(s)
                if c_entry and c_entry.get("updatedDate") == today_str and (c_entry.get("daily") or {}).get("source", "").startswith("Yahoo"):
                    continue
                pref = ".TWO" if h.get("market") == "上櫃" else ".TW"
                d_data = fetch_yahoo_daily(s, months=36, preferred_suffix=pref)
                if d_data:
                    f_data = fetch_finmind_fundamentals(s) or (
                        {"source": "範例財報資料", **BUILTIN_FUNDAMENTALS[s]} if s in BUILTIN_FUNDAMENTALS else generate_synthetic_fundamentals(s)
                    )
                    cache[s] = {
                        "symbol": s,
                        "updatedDate": today_str,
                        "updatedAt": datetime.now().strftime("%Y/%m/%d %H:%M"),
                        "daily": d_data,
                        "fundamentals": f_data,
                    }
                    changed = True
            if changed:
                save_cache(cache)

        threading.Thread(target=prewarm_hits, args=(list(hits),), daemon=True).start()

    hits.sort(key=lambda x: x["changePct"], reverse=True)
    stale_count = sum(1 for h in hits if h.get("date", "") < expected_scan_date)
    is_scan_stale = bool(latest_date and latest_date < expected_scan_date) or (stale_count > 0)
    return {
        "years": years,
        "scannedCount": len(pool),
        "marketTotal": len(all_quotes),
        "marketStatus": dict(ALL_QUOTES_META),
        "date": latest_date or expected_scan_date,
        "expectedDate": expected_scan_date,
        "isStale": is_scan_stale,
        "staleCount": stale_count,
        "stocks": hits,
    }


PUBLISH_LOCK = threading.Lock()


def publish_to_github() -> dict:
    """在本機執行 build_static.py 並自動 commit / push docs/ 至 GitHub。"""
    if not PUBLISH_LOCK.acquire(blocking=False):
        return {"ok": False, "error": "正在打包上傳中，請稍候再試"}
    try:
        subprocess.run(
            ["git", "-C", BASE_DIR, "pull", "--no-rebase", "-X", "theirs", "origin", "main"],
            capture_output=True, text=True, timeout=60, check=False,
        )
        build_res = subprocess.run(
            [sys.executable, os.path.join(BASE_DIR, "build_static.py")],
            cwd=BASE_DIR, capture_output=True, text=True, timeout=420,
        )
        if build_res.returncode != 0:
            err = (build_res.stderr or build_res.stdout or "build_static.py 失敗").strip().splitlines()[-1]
            return {"ok": False, "error": f"打包失敗：{err}"}

        subprocess.run(["git", "-C", BASE_DIR, "add", "docs/"], check=True, timeout=30)
        diff_res = subprocess.run(["git", "-C", BASE_DIR, "diff", "--cached", "--quiet"])
        if diff_res.returncode == 0:
            return {"ok": True, "message": "docs/ 已經是最新狀態，無需重複上傳"}

        msg = f"chore: update static snapshot from local ({datetime.now().strftime('%Y-%m-%d %H:%M')})"
        subprocess.run(["git", "-C", BASE_DIR, "commit", "-m", msg], check=True, capture_output=True, text=True, timeout=30)
        push_res = subprocess.run(
            ["git", "-C", BASE_DIR, "push", "origin", "main"],
            capture_output=True, text=True, timeout=120,
        )
        if push_res.returncode != 0:
            err = (push_res.stderr or push_res.stdout or "git push 失敗").strip().splitlines()[-1]
            return {"ok": False, "error": f"推送 GitHub 失敗（請先確認 GitHub Desktop/終端機已登入）：{err}"}
        return {"ok": True, "message": "✅ 已打包並上傳至 GitHub！約 1~2 分鐘後線上版會同步更新"}
    except Exception as e:
        return {"ok": False, "error": str(e)}
    finally:
        PUBLISH_LOCK.release()


class TwStockDeskHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=STATIC_DIR, **kwargs)

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/api/watchlist":
            self._send_json({"watchlist": DEFAULT_WATCHLIST})
            return

        if parsed.path == "/api/market-chips":
            self._send_json(fetch_tw_market_chips())
            return

        if parsed.path == "/api/new-highs":
            qs = urllib.parse.parse_qs(parsed.query)
            try:
                years = float(qs.get("years", ["1"])[0])
            except Exception:
                years = 1.0
            extra = [s.strip() for s in qs.get("extra", [""])[0].split(",") if s.strip()]
            self._send_json(scan_new_highs(years=years, extra_symbols=extra))
            return

        if parsed.path == "/api/validate":
            qs = urllib.parse.parse_qs(parsed.query)
            symbol = qs.get("symbol", [""])[0].strip()
            result = validate_tw_stock(symbol)
            self._send_json(result)
            return

        if parsed.path == "/api/stock":
            qs = urllib.parse.parse_qs(parsed.query)
            symbol = qs.get("symbol", ["2850"])[0].strip()
            refresh = qs.get("refresh", ["0"])[0] == "1"
            bundle = get_stock_bundle(symbol, force_refresh=refresh)
            self._send_json(bundle)
            return

        if parsed.path == "/api/publish":
            self._send_json(publish_to_github())
            return

        if parsed.path == "/":
            self.path = "/index.html"

        super().do_GET()

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/api/publish":
            self._send_json(publish_to_github())
            return
        self._send_json({"error": "Not found"}, status=404)

    def _send_json(self, obj: dict, status: int = 200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        pass


class ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


if __name__ == "__main__":
    os.makedirs(STATIC_DIR, exist_ok=True)
    os.makedirs(DATA_DIR, exist_ok=True)
    server = ThreadingHTTPServer(("127.0.0.1", PORT), TwStockDeskHandler)
    print(f"台股日K與基本面看盤系統已啟動：http://127.0.0.1:{PORT}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.server_close()
