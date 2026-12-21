# 台股日週月 K 線與基本面盤後看盤系統 (`tw-stock-desk`) — AI 交接技術手冊

> 本手冊專為後續接手開發的 AI 或工程師設計，完整記錄專案架構、API 規格、資料來源、踩坑經驗與待辦規劃。

---

## 1. 專案總覽與啟動方式

- **專案路徑**：`/Users/shelly/.gemini/antigravity/scratch/tw-stock-desk`
- **執行環境**：macOS / Python 3.9+（**完全使用 Python 標準函式庫，無需 `pip install` 任何套件**）
- **預設埠口**：`8766`（可透過環境變數 `PORT` 覆寫）
- **啟動指令**（務必在有正常網路的環境執行，不可在無網沙盒執行，否則會退回離線範例資料）：
  ```bash
  python3 /Users/shelly/.gemini/antigravity/scratch/tw-stock-desk/server.py
  ```
- **瀏覽器開啟**：`http://127.0.0.1:8766`
- *(註：同目錄下的 `/Users/shelly/.gemini/antigravity/scratch/capital-desk` [Port 8765] 為另一套獨立的即時股票/期貨看盤原型，使用 TradingView Lightweight Charts 並預留永豐金 Shioaji 純報價模組，與本專案互不干涉。)*

---

## 2. 檔案結構

```text
/Users/shelly/.gemini/antigravity/scratch/tw-stock-desk/
├── server.py                      # 後端 HTTP 伺服器、外部資料爬蟲與快取邏輯
├── build_static.py                # GitHub Pages 靜態打包腳本（同步 shioaji-data、掃描創高、產出 docs/）
├── HANDOFF.md                     # 本交接手冊
├── .github/workflows/
│   └── update-pages.yml           # GitHub Actions 每日盤後自動更新靜態版排程
├── data/                          # 本機 JSON 快取目錄（已列入 .gitignore，不上傳公開 GitHub）
│   ├── cache.json                 # 個股 K 線與基本面當日快取
│   ├── stock_names.json           # 台股代號 -> 繁體中文名稱對照表（3,208 檔）
│   ├── market_chips_history.json  # 大盤三大法人、融資券與維持率歷史紀錄
│   ├── highs_cache.json           # 全市場 ~1968 檔 X 年前高與當日價格快取
│   ├── eps_cache.json             # 創高個股最新單季 EPS 快取
│   └── shioaji-data/              # Sinotrade/shioaji-data 公開歷史財報庫本機同步
├── docs/                          # GitHub Pages 靜態網站發布目錄（由 build_static.py 產出）
│   ├── index.html / styles.css / app.js  # IS_STATIC = true 之靜態前端
│   └── api/                       # 靜態 JSON（fund_all.json、new-highs-*.json、market-chips.json、stock/*.json）
└── static/
    ├── index.html                 # 頁面結構（整合 ECharts 5.5.1 & html2canvas 1.4.1 CDN）
    ├── styles.css                 # 白底研究報表風格樣式、紅漲綠跌配色、可收合側欄與手機版 RWD
    └── app.js                     # 前端核心：ECharts、均線扣抵、多組自選、拖拉、截圖與靜態模式相容
```

---

## 3. 後端 API 規格 (`server.py`)

| Endpoint | 方法 | 說明 |
| :--- | :--- | :--- |
| `/api/watchlist` | `GET` | 回傳預設自選股清單 (`DEFAULT_WATCHLIST`)。 |
| `/api/validate?symbol=XXXX` | `GET` | **代碼與中文股名防呆驗證**：支援輸入**中文股名**（經 `resolve_tw_name_to_symbol()` 反查 `stock_names.json`）、台股 4~6 碼（查 `.TW` / `.TWO`）或美股英文代碼，並帶回繁體中文名稱。 |
| `/api/stock?symbol=XXXX&refresh=0\|1` | `GET` | 回傳個股完整資料：`daily`（含 `open, high, low, close, ao, ah, al, ac, volume`）、`fundamentals`（`quarterly`, `yearly`, `monthly`）以及新鮮度欄位 `expectedDate`, `latestDate`, `isStale`。支援 `^TWII` 加權指數與美股。 |
| `/api/market-chips` | `GET` | 回傳大盤三大法人買賣超（外資、投信、自營商、合計）、融資融券增減與餘額、**大盤融資維持率（不含 `00` 開頭 ETF）**，以及近半年歷史列表 `history`。 |
| `/api/new-highs?years=1&extra=...` | `GET` | **全市場創 X 年新高掃描**：抓取全台股上市櫃所有普通股（約 1,968 檔，**不過濾成交量或熱門度**），找出今日盤中最高價 `>=` 過去 X 年最高價的個股，並補抓每檔最新單季 EPS 與 `市/櫃` 市場別；背景執行 `prewarm_hits()` 預先快取命中的個股 K 線。 |

