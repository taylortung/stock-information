"""YouTube 來源：RSS、YouTube Data API v3 / yt-dlp metadata、逐字稿。"""
from datetime import datetime, timedelta, timezone
import re
import time
import xml.etree.ElementTree as ET
from typing import Optional

import requests
import yt_dlp

RSS_URL = "https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}"
PLAYLIST_RSS_URL = "https://www.youtube.com/feeds/videos.xml?playlist_id={playlist_id}"
YT_API_URL = "https://www.googleapis.com/youtube/v3/videos"
MIN_DURATION = 180  # 秒，3 分鐘以下視為短影片/Shorts（讓 3~5 分鐘自剪片也能分析）
TZ_TW = timezone(timedelta(hours=8))

NS = {"atom": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015"}

# classify_video 的結果
OK = "ok"
LIVE = "live"          # 仍在直播（或剛結束尚在處理）
UPCOMING = "upcoming"  # 尚未開始的直播/首播
SHORT = "short"        # Shorts 或 < 180 秒
UNKNOWN = "unknown"    # 無法取得片長（不寫入 skipped，避免誤判）


def video_url(video_id: str) -> str:
    return f"https://www.youtube.com/watch?v={video_id}"


def _parse_feed(url: str) -> list[dict]:
    resp = None
    for attempt in range(1, 4):
        try:
            resp = requests.get(url, timeout=30)
            if resp.ok:
                break
            if (resp.status_code == 429 or resp.status_code >= 500) and attempt < 3:
                time.sleep(1.5 * attempt)
                continue
            resp.raise_for_status()
        except requests.RequestException:
            if attempt < 3:
                time.sleep(1.5 * attempt)
                continue
            raise
    root = ET.fromstring(resp.content)
    feed_title = (root.findtext("atom:title", namespaces=NS) or "").strip()
    entries = []
    for e in root.findall("atom:entry", NS):
        vid = e.findtext("yt:videoId", namespaces=NS)
        title = e.findtext("atom:title", namespaces=NS) or ""
        published = e.findtext("atom:published", namespaces=NS) or ""
        author = (e.findtext("atom:author/atom:name", namespaces=NS) or feed_title).strip()
        if vid:
            entries.append({"id": vid, "title": title, "published": published, "channel_name": author})
    return entries


def _fetch_single_channel_entries(channel_id: str) -> list[dict]:
    """同時抓取單一頻道 RSS、一般長片(UULF)、直播存檔(UULV)並標記 Shorts(UUSH)。"""
    feeds = [_parse_feed(RSS_URL.format(channel_id=channel_id))]
    short_ids: set[str] = set()

    if channel_id.startswith("UC"):
        suffix = channel_id[2:]
        for prefix in ("UULF", "UULV"):
            try:
                feeds.append(_parse_feed(PLAYLIST_RSS_URL.format(playlist_id=f"{prefix}{suffix}")))
            except Exception:  # noqa: BLE001 - 頻道若無該類清單可能 404，忽略即可
                pass
        try:
            short_ids = {e["id"] for e in _parse_feed(PLAYLIST_RSS_URL.format(playlist_id=f"UUSH{suffix}"))}
        except Exception:  # noqa: BLE001
            pass

    merged: dict[str, dict] = {}
    for feed in feeds:
        for item in feed:
            vid = item["id"]
            existing = merged.get(vid)
            if existing is None:
                merged[vid] = {**item, "is_short": vid in short_ids}
            else:
                if not existing["title"] and item["title"]:
                    existing["title"] = item["title"]
                if not existing["published"] and item["published"]:
                    existing["published"] = item["published"]
                if not existing.get("channel_name") and item.get("channel_name"):
                    existing["channel_name"] = item["channel_name"]

    return list(merged.values())


def fetch_rss_entries(channel_id: str) -> list[dict]:
    """支援單一頻道 ID 或逗號分隔的多個頻道 ID，合併去重（新 -> 舊）。"""
    cids = [c.strip() for c in (channel_id or "").replace("\n", ",").split(",") if c.strip()]
    merged: dict[str, dict] = {}
    success_count = 0
    for cid in cids:
        try:
            for item in _fetch_single_channel_entries(cid):
                merged[item["id"]] = item
            success_count += 1
        except Exception as exc:  # noqa: BLE001
            print(f"[警告] 抓取頻道 {cid} RSS 失敗：{exc}")
    if cids and success_count == 0:
        raise RuntimeError("所有頻道 RSS 皆抓取失敗")
    return sorted(merged.values(), key=lambda x: x.get("published") or "", reverse=True)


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


def _parse_dt(info: dict, entry: dict | None = None) -> Optional[datetime]:
    raw_iso = str(info.get("published_at") or (entry or {}).get("published") or "").strip()
    if raw_iso:
        try:
            dt = datetime.fromisoformat(raw_iso.replace("Z", "+00:00"))
            return dt if dt.tzinfo is not None else dt.replace(tzinfo=TZ_TW)
        except ValueError:
            pass

    upload_date = str(info.get("upload_date") or "").strip()
    if len(upload_date) == 8 and upload_date.isdigit():
        try:
            return datetime.strptime(upload_date, "%Y%m%d").replace(tzinfo=TZ_TW)
        except ValueError:
            pass

    ts = info.get("timestamp") or info.get("release_timestamp")
    if ts is not None:
        try:
            return datetime.fromtimestamp(float(ts), tz=TZ_TW)
        except (TypeError, ValueError, OSError):
            pass
    return None


def extract_date(info: dict, entry: dict | None = None) -> str:
    """解析影片發佈日期（台灣時間 UTC+8，格式 YYYY/MM/DD）。"""
    dt = _parse_dt(info, entry)
    return (dt.astimezone(TZ_TW) if dt else datetime.now(TZ_TW)).strftime("%Y/%m/%d")


def is_within_days(info: dict, entry: dict | None = None, days: int = 7) -> bool:
    """判斷影片是否在最近 N 天內發佈（避免 UULF/UULV 撈出陳年舊片）；無法解析時間時回傳 True。"""
    dt = _parse_dt(info, entry)
    if dt is None:
        return True
    return datetime.now(timezone.utc) - dt.astimezone(timezone.utc) <= timedelta(days=days)


def get_video_info(video_id: str) -> dict:
    """用 yt-dlp 只抓 metadata，不下載影片。"""
    opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
        "ignore_no_formats_error": True,
        "socket_timeout": 30,
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        return ydl.extract_info(video_url(video_id), download=False)


def classify_video(info: dict, entry: dict | None = None) -> str:
    status = info.get("live_status")
    if info.get("is_live") is True or status in ("is_live", "post_live"):
        return LIVE
    if status == "is_upcoming":
        return UPCOMING
    if (entry or {}).get("is_short"):
        return SHORT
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
