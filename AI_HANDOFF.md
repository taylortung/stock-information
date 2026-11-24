# stock-yt-bot｜AI 接手指南（Project Handoff）

這份文件是為後續接手的 AI 開發者（或維護者）撰寫的專案速覽，說明整體架構、排程邏輯、重要設計決策與避坑事項，避免重複摸索或誤觸即時群發。

---

## 1. 專案目標與完整流程

自動追蹤指定的 YouTube 財經頻道（預設為「一綺聊股」，支援逗號分隔多個頻道），產出結構化投資複盤筆記，同步寫入 Notion 資料庫並推播精簡卡片到 LINE 官方帳號。

```text
YouTube 多頻道 RSS (頻道主頁 + UULF 長片 + UULV 直播存檔，排除 UUSH Shorts)
  │
  ▼  篩選：片長 >= 180 秒、發布 <= 7 天內、未在 state.json (processed / skipped)
Gemini API 雙軌摘要（逐字稿優先 → 無字幕則用看片模式；長片自動分段＋模型備援；月上限 $9 USD）
  │
  ▼
Notion Database 建立頁面（回傳 public_url；自動補齊 5 欄屬性與視覺化排版）
  │
  ▼
LINE Messaging API（晚上 / 半夜排程先入佇列 pending_line；22:00 / 06:45 統一推播）
  └─ 1 筆 → 單張 Flex Message 卡片；2 筆以上 → Carousel 左右輪播（只扣 1 次推播額度）
```

---

## 2. 檔案與模組職責

| 檔案 | 職責說明 |
| :--- | :--- |
| `main.py` | 主程式入口。負責 CLI 參數解析、`state.json` 讀寫、流程調度與預算／失敗告警。 |
| `config.py` | 從 `.env` 或環境變數載入必要設定（`GEMINI_API_KEY`, `NOTION_TOKEN`, `NOTION_DB_ID`, `LINE_TOKEN`, `LINE_USER_ID`, `YOUTUBE_CHANNEL_ID`；選填 `YOUTUBE_API_KEY`）。 |
| `youtube_source.py` | 抓取 YouTube RSS（支援逗號分隔多頻道並自動擷取 `channel_name`）、合併 `UULF`／`UULV`、標記 `UUSH` Shorts、`yt-dlp` 檢查片長／直播狀態、`youtube-transcript-api` 抓取字幕。`MIN_DURATION = 180` 秒。 |
| `gemini_api.py` | Gemini 摘要引擎。逐字稿優先、看片模式保底、429 限流與跨模型備援；內建月花費估算與 `$9.00 USD` 安全煞車（`MONTHLY_BUDGET_LIMIT_USD = 9.0`，為 $10 贈金保留 $1 緩衝）。 |
| `notion_api.py` | 寫入 Notion 頁面並優先回傳 `public_url`。自動透過 `_ensure_db_properties` 確保資料庫有 `名稱`、`日期`、`影片連結`、`頻道來源`、`關注個股` 5 個欄位。 |
| `line_api.py` | 支援 `push`（單人）、`multicast`（逗號分隔多人）、`broadcast`（全員群發）；產生 Flex Message 單卡與 Carousel 輪播（`MAX_CAROUSEL_BUBBLES = 10`）；查詢每月 200 則免費額度並在 `<= 30` 則時加註提醒。 |
| `.github/workflows/run.yml` | GitHub Actions 排程設定與 `state.json` 自動 commit 回倉庫，含 `if: failure()` 失敗告警。 |
| `state.json` | 雲端狀態檔：記錄 `processed`、`skipped`、`pending_line`（待發送 LINE 佇列）、`usage`（本月 Gemini 花費與告警旗標）。 |

---

## 3. GitHub Actions 排程邏輯（台灣時間 UTC+8）

為避免半夜直播結束後馬上推播吵醒使用者，分析與推播採**分離排程**：

