"""一綺聊股 YouTube -> Gemini 摘要 -> Notion + LINE。

用法：
    python main.py                 # 正常排程模式（會讀寫 state.json）
    python main.py --test-prev     # 測試：抓倒數第二部長片/直播存檔，不檢查也不寫 state.json
"""
import argparse
from datetime import datetime
import json
import os
import sys
import time

import gemini_api
import line_api
import notion_api
import youtube_source as yt
from config import BASE_DIR, load_config

STATE_FILE = BASE_DIR / "state.json"


# ---------------- state.json ----------------
def current_month() -> str:
    return datetime.now(yt.TZ_TW).strftime("%Y-%m")


def load_state() -> dict:
    raw_usage = None
    processed, skipped, pending_line = [], [], []
    if STATE_FILE.exists():
        try:
            data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            processed = list(data.get("processed", []))
            skipped = list(data.get("skipped", []))
            pending_line = list(data.get("pending_line", []))
            raw_usage = data.get("usage")
        except json.JSONDecodeError:
            print("[警告] state.json 格式錯誤，視為空白狀態")
    usage = gemini_api.set_usage_state(raw_usage, current_month())
    return {"processed": processed, "skipped": skipped, "pending_line": pending_line, "usage": usage}


def save_state(state: dict) -> None:
    state["usage"] = gemini_api.get_usage_state()
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def _notify_budget_stop(cfg, state: dict, defer_line: bool = False) -> None:
    usage = gemini_api.get_usage_state()
    limit = gemini_api.MONTHLY_BUDGET_LIMIT_USD
    print(
        f"[預算保護] 本月 ({usage['month']}) 累計估算花費已達 ${usage['cost_usd']:.4f} USD"
        f"（安全上限 ${limit:.2f} USD，保留 $1 緩衝），自動暫停處理新影片"
    )
    if usage.get("alerted"):
        return
    text = line_api.budget_alert_text(usage["month"], usage["cost_usd"], limit)
    try:
        if defer_line:
            state.setdefault("pending_line", []).append({"type": "text", "text": text})
            print("  額度上限通知已排入早上 LINE 發送佇列")
        else:
            line_api.push_text(cfg.line_token, cfg.line_user_id, text)
            print("  LINE 已推播額度上限通知")
        usage["alerted"] = True
        gemini_api.set_usage_state(usage, usage["month"])
        save_state(state)
    except Exception as exc:  # noqa: BLE001
        print(f"  [警告] LINE 額度通知推播失敗：{exc}")


# ---------------- 影片篩選 ----------------
def prefetch_metadata(cfg, entries: list[dict]) -> dict[str, dict]:
    if not cfg.youtube_api_key or not entries:
        return {}
    try:
        return yt.fetch_videos_via_api(cfg.youtube_api_key, [e["id"] for e in entries])
    except Exception as exc:  # noqa: BLE001
        print(f"[警告] YouTube Data API 失敗，改用 yt-dlp：{exc}")
        return {}


