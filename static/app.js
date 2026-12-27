(() => {
  const GROUPS_KEY = "tw_stock_desk_groups_v1";
  const LEGACY_KEY = "tw_stock_desk_watchlist_v1";
  const PANEL_STATE_KEY = "tw_stock_desk_panels_v1";
  const IS_STATIC = false; // build_static.py 會於 docs/app.js 自動設為 true

  const DEFAULT_GROUPS = [
    {
      id: "g_core",
      name: "核心觀察",
      stocks: [
        { symbol: "2850", name: "新產" },
        { symbol: "2330", name: "台積電" },
        { symbol: "2317", name: "鴻海" },
        { symbol: "2454", name: "聯發科" },
      ],
    },
    {
      id: "g_fin",
      name: "金融存股",
      stocks: [
        { symbol: "2881", name: "富邦金" },
        { symbol: "2882", name: "國泰金" },
        { symbol: "2891", name: "中信金" },
      ],
    },
    {
      id: "g_etf",
      name: "ETF / 航運",
      stocks: [
        { symbol: "0050", name: "元大台灣50" },
        { symbol: "2603", name: "長榮" },
      ],
    },
  ];

  const state = {
    groups: [],
    activeGroupId: "g_core",
    activeSymbol: "^TWII",
    rightMode: "stock", // "stock" | "chips" | "newhighs"
    marketMode: false, // 是否處於「大盤籌碼 + 加權指數」模式
    searchedMeta: null, // 臨時搜尋但不加入自選的股票資訊
    period: "day", // day | week | month
    adjusted: false, // false = 非還原, true = 還原權息
    rangePreset: "4m", // 3m | 4m | 6m | 1y | all | custom
    dateStart: "",
    dateEnd: "",
    visibleSpan: null, // 記住目前 K 線可視根數，切換個股時維持相同區間大小
    klineRatio: 72,    // K線圖佔畫布高度百分比 (可拖拉調整)
    enabledMAs: { 5: false, 10: false, 20: false, 60: true, 120: false, 240: false },
    currentBundle: null,
    chartDates: [],
    currentBars: [],
    currentMaMap: {},
    currentEndIdx: 0,
    currentBarsLen: 0,
    marketChipsData: null,
    staticFundAll: null, // 靜態版全市場基本面總表快取
    newHighCache: {}, // 依年份暫存已掃描完成的創新高結果，切換年份時秒切不重掃
    chipsDays: 65,
    leftOpen: true,
    rightOpen: true,
    todayBarOpen: false,
    groupModalMode: "create", // create | rename
  };

  let chart = null;
  const $ = (id) => document.getElementById(id);

  function showToast(msg, type = "info") {
    const box = $("toastContainer");
    if (!box) return;
    const el = document.createElement("div");
    el.className = `toast ${type === "error" ? "toast-error" : type === "success" ? "toast-success" : ""}`;
    el.textContent = msg;
    box.appendChild(el);
    setTimeout(() => el.remove(), 3800);
  }

  async function validateStock(code) {
    if (IS_STATIC) {
      try {
        const res = await fetch("./api/index.json");
        const idx = await res.json();
        const syms = idx.symbols || {};
        if (syms[code]) {
          return { valid: true, symbol: code, name: syms[code] };
        }
        // 支援中文名稱反查（精確優先，其次包含）
        const entries = Object.entries(syms);
        const exact = entries.find(([, nm]) => nm === code);
        if (exact) return { valid: true, symbol: exact[0], name: exact[1] };
        const partial = entries.find(([, nm]) => nm && nm.includes(code));
        if (partial) return { valid: true, symbol: partial[0], name: partial[1] };
        return { valid: false, symbol: code, error: `靜態版未收錄「${code}」（僅收錄預設自選與創高股）` };
      } catch (_) {
        return { valid: false, symbol: code, error: "無法讀取靜態清單" };
      }
    }
    const res = await fetch(`/api/validate?symbol=${encodeURIComponent(code)}`);
    return await res.json();
  }

  function updateAddCurrentButton() {
    if (state.marketMode || state.activeSymbol === "^TWII") {
      $("btnAddCurrentToGroup").classList.add("hidden");
      return;
    }
    const group = getActiveGroup();
    const inGroup = group && group.stocks.some((s) => s.symbol === state.activeSymbol);
    $("btnAddCurrentToGroup").classList.toggle("hidden", !!inGroup);
  }

  function getActiveGroup() {
    return state.groups.find((g) => g.id === state.activeGroupId) || state.groups[0];
  }

  function getStockMeta(sym) {
    if (sym === "^TWII") return { symbol: "^TWII", name: "加權指數" };
    for (const g of state.groups) {
      const found = g.stocks.find((s) => s.symbol === sym);
      if (found) return found;
    }
    if (state.searchedMeta && state.searchedMeta.symbol === sym) {
      return state.searchedMeta;
    }
    return { symbol: sym, name: sym };
  }

  function saveGroups() {
    localStorage.setItem(GROUPS_KEY, JSON.stringify({ groups: state.groups, activeGroupId: state.activeGroupId }));
  }

  function savePanelState() {
    localStorage.setItem(PANEL_STATE_KEY, JSON.stringify({ leftOpen: state.leftOpen, rightOpen: state.rightOpen }));
  }

  function applyPanelState() {
    $("leftSidebar").classList.toggle("collapsed", !state.leftOpen);
    $("leftResizer").classList.toggle("hidden", !state.leftOpen);
    $("rightSidebar").classList.toggle("collapsed", !state.rightOpen);
    $("rightResizer").classList.toggle("hidden", !state.rightOpen);
    $("btnToggleLeft").classList.toggle("active-panel", state.leftOpen);
    $("btnToggleRight").classList.toggle("active-panel", state.rightOpen);
    $("btnToggleRight").textContent = state.rightOpen ? "基本面 ▸" : "◂ 基本面";
    $("todayQuoteBar").classList.toggle("hidden", !state.todayBarOpen);
    $("btnToggleTodayBar").classList.toggle("active-panel", state.todayBarOpen);
  }

  function renderGroupSelect() {
    const sel = $("groupSelect");
    sel.innerHTML = "";
    state.groups.forEach((g) => {
      const opt = document.createElement("option");
      opt.value = g.id;
      opt.textContent = `${g.name} (${g.stocks.length})`;
      sel.appendChild(opt);
    });
    sel.value = state.activeGroupId;
    $("btnDeleteGroup").disabled = state.groups.length <= 1;
  }

  function renderStockList() {
    const group = getActiveGroup();
    const list = $("stockList");
    list.innerHTML = "";
    if (!group) return;

    if (!group.stocks.length) {
      list.innerHTML = `<div style="padding:16px;text-align:center;color:var(--text-muted);font-size:12px">此清單尚無股票，請從上方輸入代碼加入</div>`;
      return;
    }

    let dragSrcIdx = null;
    group.stocks.forEach((item, idx) => {
      const row = document.createElement("div");
      row.className = `stock-item ${item.symbol === state.activeSymbol ? "active" : ""}`;
      row.draggable = true;
      row.innerHTML = `
        <div class="stock-item-info">
          <span class="drag-grip" title="拖拉調整順序">⋮⋮</span>
          <span class="stock-item-code">${item.symbol}</span>
          <span class="stock-item-name">${item.name}</span>
        </div>
        <div class="stock-item-actions">
          <button class="item-act-btn" data-up="${idx}" title="上移">↑</button>
          <button class="item-act-btn" data-dn="${idx}" title="下移">↓</button>
          <button class="item-act-btn" data-del="${idx}" title="從此清單移除">✕</button>
        </div>
      `;

      row.addEventListener("dragstart", (e) => {
        dragSrcIdx = idx;
        row.classList.add("dragging");
        e.dataTransfer.effectAllowed = "move";
        e.dataTransfer.setData("text/plain", String(idx));
      });
      row.addEventListener("dragover", (e) => {
        e.preventDefault();
        e.dataTransfer.dropEffect = "move";
        if (dragSrcIdx !== null && dragSrcIdx !== idx) {
          row.classList.add("drag-over");
        }
      });
      row.addEventListener("dragleave", () => {
        row.classList.remove("drag-over");
      });
      row.addEventListener("drop", (e) => {
        e.preventDefault();
        row.classList.remove("drag-over");
        if (dragSrcIdx === null || dragSrcIdx === idx) return;
        const [moved] = group.stocks.splice(dragSrcIdx, 1);
        group.stocks.splice(idx, 0, moved);
        dragSrcIdx = null;
        saveGroups();
        renderStockList();
      });
      row.addEventListener("dragend", () => {
        dragSrcIdx = null;
        list.querySelectorAll(".stock-item").forEach((el) => el.classList.remove("dragging", "drag-over"));
      });

      row.addEventListener("click", (e) => {
        if (e.target.dataset.up !== undefined) {
          if (idx > 0) {
            [group.stocks[idx - 1], group.stocks[idx]] = [group.stocks[idx], group.stocks[idx - 1]];
            saveGroups();
            renderStockList();
          }
          return;
        }
        if (e.target.dataset.dn !== undefined) {
          if (idx < group.stocks.length - 1) {
            [group.stocks[idx + 1], group.stocks[idx]] = [group.stocks[idx], group.stocks[idx + 1]];
            saveGroups();
            renderStockList();
          }
          return;
        }
        if (e.target.dataset.del !== undefined) {
          const removed = group.stocks[idx].symbol;
          group.stocks.splice(idx, 1);
          saveGroups();
          renderGroupSelect();
          renderStockList();
          if (state.activeSymbol === removed && group.stocks.length > 0) {
            selectStock(group.stocks[0].symbol);
          }
          return;
        }
        selectStock(item.symbol);
      });

      list.appendChild(row);
    });
  }

  function toIsoDate(slashDate) {
    return slashDate.replace(/\//g, "-");
  }

  function getIsoWeekKey(slashDate) {
    const [y, m, d] = slashDate.split("/").map(Number);
    const dt = new Date(Date.UTC(y, m - 1, d));
    const dayNum = dt.getUTCDay() || 7;
    dt.setUTCDate(dt.getUTCDate() + 4 - dayNum);
    const yearStart = new Date(Date.UTC(dt.getUTCFullYear(), 0, 1));
    const weekNo = Math.ceil(((dt - yearStart) / 86400000 + 1) / 7);
    return `${dt.getUTCFullYear()}-W${String(weekNo).padStart(2, "0")}`;
  }

  function aggregateBars(dailyBars, period) {
    if (period === "day") return dailyBars;
    const buckets = new Map();
    dailyBars.forEach((b) => {
      const key = period === "week" ? getIsoWeekKey(b.date) : b.date.slice(0, 7);
      if (!buckets.has(key)) {
        buckets.set(key, {
          date: b.date,
          open: b.open,
          high: b.high,
          low: b.low,
          close: b.close,
          volume: b.volume,
        });
      } else {
        const cur = buckets.get(key);
        cur.date = b.date;
        cur.high = Math.max(cur.high, b.high);
        cur.low = Math.min(cur.low, b.low);
        cur.close = b.close;
        cur.volume += b.volume;
      }
    });
    return Array.from(buckets.values());
  }

  function applyDatePreset(dailyBars, preset) {
    if (!dailyBars.length || preset === "custom") return;
    const firstIso = toIsoDate(dailyBars[0].date);
    const lastIso = toIsoDate(dailyBars[dailyBars.length - 1].date);
    const endDt = new Date(`${lastIso}T00:00:00`);
    const startDt = new Date(endDt);

    if (preset === "3m") startDt.setMonth(startDt.getMonth() - 3);
    else if (preset === "4m") startDt.setMonth(startDt.getMonth() - 4);
    else if (preset === "6m") startDt.setMonth(startDt.getMonth() - 6);
    else if (preset === "1y") startDt.setFullYear(startDt.getFullYear() - 1);
    else if (preset === "all") startDt.setTime(new Date(`${firstIso}T00:00:00`).getTime());

    const startIso = startDt.toISOString().slice(0, 10);
    state.dateStart = startIso < firstIso ? firstIso : startIso;
    state.dateEnd = lastIso;
    $("dateStart").value = state.dateStart;
    $("dateEnd").value = state.dateEnd;
  }

  function calcMA(bars, period) {
    const out = [];
    let sum = 0;
    for (let i = 0; i < bars.length; i++) {
      sum += bars[i].close;
      if (i >= period) sum -= bars[i - period].close;
      out.push(i >= period - 1 ? Number((sum / period).toFixed(2)) : null);
    }
    return out;
  }

  function fmtNum(val, dec = 2) {
    if (val === null || val === undefined || Number.isNaN(val)) return "--";
    return Number(val).toLocaleString("en-US", {
      minimumFractionDigits: dec,
      maximumFractionDigits: dec,
    });
  }

  function colorClass(val) {
    if (val > 0) return "pos";
    if (val < 0) return "neg";
    return "";
  }

  function formatSigned(val, dec = 1) {
    if (val === null || val === undefined || Number.isNaN(val)) return "--";
    const num = Number(val);
    const sign = num > 0 ? "+" : "";
    return `${sign}${num.toFixed(dec)}`;
  }

  async function loadStock(sym, forceRefresh = false) {
    let bundle = null;
    if (IS_STATIC) {
      const res = await fetch(`./api/stock/${encodeURIComponent(sym)}.json`);
      if (res.ok) {
        bundle = await res.json();
      } else {
        if (!state.staticFundAll) {
          const fRes = await fetch("./api/fund_all.json");
          if (fRes.ok) state.staticFundAll = await fRes.json();
        }
        const ent = state.staticFundAll && state.staticFundAll[sym];
        if (!ent) {
          showToast(`靜態快照尚未收錄「${sym}」`, "error");
          return;
        }
        const q = ent.quote || {};
        const bars = q.close
          ? [{ date: q.date || "--", open: q.open || q.close, high: q.high || q.close, low: q.low || q.close, close: q.close, volume: q.volume || 0 }]
          : [];
        bundle = {
          symbol: sym,
          updatedAt: q.date || "--",
          isStale: false,
          daily: { source: "全市場基本面收錄（無歷史K線）", name: ent.name, bars },
          fundamentals: {
            source: "證交所/櫃買 OpenAPI",
            quarterly: ent.quarterly || [],
            yearly: [],
            monthly: ent.monthly || [],
          },
        };
      }
    } else {
      const url = `/api/stock?symbol=${encodeURIComponent(sym)}&refresh=${forceRefresh ? "1" : "0"}`;
      const res = await fetch(url);
      bundle = await res.json();
    }
    state.currentBundle = bundle;

    // 若沒有手動設定股名或為英文名稱且後端有回傳中文名稱，自動更新名稱
    if (bundle.daily && bundle.daily.name) {
      const serverName = bundle.daily.name.replace(".TW", "").replace(".TWO", "").trim();
      const hasChinese = /[\u4e00-\u9fff]/.test(serverName);
      let updated = false;
      state.groups.forEach((g) => {
        const s = g.stocks.find((x) => x.symbol === sym);
        if (s && (s.name === sym || (hasChinese && !/[\u4e00-\u9fff]/.test(s.name)))) {
          s.name = serverName;
          updated = true;
        }
      });
      if (serverName && serverName !== sym) {
        if (!state.searchedMeta || state.searchedMeta.symbol !== sym || hasChinese) {
          state.searchedMeta = { symbol: sym, name: serverName };
        }
      }
      if (updated) {
        saveGroups();
        renderStockList();
      }
    }

    renderFundamentals(bundle);
    if (state.rangePreset !== "custom" && bundle.daily && bundle.daily.bars) {
      applyDatePreset(bundle.daily.bars, state.rangePreset);
    }
    renderChart(bundle);
  }

  function setRightView(mode) {
    state.rightMode = mode;
    state.marketMode = mode === "chips";
    $("stockFundView").classList.toggle("hidden", mode !== "stock");
    $("marketChipsView").classList.toggle("hidden", mode !== "chips");
    $("newHighsView").classList.toggle("hidden", mode !== "newhighs");
    $("btnToggleChips").classList.toggle("active-panel", mode === "chips");
    $("btnToggleNewHighs").classList.toggle("active-panel", mode === "newhighs");
    $("btnCopyNewHighs").classList.toggle("hidden", mode !== "newhighs");
    $("btnDownloadNewHighs").classList.toggle("hidden", mode !== "newhighs");
    $("rightPanelTitle").textContent =
      mode === "chips" ? "大盤籌碼 (今日＆歷史)" : mode === "newhighs" ? "創 X 年新高排行" : "基本面數據";
  }

  async function selectStock(sym, opts = {}) {
    if (sym !== "^TWII" && state.rightMode === "chips" && !opts.keepRightView) {
      setRightView("stock");
    }
    state.activeSymbol = sym;
    renderStockList();
    updateAddCurrentButton();
    await loadStock(sym, false);
  }

  function renderFundamentals(bundle) {
    const fund = bundle.fundamentals || {};

    const emptyMsg = fund.source === "美股暫無台股財報" ? "美股暫不適用台股財報格式" : "暫無資料";

    $("tbodyQuarterly").innerHTML = (fund.quarterly || []).length
      ? fund.quarterly
          .map(
            (r) => `
        <tr>
          <td>${r.period}</td>
          <td class="num ${colorClass(r.eps)}">${fmtNum(r.eps, 2)}</td>
          <td class="num ${colorClass(r.cumEps)}">${r.cumEps !== undefined ? fmtNum(r.cumEps, 2) : "--"}</td>
          <td class="num ${colorClass(r.nonOp)}">${fmtNum(r.nonOp, Math.abs(r.nonOp) >= 100 ? 0 : 1)}</td>
          <td class="num ${colorClass(r.nonOpPct)}">${r.nonOpPct !== undefined ? `${formatSigned(r.nonOpPct, 1)}%` : "--"}</td>
        </tr>
      `
          )
          .join("")
      : `<tr><td colspan="5" style="color:var(--text-muted);text-align:center">${emptyMsg}</td></tr>`;

    $("tbodyYearly").innerHTML = (fund.yearly || []).length
      ? fund.yearly
          .map(
            (r) => `
        <tr>
          <td>${r.period}</td>
          <td class="num ${colorClass(r.eps)}">${fmtNum(r.eps, 2)}</td>
          <td class="num ${colorClass(r.nonOp)}">${fmtNum(r.nonOp, Math.abs(r.nonOp) >= 100 ? 0 : 1)}</td>
          <td class="num ${colorClass(r.nonOpPct)}">${r.nonOpPct !== undefined ? `${formatSigned(r.nonOpPct, 1)}%` : "--"}</td>
        </tr>
      `
          )
          .join("")
      : `<tr><td colspan="4" style="color:var(--text-muted);text-align:center">${emptyMsg}</td></tr>`;

    $("tbodyMonthly").innerHTML = (fund.monthly || []).length
      ? fund.monthly
          .map(
            (r) => `
        <tr>
          <td>${r.period}</td>
          <td class="num pos">${fmtNum(r.rev, 0)}</td>
          <td class="num ${colorClass(r.mom)}">${formatSigned(r.mom, 1)}</td>
          <td class="num ${colorClass(r.yoy)}">${formatSigned(r.yoy, 1)}</td>
        </tr>
      `
          )
          .join("")
      : `<tr><td colspan="4" style="color:var(--text-muted);text-align:center">${emptyMsg}</td></tr>`;

    const kSrc = bundle.daily ? bundle.daily.source : "--";
    const fSrc = fund.source || "--";
    $("dataSourceInfo").textContent = `資料來源：${kSrc} / ${fSrc}`;
    $("updatedAtInfo").textContent = `盤後更新：${bundle.updatedAt || "--"}`;
  }

  function renderChart(bundle) {
    const rawDaily = (bundle.daily && bundle.daily.bars) || [];
    if (!rawDaily.length) return;

    const dailyBars = state.adjusted
      ? rawDaily.map((b) => ({
          date: b.date,
          open: b.ao ?? b.open,
          high: b.ah ?? b.high,
          low: b.al ?? b.low,
          close: b.ac ?? b.close,
          volume: b.volume,
        }))
      : rawDaily;

    const allBars = aggregateBars(dailyBars, state.period);
    const maPeriods = [5, 10, 20, 60, 120, 240];
    const maMap = {};
    maPeriods.forEach((p) => {
      maMap[p] = calcMA(allBars, p);
    });

    let startIdx;
    let endIdx;
    if (state.visibleSpan !== null && state.rangePreset !== "custom") {
      endIdx = allBars.length - 1;
      startIdx = Math.max(0, endIdx - state.visibleSpan);
    } else {
      const startIso = state.dateStart || toIsoDate(allBars[0].date);
      const endIso = state.dateEnd || toIsoDate(allBars[allBars.length - 1].date);

      startIdx = allBars.findIndex((b) => toIsoDate(b.date) >= startIso);
      if (startIdx < 0) startIdx = Math.max(0, allBars.length - 20);
      endIdx = allBars.length - 1;
      for (let i = allBars.length - 1; i >= 0; i--) {
        if (toIsoDate(allBars[i].date) <= endIso) {
          endIdx = i;
          break;
        }
      }
      if (endIdx < startIdx) {
        startIdx = Math.max(0, allBars.length - 20);
        endIdx = allBars.length - 1;
      }
      state.visibleSpan = endIdx - startIdx;
    }

    const meta = getStockMeta(state.activeSymbol);
    const periodName = { day: "日K線", week: "週K線", month: "月K線" }[state.period] || "日K線";
    const adjPrefix = state.adjusted ? "還原" : "";
    $("stockHeading").textContent = `${meta.name} ( ${meta.symbol} ) ${adjPrefix}${periodName}`;
    $("dateRangeLabel").textContent = `${allBars[startIdx].date} ~ ${allBars[endIdx].date}`;

    // 資料新鮮度檢查（14:00 收盤後未更新至應有交易日則跳出明顯警告）
    const staleEl = $("staleBadge");
    if (bundle.isStale) {
      staleEl.textContent = `⚠ 尚未更新至 ${bundle.expectedDate}（目前僅至 ${bundle.latestDate}）`;
      staleEl.classList.remove("hidden");
    } else {
      staleEl.classList.add("hidden");
    }

    // 更新今日開高低收、成交總量與漲跌幅列
    const latestDay = dailyBars[dailyBars.length - 1];
    const prevDay = dailyBars.length > 1 ? dailyBars[dailyBars.length - 2] : latestDay;
    const dayChg = latestDay.close - prevDay.close;
    const dayPct = prevDay.close ? (dayChg / prevDay.close) * 100 : 0;
    const dayCls = colorClass(dayChg);
    const daySign = dayChg > 0 ? "+" : "";
    $("todayQuoteBar").innerHTML = `
      <span class="tq-item">最新 (${latestDay.date})</span>
      <span class="tq-item">開<strong>${fmtNum(latestDay.open, 2)}</strong></span>
      <span class="tq-item">高<strong>${fmtNum(latestDay.high, 2)}</strong></span>
      <span class="tq-item">低<strong>${fmtNum(latestDay.low, 2)}</strong></span>
      <span class="tq-item">收<strong class="${dayCls}">${fmtNum(latestDay.close, 2)}</strong></span>
      <span class="tq-item">漲跌<strong class="${dayCls}">${daySign}${dayChg.toFixed(2)} (${daySign}${dayPct.toFixed(2)}%)</strong></span>
      <span class="tq-item">總量<strong>${latestDay.volume.toLocaleString()} 張</strong></span>
    `;

    const dates = allBars.map((b) => b.date);
    state.chartDates = dates;
    state.currentBars = allBars;
    state.currentMaMap = maMap;
    state.currentEndIdx = endIdx;
    state.currentBarsLen = allBars.length;

    const maConfigs = [
      { period: 5, data: maMap[5], color: "#d97706" },
      { period: 10, data: maMap[10], color: "#0ea5e9" },
      { period: 20, data: maMap[20], color: "#9333ea" },
      { period: 60, data: maMap[60], color: "#2563eb" },
      { period: 120, data: maMap[120], color: "#db2777" },
      { period: 240, data: maMap[240], color: "#0f766e" },
    ];

    const renderMaReadout = (idx) => {
      const bar = $("maReadoutBar");
      if (!bar) return;
      const items = [];
      maConfigs.forEach((cfg) => {
        if (!state.enabledMAs[cfg.period]) return;
        const val = cfg.data[idx];
        const prev = idx > 0 ? cfg.data[idx - 1] : null;
        const isUp = val !== null && prev !== null && val >= prev;
        const arrow = val !== null && prev !== null ? (isUp ? "↑" : "↓") : "";
        const arrowClr = isUp ? "#dc2626" : "#15803d";
        const dIdx = idx - (cfg.period - 1);
        const dTxt = dIdx >= 0 ? ` <span class="ma-deduct-sub">(扣${allBars[dIdx].close.toFixed(1)})</span>` : "";
        items.push(
          `<span class="ma-readout-item" style="color:${cfg.color}">${cfg.period}MA ${val !== null ? val.toFixed(1) : "--"} <span style="color:${arrowClr}">${arrow}</span>${dTxt}</span>`
        );
      });
      bar.innerHTML = items.join("");
    };
    state.renderMaReadout = renderMaReadout;
    renderMaReadout(endIdx);
    const ohlc = allBars.map((b) => [b.open, b.close, b.low, b.high]);
    const volumes = allBars.map((b) => ({
      value: b.volume,
      itemStyle: {
        color: b.close > b.open ? "#dc2626" : b.close < b.open ? "#15803d" : "#334155",
      },
    }));

    const latestVol = allBars[endIdx].volume;
    const latestUp = allBars[endIdx].close >= allBars[endIdx].open;

    const buildMarkPoints = (sIdx, eIdx) => {
      let mx = sIdx;
      let mn = sIdx;
      for (let i = sIdx; i <= eIdx; i++) {
        if (allBars[i].high > allBars[mx].high) mx = i;
        if (allBars[i].low < allBars[mn].low) mn = i;
      }
      const pts = [
        { name: "最高", coord: [mx, allBars[mx].high], value: allBars[mx].high.toFixed(1), label: { position: "top", distance: 4 } },
        { name: "最低", coord: [mn, allBars[mn].low], value: allBars[mn].low.toFixed(1), label: { position: "bottom", distance: 4 } },
      ];
      const chartH = chart ? chart.getHeight() : ($("klineChart").clientHeight || 500);
      const bottomPx = Math.round(20 + chartH * (state.klineRatio / 100));
      maConfigs.forEach((cfg) => {
        if (!state.enabledMAs[cfg.period]) return;
        const deductIdx = eIdx - (cfg.period - 1);
        if (deductIdx >= sIdx && deductIdx <= eIdx) {
          pts.push({
            name: `扣${cfg.period}`,
            xAxis: deductIdx,
            y: bottomPx,
            symbol: "triangle",
            symbolSize: [10, 7],
            symbolOffset: [0, -3],
            itemStyle: { color: cfg.color },
            label: { show: false },
          });
        }
      });
      return pts;
    };
    state.buildMarkPoints = buildMarkPoints;

    const maSeriesList = [];
    maConfigs.forEach((cfg) => {
      if (!state.enabledMAs[cfg.period]) return;
      maSeriesList.push({
        name: `${cfg.period}MA`,
        type: "line",
        xAxisIndex: 0,
        yAxisIndex: 0,
        data: cfg.data,
        smooth: false,
        showSymbol: false,
        silent: true,
        tooltip: { show: false },
        lineStyle: { width: 1.5, color: cfg.color },
        itemStyle: { color: cfg.color },
      });
    });

    const klineMarkPoints = buildMarkPoints(startIdx, endIdx);

    const series = [
      {
        name: "K線",
        type: "candlestick",
        xAxisIndex: 0,
        yAxisIndex: 0,
        data: ohlc,
        itemStyle: {
          color: "#dc2626",
          color0: "#15803d",
          borderColor: "#dc2626",
          borderColor0: "#15803d",
        },
        markPoint: {
          symbol: "circle",
          symbolSize: 1,
          label: {
            color: "#0f172a",
            fontWeight: 700,
            fontSize: 12,
            backgroundColor: "rgba(255,255,255,0.8)",
            padding: [1, 3],
          },
          data: klineMarkPoints,
        },
      },
      {
        name: "成交量",
        type: "bar",
        xAxisIndex: 1,
        yAxisIndex: 1,
        data: volumes,
        barWidth: "68%",
      },
      ...maSeriesList,
    ];

    if (!chart) {
      const container = $("klineChart");
      chart = echarts.init(container);
      new ResizeObserver(() => {
        if (chart) chart.resize();
      }).observe(container);

      chart.on("updateAxisPointer", (event) => {
        if (!event || !event.axesInfo || !event.axesInfo.length) return;
        const xInfo = event.axesInfo.find((a) => a.axisDim === "x");
        if (!xInfo || xInfo.value === undefined) return;
        const bar = state.currentBars[xInfo.value];
        if (bar) {
          if (state.renderMaReadout) state.renderMaReadout(xInfo.value);
          // 讓水平十字準線與右邊 Y 軸標籤對齊該根 K 棒的收盤價
          chart.setOption({
            yAxis: [{ axisPointer: { value: bar.close, status: "show" } }, {}],
          });
        }
      });

      chart.on("globalout", () => {
        if (state.renderMaReadout) state.renderMaReadout(state.currentEndIdx);
      });

      chart.on("datazoom", () => {
        const opt = chart.getOption();
        if (!opt || !opt.dataZoom || !opt.dataZoom[0]) return;
        const dz = opt.dataZoom[0];
        const xData = opt.xAxis[0].data || [];
        if (!xData.length) return;
        const sIdx = Math.max(0, dz.startValue !== undefined ? Math.round(dz.startValue) : Math.floor((dz.start / 100) * (xData.length - 1)));
        const eIdx = Math.min(xData.length - 1, dz.endValue !== undefined ? Math.round(dz.endValue) : Math.ceil((dz.end / 100) * (xData.length - 1)));
        state.visibleSpan = Math.max(5, eIdx - sIdx);
        state.currentEndIdx = eIdx;
        if (state.renderMaReadout) state.renderMaReadout(eIdx);
        if (xData[sIdx] && xData[eIdx]) {
          $("dateRangeLabel").textContent = `${xData[sIdx]} ~ ${xData[eIdx]}`;
        }
        // 更新目前可視區間最高/最低點與最新日(eIdx)均線扣抵三角形
        if (state.buildMarkPoints) {
          chart.setOption({
            series: [{ markPoint: { data: state.buildMarkPoints(sIdx, eIdx) } }],
          });
        }
      });
    }

    const option = {
      animation: false,
      backgroundColor: "#ffffff",
      dataZoom: [
        {
          type: "inside",
          xAxisIndex: [0, 1],
          startValue: startIdx,
          endValue: endIdx,
          minValueSpan: 10,
          zoomOnMouseWheel: true,
          moveOnMouseMove: true,
          moveOnMouseWheel: false,
        },
        {
          type: "slider",
          xAxisIndex: [0, 1],
          startValue: startIdx,
          endValue: endIdx,
          minValueSpan: 10,
          bottom: 2,
          height: 12,
          borderColor: "#cbd5e1",
          fillerColor: "rgba(37, 99, 235, 0.16)",
          handleStyle: { color: "#2563eb" },
          dataBackground: { lineStyle: { opacity: 0 }, areaStyle: { opacity: 0 } },
          selectedDataBackground: { lineStyle: { opacity: 0 }, areaStyle: { opacity: 0 } },
          showDetail: false,
        },
      ],
      tooltip: {
        trigger: "axis",
        axisPointer: { type: "cross", lineStyle: { color: "#94a3b8", width: 1 } },
        backgroundColor: "rgba(255,255,255,0.96)",
        borderColor: "#cbd5e1",
        textStyle: { color: "#0f172a", fontSize: 12 },
        formatter: (params) => {
          if (!params || !params.length) return "";
          const idx = params[0].dataIndex;
          const b = allBars[idx];
          if (!b) return "";
          const prevClose = idx > 0 ? allBars[idx - 1].close : b.open;
          const chg = b.close - prevClose;
          const pct = prevClose ? (chg / prevClose) * 100 : 0;
          const sign = chg > 0 ? "+" : "";
          const clr = chg > 0 ? "#dc2626" : chg < 0 ? "#15803d" : "#334155";
          return `
            <div style="font-weight:700;margin-bottom:4px">${b.date}</div>
            <div>開：<b>${b.open}</b> &nbsp; 高：<b>${b.high}</b></div>
            <div>低：<b>${b.low}</b> &nbsp; 收：<b style="color:${clr}">${b.close}</b></div>
            <div>漲跌：<b style="color:${clr}">${sign}${chg.toFixed(2)} (${sign}${pct.toFixed(2)}%)</b></div>
            <div>量：<b>${b.volume.toLocaleString()} 張</b></div>
          `;
        },
      },
      axisPointer: {
        link: [{ xAxisIndex: "all" }],
      },
      legend: { show: false },
      grid: [
        { left: 6, right: window.innerWidth <= 820 ? 44 : 54, top: 20, height: `${state.klineRatio}%`, show: true, borderColor: "#334155", borderWidth: 1 },
        { left: 6, right: window.innerWidth <= 820 ? 44 : 54, top: `${state.klineRatio + 5}%`, height: `${Math.max(10, 88 - state.klineRatio)}%`, show: true, borderColor: "#334155", borderWidth: 1 },
      ],
      xAxis: [
        {
          type: "category",
          gridIndex: 0,
          data: dates,
          boundaryGap: true,
          axisLine: { lineStyle: { color: "#334155" } },
          axisTick: { show: false },
          axisLabel: { show: false },
          splitLine: { show: true, lineStyle: { color: "#f1f5f9" } },
        },
        {
          type: "category",
          gridIndex: 1,
          data: dates,
          boundaryGap: true,
          axisLine: { lineStyle: { color: "#334155" } },
          axisTick: { show: true },
          axisLabel: {
            color: "#334155",
            fontSize: 11,
            formatter: (val, index) => {
              if (index === 0) return val.slice(2, 7);
              if (index === dates.length - 1) return val.slice(5);
              const prevMonth = dates[index - 1].slice(5, 7);
              const curMonth = val.slice(5, 7);
              return curMonth !== prevMonth ? curMonth : "";
            },
          },
          splitLine: { show: true, lineStyle: { color: "#f1f5f9" } },
        },
      ],
      yAxis: [
        {
          scale: true,
          gridIndex: 0,
          position: "right",
          axisLine: { show: false },
          axisTick: { show: false },
          axisLabel: { color: "#334155", fontSize: 11, formatter: (v) => v.toFixed(1) },
          axisPointer: {
            show: true,
            label: {
              show: true,
              backgroundColor: "#0f172a",
              color: "#ffffff",
              fontWeight: 700,
              fontSize: 11,
              formatter: (p) => Number(p.value).toFixed(1),
            },
          },
          splitLine: { show: true, lineStyle: { color: "#f1f5f9" } },
        },
        {
          scale: true,
          gridIndex: 1,
          position: "right",
          splitNumber: 2,
          axisLine: { show: false },
          axisTick: { show: false },
          axisLabel: { color: "#334155", fontSize: 11, formatter: (v) => (v > 0 ? v.toLocaleString() : "") },
          axisPointer: { show: false },
          splitLine: { show: true, lineStyle: { color: "#f1f5f9" } },
        },
      ],
      graphic: [
        {
          type: "text",
          left: 18,
          top: `${state.klineRatio + 6}%`,
          style: { text: "成交量(張)", fill: "#475569", font: "12px PingFang TC, Microsoft JhengHei, sans-serif" },
        },
        {
          type: "text",
          right: 64,
          top: `${state.klineRatio + 6}%`,
          style: {
            text: `${latestVol.toLocaleString()} 張`,
            fill: latestUp ? "#dc2626" : "#15803d",
            font: "bold 12px PingFang TC, Microsoft JhengHei, sans-serif",
          },
        },
      ],
      series,
    };

    chart.setOption(option, true);
  }

  function bindEvents() {
    // Left / Right Panel Collapse Toggles
    const toggleLeft = () => {
      state.leftOpen = !state.leftOpen;
      applyPanelState();
      savePanelState();
    };
    const toggleRight = () => {
      state.rightOpen = !state.rightOpen;
      applyPanelState();
      savePanelState();
    };
    $("btnToggleLeft").addEventListener("click", toggleLeft);
    $("btnCollapseLeft").addEventListener("click", toggleLeft);
    $("btnToggleRight").addEventListener("click", toggleRight);
    $("btnCollapseRight").addEventListener("click", toggleRight);

    $("btnToggleTodayBar").addEventListener("click", () => {
      state.todayBarOpen = !state.todayBarOpen;
      applyPanelState();
      localStorage.setItem("tw_stock_desk_today_bar", state.todayBarOpen ? "1" : "0");
    });

    // 左右拖拉調整左側自選清單寬度
    const leftResizer = $("leftResizer");
    const leftPane = $("leftSidebar");
    let isLeftDragging = false;
    leftResizer.addEventListener("mousedown", (e) => {
      if (!state.leftOpen) return;
      isLeftDragging = true;
      leftResizer.classList.add("dragging");
      leftPane.classList.add("resizing");
      document.body.style.cursor = "col-resize";
      e.preventDefault();
    });
    window.addEventListener("mousemove", (e) => {
      if (!isLeftDragging) return;
      const shellRect = document.querySelector(".report-sheet").getBoundingClientRect();
      const newWidth = Math.min(420, Math.max(180, e.clientX - shellRect.left));
      leftPane.style.width = `${newWidth}px`;
      leftPane.style.minWidth = `${newWidth}px`;
    });
    window.addEventListener("mouseup", () => {
      if (!isLeftDragging) return;
      isLeftDragging = false;
      leftResizer.classList.remove("dragging");
      leftPane.classList.remove("resizing");
      document.body.style.cursor = "";
      localStorage.setItem("tw_stock_desk_left_width", leftPane.style.width);
    });

    // 左右拖拉調整右側基本面面板寬度
    const resizer = $("rightResizer");
    const rightPane = $("rightSidebar");
    let isDragging = false;
    resizer.addEventListener("mousedown", (e) => {
      if (!state.rightOpen) return;
      isDragging = true;
      resizer.classList.add("dragging");
      rightPane.classList.add("resizing");
      document.body.style.cursor = "col-resize";
      e.preventDefault();
    });
    window.addEventListener("mousemove", (e) => {
      if (!isDragging) return;
      const shellRect = document.querySelector(".report-sheet").getBoundingClientRect();
      const newWidth = Math.min(540, Math.max(240, shellRect.right - e.clientX));
      rightPane.style.width = `${newWidth}px`;
      rightPane.style.minWidth = `${newWidth}px`;
    });
    window.addEventListener("mouseup", () => {
      if (!isDragging) return;
      isDragging = false;
      resizer.classList.remove("dragging");
      rightPane.classList.remove("resizing");
      document.body.style.cursor = "";
      localStorage.setItem("tw_stock_desk_right_width", rightPane.style.width);
    });

    // Group Select
    $("groupSelect").addEventListener("change", (e) => {
      state.activeGroupId = e.target.value;
      saveGroups();
      renderGroupSelect();
      renderStockList();
      updateAddCurrentButton();
      const group = getActiveGroup();
      if (group && group.stocks.length > 0) {
        selectStock(group.stocks[0].symbol);
      }
    });

    // Group Modal (Create / Rename)
    const closeGroupModal = () => $("groupModal").classList.add("hidden");
    $("btnNewGroup").addEventListener("click", () => {
      state.groupModalMode = "create";
      $("groupModalTitle").textContent = "新增自選清單";
      $("inputGroupName").value = "";
      $("groupModal").classList.remove("hidden");
      $("inputGroupName").focus();
    });
    $("btnRenameGroup").addEventListener("click", () => {
      const group = getActiveGroup();
      if (!group) return;
      state.groupModalMode = "rename";
      $("groupModalTitle").textContent = "重新命名清單";
      $("inputGroupName").value = group.name;
      $("groupModal").classList.remove("hidden");
      $("inputGroupName").focus();
    });
    $("btnCloseGroupModal").addEventListener("click", closeGroupModal);
    $("btnCancelGroupModal").addEventListener("click", closeGroupModal);
    $("btnConfirmGroupModal").addEventListener("click", () => {
      const name = $("inputGroupName").value.trim();
      if (!name) return;
      if (state.groupModalMode === "create") {
        const newId = `g_${Date.now()}`;
        state.groups.push({ id: newId, name, stocks: [] });
        state.activeGroupId = newId;
      } else {
        const group = getActiveGroup();
        if (group) group.name = name;
      }
      saveGroups();
      renderGroupSelect();
      renderStockList();
      closeGroupModal();
    });

    $("btnDeleteGroup").addEventListener("click", () => {
      if (state.groups.length <= 1) return;
      state.groups = state.groups.filter((g) => g.id !== state.activeGroupId);
      state.activeGroupId = state.groups[0].id;
      saveGroups();
      renderGroupSelect();
      renderStockList();
      const first = state.groups[0].stocks[0];
      if (first) selectStock(first.symbol);
    });

    // 搜尋個股（僅預覽看盤，不自動加入自選清單）
    const doSearch = async () => {
      const code = $("inputSearchCode").value.trim().toUpperCase();
      if (!code) {
        showToast("請輸入要搜尋的台股代碼", "error");
        return;
      }
      const btn = $("btnSearchStock");
      btn.disabled = true;
      btn.textContent = "查詢中...";
      try {
        const check = await validateStock(code);
        if (!check.valid) {
          showToast(check.error || `查無此股票代碼「${code}」`, "error");
          return;
        }
        state.searchedMeta = { symbol: check.symbol, name: check.name };
        $("inputSearchCode").value = "";
        await selectStock(check.symbol);
        if (window.innerWidth <= 820 && state.setMobileTab) {
          await state.setMobileTab("stock");
        }
      } finally {
        btn.disabled = false;
        btn.textContent = "搜尋";
      }
    };
    $("btnSearchStock").addEventListener("click", doSearch);
    $("inputSearchCode").addEventListener("keydown", (e) => {
      if (e.key === "Enter") doSearch();
    });

    // 將目前搜尋檢視中的股票加入左側目前清單
    $("btnAddCurrentToGroup").addEventListener("click", () => {
      const group = getActiveGroup();
      if (!group) return;
      const meta = getStockMeta(state.activeSymbol);
      if (!group.stocks.some((s) => s.symbol === meta.symbol)) {
        group.stocks.push({ symbol: meta.symbol, name: meta.name });
        saveGroups();
        renderGroupSelect();
        renderStockList();
        updateAddCurrentButton();
        showToast(`已將 ${meta.symbol} ${meta.name} 加入「${group.name}」`, "success");
      }
    });

    // Add Stock to Active Group (含防呆驗證)
    $("btnAddStock").addEventListener("click", async () => {
      const code = $("inputAddCode").value.trim().toUpperCase();
      const customName = $("inputAddName").value.trim();
      if (!code) {
        showToast("請輸入股票代碼", "error");
        return;
      }
      const btn = $("btnAddStock");
      btn.disabled = true;
      try {
        const check = await validateStock(code);
        if (!check.valid) {
          showToast(check.error || `查無此股票代碼「${code}」`, "error");
          return;
        }
        const finalName = customName || check.name || code;
        const group = getActiveGroup();
        if (group && !group.stocks.some((s) => s.symbol === check.symbol)) {
          group.stocks.push({ symbol: check.symbol, name: finalName });
          saveGroups();
          renderGroupSelect();
          showToast(`已加入 ${check.symbol} ${finalName}`, "success");
        }
        $("inputAddCode").value = "";
        $("inputAddName").value = "";
        await selectStock(check.symbol);
      } finally {
        btn.disabled = false;
      }
    });
    $("inputAddCode").addEventListener("keydown", (e) => {
      if (e.key === "Enter") $("btnAddStock").click();
    });

    $("btnResetGroups").addEventListener("click", () => {
      state.groups = JSON.parse(JSON.stringify(DEFAULT_GROUPS));
      state.activeGroupId = state.groups[0].id;
      saveGroups();
      renderGroupSelect();
      renderStockList();
      selectStock(state.groups[0].stocks[0].symbol);
    });

    // Period (日K / 週K / 月K：點一次非還原，再點一次切換為還原權息)
    const updatePeriodButtons = () => {
      const baseLabel = { day: "日K", week: "週K", month: "月K" };
      $("periodGroup").querySelectorAll(".period-btn").forEach((b) => {
        const p = b.dataset.period;
        const isActive = p === state.period;
        b.classList.toggle("active", isActive);
        b.classList.toggle("adjusted", isActive && state.adjusted);
        b.textContent = isActive && state.adjusted ? `還原${baseLabel[p]}` : baseLabel[p];
      });
    };

    $("periodGroup").addEventListener("click", (e) => {
      const btn = e.target.closest(".period-btn");
      if (!btn) return;
      const clicked = btn.dataset.period;
      if (state.period === clicked) {
        state.adjusted = !state.adjusted;
      } else {
        state.period = clicked;
        state.adjusted = false;
      }
      updatePeriodButtons();
      if (state.period === "week" && (state.rangePreset === "3m" || state.rangePreset === "4m")) {
        state.rangePreset = "1y";
        state.visibleSpan = null;
        $("rangeSelect").value = "1y";
        if (state.currentBundle) applyDatePreset(state.currentBundle.daily.bars, "1y");
      } else if (state.period === "month" && state.rangePreset !== "all" && state.rangePreset !== "custom") {
        state.rangePreset = "all";
        state.visibleSpan = null;
        $("rangeSelect").value = "all";
        if (state.currentBundle) applyDatePreset(state.currentBundle.daily.bars, "all");
      }
      if (state.currentBundle) renderChart(state.currentBundle);
    });

    $("rangeSelect").addEventListener("change", (e) => {
      state.rangePreset = e.target.value;
      if (state.currentBundle && state.rangePreset !== "custom") {
        state.visibleSpan = null;
        applyDatePreset(state.currentBundle.daily.bars, state.rangePreset);
        renderChart(state.currentBundle);
      }
    });

    const onCustomDateChange = () => {
      state.rangePreset = "custom";
      state.visibleSpan = null;
      $("rangeSelect").value = "custom";
      state.dateStart = $("dateStart").value;
      state.dateEnd = $("dateEnd").value;
      if (state.currentBundle) renderChart(state.currentBundle);
    };
    $("dateStart").addEventListener("change", onCustomDateChange);
    $("dateEnd").addEventListener("change", onCustomDateChange);

    // 跳到最新日期（維持目前區間天數不變）
    $("btnJumpLatest").addEventListener("click", () => {
      if (!chart || !state.currentBarsLen) return;
      const span = state.visibleSpan ?? 80;
      const newEnd = state.currentBarsLen - 1;
      const newStart = Math.max(0, newEnd - span);
      state.visibleSpan = newEnd - newStart;
      chart.dispatchAction({ type: "dataZoom", startValue: newStart, endValue: newEnd });
      if (state.chartDates[newStart] && state.chartDates[newEnd]) {
        $("dateRangeLabel").textContent = `${state.chartDates[newStart]} ~ ${state.chartDates[newEnd]}`;
      }
    });

    // MA 複選下拉選單
    const updateMaDropBtn = () => {
      const count = Object.values(state.enabledMAs).filter(Boolean).length;
      $("maDropdownBtn").textContent = `均線 MA (${count}) ▾`;
    };
    $("maDropdownBtn").addEventListener("click", (e) => {
      e.stopPropagation();
      $("maDropdownMenu").classList.toggle("hidden");
    });
    $("maDropdownMenu").addEventListener("click", (e) => e.stopPropagation());
    $("maDropdownMenu").querySelectorAll('input[type="checkbox"]').forEach((cb) => {
      cb.addEventListener("change", () => {
        const p = parseInt(cb.value, 10);
        state.enabledMAs[p] = cb.checked;
        updateMaDropBtn();
        if (state.currentBundle) renderChart(state.currentBundle);
      });
    });
    document.addEventListener("click", () => {
      $("maDropdownMenu").classList.add("hidden");
    });

    $("btnRefresh").addEventListener("click", async () => {
      const btn = $("btnRefresh");
      btn.disabled = true;
      btn.textContent = "更新中...";
      try {
        await loadStock(state.activeSymbol, true);
      } finally {
        btn.disabled = false;
        btn.textContent = "↻ 更新盤後資料";
      }
    });

    // 本機一鍵打包並上傳至 GitHub Pages（靜態線上版自動隱藏）
    const btnPublish = $("btnPublishPages");
    if (btnPublish) {
      if (IS_STATIC) {
        btnPublish.classList.add("hidden");
      } else {
        btnPublish.addEventListener("click", async () => {
          btnPublish.disabled = true;
          btnPublish.textContent = "⏳ 上傳中...";
          showToast("正在從本機打包全市場資料並上傳 GitHub（約需 1~3 分鐘）...");
          try {
            const res = await fetch("/api/publish", { method: "POST" });
            const data = await res.json();
            if (data.ok) {
              showToast(data.message || "✅ 已上傳至 GitHub Pages");
            } else {
              showToast(data.error || "上傳失敗", "error");
            }
          } catch (_) {
            showToast("上傳請求逾時或失敗，請檢查終端機狀態", "error");
          } finally {
            btnPublish.disabled = false;
            btnPublish.textContent = "☁ 上傳線上版";
          }
        });
      }
    }

    $("btnExportPng").addEventListener("click", async () => {
      if (!chart) return;
      const btn = $("btnExportPng");
      btn.disabled = true;
      btn.textContent = "匯出中...";
      try {
        // 建立無多餘空白的乾淨匯出容器
        const exportWrap = document.createElement("div");
        exportWrap.style.cssText =
          "position:fixed;left:-9999px;top:0;display:flex;align-items:flex-start;gap:16px;padding:16px;background:#ffffff;font-family:-apple-system,BlinkMacSystemFont,'PingFang TC','Microsoft JhengHei',sans-serif;";

        const chartCol = document.createElement("div");
        chartCol.style.cssText = "width:960px;display:flex;flex-direction:column;gap:6px;";

        const headerRow = document.createElement("div");
        headerRow.style.cssText = "display:flex;justify-content:space-between;align-items:baseline;padding:0 54px 0 10px;";
        headerRow.innerHTML = `
          <span style="font-size:18px;font-weight:700;color:#0f172a;">${$("stockHeading").textContent}</span>
          <span style="font-size:12px;color:#475569;">${$("dateRangeLabel").textContent}</span>
        `;

        const chartImg = document.createElement("img");
        chartImg.src = chart.getDataURL({ type: "png", pixelRatio: 2, backgroundColor: "#ffffff" });
        chartImg.style.cssText = "width:960px;height:auto;display:block;";

        const maClone = $("maReadoutBar").cloneNode(true);
        chartCol.appendChild(headerRow);
        chartCol.appendChild(maClone);
        chartCol.appendChild(chartImg);
        exportWrap.appendChild(chartCol);

        // 若右側基本面或籌碼面板有開啟，一併複製
        if (state.rightOpen) {
          const rightLive = $("rightSidebar");
          const rightClone = rightLive.cloneNode(true);
          const collapseBtn = rightClone.querySelector("#btnCollapseRight");
          if (collapseBtn) collapseBtn.remove();
          const chipsToolbar = rightClone.querySelector(".chips-toolbar");
          if (chipsToolbar) chipsToolbar.remove();

          if (state.rightMode === "chips") {
            // 大盤籌碼模式：只截目前畫面上看得到的日期列，保留捲軸可視範圍
            rightClone.style.cssText =
              `width:${rightLive.offsetWidth}px;height:${rightLive.offsetHeight}px;border-left:1px solid #e2e8f0;padding:10px 0 10px 14px;background:#ffffff;display:flex;flex-direction:column;gap:8px;overflow:hidden;`;
            const liveBoxes = rightLive.querySelectorAll(".chips-scroll-box");
            const cloneBoxes = rightClone.querySelectorAll(".chips-scroll-box");
            liveBoxes.forEach((lb, i) => {
              if (cloneBoxes[i]) {
                cloneBoxes[i].style.height = `${lb.clientHeight}px`;
                cloneBoxes[i].style.overflow = "hidden";
                cloneBoxes[i].scrollTop = lb.scrollTop;
              }
            });
          } else {
            // 個股基本面：完整展開所有欄位
            rightClone.style.cssText =
              "width:auto;min-width:390px;max-width:460px;height:auto;border-left:1px solid #e2e8f0;padding:4px 0 4px 16px;background:#ffffff;display:flex;flex-direction:column;gap:14px;overflow:visible;";
            rightClone.querySelectorAll(".fund-table-scroll").forEach((el) => {
              el.style.overflow = "visible";
              el.style.maxHeight = "none";
              el.style.height = "auto";
            });
          }
          exportWrap.appendChild(rightClone);
        }

        document.body.appendChild(exportWrap);
        const canvas = await html2canvas(exportWrap, { backgroundColor: "#ffffff", scale: 2 });
        exportWrap.remove();

        const a = document.createElement("a");
        a.href = canvas.toDataURL("image/png");
        a.download = `${state.activeSymbol}_${state.period}_report.png`;
        a.click();
        showToast("已匯出完整圖卡", "success");
      } finally {
        btn.disabled = false;
        btn.textContent = "⬇ 匯出圖卡";
      }
    });

    // 大盤籌碼模式 (點擊切換為加權指數 K 線 + 右側今日及歷史籌碼資料)
    const renderChipsTables = () => {
      const d = state.marketChipsData;
      if (!d) return;
      const history = (d.history || []).slice(0, state.chipsDays);
      const fmtYiCell = (v) => {
        if (v === null || v === undefined) return `<td class="num">--</td>`;
        const cls = colorClass(v);
        return `<td class="num ${cls}">${formatSigned(v, 1)}</td>`;
      };
      const fmtLotsCell = (v) => {
        if (v === null || v === undefined) return `<td class="num">--</td>`;
        const cls = colorClass(v);
        const sign = v > 0 ? "+" : "";
        return `<td class="num ${cls}">${sign}${v.toLocaleString()}</td>`;
      };

      $("tbodyChipsInst").innerHTML = history.length
        ? history
            .map((row) => {
              const inst = row.institutional || {};
              return `
                <tr data-date="${row.date}">
                  <td>${row.date.slice(5)}</td>
                  ${fmtYiCell(inst.foreign)}
                  ${fmtYiCell(inst.trust)}
                  ${fmtYiCell(inst.dealer)}
                  ${fmtYiCell(inst.total)}
                </tr>
              `;
            })
            .join("")
        : `<tr><td colspan="5" style="text-align:center;color:var(--text-muted)">暫無籌碼資料</td></tr>`;

      $("tbodyChipsMargin").innerHTML = history.length
        ? history
            .map((row) => {
              const mg = row.margin || {};
              const ratio =
                row.maintenanceRatioExEtf !== null && row.maintenanceRatioExEtf !== undefined
                  ? `${row.ratioEstimated ? "~" : ""}${row.maintenanceRatioExEtf.toFixed(1)}%`
                  : "--";
              return `
                <tr data-date="${row.date}">
                  <td>${row.date.slice(5)}</td>
                  ${fmtYiCell(mg.finChangeYi)}
                  ${fmtLotsCell(mg.shortChangeLots)}
                  <td class="num"><strong>${ratio}</strong></td>
                </tr>
              `;
            })
            .join("")
        : `<tr><td colspan="4" style="text-align:center;color:var(--text-muted)">暫無資料</td></tr>`;

      $("dataSourceInfo").textContent = `資料來源：${d.source || "證交所/FinMind"}`;
      $("updatedAtInfo").textContent = `最新日期：${d.date || "--"}（共 ${history.length} 日）`;
    };

    // 滑鼠移到右側大盤籌碼日期列時，左側加權指數 K 線同步跳出該日十字查價線
    const bindChipsHoverSync = (tbodyId) => {
      const tb = $(tbodyId);
      tb.addEventListener("mouseover", (e) => {
        if (!state.marketMode || !chart) return;
        const tr = e.target.closest("tr[data-date]");
        if (!tr) return;
        const idx = state.chartDates.indexOf(tr.dataset.date);
        if (idx >= 0) {
          chart.dispatchAction({ type: "showTip", seriesIndex: 0, dataIndex: idx });
        }
      });
      tb.addEventListener("mouseleave", () => {
        if (chart) chart.dispatchAction({ type: "hideTip" });
      });
    };
    bindChipsHoverSync("tbodyChipsInst");
    bindChipsHoverSync("tbodyChipsMargin");

    $("chipsRangeSelect").addEventListener("change", (e) => {
      state.chipsDays = parseInt(e.target.value, 10) || 65;
      renderChipsTables();
    });

    // 上下拖拉調整三大法人與信用交易兩表的高度
    const chipsResizer = $("chipsMidResizer");
    const chipsInstBox = $("chipsInstBox");
    let isChipsDragging = false;
    chipsResizer.addEventListener("mousedown", (e) => {
      isChipsDragging = true;
      chipsResizer.classList.add("dragging");
      document.body.style.cursor = "row-resize";
      e.preventDefault();
    });
    window.addEventListener("mousemove", (e) => {
      if (!isChipsDragging) return;
      const viewRect = $("marketChipsView").getBoundingClientRect();
      const newH = Math.min(viewRect.height - 160, Math.max(110, e.clientY - viewRect.top - 36));
      chipsInstBox.style.height = `${newH}px`;
    });
    window.addEventListener("mouseup", () => {
      if (!isChipsDragging) return;
      isChipsDragging = false;
      chipsResizer.classList.remove("dragging");
      document.body.style.cursor = "";
    });

    const renderMarketChipsHistory = async () => {
      $("tbodyChipsInst").innerHTML = `<tr><td colspan="5" style="text-align:center;color:var(--text-muted)">載入大盤籌碼中...</td></tr>`;
      $("tbodyChipsMargin").innerHTML = `<tr><td colspan="4" style="text-align:center;color:var(--text-muted)">載入中...</td></tr>`;
      try {
        const url = IS_STATIC ? "./api/market-chips.json" : "/api/market-chips";
        const res = await fetch(url);
        state.marketChipsData = await res.json();
        renderChipsTables();
      } catch (_) {
        $("tbodyChipsInst").innerHTML = `<tr><td colspan="5" style="text-align:center;color:var(--text-muted)">載入失敗</td></tr>`;
      }
    };

    $("btnToggleChips").addEventListener("click", async () => {
      if (state.rightMode !== "chips") {
        if (!state.rightOpen) {
          state.rightOpen = true;
          applyPanelState();
          savePanelState();
        }
        setRightView("chips");
        await Promise.all([selectStock("^TWII"), renderMarketChipsHistory()]);
      } else {
        setRightView("stock");
        const group = getActiveGroup();
        const fallbackSym = (group && group.stocks[0] && group.stocks[0].symbol) || "2850";
        await selectStock(fallbackSym);
      }
    });

    // 創 X 年新高掃描模式
    const renderNewHighResults = (data, years) => {
      const stocks = data.stocks || [];
      const LOW_VOL_THRESHOLD = 500;
      const normalVol = stocks.filter((s) => (s.volume || 0) >= LOW_VOL_THRESHOLD);
      const lowVol = stocks.filter((s) => (s.volume || 0) < LOW_VOL_THRESHOLD);

      const ms = data.marketStatus || null;
      const msText = ms
        ? `｜上市 ${ms.twseCount || 0} 檔(${ms.twseDate ? ms.twseDate.slice(5) : "無"}) / 上櫃 ${ms.tpexCount || 0} 檔(${ms.tpexDate ? ms.tpexDate.slice(5) : ms.tpexSource || "無"})`
        : "";
      $("newHighSummary").textContent = `${data.date} 掃描 ${data.scannedCount} 檔${msText}，共 ${stocks.length} 檔創 ${years} 年新高 (量少 ${lowVol.length} 檔)`;

      const staleStocks = stocks.filter((s) => s.date && data.expectedDate && s.date < data.expectedDate);
      const staleBanner = $("newHighStaleBanner");
      const mktIssues = [];
      if (ms && (!ms.twseCount || (data.expectedDate && ms.twseDate && ms.twseDate < data.expectedDate))) {
        mktIssues.push(`證交所上市總表(${ms.twseDate || "連線失敗"})`);
      }
      if (ms && (!ms.tpexCount || (data.expectedDate && ms.tpexDate && ms.tpexDate < data.expectedDate))) {
        mktIssues.push(`櫃買上櫃總表(${ms.tpexDate || ms.tpexSource || "連線失敗"})`);
      }
      if (data.isStale || mktIssues.length) {
        const staleNamesText = staleStocks.length
          ? `：${staleStocks.map((s) => `${s.symbol} ${s.name}(${s.date.slice(5)})`).join("、")}`
          : "";
        const mktWarnText = mktIssues.length ? `【${mktIssues.join("、")}尚未更新至 ${data.expectedDate}】` : "";
        staleBanner.textContent = `⚠ ${mktWarnText}資料尚未完全更新至 ${data.expectedDate}（目前最新為 ${data.date}，有 ${data.staleCount || staleStocks.length} 檔為舊資料${staleNamesText}），請稍後再按「開始掃描」！`;
        staleBanner.classList.remove("hidden");
      } else {
        staleBanner.classList.add("hidden");
      }

      const renderRow = (s, isLow) => {
        const mktShort = s.market === "上櫃" ? "櫃" : "市";
        const mktCls = s.market === "上櫃" ? "mkt-tag-tpex" : "mkt-tag-twse";
        const isRowStale = Boolean(s.date && data.expectedDate && s.date < data.expectedDate);
        const staleTag = isRowStale ? `<span class="low-vol-badge" style="background:#fee2e2;color:#b91c1c;border-color:#fca5a5" title="該檔資料日期為 ${s.date}">舊${s.date.slice(5)}</span>` : "";
        const epsHtml =
          s.latestEps !== null && s.latestEps !== undefined
            ? `<td class="num ${colorClass(s.latestEps)}" title="${s.epsPeriod || ""}">${fmtNum(s.latestEps, 2)}</td>`
            : `<td class="num" style="color:var(--text-muted)">--</td>`;
        return `
          <tr class="${isLow ? "low-vol-row" : ""}" data-sym="${s.symbol}" data-name="${s.name}" title="點擊於左圖檢視 ${s.symbol} ${s.name}">
            <td><strong>${s.symbol}</strong></td>
            <td>${s.name}<span class="mkt-tag-sm ${mktCls}">${mktShort}</span>${staleTag}</td>
            <td class="num">${s.close}</td>
            <td class="num ${colorClass(s.changePct)}">${formatSigned(s.changePct, 2)}%</td>
            ${epsHtml}
            <td class="num">${(s.volume || 0).toLocaleString()}${isLow ? `<span class="low-vol-badge">量少</span>` : ""}</td>
          </tr>
        `;
      };

      if (!stocks.length) {
        $("tbodyNewHighs").innerHTML = `<tr><td colspan="6" style="text-align:center;color:var(--text-muted)">今日無符合創 ${years} 年新高之個股</td></tr>`;
      } else {
        let html = normalVol.map((s) => renderRow(s, false)).join("");
        if (lowVol.length > 0) {
          html += `<tr class="low-vol-divider"><td colspan="6">⚠ 以下為成交量較少個股（總量 &lt; ${LOW_VOL_THRESHOLD} 張，共 ${lowVol.length} 檔）</td></tr>`;
          html += lowVol.map((s) => renderRow(s, true)).join("");
        }
        $("tbodyNewHighs").innerHTML = html;
      }
    };

    const runNewHighScan = async (forceRescan = false) => {
      const years = $("newHighYearsSelect").value;
      if (!forceRescan && state.newHighCache[years]) {
        renderNewHighResults(state.newHighCache[years], years);
        return;
      }
      const btn = $("btnRunNewHighScan");
      btn.disabled = true;
      btn.textContent = "掃描中...";
      $("newHighSummary").textContent = "正在掃描全市場上市櫃約 1,900+ 檔股票（首次建立快取約需 15~25 秒）...";
      $("tbodyNewHighs").innerHTML = `<tr><td colspan="6" style="text-align:center;color:var(--text-muted)">掃描中...</td></tr>`;
      try {
        const extraSyms = state.groups.flatMap((g) => g.stocks.map((s) => s.symbol)).filter((s) => /^\d/.test(s));
        const url = IS_STATIC
          ? `./api/new-highs-${encodeURIComponent(years)}.json`
          : `/api/new-highs?years=${encodeURIComponent(years)}&extra=${encodeURIComponent(extraSyms.join(","))}`;
        const res = await fetch(url);
        const data = await res.json();
        state.newHighCache[years] = data;
        renderNewHighResults(data, years);
      } catch (_) {
        $("newHighSummary").textContent = "掃描失敗，請稍後再試";
      } finally {
        btn.disabled = false;
        btn.textContent = "🔍 開始掃描";
      }
    };

    const renderNewHighsCanvas = async () => {
      const years = $("newHighYearsSelect").value;
      const wrap = document.createElement("div");
      wrap.style.cssText =
        "position:fixed;left:-9999px;top:0;width:540px;padding:16px;background:#ffffff;font-family:-apple-system,BlinkMacSystemFont,'PingFang TC','Microsoft JhengHei',sans-serif;";
      const titleEl = document.createElement("div");
      titleEl.style.cssText = "font-size:16px;font-weight:700;color:#0f172a;margin-bottom:4px;";
      titleEl.textContent = `台股創 ${years} 年新高排行`;
      const subEl = document.createElement("div");
      subEl.style.cssText = "font-size:12px;color:#475569;margin-bottom:10px;";
      subEl.textContent = $("newHighSummary").textContent;

      const tblClone = $("newHighsView").querySelector(".chips-scroll-box").cloneNode(true);
      tblClone.style.cssText = "overflow:visible;height:auto;max-height:none;border:1px solid #e2e8f0;border-radius:6px;padding:4px 8px;";

      wrap.appendChild(titleEl);
      wrap.appendChild(subEl);
      wrap.appendChild(tblClone);
      document.body.appendChild(wrap);

      const canvas = await html2canvas(wrap, { backgroundColor: "#ffffff", scale: 2 });
      wrap.remove();
      return canvas;
    };

    // 按鈕 1：僅複製圖片到剪貼簿（不下載）
    $("btnCopyNewHighs").addEventListener("click", async () => {
      if (typeof html2canvas !== "function") return;
      const btn = $("btnCopyNewHighs");
      btn.disabled = true;
      btn.textContent = "複製中...";
      try {
        const canvas = await renderNewHighsCanvas();
        if (navigator.clipboard && window.ClipboardItem) {
          const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/png"));
          if (blob) {
            await navigator.clipboard.write([new ClipboardItem({ "image/png": blob })]);
            showToast("已將創新高圖卡複製到剪貼簿", "success");
            return;
          }
        }
        showToast("此瀏覽器不支援剪貼簿圖片寫入，請改用「下載」按鈕", "error");
      } catch (_) {
        showToast("複製到剪貼簿失敗，請確認瀏覽器剪貼簿權限", "error");
      } finally {
        btn.disabled = false;
        btn.textContent = "📋 複製";
      }
    });

    // 按鈕 2：僅下載圖卡，自動命名為「幾月幾日_X年新高.png」
    $("btnDownloadNewHighs").addEventListener("click", async () => {
      if (typeof html2canvas !== "function") return;
      const btn = $("btnDownloadNewHighs");
      btn.disabled = true;
      btn.textContent = "下載中...";
      try {
        const years = $("newHighYearsSelect").value;
        const yrMap = { "0.5": "半年", "1": "一年", "2": "二年", "3": "三年", "5": "五年" };
        const yrLabel = yrMap[years] || `${years}年`;
        const cachedDate = (state.newHighCache[years] && state.newHighCache[years].date) || "";
        const mmdd = cachedDate
          ? cachedDate.slice(5).replace("/", "-")
          : `${String(new Date().getMonth() + 1).padStart(2, "0")}-${String(new Date().getDate()).padStart(2, "0")}`;
        const fileName = `${mmdd}_${yrLabel}新高.png`;

        const canvas = await renderNewHighsCanvas();
        const a = document.createElement("a");
        a.href = canvas.toDataURL("image/png");
        a.download = fileName;
        a.click();
        showToast(`已下載 ${fileName}`, "success");
      } finally {
        btn.disabled = false;
        btn.textContent = "⬇ 下載";
      }
    });

    $("btnToggleNewHighs").addEventListener("click", async () => {
      if (state.rightMode !== "newhighs") {
        if (!state.rightOpen) {
          state.rightOpen = true;
          applyPanelState();
          savePanelState();
        }
        setRightView("newhighs");
        const years = $("newHighYearsSelect").value;
        if (state.newHighCache[years]) {
          renderNewHighResults(state.newHighCache[years], years);
        } else if (!$("tbodyNewHighs").children.length) {
          await runNewHighScan(false);
        }
      } else {
        setRightView("stock");
      }
    });
    $("btnRunNewHighScan").addEventListener("click", () => runNewHighScan(true));
    $("newHighYearsSelect").addEventListener("change", () => runNewHighScan(false));
    $("tbodyNewHighs").addEventListener("click", async (e) => {
      const tr = e.target.closest("tr[data-sym]");
      if (!tr) return;
      const sym = tr.dataset.sym;
      const nm = tr.dataset.name || sym;
      state.searchedMeta = { symbol: sym, name: nm };
      if (window.innerWidth <= 820) {
        await selectStock(sym, { keepRightView: false });
        setMobileTab("chart");
      } else {
        await selectStock(sym, { keepRightView: true });
      }
    });

    // 手機版底部 4 分頁切換 & ⚙ 選項下拉選單
    const setMobileTab = async (tab) => {
      state.mobileTab = tab;
      document.body.classList.remove("mobile-tab-stock", "mobile-tab-newhighs", "mobile-tab-chart", "mobile-tab-chips");
      if (window.innerWidth <= 820) {
        document.body.classList.add(`mobile-tab-${tab}`);
      }
      $("mobileBottomTabs").querySelectorAll(".m-tab").forEach((b) => {
        b.classList.toggle("active", b.dataset.mtab === tab);
      });

      if (tab === "stock") {
        if (!state.rightOpen) {
          state.rightOpen = true;
          applyPanelState();
        }
        setRightView("stock");
        if (state.activeSymbol === "^TWII") {
          const g = getActiveGroup();
          await selectStock((g && g.stocks[0] && g.stocks[0].symbol) || "2330");
        }
      } else if (tab === "newhighs") {
        if (!state.rightOpen) {
          state.rightOpen = true;
          applyPanelState();
        }
        setRightView("newhighs");
        const years = $("newHighYearsSelect").value;
        if (state.newHighCache[years]) {
          renderNewHighResults(state.newHighCache[years], years);
        } else if (!$("tbodyNewHighs").children.length) {
          await runNewHighScan(false);
        }
      } else if (tab === "chips") {
        if (!state.rightOpen) {
          state.rightOpen = true;
          applyPanelState();
        }
        setRightView("chips");
        await Promise.all([selectStock("^TWII"), renderMarketChipsHistory()]);
      } else if (tab === "chart") {
        setTimeout(() => chart && chart.resize(), 60);
      }
    };
    state.setMobileTab = setMobileTab;

    $("mobileBottomTabs").addEventListener("click", (e) => {
      const btn = e.target.closest(".m-tab");
      if (!btn) return;
      setMobileTab(btn.dataset.mtab);
    });

    // 手機版 ⚙ 選項 ▾ 下拉選單同步
    $("btnMobileTools").addEventListener("click", (e) => {
      e.stopPropagation();
      $("mobileToolsMenu").classList.toggle("hidden");
    });
    $("mobileToolsMenu").addEventListener("click", (e) => e.stopPropagation());
    document.addEventListener("click", () => {
      $("mobileToolsMenu").classList.add("hidden");
    });

    $("mobilePeriodRow").addEventListener("click", (e) => {
      const btn = e.target.closest(".period-btn");
      if (!btn) return;
      const targetDesktopBtn = $("periodGroup").querySelector(`[data-period="${btn.dataset.period}"]`);
      if (targetDesktopBtn) targetDesktopBtn.click();
      // 同步手機按鈕文字與樣式
      $("mobilePeriodRow").querySelectorAll(".period-btn").forEach((mb) => {
        const db = $("periodGroup").querySelector(`[data-period="${mb.dataset.period}"]`);
        if (db) {
          mb.className = db.className;
          mb.textContent = db.textContent;
        }
      });
    });

    $("mobileRangeSelect").addEventListener("change", (e) => {
      $("rangeSelect").value = e.target.value;
      $("rangeSelect").dispatchEvent(new Event("change"));
    });

    $("mobileMaGrid").querySelectorAll('input[type="checkbox"]').forEach((cb) => {
      cb.addEventListener("change", () => {
        const dcb = $("maDropdownMenu").querySelector(`input[value="${cb.value}"]`);
        if (dcb) {
          dcb.checked = cb.checked;
          dcb.dispatchEvent(new Event("change"));
        }
      });
    });

    $("btnMobileRefresh").addEventListener("click", () => {
      $("mobileToolsMenu").classList.add("hidden");
      $("btnRefresh").click();
    });
    $("btnMobileExport").addEventListener("click", () => {
      $("mobileToolsMenu").classList.add("hidden");
      $("btnExportPng").click();
    });

    // 拖拉調整 K 線與成交量高度比例
    const kvResizer = $("klineVolResizer");
    let isKvDragging = false;
    kvResizer.addEventListener("mousedown", (e) => {
      isKvDragging = true;
      kvResizer.classList.add("dragging");
      document.body.style.cursor = "row-resize";
      e.preventDefault();
    });
    window.addEventListener("mousemove", (e) => {
      if (!isKvDragging) return;
      const wrapRect = $("chartCanvasWrap").getBoundingClientRect();
      const pct = ((e.clientY - wrapRect.top) / wrapRect.height) * 100;
      state.klineRatio = Math.round(Math.min(80, Math.max(46, pct)));
      kvResizer.style.top = `${state.klineRatio + 2.5}%`;
      if (chart) {
        chart.setOption({
          grid: [
            { top: 20, height: `${state.klineRatio}%` },
            { top: `${state.klineRatio + 5}%`, height: `${Math.max(10, 88 - state.klineRatio)}%` },
          ],
          graphic: [
            { top: `${state.klineRatio + 6}%` },
            { top: `${state.klineRatio + 6}%` },
          ],
        });
      }
    });
    window.addEventListener("mouseup", () => {
      if (!isKvDragging) return;
      isKvDragging = false;
      kvResizer.classList.remove("dragging");
      document.body.style.cursor = "";
    });
  }

  async function bootstrap() {
    bindEvents();

    // Load Panel State (手機預設先收合左側自選股，直接看 K 線)
    const isMobile = window.innerWidth <= 820;
    if (isMobile) {
      state.leftOpen = false;
    }
    try {
      const pState = JSON.parse(localStorage.getItem(PANEL_STATE_KEY) || "{}");
      if (!isMobile && typeof pState.leftOpen === "boolean") state.leftOpen = pState.leftOpen;
      if (typeof pState.rightOpen === "boolean") state.rightOpen = pState.rightOpen;
    } catch (_) {}
    const savedLeftWidth = localStorage.getItem("tw_stock_desk_left_width");
    if (savedLeftWidth) {
      $("leftSidebar").style.width = savedLeftWidth;
      $("leftSidebar").style.minWidth = savedLeftWidth;
    }
    const savedWidth = localStorage.getItem("tw_stock_desk_right_width");
    if (savedWidth) {
      $("rightSidebar").style.width = savedWidth;
      $("rightSidebar").style.minWidth = savedWidth;
    }
    state.todayBarOpen = localStorage.getItem("tw_stock_desk_today_bar") === "1";
    applyPanelState();
    if (isMobile && state.setMobileTab) {
      document.body.classList.add("mobile-tab-chart");
    }

    // Load Multi-Group Watchlist (or migrate legacy)
    try {
      const saved = JSON.parse(localStorage.getItem(GROUPS_KEY) || "null");
      if (saved && Array.isArray(saved.groups) && saved.groups.length > 0) {
        state.groups = saved.groups;
        state.activeGroupId = saved.activeGroupId || saved.groups[0].id;
      }
    } catch (_) {}

    if (!state.groups.length) {
      state.groups = JSON.parse(JSON.stringify(DEFAULT_GROUPS));
      try {
        const legacy = JSON.parse(localStorage.getItem(LEGACY_KEY) || "null");
        if (Array.isArray(legacy) && legacy.length > 0) {
          state.groups[0].stocks = legacy.map((s) => ({ symbol: s.symbol, name: s.name }));
        }
      } catch (_) {}
      state.activeGroupId = state.groups[0].id;
      saveGroups();
    }

    renderGroupSelect();
    renderStockList();
    setRightMode("chips");
    await Promise.all([selectStock("^TWII"), renderMarketChipsHistory()]);
    if (isMobile && state.setMobileTab) {
      state.setMobileTab("chart");
    }
  }

  bootstrap();
})();
