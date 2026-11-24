"""LINE Messaging API：推播（單人 Push / 多人 Multicast / 全員 Broadcast）與查詢當月 200 則免費額度。"""
import requests

PUSH_URL = "https://api.line.me/v2/bot/message/push"
MULTICAST_URL = "https://api.line.me/v2/bot/message/multicast"
BROADCAST_URL = "https://api.line.me/v2/bot/message/broadcast"
QUOTA_URL = "https://api.line.me/v2/bot/message/quota"
CONSUMPTION_URL = "https://api.line.me/v2/bot/message/quota/consumption"
MAX_LEN = 5000
LOW_QUOTA_WARN = 30  # 剩餘 <= 30 則時在推播內加註醒目提醒
MAX_FLEX_STOCKS = 6

STANCE_ICON = (
    ("多", "🟢"),
    ("買", "🟢"),
    ("空", "🔴"),
    ("賣", "🔴"),
    ("避", "🔴"),
    ("觀望", "🟡"),
    ("中立", "🟡"),
)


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


def _parse_targets(user_id: str) -> tuple[str, list[str]]:
    """解析 LINE_USER_ID：'broadcast'/'all' → 群發，逗號分隔 → 多人，單一 ID → 單推。"""
    raw = (user_id or "").strip()
    if raw.lower() in ("broadcast", "all", "*"):
        return "broadcast", []
    ids = [part.strip() for part in raw.replace("\n", ",").split(",") if part.strip()]
    if len(ids) > 1:
        return "multicast", ids
    if len(ids) == 1:
        return "push", ids
    raise ValueError("LINE_USER_ID 未設定")


def _send_messages(token: str, user_id: str, messages: list[dict]) -> tuple[str, int]:
    """依目標模式發送 LINE 訊息，回傳 (mode, target_count_or_0_for_broadcast)。"""
    mode, ids = _parse_targets(user_id)
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    if mode == "broadcast":
        resp = requests.post(BROADCAST_URL, headers=headers, json={"messages": messages}, timeout=30)
        count = 0
    elif mode == "multicast":
        resp = requests.post(MULTICAST_URL, headers=headers, json={"to": ids[:500], "messages": messages}, timeout=30)
        count = len(ids[:500])
    else:
        resp = requests.post(PUSH_URL, headers=headers, json={"to": ids[0], "messages": messages}, timeout=30)
        count = 1
    if not resp.ok:
        raise RuntimeError(f"LINE {mode} 推播失敗 HTTP {resp.status_code}: {resp.text[:500]}")
    return mode, count


def push_text(token: str, user_id: str, text: str) -> None:
    if len(text) > MAX_LEN:
        text = text[: MAX_LEN - 1] + "…"
    _send_messages(token, user_id, [{"type": "text", "text": text}])


def _stance_icon(stance: str) -> str:
    for icon in ("🟢", "🔴", "🟡"):
        if icon in stance:
            return icon
    for key, icon in STANCE_ICON:
        if key in stance:
            return icon
    return "⚪"


def _stock_row(stock: dict) -> dict:
    name = str(stock.get("name") or "").strip() or "未命名標的"
    stance = str(stock.get("stance") or "").strip()
    icon = _stance_icon(stance)
    clean_stance = stance.replace("🟢", "").replace("🔴", "").replace("🟡", "").strip() or "—"
    return {
        "type": "box",
        "layout": "horizontal",
        "contents": [
            {"type": "text", "text": f"{icon} {name}", "size": "sm", "color": "#1E293B", "weight": "bold", "flex": 3, "wrap": True},
            {"type": "text", "text": clean_stance, "size": "xs", "color": "#64748B", "align": "end", "gravity": "center", "flex": 1},
        ],
        "spacing": "sm",
    }


