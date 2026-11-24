"""Notion API：建立頁面（清晰視覺層級：灰色導覽列 → 黃底摘要 Callout → H2 主分類＋原生清單 → H3 個股卡片（>3 檔加總覽表）→ 紅底風險 Callout → 收合時間軸 → 影片書籤）。"""
import re

import requests

PAGES_URL = "https://api.notion.com/v1/pages"
BLOCKS_URL = "https://api.notion.com/v1/blocks/{block_id}/children"
NOTION_VERSION = "2022-06-28"
MAX_TEXT = 2000   # 單一 rich_text 上限
MAX_CHILDREN = 100  # 單次 children 上限
TOP_POINTS = 0  # 時間軸全部收在折疊區塊，點擊即可一鍵展開
OVERVIEW_THRESHOLD = 3  # 超過 3 檔個股時，自動在上方加入 3 欄快速總覽表

TS_RE = re.compile(r"^\s*\[(\d+):(\d{1,2})(?::(\d{1,2}))?\]\s*")
TOKEN_RE = re.compile(r"(\*\*[^*]+\*\*|【[^】]+】)")
LEAD_BRACKET_RE = re.compile(r"^【([^】]+)】\s*[:：]?\s*")
STANCE_ICON = (("多", "🟢"), ("買", "🟢"), ("空", "🔴"), ("賣", "🔴"), ("避", "🔴"), ("觀望", "🟡"), ("中立", "🟡"))


def _rt(text: str, bold: bool = False, link: str | None = None, code: bool = False, color: str | None = None) -> list:
    item = {"type": "text", "text": {"content": text[:MAX_TEXT]}}
    if link:
        item["text"]["link"] = {"url": link}
    ann: dict = {}
    if bold:
        ann["bold"] = True
    if code:
        ann["code"] = True
    if color:
        ann["color"] = color
    if ann:
        item["annotations"] = ann
    return [item]


def _normalize_label(text: str) -> str:
    """將開頭的 【小標】 轉成俐落的 **小標**：，減少視覺括號噪點。"""
    return LEAD_BRACKET_RE.sub(r"**\1**：", text.strip())


def _rt_smart(text: str) -> list:
    """將 **重點** 與 【小標】 自動轉為 Notion 粗體，其餘維持正常細字。"""
    cleaned = _normalize_label(text)
    items = []
    for part in TOKEN_RE.split(cleaned):
        if not part:
            continue
        if part.startswith("**") and part.endswith("**") and len(part) > 4:
            items.extend(_rt(part[2:-2], bold=True))
        elif part.startswith("【") and part.endswith("】"):
            items.extend(_rt(part[1:-1], bold=True))
        else:
            items.extend(_rt(part))
    return items or _rt(cleaned)


def _block(kind: str, rich_text: list, **extra) -> dict:
    return {"object": "block", "type": kind, kind: {"rich_text": rich_text, **extra}}


def _heading(text: str) -> dict:
    return _block("heading_2", _rt(text))


def _divider() -> dict:
    return {"object": "block", "type": "divider", "divider": {}}


def _timestamp_link(video_url: str, h_or_m: int, m_or_s: int, s: int | None) -> tuple[int, str]:
    """[MM:SS] 或 [H:MM:SS] → (秒數, 連結)。"""
    seconds = h_or_m * 3600 + m_or_s * 60 + s if s is not None else h_or_m * 60 + m_or_s
    sep = "&" if "?" in video_url else "?"
    return seconds, f"{video_url}{sep}t={seconds}"


def _point_block(point: str, video_url: str) -> dict:
    """時間軸重點：原生條列清單，開頭 [MM:SS] 變成可點擊跳轉連結。"""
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


def _short_level(s: dict, strategy: str) -> str:
    lvl = str(s.get("key_level") or "").strip()
    if lvl:
        return lvl.replace("**", "")
    plain = strategy.replace("**", "").strip()
    if not plain:
        return "—"
    first = re.split(r"[；;。]", plain)[0].strip()
    return first[:26] + "…" if len(first) > 26 else first


def _overview_table(parsed_stocks: list[tuple[str, str, str, str, str]]) -> dict | None:
    """超過 3 檔個股時，在個股區最上方加入精簡 3 欄快速總覽表。"""
    if len(parsed_stocks) <= OVERVIEW_THRESHOLD:
        return None

    def row(cells):
        return {"object": "block", "type": "table_row", "table_row": {"cells": cells}}

    header = row([_rt("標的", bold=True), _rt("方向", bold=True), _rt("關鍵觀察位", bold=True)])
    body = [row([_rt(name, bold=True), _rt(st), _rt(lvl)]) for name, st, lvl, _, _ in parsed_stocks]
    return {
        "object": "block",
        "type": "table",
        "table": {
            "table_width": 3,
            "has_column_header": True,
            "has_row_header": False,
            "children": [header] + body[:97],
        },
    }


