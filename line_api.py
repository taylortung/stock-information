"""LINE Messaging API：推播（單人 Push / 多人 Multicast / 全員 Broadcast）與查詢當月 200 則免費額度。"""
import time
import requests

PUSH_URL = "https://api.line.me/v2/bot/message/push"
MULTICAST_URL = "https://api.line.me/v2/bot/message/multicast"
BROADCAST_URL = "https://api.line.me/v2/bot/message/broadcast"
QUOTA_URL = "https://api.line.me/v2/bot/message/quota"
CONSUMPTION_URL = "https://api.line.me/v2/bot/message/quota/consumption"
MAX_LEN = 5000
LOW_QUOTA_WARN = 30  # 剩餘 <= 30 則時在推播內加註醒目提醒
MAX_FLEX_STOCKS = 6
MAX_CAROUSEL_BUBBLES = 10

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
    max_attempts = 3
    for attempt in range(1, max_attempts + 1):
        try:
            with requests.Session() as session:
                q_resp = session.get(QUOTA_URL, headers=headers, timeout=15)
                c_resp = session.get(CONSUMPTION_URL, headers=headers, timeout=15)
            if not q_resp.ok or not c_resp.ok:
                transient = any(
                    r.status_code == 429 or r.status_code >= 500
                    for r in (q_resp, c_resp)
                )
                if transient and attempt < max_attempts:
                    time.sleep(1.5)
                    continue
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
        except requests.RequestException as exc:
            if attempt < max_attempts:
                time.sleep(1.5)
                continue
            print(f"  [警告] LINE 額度查詢異常：{exc}")
            return None
        except Exception as exc:  # noqa: BLE001
            print(f"  [警告] LINE 額度查詢異常：{exc}")
            return None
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
    """依目標模式發送 LINE 訊息（含 Session 復用與 3 次重試），回傳 (mode, target_count_or_0_for_broadcast)。"""
    mode, ids = _parse_targets(user_id)
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    if mode == "broadcast":
        url, payload, count = BROADCAST_URL, {"messages": messages}, 0
    elif mode == "multicast":
        targets = ids[:500]
        url, payload, count = MULTICAST_URL, {"to": targets, "messages": messages}, len(targets)
    else:
        url, payload, count = PUSH_URL, {"to": ids[0], "messages": messages}, 1

    max_attempts = 3
    last_err = ""
    with requests.Session() as session:
        for attempt in range(1, max_attempts + 1):
            try:
                resp = session.post(url, headers=headers, json=payload, timeout=30)
                if resp.ok:
                    return mode, count
                last_err = f"HTTP {resp.status_code}: {resp.text[:500]}"
                transient = resp.status_code == 429 or resp.status_code >= 500
                if transient and attempt < max_attempts:
                    time.sleep(1.5 * attempt)
                    continue
                break
            except requests.RequestException as exc:
                last_err = str(exc)
                if attempt < max_attempts:
                    time.sleep(1.5 * attempt)
                    continue
                break
    raise RuntimeError(f"LINE {mode} 推播失敗 {last_err}")


def push_text(token: str, user_id: str, text: str) -> None:
    clean = (text or "").strip() or "（無內容）"
    if len(clean) > MAX_LEN:
        clean = clean[: MAX_LEN - 1] + "…"
    _send_messages(token, user_id, [{"type": "text", "text": clean}])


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


def _clamp_text(text: str, limit: int) -> str:
    clean = (text or "").strip()
    if len(clean) <= limit:
        return clean
    return clean[: max(limit - 1, 0)] + "…"


