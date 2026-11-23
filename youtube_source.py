"""YouTube 來源：RSS、yt-dlp metadata、逐字稿。"""
import xml.etree.ElementTree as ET
from typing import Optional

import requests
import yt_dlp

RSS_URL = "https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}"
MIN_DURATION = 300  # 秒，小於此長度視為短影片

NS = {"atom": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015"}

# classify_video 的結果
OK = "ok"
LIVE = "live"          # 仍在直播（或剛結束尚在處理）
UPCOMING = "upcoming"  # 尚未開始的直播/首播
SHORT = "short"        # Shorts 或 < 300 秒


def video_url(video_id: str) -> str:
    return f"https://www.youtube.com/watch?v={video_id}"


def fetch_rss_entries(channel_id: str) -> list[dict]:
    """回傳頻道 RSS 內的影片（新 -> 舊）：[{id, title}]"""
    resp = requests.get(RSS_URL.format(channel_id=channel_id), timeout=30)
    resp.raise_for_status()
    root = ET.fromstring(resp.content)
    entries = []
    for e in root.findall("atom:entry", NS):
        vid = e.findtext("yt:videoId", namespaces=NS)
        title = e.findtext("atom:title", namespaces=NS) or ""
        if vid:
            entries.append({"id": vid, "title": title})
    return entries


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
    url = (info.get("webpage_url") or "") + (info.get("original_url") or "")
    if "/shorts/" in url or duration is None or duration < MIN_DURATION:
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
