"""YouTube 來源：RSS、YouTube Data API v3 / yt-dlp metadata、逐字稿。"""
from datetime import datetime, timedelta, timezone
import re
import xml.etree.ElementTree as ET
from typing import Optional

import requests
import yt_dlp

RSS_URL = "https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}"
YT_API_URL = "https://www.googleapis.com/youtube/v3/videos"
MIN_DURATION = 300  # 秒，小於此長度視為短影片
TZ_TW = timezone(timedelta(hours=8))

NS = {"atom": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015"}

# classify_video 的結果
OK = "ok"
LIVE = "live"          # 仍在直播（或剛結束尚在處理）
UPCOMING = "upcoming"  # 尚未開始的直播/首播
SHORT = "short"        # Shorts 或 < 300 秒
UNKNOWN = "unknown"    # 無法取得片長（不寫入 skipped，避免誤判）


def video_url(video_id: str) -> str:
    return f"https://www.youtube.com/watch?v={video_id}"


def fetch_rss_entries(channel_id: str) -> list[dict]:
    """回傳頻道 RSS 內的影片（新 -> 舊）：[{id, title, published}]"""
    resp = requests.get(RSS_URL.format(channel_id=channel_id), timeout=30)
    resp.raise_for_status()
    root = ET.fromstring(resp.content)
    entries = []
    for e in root.findall("atom:entry", NS):
        vid = e.findtext("yt:videoId", namespaces=NS)
        title = e.findtext("atom:title", namespaces=NS) or ""
        published = e.findtext("atom:published", namespaces=NS) or ""
        if vid:
            entries.append({"id": vid, "title": title, "published": published})
    return entries


def _parse_iso_duration(iso: str) -> Optional[int]:
    """解析 YouTube API ISO 8601 片長（例如 PT1H48M38S、PT58S、P0D）。"""
    m = re.match(r"^P(?:(?P<d>\d+)D)?T?(?:(?P<h>\d+)H)?(?:(?P<m>\d+)M)?(?:(?P<s>\d+)S)?$", iso or "")
    if not m:
        return None
    total = (
        int(m.group("d") or 0) * 86400
        + int(m.group("h") or 0) * 3600
        + int(m.group("m") or 0) * 60
        + int(m.group("s") or 0)
    )
    return total if total > 0 else None


def fetch_videos_via_api(api_key: str, video_ids: list[str]) -> dict[str, dict]:
    """用 YouTube Data API v3 批次查詢影片片長與直播狀態（1 次請求最多 50 支）。"""
    result: dict[str, dict] = {}
    for i in range(0, len(video_ids), 50):
        batch = video_ids[i : i + 50]
        resp = requests.get(
            YT_API_URL,
            params={"part": "contentDetails,snippet", "id": ",".join(batch), "key": api_key},
            timeout=30,
        )
        if not resp.ok:
            raise RuntimeError(f"YouTube Data API 失敗 HTTP {resp.status_code}: {resp.text[:300]}")
        for item in resp.json().get("items", []):
            vid = item["id"]
            snippet = item.get("snippet") or {}
            broadcast = snippet.get("liveBroadcastContent", "none")
            duration = _parse_iso_duration((item.get("contentDetails") or {}).get("duration", ""))
            result[vid] = {
                "id": vid,
                "title": snippet.get("title", ""),
                "published_at": snippet.get("publishedAt", ""),
                "is_live": broadcast == "live",
                "live_status": "is_live" if broadcast == "live" else ("is_upcoming" if broadcast == "upcoming" else "not_live"),
                "duration": duration,
                "webpage_url": video_url(vid),
            }
    return result


def extract_date(info: dict, entry: dict | None = None) -> str:
    """解析影片發佈日期（台灣時間 UTC+8，格式 YYYY/MM/DD）。"""
    raw_iso = str(info.get("published_at") or (entry or {}).get("published") or "").strip()
    if raw_iso:
        try:
            dt = datetime.fromisoformat(raw_iso.replace("Z", "+00:00"))
            if dt.tzinfo is not None:
                dt = dt.astimezone(TZ_TW)
            return dt.strftime("%Y/%m/%d")
        except ValueError:
            pass

    upload_date = str(info.get("upload_date") or "").strip()
    if len(upload_date) == 8 and upload_date.isdigit():
        return f"{upload_date[:4]}/{upload_date[4:6]}/{upload_date[6:8]}"

    ts = info.get("timestamp") or info.get("release_timestamp")
    if ts is not None:
        try:
            return datetime.fromtimestamp(float(ts), tz=TZ_TW).strftime("%Y/%m/%d")
        except (TypeError, ValueError, OSError):
            pass

    return datetime.now(TZ_TW).strftime("%Y/%m/%d")


def get_video_info(video_id: str) -> dict:
    """用 yt-dlp 只抓 metadata，不下載影片。"""
    opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
        "ignore_no_formats_error": True,
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        return ydl.extract_info(video_url(video_id), download=False)


def classify_video(info: dict) -> str:
    status = info.get("live_status")
    if info.get("is_live") is True or status in ("is_live", "post_live"):
        return LIVE
    if status == "is_upcoming":
        return UPCOMING
    duration = info.get("duration")
    if duration is None or duration <= 0:
        return UNKNOWN
    url = (info.get("webpage_url") or "") + (info.get("original_url") or "")
    if "/shorts/" in url or duration < MIN_DURATION:
        return SHORT
    return OK


def _field(snippet, name):
    return snippet[name] if isinstance(snippet, dict) else getattr(snippet, name)


def _fmt(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 60:02d}:{s % 60:02d}"


def fetch_transcript(video_id: str) -> Optional[str]:
    """抓繁中 / 自動生成中文 CC，回傳含 [MM:SS] 的逐字稿；抓不到回傳 None。"""
    try:
        from youtube_transcript_api import YouTubeTranscriptApi

        transcript_list = YouTubeTranscriptApi().list(video_id)
        best, best_score = None, -1
        for t in transcript_list:
            lang = t.language_code.lower()
            if not lang.startswith("zh"):
                continue
            score = (2 if ("tw" in lang or "hant" in lang) else 0) + (0 if t.is_generated else 1)
            if score > best_score:
                best, best_score = t, score
        if best is None:
            print("  [逐字稿] 沒有中文字幕")
            return None
        print(f"  [逐字稿] 使用 {best.language_code}（{'自動生成' if best.is_generated else '人工'}）")
        fetched = best.fetch()
        lines = []
        for s in fetched:
            text = str(_field(s, "text")).replace("\n", " ").strip()
            if text:
                lines.append(f"[{_fmt(_field(s, 'start'))}] {text}")
        return "\n".join(lines) if lines else None
    except Exception as exc:  # noqa: BLE001 - 任何失敗都退回第二軌
        print(f"  [逐字稿] 取得失敗：{type(exc).__name__}: {str(exc)[:200]}")
        return None