| 台灣時間 | UTC Cron | 執行模式 | 說明 |
| :--- | :--- | :--- | :--- |
| **17:00** | `0 9 * * *` | `--defer-line` | 抓取白天／下午新片並寫入 Notion，LINE 通知先存入 `pending_line`。 |
| **22:00** | `0 14 * * *` | `--send-line` | 若下午有新片，統一在晚上 10 點發送 LINE（無新片則不發）。 |
| **22:45** | `45 14 * * *` | `main.py`（立即推播） | 抓取 22:45 前剛結束的晚間直播（遇 `post_live` 轉檔中會自動等待重試），寫入 Notion 並**立即推播 LINE**。 |
| **06:00** | `0 22 * * *` | `--defer-line` | 若前晚 22:45 仍在直播未結束，改在早上 6 點補抓分析並排入 `pending_line`。 |
| **06:45** | `45 22 * * *` | `--send-line` | 早上 7 點前後統一發送早上 6 點補抓到的佇列（2 支以上自動合併為 Carousel 輪播）。 |
| **失敗時** | `if: failure()` | `--notify-failure` | 僅讀取 `secrets.LINE_USER_ID`（`LINE_ADMIN_ID`）單獨通知管理員，**不會群發**。 |

---

## 4. Notion 排版與資料庫結構

* **資料庫屬性**：`名稱` (title)、`日期` (date)、`影片連結` (url)、`頻道來源` (select)、`關注個股` (multi_select)。
* **頁面區塊結構**（見 `notion_api._build_blocks`）：
  1. 灰底資訊列（`📺 頻道來源 ｜ 🗓 日期`）
  2. 黃底 `💡` 核心總結 Callout
  3. `H1` 主區塊＋原生條列清單（重點整理、實戰操作、邏輯、亮點、行動清單）
  4. 個股超過 3 檔時自動插入 3 欄快速總覽表，接著 `H2` 個股卡片（`🟢` / `🟡` / `🔴`）
  5. 紅底 `⚠️` 風險提醒 Callout
  6. `TOP_POINTS = 0`：時間軸重點全數收進 Toggle 折疊清單，內含 `[MM:SS]` 可點擊跳轉 YouTube 指定秒數
  7. 底部 `📹 原始影片` 書籤

---

## 5. 本機開發與常用指令

本機虛擬環境位於 `.venv\bin\python.exe`（Windows MSYS2 Python 3.14）：

```powershell
# 語法檢查
.\.venv\bin\python.exe -m py_compile main.py config.py youtube_source.py gemini_api.py notion_api.py line_api.py

# 免 Gemini 額度測試 Notion 建頁（會真實寫入一筆 [版面預覽] 到 Notion）
.\.venv\bin\python.exe main.py --test-notion

# 抓倒數第二部長片跑完整流程（不讀寫 state.json，且會觸發 LINE 推播）
.\.venv\bin\python.exe main.py --test-prev
```

> ⚠️ **測試注意**：本地 `.env` 與 `.github/workflows/run.yml` 的 `LINE_USER_ID` 目前皆設為 `broadcast`（會群發給所有官方帳號好友）。**除非使用者明確要求預覽，否則請勿隨意執行 `--test-line` 或 `--test-carousel`**，以免打擾使用者的親友。

---

## 6. 接手必看注意事項（Gotchas）

1. **LINE 官方帳號分工**：
   * `line_api.py` 負責主動推播（Push / Multicast / Broadcast）與額度查詢；`LINE_USER_ID` 在 workflow 中固定設為 `"broadcast"`，而 `secrets.LINE_USER_ID` 保留為管理員個人 ID（供 `--notify-failure` 單獨告警用）。
   * **底部 3 格圖文選單（Rich Menu）** 已透過 LINE Messaging API 上傳啟用（左側：Notion 總覽、中間：YouTube 頻道、右側：發送文字 `使用說明`）。
   * **關鍵字自動回覆（`使用說明`）、加入好友歡迎詞、預設引導回覆、大頭貼** 屬於 LINE Official Account Manager (`manager.line.biz`) 網頁專屬設定，LINE 無開放 API 修改。
2. **Notion 檢視排序與篩選**：
   * Notion REST API 無法修改網頁版表格的 Sort / Filter / Group 設定（例如「依日期降冪排序」或「依關注個股分組」需由使用者在 Notion UI 點擊 **Save for everyone**）。
3. **LINE Flex 日期防截斷**：
   * `line_api.build_summary_bubble` 標頭右側日期必須維持 `"flex": 0`（左側頻道標題 `"flex": 1`），否則手機窄螢幕會把日期截斷。
4. **機密保護**：
   * `.env` 與 `line_avatar_640x640.png` 已列於 `.gitignore`，切勿將任何 Token 或 `.env` 提交到 Git 倉庫。