def build_summary_flex(
    title: str,
    tldr: str,
    notion_url: str,
    video_url: str = "",
    date: str = "",
    stocks: list[dict] | None = None,
    quota_line: str = "",
) -> dict:
    """建立 LINE Flex Message 卡片（1 則推播額度，支援按鈕與重點個股速覽）。"""
    header_top = [
        {"type": "text", "text": "一綺聊股 · 盤勢速報", "color": "#38BDF8", "size": "xs", "weight": "bold", "flex": 3}
    ]
    if date:
        header_top.append({"type": "text", "text": date, "color": "#94A3B8", "size": "xs", "align": "end", "flex": 1})

    body_contents: list[dict] = [
        {"type": "text", "text": "💡 核心總結", "weight": "bold", "size": "sm", "color": "#0F172A"},
        {"type": "text", "text": (tldr or "（無摘要）")[:1000], "size": "sm", "color": "#334155", "wrap": True, "margin": "sm"},
    ]

    valid_stocks = [s for s in (stocks or []) if isinstance(s, dict) and s.get("name")]
    if valid_stocks:
        body_contents.append({"type": "separator", "margin": "lg"})
        body_contents.append(
            {"type": "text", "text": "📊 焦點個股方向", "weight": "bold", "size": "sm", "color": "#0F172A", "margin": "lg"}
        )
        stock_box_items = [_stock_row(s) for s in valid_stocks[:MAX_FLEX_STOCKS]]
        if len(valid_stocks) > MAX_FLEX_STOCKS:
            extra_n = len(valid_stocks) - MAX_FLEX_STOCKS
            stock_box_items.append(
                {"type": "text", "text": f"…另有 {extra_n} 檔個股，請開啟 Notion 查看完整分析", "size": "xs", "color": "#64748B", "wrap": True}
            )
        body_contents.append({"type": "box", "layout": "vertical", "margin": "sm", "spacing": "sm", "contents": stock_box_items})

    footer_contents: list[dict] = [
        {
            "type": "button",
            "style": "primary",
            "color": "#0284C7",
            "height": "sm",
            "action": {"type": "uri", "label": "📝 開啟完整 Notion 筆記", "uri": notion_url},
        }
    ]
    if video_url:
        footer_contents.append(
            {
                "type": "button",
                "style": "secondary",
                "height": "sm",
                "action": {"type": "uri", "label": "📺 前往 YouTube 原片", "uri": video_url},
            }
        )
    if quota_line:
        is_warn = "⚠️" in quota_line
        footer_contents.append(
            {
                "type": "text",
                "text": quota_line,
                "size": "xxs",
                "color": "#DC2626" if is_warn else "#64748B",
                "align": "center",
                "wrap": True,
                "margin": "sm",
            }
        )

    alt = f"📈 {title}"
    if len(alt) > 390:
        alt = alt[:389] + "…"

    return {
        "type": "flex",
        "altText": alt,
        "contents": {
            "type": "bubble",
            "size": "mega",
            "header": {
                "type": "box",
                "layout": "vertical",
                "backgroundColor": "#0F172A",
                "paddingAll": "18px",
                "spacing": "sm",
                "contents": [
                    {"type": "box", "layout": "horizontal", "contents": header_top},
                    {"type": "text", "text": title[:160], "color": "#FFFFFF", "size": "md", "weight": "bold", "wrap": True, "maxLines": 3},
                ],
            },
            "body": {
                "type": "box",
                "layout": "vertical",
                "paddingAll": "18px",
                "contents": body_contents,
            },
            "footer": {
                "type": "box",
                "layout": "vertical",
                "spacing": "sm",
                "paddingAll": "14px",
                "contents": footer_contents,
            },
        },
    }


def push_summary(
    token: str,
    user_id: str,
    title: str,
    tldr: str,
    notion_url: str,
    video_url: str = "",
    date: str = "",
    stocks: list[dict] | None = None,
) -> None:
    mode, ids = _parse_targets(user_id)
    quota = get_quota_status(token)
    if quota and quota.get("remaining") == 0:
        print("  [警告] LINE 本月免費訊息額度已用盡，推播可能會被官方擋下")
    delta = len(ids) if mode != "broadcast" else 0
    quota_line = format_quota_line(quota, delta=delta)
    flex_msg = build_summary_flex(
        title=title,
        tldr=tldr,
        notion_url=notion_url,
        video_url=video_url,
        date=date,
        stocks=stocks,
        quota_line=quota_line,
    )
    _send_messages(token, user_id, [flex_msg])
    if quota_line:
        print(f"  [{mode}] {quota_line.replace(chr(10), ' ｜ ')}")


def budget_alert_text(month: str, cost_usd: float, limit_usd: float) -> str:
    return (
        f"⚠️ Gemini 額度安全煞車已啟動（{month}）\n\n"
        f"本月累計估算花費已達 ${cost_usd:.2f} USD"
        f"（安全上限 ${limit_usd:.2f} USD，為 $10 贈金保留 $1 緩衝）。\n\n"
        "機器人已自動暫停解析新影片，確保不會超額扣款；下個月 1 號會自動歸零恢復運作。"
    )


def push_budget_alert(token: str, user_id: str, month: str, cost_usd: float, limit_usd: float) -> None:
    push_text(token, user_id, budget_alert_text(month, cost_usd, limit_usd))