def inspect(entry: dict, api_info: dict | None = None):
    """回傳 (狀態, info)；取不到資訊時回傳 (None, None)。"""
    vid = entry["id"]
    if api_info is not None:
        info = api_info
    else:
        try:
            info = yt.get_video_info(vid)
        except Exception as exc:  # noqa: BLE001
            print(f"[跳過] {vid} 無法取得 metadata：{str(exc)[:150]}")
            return None, None
    # 若剛關播正處於 YouTube 後台轉檔 (post_live)，等待最多 2 次（每次 90 秒）讓轉檔完成即可當場分析
    for wait_round in range(2):
        if info.get("live_status") != "post_live":
            break
        print(f"[轉檔等待] 《{info.get('title') or entry['title']}》({vid}) 剛結束直播正在轉檔 (post_live)，等待 90 秒後重試 ({wait_round + 1}/2)...")
        time.sleep(90)
        try:
            info = yt.get_video_info(vid)
        except Exception:  # noqa: BLE001
            break
    if not info.get("published_at") and entry.get("published"):
        info = {**info, "published_at": entry["published"]}
    if not info.get("channel_name") and entry.get("channel_name"):
        info = {**info, "channel_name": entry["channel_name"]}
    kind = yt.classify_video(info, entry)
    title = info.get("title") or entry["title"]
    if kind == yt.LIVE:
        print(f"[直播中] 《{title}》({vid}) 仍在直播，等待下次排程再處理")
    elif kind == yt.UPCOMING:
        print(f"[未開始] 《{title}》({vid}) 為預告直播/首播，等待下次排程")
    elif kind == yt.SHORT:
        print(f"[跳過] 《{title}》({vid}) 為 Shorts 或片長 < {yt.MIN_DURATION} 秒")
    elif kind == yt.UNKNOWN:
        print(f"[暫略] 《{title}》({vid}) 無法取得片長（可能被 YouTube 擋下或尚在處理），不寫入 skipped")
    return kind, info


# ---------------- 摘要 ----------------
def summarize(cfg, video_id: str, info: dict) -> dict:
    title = info.get("title") or video_id
    url = yt.video_url(video_id)
    transcript = yt.fetch_transcript(video_id)
    if transcript:
        print("  >> 第一軌：逐字稿極速模式")
        return gemini_api.summarize_transcript(cfg.gemini_api_key, title, transcript)
    print("  >> 第二軌：Gemini 看片模式")
    return gemini_api.summarize_video(cfg.gemini_api_key, url, title, int(info["duration"]))


def _send_summary_batches(cfg, items: list[dict]) -> list[dict]:
    """將多筆摘要依上限切批，透過 Carousel 輪播發送，回傳失敗保留的項目。"""
    failed: list[dict] = []
    chunk_size = line_api.MAX_CAROUSEL_BUBBLES
    for i in range(0, len(items), chunk_size):
        chunk = items[i : i + chunk_size]
        try:
            line_api.push_summaries(cfg.line_token, cfg.line_user_id, chunk)
            titles = "、".join(x.get("title", "")[:20] for x in chunk)
            print(f"  LINE 已推播（{len(chunk)} 筆合併）：{titles}")
        except Exception as exc:  # noqa: BLE001
            print(f"  [警告] LINE 推播失敗，保留到下次再送：{exc}")
            failed.extend(chunk)
    return failed


def process(
    cfg,
    video_id: str,
    info: dict,
    state: dict | None = None,
    defer_line: bool = False,
    line_batch: list[dict] | None = None,
) -> bool:
    """處理單支影片。Notion 寫入成功回傳 True（LINE 失敗只警告）。
    defer_line=True 時不立即推播，改排入 state["pending_line"]，等早上 --send-line 統一發送。
    line_batch 不為 None 時改加入批次清單，由呼叫端合併為 Carousel 一次推播。"""
    title = info.get("title") or video_id
    channel_name = (info.get("channel_name") or "").strip() or "一綺聊股"
    url = yt.video_url(video_id)
    print(f"\n=== 處理《{title}》({video_id}，{int(info['duration']) // 60} 分鐘，{channel_name}) ===")

    summary = summarize(cfg, video_id, info)
    summary["date"] = yt.extract_date(info)
    summary["channel"] = channel_name
    print(f"  摘要完成：{len(summary['points'])} 個重點")

    notion_url = notion_api.create_page(
        cfg.notion_token, cfg.notion_db_id, title, summary["tldr"], summary["points"], url,
        extra=summary,
    )
    print(f"  Notion 已建立：{notion_url}")

    line_item = {
        "type": "summary",
        "video_id": video_id,
        "title": title,
        "channel": channel_name,
        "tldr": summary["tldr"],
        "notion_url": notion_url,
        "video_url": url,
        "date": summary.get("date", ""),
        "stocks": [
            {"name": s.get("name", ""), "stance": s.get("stance", "")}
            for s in (summary.get("stocks") or [])
            if isinstance(s, dict)
        ],
    }

    if defer_line and state is not None:
        queue = state.setdefault("pending_line", [])
        if not any(x.get("video_id") == video_id for x in queue):
            queue.append(line_item)
        print("  LINE 通知已排入佇列，將於早上發送")
        return True

    if line_batch is not None:
        line_batch.append(line_item)
        print("  LINE 通知已加入同批輪播卡片")
        return True

    try:
        line_api.push_summaries(cfg.line_token, cfg.line_user_id, [line_item])
        print("  LINE 已推播")
    except Exception as exc:  # noqa: BLE001
        print(f"  [警告] LINE 推播失敗（Notion 已完成，不會重複處理）：{exc}")
    return True


