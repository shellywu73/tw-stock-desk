#!/bin/zsh
set -e

cd /Users/shelly/.gemini/antigravity/scratch/tw-stock-desk

echo "=========================================="
echo "  台股看盤室 - 一鍵打包並上傳至 GitHub"
echo "=========================================="

echo "[1/4] 先同步遠端最新進度 (git pull)..."
git pull --no-rebase -X theirs origin main || echo "⚠ 同步遠端略過，繼續使用本機分支"

echo "[2/4] 執行 build_static.py 抓取盤後資料並打包 docs/..."
python3 build_static.py

echo "[3/4] 檢查靜態檔案是否有更新..."
git add docs/
if git diff --cached --quiet; then
  echo "ℹ docs/ 沒有新的資料變動，無需上傳。"
else
  COMMIT_MSG="chore: update static snapshot from local ($(date '+%Y-%m-%d %H:%M'))"
  git commit -m "$COMMIT_MSG"
  echo "[4/4] 推送至 GitHub (git push)..."
  git push origin main
  echo "✅ 上傳完成！約 1~2 分鐘後 GitHub Pages 線上版就會更新。"
fi

echo ""
echo "按 Enter 鍵關閉視窗..."
read -r
