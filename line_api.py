"""LINE Messaging API：推播文字訊息。"""
import requests

PUSH_URL = "https://api.line.me/v2/bot/message/push"
MAX_LEN = 5000


def push_summary(token: str, user_id: str, title: str, tldr: str, notion_url: str) -> None:
    text = f"📈 {title}\n\n💡 核心總結\n{tldr}\n\n📝 完整整理（Notion）\n{notion_url}"
    if len(text) > MAX_LEN:
        text = text[: MAX_LEN - 1] + "…"
    resp = requests.post(
        PUSH_URL,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        json={"to": user_id, "messages": [{"type": "text", "text": text}]},
        timeout=30,
    )
    if not resp.ok:
        raise RuntimeError(f"LINE 推播失敗 HTTP {resp.status_code}: {resp.text[:500]}")
