"""Notion API：建立頁面（結構化版型：日期 → 摘要 → 核心見解 → 個股四欄深度表格 → 主持人操作 → 操作邏輯 → 特別提及 → 風險 → 行動建議 → 時間軸 → 原片書籤）。"""
import re

import requests

PAGES_URL = "https://api.notion.com/v1/pages"
BLOCKS_URL = "https://api.notion.com/v1/blocks/{block_id}/children"
NOTION_VERSION = "2022-06-28"
MAX_TEXT = 2000   # 單一 rich_text 上限
MAX_CHILDREN = 100  # 單次 children 上限
TOP_POINTS = 0  # 時間軸全部收在折疊區塊，點擊即可一鍵展開

TS_RE = re.compile(r"^\s*\[(\d+):(\d{1,2})(?::(\d{1,2}))?\]\s*")
TOKEN_RE = re.compile(r"(\*\*[^*]+\*\*|【[^】]+】)")
STANCE_ICON = (("多", "🟢"), ("買", "🟢"), ("空", "🔴"), ("賣", "🔴"), ("避", "🔴"), ("觀望", "🟡"), ("中立", "🟡"))


def _rt(text: str, bold: bool = False, link: str | None = None, code: bool = False) -> list:
    item = {"type": "text", "text": {"content": text[:MAX_TEXT]}}
    if link:
        item["text"]["link"] = {"url": link}
    if bold or code:
        item["annotations"] = {"bold": bold, "code": code}
    return [item]


def _rt_smart(text: str) -> list:
    """將 【小標】 與 **重點** 自動轉為 Notion 粗體，兼顧細節與掃讀。"""
    items = []
    for part in TOKEN_RE.split(text):
        if not part:
            continue
        if part.startswith("**") and part.endswith("**") and len(part) > 4:
            items.extend(_rt(part[2:-2], bold=True))
        elif part.startswith("【") and part.endswith("】"):
            items.extend(_rt(part, bold=True))
        else:
            items.extend(_rt(part))
    return items or _rt(text)


def _block(kind: str, rich_text: list, **extra) -> dict:
    return {"object": "block", "type": kind, kind: {"rich_text": rich_text, **extra}}


def _heading(text: str) -> dict:
    return _block("heading_2", _rt(text))


def _timestamp_link(video_url: str, h_or_m: int, m_or_s: int, s: int | None) -> tuple[int, str]:
    """[MM:SS] 或 [H:MM:SS] → (秒數, 連結)。"""
    seconds = h_or_m * 3600 + m_or_s * 60 + s if s is not None else h_or_m * 60 + m_or_s
    sep = "&" if "?" in video_url else "?"
    return seconds, f"{video_url}{sep}t={seconds}"


def _point_block(point: str, video_url: str) -> dict:
    """時間軸重點：開頭的 [MM:SS] 變成可點擊跳轉的連結，後文自動套用粗體小標。"""
    m = TS_RE.match(point)
    if not m:
        return _block("bulleted_list_item", _rt_smart(point))
    a, b, c = int(m.group(1)), int(m.group(2)), m.group(3)
    _, link = _timestamp_link(video_url, a, b, int(c) if c is not None else None)
    label = m.group(0).strip()
    rest = point[m.end():]
    return _block("bulleted_list_item", _rt(label, link=link, code=True) + _rt_smart(" " + rest))


def _stance_cell(stance: str) -> str:
    if any(icon in stance for icon in ("🟢", "🔴", "🟡")):
        return stance
    for key, icon in STANCE_ICON:
        if key in stance:
            return f"{icon} {stance}"
    return stance or "—"


def _prefix(text: str, prefix: str) -> str:
    return text if text.startswith(prefix.strip()) else f"{prefix}{text}"


def _stocks_table(stocks: list) -> dict | None:
    rows = []
    for s in stocks:
        if isinstance(s, dict):
            name = str(s.get("name", "")).strip()
            stance = str(s.get("stance", "")).strip()
            reason = str(s.get("reason") or s.get("note") or "").strip()
            strategy = str(s.get("strategy") or s.get("operation") or "").strip()
        else:
            name, stance, reason, strategy = str(s).strip(), "", "", ""
        if name:
            rows.append((name, _stance_cell(stance), reason or "—", strategy or "—"))
    if not rows:
        return None

    def row(cells):
        return {"object": "block", "type": "table_row", "table_row": {"cells": cells}}

    header = row([
        _rt("標的 / 族群", bold=True),
        _rt("看法", bold=True),
        _rt("主持人詳細觀點與理由", bold=True),
        _rt("操作策略與關鍵價位", bold=True),
    ])
    body = [
        row([_rt(n, bold=True), _rt(st), _rt_smart(r), _rt_smart(op)])
        for n, st, r, op in rows
    ]
    return {
        "object": "block",
        "type": "table",
        "table": {
            "table_width": 4,
            "has_column_header": True,
            "has_row_header": False,
            "children": [header] + body[:97],  # table children 上限 100
        },
    }


def _clean_list(items) -> list[str]:
    out = []
    for i in items or []:
        if isinstance(i, dict):
            vals = [str(v).strip() for v in i.values() if str(v).strip()]
            s = vals[0] if len(vals) == 1 else "：".join(vals)
        else:
            s = str(i).strip()
        if s:
            out.append(s)
    return out