def build_summary_bubble(
    title: str,
    tldr: str,
    notion_url: str,
    video_url: str = "",
    date: str = "",
    stocks: list[dict] | None = None,
    quota_line: str = "",
    badge_suffix: str = "",
    max_tldr: int = 1000,
    channel_name: str = "",
) -> dict:
    """建立單張 LINE Flex Bubble 卡片。"""
    ch = (channel_name or "").strip() or "一綺聊股"
    header_top = [
        {"type": "text", "text": f"{ch} · 盤勢速報{badge_suffix}", "color": "#38BDF8", "size": "xs", "weight": "bold", "flex": 1}
    ]
    if date:
        header_top.append({"type": "text", "text": date, "color": "#94A3B8", "size": "xs", "align": "end", "flex": 0})

    summary_text = _clamp_text(tldr, max_tldr) or "（無摘要）"
    body_contents: list[dict] = [
        {"type": "text", "text": "💡 核心總結", "weight": "bold", "size": "sm", "color": "#0F172A"},
        {"type": "text", "text": summary_text, "size": "sm", "color": "#334155", "wrap": True, "margin": "sm"},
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

    return {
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
                {"type": "text", "text": (title or "").strip()[:160] or "（無標題）", "color": "#FFFFFF", "size": "md", "weight": "bold", "wrap": True, "maxLines": 3},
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
    }


def build_summary_flex(
    title: str,
    tldr: str,
    notion_url: str,
    video_url: str = "",
    date: str = "",
    stocks: list[dict] | None = None,
    quota_line: str = "",
    channel_name: str = "",
) -> dict:
    """建立單張 LINE Flex Message 卡片（1 則推播額度，支援按鈕與重點個股速覽）。"""
    alt = _clamp_text(f"📈 {title}", 390)
    bubble = build_summary_bubble(
        title=title,
        tldr=tldr,
        notion_url=notion_url,
        video_url=video_url,
        date=date,
        stocks=stocks,
        quota_line=quota_line,
        channel_name=channel_name,
    )
    return {"type": "flex", "altText": alt, "contents": bubble}


def build_summaries_flex(items: list[dict], quota_line: str = "") -> dict:
    """1 筆時回傳單張 Bubble；2 筆以上打包為 Carousel 多頁輪播（只扣 1 次推播額度）。"""
    if len(items) == 1:
        item = items[0]
        return build_summary_flex(
            title=item.get("title", ""),
            tldr=item.get("tldr", ""),
            notion_url=item.get("notion_url", ""),
            video_url=item.get("video_url", ""),
            date=item.get("date", ""),
            stocks=item.get("stocks"),
            quota_line=quota_line,
            channel_name=item.get("channel", ""),
        )

    total = len(items)
    bubbles = [
        build_summary_bubble(
            title=item.get("title", ""),
            tldr=item.get("tldr", ""),
            notion_url=item.get("notion_url", ""),
            video_url=item.get("video_url", ""),
            date=item.get("date", ""),
            stocks=item.get("stocks"),
            quota_line=quota_line,
            badge_suffix=f" ({idx}/{total})",
            max_tldr=300,
            channel_name=item.get("channel", ""),
        )
        for idx, item in enumerate(items, start=1)
    ]
    first_title = items[0].get("title", "") if items else ""
    alt = _clamp_text(f"📈 今日共 {total} 部新片速報：{first_title}", 390)
    return {"type": "flex", "altText": alt, "contents": {"type": "carousel", "contents": bubbles}}


def push_summaries(token: str, user_id: str, items: list[dict]) -> None:
    """將多筆影片摘要打包成 1 則 Flex Message（1 筆單卡 / 多筆 Carousel）推播。"""
    if not items:
        return
    batch = items[:MAX_CAROUSEL_BUBBLES]
    mode, ids = _parse_targets(user_id)
    quota = get_quota_status(token)
    if quota and quota.get("remaining") == 0:
        print("  [警告] LINE 本月免費訊息額度已用盡，推播可能會被官方擋下")
    delta = len(ids) if mode != "broadcast" else 0
    quota_line = format_quota_line(quota, delta=delta)
    flex_msg = build_summaries_flex(batch, quota_line=quota_line)
    _send_messages(token, user_id, [flex_msg])
    kind = f"Carousel {len(batch)} 張" if len(batch) > 1 else "單張卡片"
    if quota_line:
        print(f"  [{mode} · {kind}] {quota_line.replace(chr(10), ' ｜ ')}")
    else:
        print(f"  [{mode} · {kind}] 推播完成")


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
    push_summaries(
        token,
        user_id,
        [
            {
                "title": title,
                "tldr": tldr,
                "notion_url": notion_url,
                "video_url": video_url,
                "date": date,
                "stocks": stocks,
            }
        ],
    )


def budget_alert_text(month: str, cost_usd: float, limit_usd: float) -> str:
    return (
        f"⚠️ Gemini 額度安全煞車已啟動（{month}）\n\n"
        f"本月累計估算花費已達 ${cost_usd:.2f} USD"
        f"（安全上限 ${limit_usd:.2f} USD，為 $10 贈金保留 $1 緩衝）。\n\n"
        "機器人已自動暫停解析新影片，確保不會超額扣款；下個月 1 號會自動歸零恢復運作。"
    )


def push_budget_alert(token: str, user_id: str, month: str, cost_usd: float, limit_usd: float) -> None:
    push_text(token, user_id, budget_alert_text(month, cost_usd, limit_usd))
