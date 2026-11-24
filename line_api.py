"""LINE Messaging API：推播文字訊息與查詢當月 200 則免費額度。"""
import requests

PUSH_URL = "https://api.line.me/v2/bot/message/push"
QUOTA_URL = "https://api.line.me/v2/bot/message/quota"
CONSUMPTION_URL = "https://api.line.me/v2/bot/message/quota/consumption"
MAX_LEN = 5000
LOW_QUOTA_WARN = 30  # 剩餘 <= 30 則時在推播內加註醒目提醒


def get_quota_status(token: str) -> dict | None:
    """查詢 LINE 官方帳號本月推播額度與已使用則數（GET 查詢不消耗則數）。"""
    headers = {"Authorization": f"Bearer {token}"}
    try:
        q_resp = requests.get(QUOTA_URL, headers=headers, timeout=10)
        c_resp = requests.get(CONSUMPTION_URL, headers=headers, timeout=10)
        if not q_resp.ok or not c_resp.ok:
            print(f"  [警告] LINE 額度查詢失敗 HTTP {q_resp.status_code}/{c_resp.status_code}")
            return None
        q_data = q_resp.json()
        c_data = c_resp.json()
        q_type = q_data.get("type", "limited")
        used = int(c_data.get("totalUsage") or 0)
        if q_type == "limited":
            limit = int(q_data.get("value") or 200)
            return {"type": q_type, "limit": limit, "used": used, "remaining": max(limit - used, 0)}
        return {"type": q_type, "limit": None, "used": used, "remaining": None}
    except Exception as exc:  # noqa: BLE001
        print(f"  [警告] LINE 額度查詢異常：{exc}")
        return None


def format_quota_line(quota: dict | None, delta: int = 0) -> str:
    if not quota:
        return ""
    used = int(quota.get("used") or 0) + delta
    limit = quota.get("limit")
    if limit is None:
        return f"💬 LINE 本月額度：無上限（已用 {used} 則）"
    remaining = max(int(limit) - used, 0)
    line = f"💬 LINE 本月額度：剩餘 {remaining} / {limit} 則（已用 {used} 則）"
    if remaining <= LOW_QUOTA_WARN:
        line += f"\n⚠️ 注意：LINE 免費訊息額度僅剩 {remaining} 則，請留意用量！"
    return line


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
    quota = get_quota_status(token)
    if quota and quota.get("remaining") == 0:
        print("  [警告] LINE 本月免費訊息額度已用盡，推播可能會被官方擋下")
    quota_line = format_quota_line(quota, delta=1)
    text = f"📈 {title}\n\n💡 核心總結\n{tldr}\n\n📝 完整整理（Notion）\n{notion_url}"
    if quota_line:
        text += f"\n\n{quota_line}"
    push_text(token, user_id, text)
    if quota_line:
        print(f"  {quota_line.replace(chr(10), ' ｜ ')}")


def budget_alert_text(month: str, cost_usd: float, limit_usd: float) -> str:
    return (
        f"⚠️ Gemini 額度安全煞車已啟動（{month}）\n\n"
        f"本月累計估算花費已達 ${cost_usd:.2f} USD"
        f"（安全上限 ${limit_usd:.2f} USD，為 $10 贈金保留 $1 緩衝）。\n\n"
        "機器人已自動暫停解析新影片，確保不會超額扣款；下個月 1 號會自動歸零恢復運作。"
    )


def push_budget_alert(token: str, user_id: str, month: str, cost_usd: float, limit_usd: float) -> None:
    push_text(token, user_id, budget_alert_text(month, cost_usd, limit_usd))