def _flush_pending_line(cfg, state: dict) -> bool:
    """將 state['pending_line'] 中的通知一次發送（多支影片自動合併為 Carousel）並更新 state.json。
    全部成功回傳 True；若有失敗項目保留在佇列中並回傳 False。"""
    queue = state.get("pending_line") or []
    if not queue:
        print("沒有待發送的 LINE 通知")
        return True
    print(f"準備發送 {len(queue)} 則 LINE 通知")
    text_items = [x for x in queue if x.get("type") == "text"]
    summary_items = [x for x in queue if x.get("type") != "text"]
    remaining: list[dict] = []
    for item in text_items:
        try:
            line_api.push_text(cfg.line_token, cfg.line_user_id, item["text"])
            print(f"  LINE 已推播：{item.get('text', '')[:30]}")
        except Exception as exc:  # noqa: BLE001
            print(f"  [警告] LINE 推播失敗，保留到下次再送：{exc}")
            remaining.append(item)
    if summary_items:
        remaining.extend(_send_summary_batches(cfg, summary_items))
    state["pending_line"] = remaining
    save_state(state)
    return len(remaining) == 0


def run_send_line(cfg) -> None:
    """只發送佇列中的 LINE 通知（早上 7 點排程使用），不抓影片、不呼叫 Gemini。"""
    state = load_state()
    if not _flush_pending_line(cfg, state):
        sys.exit(1)


# ---------------- 主流程 ----------------
def run_test_prev(cfg, entries: list[dict]) -> None:
    meta_map = prefetch_metadata(cfg, entries)
    found = []
    for entry in entries:
        kind, info = inspect(entry, meta_map.get(entry["id"]))
        if kind == yt.OK:
            found.append((entry["id"], info))
            if len(found) == 2:
                break
    if len(found) < 2:
        print("[測試] RSS 內找不到兩部符合條件的長片/直播存檔")
        return
    vid, info = found[1]
    print(f"[測試] 倒數第二部長片/直播存檔：《{info.get('title')}》({vid})，不檢查也不寫入 state.json")
    process(cfg, vid, info)


