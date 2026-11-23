"""從根目錄 .env 讀取設定。"""
import os
import sys
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

REQUIRED_KEYS = [
    "GEMINI_API_KEY",
    "NOTION_TOKEN",
    "NOTION_DB_ID",
    "LINE_TOKEN",
    "LINE_USER_ID",
    "YOUTUBE_CHANNEL_ID",
]


@dataclass(frozen=True)
class Config:
    gemini_api_key: str
    notion_token: str
    notion_db_id: str
    line_token: str
    line_user_id: str
    youtube_channel_id: str
    youtube_api_key: str = ""


def load_config() -> Config:
    missing = [k for k in REQUIRED_KEYS if not os.getenv(k, "").strip()]
    if missing:
        print(f"[錯誤] .env 缺少以下設定：{', '.join(missing)}")
        sys.exit(1)
    g = lambda k: os.environ[k].strip()
    return Config(
        gemini_api_key=g("GEMINI_API_KEY"),
        notion_token=g("NOTION_TOKEN"),
        notion_db_id=g("NOTION_DB_ID"),
        line_token=g("LINE_TOKEN"),
        line_user_id=g("LINE_USER_ID"),
        youtube_channel_id=g("YOUTUBE_CHANNEL_ID"),
        youtube_api_key=os.getenv("YOUTUBE_API_KEY", "").strip(),
    )
