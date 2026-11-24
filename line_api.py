"""LINE Messaging API：推播文字訊息。"""
import requests

PUSH_URL = "https://api.line.me/v2/bot/message/push"
MAX_LEN = 5000


def push_text(token: str, user_id: str, text: str) -> None:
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


def push_summary(token: str, user_id: str, title: str, tldr: str, notion_url: str) -> None:
    text = f"📈 {title}\n\n💡 核心總結\n{tldr}\n\n📝 完整整理（Notion）\n{notion_url}"
    push_text(token, user_id, text)


def push_budget_alert(token: str, user_id: str, month: str, cost_usd: float, limit_usd: float) -> None:
    text = (
        f"⚠️ Gemini 額度安全煞車已啟動（{month}）\n\n"
        f"本月累計估算花費已達 ${cost_usd:.2f} USD"
        f"（安全上限 ${limit_usd:.2f} USD，為 $10 贈金保留 $1 緩衝）。\n\n"
        "機器人已自動暫停解析新影片，確保不會超額扣款；下個月 1 號會自動歸零恢復運作。"
    )
    push_text(token, user_id, text)