def run_normal(cfg, entries: list[dict], max_videos: int, defer_line: bool = False) -> None:
    state = load_state()
    usage = state["usage"]
    print(
        f"本月 ({usage['month']}) Gemini 累計估算花費："
        f"${usage['cost_usd']:.4f} / ${gemini_api.MONTHLY_BUDGET_LIMIT_USD:.2f} USD"
    )
    line_quota = line_api.get_quota_status(cfg.line_token)
    if line_quota:
        print(line_api.format_quota_line(line_quota, delta=0).replace("\n", " ｜ "))

    if usage["cost_usd"] >= gemini_api.MONTHLY_BUDGET_LIMIT_USD:
        _notify_budget_stop(cfg, state, defer_line)
        return

    pending = [e for e in entries if e["id"] not in state["processed"] and e["id"] not in state["skipped"]]
    meta_map = prefetch_metadata(cfg, pending)
    candidates = []  # 新 -> 舊
    for idx, entry in enumerate(pending):
        vid = entry["id"]
        kind, info = inspect(entry, meta_map.get(vid))
        if kind is not None and not yt.is_within_days(info, entry, days=7):
            state["skipped"].append(vid)
            print(f"[過期略過] 《{info.get('title') or entry['title']}》({vid}) 發佈超過 7 天，記入 skipped")
            continue
        if kind == yt.SHORT:
            state["skipped"].append(vid)  # Shorts / 短片不會變長，之後不用再查
        elif kind == yt.OK:
            candidates.append((vid, info))
            if len(candidates) >= max_videos:
                older_ids = [e["id"] for e in pending[idx + 1 :] if e["id"] not in state["skipped"]]
                if older_ids:
                    state["skipped"].extend(older_ids)
                    print(f"[防洗版] 已達單次上限 {max_videos} 部，將其餘 {len(older_ids)} 部較舊影片記入 skipped 避免後續補推舊片")
                break
    save_state(state)

    if not candidates:
        print("沒有新的長片/直播存檔需要處理")
        if not defer_line and state.get("pending_line"):
            if not _flush_pending_line(cfg, state):
                sys.exit(1)
        return

    had_error = False
    for vid, info in reversed(candidates):  # 舊 -> 新依序處理並加入 pending_line
        try:
            if process(cfg, vid, info, state=state, defer_line=True):
                state["processed"].append(vid)
        except gemini_api.BudgetExceededError as exc:
            print(f"[預算保護] {exc}")
            save_state(state)
            _notify_budget_stop(cfg, state, defer_line)
            break
        except Exception as exc:  # noqa: BLE001
            had_error = True
            print(f"[失敗] {vid} 處理失敗，下次排程會重試：{exc}")
        finally:
            save_state(state)

    if not defer_line:
        if not _flush_pending_line(cfg, state):
            had_error = True

    if had_error:
        sys.exit(1)