---

## 4. 外部資料源與關鍵踩坑紀錄（接手必讀）

1. **台股個股 K 線與除權息還原**：
   - 主資料源：Yahoo Finance `v8/finance/chart`（`range=5y`），同時讀取 `adjclose` 計算還原係數 `ratio = adjclose / close`，產生 `ao, ah, al, ac` 供「還原日K/週K/月K」使用。
   - **重要修正（加權指數 & 上櫃延遲問題）**：Yahoo 的 `^TWII` 與 `.TWO`（如 `6245.TWO` 立端）有時會落後一個交易日，且 TWSE OpenAPI `STOCK_DAY_ALL` 偶爾也未即時更新至今日。因此：
     - `^TWII` 透過 `fetch_twse_taiex_current_month()` 合併證交所 `MI_5MINS_HIST`。
     - 上市股合併 `twse.com.tw/exchangeReport/STOCK_DAY`。
     - 上市／上櫃皆會透過 `get_cached_tw_quote()` 合併 TWSE `STOCK_DAY_ALL` / TPEx `tpex_mainboard_daily_close_quotes` 的當日資料，且嚴格檢查報價內的 `Date` 欄位是否等於應有交易日（`q_is_today`），**絕不拿舊日期覆蓋新資料**。
2. **資料新鮮度檢查 (`get_expected_tw_date`)**：
   - K 線基準：平日 `14:00` 後預期為當日，之前為前一交易日；週末為週五。若不足則回傳 `isStale: true`，前端標題旁顯示紅色警示標籤 `#staleBadge`。
   - 創高掃描基準：平日 `18:00` 後預期為當日。若落後則回傳 `isStale: true`，右側顯示 `#newHighStaleBanner`。
3. **FinMind 財報與大盤籌碼**：
   - **中文股名**：`TaiwanStockInfo` 快取於 `data/stock_names.json`。
   - **月營收**：`TaiwanStockMonthRevenue` 計算 `MoM` 與 `YoY`。
   - **季別與年度 EPS / 業外佔稅前比%**：`TaiwanStockFinancialStatements` 取 `EPS`、`TotalNonoperatingIncomeAndExpense`（業外收支）、`PreTaxIncome`（稅前淨利）。
     - 業外佔稅前比% 公式：`業外收支 ÷ |稅前淨利| × 100%`（僅在缺少 `PreTaxIncome` 時才退回稅後淨利）。
     - 季別顯示「今年度所有季度 ＋ 上年度所有季度」，並逐季計算當年度 `累積EPS`（如 `Q3 = Q1+Q2+Q3`）。
   - **三大法人 (`BFI82U`) 字串判斷陷阱**：TWSE 回傳列包含 `外資及陸資(不含外資自營商)`，因字串內含 `自營商` 三字，**判斷時必須先檢查 `"外資" in name`，再檢查 `"自營商" in name`**，否則外資金額會被算進自營商。
   - **FinMind 融資金額單位陷阱**：`TaiwanStockTotalMarginPurchaseShortSale` 的 `MarginPurchaseMoney` 單位是「**元**」，須除以 `100_000_000` 才是億元（TWSE `MI_MARGN` 則是「仟元」，須除以 `100_000`）。

---

## 5. 前端已實作功能 (`static/app.js`)