def _build_blocks(tldr: str, points: list[str], url: str, extra: dict | None = None) -> list:
    """組合 Notion 頁面區塊。extra 可選：date / key_takeaways / stocks / host_trades / logic / highlights / risks / action。"""
    extra = extra or {}
    blocks = [
        _block(
            "callout",
            _rt("這是劉沛琪這個人最新影片的解析重點整理", bold=True),
            icon={"type": "emoji", "emoji": "📺"},
            color="gray_background",
        )
    ]

    if extra.get("date"):
        blocks.append(_block("heading_3", _rt(f"🗓 {str(extra['date']).strip()}")))

    blocks.append(_block("callout", _rt_smart(tldr or "（無摘要）"), icon={"type": "emoji", "emoji": "💡"}, color="yellow_background"))

    takeaways = _clean_list(extra.get("key_takeaways"))
    if takeaways:
        blocks.append(_heading("📋 主持人核心見解與盤勢觀點"))
        blocks += [_block("numbered_list_item", _rt_smart(t)) for t in takeaways]

    table = _stocks_table(extra.get("stocks") or [])
    if table:
        blocks.append(_heading("📊 個股 / 族群深度觀點"))
        blocks.append(table)

    host_trades = _clean_list(extra.get("host_trades"))
    if host_trades:
        blocks.append(_heading("💼 主持人實戰操作與部位動態"))
        blocks += [_block("bulleted_list_item", _rt_smart(_prefix(t, "🎯 "))) for t in host_trades]

    logic = _clean_list(extra.get("logic"))
    if logic:
        blocks.append(_heading("🧭 操作邏輯與關鍵策略"))
        blocks += [_block("bulleted_list_item", _rt_smart(_prefix(t, "⚙️ "))) for t in logic]

    highlights = _clean_list(extra.get("highlights"))
    if highlights:
        blocks.append(_heading("✨ 主持人特別提及與獨門觀察"))
        blocks += [_block("bulleted_list_item", _rt_smart(_prefix(h, "💡 "))) for h in highlights]

    risks = _clean_list(extra.get("risks"))
    if risks:
        blocks.append(
            _block(
                "callout",
                _rt_smart("⚠️ 風險提醒與避開標的\n" + "\n".join(_prefix(r, "❗ ") for r in risks)),
                icon={"type": "emoji", "emoji": "⚠️"},
                color="red_background",
            )
        )

    actions = _clean_list(extra.get("action") or extra.get("actions"))
    if actions:
        blocks.append(_heading("🚀 本集行動建議"))
        blocks += [_block("bulleted_list_item", _rt_smart(a)) for a in actions]

    if points:
        blocks.append(_heading("🕐 時間軸詳細筆記（點時間可跳到該段）"))
        blocks += [_point_block(p, url) for p in points[:TOP_POINTS]]
        rest = points[TOP_POINTS:]
        if rest:
            for idx in range(0, len(rest), MAX_CHILDREN):
                chunk = rest[idx : idx + MAX_CHILDREN]
                if len(rest) <= MAX_CHILDREN:
                    label = (
                        f"📂 點擊展開全部 {len(rest)} 條時間軸詳細筆記"
                        if TOP_POINTS == 0
                        else f"📂 展開其餘 {len(rest)} 個時間軸重點"
                    )
                else:
                    start_n = TOP_POINTS + idx + 1
                    end_n = TOP_POINTS + idx + len(chunk)
                    label = f"📂 點擊展開時間軸詳細筆記（第 {start_n}~{end_n} 條）"
                blocks.append(
                    {
                        "object": "block",
                        "type": "toggle",
                        "toggle": {
                            "rich_text": _rt(label),
                            "children": [_point_block(p, url) for p in chunk],
                        },
                    }
                )

    blocks.append(_heading("📹 原始影片"))
    blocks.append({"object": "block", "type": "bookmark", "bookmark": {"url": url}})
    return blocks


def create_page(
    token: str,
    db_id: str,
    title: str,
    tldr: str,
    points: list[str],
    video_url: str,
    extra: dict | None = None,
) -> str:
    """建立頁面並回傳頁面網址。extra 為選填：date / key_takeaways / stocks / host_trades / logic / highlights / risks / action。"""
    headers = {
        "Authorization": f"Bearer {token}",
        "Notion-Version": NOTION_VERSION,
        "Content-Type": "application/json",
    }
    blocks = _build_blocks(tldr, points, video_url, extra)
    body = {
        "parent": {"database_id": db_id},
        "properties": {"名稱": {"title": _rt(title)}},
        "children": blocks[:MAX_CHILDREN],
    }
    resp = requests.post(PAGES_URL, headers=headers, json=body, timeout=30)
    if not resp.ok:
        raise RuntimeError(f"Notion 建立頁面失敗 HTTP {resp.status_code}: {resp.text[:500]}")
    page = resp.json()

    # 超過 100 個 block 時分批追加
    rest = blocks[MAX_CHILDREN:]
    for i in range(0, len(rest), MAX_CHILDREN):
        r = requests.patch(
            BLOCKS_URL.format(block_id=page["id"]),
            headers=headers,
            json={"children": rest[i : i + MAX_CHILDREN]},
            timeout=30,
        )
        if not r.ok:
            raise RuntimeError(f"Notion 追加內容失敗 HTTP {r.status_code}: {r.text[:500]}")
    return page.get("public_url") or page["url"]
