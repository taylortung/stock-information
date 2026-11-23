"""Notion API：建立頁面（結構化版型：重點 → 個股表格 → 操作邏輯 → 風險 → 時間軸）。"""
import re

import requests

PAGES_URL = "https://api.notion.com/v1/pages"
BLOCKS_URL = "https://api.notion.com/v1/blocks/{block_id}/children"
NOTION_VERSION = "2022-06-28"
MAX_TEXT = 2000   # 單一 rich_text 上限
MAX_CHILDREN = 100  # 單次 children 上限

TS_RE = re.compile(r"^\s*\[(\d+):(\d{1,2})(?::(\d{1,2}))?\]\s*")
STANCE_ICON = (("多", "🟢"), ("買", "🟢"), ("空", "🔴"), ("賣", "🔴"), ("避", "🔴"), ("觀望", "🟡"), ("中立", "🟡"))


def _rt(text: str, bold: bool = False, link: str | None = None, code: bool = False) -> list:
    item = {"type": "text", "text": {"content": text[:MAX_TEXT]}}
    if link:
        item["text"]["link"] = {"url": link}
    if bold or code:
        item["annotations"] = {"bold": bold, "code": code}
    return [item]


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
    """時間軸重點：開頭的 [MM:SS] 變成可點擊跳轉的連結。"""
    m = TS_RE.match(point)
    if not m:
        return _block("bulleted_list_item", _rt(point))
    a, b, c = int(m.group(1)), int(m.group(2)), m.group(3)
    _, link = _timestamp_link(video_url, a, b, int(c) if c is not None else None)
    label = m.group(0).strip()
    rest = point[m.end():]
    return _block("bulleted_list_item", _rt(label, link=link, code=True) + _rt(" " + rest))


def _stance_cell(stance: str) -> str:
    for key, icon in STANCE_ICON:
        if key in stance:
            return f"{icon} {stance}"
    return stance or "—"


def _stocks_table(stocks: list) -> dict | None:
    rows = []
    for s in stocks:
        if isinstance(s, dict):
            name = str(s.get("name", "")).strip()
            stance = str(s.get("stance", "")).strip()
            note = str(s.get("note", "")).strip()
        else:
            name, stance, note = str(s).strip(), "", ""
        if name:
            rows.append((name, _stance_cell(stance), note or "—"))
    if not rows:
        return None

    def row(cells):
        return {"object": "block", "type": "table_row", "table_row": {"cells": cells}}

    header = row([_rt("標的 / 族群", bold=True), _rt("看法", bold=True), _rt("理由與操作重點", bold=True)])
    body = [row([_rt(n, bold=True), _rt(st), _rt(note)]) for n, st, note in rows]
    return {
        "object": "block",
        "type": "table",
        "table": {
            "table_width": 3,
            "has_column_header": True,
            "has_row_header": False,
            "children": [header] + body[:97],  # table children 上限 100
        },
    }


def _clean_list(items) -> list[str]:
    return [str(i).strip() for i in (items or []) if str(i).strip()]


def _build_blocks(tldr: str, points: list[str], url: str, extra: dict | None = None) -> list:
    extra = extra or {}
    blocks = [
        _block("callout", _rt(tldr or "（無摘要）"), icon={"type": "emoji", "emoji": "💡"}, color="yellow_background"),
        {"object": "block", "type": "bookmark", "bookmark": {"url": url}},
    ]

    takeaways = _clean_list(extra.get("key_takeaways"))
    if takeaways:
        blocks.append(_heading("🎯 主持人最強調的重點"))
        blocks += [_block("numbered_list_item", _rt(t)) for t in takeaways]

    table = _stocks_table(extra.get("stocks") or [])
    if table:
        blocks.append(_heading("📊 個股 / 族群觀點"))
        blocks.append(table)

    logic = _clean_list(extra.get("logic"))
    if logic:
        blocks.append(_heading("🧭 操作邏輯與關鍵價位"))
        blocks += [_block("bulleted_list_item", _rt(t)) for t in logic]

    risks = _clean_list(extra.get("risks"))
    if risks:
        blocks.append(_block("callout", _rt("⚠️ 風險提醒\n" + "\n".join(f"• {r}" for r in risks)),
                             icon={"type": "emoji", "emoji": "⚠️"}, color="red_background"))

    if points:
        blocks.append(_heading("🕐 時間軸重點（點時間可跳到該段）"))
        blocks += [_point_block(p, url) for p in points]
    return blocks


def create_page(token: str, db_id: str, title: str, tldr: str, points: list[str], video_url: str,
                extra: dict | None = None) -> str:
    """建立頁面並回傳頁面網址。extra 為選填：key_takeaways / stocks / logic / risks。"""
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
    return page["url"]
