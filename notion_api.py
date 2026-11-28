"""Notion API：建立頁面（清晰視覺層級：灰色導覽列 → 黃底摘要 Callout → H2 主分類＋原生清單 → H3 個股卡片（>3 檔加總覽表）→ 紅底風險 Callout → 收合時間軸 → 影片書籤）。"""
import re
import time

import requests

PAGES_URL = "https://api.notion.com/v1/pages"
BLOCKS_URL = "https://api.notion.com/v1/blocks/{block_id}/children"
DBS_URL = "https://api.notion.com/v1/databases/{db_id}"
NOTION_VERSION = "2022-06-28"
MAX_TEXT = 2000   # 單一 rich_text 上限
MAX_CHILDREN = 100  # 單次 children 上限
TOP_POINTS = 0  # 時間軸全部收在折疊區塊，點擊即可一鍵展開
OVERVIEW_THRESHOLD = 3  # 超過 3 檔個股時，自動在上方加入 3 欄快速總覽表
_DB_PROPS_CACHE: dict[str, set[str]] = {}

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
    """將 **重點** 與 【小標】 自動轉為 Notion 粗體，其餘維持正常細字（上限 100 段以符合 API 限制）。"""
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
    if not items:
        return _rt(cleaned)
    if len(items) > 100:
        tail = "".join(i["text"]["content"] for i in items[99:])
        items = items[:99] + _rt(tail)
    return items


def _block(kind: str, rich_text: list, **extra) -> dict:
    return {"object": "block", "type": kind, kind: {"rich_text": rich_text, **extra}}


def _heading(text: str) -> dict:
    return _block("heading_1", _rt(text))


def _divider() -> dict:
    return {"object": "block", "type": "divider", "divider": {}}


def _timestamp_link(video_url: str, h_or_m: int, m_or_s: int, s: int | None) -> tuple[int, str]:
    """[MM:SS] 或 [H:MM:SS] → (秒數, 連結)。"""
    seconds = h_or_m * 3600 + m_or_s * 60 + s if s is not None else h_or_m * 60 + m_or_s
    sep = "&" if "?" in video_url else "?"
    return seconds, f"{video_url}{sep}t={seconds}"


def _point_block(point: str, video_url: str) -> dict:
    """時間軸重點：H3 放大字級，開頭 [MM:SS] 變成可點擊跳轉連結。"""
    m = TS_RE.match(point)
    if not m:
        return _block("heading_3", _rt_smart(point))
    a, b, c = int(m.group(1)), int(m.group(2)), m.group(3)
    _, link = _timestamp_link(video_url, a, b, int(c) if c is not None else None)
    label = m.group(0).strip()
    rest = point[m.end():]
    return _block("heading_3", _rt(label, link=link, code=True) + _rt_smart(" " + rest))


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
        blocks.append(_block("heading_2", _rt(title)))
        if reason:
            blocks.append(_block("heading_3", _rt("觀點與理由：", bold=True, color="blue") + _rt_smart(reason)))
        if strategy:
            blocks.append(_block("heading_3", _rt("操作與價位：", bold=True, color="orange") + _rt_smart(strategy)))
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
    """組合 Notion 頁面區塊。extra 可選：date / channel / key_takeaways / stocks / host_trades / logic / highlights / risks / action。"""
    extra = extra or {}
    ch = str(extra.get("channel") or "").strip()
    if ch and ch != "一綺聊股":
        meta_text = f"📺 {ch} 最新影片的解析重點整理"
    else:
        meta_text = "📺 這是劉沛琪這個人最新影片的解析重點整理"
    if extra.get("date"):
        meta_text += f" ｜ 🗓 {str(extra['date']).strip()}"

    blocks = [
        _block("heading_3", _rt(meta_text, color="gray")),
        _block("heading_3", _rt("💡 ") + _rt_smart(tldr or "（無摘要）"), color="yellow_background"),
    ]

    takeaways = _clean_list(extra.get("key_takeaways"))
    _append_section(
        blocks,
        "📋 主持人核心見解與盤勢觀點",
        [_block("heading_3", _rt(f"{idx}. ") + _rt_smart(t)) for idx, t in enumerate(takeaways, 1)],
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
        [_block("heading_3", _rt_smart(t)) for t in host_trades],
    )

    logic = _clean_list(extra.get("logic"))
    _append_section(
        blocks,
        "🧭 操作邏輯與關鍵策略",
        [_block("heading_3", _rt_smart(t)) for t in logic],
    )

    highlights = _clean_list(extra.get("highlights"))
    _append_section(
        blocks,
        "✨ 主持人特別提及與獨門觀察",
        [_block("heading_3", _rt_smart(h)) for h in highlights],
    )

    actions = _clean_list(extra.get("action") or extra.get("actions"))
    _append_section(
        blocks,
        "🚀 本集行動建議",
        [_block("heading_3", _rt_smart(a)) for a in actions],
    )

    risks = _clean_list(extra.get("risks"))
    if risks:
        blocks.append(_divider())
        blocks.append(_heading("⚠️ 風險提醒與避開標的"))
        blocks += [_block("heading_3", _rt_smart(r), color="red_background") for r in risks]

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