def run_test_notion(cfg) -> None:
    """免 Gemini 額度：用擬真範例資料直接建立 Notion 頁面，3 秒預覽新版面。"""
    sample = {
        "date": "2026/11/23",
        "tldr": "外資現貨調節但月線支撐仍在，資金轉向低基期電源供應與高股息防禦族群；短線需留意季線反壓與美債殖利率波動。",
        "key_takeaways": [
            "【大盤位階】指數回測月線約 22,500 點有撐，但成交量萎縮至 3,300 億，代表追價買盤保守、盤面呈現族群輪動。",
            "【資金流向】高檔純 AI 概念股出現外資獲利了結賣壓，部分資金轉入基期較低的電源供應器、BBU 及散熱族群。",
            "【籌碼關鍵】期貨空單維持 3.8 萬口高檔，短線尚未看到外資翻多訊號，因此操作上採逢高減碼、低接不追高節奏。",
        ],
        "stocks": [
            {
                "name": "2308 台達電",
                "stance": "看多",
                "reason": "受惠 AI 伺服器高瓦數電源與液冷散熱方案導入，毛利率具結構性抬升空間，且外資近五日呈現連買籌碼穩定。",
                "strategy": "沿十日線偏多操作，前高壓力區先看 415 元附近；若量縮回測月線不破可分批承接。",
            },
            {
                "name": "3017 奇鋐",
                "stance": "觀望",
                "reason": "GB200 水冷板出貨帶動長線營收，但短線股價距季線乖離較大，加上投信高檔有結帳跡象，短線震盪加劇。",
                "strategy": "不建議開高追價，等待拉回月線附近出現止穩紅 K 且量能收斂後再評估進場。",
            },
        ],
        "host_trades": [
            "【減碼：2330 台積電】早盤接近前高壓力時先獲利了結三分之一持股，降低單一個股曝險並拉高現金比重。",
            "【續抱：2308 台達電】基本面能見度到明年第一季，維持現有五成倉位續抱，防守點設在跌破月線。",
        ],
        "logic": [
            "【控檔與現金水位】季線反壓未帶量突破前，整體持股水位控制在 5～6 成，保留現金應對震盪回測。",
            "【強弱股汰弱留強】跌破月線且三天站不回的弱勢股優先減碼，資金保留給站穩所有均線的強勢族群。",
        ],
        "highlights": [
            "【主力洗盤手法】主持人特別指出最近權值股常出現早盤急殺破平盤誘空、尾盤再拉回平盤的甩轎節奏，切忌在早盤恐慌殺低。",
            "【產業供應鏈細節】AI 伺服器機櫃電源功率從 3kW 跳升到 5.5kW 以上，單台電源產值倍增是明年最確定的升級趨勢。",
        ],
        "risks": [
            "【匯率與美債風險】若美元指數續強突破前高，外資提款台股權值股的壓力會再度放大。",
            "【追高套牢風險】近期中小型題材股一日行情居多，隔日衝分點比例高，見紅追高極易短套。",
        ],
        "action": [
            "【觀察外資期貨空單】留意空單何時縮減至 3 萬口以下，作為權值股發動波段的確認訊號。",
            "【盤中買賣原則】鎖定回測 10 日線或月線有守的權值／電源族群分批低接，絕不追漲超過 5% 的紅 K。",
        ],
        "points": [
            "[03:15] 【大盤位階判讀】開盤解析成交量能萎縮原因，點出 22,500 點月線為多方重要防守關卡。",
            "[12:40] 【外資期現貨拆解】對比期貨未平倉空單變化，解釋為何指數不易連續大漲、維持區間震盪。",
            "[21:10] 【2308 台達電深度解析】詳細說明 AI 伺服器電源功率升級帶來的 ASP 提升與外資籌碼買盤。",
            "[33:05] 【3017 奇鋐籌碼檢視】分析水冷散熱長線看好但短線投信調節壓力，建議等月線支撐測試。",
            "[44:20] 【主持人實戰部位】透露早盤先調節三分之一高檔權值股，將現金拉高並續抱電源龍頭。",
            "[52:50] 【主力早盤洗盤手法】提醒近期常在 09:30 前出現急殺測試支撐，避免情緒化停損在低點。",
            "[64:15] 【避開族群提醒】點名純題材、無實質獲利且週轉率過高的中小型股面臨融資退場風險。",
            "[75:30] 【下週觀察指標】總結美債殖利率與外資期貨空單兩大關鍵指標的觀察閾值。",
            "[88:10] 【觀眾 QA：高股息配置】回答高股息 ETF 換股期間的資金節奏與除息前卡位原則。",
            "[96:45] 【結尾心態叮嚀】提醒現階段以保護獲利與資金控管為先，耐心等待放量轉強訊號。",
        ],
    }
    url = notion_api.create_page(
        cfg.notion_token,
        cfg.notion_db_id,
        "[版面預覽] 台股盤勢與個股深度整理範例",
        sample["tldr"],
        sample["points"],
        "https://www.youtube.com/watch?v=TLWWnR7NYWc",
        extra=sample,
    )
    print(f"[Notion 預覽] 已建立新版面範例頁：{url}")


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="一綺聊股 YouTube 財經摘要機器人")
    parser.add_argument("--test-prev", action="store_true", help="測試模式：處理倒數第二部長片/直播存檔，不碰 state.json")
    parser.add_argument("--test-notion", action="store_true", help="免 Gemini 額度：用範例資料直接建立 Notion 頁面，3 秒預覽版面")
    parser.add_argument("--test-line", action="store_true", help="發送一張範例 Flex Message 卡片到 LINE 預覽效果")
    parser.add_argument("--test-carousel", action="store_true", help="發送 2 張合併 Carousel 輪播卡片到 LINE 預覽效果")
    parser.add_argument("--max", type=int, default=5, help="單次最多處理幾部新影片（預設 5，確保同日直播＋自剪片都能全抓）")
    parser.add_argument("--defer-line", action="store_true", help="分析影片但不立即推播，LINE 通知排入佇列（凌晨排程使用）")
    parser.add_argument("--send-line", action="store_true", help="只發送佇列中的 LINE 通知，不抓影片（早上排程使用）")
    parser.add_argument("--notify-failure", action="store_true", help="GitHub Actions 失敗時推播告警給管理員")
    args = parser.parse_args()

    cfg = load_config()
    if args.notify_failure:
        admin_id = os.getenv("LINE_ADMIN_ID", "").strip() or cfg.line_user_id
        run_url = os.getenv("RUN_URL", "").strip()
        msg = "⚠️ stock-yt-bot 自動排程執行失敗\n\n請查看 GitHub Actions 紀錄以確認原因。"
        if run_url:
            msg += f"\n{run_url}"
        line_api.push_text(cfg.line_token, admin_id, msg)
        print("已發送失敗告警通知給管理員")
        return
    if args.test_notion:
        run_test_notion(cfg)
        return
    if args.test_line:
        line_api.push_summary(
            cfg.line_token,
            cfg.line_user_id,
            "live加開場直播!黃仁勳回來了？！台股夜盤爆噴2600點！ #黃仁勳",
            "輝達董事會通過黃仁勳回歸執行長職務，激勵美股費半大漲逾13%、輝達飆漲逾30%，帶動台指期夜盤暴力反彈2600點重返四萬點大關。",
            "https://spicy-dart-a36.notion.site/live-2600-4223a637b1378122a4c5e8977c4c1014",
            video_url="https://www.youtube.com/watch?v=t-g6P7pnfKY",
            date="2026/11/23",
            stocks=[
                {"name": "2330 台積電", "stance": "看多"},
                {"name": "2454 聯發科", "stance": "看多"},
                {"name": "2383 台光電", "stance": "看多"},
                {"name": "3189 景碩", "stance": "中立"},
            ],
        )
        print("已發送測試 Flex 卡片到 LINE")
        return
    if args.test_carousel:
        line_api.push_summaries(
            cfg.line_token,
            cfg.line_user_id,
            [
                {
                    "title": "live加開場直播!黃仁勳回來了？！台股夜盤爆噴2600點！ #黃仁勳",
                    "tldr": "輝達董事會通過黃仁勳回歸執行長職務，激勵美股費半大漲逾13%、輝達飆漲逾30%，帶動台指期夜盤暴力反彈2600點重返四萬點大關。",
                    "notion_url": "https://spicy-dart-a36.notion.site/live-2600-4223a637b1378122a4c5e8977c4c1014",
                    "video_url": "https://www.youtube.com/watch?v=t-g6P7pnfKY",
                    "date": "2026/11/23",
                    "stocks": [
                        {"name": "2330 台積電", "stance": "看多"},
                        {"name": "2454 聯發科", "stance": "看多"},
                        {"name": "3189 景碩", "stance": "中立"},
                    ],
                },
                {
                    "title": "LIVE!夜盤又崩1881點..持股腰斬怎麼辦?",
                    "tldr": "大盤連續急殺導致融資斷頭風險升高，操作上建議先降槓桿保留現金，等待量縮止穩訊號再分批承接主流權值股。",
                    "notion_url": "https://spicy-dart-a36.notion.site/4213a637b13780f0ae72efb95a56e3ab",
                    "video_url": "https://www.youtube.com/watch?v=vrteRDhTwDk",
                    "date": "2026/11/22",
                    "stocks": [
                        {"name": "2308 台達電", "stance": "看多"},
                        {"name": "3017 奇鋐", "stance": "觀望"},
                    ],
                },
            ],
        )
        print("已發送測試 Carousel 輪播卡片到 LINE")
        return
    if args.send_line:
        run_send_line(cfg)
        return

    entries = yt.fetch_rss_entries(cfg.youtube_channel_id)
    print(f"RSS 取得 {len(entries)} 部影片")

    if args.test_prev:
        run_test_prev(cfg, entries)
    else:
        run_normal(cfg, entries, args.max, defer_line=args.defer_line)


if __name__ == "__main__":
    main()
