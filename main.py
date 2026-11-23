"""一綺聊股 YouTube -> Gemini 摘要 -> Notion + LINE。

用法：
    python main.py                 # 正常排程模式（會讀寫 state.json）
    python main.py --test-prev     # 測試：抓倒數第二部長片/直播存檔，不檢查也不寫 state.json
"""
import argparse
import json
import sys

import gemini_api
import line_api
import notion_api
import youtube_source as yt
from config import BASE_DIR, load_config

STATE_FILE = BASE_DIR / "state.json"


# ---------------- state.json ----------------
def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            return {"processed": list(data.get("processed", [])), "skipped": list(data.get("skipped", []))}
        except json.JSONDecodeError:
            print("[警告] state.json 格式錯誤，視為空白狀態")
    return {"processed": [], "skipped": []}


def save_state(state: dict) -> None:
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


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
    kind = yt.classify_video(info)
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


def process(cfg, video_id: str, info: dict) -> bool:
    """處理單支影片。Notion 寫入成功回傳 True（LINE 失敗只警告）。"""
    title = info.get("title") or video_id
    url = yt.video_url(video_id)
    print(f"\n=== 處理《{title}》({video_id}，{int(info['duration']) // 60} 分鐘) ===")

    summary = summarize(cfg, video_id, info)
    print(f"  摘要完成：{len(summary['points'])} 個重點")

    notion_url = notion_api.create_page(
        cfg.notion_token, cfg.notion_db_id, title, summary["tldr"], summary["points"], url,
        extra=summary,
    )
    print(f"  Notion 已建立：{notion_url}")

    try:
        line_api.push_summary(cfg.line_token, cfg.line_user_id, title, summary["tldr"], notion_url)
        print("  LINE 已推播")
    except Exception as exc:  # noqa: BLE001
        print(f"  [警告] LINE 推播失敗（Notion 已完成，不會重複處理）：{exc}")
    return True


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


def run_normal(cfg, entries: list[dict], max_videos: int) -> None:
    state = load_state()
    pending = [e for e in entries if e["id"] not in state["processed"] and e["id"] not in state["skipped"]]
    meta_map = prefetch_metadata(cfg, pending)
    candidates = []  # 新 -> 舊
    for entry in pending:
        vid = entry["id"]
        kind, info = inspect(entry, meta_map.get(vid))
        if kind == yt.SHORT:
            state["skipped"].append(vid)  # Shorts / 短片不會變長，之後不用再查
        elif kind == yt.OK:
            candidates.append((vid, info))
            if len(candidates) >= max_videos:
                break
    save_state(state)

    if not candidates:
        print("沒有新的長片/直播存檔需要處理")
        return

    for vid, info in reversed(candidates):  # 舊 -> 新依序推播
        try:
            if process(cfg, vid, info):
                state["processed"].append(vid)
                save_state(state)
        except Exception as exc:  # noqa: BLE001
            print(f"[失敗] {vid} 處理失敗，下次排程會重試：{exc}")


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="一綺聊股 YouTube 財經摘要機器人")
    parser.add_argument("--test-prev", action="store_true", help="測試模式：處理倒數第二部長片/直播存檔，不碰 state.json")
    parser.add_argument("--max", type=int, default=3, help="單次最多處理幾部新影片（預設 3，避免首次執行洗版）")
    args = parser.parse_args()

    cfg = load_config()
    entries = yt.fetch_rss_entries(cfg.youtube_channel_id)
    print(f"RSS 取得 {len(entries)} 部影片")

    if args.test_prev:
        run_test_prev(cfg, entries)
    else:
        run_normal(cfg, entries, args.max)


if __name__ == "__main__":
    main()