def _iso_date(raw: str | None) -> str | None:
    s = str(raw or "").strip().replace("/", "-")
    return s if re.match(r"^\d{4}-\d{2}-\d{2}$", s) else None


def _request_with_retry(
    session: requests.Session,
    method: str,
    url: str,
    headers: dict,
    json_body: dict | None = None,
    timeout: int = 30,
) -> requests.Response:
    """Notion API 請求（含暫時性錯誤 429/5xx 與網路異常 3 次重試）。"""
    max_attempts = 3
    last_exc: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            resp = session.request(method, url, headers=headers, json=json_body, timeout=timeout)
            if resp.ok:
                return resp
            transient = resp.status_code == 429 or resp.status_code >= 500
            if transient and attempt < max_attempts:
                retry_after = resp.headers.get("Retry-After")
                wait = min(float(retry_after), 10.0) if retry_after and retry_after.isdigit() else 1.5 * attempt
                time.sleep(wait)
                continue
            return resp
        except requests.RequestException as exc:
            last_exc = exc
            if attempt < max_attempts:
                time.sleep(1.5 * attempt)
                continue
            raise
    raise last_exc  # pragma: no cover


def _ensure_db_properties(session: requests.Session, headers: dict, db_id: str) -> set[str]:
    """確保 Notion 資料庫具備「日期」、「影片連結」、「頻道來源」、「關注個股」欄位（若無則自動補上）。"""
    if db_id in _DB_PROPS_CACHE:
        return _DB_PROPS_CACHE[db_id]
    try:
        r = _request_with_retry(session, "GET", DBS_URL.format(db_id=db_id), headers, timeout=20)
        if not r.ok:
            return set()
        props = set((r.json().get("properties") or {}).keys())
        missing: dict = {}
        if "日期" not in props:
            missing["日期"] = {"date": {}}
        if "影片連結" not in props:
            missing["影片連結"] = {"url": {}}
        if "頻道來源" not in props:
            missing["頻道來源"] = {"select": {}}
        if "關注個股" not in props:
            missing["關注個股"] = {"multi_select": {}}
        if missing:
            pr = _request_with_retry(
                session, "PATCH", DBS_URL.format(db_id=db_id), headers, json_body={"properties": missing}, timeout=20
            )
            if pr.ok:
                props.update(missing.keys())
        _DB_PROPS_CACHE[db_id] = props
        return props
    except Exception:  # noqa: BLE001 - 資料庫欄位檢查失敗不應阻斷建頁
        return set()


def _extract_stock_tags(stocks: list | None, limit: int = 15) -> list[dict]:
    tags: list[dict] = []
    seen: set[str] = set()
    for s in stocks or []:
        if not isinstance(s, dict):
            continue
        name = str(s.get("name") or "").replace(",", " ").strip()[:100]
        if name and name not in seen:
            seen.add(name)
            tags.append({"name": name})
            if len(tags) >= limit:
                break
    return tags


def create_page(
    token: str,
    db_id: str,
    title: str,
    tldr: str,
    points: list[str],
    video_url: str,
    extra: dict | None = None,
) -> str:
    """建立頁面並回傳頁面網址。extra 為選填：date / channel / key_takeaways / stocks / host_trades / logic / highlights / risks / action。"""
    headers = {
        "Authorization": f"Bearer {token}",
        "Notion-Version": NOTION_VERSION,
        "Content-Type": "application/json",
    }
    with requests.Session() as session:
        db_props = _ensure_db_properties(session, headers, db_id)
        properties: dict = {"名稱": {"title": _rt(title)}}
        iso = _iso_date((extra or {}).get("date"))
        if "日期" in db_props and iso:
            properties["日期"] = {"date": {"start": iso}}
        if "影片連結" in db_props and video_url:
            properties["影片連結"] = {"url": video_url}
        channel = str((extra or {}).get("channel") or "").replace(",", " ").strip()[:100]
        if "頻道來源" in db_props and channel:
            properties["頻道來源"] = {"select": {"name": channel}}
        stock_tags = _extract_stock_tags((extra or {}).get("stocks"))
        if "關注個股" in db_props and stock_tags:
            properties["關注個股"] = {"multi_select": stock_tags}

        blocks = _build_blocks(tldr, points, video_url, extra)
        body = {
            "parent": {"database_id": db_id},
            "properties": properties,
            "children": blocks[:MAX_CHILDREN],
        }
        resp = _request_with_retry(session, "POST", PAGES_URL, headers, json_body=body, timeout=30)
        if not resp.ok:
            raise RuntimeError(f"Notion 建立頁面失敗 HTTP {resp.status_code}: {resp.text[:500]}")
        page = resp.json()

        # 超過 100 個 block 時分批追加
        rest = blocks[MAX_CHILDREN:]
        for i in range(0, len(rest), MAX_CHILDREN):
            r = _request_with_retry(
                session,
                "PATCH",
                BLOCKS_URL.format(block_id=page["id"]),
                headers,
                json_body={"children": rest[i : i + MAX_CHILDREN]},
                timeout=30,
            )
            if not r.ok:
                raise RuntimeError(f"Notion 追加內容失敗 HTTP {r.status_code}: {r.text[:500]}")
        return page.get("public_url") or page["url"]