def _stock_section(stocks: list) -> list:
    """個股區：超過 3 檔先放 3 欄快速總覽表，底下每檔用 H3 標題＋原生條列（懸掛縮排）。"""
    parsed = []
    for s in stocks:
        if isinstance(s, dict):
            name = str(s.get("name", "")).strip()
            stance = str(s.get("stance", "")).strip()
            reason = str(s.get("reason") or s.get("note") or "").strip()
            strategy = str(s.get("strategy") or s.get("operation") or "").strip()
            lvl = _short_level(s, strategy)
        else:
            name, stance, reason, strategy, lvl = str(s).strip(), "", "", "", "—"
        if name:
            parsed.append((name, _stance_cell(stance), lvl, reason, strategy))

    if not parsed:
        return []

    blocks: list = []
    table = _overview_table(parsed)
    if table:
        blocks.append(table)

    for name, st, _, reason, strategy in parsed:
        title = f"{st}｜{name}" if st != "—" else name
        blocks.append(_block("heading_3", _rt(title)))
        if reason:
            blocks.append(_block("bulleted_list_item", _rt("觀點與理由：", bold=True) + _rt_smart(reason)))
        if strategy:
            blocks.append(_block("bulleted_list_item", _rt("操作與價位：", bold=True) + _rt_smart(strategy)))
    return blocks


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


def _append_section(blocks: list, title: str, items_blocks: list, add_divider: bool = True) -> None:
    if not items_blocks:
        return
    if add_divider and blocks:
        blocks.append(_divider())
    blocks.append(_heading(title))
    blocks.extend(items_blocks)


def _build_blocks(tldr: str, points: list[str], url: str, extra: dict | None = None) -> list:
    """組合 Notion 頁面區塊。extra 可選：date / key_takeaways / stocks / host_trades / logic / highlights / risks / action。"""
    extra = extra or {}
    meta_text = "📺 這是劉沛琪這個人最新影片的解析重點整理"
    if extra.get("date"):
        meta_text += f" ｜ 🗓 {str(extra['date']).strip()}"

    blocks = [
        _block("paragraph", _rt(meta_text, color="gray")),
        _block("callout", _rt_smart(tldr or "（無摘要）"), icon={"type": "emoji", "emoji": "💡"}, color="yellow_background"),
    ]

    takeaways = _clean_list(extra.get("key_takeaways"))
    _append_section(
        blocks,
        "📋 主持人核心見解與盤勢觀點",
        [_block("numbered_list_item", _rt_smart(t)) for t in takeaways],
    )

    _append_section(
        blocks,
        "📊 個股 / 族群深度觀點",
        _stock_section(extra.get("stocks") or []),
    )

    host_trades = _clean_list(extra.get("host_trades"))
    _append_section(
        blocks,
        "💼 主持人實戰操作與部位動態",
        [_block("bulleted_list_item", _rt_smart(t)) for t in host_trades],
    )

    logic = _clean_list(extra.get("logic"))
    _append_section(
        blocks,
        "🧭 操作邏輯與關鍵策略",
        [_block("bulleted_list_item", _rt_smart(t)) for t in logic],
    )

    highlights = _clean_list(extra.get("highlights"))
    _append_section(
        blocks,
        "✨ 主持人特別提及與獨門觀察",
        [_block("bulleted_list_item", _rt_smart(h)) for h in highlights],
    )

    actions = _clean_list(extra.get("action") or extra.get("actions"))
    _append_section(
        blocks,
        "🚀 本集行動建議",
        [_block("bulleted_list_item", _rt_smart(a)) for a in actions],
    )

    risks = _clean_list(extra.get("risks"))
    if risks:
        blocks.append(_divider())
        risk_rt = _rt("風險提醒與避開標的\n", bold=True)
        for idx, r in enumerate(risks):
            if idx > 0:
                risk_rt.extend(_rt("\n"))
            risk_rt.extend(_rt("• ") + _rt_smart(r))
        blocks.append(_block("callout", risk_rt, icon={"type": "emoji", "emoji": "⚠️"}, color="red_background"))

    if points:
        blocks.append(_divider())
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

    blocks.append(_divider())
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
