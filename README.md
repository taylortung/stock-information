# stock-yt-bot（一綺聊股 YouTube 自動摘要機器人）

自動追蹤 YouTube 頻道「一綺聊股」的長片與已結束直播存檔，透過 Gemini API 產出結構化財經摘要，寫入 Notion 資料庫並推播到 LINE。

## 專案架構

- `main.py`：主程式，負責 RSS 讀取、防重複（`state.json`）、呼叫摘要與推播，支援 `--test-prev` 與 `--max`
- `config.py`：讀取環境變數 / `.env`
- `youtube_source.py`：抓頻道 RSS、`yt-dlp` 檢查片長與直播狀態、`youtube-transcript-api` 抓中文字幕
- `gemini_api.py`：雙軌制解析引擎（逐字稿優先 / 看片模式保底，長片分段並行處理）與模型備援機制
- `notion_api.py`：寫入 Notion 資料庫頁面
- `line_api.py`：推播摘要與 Notion 連結至 LINE
- `.github/workflows/run.yml`：GitHub Actions 定時排程（每 30 分鐘執行一次）

---

## GitHub Actions 雲端部署步驟

### 1. 建立 GitHub 倉庫並推送程式碼
1. 到 GitHub 建立一個新的倉庫（**建議設為 Private 私人倉庫**）。
2. 在本機專案資料夾執行以下指令推送程式碼（`.env` 與 `.venv` 已在 `.gitignore` 中排除，不會被上傳）：
   ```bash
   git init
   git add .
   git commit -m "init: stock-yt-bot"
   git branch -M main
   git remote add origin <你的倉庫網址>
   git push -u origin main
   ```

### 2. 設定 6 個 GitHub Secrets
進入倉庫的 **Settings → Secrets and variables → Actions → New repository secret**，依序新增以下 6 個變數（內容與本機 `.env` 相同）：

- `GEMINI_API_KEY`
- `NOTION_TOKEN`
- `NOTION_DB_ID`
- `LINE_TOKEN`
- `LINE_USER_ID`
- `YOUTUBE_CHANNEL_ID`

### 3. 開啟 Workflow 寫入權限（讓 `state.json` 能自動更新）
進入倉庫的 **Settings → Actions → General**，滑到最下方的 **Workflow permissions**：
- 選擇 **Read and write permissions**
- 點擊 **Save**

### 4. 手動觸發第一次執行
設定完成後，進入倉庫上方的 **Actions** 分頁：
1. 點選左側的 **stock-yt-bot**。
2. 點擊右側的 **Run workflow** 手動執行一次，確認可正常抓取影片、寫入 Notion、推播 LINE，並自動產生 `state.json` commit 回倉庫。
3. 之後系統就會依 `.github/workflows/run.yml` 設定，每 30 分鐘自動巡邏一次（首次執行預設最多處理最新 3 部影片，避免洗版）。

---

## 本機執行與測試指令

```powershell
# 測試模式：抓倒數第二部長片/直播存檔（不讀取也不寫入 state.json）
.\.venv\bin\python.exe -u main.py --test-prev

# 正常模式（預設單次最多處理 3 部新影片）
.\.venv\bin\python.exe -u main.py
```

## 注意事項
- **請勿將 `.env` 上傳到 GitHub**，所有密鑰在雲端一律透過 GitHub Secrets 注入。
- 若遇到某部影片在 GitHub 機房 IP 被 YouTube 擋下（例如要求登入驗證），可先觀察後續排程或再調整為透過 YouTube Data API 檢查影片狀態。