1. **三欄式可收合與可調整寬度介面**：
   - **左側多組自選清單**：支援新增／重新命名／刪除多組自選群組，個股支援 **HTML5 拖拉調整排序** 與 `↑/↓/✕`，左側寬度可拖曳 `#leftResizer` 調整（存於 `localStorage`）。
   - **中央 ECharts K 線圖**：
     - 支援 **日K / 週K / 月K**，**在已選中的按鈕上再按一次即切換為「還原日K / 還原週K / 還原月K」**。
     - 支援滑鼠滾輪縮放、空白處左鍵拖曳往回拉看歷史價格、底部扁平無曲線拉條（`dataZoom slider`）、**`⏭ 最新`** 跳回最新日期（鎖定目前可視根數 `visibleSpan`，切換不同股票時也維持相同區間大小）。
     - 支援 **`#klineVolResizer`** 手動上下拖拉調整 K 線與成交量高度比例。
     - 十字查價線對齊**收盤價**並於右側 Y 軸顯示黑底收盤價標籤；左上角 `#maReadoutBar` 隨游標即時顯示 MA 數值、`↑/↓` 趨勢與 `(扣抵值)`；K 線底部邊框以同色系**小三角形 (`▲`)** 標示目前可視最新日之均線扣抵位置。
     - 標題旁提供可收合 **`📊 今日數據`** 資訊條（顯示開/高/低/收/漲跌幅/總量）。
   - **右側面板（支援 `#rightResizer` 左右拖拉寬度）** 三種模式切換：
     1. **個股基本面**：兩年季別（含 `累積EPS` 與 `業外佔稅前比%`）、5 年年度、近期月營收。
     2. **`📊 大盤籌碼`**：左圖自動切為 **加權指數 (`^TWII`)**，右欄顯示近 3～6 個月三大法人與信用交易/維持率（兩表皆有獨立捲軸與中間 `#chipsMidResizer` 調整高度），**滑鼠移至右側任一日期列，左圖同步跳出該日十字查價線**。
     3. **`🚀 創高掃描`**：依年份（`0.5/1/2/3/5 年`）掃描全市場 ~1,968 檔，已掃描年份結果會暫存於 `state.newHighCache` 秒切不重掃；表格含 **`單季EPS`**、**`市/櫃`** 小標籤與 **`總量(張)`**，總量 `< 500 張` 自動集中於下方並標註 **`量少`**；若有個股資料日期落後預期交易日，上方警告條會**直接點名**，表格名稱旁亦顯示紅色 **`舊MM/DD`** 標籤；右側提供 **`📋 複製`** 與 **`⬇ 下載`**（自動命名為 `MM-DD_X年新高.png`）。
   - **上方工具列 `⬇ 匯出圖卡`**：使用 `html2canvas` 匯出無空白的乾淨 PNG（右側有開啟時一併匯出，大盤模式僅截可視日期列）。
   - **手機版響應式設計 (RWD)**：寬度 `<= 820px` 時自動切換為行動排版，頂部選項整併進 `⚙ 選項 ▾` 下拉選單，底部提供分頁導覽列（優先檢視基本面／創高掃描，並可切換 K 線／大盤籌碼／自選股）。

---

## 6. GitHub Pages 靜態化與自動化 (`build_static.py`)

為達成「**完全 0 元、電腦關機也能用手機隨時看盤**」，已實作 **GitHub Actions + GitHub Pages** 雙軌架構：
- **不影響本機開發**：本機 `server.py` 與 `static/` 維持即時抓取模式。
- **全市場 1,996 檔歷史基本面（免撞 FinMind 限流）**：`build_static.py` 自動同步 [`Sinotrade/shioaji-data`](https://github.com/Sinotrade/shioaji-data) 至 `data/shioaji-data/`，讀取 `v1/tw/financials/json/<code>.json`（含 `monthly_revenue` 與 `statements.income_quarter` / `income_ytd`），並以 TWSE／TPEx OpenAPI 補上最新一期，輸出全市場 `docs/api/fund_all.json`。
- **主流股與創高股打包**：掃描 `0.5 / 1 / 2 / 3 / 5` 年新高（`docs/api/new-highs-*.json`），並將預設自選、產業龍頭、成交量前 100 名、成交金額前 100 名與創高股之 K 線與財報輸出至 `docs/api/stock/*.json`。
- **自選股隱私隔離**：靜態版使用使用者瀏覽器 `localStorage` 儲存自訂清單，不將個人自選股寫入公開 GitHub 倉庫；靜態版亦支援中文股名反查 `docs/api/index.json`。
